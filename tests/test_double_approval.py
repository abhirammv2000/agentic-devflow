"""Two approvals for the same pause, sent at the same moment, for example a double click or two
reviewers. Only one may resume the run, or the approved tool runs twice. No model and no network."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("ANTHROPIC_API_KEY", "sk-ant-placeholder-for-tests")

from fastapi import HTTPException  # noqa: E402

from orchestrator import app as app_module  # noqa: E402
from orchestrator.store import STATUS_AWAITING_APPROVAL, STATUS_COMPLETED, RunStore  # noqa: E402


class SlowEngine:
    """Resumes like the real engine: the approved tool takes a moment, then the run is saved."""

    def __init__(self, store: RunStore) -> None:
        self.store = store
        self.tool_runs = 0

    async def resume(self, run, decisions, reviewer="human", note=""):
        self.tool_runs += 1
        await asyncio.sleep(0.05)
        run.status = STATUS_COMPLETED
        run.pending = None
        self.store.save(run)
        return run


@pytest.fixture
def paused(tmp_path, monkeypatch):
    store = RunStore(tmp_path / "runs")
    engine = SlowEngine(store)
    monkeypatch.setattr(app_module, "run_store", store)
    monkeypatch.setattr(app_module, "engine", engine)
    run = store.create("review_pr", {"repo": "a/b", "number": 1}, "semi")
    run.status = STATUS_AWAITING_APPROVAL
    run.pending = {"calls": [], "approvals": [
        {"tool_use_id": "t1", "tool": "gh_review_pull_request", "tier": "publish", "reason": "x", "arguments": "{}"}]}
    store.save(run)
    return run, engine


def approve(run_id, **fields):
    req = app_module.ApprovalRequest(**({"approve_all": True, "reviewer": "r"} | fields))
    return app_module.approve(run_id, req)


async def approve_twice(run_id):
    return await asyncio.gather(approve(run_id), approve(run_id), return_exceptions=True)


def test_two_approvals_at_once_run_the_tool_once(paused):
    run, engine = paused

    results = asyncio.run(approve_twice(run.id))

    assert engine.tool_runs == 1
    refused = [r for r in results if isinstance(r, HTTPException)]
    assert len(refused) == 1
    assert refused[0].status_code == 409
    assert app_module.run_store.load(run.id).status == STATUS_COMPLETED


def test_an_approval_after_the_resume_finished_is_refused(paused):
    run, engine = paused

    asyncio.run(approve(run.id))
    with pytest.raises(HTTPException) as second:
        asyncio.run(approve(run.id))

    assert second.value.status_code == 409
    assert engine.tool_runs == 1


def test_a_refused_approval_does_not_keep_the_run_claimed(paused):
    run, engine = paused

    with pytest.raises(HTTPException) as bad:
        asyncio.run(approve(run.id, approve_all=False, decisions={"not-a-pending-call": True}))
    asyncio.run(approve(run.id))

    assert bad.value.status_code == 422
    assert engine.tool_runs == 1
