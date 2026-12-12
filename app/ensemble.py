"""Thinking mode: race N independent answer instances, then merge them into one reply.

The instances run fully in parallel. As soon as the first one *succeeds* a grace timer starts; the
remaining instances get ``grace_seconds`` more to finish before they are cancelled. The surviving
answers are handed to a final "synthesis" instance (see ``build_synthesis_messages``) which only
merges them - it does not research or answer the question again.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.context import estimate_tokens

THINK_INSTANCE_COUNT: int = 3
THINK_GRACE_SECONDS: float = 15.0
# Hard ceiling so a stuck instance can never hold the response forever (if nothing ever succeeds).
THINK_HARD_TIMEOUT_SECONDS: float = 150.0

STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_TIMEOUT = "timeout"


@dataclass
class InstanceOutcome:
    """Result of one racing instance."""
    index: int
    status: str = STATUS_FAILED
    content: str = ""
    elapsed_ms: int = 0
    error: str | None = None
    # Free-form extras supplied by the worker (e.g. the instance's search debug payload).
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == STATUS_DONE and bool(self.content.strip())


InstanceWorker = Callable[[int], Awaitable[InstanceOutcome]]


def _from_task(task: "asyncio.Task[InstanceOutcome]", index: int, started: float) -> InstanceOutcome:
    elapsed = round((time.monotonic() - started) * 1000)
    try:
        outcome = task.result()
    except asyncio.CancelledError:
        return InstanceOutcome(index, STATUS_TIMEOUT, elapsed_ms=elapsed)
    except Exception as exc:  # worker bug / unexpected provider failure
        return InstanceOutcome(index, STATUS_FAILED, elapsed_ms=elapsed, error=str(exc))
    outcome.index = index
    outcome.elapsed_ms = elapsed
    if outcome.status == STATUS_DONE and not outcome.content.strip():
        outcome.status = STATUS_FAILED
        outcome.error = outcome.error or "Empty response"
    return outcome


async def race_instances(
    workers: list[InstanceWorker],
    grace_seconds: float = THINK_GRACE_SECONDS,
    hard_timeout_seconds: float = THINK_HARD_TIMEOUT_SECONDS,
) -> AsyncIterator[dict[str, Any]]:
    """Run all workers concurrently and yield progress events.

    Events:
      {"event": "instance", "outcome": InstanceOutcome}   - one instance finished/failed/timed out
      {"event": "grace", "seconds": float}                - first success; grace timer started
      {"event": "complete", "outcomes": list[InstanceOutcome]}  - always last, ordered by index
    """
    started = time.monotonic()
    tasks: dict[asyncio.Task[InstanceOutcome], int] = {
        asyncio.create_task(worker(i)): i for i, worker in enumerate(workers)
    }
    outcomes: dict[int, InstanceOutcome] = {}
    pending: set[asyncio.Task[InstanceOutcome]] = set(tasks)
    deadline = started + hard_timeout_seconds
    grace_started = False
    try:
        while pending:
            remaining = max(0.0, deadline - time.monotonic())
            done, pending = await asyncio.wait(pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                break  # grace (or hard) deadline expired
            for task in done:
                outcome = _from_task(task, tasks[task], started)
                outcomes[outcome.index] = outcome
                yield {"event": "instance", "outcome": outcome}
                if outcome.ok and not grace_started:
                    grace_started = True
                    deadline = min(deadline, time.monotonic() + grace_seconds)
                    if pending:
                        yield {"event": "grace", "seconds": grace_seconds}

        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for task in pending:
            outcome = InstanceOutcome(tasks[task], STATUS_TIMEOUT, elapsed_ms=round((time.monotonic() - started) * 1000))
            outcomes[outcome.index] = outcome
            yield {"event": "instance", "outcome": outcome}
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()

    yield {"event": "complete", "outcomes": [outcomes[i] for i in sorted(outcomes)]}


_SYNTHESIS_DIRECTIVE = (
    "[Synthesis task] The drafts above are {n} independent answers to the user's latest message. "
    "Your ONLY job is to merge them into ONE final reply addressed to the user: keep what the drafts "
    "agree on, resolve disagreements by preferring the better-supported or more specific claim, drop "
    "mistakes and redundancy, and keep every genuinely useful detail. Do NOT research, do NOT answer "
    "from scratch, and do NOT add facts that none of the drafts contain. Never mention drafts, "
    "candidates, instances or this merging process. Reply in the user's language and in the tone, "
    "persona and format the user would expect from a single direct answer."
)


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text", "")) for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def build_synthesis_messages(api_messages: list[dict], answers: list[str], token_budget: int) -> list[dict]:
    """Messages for the final instance: persona/system prompt + the user's question + the drafts only."""
    system = next((m["content"] for m in api_messages if m.get("role") == "system"), "")
    question = next(
        (_message_text(m.get("content")) for m in reversed(api_messages) if m.get("role") == "user"), ""
    ).strip()

    def render(texts: list[str]) -> list[dict]:
        drafts = "\n\n".join(
            f"<draft_{i}>\n{text}\n</draft_{i}>" for i, text in enumerate(texts, start=1)
        )
        user = (
            f"<user_message>\n{question}\n</user_message>\n\n{drafts}\n\n"
            f"{_SYNTHESIS_DIRECTIVE.format(n=len(texts))}"
        )
        out: list[dict] = []
        if system:
            out.append({"role": "system", "content": system})
        out.append({"role": "user", "content": user})
        return out

    texts = list(answers)
    messages = render(texts)
    # Shrink the drafts (never the instructions) until the merge prompt fits the model's input budget.
    while estimate_tokens(messages) > token_budget and any(len(t) > 500 for t in texts):
        texts = [t[: max(500, int(len(t) * 0.75))] for t in texts]
        messages = render(texts)
    return messages

