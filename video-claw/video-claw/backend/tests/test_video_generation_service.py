"""受管生成授权：伪造、过期、目标不匹配均拒绝。"""
from __future__ import annotations

import dataclasses

import pytest

from core.video_generation_service import (
    BatchHandle,
    DispatchGrant,
    GrantError,
    GrantService,
    VideoGenerationService,
)


def _grant(service: GrantService, now: float = 100.0):
    return service.issue(
        job_id="job-1",
        attempt_id="attempt-1",
        instance_id="sglang-01",
        resource_key="gpu-01",
        ttl_seconds=3,
        now=now,
    )


def test_valid_grant_is_accepted():
    service = GrantService(b"secret")
    grant = _grant(service)
    service.require(
        grant,
        job_id="job-1",
        instance_id="sglang-01",
        resource_key="gpu-01",
        now=101,
    )


def test_forged_tampered_or_expired_grant_is_rejected():
    service = GrantService(b"secret")
    grant = _grant(service)
    with pytest.raises(GrantError):
        service.require(None, job_id="job-1", instance_id="sglang-01", resource_key="gpu-01")
    with pytest.raises(GrantError):
        service.require(
            dataclasses.replace(grant, resource_key="gpu-02"),
            job_id="job-1",
            instance_id="sglang-01",
            resource_key="gpu-02",
            now=101,
        )
    with pytest.raises(GrantError):
        service.require(
            grant,
            job_id="job-2",
            instance_id="sglang-01",
            resource_key="gpu-01",
            now=101,
        )
    with pytest.raises(GrantError):
        service.require(
            grant,
            job_id="job-1",
            instance_id="sglang-01",
            resource_key="gpu-01",
            now=200,
        )


def test_user_constructed_dataclass_cannot_forge_signature():
    service = GrantService(b"secret")
    forged = DispatchGrant(
        job_id="job-1",
        attempt_id="attempt-1",
        instance_id="sglang-01",
        resource_key="gpu-01",
        expires_at=200,
        nonce="no",
        signature="0" * 64,
    )
    with pytest.raises(GrantError):
        service.require(
            forged,
            job_id="job-1",
            instance_id="sglang-01",
            resource_key="gpu-01",
            now=100,
        )

def test_wait_retries_while_dispatch_ledger_unavailable(monkeypatch):
    import core.video_generation_service as vgs
    from core.video_dispatch_service import DispatchUnavailable

    monkeypatch.setattr(vgs, "_LEDGER_BACKOFF_BASE", 0.01)
    monkeypatch.setattr(vgs, "_LEDGER_BACKOFF_MAX", 0.05)

    class Dispatch:
        def __init__(self):
            self.polls = 0
            self.cancelled = []

        def get_job(self, job_id):
            self.polls += 1
            if self.polls <= 2:
                raise DispatchUnavailable("调度账本不可用：server closed the connection")
            return {
                "job_id": job_id,
                "state": "succeeded",
                "result_json": {"download": {"save_path": "/tmp/out.mp4"}},
            }

        def cancel_job(self, job_id, transport_factory=None):
            self.cancelled.append(job_id)
            raise DispatchUnavailable("调度账本不可用：server closed the connection")

    dispatch = Dispatch()
    handle = BatchHandle(batch_id="b", owner="u", job_ids={"seg": "job-1"})
    results = VideoGenerationService(dispatch, poll_interval=0.01).wait(handle, timeout=1)
    assert results["seg"]["state"] == "succeeded"
    assert dispatch.cancelled == []
    assert dispatch.polls >= 3


