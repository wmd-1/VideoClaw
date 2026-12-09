"""Tests for backend-only /api/analytics endpoints."""
from __future__ import annotations

import uuid
from types import SimpleNamespace

from core.identity import owner_key as make_owner_key
from db import database
from db.repositories.video_dispatch import VideoDispatchRepo


def test_queue_analytics_requires_admin_and_counts_queued_jobs(client):
    repo = VideoDispatchRepo()
    suffix = uuid.uuid4().hex[:8]
    owner_a = make_owner_key(f"user-a-{suffix}")
    owner_b = make_owner_key(f"user-b-{suffix}")
    owners = [owner_a, owner_b]

    # 非管理员无权访问
    forbidden = client.get("/api/analytics/queue", headers={"X-User-Login-Name": "normal-user"})
    assert forbidden.status_code == 403

    try:
        # user-a：auto 模式 1 个 execution_id 下排队 2 段 + 1 段 running（不计入排队）
        jobs_a = repo.enqueue_batch(
            owner=owner_a,
            batch_id=f"batch-a1-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-a1-{suffix}",
                    "item_id": "seg-1",
                    "source_kind": "workflow",
                    "execution_id": f"exec-a1-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": f"user-a-{suffix}"},
                },
                {
                    "request_key": f"rk-a1-{suffix}",
                    "item_id": "seg-2",
                    "source_kind": "workflow",
                    "execution_id": f"exec-a1-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": f"user-a-{suffix}"},
                },
                {
                    "request_key": f"rk-a1-{suffix}",
                    "item_id": "seg-3",
                    "source_kind": "workflow",
                    "execution_id": f"exec-a1-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": f"user-a-{suffix}"},
                },
            ],
        ).jobs
        repo.set_job_state(job_id=jobs_a[2]["job_id"], state="running", expected_states=("queued",))

        # user-b：manual 模式下 2 个不同 batch_id 共用同一个 execution_id（应合并算 1 个任务）
        repo.enqueue_batch(
            owner=owner_b,
            batch_id=f"batch-b1-1-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-b1-{suffix}",
                    "item_id": "seg-1",
                    "source_kind": "workflow",
                    "execution_id": f"exec-b1-{suffix}",
                    "dispatch_mode": "manual",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": f"user-b-{suffix}"},
                },
            ],
        )
        repo.enqueue_batch(
            owner=owner_b,
            batch_id=f"batch-b1-2-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-b1-{suffix}",
                    "item_id": "seg-2",
                    "source_kind": "workflow",
                    "execution_id": f"exec-b1-{suffix}",
                    "dispatch_mode": "manual",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": f"user-b-{suffix}"},
                },
            ],
        )
        # user-b 另一个独立任务（pool-b）+ 1 个 qualification 测试（应排除）
        repo.enqueue_batch(
            owner=owner_b,
            batch_id=f"batch-b2-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-b2-{suffix}",
                    "item_id": "seg-1",
                    "source_kind": "sandbox",
                    "execution_id": f"exec-b2-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-b",
                    "snapshot_json": {"owner_login": f"user-b-{suffix}"},
                },
            ],
        )
        repo.enqueue_batch(
            owner=owner_b,
            batch_id=f"batch-qual-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-qual-{suffix}",
                    "item_id": "diag",
                    "source_kind": "qualification",
                    "execution_id": f"exec-qual-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-b",
                    "snapshot_json": {"owner_login": f"user-b-{suffix}"},
                },
            ],
        )

        resp = client.get("/api/analytics/queue", headers={"X-User-Login-Name": "admin"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["queued_users"] == 2
        assert body["queued_tasks"] == 3
        assert body["queued_segments"] == 5
        by_profile = {row["profile_id"]: row for row in body["by_profile"]}
        assert by_profile["pool-a"] == {
            "profile_id": "pool-a",
            "queued_users": 2,
            "queued_tasks": 2,
            "queued_segments": 4,
        }
        assert by_profile["pool-b"] == {
            "profile_id": "pool-b",
            "queued_users": 1,
            "queued_tasks": 1,
            "queued_segments": 1,
        }
    finally:
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM video_dispatch_jobs WHERE owner = ANY(%s)", (owners,))


def test_running_analytics_aggregates_active_users_and_excludes_pure_queued_or_done(client, monkeypatch):
    repo = VideoDispatchRepo()
    suffix = uuid.uuid4().hex[:8]
    login_active = f"alice-{suffix}"
    login_queued_only = f"bob-{suffix}"
    login_done_only = f"carol-{suffix}"
    owner_active = make_owner_key(login_active)
    owner_queued = make_owner_key(login_queued_only)
    owner_done = make_owner_key(login_done_only)
    owners = [owner_active, owner_queued, owner_done]

    assert client.get("/api/analytics/running", headers={"X-User-Login-Name": "normal"}).status_code == 403

    try:
        # alice 任务 1（正在运行）：3 段 -> 1 succeeded, 1 running, 1 queued
        t1 = repo.enqueue_batch(
            owner=owner_active,
            batch_id=f"b-a1-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-a1-{suffix}",
                    "item_id": f"seg-{i}",
                    "source_kind": "workflow",
                    "source_id": f"session-a1-{suffix}",
                    "execution_id": f"exec-a1-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": login_active},
                }
                for i in range(1, 4)
            ],
        ).jobs
        repo.set_job_state(job_id=t1[0]["job_id"], state="succeeded", expected_states=("queued",))
        repo.set_job_state(job_id=t1[1]["job_id"], state="running", expected_states=("queued",))

        # alice 任务 2（已全部完成，不应计入当前运行状态）
        t2 = repo.enqueue_batch(
            owner=owner_active,
            batch_id=f"b-a2-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-a2-{suffix}",
                    "item_id": "seg-1",
                    "source_kind": "workflow",
                    "execution_id": f"exec-a2-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": login_active},
                }
            ],
        ).jobs
        repo.set_job_state(job_id=t2[0]["job_id"], state="succeeded", expected_states=("queued",))

        # bob：纯排队任务（未开始任何段，不应出现在 /running，属于 /queue）
        repo.enqueue_batch(
            owner=owner_queued,
            batch_id=f"b-b1-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-b1-{suffix}",
                    "item_id": "seg-1",
                    "source_kind": "workflow",
                    "execution_id": f"exec-b1-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": login_queued_only},
                }
            ],
        )

        # carol：全部完成（不应出现在 /running）
        t_carol = repo.enqueue_batch(
            owner=owner_done,
            batch_id=f"b-c1-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-c1-{suffix}",
                    "item_id": "seg-1",
                    "source_kind": "sandbox",
                    "execution_id": f"exec-c1-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": login_done_only},
                }
            ],
        ).jobs
        repo.set_job_state(job_id=t_carol[0]["job_id"], state="succeeded", expected_states=("queued",))

        monkeypatch.setattr(
            "core.video_dispatch_runtime.get_dispatch_runtime",
            lambda: SimpleNamespace(
                generation=SimpleNamespace(
                    waiting_job_ids=lambda: frozenset({t1[1]["job_id"]})
                )
            ),
        )
        resp = client.get("/api/analytics/running", headers={"X-User-Login-Name": "admin"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["running_users"] == 1
        assert body["users"] == [
            {
                "owner": owner_active,
                "username": login_active,
                "total_tasks": 1,
                "total_segments": 3,
                "completed_segments": 1,
                "running_segments": 1,
                "queued_segments": 1,
                "failed_segments": 0,
                "cancelled_segments": 0,
                "stalled_segments": 0,
                "quarantined_segments": 0,
                "postprocess_segments": 0,
                "orphaned_segments": 0,
            }
        ]
        assert body["batches"] == [
            {
                "owner": owner_active,
                "username": login_active,
                "source_kind": "workflow",
                "source_id": f"session-a1-{suffix}",
                "task_id": f"exec-a1-{suffix}",
                "total_segments": 3,
                "completed_segments": 1,
                "running_segments": 1,
                "queued_segments": 1,
                "failed_segments": 0,
                "cancelled_segments": 0,
                "stalled_segments": 0,
                "quarantined_segments": 0,
                "postprocess_segments": 0,
                "orphaned_segments": 0,
            }
        ]
    finally:
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM video_dispatch_jobs WHERE owner = ANY(%s)", (owners,))


def test_running_analytics_classifies_orphaned_unknown_without_waiter(client):
    repo = VideoDispatchRepo()
    suffix = uuid.uuid4().hex[:8]
    login = f"dave-{suffix}"
    owner = make_owner_key(login)
    session_id = f"session-orphan-{suffix}"
    try:
        job = repo.enqueue_batch(
            owner=owner,
            batch_id=f"b-d1-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-d1-{suffix}",
                    "item_id": "seg-1",
                    "source_kind": "workflow",
                    "source_id": session_id,
                    "execution_id": f"exec-d1-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": login},
                }
            ],
        ).jobs[0]
        repo.set_job_state(job_id=job["job_id"], state="unknown", expected_states=("queued",))

        resp = client.get("/api/analytics/running", headers={"X-User-Login-Name": "admin"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["running_users"] == 0
        assert body["users"] == [
            {
                "owner": owner,
                "username": login,
                "total_tasks": 1,
                "total_segments": 1,
                "completed_segments": 0,
                "running_segments": 0,
                "queued_segments": 0,
                "failed_segments": 0,
                "cancelled_segments": 0,
                "stalled_segments": 1,
                "quarantined_segments": 0,
                "postprocess_segments": 0,
                "orphaned_segments": 1,
            }
        ]
        assert body["batches"] == [
            {
                "owner": owner,
                "username": login,
                "source_kind": "workflow",
                "source_id": session_id,
                "task_id": f"exec-d1-{suffix}",
                "total_segments": 1,
                "completed_segments": 0,
                "running_segments": 0,
                "queued_segments": 0,
                "failed_segments": 0,
                "cancelled_segments": 0,
                "stalled_segments": 1,
                "quarantined_segments": 0,
                "postprocess_segments": 0,
                "orphaned_segments": 1,
            }
        ]
    finally:
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM video_dispatch_jobs WHERE owner = %s", (owner,))


def test_running_analytics_keeps_background_waiter_as_running(client, monkeypatch):
    repo = VideoDispatchRepo()
    suffix = uuid.uuid4().hex[:8]
    login = f"erin-{suffix}"
    owner = make_owner_key(login)
    session_id = f"session-bg-{suffix}"
    try:
        jobs = repo.enqueue_batch(
            owner=owner,
            batch_id=f"b-e1-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-e1-{suffix}",
                    "item_id": f"seg-{i}",
                    "source_kind": "workflow",
                    "source_id": session_id,
                    "execution_id": f"exec-e1-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": login},
                }
                for i in (1, 2)
            ],
        ).jobs
        # 后台重新生成持有 seg-1，seg-2 已无等待方；同一会话下两类必须分开。
        repo.set_job_state(job_id=jobs[0]["job_id"], state="running", expected_states=("queued",))
        repo.set_job_state(job_id=jobs[1]["job_id"], state="unknown", expected_states=("queued",))
        monkeypatch.setattr(
            "core.video_dispatch_runtime.get_dispatch_runtime",
            lambda: SimpleNamespace(
                generation=SimpleNamespace(
                    waiting_job_ids=lambda: frozenset({jobs[0]["job_id"]})
                )
            ),
        )

        resp = client.get("/api/analytics/running", headers={"X-User-Login-Name": "admin"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["running_users"] == 1
        assert body["batches"] == [
            {
                "owner": owner,
                "username": login,
                "source_kind": "workflow",
                "source_id": session_id,
                "task_id": f"exec-e1-{suffix}",
                "total_segments": 2,
                "completed_segments": 0,
                "running_segments": 1,
                "queued_segments": 0,
                "failed_segments": 0,
                "cancelled_segments": 0,
                "stalled_segments": 1,
                "quarantined_segments": 0,
                "postprocess_segments": 0,
                "orphaned_segments": 1,
            }
        ]
    finally:
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM video_dispatch_jobs WHERE owner = %s", (owner,))


def test_usage_analytics_by_date_counts_videos_and_segments(client):
    from datetime import datetime, timedelta

    repo = VideoDispatchRepo()
    suffix = uuid.uuid4().hex[:8]
    emp_a = f"E1001-{suffix}"
    emp_b = f"E1002-{suffix}"
    owner_a = make_owner_key(emp_a)
    owner_b = make_owner_key(emp_b)
    owners = [owner_a, owner_b]

    assert client.get("/api/analytics/usage", headers={"X-User-Login-Name": "normal"}).status_code == 403
    assert client.get(
        "/api/analytics/usage?date=bad-date", headers={"X-User-Login-Name": "admin"}
    ).status_code == 400
    assert client.get(
        "/api/analytics/usage?start_date=2026-12-10&end_date=2026-12-01",
        headers={"X-User-Login-Name": "admin"},
    ).status_code == 400

    today = datetime.now().astimezone().date()
    yesterday = today - timedelta(days=1)
    yesterday_ms = int(
        datetime(
            yesterday.year,
            yesterday.month,
            yesterday.day,
            12,
            0,
            0,
            tzinfo=datetime.now().astimezone().tzinfo,
        ).timestamp()
        * 1000
    )

    try:
        # emp_a 今天完成 2 份视频（共 3 段）+ 1 段 failed（不应计入）
        b1 = repo.enqueue_batch(
            owner=owner_a,
            batch_id=f"u-a1-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-ua1-{suffix}",
                    "item_id": f"seg-{i}",
                    "source_kind": "workflow",
                    "execution_id": f"exec-ua1-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": emp_a},
                }
                for i in range(1, 4)
            ],
        ).jobs
        repo.set_job_state(job_id=b1[0]["job_id"], state="succeeded", expected_states=("queued",))
        repo.set_job_state(job_id=b1[1]["job_id"], state="succeeded", expected_states=("queued",))
        repo.set_job_state(job_id=b1[2]["job_id"], state="failed", expected_states=("queued",))

        b2 = repo.enqueue_batch(
            owner=owner_a,
            batch_id=f"u-a2-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-ua2-{suffix}",
                    "item_id": "seg-1",
                    "source_kind": "sandbox",
                    "execution_id": f"exec-ua2-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": emp_a},
                }
            ],
        ).jobs
        repo.set_job_state(job_id=b2[0]["job_id"], state="succeeded", expected_states=("queued",))

        # emp_b 昨天完成 1 份视频（1 段），今天查询不应计入
        b3 = repo.enqueue_batch(
            owner=owner_b,
            batch_id=f"u-b1-{suffix}",
            jobs=[
                {
                    "request_key": f"rk-ub1-{suffix}",
                    "item_id": "seg-1",
                    "source_kind": "workflow",
                    "execution_id": f"exec-ub1-{suffix}",
                    "dispatch_mode": "auto",
                    "profile_id": "pool-a",
                    "snapshot_json": {"owner_login": emp_b},
                }
            ],
        ).jobs
        repo.set_job_state(job_id=b3[0]["job_id"], state="succeeded", expected_states=("queued",))
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE video_dispatch_jobs SET accepted_at = %s WHERE job_id = %s",
                        (yesterday_ms, b3[0]["job_id"]),
                    )

        today_resp = client.get(
            f"/api/analytics/usage?date={today.isoformat()}",
            headers={"X-User-Login-Name": "admin"},
        )
        assert today_resp.status_code == 200, today_resp.text
        body = today_resp.json()
        assert body["start_date"] == today.isoformat()
        assert body["end_date"] == today.isoformat()
        assert body["total_users"] == 1
        assert body["total_videos"] == 2
        assert body["total_segments"] == 3
        assert body["users"] == [
            {"employee_id": emp_a, "video_count": 2, "segment_count": 3}
        ]

        range_resp = client.get(
            f"/api/analytics/usage?start_date={yesterday.isoformat()}&end_date={today.isoformat()}",
            headers={"X-User-Login-Name": "admin"},
        )
        assert range_resp.status_code == 200, range_resp.text
        range_body = range_resp.json()
        assert range_body["total_users"] == 2
        assert range_body["total_videos"] == 3
        assert range_body["total_segments"] == 4
    finally:
        with database.get_pool().connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM video_dispatch_jobs WHERE owner = ANY(%s)", (owners,))
