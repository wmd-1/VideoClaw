"""Read-only analytics queries over existing dispatch and business tables."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List

from db.database import transaction


_RUNNING_COUNT_FIELDS = (
    "total_segments",
    "completed_segments",
    "running_segments",
    "queued_segments",
    "failed_segments",
    "cancelled_segments",
    "stalled_segments",
    "quarantined_segments",
    "postprocess_segments",
    "orphaned_segments",
)


class AnalyticsRepo:
    def usage_by_date(self, *, start_ms: int, end_ms: int) -> Dict[str, Any]:
        """按时间区间 [start_ms, end_ms) 统计各用户生成量：工号、生成视频份数、生成视频段数。"""
        with transaction() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        j.owner,
                        COALESCE(MAX(NULLIF(j.snapshot_json->>'owner_login', '')), j.owner) AS employee_id,
                        COUNT(DISTINCT COALESCE(NULLIF(j.execution_id, ''), j.batch_id))    AS video_count,
                        COUNT(*)                                                            AS segment_count
                    FROM video_dispatch_jobs j
                    LEFT JOIN (
                        SELECT job_id, MAX(finished_at) AS finished_at
                        FROM video_dispatch_attempts
                        GROUP BY job_id
                    ) a ON a.job_id = j.job_id
                    WHERE j.state = 'succeeded'
                      AND j.source_kind <> 'qualification'
                      AND COALESCE(a.finished_at, j.accepted_at) >= %s
                      AND COALESCE(a.finished_at, j.accepted_at) < %s
                    GROUP BY j.owner
                    ORDER BY segment_count DESC, video_count DESC, employee_id ASC
                    """,
                    (int(start_ms), int(end_ms)),
                )
                users: List[Dict[str, Any]] = [
                    {
                        "employee_id": str(row["employee_id"]),
                        "video_count": int(row["video_count"] or 0),
                        "segment_count": int(row["segment_count"] or 0),
                    }
                    for row in cur.fetchall()
                ]
        return {
            "total_users": len(users),
            "total_videos": sum(item["video_count"] for item in users),
            "total_segments": sum(item["segment_count"] for item in users),
            "users": users,
        }

    def queue_summary(self) -> Dict[str, Any]:
        """统计当前排队队列：排队人数、排队任务数（按 execution_id 兜底 batch_id）、排队视频段数及按池拆分。"""
        with transaction() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        COUNT(DISTINCT owner) AS queued_users,
                        COUNT(DISTINCT COALESCE(NULLIF(execution_id, ''), batch_id)) AS queued_tasks,
                        COUNT(*) AS queued_segments
                    FROM video_dispatch_jobs
                    WHERE state = 'queued'
                      AND source_kind <> 'qualification'
                    """
                )
                total = cur.fetchone() or {}
                cur.execute(
                    """
                    SELECT
                        COALESCE(profile_id, '') AS profile_id,
                        COUNT(DISTINCT owner) AS queued_users,
                        COUNT(DISTINCT COALESCE(NULLIF(execution_id, ''), batch_id)) AS queued_tasks,
                        COUNT(*) AS queued_segments
                    FROM video_dispatch_jobs
                    WHERE state = 'queued'
                      AND source_kind <> 'qualification'
                    GROUP BY COALESCE(profile_id, '')
                    ORDER BY queued_segments DESC, profile_id ASC
                    """
                )
                by_profile: List[Dict[str, Any]] = [
                    {
                        "profile_id": str(row["profile_id"]),
                        "queued_users": int(row["queued_users"] or 0),
                        "queued_tasks": int(row["queued_tasks"] or 0),
                        "queued_segments": int(row["queued_segments"] or 0),
                    }
                    for row in cur.fetchall()
                ]
        return {
            "queued_users": int(total.get("queued_users") or 0),
            "queued_tasks": int(total.get("queued_tasks") or 0),
            "queued_segments": int(total.get("queued_segments") or 0),
            "by_profile": by_profile,
        }

    def running_summary(self, *, waiting_job_ids: Iterable[str] = ()) -> Dict[str, Any]:
        """统计当前运行状态：按会话批次区分 running 与 orphaned，并返回独立标记。

        running/orphaned 以调用方传入的等待方注册表为准：仍有 wait 持有的已派发
        未终态作业计入 running；没有等待方的计入 orphaned，不冒充运行中。
        quarantined/stalled/postprocess/cancelled 是独立标记，可与前两者并存。
        """
        waiting = sorted({str(job_id) for job_id in waiting_job_ids})
        with transaction() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        j.owner,
                        COALESCE(MAX(NULLIF(j.snapshot_json->>'owner_login', '')), j.owner) AS username,
                        j.source_kind,
                        COALESCE(j.source_id, '') AS source_id,
                        COALESCE(NULLIF(j.execution_id, ''), j.batch_id) AS task_id,
                        COUNT(*) AS total_segments,
                        COUNT(*) FILTER (WHERE j.state = 'succeeded') AS completed_segments,
                        COUNT(*) FILTER (
                            WHERE j.state NOT IN ('queued', 'succeeded', 'failed', 'cancelled')
                              AND j.job_id = ANY(%s)
                        ) AS running_segments,
                        COUNT(*) FILTER (
                            WHERE j.state NOT IN ('queued', 'succeeded', 'failed', 'cancelled')
                              AND NOT (j.job_id = ANY(%s))
                        ) AS orphaned_segments,
                        COUNT(*) FILTER (WHERE j.state = 'queued') AS queued_segments,
                        COUNT(*) FILTER (WHERE j.state = 'failed') AS failed_segments,
                        COUNT(*) FILTER (WHERE j.state = 'cancelled') AS cancelled_segments,
                        COUNT(*) FILTER (WHERE j.state IN ('unknown', 'reconciling')) AS stalled_segments,
                        COUNT(*) FILTER (WHERE q.job_id IS NOT NULL) AS quarantined_segments,
                        COUNT(*) FILTER (
                            WHERE j.state = 'downloading'
                               OR COALESCE(a.postprocess_state, '') IN ('download_pending', 'publish_pending')
                        ) AS postprocess_segments
                    FROM video_dispatch_jobs j
                    LEFT JOIN LATERAL (
                        SELECT postprocess_state
                          FROM video_dispatch_attempts
                         WHERE job_id = j.job_id
                         ORDER BY attempt_no DESC
                         LIMIT 1
                    ) a ON TRUE
                    LEFT JOIN LATERAL (
                        SELECT qa.job_id
                          FROM video_dispatch_attempts qa
                          JOIN video_resource_slots s ON s.active_attempt_id = qa.attempt_id
                         WHERE qa.job_id = j.job_id
                           AND s.quarantine_reason IS NOT NULL
                         LIMIT 1
                    ) q ON TRUE
                    WHERE j.source_kind <> 'qualification'
                    GROUP BY j.owner, j.source_kind, COALESCE(j.source_id, ''),
                             COALESCE(NULLIF(j.execution_id, ''), j.batch_id)
                    HAVING COUNT(*) FILTER (
                               WHERE j.state NOT IN ('queued', 'succeeded', 'failed', 'cancelled')
                           ) > 0
                        OR (
                               COUNT(*) FILTER (WHERE j.state = 'succeeded') > 0
                           AND COUNT(*) FILTER (WHERE j.state = 'queued') > 0
                           )
                    ORDER BY running_segments DESC, total_segments DESC, username ASC
                    """,
                    (waiting, waiting),
                )
                rows = list(cur.fetchall())

        users: Dict[str, Dict[str, Any]] = {}
        batches: List[Dict[str, Any]] = []
        for row in rows:
            owner = str(row["owner"])
            username = str(row["username"] or owner)
            counts = {field: int(row[field] or 0) for field in _RUNNING_COUNT_FIELDS}
            batches.append(
                {
                    "owner": owner,
                    "username": username,
                    "source_kind": str(row["source_kind"] or ""),
                    "source_id": str(row["source_id"] or ""),
                    "task_id": str(row["task_id"] or ""),
                    **counts,
                }
            )
            user = users.get(owner)
            if user is None:
                user = {
                    "owner": owner,
                    "username": username,
                    "total_tasks": 0,
                    **{field: 0 for field in _RUNNING_COUNT_FIELDS},
                }
                users[owner] = user
            elif user["username"] == owner and username != owner:
                user["username"] = username
            user["total_tasks"] += 1
            for field, value in counts.items():
                user[field] += value

        user_rows = sorted(
            users.values(),
            key=lambda item: (-item["running_segments"], -item["total_segments"], item["username"]),
        )
        batches.sort(
            key=lambda item: (
                -item["running_segments"],
                -item["total_segments"],
                item["username"],
                item["source_id"],
                item["task_id"],
            )
        )
        return {
            "running_users": sum(1 for item in user_rows if item["running_segments"] > 0),
            "users": user_rows,
            "batches": batches,
        }