def test_wait_ledger_backoff_skips_siblings_and_resets_on_success(monkeypatch):
    import time

    import core.video_generation_service as vgs
    from core.video_dispatch_service import DispatchUnavailable

    sleeps = []

    class FakeTime:
        monotonic = staticmethod(time.monotonic)

        @staticmethod
        def sleep(seconds):
            sleeps.append(seconds)

    monkeypatch.setattr(vgs, "time", FakeTime)

    class Dispatch:
        def __init__(self):
            self.calls = []
            self.cancelled = []

        def get_job(self, job_id):
            self.calls.append(job_id)
            if job_id == "job-a":
                if self.calls.count("job-a") <= 2:
                    raise DispatchUnavailable("ledger down")
                return {"job_id": job_id, "state": "succeeded", "result_json": {}}
            if job_id == "job-b":
                if self.calls.count("job-b") == 1:
                    raise DispatchUnavailable("ledger down")
                return {"job_id": job_id, "state": "succeeded", "result_json": {}}
            return {"job_id": job_id, "state": "succeeded", "result_json": {}}

        def cancel_job(self, job_id, transport_factory=None):
            self.cancelled.append(job_id)
            return {}

    dispatch = Dispatch()
    handle = BatchHandle(batch_id="b", owner="u", job_ids={"a": "job-a", "b": "job-b"})
    results = VideoGenerationService(dispatch, poll_interval=0.2).wait(handle, timeout=100)
    assert results["a"]["state"] == "succeeded"
    assert results["b"]["state"] == "succeeded"
    assert dispatch.cancelled == []
    # 第一轮 job-a 失败后跳过 job-b；退避 0.5 → 1.0；
    # job-a 成功后复位，job-b 失败重新从 0.5 起退避。
    assert dispatch.calls == ["job-a", "job-a", "job-a", "job-b", "job-b"]
    assert sleeps == [0.5, 1.0, 0.5]


def test_wait_timeout_during_dispatch_outage_uses_last_state():
    from core.video_dispatch_service import DispatchUnavailable

    class Dispatch:
        def get_job(self, job_id):
            raise DispatchUnavailable("调度账本不可用：server closed the connection")

        def cancel_job(self, job_id, transport_factory=None):
            raise DispatchUnavailable("调度账本不可用：server closed the connection")

    handle = BatchHandle(batch_id="b", owner="u", job_ids={"seg": "job-1"})
    results = VideoGenerationService(Dispatch(), poll_interval=0.01).wait(handle, timeout=0.03)
    assert results["seg"]["state"] == "failed"
    assert results["seg"]["error"]["error_code"] == "queue_timeout"


def test_wait_unknown_returns_failed_without_releasing_slot():
    class Dispatch:
        def get_job(self, job_id):
            return {
                "job_id": job_id,
                "state": "unknown",
                "error_json": {"error_code": "dispatch_unknown"},
            }

        def cancel_job(self, job_id):
            return {}

    handle = BatchHandle(batch_id="b", owner="u", job_ids={"seg": "job-1"})
    results = VideoGenerationService(Dispatch(), poll_interval=0.01).wait(
        handle, timeout=1
    )
    assert results["seg"]["state"] == "failed"
    assert results["seg"]["error"]["error_code"] == "dispatch_unknown"


def test_wait_timeout_reports_needs_reconciliation():
    class Dispatch:
        def get_job(self, job_id):
            return {"job_id": job_id, "state": "reconciling"}

        def cancel_job(self, job_id):
            return {}

    handle = BatchHandle(batch_id="b", owner="u", job_ids={"seg": "job-1"})
    results = VideoGenerationService(Dispatch(), poll_interval=0.01).wait(
        handle, timeout=0.05
    )
    assert results["seg"]["state"] == "failed"
    assert results["seg"]["error"]["error_code"] == "needs_reconciliation"


def test_wait_returns_published_canonical_from_job_result():
    class Dispatch:
        def get_job(self, job_id):
            return {
                "job_id": job_id,
                "state": "succeeded",
                "result_json": {
                    "download": {"save_path": "/work/out.mp4"},
                    "published": {"published": [{"public_path": "_media/out.mp4"}]},
                },
            }

        def cancel_job(self, job_id):
            return {}

    handle = BatchHandle(batch_id="b", owner="u", job_ids={"seg": "job-1"})
    events = []
    results = VideoGenerationService(Dispatch(), poll_interval=0.01).wait(
        handle, on_event=events.append, timeout=1
    )
    assert results["seg"]["save_path"] == "/work/out.mp4"
    assert results["seg"]["published"]["published"][0]["public_path"] == "_media/out.mp4"
    assert results["seg"]["published_paths"] == ["_media/out.mp4"]
    assert events[-1]["published"]["published"][0]["public_path"] == "_media/out.mp4"
    assert events[-1]["published_paths"] == ["_media/out.mp4"]


