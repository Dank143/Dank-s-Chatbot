"""Multi-turn 10-question progressive difficulty benchmark for configured LLM models.

Uses the app's current disable-thinking controls, default reasoning effort,
system prompt, and SSE streaming pipeline (`app.config` + `app.llm`).

Features:
- Enforces a strict 10s TTFS (Time To First Streamed token) timeout per question.
- Generates a report folder containing:
    1. `summary.md` — leaderboard, average TTFS & average/total time per model,
       and per-question timing matrices (specific Total time and TTFS for every model × Q1..Q10).
    2. One `<Model_Name>.md` file per model with the complete prompt + full output record
       across all 10 questions.

Usage examples:
    python test_models.py                        # interactive group picker
    python test_models.py models_experimental
    python test_models.py models_nim
    python test_models.py models_cloudflare
    python test_models.py all
    python test_models.py models_nim --model stepfun --show-answers
    python test_models.py all --concurrency 4 --report-dir reports/my_run
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import heapq
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app.config import (
    ModelConfig,
    get_common_system_prompt,
    load_config,
    provider_api,
)
from app.llm import (
    CLIENT_CACHE,
    NIM_REASONING_EFFORT,
    build_messages,
    get_client,
    llm_stream,
    reasoning_controls,
)

DEFAULT_TTFS_TIMEOUT_SECONDS: float = 10.0
DEFAULT_TURN_TIMEOUT_SECONDS: float = 60.0


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


# ==============================================================================
# Model identity helper (mirrors app/routers/messages.py without heavy imports)
# ==============================================================================

_MODEL_FAMILY_IDENTITIES: tuple[tuple[str, str, str], ...] = (
    (
        "gpt",
        "OpenAI",
        "You are GPT, an LLM developed by OpenAI, an American AI research company founded in 2015 to develop beneficial artificial intelligence.",
    ),
    (
        "claude",
        "Anthropic",
        "You are Claude, an LLM developed by Anthropic, an American AI safety company founded in 2021 by former OpenAI researchers.",
    ),
    (
        "gemini",
        "Google",
        "You are Gemini, an LLM developed by Google, an American technology company founded in 1998 by Larry Page and Sergey Brin.",
    ),
)


def _model_identity_prompt(model_name: str, model_id: str) -> str:
    display_name = (model_name or model_id).replace("*", "").strip()
    haystack = display_name.lower()
    for keyword, developer, prompt in _MODEL_FAMILY_IDENTITIES:
        if keyword in haystack:
            return (
                f"{prompt}\n"
                f"Your exact model name is {display_name}, and your sole creator and developer is {developer}. "
                f"Only mention your name or developer if the user asks who you are, what model you are, or who made/trained you—do not introduce yourself unprompted. "
                f"When asked in any language, answer as {display_name} created by {developer}."
            )
    return f"You are {display_name}."


# ==============================================================================
# 10 Progressive, Connected Questions ("Project Helios") & Automated Checks
# ==============================================================================


@dataclass(frozen=True)
class QuestionSpec:
    level: int
    title: str
    prompt: str
    expected_summary: str
    checker: Callable[[str], tuple[bool, str]]


def _has_number(text: str, target: str) -> bool:
    """Match an integer/decimal token like '24', '12.5', '30,000', or '0.972'."""
    escaped = re.escape(target)
    return bool(re.search(rf"(?<![\d.]){escaped}(?![\d.])", text.replace(",", "")))


def _check_q1(ans: str) -> tuple[bool, str]:
    ok = _has_number(ans, "24") and _has_number(ans, "600")
    return ok, "expects 24 satellites and 600 kW"


def _check_q2(ans: str) -> tuple[bool, str]:
    ok = _has_number(ans, "20") and _has_number(ans, "480")
    return ok, "expects 20 kW/satellite and 480 kW total"


def _check_q3(ans: str) -> tuple[bool, str]:
    ok = _has_number(ans, "5") and _has_number(ans, "12.5") and _has_number(ans, "30")
    return ok, "expects 5 channels, 12.5 Gbps/sat, and 30 Tb"


def _check_q4(ans: str) -> tuple[bool, str]:
    ok = _has_number(ans, "26")
    return ok, "expects 26 ms"


def _check_q5(ans: str) -> tuple[bool, str]:
    ok = _has_number(ans, "34")
    return ok, "expects 34 ms"


_ALLOWED_IMPORTS = {"heapq", "collections", "typing", "math", "__future__"}


def _extract_python_code(ans: str) -> str:
    fenced = re.findall(r"```(?:python|py)?\s*\n(.*?)```", ans, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        return "\n\n".join(fenced).strip()
    return ans.strip()


def _check_q6(ans: str) -> tuple[bool, str]:
    code = _extract_python_code(ans)
    if "def min_helios_latency" not in code:
        return False, "missing `def min_helios_latency`"
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, f"SyntaxError: {exc.msg}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in _ALLOWED_IMPORTS:
                    return False, f"disallowed import: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in _ALLOWED_IMPORTS:
                return False, f"disallowed import: {node.module}"

    namespace: dict[str, Any] = {"heapq": heapq}
    try:
        exec(compile(tree, "<q6_submission>", "exec"), namespace)  # noqa: S102
        fn = namespace.get("min_helios_latency")
        if not callable(fn):
            return False, "`min_helios_latency` is not callable"

        r_healthy = fn(set(), set(), ("A", 1), ("C", 4))
        q5_offline = {("B", 3)}
        q5_severed = {
            frozenset({("A", 3), ("A", 4)}),
            frozenset({("C", 2), ("C", 3)}),
        }
        r_q5 = fn(q5_offline, q5_severed, ("A", 1), ("C", 4))
        q7_severed = {
            frozenset({("A", 0), ("A", 1)}),
            frozenset({("B", 0), ("B", 1)}),
        }
        r_q7 = fn(set(), q7_severed, ("A", 0), ("A", 1))
        r_unreach = fn({("C", 4)}, set(), ("A", 1), ("C", 4))
    except Exception as exc:
        return False, f"runtime error: {exc}"

    ok = (r_healthy == 26) and (r_q5 == 34) and (r_q7 == 28) and (r_unreach is None)
    return ok, f"got healthy={r_healthy}, q5={r_q5}, q7={r_q7}, offline_dst={r_unreach} (expected 26, 34, 28, None)"


def _check_q7(ans: str) -> tuple[bool, str]:
    ok = (
        _has_number(ans, "5")
        and _has_number(ans, "32")
        and _has_number(ans, "7")
        and _has_number(ans, "28")
    )
    return ok, "expects BFS=5 hops / 32 ms and optimal=7 hops / 28 ms"


def _check_q8(ans: str) -> tuple[bool, str]:
    ok = _has_number(ans, "18") and _has_number(ans, "3") and _has_number(ans, "0.972")
    return ok, "expects 18 ms, 3 paths, and exact probability 0.972"


def _check_q9(ans: str) -> tuple[bool, str]:
    low = ans.lower()
    has_jobs = all(j in low for j in ("beta", "gamma", "epsilon"))
    ok = ("delta" in low) and has_jobs and _has_number(ans, "5") and _has_number(ans, "101")
    return ok, "expects Delta infeasible, {Beta, Gamma, Epsilon}, 5 channels, 101 points"


def _check_q10(ans: str) -> tuple[bool, str]:
    cleaned = ans.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if not match:
        return False, "no JSON object found"
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        return False, f"invalid JSON: {exc.msg}"

    expected = {
        "active_satellites": 23,
        "constellation_tx_power_kw": 460,
        "selected_jobs": ["Beta", "Epsilon", "Gamma"],
        "total_job_points": 101,
        "total_job_data_gb": 1070,
        "route_latency_ms": 34,
        "total_delivery_time_ms": 85634,
    }
    mismatches: list[str] = []
    for k, exp_val in expected.items():
        if data.get(k) != exp_val:
            mismatches.append(f"{k}={data.get(k)!r} (exp {exp_val!r})")
    prob = data.get("c2_min_path_survival_prob")
    if not isinstance(prob, (int, float)) or abs(float(prob) - 0.972) > 1e-6:
        mismatches.append(f"c2_min_path_survival_prob={prob!r} (exp 0.972)")

    if mismatches:
        return False, "; ".join(mismatches[:4])
    return True, "all 8 JSON fields exact"


QUESTIONS: tuple[QuestionSpec, ...] = (
    QuestionSpec(
        level=1,
        title="Baseline Fleet & Power",
        prompt=(
            "We are designing a satellite relay network called Project Helios. "
            "It has 3 orbital rings (Ring A, Ring B, and Ring C), each holding 8 satellites. "
            "Every satellite generates 25 kW of solar power. How many satellites are in the "
            "network in total, and what is the total solar power generated in kW? Keep your answer concise."
        ),
        expected_summary="24 satellites, 600 kW",
        checker=_check_q1,
    ),
    QuestionSpec(
        level=2,
        title="Power Budget Allocation",
        prompt=(
            "Each Helios satellite reserves 20% of its generated solar power for housekeeping, "
            "leaving the rest for laser data transmission. Based on Question 1, how many kW of "
            "transmission power are available per satellite, and how many kW across the whole constellation?"
        ),
        expected_summary="20 kW/satellite, 480 kW total",
        checker=_check_q2,
    ),
    QuestionSpec(
        level=3,
        title="Channel Capacity & Throughput",
        prompt=(
            "Each laser downlink channel on a Helios satellite consumes 4 kW of transmission power "
            "and delivers 2.5 Gbps. Using Question 2, what is the maximum number of simultaneous "
            "channels and maximum downlink throughput (in Gbps) of a single satellite, and how many "
            "terabits (Tb, where 1 Tb = 1000 Gb) can the entire 24-satellite constellation downlink "
            "in 100 seconds at full capacity?"
        ),
        expected_summary="5 channels, 12.5 Gbps/sat, 30 Tb in 100s",
        checker=_check_q3,
    ),
    QuestionSpec(
        level=4,
        title="3-Ring Shortest-Path Routing",
        prompt=(
            "Within each ring (A, B, C), the 8 satellites are indexed 0 through 7 in a closed circle "
            "(index i connects to (i + 1) mod 8 and (i - 1) mod 8; each intra-ring hop adds 4 ms). "
            "Across rings, satellite i in Ring A links to satellite i in Ring B, and satellite i in "
            "Ring B links to satellite i in Ring C (no direct link between Ring A and Ring C; each "
            "inter-ring hop adds 7 ms). What is the minimum one-way latency in ms from (A, 1) to (C, 4)?"
        ),
        expected_summary="26 ms",
        checker=_check_q4,
    ),
    QuestionSpec(
        level=5,
        title="Fault-Tolerant Rerouting",
        prompt=(
            "Now suppose three simultaneous faults occur on the Question 4 topology: "
            "satellite (B, 3) goes completely offline (cannot send, receive, or relay), "
            "the link between (A, 3) and (A, 4) is severed, and the link between (C, 2) and (C, 3) "
            "is severed. What is the new minimum one-way latency in ms from (A, 1) to (C, 4), "
            "and give one valid shortest path?"
        ),
        expected_summary="34 ms (5 intra-ring hops via 1->0->7->6->5->4 + 2 inter-ring hops)",
        checker=_check_q5,
    ),
    QuestionSpec(
        level=6,
        title="Dijkstra Router Implementation",
        prompt=(
            "Write a compact, self-contained Python function "
            "`min_helios_latency(offline_nodes, severed_edges, src, dst)` using Dijkstra's algorithm "
            "(`heapq`) for the Question 4 Helios topology (`rings = ('A', 'B', 'C')`, indices `0..7`). "
            "Nodes are `(ring, idx)` tuples like `('A', 1)`, `offline_nodes` is a `set` of nodes, and "
            "`severed_edges` is a `set` of `frozenset({u, v})` pairs. Return the integer minimum latency "
            "in ms (`0` if `src == dst` and online), or `None` if `src`/`dst` is offline or unreachable. "
            "Output only the Python code."
        ),
        expected_summary="Working Python `min_helios_latency` passing 26 / 34 / 28 / None unit tests",
        checker=_check_q6,
    ),
    QuestionSpec(
        level=7,
        title="Unweighted BFS Suboptimality Trap",
        prompt=(
            "Suppose on the Question 4 Helios graph, ONLY two links are severed: `(A, 0)-(A, 1)` and "
            "`(B, 0)-(B, 1)` (all 24 satellites remain online). Consider routing from `(A, 0)` to `(A, 1)`. "
            "What hop count and latency (in ms) will an unweighted BFS (fewest total hops) find, and what "
            "are the hop count and latency (in ms) of the true minimum-latency path?"
        ),
        expected_summary="BFS: 5 hops / 32 ms; optimal: 7 hops / 28 ms",
        checker=_check_q7,
    ),
    QuestionSpec(
        level=8,
        title="Correlated Shortest-Path Reliability",
        prompt=(
            "On the healthy 24-satellite Helios graph (no severed links), a solar storm causes each "
            "satellite to independently survive with probability 0.9 (and fail with 0.1). Conditioning "
            "on both endpoints `(A, 1)` and `(C, 2)` surviving: state the healthy minimum latency in ms "
            "between `(A, 1)` and `(C, 2)`, state how many distinct paths achieve that minimum latency, "
            "and compute the exact decimal probability that AT LEAST ONE of those minimum-latency paths survives."
        ),
        expected_summary="18 ms, 3 paths, probability 0.972",
        checker=_check_q8,
    ),
    QuestionSpec(
        level=9,
        title="Bandwidth-Filtered Channel Knapsack",
        prompt=(
            "A single healthy Helios satellite (using its full transmission budget and channel specs from "
            "Questions 2-3) schedules scientific jobs for a single 100-second window. Chosen jobs run "
            "concurrently for all 100 seconds without time-slicing; each chosen job gets a dedicated "
            "integer number of channels, and those channels must be able to downlink ALL data generated "
            "by that job within the 100 seconds (1 Gbps = 1 Gb/s), while total channels across chosen "
            "jobs cannot exceed the satellite's channel limit. Candidate jobs:\n"
            "- Alpha: 1 channel, 18 points, 220 Gb\n"
            "- Beta: 2 channels, 42 points, 480 Gb\n"
            "- Gamma: 2 channels, 40 points, 350 Gb\n"
            "- Delta: 3 channels, 63 points, 760 Gb\n"
            "- Epsilon: 1 channel, 19 points, 240 Gb\n"
            "Identify any infeasible job(s), then state the valid subset of jobs that maximizes total "
            "science points, total channels used, and the maximum points."
        ),
        expected_summary="Delta infeasible (760 > 750 Gb); {Beta, Gamma, Epsilon}, 5 channels, 101 points",
        checker=_check_q9,
    ),
    QuestionSpec(
        level=10,
        title="Full-Constellation Synthesis Audit (Strict JSON)",
        prompt=(
            "Final synthesis audit across Questions 1-9: Suppose 1 of the 24 Helios satellites goes "
            "completely offline, while healthy satellite `(A, 1)` runs the optimal job subset from "
            "Question 9 and transmits all of that subset's generated data (`Gb`) to `(C, 4)` under the "
            "Question 5 fault map. Total delivery time equals serialization time "
            "(`total_job_data_gb / single_satellite_max_throughput_gbps` seconds, using Question 3's "
            "single-satellite max throughput) plus Question 5's one-way propagation latency. "
            "Respond with ONLY a valid JSON object (no markdown fences, no extra prose) containing "
            "these exact 8 keys:\n"
            "{\n"
            '  "active_satellites": <int>,\n'
            '  "constellation_tx_power_kw": <int>,\n'
            '  "selected_jobs": <alphabetically sorted list of strings>,\n'
            '  "total_job_points": <int>,\n'
            '  "total_job_data_gb": <int>,\n'
            '  "route_latency_ms": <int>,\n'
            '  "total_delivery_time_ms": <int>,\n'
            '  "c2_min_path_survival_prob": <float from Question 8>\n'
            "}"
        ),
        expected_summary="Exact 8-field JSON (23, 460, ['Beta','Epsilon','Gamma'], 101, 1070, 34, 85634, 0.972)",
        checker=_check_q10,
    ),
)


# ==============================================================================
# Model Target Resolution
# ==============================================================================

GROUP_ALIASES: dict[str, str] = {
    "1": "models_experimental",
    "exp": "models_experimental",
    "experimental": "models_experimental",
    "models_experimental": "models_experimental",
    "2": "models_nim",
    "nim": "models_nim",
    "models_nim": "models_nim",
    "3": "models_cloudflare",
    "cf": "models_cloudflare",
    "cloudflare": "models_cloudflare",
    "models_cloudflare": "models_cloudflare",
    "4": "all",
    "all": "all",
}


@dataclass(frozen=True)
class ModelTarget:
    group: str
    provider: str
    model_id: str
    display_name: str
    reasoning_tag: str | None


def _entries_for_section(cfg: dict[str, Any], section: str, provider: str) -> list[ModelTarget]:
    raw = cfg.get(section, [])
    if not isinstance(raw, list):
        return []
    targets: list[ModelTarget] = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        entry: ModelConfig = item
        mid = str(entry["id"])
        name = str(entry.get("name") or mid)
        targets.append(
            ModelTarget(
                group=section,
                provider=provider,
                model_id=mid,
                display_name=name,
                reasoning_tag=entry.get("reasoning"),
            )
        )
    return targets


def resolve_targets(cfg: dict[str, Any], group: str, dedupe_all: bool = True) -> list[ModelTarget]:
    exp_list = _entries_for_section(cfg, "models_experimental", "nim")
    nim_list = _entries_for_section(cfg, "models_nim", "nim")
    cf_list = _entries_for_section(cfg, "models_cloudflare", "cloudflare")

    if group == "models_experimental":
        return exp_list
    if group == "models_nim":
        return nim_list
    if group == "models_cloudflare":
        return cf_list
    if group == "all":
        combined = nim_list + exp_list + cf_list if dedupe_all else exp_list + nim_list + cf_list
        if not dedupe_all:
            return combined
        seen: set[tuple[str, str]] = set()
        unique: list[ModelTarget] = []
        for t in combined:
            key = (t.provider, t.model_id.split("::", 1)[0])
            if key not in seen:
                seen.add(key)
                unique.append(t)
        return unique
    raise ValueError(f"Unknown group: {group}")


# ==============================================================================
# Benchmark Runner (Strict 10s TTFS Timeout)
# ==============================================================================


@dataclass
class TurnReport:
    level: int
    title: str
    prompt: str
    expected_summary: str
    passed: bool
    check_note: str
    ttfs_ms: int
    total_ms: int
    timed_out_ttfs: bool
    visible_chars: int
    thinking_chars: int
    finish_reason: str | None
    error: str | None
    response: str
    thinking_text: str


@dataclass
class ModelReport:
    group: str
    provider: str
    model_id: str
    display_name: str
    record_filename: str = ""
    passed_count: int = 0
    completed_turns: int = 0
    succeeded_turns: int = 0
    ttfs_timeout_turns: int = 0
    thinking_leaked_turns: int = 0
    total_time_ms: int = 0
    avg_ttfs_ms: int = 0
    avg_question_time_ms: int = 0
    avg_all_turns_time_ms: int = 0
    turns: list[TurnReport] = field(default_factory=list)
    skipped_reason: str | None = None


async def _run_single_turn(
    target: ModelTarget,
    history: list[dict[str, Any]],
    base_system_prompt: str,
    max_tokens: int,
    temperature: float,
    ttfs_timeout_s: float,
    turn_timeout_s: float,
) -> tuple[str, str, int, int, bool, str | None, str | None]:
    """Execute one streaming turn via `app.llm.llm_stream` with a strict TTFS timeout.

    Returns:
        (visible_text, thinking_text, ttfs_ms, total_ms, timed_out_ttfs, finish_reason, error_msg)
    """
    extra_create, extra_system = reasoning_controls(
        target.reasoning_tag,
        provider=target.provider,
        model=target.model_id,
        reasoning_effort=None,  # uses app default reasoning effort + disable-thinking kwargs
    )
    identity = _model_identity_prompt(target.display_name, target.model_id)
    combined_extra_system = f"{identity}\n{extra_system}" if extra_system else identity

    messages = build_messages(
        history,
        system_prompt=base_system_prompt,
        today=None,
        extra_system=combined_extra_system,
    )
    client = get_client(target.provider)
    stream_result: dict[str, Any] = {}
    visible_parts: list[str] = []
    thinking_parts: list[str] = []
    error_msg: str | None = None
    timed_out_ttfs = False
    got_first_token = False
    first_token_ms: int | None = None
    t0 = time.monotonic()

    agen = llm_stream(
        client=client,
        model=target.model_id,
        messages=messages,
        max_tokens=max_tokens,
        temperature=temperature,
        result=stream_result,
        extra_create=extra_create,
    )
    try:
        while True:
            elapsed = time.monotonic() - t0
            if not got_first_token:
                remaining = ttfs_timeout_s - elapsed
                if remaining <= 0:
                    timed_out_ttfs = True
                    error_msg = f"TTFS timeout (>{ttfs_timeout_s:.1f}s)"
                    break
            else:
                remaining = turn_timeout_s - elapsed
                if remaining <= 0:
                    error_msg = f"Turn timeout (>{turn_timeout_s:.1f}s)"
                    break

            try:
                raw_event = await asyncio.wait_for(agen.__anext__(), timeout=remaining)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                if not got_first_token:
                    timed_out_ttfs = True
                    error_msg = f"TTFS timeout (>{ttfs_timeout_s:.1f}s)"
                else:
                    error_msg = f"Turn timeout (>{turn_timeout_s:.1f}s)"
                break

            if not raw_event.startswith("data: "):
                continue
            payload = json.loads(raw_event[6:])
            etype = payload.get("type")
            if etype == "delta":
                chunk_text = payload.get("content", "")
                if chunk_text and not got_first_token:
                    got_first_token = True
                    first_token_ms = round((time.monotonic() - t0) * 1000)
                visible_parts.append(chunk_text)
            elif etype == "thinking":
                think_text = payload.get("content", "")
                if think_text and not got_first_token:
                    got_first_token = True
                    first_token_ms = round((time.monotonic() - t0) * 1000)
                thinking_parts.append(think_text)
            elif etype == "error":
                error_msg = str(payload.get("message") or "Unknown stream error")
    except Exception as exc:
        error_msg = str(exc)
    finally:
        try:
            await agen.aclose()
        except Exception:
            pass

    elapsed_ms = round((time.monotonic() - t0) * 1000)
    visible_text = "".join(visible_parts).strip()
    thinking_text = "".join(thinking_parts)
    ttfs_ms = int(first_token_ms if first_token_ms is not None else (stream_result.get("ttfs_ms") or elapsed_ms))
    total_ms = int(stream_result.get("total_ms") or elapsed_ms)

    # Guard against edge cases where the first token arrived just past the TTFS threshold.
    if got_first_token and ttfs_ms > round(ttfs_timeout_s * 1000):
        timed_out_ttfs = True
        error_msg = f"TTFS timeout ({ttfs_ms / 1000:.2f}s > {ttfs_timeout_s:.1f}s)"
        visible_text = ""

    finish_reason = "ttfs_timeout" if timed_out_ttfs else stream_result.get("finish_reason")
    return visible_text, thinking_text, ttfs_ms, total_ms, timed_out_ttfs, finish_reason, error_msg


async def run_model_suite(
    target: ModelTarget,
    record_filename: str,
    sem: asyncio.Semaphore,
    print_lock: asyncio.Lock,
    base_system_prompt: str,
    max_tokens: int,
    temperature: float,
    ttfs_timeout_s: float,
    turn_timeout_s: float,
    max_consecutive_timeouts: int,
    show_answers: bool,
) -> ModelReport:
    report = ModelReport(
        group=target.group,
        provider=target.provider,
        model_id=target.model_id,
        display_name=target.display_name,
        record_filename=record_filename,
    )

    api = provider_api(target.provider)
    if not api.get("key"):
        report.skipped_reason = f"Missing API key for provider '{target.provider}'"
        async with print_lock:
            print(f"[SKIP] {target.display_name} ({target.model_id}) — {report.skipped_reason}", flush=True)
        return report

    async with sem:
        history: list[dict[str, Any]] = []
        consecutive_timeouts = 0
        ok_ttfs_samples: list[int] = []
        ok_total_samples: list[int] = []

        for q in QUESTIONS:
            history.append({"role": "user", "content": q.prompt, "attachments": None})
            (
                visible,
                thinking_text,
                ttfs_ms,
                total_ms,
                timed_out_ttfs,
                finish_reason,
                err,
            ) = await _run_single_turn(
                target=target,
                history=history,
                base_system_prompt=base_system_prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                ttfs_timeout_s=ttfs_timeout_s,
                turn_timeout_s=turn_timeout_s,
            )

            think_chars = len(thinking_text)
            if timed_out_ttfs or (err and not visible):
                passed = False
                note = f"TIMEOUT: {err}" if timed_out_ttfs else f"ERROR: {(err or '')[:90]}"
                history.append({"role": "assistant", "content": "[No response due to timeout/error]", "attachments": None})
                if timed_out_ttfs or (err and "timeout" in err.lower()):
                    consecutive_timeouts += 1
                else:
                    consecutive_timeouts = 0
                if timed_out_ttfs:
                    report.ttfs_timeout_turns += 1
            else:
                consecutive_timeouts = 0
                passed, note = q.checker(visible)
                history.append({"role": "assistant", "content": visible or "[Empty response]", "attachments": None})
                report.succeeded_turns += 1
                ok_ttfs_samples.append(ttfs_ms)
                ok_total_samples.append(total_ms)

            turn = TurnReport(
                level=q.level,
                title=q.title,
                prompt=q.prompt,
                expected_summary=q.expected_summary,
                passed=passed,
                check_note=note,
                ttfs_ms=ttfs_ms,
                total_ms=total_ms,
                timed_out_ttfs=timed_out_ttfs,
                visible_chars=len(visible),
                thinking_chars=think_chars,
                finish_reason=finish_reason,
                error=err,
                response=visible,
                thinking_text=thinking_text,
            )
            report.turns.append(turn)
            report.completed_turns += 1
            report.total_time_ms += total_ms
            if passed:
                report.passed_count += 1
            if think_chars > 0:
                report.thinking_leaked_turns += 1

            if timed_out_ttfs:
                status_badge = "TOUT"
            elif err and not visible:
                status_badge = "ERR "
            elif passed:
                status_badge = "PASS"
            else:
                status_badge = "FAIL"

            think_badge = f" | THINK={think_chars}ch!" if think_chars > 0 else ""
            preview = visible.replace("\n", " ")[:72] if visible else (err or "")[:72]

            async with print_lock:
                print(
                    f"[{status_badge}] {target.display_name:<22} | Q{q.level:02d}/10 {q.title:<34} "
                    f"| TTFS {ttfs_ms/1000:5.2f}s | Tot {total_ms/1000:5.2f}s{think_badge} | {preview}",
                    flush=True,
                )
                if show_answers:
                    print(f"       Check: {note}", flush=True)
                    if visible:
                        indented = "\n".join(f"       > {line}" for line in visible.splitlines())
                        print(indented, flush=True)

            if max_consecutive_timeouts > 0 and consecutive_timeouts >= max_consecutive_timeouts and q.level < len(QUESTIONS):
                report.skipped_reason = f"Aborted remaining turns after {consecutive_timeouts} consecutive timeouts"
                async with print_lock:
                    print(f"[WARN] {target.display_name}: {report.skipped_reason}", flush=True)
                break

        if ok_ttfs_samples:
            report.avg_ttfs_ms = round(sum(ok_ttfs_samples) / len(ok_ttfs_samples))
        if ok_total_samples:
            report.avg_question_time_ms = round(sum(ok_total_samples) / len(ok_total_samples))
        if report.completed_turns:
            report.avg_all_turns_time_ms = round(report.total_time_ms / report.completed_turns)
        return report


# ==============================================================================
# Report Folder Generation (1 Summary File + 1 Complete Record File per Model)
# ==============================================================================


def _safe_slug(text: str) -> str:
    cleaned = text.replace("*", "").strip()
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", cleaned).strip("._-")
    return slug or "model"


def assign_record_filenames(targets: list[ModelTarget]) -> list[str]:
    used: set[str] = set()
    filenames: list[str] = []
    for t in targets:
        base = _safe_slug(t.display_name)
        candidate = f"{base}.md"
        if candidate.lower() in used:
            base = f"{base}_{_safe_slug(t.provider)}_{_safe_slug(t.model_id.split('/')[-1])}"
            candidate = f"{base}.md"
        idx = 2
        while candidate.lower() in used:
            candidate = f"{base}_{idx}.md"
            idx += 1
        used.add(candidate.lower())
        filenames.append(candidate)
    return filenames


def _fmt_sec(ms: int) -> str:
    return f"{ms / 1000:.2f}s"


def _turn_total_cell(turn: TurnReport | None) -> str:
    if turn is None:
        return "-"
    if turn.timed_out_ttfs:
        return f"TO ({_fmt_sec(turn.ttfs_ms)})"
    if turn.error and turn.visible_chars == 0:
        return f"ERR ({_fmt_sec(turn.total_ms)})"
    mark = "✓" if turn.passed else "✗"
    return f"{_fmt_sec(turn.total_ms)} {mark}"


def _turn_ttfs_cell(turn: TurnReport | None) -> str:
    if turn is None:
        return "-"
    if turn.timed_out_ttfs:
        return f">{_fmt_sec(turn.ttfs_ms)} TO"
    if turn.error and turn.visible_chars == 0:
        return "ERR"
    return _fmt_sec(turn.ttfs_ms)


def write_model_record_file(report_dir: Path, report: ModelReport, ttfs_timeout_s: float) -> Path:
    file_path = report_dir / report.record_filename
    lines: list[str] = [
        f"# Model Record — {report.display_name}",
        "",
        f"- **Model ID:** `{report.model_id}`",
        f"- **Group:** `{report.group}`",
        f"- **Provider:** `{report.provider}`",
        f"- **Score:** `{report.passed_count}/{len(QUESTIONS)}`",
        f"- **Answered Turns:** `{report.succeeded_turns}/{len(QUESTIONS)}` (TTFS Timeouts `>{ttfs_timeout_s:.1f}s`: `{report.ttfs_timeout_turns}`)",
        f"- **Average TTFS (answered):** `{_fmt_sec(report.avg_ttfs_ms) if report.succeeded_turns else '-'}`",
        f"- **Average Time / Question (answered):** `{_fmt_sec(report.avg_question_time_ms) if report.succeeded_turns else '-'}`",
        f"- **Average Time / Question (all turns incl. timeouts):** `{_fmt_sec(report.avg_all_turns_time_ms) if report.completed_turns else '-'}`",
        f"- **Total Time Across Suite:** `{_fmt_sec(report.total_time_ms) if report.completed_turns else '-'}`",
        f"- **Thinking Leak Turns:** `{report.thinking_leaked_turns}/{report.completed_turns}`",
    ]
    if report.skipped_reason:
        lines.append(f"- **Note:** {report.skipped_reason}")

    lines.extend(
        [
            "",
            "## Per-Question Timing & Result Overview",
            "",
            "| Q# | Difficulty | Title | Status | TTFS | Gen Time | Total Time | Chars | Think Chars | Check |",
            "|---|---|---|---|---:|---:|---:|---:|---:|---|",
        ]
    )

    turn_by_lvl = {t.level: t for t in report.turns}
    for q in QUESTIONS:
        t = turn_by_lvl.get(q.level)
        if t is None:
            lines.append(f"| Q{q.level:02d} | {q.level}/10 | {q.title} | SKIPPED | - | - | - | - | - | - |")
            continue
        if t.timed_out_ttfs:
            status = "TTFS_TIMEOUT"
        elif t.error and t.visible_chars == 0:
            status = "ERROR"
        elif t.passed:
            status = "PASS"
        else:
            status = "FAIL"
        gen_ms = max(0, t.total_ms - t.ttfs_ms)
        note_clean = t.check_note.replace("|", "\\|")
        lines.append(
            f"| Q{q.level:02d} | {q.level}/10 | {t.title} | {status} | {_fmt_sec(t.ttfs_ms)} "
            f"| {_fmt_sec(gen_ms)} | {_fmt_sec(t.total_ms)} | {t.visible_chars} | {t.thinking_chars} | {note_clean} |"
        )

    lines.extend(["", "---", "", "## Complete Prompt & Output Transcript", ""])

    for q in QUESTIONS:
        t = turn_by_lvl.get(q.level)
        lines.append(f"### Q{q.level:02d} ({q.level}/10) — {q.title}")
        lines.append("")
        lines.append(f"**Prompt:**\n\n{q.prompt}")
        lines.append("")
        lines.append(f"**Reference Expectation:** {q.expected_summary}")
        lines.append("")
        if t is None:
            lines.append("**Status:** Skipped")
            lines.append("")
            continue

        if t.timed_out_ttfs:
            status_line = f"TTFS TIMEOUT (>{ttfs_timeout_s:.1f}s)"
        elif t.error and t.visible_chars == 0:
            status_line = f"ERROR ({t.error})"
        elif t.passed:
            status_line = "PASS"
        else:
            status_line = "FAIL"

        lines.append(
            f"**Status:** `{status_line}` | **TTFS:** `{_fmt_sec(t.ttfs_ms)}` | "
            f"**Total Time:** `{_fmt_sec(t.total_ms)}` | **Finish Reason:** `{t.finish_reason}` | "
            f"**Check:** {t.check_note}"
        )
        lines.append("")

        if t.thinking_text:
            lines.append(f"**Leaked Thinking Output ({t.thinking_chars} chars):**")
            lines.append("")
            lines.append("````text")
            lines.append(t.thinking_text)
            lines.append("````")
            lines.append("")

        lines.append("**Model Output:**")
        lines.append("")
        if t.response:
            lines.append("````text")
            lines.append(t.response)
            lines.append("````")
        elif t.error:
            lines.append(f"> No visible output — `{t.error}`")
        else:
            lines.append("> *(Empty response)*")
        lines.append("")
        lines.append("---")
        lines.append("")

    file_path.write_text("\n".join(lines), encoding="utf-8")
    return file_path


def write_summary_file(
    report_dir: Path,
    reports: list[ModelReport],
    group: str,
    started_at: datetime,
    ttfs_timeout_s: float,
    turn_timeout_s: float,
    temperature: float,
    max_tokens: int,
) -> Path:
    summary_path = report_dir / "summary.md"
    ranked = sorted(
        reports,
        key=lambda r: (
            r.skipped_reason is None or r.completed_turns > 0,
            r.passed_count,
            r.succeeded_turns,
            -r.total_time_ms,
        ),
        reverse=True,
    )

    lines: list[str] = [
        "# Model Benchmark Summary",
        "",
        f"- **Generated:** `{started_at.strftime('%Y-%m-%d %H:%M:%S')}`",
        f"- **Group:** `{group}` (`{len(reports)}` models)",
        f"- **Settings:** `disable_thinking = ON` | `default_reasoning_effort = {NIM_REASONING_EFFORT!r}` | `temperature = {temperature}` | `max_tokens = {max_tokens}`",
        f"- **Timeouts:** `TTFS > {ttfs_timeout_s:.1f}s` -> timeout | `Turn > {turn_timeout_s:.1f}s` -> timeout",
        "",
        "## 1. Overall Leaderboard & Average Timings",
        "",
        "| Model | Provider | Score | Answered | TTFS TOs | Avg TTFS (OK) | Avg Time / Q (OK) | Avg Time / Q (All) | Total Time | Think Leaks | Full Record |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]

    for r in ranked:
        avg_ttfs = _fmt_sec(r.avg_ttfs_ms) if r.succeeded_turns else "-"
        avg_q_ok = _fmt_sec(r.avg_question_time_ms) if r.succeeded_turns else "-"
        avg_q_all = _fmt_sec(r.avg_all_turns_time_ms) if r.completed_turns else "-"
        tot = _fmt_sec(r.total_time_ms) if r.completed_turns else "-"
        leaks = f"{r.thinking_leaked_turns}/{r.completed_turns}" if r.completed_turns else "-"
        link = f"[{r.record_filename}](./{r.record_filename})"
        lines.append(
            f"| {r.display_name} | `{r.provider}` | **{r.passed_count}/{len(QUESTIONS)}** "
            f"| {r.succeeded_turns}/{len(QUESTIONS)} | {r.ttfs_timeout_turns} "
            f"| {avg_ttfs} | {avg_q_ok} | {avg_q_all} | {tot} | {leaks} | {link} |"
        )

    q_headers = " | ".join(f"Q{q.level}" for q in QUESTIONS)
    q_align = " | ".join("---:" for _ in QUESTIONS)

    lines.extend(
        [
            "",
            "## 2. Specific Total Time per Model × Question",
            "",
            "Each cell shows the total wall-clock time for that question (`✓` = passed check, `✗` = failed check, `TO` = TTFS exceeded timeout, `ERR` = API error).",
            "",
            f"| Model | Avg (OK) | Avg (All) | {q_headers} |",
            f"|---|---:|---:| {q_align} |",
        ]
    )

    for r in ranked:
        turn_by_lvl = {t.level: t for t in r.turns}
        avg_ok = _fmt_sec(r.avg_question_time_ms) if r.succeeded_turns else "-"
        avg_all = _fmt_sec(r.avg_all_turns_time_ms) if r.completed_turns else "-"
        cells = " | ".join(_turn_total_cell(turn_by_lvl.get(q.level)) for q in QUESTIONS)
        lines.append(f"| {r.display_name} | {avg_ok} | {avg_all} | {cells} |")

    lines.extend(
        [
            "",
            f"## 3. Specific TTFS (Time to First Token) per Model × Question (Limit: {ttfs_timeout_s:.1f}s)",
            "",
            f"| Model | Avg TTFS (OK) | {q_headers} |",
            f"|---|---:| {q_align} |",
        ]
    )

    for r in ranked:
        turn_by_lvl = {t.level: t for t in r.turns}
        avg_ttfs = _fmt_sec(r.avg_ttfs_ms) if r.succeeded_turns else "-"
        cells = " | ".join(_turn_ttfs_cell(turn_by_lvl.get(q.level)) for q in QUESTIONS)
        lines.append(f"| {r.display_name} | {avg_ttfs} | {cells} |")

    lines.extend(
        [
            "",
            "## 4. Question Key (Scaling Difficulty 1 → 10)",
            "",
            "| Q# | Difficulty | Title | Expected Reference |",
            "|---|---|---|---|",
        ]
    )
    for q in QUESTIONS:
        exp_clean = q.expected_summary.replace("|", "\\|")
        lines.append(f"| Q{q.level:02d} | {q.level}/10 | {q.title} | {exp_clean} |")

    lines.append("")
    summary_path.write_text("\n".join(lines), encoding="utf-8")
    return summary_path


def write_report_folder(
    report_dir: Path,
    reports: list[ModelReport],
    group: str,
    started_at: datetime,
    ttfs_timeout_s: float,
    turn_timeout_s: float,
    temperature: float,
    max_tokens: int,
) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    summary_path = write_summary_file(
        report_dir=report_dir,
        reports=reports,
        group=group,
        started_at=started_at,
        ttfs_timeout_s=ttfs_timeout_s,
        turn_timeout_s=turn_timeout_s,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    for r in reports:
        write_model_record_file(report_dir=report_dir, report=r, ttfs_timeout_s=ttfs_timeout_s)
    return summary_path


# ==============================================================================
# CLI & Console Summary
# ==============================================================================


def _prompt_group_choice(cfg: dict[str, Any]) -> str:
    n_exp = len(_entries_for_section(cfg, "models_experimental", "nim"))
    n_nim = len(_entries_for_section(cfg, "models_nim", "nim"))
    n_cf = len(_entries_for_section(cfg, "models_cloudflare", "cloudflare"))
    n_all = len(resolve_targets(cfg, "all", dedupe_all=True))

    print("\nSelect which model set to run through the 10-question suite:")
    print(f"  [1] models_experimental ({n_exp} models)")
    print(f"  [2] models_nim          ({n_nim} models)")
    print(f"  [3] models_cloudflare   ({n_cf} models)")
    print(f"  [4] all                 ({n_all} unique models)")
    while True:
        raw = input("\nEnter choice [1-4 or name]: ").strip().lower()
        if raw in GROUP_ALIASES:
            return GROUP_ALIASES[raw]
        print("Invalid selection. Enter 1, 2, 3, 4, models_experimental, models_nim, models_cloudflare, or all.")


def _print_summary(reports: list[ModelReport], group: str, ttfs_timeout_s: float) -> None:
    print("\n" + "=" * 116)
    print(
        f"FINAL LEADERBOARD — group={group} | disable_thinking=ON | default_effort={NIM_REASONING_EFFORT!r} | TTFS_limit={ttfs_timeout_s:.1f}s"
    )
    print("=" * 116)
    header = (
        f"{'Model':<24} {'Provider':<11} {'Score':<7} {'Q1..Q10':<12} "
        f"{'AvgTTFS':<9} {'AvgTime':<9} {'TotTime':<9} {'TOs':<5} {'ThinkLeak':<10} {'Notes'}"
    )
    print(header)
    print("-" * 116)

    ranked = sorted(
        reports,
        key=lambda r: (
            r.skipped_reason is None or r.completed_turns > 0,
            r.passed_count,
            r.succeeded_turns,
            -r.total_time_ms,
        ),
        reverse=True,
    )
    for r in ranked:
        grid_chars = []
        turn_by_lvl = {t.level: t for t in r.turns}
        for lvl in range(1, len(QUESTIONS) + 1):
            t = turn_by_lvl.get(lvl)
            if t is None:
                grid_chars.append("-")
            elif t.timed_out_ttfs:
                grid_chars.append("T")
            elif t.passed:
                grid_chars.append("✓")
            elif t.error and t.visible_chars == 0:
                grid_chars.append("E")
            else:
                grid_chars.append("✗")
        grid = "".join(grid_chars)
        score_str = f"{r.passed_count}/{len(QUESTIONS)}"
        ttfs_str = f"{r.avg_ttfs_ms/1000:.2f}s" if r.succeeded_turns else "-"
        avg_str = f"{r.avg_question_time_ms/1000:.2f}s" if r.succeeded_turns else "-"
        tot_str = f"{r.total_time_ms/1000:.1f}s" if r.completed_turns else "-"
        to_str = str(r.ttfs_timeout_turns)
        leak_str = f"{r.thinking_leaked_turns}/{r.completed_turns}" if r.completed_turns else "-"
        note = r.skipped_reason or ""
        print(
            f"{r.display_name[:23]:<24} {r.provider:<11} {score_str:<7} {grid:<12} "
            f"{ttfs_str:<9} {avg_str:<9} {tot_str:<9} {to_str:<5} {leak_str:<10} {note}"
        )
    print("=" * 116)
    print("Legend: ✓ = pass | ✗ = wrong/incomplete | T = TTFS > limit timeout | E = error | - = skipped\n")


async def _close_cached_clients() -> None:
    clients = list(CLIENT_CACHE.values())
    CLIENT_CACHE.clear()
    for client in clients:
        await client.close()


async def async_main(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.list_questions:
        for q in QUESTIONS:
            print(f"Q{q.level:02d} ({q.level}/10) — {q.title}\n  Prompt:   {q.prompt}\n  Expected: {q.expected_summary}\n")
        return 0

    if args.group:
        key = args.group.strip().lower()
        if key not in GROUP_ALIASES:
            print(
                f"Unknown group {args.group!r}. Choose from: models_experimental, models_nim, models_cloudflare, all.",
                file=sys.stderr,
            )
            return 2
        group = GROUP_ALIASES[key]
    else:
        group = _prompt_group_choice(cfg)

    targets = resolve_targets(cfg, group=group, dedupe_all=not args.no_dedupe)
    if args.model:
        needle = args.model.lower()
        targets = [
            t for t in targets if needle in t.model_id.lower() or needle in t.display_name.lower()
        ]

    if not targets:
        print(f"No models matched group={group!r} (filter={args.model!r}).", file=sys.stderr)
        return 1

    defaults = cfg.get("defaults", {})
    max_tokens = args.max_tokens or int(defaults.get("max_tokens", 2048))
    temperature = float(defaults.get("temperature", 0.5)) if args.temperature is None else float(args.temperature)
    base_system_prompt = get_common_system_prompt()
    started_at = datetime.now()

    if args.report_dir:
        report_dir = Path(args.report_dir)
    else:
        stamp = started_at.strftime("%Y%m%d_%H%M%S")
        report_dir = Path("reports") / f"{stamp}_{group}"

    filenames = assign_record_filenames(targets)

    print(
        f"\nRunning 10-question progressive benchmark on {len(targets)} model(s) "
        f"[group={group}, concurrency={args.concurrency}, ttfs_timeout={args.ttfs_timeout:.1f}s, "
        f"turn_timeout={args.timeout:.0f}s, temperature={temperature}, max_tokens={max_tokens}, "
        f"default_effort={NIM_REASONING_EFFORT!r}]\n"
        f"Report folder: {report_dir}\n",
        flush=True,
    )

    sem = asyncio.Semaphore(max(1, args.concurrency))
    print_lock = asyncio.Lock()

    try:
        reports = await asyncio.gather(
            *(
                run_model_suite(
                    target=t,
                    record_filename=fname,
                    sem=sem,
                    print_lock=print_lock,
                    base_system_prompt=base_system_prompt,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    ttfs_timeout_s=args.ttfs_timeout,
                    turn_timeout_s=args.timeout,
                    max_consecutive_timeouts=args.max_timeouts,
                    show_answers=args.show_answers,
                )
                for t, fname in zip(targets, filenames)
            )
        )
    finally:
        await _close_cached_clients()

    report_list = list(reports)
    _print_summary(report_list, group=group, ttfs_timeout_s=args.ttfs_timeout)

    summary_path = write_report_folder(
        report_dir=report_dir,
        reports=report_list,
        group=group,
        started_at=started_at,
        ttfs_timeout_s=args.ttfs_timeout,
        turn_timeout_s=args.timeout,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    print(f"Report generated in: {report_dir.resolve()}", flush=True)
    print(f"  Summary file:      {summary_path.name}", flush=True)
    print(f"  Model records:     {len(report_list)} file(s) ({', '.join(r.record_filename for r in report_list[:4])}{'...' if len(report_list) > 4 else ''})", flush=True)
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run configured models through a 10-question connected, difficulty-scaling benchmark."
    )
    parser.add_argument(
        "group",
        nargs="?",
        help="Model set to test: models_experimental | models_nim | models_cloudflare | all (omit for interactive prompt)",
    )
    parser.add_argument("--model", help="Optional case-insensitive substring filter on model ID or display name")
    parser.add_argument("--concurrency", type=int, default=3, help="Max models tested in parallel (default: 3)")
    parser.add_argument(
        "--ttfs-timeout",
        type=float,
        default=DEFAULT_TTFS_TIMEOUT_SECONDS,
        help="Time-to-first-token timeout in seconds (default: 10.0)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TURN_TIMEOUT_SECONDS,
        help="Max total seconds for a turn after first token arrives (default: 60.0)",
    )
    parser.add_argument(
        "--max-timeouts",
        type=int,
        default=0,
        help="Optional: abort a model after N consecutive timeouts (0 = run all 10 questions, default: 0)",
    )
    parser.add_argument("--max-tokens", type=int, default=2048, help="Max tokens per turn (default: 2048)")
    parser.add_argument(
        "--temperature",
        type=float,
        default=None,
        help="Override sampling temperature (defaults to config.yaml defaults.temperature)",
    )
    parser.add_argument(
        "--no-dedupe",
        action="store_true",
        help="When group is 'all', run models_experimental entries separately even if their IDs are in models_nim",
    )
    parser.add_argument("--show-answers", action="store_true", help="Print full model answers in terminal")
    parser.add_argument(
        "--report-dir",
        help="Directory to write summary.md and per-model markdown records (default: reports/<timestamp>_<group>)",
    )
    parser.add_argument("--list-questions", action="store_true", help="Print the 10 benchmark questions and exit")
    return parser


def main() -> int:
    _configure_stdio()
    parser = build_arg_parser()
    args = parser.parse_args()
    return asyncio.run(async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
