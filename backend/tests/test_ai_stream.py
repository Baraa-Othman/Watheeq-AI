"""The progress stream must end even when the analysis ran on another server instance."""

import asyncio
import json

import pytest

from app.api import ai_analysis
from app.services.ai.events import EventBroker


async def _collect(claim_id: str) -> list[dict]:
    resp = await ai_analysis.stream_analysis(claim_id, examiner={"uid": "examiner"})
    return [json.loads(chunk) async for chunk in resp.body_iterator]


@pytest.fixture
def env(monkeypatch):
    """Fast polling, a fresh broker and an in-memory claim document."""
    claims: dict[str, dict] = {}
    broker = EventBroker()
    monkeypatch.setattr(ai_analysis, "broker", broker)
    monkeypatch.setattr(ai_analysis, "_STREAM_POLL_SECONDS", 0.05)
    monkeypatch.setattr(ai_analysis, "_STREAM_GRACE_SECONDS", 0)
    monkeypatch.setattr(ai_analysis.settings, "ANALYSIS_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(ai_analysis.store, "get_claim", lambda cid: dict(claims[cid]) if cid in claims else None)
    return claims, broker


def test_events_from_same_instance_are_streamed(env):
    claims, broker = env
    claims["c1"] = {}

    async def run():
        task = asyncio.create_task(_collect("c1"))
        await asyncio.sleep(0.1)
        broker.publish("c1", {"type": "step", "step": "llm_analysis"})
        broker.publish("c1", {"type": "complete", "data": {"coverage_decision": "covered"}})
        return await task

    events = asyncio.run(run())
    assert [e["type"] for e in events] == ["open", "step", "complete"]


def test_result_saved_by_another_instance_completes_the_stream(env):
    claims, _ = env
    claims["c2"] = {}

    async def run():
        task = asyncio.create_task(_collect("c2"))
        await asyncio.sleep(0.1)
        claims["c2"] = {"aiDecision": "not_covered", "aiCompletedAt": 1000.0, "aiRejectionReasons": ["Name mismatch"]}
        return await task

    events = asyncio.run(run())
    assert events[-1]["type"] == "complete"
    assert events[-1]["data"]["coverage_decision"] == "not_covered"
    assert events[-1]["data"]["rejection_reasons"] == ["Name mismatch"]


def test_old_result_on_retry_is_ignored_and_stream_times_out(env):
    claims, _ = env
    claims["c3"] = {"aiDecision": "covered", "aiCompletedAt": 500.0}  # result from before the retry

    events = asyncio.run(_collect("c3"))
    assert [e["type"] for e in events] == ["open", "error"]
    assert "Reload" in events[-1]["message"]