def test_wait_immediate_quarantine_cancels_and_returns_needs_reconciliation():
    cancelled = []

    class Dispatch:
        def get_job(self, job_id):
            return {"job_id": job_id, "state": "unknown", "error_json": {}}

        def job_quarantine_reason(self, job_id):
            return "engine_drain_unconfirmed"

        def cancel_job(self, job_id, transport_factory=None):
            cancelled.append((job_id, transport_factory))
            return {}

    marker = object()
    handle = BatchHandle(batch_id="b", owner="u", job_ids={"seg": "job-1"})
    results = VideoGenerationService(Dispatch(), transport_factory=marker).wait(
        handle, timeout=1
    )
    assert results["seg"]["state"] == "failed"
    assert results["seg"]["error"]["error_code"] == "needs_reconciliation"
    assert results["seg"]["error"]["quarantine_reason"] == "engine_drain_unconfirmed"
    assert cancelled == [("job-1", marker)]


def test_wait_heartbeat_stale_keeps_waiting_for_remote_result():
    class Dispatch:
        def __init__(self):
            self.polls = 0

        def get_job(self, job_id):
            self.polls += 1
            if self.polls < 3:
                return {"job_id": job_id, "state": "unknown", "error_json": {}}
            return {"job_id": job_id, "state": "succeeded", "result_json": {}}

        def job_quarantine_reason(self, job_id):
            return "heartbeat_stale"

        def cancel_job(self, job_id, transport_factory=None):
            return {}

    handle = BatchHandle(batch_id="b", owner="u", job_ids={"seg": "job-1"})
    results = VideoGenerationService(Dispatch(), poll_interval=0.01).wait(
        handle, timeout=1
    )
    assert results["seg"]["state"] == "succeeded"


def test_wait_timeout_uses_last_job_state_for_error_code():
    class Dispatch:
        def get_job(self, job_id):
            state = {"queued": "queued", "running": "running", "unknown": "unknown"}[job_id]
            return {"job_id": job_id, "state": state, "error_json": {}}

        def cancel_job(self, job_id, transport_factory=None):
            return {}

    handle = BatchHandle(
        batch_id="b",
        owner="u",
        job_ids={"q": "queued", "r": "running", "u": "unknown"},
    )
    results = VideoGenerationService(Dispatch(), poll_interval=0.01).wait(
        handle, timeout=0
    )
    assert results["q"]["error"]["error_code"] == "queue_timeout"
    assert results["r"]["error"]["error_code"] == "generation_timeout"
    assert results["u"]["error"]["error_code"] == "needs_reconciliation"


def test_wait_registers_waiter_and_clears_after_return():
    import threading
    import time

    class Dispatch:
        def get_job(self, job_id):
            return {"job_id": job_id, "state": "queued"}

        def cancel_job(self, job_id, transport_factory=None):
            return {}

    service = VideoGenerationService(Dispatch(), poll_interval=0.01)
    handle = BatchHandle(batch_id="b", owner="u", job_ids={"seg": "job-1"})
    thread = threading.Thread(target=lambda: service.wait(handle, timeout=0.2))
    thread.start()
    time.sleep(0.05)
    assert service.has_waiter("job-1")
    thread.join(1)
    assert not service.has_waiter("job-1")


def test_wait_registry_tracks_foreground_and_background_waits():
    import threading
    import time

    class Dispatch:
        def get_job(self, job_id):
            return {"job_id": job_id, "state": "queued"}

        def cancel_job(self, job_id, transport_factory=None):
            return {}

    service = VideoGenerationService(Dispatch(), poll_interval=0.01)
    foreground = BatchHandle(batch_id="fg", owner="u", job_ids={"seg": "job-fg"})
    background = BatchHandle(batch_id="bg", owner="u", job_ids={"seg": "job-bg"})
    threads = [
        threading.Thread(target=lambda: service.wait(foreground, timeout=0.2)),
        threading.Thread(target=lambda: service.wait(background, timeout=0.2)),
    ]
    for thread in threads:
        thread.start()
    deadline = time.time() + 1
    while time.time() < deadline and not {"job-fg", "job-bg"} <= service.waiting_job_ids():
        time.sleep(0.01)
    # 前台执行与后台重新生成的等待都经由 wait()，注册表一视同仁。
    assert service.waiting_job_ids() == frozenset({"job-fg", "job-bg"})
    for thread in threads:
        thread.join(1)
    assert service.waiting_job_ids() == frozenset()


