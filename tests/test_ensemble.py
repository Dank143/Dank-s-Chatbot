import asyncio

import pytest

from app.ensemble import (
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_TIMEOUT,
    InstanceOutcome,
    build_synthesis_messages,
    race_instances,
)

pytestmark = pytest.mark.asyncio


def _worker(delay: float, text: str = "answer", fail: bool = False):
    async def run(index: int) -> InstanceOutcome:
        await asyncio.sleep(delay)
        if fail:
            raise RuntimeError("boom")
        return InstanceOutcome(index, STATUS_DONE, f"{text}-{index}")
    return run


async def _collect(workers, grace):
    events = [ev async for ev in race_instances(workers, grace_seconds=grace, hard_timeout_seconds=5)]
    return events, events[-1]["outcomes"]


async def test_all_instances_finish_before_grace_expires():
    events, outcomes = await _collect([_worker(0.0), _worker(0.05), _worker(0.1)], grace=1.0)
    assert [o.status for o in outcomes] == [STATUS_DONE] * 3
    assert any(e["event"] == "grace" for e in events)


async def test_slow_instance_is_cut_off_after_grace_window():
    events, outcomes = await _collect([_worker(0.0), _worker(0.05), _worker(3.0)], grace=0.3)
    assert [o.status for o in outcomes] == [STATUS_DONE, STATUS_DONE, STATUS_TIMEOUT]


async def test_failed_instance_does_not_start_grace_timer():
    events, outcomes = await _collect([_worker(0.0, fail=True), _worker(0.2), _worker(0.3)], grace=0.05)
    assert outcomes[0].status == STATUS_FAILED
    assert [o.status for o in outcomes[1:]] == [STATUS_DONE, STATUS_TIMEOUT] or all(
        o.status == STATUS_DONE for o in outcomes[1:]
    )
    grace_events = [e for e in events if e["event"] == "grace"]
    assert len(grace_events) == 1  # started by the first *successful* instance, not the failure


async def test_all_failures_reported():
    _, outcomes = await _collect([_worker(0.0, fail=True)] * 3, grace=0.1)
    assert all(o.status == STATUS_FAILED for o in outcomes)


async def test_synthesis_messages_only_contain_question_and_drafts():
    api_messages = [
        {"role": "system", "content": "You are Persona."},
        {"role": "user", "content": "old question"},
        {"role": "assistant", "content": "old answer"},
        {"role": "user", "content": [{"type": "text", "text": "new question"}, {"type": "image_url", "image_url": {"url": "x"}}]},
    ]
    msgs = build_synthesis_messages(api_messages, ["draft A", "draft B", "draft C"], token_budget=10_000)
    assert [m["role"] for m in msgs] == ["system", "user"]
    assert msgs[0]["content"] == "You are Persona."
    user = msgs[1]["content"]
    assert "new question" in user and "old question" not in user
    assert all(f"draft {c}" in user for c in "ABC")
    assert "image_url" not in user


async def test_synthesis_drafts_are_trimmed_to_fit_budget():
    msgs = build_synthesis_messages(
        [{"role": "user", "content": "q"}], ["x" * 20_000] * 3, token_budget=3_000,
    )
    assert len(msgs[-1]["content"]) < 60_000