def test_wait_only_cancels_its_own_pending_jobs():
    import threading
    import time

    cancelled = []

    class Dispatch:
        def get_job(self, job_id):
            return {"job_id": job_id, "state": "queued"}

        def cancel_job(self, job_id, transport_factory=None):
            cancelled.append(job_id)
            return {}

    service = VideoGenerationService(Dispatch(), poll_interval=0.01)
    background = BatchHandle(batch_id="bg", owner="u", job_ids={"seg": "job-bg"})
    foreground = BatchHandle(batch_id="fg", owner="u", job_ids={"seg": "job-fg"})
    background_thread = threading.Thread(
        target=lambda: service.wait(background, timeout=0.3)
    )
    background_thread.start()
    deadline = time.time() + 1
    while time.time() < deadline and not service.has_waiter("job-bg"):
        time.sleep(0.01)

    service.wait(foreground, timeout=0)
    # 前台结束只取消本次执行的作业，不按会话取消后台重新生成。
    assert cancelled == ["job-fg"]
    assert service.has_waiter("job-bg")
    background_thread.join(1)
    assert cancelled == ["job-fg", "job-bg"]


def test_submit_freezes_normalized_parameters_into_final_request():
    from types import SimpleNamespace
    from core.identity import owner_key
    from core.video_generation_service import BatchVideoItem

    submitted = []

    class Dispatch:
        def enqueue_batch(self, **kwargs):
            submitted.extend(kwargs["jobs"])
            return SimpleNamespace(jobs=[{"item_id": "video", "job_id": "job-1", "batch_id": "batch"}])

    contract = SimpleNamespace(
        mode="first_frame", revision=1, selection_source="user",
        recommendation_reason="none", profile_id="p1",
        parameters={"duration": 8, "ratio": "16:9", "resolution": "720P", "fps": 24, "short_edge": 720},
        contract={"task": "fl2va"},
    )
    VideoGenerationService(Dispatch()).submit(
        owner=owner_key("alice"), owner_login="alice", session_id="source",
        execution_id="execution", batch_id="batch", members=["i1"],
        contract=contract, items=[BatchVideoItem(item_id="video", prompt="p", save_path="/tmp/out.mp4")],
    )
    request = submitted[0]["snapshot_json"]["request"]
    assert request["duration"] == 8
    assert request["video_ratio"] == "16:9"
    assert request["resolution"] == "720P"
    assert request["fps"] == 24
    assert request["short_edge"] == 720


@pytest.mark.parametrize("overrides, error", [
    ({"owner_login": ""}, PermissionError),
    ({"owner": "another-owner"}, PermissionError),
    ({"source_kind": "arbitrary-domain"}, ValueError),
    ({"publish_policy": "sandbox_record"}, ValueError),
])
def test_submit_rejects_untrusted_identity_source_or_publication(overrides, error):
    from types import SimpleNamespace
    from core.identity import owner_key

    submitted = []
    dispatch = SimpleNamespace(enqueue_batch=lambda **kwargs: submitted.append(kwargs))
    values = {
        "owner": owner_key("alice"), "owner_login": "alice", "session_id": "source",
        "execution_id": "execution", "batch_id": "batch", "members": [], "items": [],
        "contract": SimpleNamespace(mode="first_frame", revision=1, selection_source="user",
                                    recommendation_reason="none", parameters={}, profile_id="p1"),
    }
    values.update(overrides)
    with pytest.raises(error):
        VideoGenerationService(dispatch).submit(**values)
    assert submitted == []
