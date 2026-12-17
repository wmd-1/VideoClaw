"""视频资源池只读查询、池文件保存/重载与作业查询。"""
from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from config import Config
from core.identity import CurrentUser, get_current_user, require_admin
from core.video_send_gate import InFlightConfigConflict
from core.video_async_impact import (
    ASYNC_CONFIRM_KEY,
    collect_async_impact,
    parse_confirmed_models,
    unconfirmed_async_models,
)
from core.video_pool_config import (
    PoolConfigConflict,
    VideoPoolConfigError,
    collect_placeholder_issues,
    load_pool_config,
    last_good_snapshot,
    write_pool_config,
)
from core.video_qualification import (
    build_qualification_evidence,
    qualification_is_valid,
)
from db.repositories.video_dispatch import VideoDispatchRepo

logger = logging.getLogger(__name__)

router = APIRouter(tags=["VideoResources"])


class PoolSaveRequest(BaseModel):
    values: Dict[str, Any]
    expected_revision: Optional[str] = None


class QualifyRequest(BaseModel):
    expected_revision: Optional[str] = None
    exclusive_declaration: bool = False
    generate_test: bool = False
    confirm_cost: bool = False
    checks: Optional[Dict[str, bool]] = None
    confirmed: Optional[bool] = None


class AsyncConfirmRequest(BaseModel):
    model_ids: List[str]


class PostprocessReviewRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


# generate_test 只能由服务端 runner 追加，不能由管理员请求自报。
ALLOWED_QUALIFICATION_CHECKS = {
    "config",
    "probe",
    "jobs",
    "metrics",
    "download",
}

# 真实生成测试由 4.8 接线；未接线时显式拒绝，不静默调用真实模型。
_qualification_test_runner = None


def configure_qualification_test_runner(runner) -> None:
    global _qualification_test_runner
    _qualification_test_runner = runner


def _admin_actor(user: Any) -> str:
    return str(getattr(user, "login", "") or "unknown")


def _log_pool_admin(
    action: str,
    user: Any,
    target: str,
    result: str = "ok",
    *,
    level: int = logging.INFO,
    **fields: Any,
) -> None:
    parts = [
        f"action={action}",
        f"actor={_admin_actor(user)}",
        f"target={target}",
        f"result={result}",
    ]
    for key, value in fields.items():
        if value is None:
            continue
        text = str(value)
        if key == "reason":
            text = text[:300]
        parts.append(f"{key}={text}")
    logger.log(level, "[video_pool_admin] %s", " ".join(parts))


@contextmanager
def _admin_action(action: str, user: Any, target: str):
    try:
        yield
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        missing = detail.get("missing") or detail.get("models") or []
        reason = (
            detail.get("reason")
            or detail.get("message")
            or (exc.detail if isinstance(exc.detail, str) else "")
        )
        _log_pool_admin(
            action,
            user,
            target,
            "rejected",
            level=logging.WARNING,
            error_code=detail.get("error_code") or detail.get("code") or exc.status_code,
            reason=reason,
            missing=",".join(str(item) for item in missing) or None,
        )
        raise
    except Exception:
        logger.exception(
            "[video_pool_admin] action=%s actor=%s target=%s result=error",
            action, _admin_actor(user), target,
        )
        raise


def _reason_histogram(rows: List[dict]) -> str:
    counts: Dict[str, int] = {}
    for row in rows:
        reason = str((row or {}).get("reason") or "unknown")
        counts[reason] = counts.get(reason, 0) + 1
    return ",".join(f"{reason}:{count}" for reason, count in sorted(counts.items()))


def _pool_admin(action: str, target_key: Optional[str] = None, target: str = "-"):
    """Wrap an admin endpoint so rejections and unexpected errors leave an audit line."""

    def decorator(fn):
        @wraps(fn)
        async def wrapper(*args, **kwargs):
            user = kwargs.get("user")
            if user is None:
                user = next((arg for arg in args if isinstance(arg, CurrentUser)), None)
            resolved = kwargs.get(target_key) if target_key else target
            with _admin_action(action, user, str(resolved or "-")):
                return await fn(*args, **kwargs)

        return wrapper

    return decorator


def _pool_path() -> Path:
    return Path(str(getattr(Config, "VIDEO_PROFILES_FILE", "")))


def _registries():
    config = Config.CONFIG if isinstance(Config.CONFIG, dict) else {}
    providers = config.get("api_providers") if isinstance(config.get("api_providers"), dict) else {}
    models = {
        str(item.get("id")): item
        for item in config.get("custom_models") or []
        if isinstance(item, dict) and item.get("id")
    }
    return providers, models


def _dispatch_runtime():
    from core.video_dispatch_runtime import get_dispatch_runtime

    runtime = get_dispatch_runtime()
    if runtime is None:
        raise HTTPException(status_code=409, detail="dispatch_not_started")
    return runtime


def _snapshot():
    providers, models = _registries()
    return load_pool_config(_pool_path(), providers=providers, models=models)


def _instance_index(snapshot) -> Dict[str, dict]:
    return {
        str(row.get("instance_id")): row
        for row in snapshot.data.get("video_instances") or []
        if isinstance(row, dict)
    }


def _qualification_ok(instance: dict, snapshot, blocked_models: set[str]) -> bool:
    if str(instance.get("model_id") or "") in blocked_models:
        return False
    repo = VideoDispatchRepo()
    evidence = repo.get_qualification(
        instance_id=str(instance.get("instance_id") or ""),
        resource_key=str(instance.get("resource_key") or ""),
    )
    return qualification_is_valid(
        evidence,
        config_revision=snapshot.revision,
        boot_id=str(getattr(Config, "BOOT_ID", "")),
        now=time.time(),
    )


def _confirmed_async_models() -> set[str]:
    raw = VideoDispatchRepo().get_system_meta(ASYNC_CONFIRM_KEY)
    return parse_confirmed_models(raw)


def _unconfirmed_models(snapshot) -> set[str]:
    providers, models = _registries()
    confirmed = _confirmed_async_models()
    impacts = collect_async_impact(
        snapshot.data,
        models=models,
        providers=providers,
        confirmed_models=confirmed,
    )
    return set(unconfirmed_async_models(impacts, confirmed_models=confirmed))


_OBSERVATION_MAX_AGE_SECONDS = 15.0


def _probe_observations(instances: Dict[str, dict]) -> Dict[str, Any]:
    """读取探针缓存的最近观测；GET 不触发实时探测（设计 §10.4.1）。"""
    from core.video_dispatch_runtime import get_dispatch_runtime

    runtime = get_dispatch_runtime()
    service = runtime.service if runtime is not None else None
    probe_service = getattr(service, "probe_service", None) if service is not None else None
    getter = getattr(probe_service, "last_observation", None)
    observations: Dict[str, Any] = {}
    if callable(getter):
        for row in instances.values():
            instance_id = str(row.get("instance_id") or "")
            if not instance_id:
                continue
            try:
                observation = getter(instance_id)
            except Exception:  # noqa: BLE001 - 观测读取失败不得影响只读接口
                observation = None
            if observation is not None:
                observations[instance_id] = observation
    return observations


def _observation_snapshot(entry: Any, now: float) -> tuple[str, str, float, bool]:
    """(state, coverage, age, fresh)：仅消费最近 15 秒内的观测判定准入。"""
    if not isinstance(entry, (tuple, list)) or len(entry) != 2:
        return "", "", -1.0, False
    observation, epoch = entry
    state = str(getattr(observation, "state", "") or "").strip().lower()
    coverage = str(getattr(observation, "coverage", "") or "complete").strip().lower()
    try:
        age = float(now) - float(epoch)
    except (TypeError, ValueError):
        return state, coverage, -1.0, False
    fresh = age <= _OBSERVATION_MAX_AGE_SECONDS
    return state, coverage, max(0.0, age), fresh


def _observation_view(
    instance_ids: List[str], observations: Dict[str, Any]
) -> dict:
    samples = [
        observations[instance_id]
        for instance_id in instance_ids
        if instance_id in observations
    ]
    if not samples:
        return {
            "state": "unknown",
            "observed_at": None,
            "coverage": "none",
            "stale": True,
        }
    states = {str(getattr(observation, "state", "") or "").lower() for observation, _epoch in samples}
    state = next(iter(states)) if len(states) == 1 else "mixed"
    epochs = [float(epoch) for _observation, epoch in samples]
    oldest = min(samples, key=lambda item: item[1])
    coverages = [
        str(getattr(observation, "coverage", "") or "complete").strip().lower()
        for observation, _epoch in samples
    ]
    missing = len(samples) < len(instance_ids)
    if missing or any(value != "complete" for value in coverages):
        coverage = "partial" if samples else "none"
    else:
        coverage = "complete"
    stale = (
        missing
        or any(value != "complete" for value in coverages)
        or time.time() - min(epochs) > _OBSERVATION_MAX_AGE_SECONDS
    )
    return {
        "state": state,
        "observed_at": oldest[0].observed_at,
        "coverage": coverage,
        "stale": stale,
    }


def _profile_view(
    profile: dict,
    instances: Dict[str, dict],
    snapshot,
    active_instances: set[str],
    blocked_models: set[str],
    observations: Optional[Dict[str, Any]] = None,
    job_counts: Optional[Dict[str, int]] = None,
) -> dict:
    members = [
        instances[member]
        for member in profile.get("instances") or []
        if member in instances
    ]
    enabled_members = [row for row in members if row.get("enabled")]
    qualified = [
        row for row in enabled_members if _qualification_ok(row, snapshot, blocked_models)
    ]
    qualified_ids = {str(row.get("instance_id")) for row in qualified}
    now = time.time()
    observations = observations or {}
    occupied_keys: Dict[str, bool] = {}
    dispatchable_slots = 0
    blocking: List[str] = []
    for row in qualified:
        instance_id = str(row.get("instance_id") or "")
        resource_key = str(row.get("resource_key") or instance_id)
        access_mode = str(row.get("access_mode") or "exclusive").strip().lower()
        local_occupied = instance_id in active_instances
        probe_state, probe_coverage, _age, fresh = _observation_snapshot(
            observations.get(instance_id), now
        )
        reliable_busy = fresh and probe_state == "busy"
        occupied_keys[resource_key] = (
            occupied_keys.get(resource_key, False) or local_occupied or reliable_busy
        )
        if reliable_busy and "busy" not in blocking:
            blocking.append("busy")
        if local_occupied or reliable_busy:
            continue
        if access_mode == "shared":
            # shared 必须由新鲜且覆盖完整的 idle 观测证明可派发；unknown/unreachable
            # 或缺失/过期都不算空闲（GET 不发探测，最终派发仍会按需复查）。
            if (
                not fresh
                or probe_state != "idle"
                or probe_coverage != "complete"
            ):
                if probe_state == "busy" and fresh:
                    reason = "busy"
                else:
                    reason = "probe_unknown"
                if reason not in blocking:
                    blocking.append(reason)
                continue
        dispatchable_slots += 1

    if not profile.get("enabled", True) or not qualified:
        state = "not_ready"
    elif occupied_keys and all(occupied_keys.values()):
        state = "busy"
    else:
        state = "ready"
    dispatchable = state == "ready" and dispatchable_slots > 0
    if state == "busy" and "busy" not in blocking:
        blocking.append("busy")
    missing = []
    if not profile.get("enabled", True):
        missing.append({"field": f"video_profiles.{profile.get('id')}.enabled", "code": "disabled"})
    if not enabled_members:
        missing.append({"field": f"video_profiles.{profile.get('id')}.instances", "code": "no_enabled_member"})
    elif not qualified:
        missing.append({"field": f"video_profiles.{profile.get('id')}.instances", "code": "no_qualified_member"})
    return {
        "id": profile.get("id"),
        "name": profile.get("name"),
        "revision": profile.get("revision"),
        "enabled": bool(profile.get("enabled", True)),
        "state": state,
        "dispatchable": dispatchable,
        "contracts": sorted((profile.get("contracts") or {}).keys()),
        "instances": [row.get("instance_id") for row in members],
        "missing": missing,
        "blocking_reasons": blocking,
        "observation": _observation_view(
            sorted(qualified_ids), observations
        ),
        "queued_jobs": int((job_counts or {}).get("queued") or 0),
        "inflight_jobs": int((job_counts or {}).get("inflight") or 0),
        "access_modes": {str(row.get("instance_id")): str(row.get("access_mode") or "exclusive") for row in members},
    }


def _profile_payload(snapshot) -> dict:
    instances = _instance_index(snapshot)
    active_instances = VideoDispatchRepo().active_instance_ids()
    blocked_models = _unconfirmed_models(snapshot)
    from core.video_dispatch_runtime import get_dispatch_runtime

    runtime = get_dispatch_runtime()
    service = runtime.service if runtime is not None else None
    observations = _probe_observations(instances)
    job_counts = VideoDispatchRepo().job_counts_by_profile()
    profiles = [
        _profile_view(
            profile,
            instances,
            snapshot,
            active_instances,
            blocked_models,
            observations,
            job_counts.get(str(profile.get("id"))),
        )
        for profile in snapshot.data.get("video_profiles") or []
        if isinstance(profile, dict)
    ]
    stopped = bool(service is not None and service.stopped)
    draining_profiles = set(service.draining_profiles) if service is not None else set()
    draining_instances = set(service.draining_instances) if service is not None else set()
    dispatch_enabled = bool(getattr(Config, "VIDEO_DISPATCH_ENABLED", True)) and not stopped
    for profile in profiles:
        if profile["id"] in draining_profiles:
            profile["state"] = "not_ready"
            profile["dispatchable"] = False
            if "pool_draining" not in profile.setdefault("blocking_reasons", []):
                profile["blocking_reasons"].append("pool_draining")
        if not dispatch_enabled:
            profile["dispatchable"] = False
            if "dispatch_disabled" not in profile.setdefault("blocking_reasons", []):
                profile["blocking_reasons"].append("dispatch_disabled")
    defaults = snapshot.data["video_dispatch"]["default_profiles"]
    default_ok = bool(defaults) and all(
        any(profile["id"] == pool_id and profile["state"] == "ready" for profile in profiles)
        for pool_id in defaults.values()
    )
    dispatch_config = snapshot.data.get("video_dispatch") or {}
    return {
        "dispatch_enabled": dispatch_enabled,
        "dispatch_stopped": stopped,
        "draining_profiles": sorted(draining_profiles),
        "draining_instances": sorted(draining_instances),
        "profiles_file": str(_pool_path()),
        "config_revision": snapshot.revision,
        "has_default_recommendation": bool(defaults),
        "recommendation_reason": "none" if default_ok else ("no_default" if not defaults else "default_not_ready"),
        "max_active_video_users": int(dispatch_config.get("max_active_video_users") or 0),
        "max_active_sessions_per_user": int(
            dispatch_config.get("max_active_sessions_per_user") or 0
        ),
        "profiles": profiles,
    }


def _apply_video_user_gate(payload: dict, user: CurrentUser, session_id: str = "") -> dict:
    """补充当前用户的视频准入状态；不暴露其他用户身份。"""
    limit = int(payload.get("max_active_video_users") or 0)
    session_limit = int(payload.get("max_active_sessions_per_user") or 0)
    repo = VideoDispatchRepo()
    owners = repo.active_video_owner_keys()
    current_owner = str(user.owner_key)
    sessions = repo.active_video_sessions(current_owner)
    requested = ("workflow", str(session_id or "")) if session_id else None
    current_session_active = bool(requested and requested in sessions)
    payload.update({
        "active_video_users": len(owners),
        "current_user_active": current_owner in owners,
        "video_gate_blocked": bool(
            limit > 0 and len(owners) >= limit and current_owner not in owners
        ),
        "current_user_active_sessions": len(sessions),
        "current_session_active": current_session_active,
        "per_user_session_blocked": bool(
            session_limit > 0
            and sessions
            and requested
            and not current_session_active
        ),
    })
    return payload


def _load_active_snapshot():
    """加载当前资源池快照；在途配置冲突时回退到 last_good_snapshot。"""
    try:
        return _snapshot(), None
    except InFlightConfigConflict as exc:
        previous = last_good_snapshot(_pool_path())
        if previous is None:
            raise HTTPException(status_code=409, detail=exc.payload()) from exc
        return previous, exc
    except VideoPoolConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _profiles_with_snapshot():
    snapshot, conflict = _load_active_snapshot()
    payload = _profile_payload(snapshot)
    if conflict is not None:
        payload.setdefault("configuration_errors", []).append(
            {"field": "video_instances", "code": conflict.error_code, "reason": str(conflict)}
        )
        for profile in payload["profiles"]:
            profile["dispatchable"] = False
            profile.setdefault("blocking_reasons", []).append("configuration_error")
    return snapshot, payload


def _node_summary(snapshot, payload: dict, repo: VideoDispatchRepo) -> tuple[dict, List[dict]]:
    """按 resource_key 去重统计可用节点总数、空闲数、运行中与隔离中。"""
    instances = _instance_index(snapshot)
    blocked_models = _unconfirmed_models(snapshot)
    active_keys = repo.active_resource_keys()
    quarantined_keys = repo.quarantined_resource_keys()
    qualifications = repo.qualifications()
    draining_profiles = set(payload.get("draining_profiles") or [])
    draining_instances = set(payload.get("draining_instances") or [])
    profile_views = {str(item.get("id") or ""): item for item in payload.get("profiles") or []}
    boot_id = str(getattr(Config, "BOOT_ID", ""))
    now = time.time()
    observations = _probe_observations(instances)
    external_busy_keys: set[str] = set()
    for row in instances.values():
        instance_id = str(row.get("instance_id") or "")
        state, _coverage, _age, fresh = _observation_snapshot(
            observations.get(instance_id), now
        )
        if fresh and state == "busy":
            resource_key = str(row.get("resource_key") or "")
            if resource_key:
                external_busy_keys.add(resource_key)

    def _is_qualified(instance: dict) -> bool:
        if str(instance.get("model_id") or "") in blocked_models:
            return False
        evidence = qualifications.get(str(instance.get("instance_id") or ""))
        return qualification_is_valid(
            evidence,
            config_revision=snapshot.revision,
            boot_id=boot_id,
            now=now,
        )

    def _bucket(keys: set[str]) -> dict:
        quarantined = keys & quarantined_keys
        running = (keys & active_keys) - quarantined
        external = (keys & external_busy_keys) - active_keys - quarantined
        idle = keys - active_keys - quarantined - external
        return {
            "available": len(keys),
            "idle": len(idle),
            "running": len(running),
            "quarantined": len(quarantined),
            "external_busy": len(external),
        }

    all_eligible_keys: set[str] = set()
    by_profile: List[dict] = []
    for profile in snapshot.data.get("video_profiles") or []:
        if not isinstance(profile, dict):
            continue
        profile_id = str(profile.get("id") or "")
        view = profile_views.get(profile_id) or {}
        eligible_keys: set[str] = set()
        if profile.get("enabled", True) and profile_id not in draining_profiles:
            for member_id in profile.get("instances") or []:
                instance = instances.get(str(member_id))
                if instance is None or not instance.get("enabled"):
                    continue
                if str(member_id) in draining_instances:
                    continue
                if not _is_qualified(instance):
                    continue
                resource_key = str(instance.get("resource_key") or "")
                if resource_key:
                    eligible_keys.add(resource_key)
        all_eligible_keys.update(eligible_keys)
        by_profile.append({
            "profile_id": profile_id,
            "name": profile.get("name") or profile_id,
            "state": view.get("state") or "not_ready",
            **_bucket(eligible_keys),
            "queued_jobs": int(view.get("queued_jobs") or 0),
        })

    return _bucket(all_eligible_keys), by_profile


@router.get("/api/video/profiles")
async def get_video_profiles(
    session_id: str = Query(default="", description="当前会话，用于判断该用户是否已在其他 session 生成视频"),
    user: CurrentUser = Depends(get_current_user),
):
    _snapshot_obj, payload = _profiles_with_snapshot()
    return _apply_video_user_gate(payload, user, session_id.strip())


@router.get("/api/video/profiles/raw")
async def get_video_profiles_raw(_: CurrentUser = Depends(require_admin)):
    """管理员读取运行时 YAML 原文；保存必须回传同一 revision。"""
    try:
        snapshot = _snapshot()
    except InFlightConfigConflict as exc:
        raise HTTPException(status_code=409, detail=exc.payload()) from exc
    except VideoPoolConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"revision": snapshot.revision, "values": snapshot.data}


class QuarantineReleaseRequest(BaseModel):
    resource_key: str
    reason: str = ""
    expected_attempt_id: Optional[str] = None
    expected_remote_job_id: Optional[str] = None
    expected_submission_state: Optional[str] = None
    force: bool = False


class QuarantineReleaseSafeRequest(BaseModel):
    reason: str = ""
    confirmed: bool = False


class QuarantineReleaseAllRequest(BaseModel):
    reason: str = ""
    confirmed: bool = False


class ForceReleaseAllRequest(BaseModel):
    reason: str = Field(default="管理员强制释放全部视频任务", max_length=500)
    confirmed: bool = False


@router.get("/api/video/resources/diagnostics")
async def get_video_resource_diagnostics(
    _: CurrentUser = Depends(require_admin),
):
    repo = VideoDispatchRepo()
    now_ms = int(time.time() * 1000)
    items = []
    for row in repo.list_quarantined():
        started_at = row.get("started_at")
        items.append(
            {
                "resource_key": row.get("resource_key"),
                "quarantine_reason": row.get("quarantine_reason"),
                "attempt_id": row.get("active_attempt_id"),
                "job_id": row.get("job_id"),
                "instance_id": row.get("instance_id"),
                "submission_state": row.get("submission_state"),
                "remote_job_id": row.get("remote_job_id"),
                "owner": row.get("owner"),
                "profile_id": row.get("profile_id"),
                "job_state": row.get("job_state"),
                "source_kind": row.get("source_kind"),
                "source_id": row.get("source_id"),
                "error_detail": row.get("attempt_error_json") or row.get("error_json"),
                "age_ms": max(0, now_ms - int(started_at)) if started_at else None,
            }
        )
    active = []
    for row in repo.list_active_slots():
        started_at = row.get("started_at")
        active.append(
            {
                "resource_key": row.get("resource_key"),
                "attempt_id": row.get("active_attempt_id"),
                "quarantine_reason": row.get("quarantine_reason"),
                "job_id": row.get("job_id"),
                "instance_id": row.get("instance_id"),
                "submission_state": row.get("submission_state"),
                "remote_job_id": row.get("remote_job_id"),
                "owner": row.get("owner"),
                "profile_id": row.get("profile_id"),
                "job_state": row.get("job_state"),
                "source_kind": row.get("source_kind"),
                "source_id": row.get("source_id"),
                "error_detail": row.get("attempt_error_json") or row.get("error_json"),
                "age_ms": max(0, now_ms - int(started_at)) if started_at else None,
            }
        )
    return {
        "quarantined": items,
        "active_slots": active,
        "deleting_sources": [
            {"source_kind": kind, "source_id": source_id}
            for kind, source_id in repo.list_source_deleting()
        ],
        "inflight": repo.count_inflight(),
    }


@router.post("/api/video/resources/deleting/reconcile")
async def reconcile_deleting_sources(
    user: CurrentUser = Depends(require_admin),
):
    from db.repositories.sessions import SessionRepo

    runtime = _dispatch_runtime()
    with _admin_action("reconcile_deleting", user, "resources"):
        result = await run_in_threadpool(
            runtime.service.reconcile_pending_deletions,
            lambda sid: SessionRepo().get(sid) is not None,
        )
        _log_pool_admin(
            "reconcile_deleting", user, "resources",
            restored=result.get("restored", 0), tombstoned=result.get("tombstoned", 0),
        )
        return result


@router.post("/api/video/resources/quarantine/release")
async def release_video_quarantine(
    req: QuarantineReleaseRequest,
    user: CurrentUser = Depends(require_admin),
):
    from db.repositories.video_dispatch import QuarantineReleaseConflict

    with _admin_action("release_quarantine", user, req.resource_key):
        try:
            released = VideoDispatchRepo().release_quarantine(
                resource_key=req.resource_key,
                released_by=str(user.login),
                reason=req.reason,
                expected_attempt_id=req.expected_attempt_id,
                expected_remote_job_id=req.expected_remote_job_id,
                expected_submission_state=req.expected_submission_state,
                force=bool(req.force),
            )
        except QuarantineReleaseConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "quarantine_release_conflict",
                    "error_code": exc.code,
                    "reason": exc.reason,
                },
            ) from exc
        if released is None:
            raise HTTPException(status_code=404, detail="quarantined resource not found")
        _log_pool_admin(
            "release_quarantine", user, req.resource_key,
            attempt_id=req.expected_attempt_id or "", force=bool(req.force),
        )
        return released


@router.post("/api/video/resources/quarantine/release-safe")
async def release_safe_quarantine(
    req: QuarantineReleaseSafeRequest,
    user: CurrentUser = Depends(require_admin),
):
    """批量只释放确定未 POST 的 prepared 隔离槽。"""
    from db.repositories.video_dispatch import QuarantineReleaseConflict

    with _admin_action("release_quarantine_safe", user, "quarantine"):
        if not req.confirmed:
            raise HTTPException(
                status_code=400,
                detail={"code": "confirmation_required", "reason": "批量释放必须显式确认"},
            )
        repo = VideoDispatchRepo()
        released = []
        skipped = []
        for row in repo.list_quarantined():
            if row.get("remote_job_id"):
                skipped.append({"resource_key": row.get("resource_key"), "reason": "remote_job_id_present"})
                continue
            if str(row.get("submission_state") or "") != "prepared":
                skipped.append({
                    "resource_key": row.get("resource_key"),
                    "reason": "not_prepared",
                    "submission_state": row.get("submission_state"),
                })
                continue
            try:
                result = repo.release_quarantine(
                    resource_key=str(row.get("resource_key") or ""),
                    released_by=str(user.login),
                    reason=req.reason or "管理员批量释放无远端 ID 的 prepared 隔离槽",
                    expected_attempt_id=row.get("active_attempt_id"),
                    expected_remote_job_id=None,
                    expected_submission_state="prepared",
                    force=False,
                )
            except QuarantineReleaseConflict as exc:
                skipped.append({"resource_key": row.get("resource_key"), "reason": exc.code})
                continue
            if result is None:
                skipped.append({"resource_key": row.get("resource_key"), "reason": "not_found"})
            else:
                released.append(result)
        _log_pool_admin(
            "release_quarantine_safe", user, "quarantine",
            released=len(released), skipped=len(skipped),
            skipped_reasons=_reason_histogram(skipped) or "-",
        )
        return {"released": released, "skipped": skipped}


@router.post("/api/video/resources/quarantine/release-all")
async def release_all_quarantine(
    req: QuarantineReleaseAllRequest,
    user: CurrentUser = Depends(require_admin),
):
    """批量释放全部隔离槽（含带远端 job id / unknown 的槽，需显式确认；不动非隔离活动槽）。"""
    from db.repositories.video_dispatch import QuarantineReleaseConflict

    with _admin_action("release_quarantine_all", user, "quarantine"):
        if not req.confirmed:
            raise HTTPException(
                status_code=400,
                detail={"code": "confirmation_required", "reason": "批量释放全部隔离槽必须显式确认"},
            )
        repo = VideoDispatchRepo()
        reason = str(req.reason or "").strip() or "管理员批量释放全部隔离槽"
        released = []
        skipped = []
        for row in repo.list_quarantined():
            resource_key = str(row.get("resource_key") or "")
            attempt_id = row.get("active_attempt_id")
            remote_job_id = str(row.get("remote_job_id") or "") or None
            submission_state = str(row.get("submission_state") or "") or None
            if attempt_id and not submission_state:
                skipped.append({
                    "resource_key": resource_key,
                    "reason": "submission_state_missing",
                })
                continue
            try:
                result = repo.release_quarantine(
                    resource_key=resource_key,
                    released_by=str(user.login),
                    reason=reason,
                    expected_attempt_id=attempt_id,
                    expected_remote_job_id=remote_job_id,
                    expected_submission_state=submission_state if attempt_id else None,
                    force=True,
                )
            except QuarantineReleaseConflict as exc:
                skipped.append({"resource_key": resource_key, "reason": exc.code})
                continue
            if result is None:
                skipped.append({"resource_key": resource_key, "reason": "not_found"})
            else:
                released.append(result)
        _log_pool_admin(
            "release_quarantine_all", user, "quarantine",
            released=len(released), skipped=len(skipped),
            skipped_reasons=_reason_histogram(skipped) or "-",
        )
        return {"released": released, "skipped": skipped}


@router.post("/api/video/resources/force-release-all")
@_pool_admin("force_release_all", target="resources")
async def force_release_all_video_resources(
    req: ForceReleaseAllRequest,
    user: CurrentUser = Depends(require_admin),
):
    """管理员强制取消全部作业并释放所有槽位；不等待远端排空。"""
    if not req.confirmed:
        raise HTTPException(
            status_code=400,
            detail={"code": "confirmation_required", "reason": "强制释放全部任务必须显式确认"},
        )
    runtime = _dispatch_runtime()
    reason = req.reason.strip() or "管理员强制释放全部视频任务"
    try:
        result = await run_in_threadpool(
            runtime.service.force_release_all, reason=reason, actor=str(user.login)
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_reason", "reason": str(exc)},
        ) from exc
    _log_pool_admin(
        "force_release_all", user, "resources",
        jobs=result.get("jobs_cancelled"),
        attempts=result.get("attempts_terminal"),
        slots=result.get("slots_released"),
        reason=reason,
    )
    return result


def build_resource_summary() -> dict:
    """构建视频资源池与节点级运行情况汇总，供 /api/video/resources/summary 与 /api/analytics/resources 共用。"""
    snapshot, payload = _profiles_with_snapshot()
    repo = VideoDispatchRepo()
    counts = {
        "ready": 0,
        "not_ready": 0,
        "busy": 0,
        "inflight": repo.count_inflight(),
        "quarantined": repo.count_quarantined(),
    }
    for profile in payload["profiles"]:
        state = profile["state"] if profile["state"] in counts else "not_ready"
        counts[state] += 1
    nodes, by_profile = _node_summary(snapshot, payload, repo)
    return {
        "dispatch_enabled": payload["dispatch_enabled"],
        "config_revision": payload["config_revision"],
        "profiles": counts,
        "nodes": nodes,
        "by_profile": by_profile,
    }


@router.get("/api/video/resources/summary")
async def get_video_resources(_: CurrentUser = Depends(get_current_user)):
    return build_resource_summary()


@router.put("/api/video/profiles")
async def save_video_profiles(
    req: PoolSaveRequest,
    user: CurrentUser = Depends(require_admin),
):
    with _admin_action("save_profiles", user, "profiles"):
        if not req.expected_revision:
            raise HTTPException(status_code=400, detail="expected_revision is required")
        providers, models = _registries()
        try:
            previous = _snapshot()
            snapshot = write_pool_config(
                _pool_path(),
                req.values,
                expected_revision=req.expected_revision,
                providers=providers,
                models=models,
            )
        except InFlightConfigConflict as exc:
            raise HTTPException(status_code=409, detail=exc.payload()) from exc
        except PoolConfigConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except VideoPoolConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        disabled = [
            str(row.get("id"))
            for row in previous.data.get("video_profiles") or []
            if row.get("enabled", True)
            and any(
                str(candidate.get("id")) == str(row.get("id")) and not candidate.get("enabled", True)
                for candidate in snapshot.data.get("video_profiles") or []
            )
        ]
        stopped_queued = {}
        if disabled:
            from core.video_dispatch_runtime import get_dispatch_runtime

            runtime = get_dispatch_runtime()
            if runtime is not None:
                for profile_id in disabled:
                    stopped_queued[profile_id] = runtime.service.fail_profile_queued(profile_id)
        _log_pool_admin(
            "save_profiles", user, "profiles",
            revision=snapshot.revision,
            disabled_profiles=",".join(disabled) or "-",
            stopped_queued=sum(int(value or 0) for value in stopped_queued.values()),
        )
        return {"config_revision": snapshot.revision, "saved": True, "stopped_queued": stopped_queued}


@router.post("/api/video/profiles/reload")
async def reload_video_profiles(user: CurrentUser = Depends(require_admin)):
    with _admin_action("reload_profiles", user, "profiles"):
        try:
            snapshot = _snapshot()
        except InFlightConfigConflict as exc:
            raise HTTPException(status_code=409, detail=exc.payload()) from exc
        except VideoPoolConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _log_pool_admin("reload_profiles", user, "profiles", revision=snapshot.revision)
        return {"config_revision": snapshot.revision, "reloaded": True}


@router.post("/api/video/instances/{instance_id}/qualify")
@_pool_admin("qualify_instance", "instance_id")
async def qualify_video_instance(
    instance_id: str,
    req: QualifyRequest,
    user: CurrentUser = Depends(require_admin),
):
    """管理员显式资格检查；只读证据由服务端产生，真实生成另行确认。"""
    if req.checks is not None or req.confirmed is not None:
        raise HTTPException(status_code=400, detail={"code": "qualification_error", "error_code": "self_reported_checks",
                                                    "reason": "资格结果必须由服务端只读核查产生"})
    snapshot = _snapshot()
    if req.expected_revision and req.expected_revision != snapshot.revision:
        raise HTTPException(status_code=409, detail={"code": "qualification_error", "error_code": "revision_conflict",
                                                    "reason": "配置修订已变化，请刷新后重试"})
    instance = _instance_index(snapshot).get(instance_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="instance not found")
    providers, models = _registries()
    issues = [
        issue
        for issue in collect_placeholder_issues(
            snapshot.data, providers=providers, models=models
        )
        if str(issue.get("field") or "").startswith(f"video_instances.{instance_id}.")
    ]
    if issues:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "qualification_error",
                "error_code": "placeholder_instance",
                "reason": "占位实例不能在 HTTP 前进入资格检查",
                "missing": issues,
            },
        )
    blocked_models = _unconfirmed_models(snapshot)
    if str(instance.get("model_id") or "") in blocked_models:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "qualification_error",
                "error_code": "async_model_unconfirmed",
                "reason": "模型尚未确认默认 async 影响，不能进入就绪集合",
                "model_id": str(instance.get("model_id") or ""),
            },
        )
    if req.generate_test and not req.confirm_cost:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "qualification_error",
                "error_code": "confirmation_required",
                "reason": "真实生成测试必须显式确认",
            },
        )
    from core.video_dispatch_service import RuntimeInstance
    from models.config_model import resolve_model_entry

    kind, meta = resolve_model_entry(str(instance.get("model_id") or ""))
    if kind != "custom" or meta.get("protocol") not in ("vllm-omni", "sglang"):
        raise HTTPException(status_code=400, detail={"code": "qualification_error", "error_code": "model_invalid",
                                                    "reason": "实例必须引用已注册的自定义视频模型"})
    runtime = _dispatch_runtime()
    probe_service = getattr(runtime.service, "probe_service", None)
    if probe_service is None or not callable(getattr(probe_service, "check", None)):
        raise HTTPException(status_code=409, detail={"code": "qualification_error", "error_code": "probe_unavailable",
                                                    "reason": "只读探针服务不可用"})
    target = RuntimeInstance(
        instance_id=instance_id, model_id=str(instance.get("model_id") or ""),
        resource_key=str(instance.get("resource_key") or ""),
        access_mode=str(instance.get("access_mode") or "exclusive"),
        enabled=bool(instance.get("enabled", False)), driver=str(instance.get("driver") or ""),
        probe=instance.get("probe") or {},
    )
    try:
        observation = await run_in_threadpool(probe_service.check, target)
    except Exception as exc:
        raise HTTPException(status_code=409, detail={"code": "qualification_error", "error_code": "probe_failed",
                                                    "reason": str(exc)[:300]}) from exc
    detail = observation.detail if isinstance(observation.detail, dict) else {}
    protocol = str(meta.get("protocol") or "")
    probe_config = instance.get("probe") if isinstance(instance.get("probe"), dict) else {}
    metrics_url = str(probe_config.get("metrics_url") or "").strip()
    metrics_unavailable = (
        not metrics_url
        or str(detail.get("reason") or "") in {
            "placeholder_or_missing_url",
            "metrics_unavailable",
            "http_404",
            "http_405",
            "http_501",
        }
    )
    # 独占实例不依赖共享 idle 证据：管理员显式声明独占后，允许在没有可用 metrics
    # 端点的情况下只做配置检查。shared 仍必须有 metrics，不能靠声明绕过。
    exclusive_without_metrics = (
        protocol == "sglang"
        and str(instance.get("access_mode") or "") == "exclusive"
        and bool(req.exclusive_declaration)
        and metrics_unavailable
    )
    if exclusive_without_metrics:
        logger.warning(
            "video qualification: exclusive instance %s qualified without metrics; "
            "checked_by=%s config_revision=%s metrics_url=%r reason=%s",
            instance_id,
            user.login,
            snapshot.revision,
            metrics_url,
            str(detail.get("reason") or ""),
        )
    checks = {
        "config": True,
        "probe": observation.state in ("idle", "busy") or exclusive_without_metrics,
    }
    if protocol == "vllm-omni":
        checks["jobs"] = bool(detail.get("jobs_complete"))
        checks["metrics"] = bool(detail.get("sync_coverage"))
    else:
        checks["metrics"] = observation.coverage == "complete" or exclusive_without_metrics
    required = [name for name, passed in checks.items() if not passed]
    if instance.get("access_mode") == "shared" and not checks.get("metrics"):
        required.append("sync_coverage")
    if required:
        raise HTTPException(status_code=409, detail={"code": "qualification_error", "error_code": "readonly_check_failed",
                                                    "reason": "只读资格检查未全部通过", "missing": required,
                                                    "observation": {"state": observation.state, "coverage": observation.coverage}})
    if req.generate_test:
        runner = _qualification_test_runner
        if runner is None:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "qualification_error",
                    "error_code": "generate_test_not_available",
                    "reason": "真实生成测试尚未接线；请只做只读检查",
                },
            )
        try:
            extra = await run_in_threadpool(runner, instance, snapshot) or {}
        except Exception as exc:  # noqa: BLE001 - 真实测试失败转为可诊断错误
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "qualification_error",
                    "error_code": "generate_test_failed",
                    "reason": str(exc)[:300],
                },
            ) from exc
        extra_payload = dict(extra)
        control_fields = {"pending", "generate_submitted", "completed"}
        extra_checks = {
            str(key): bool(value)
            for key, value in extra_payload.items()
            if str(key) not in control_fields
        }
        checks.update(extra_checks)
        if (
            bool(extra_payload.get("pending"))
            or extra_payload.get("completed") is not True
            or checks.get("generate_test") is not True
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "qualification_error",
                    "error_code": "generate_test_incomplete",
                    "reason": "真实生成未完成或缺少成功证据，不能写入资格",
                },
            )
    try:
        evidence = build_qualification_evidence(
            instance_id=instance_id,
            resource_key=str(instance.get("resource_key") or ""),
            config_revision=snapshot.revision,
            boot_id=str(getattr(Config, "BOOT_ID", "")),
            checked_by=str(user.login),
            checks=checks,
            confirmed=True,
            checked_at=time.time(),
            coverage=observation.coverage,
            unverified=["download"] + (["metrics"] if exclusive_without_metrics else []),
            exclusive_declaration=bool(req.exclusive_declaration),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    VideoDispatchRepo().save_qualification(
        instance_id=instance_id,
        resource_key=evidence.resource_key,
        evidence=evidence.to_dict(),
    )
    _log_pool_admin(
        "qualify_instance", user, instance_id,
        revision=snapshot.revision,
        checks=",".join(f"{name}:{'ok' if passed else 'fail'}" for name, passed in sorted(checks.items())),
        coverage=observation.coverage,
        generate_test=bool(req.generate_test),
        exclusive_declaration=bool(req.exclusive_declaration),
    )
    # 资格检查成功（ready）后自动恢复全局派发：管理员此前可能为维护停用过调度，
    # 实例重新就绪后不应继续要求所有用户等待手动恢复。停止状态是持久化标志，
    # 必须显式 resume_all 才能清除。失败不回滚资格，只记录日志待管理员重试。
    dispatch_resumed = False
    service = getattr(runtime, "service", None)
    if getattr(service, "stopped", False):
        try:
            await run_in_threadpool(service.resume_all)
            dispatch_resumed = True
            _log_pool_admin(
                "dispatch_resume", user, "dispatch",
                trigger="qualify_instance", instance_id=instance_id,
            )
        except Exception:  # noqa: BLE001 - 资格已保存，恢复失败不反转本次结果
            logger.warning(
                "video qualification: auto resume dispatch failed; instance=%s",
                instance_id,
                exc_info=True,
            )
    return {
        "instance_id": instance_id,
        "qualified": True,
        "config_revision": snapshot.revision,
        "dispatch_resumed": dispatch_resumed,
        "evidence": evidence.to_dict(),
    }


@router.get("/api/video/models/async-impact")
async def get_async_impact(_: CurrentUser = Depends(require_admin)):
    snapshot = _snapshot()
    providers, models = _registries()
    confirmed = _confirmed_async_models()
    impacts = collect_async_impact(
        snapshot.data,
        models=models,
        providers=providers,
        confirmed_models=confirmed,
    )
    return {
        "config_revision": snapshot.revision,
        "confirmed_models": sorted(confirmed),
        "items": [impact.to_dict() for impact in impacts],
    }


@router.post("/api/video/models/async-impact/confirm")
@_pool_admin("confirm_async_impact", target="models")
async def confirm_async_impact(
    req: AsyncConfirmRequest,
    user: CurrentUser = Depends(require_admin),
):
    snapshot = _snapshot()
    providers, models = _registries()
    confirmed = _confirmed_async_models()
    impacts = collect_async_impact(
        snapshot.data,
        models=models,
        providers=providers,
        confirmed_models=confirmed,
    )
    known = {impact.model_id for impact in impacts}
    unknown = sorted({str(item) for item in req.model_ids} - known)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "qualification_error",
                "error_code": "unknown_model",
                "reason": "确认清单包含未进入默认 async 影响清单的模型",
                "models": unknown,
            },
        )
    updated = sorted(confirmed | {str(item) for item in req.model_ids})
    VideoDispatchRepo().set_system_meta(ASYNC_CONFIRM_KEY, json.dumps(updated))
    impacts = collect_async_impact(
        snapshot.data,
        models=models,
        providers=providers,
        confirmed_models=set(updated),
    )
    _log_pool_admin(
        "confirm_async_impact", user, "models",
        revision=snapshot.revision, models=len(updated),
    )
    return {
        "config_revision": snapshot.revision,
        "confirmed_models": updated,
        "items": [impact.to_dict() for impact in impacts],
    }


@router.post("/api/video/profiles/{profile_id}/drain")
@_pool_admin("drain_profile", "profile_id")
async def drain_video_profile(
    profile_id: str, user: CurrentUser = Depends(require_admin)
):
    runtime = _dispatch_runtime()
    result = await run_in_threadpool(runtime.service.drain_profile, profile_id)
    _log_pool_admin(
        "drain_profile", user, profile_id,
        draining=result.get("draining"), stopped_queued=result.get("stopped_queued", 0),
    )
    return result


@router.post("/api/video/profiles/{profile_id}/undrain")
@_pool_admin("undrain_profile", "profile_id")
async def undrain_video_profile(
    profile_id: str, user: CurrentUser = Depends(require_admin)
):
    runtime = _dispatch_runtime()
    result = await run_in_threadpool(runtime.service.undrain_profile, profile_id)
    _log_pool_admin("undrain_profile", user, profile_id, draining=result.get("draining"))
    return result


@router.post("/api/video/instances/{instance_id}/drain")
@_pool_admin("drain_instance", "instance_id")
async def drain_video_instance(
    instance_id: str, user: CurrentUser = Depends(require_admin)
):
    snapshot = _snapshot()
    profile_ids = [
        str(profile.get("id"))
        for profile in snapshot.data.get("video_profiles") or []
        if instance_id in (profile.get("instances") or [])
    ]
    runtime = _dispatch_runtime()
    result = await run_in_threadpool(
        runtime.service.drain_instance, instance_id, profile_ids
    )
    result["profile_ids"] = profile_ids
    _log_pool_admin(
        "drain_instance", user, instance_id,
        profiles=",".join(profile_ids) or "-",
        draining=result.get("draining"), stopped_queued=result.get("stopped_queued", 0),
    )
    return result


@router.post("/api/video/instances/{instance_id}/undrain")
@_pool_admin("undrain_instance", "instance_id")
async def undrain_video_instance(
    instance_id: str, user: CurrentUser = Depends(require_admin)
):
    runtime = _dispatch_runtime()
    result = await run_in_threadpool(runtime.service.undrain_instance, instance_id)
    _log_pool_admin("undrain_instance", user, instance_id, draining=result.get("draining"))
    return result


@router.get("/api/video/postprocess/reviews")
async def list_postprocess_reviews(
    limit: int = Query(default=100, ge=1, le=500),
    _: CurrentUser = Depends(require_admin),
):
    runtime = _dispatch_runtime()
    return await run_in_threadpool(runtime.service.list_needs_review, limit=limit)


@router.post("/api/video/postprocess/reviews/{attempt_id}/retry")
@_pool_admin("postprocess_retry", "attempt_id")
async def retry_postprocess_review(
    attempt_id: str, req: PostprocessReviewRequest, user: CurrentUser = Depends(require_admin),
):
    from core.video_dispatch_service import PostprocessReviewError

    runtime = _dispatch_runtime()
    try:
        result = await run_in_threadpool(
            runtime.service.retry_needs_review, attempt_id=attempt_id,
            actor=str(user.login), reason=req.reason.strip(),
        )
        _log_pool_admin(
            "postprocess_retry", user, attempt_id,
            reason=req.reason.strip()[:300], result_state=result.get("postprocess_state", ""),
        )
        return result
    except PostprocessReviewError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": "postprocess_review_error", "error_code": exc.code, "reason": str(exc)},
        ) from exc


@router.post("/api/video/postprocess/reviews/{attempt_id}/abandon")
@_pool_admin("postprocess_abandon", "attempt_id")
async def abandon_postprocess_review(
    attempt_id: str, req: PostprocessReviewRequest, user: CurrentUser = Depends(require_admin),
):
    from core.video_dispatch_service import PostprocessReviewError

    runtime = _dispatch_runtime()
    try:
        result = await run_in_threadpool(
            runtime.service.abandon_needs_review, attempt_id=attempt_id,
            actor=str(user.login), reason=req.reason.strip(),
        )
        _log_pool_admin(
            "postprocess_abandon", user, attempt_id,
            reason=req.reason.strip()[:300], result_state=result.get("postprocess_state", ""),
        )
        return result
    except PostprocessReviewError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": "postprocess_review_error", "error_code": exc.code, "reason": str(exc)},
        ) from exc


@router.post("/api/video/dispatch/stop")
@_pool_admin("dispatch_stop", target="dispatch")
async def stop_video_dispatch(user: CurrentUser = Depends(require_admin)):
    runtime = _dispatch_runtime()
    result = await run_in_threadpool(runtime.service.stop_all)
    _log_pool_admin(
        "dispatch_stop", user, "dispatch",
        dispatch_enabled=result.get("dispatch_enabled", False),
        stopped_queued=result.get("stopped_queued", 0),
    )
    return result


@router.post("/api/video/dispatch/resume")
@_pool_admin("dispatch_resume", target="dispatch")
async def resume_video_dispatch(user: CurrentUser = Depends(require_admin)):
    runtime = _dispatch_runtime()
    result = await run_in_threadpool(runtime.service.resume_all)
    _log_pool_admin("dispatch_resume", user, "dispatch", dispatch_enabled=result.get("dispatch_enabled"))
    return result


@router.post("/api/video/jobs/{job_id}/cancel")
async def cancel_video_job(job_id: str, user: CurrentUser = Depends(get_current_user)):
    repo = VideoDispatchRepo()
    job = repo.get_job(job_id)
    if job is None or (not user.is_admin and job.get("owner") != user.owner_key):
        raise HTTPException(status_code=404, detail="job not found")
    runtime = _dispatch_runtime()
    result = await run_in_threadpool(
        runtime.service.cancel_job,
        job_id,
        transport_factory=runtime.transport_factory,
    )
    return {
        "job_id": job_id,
        "state": result.get("state"),
        "error_detail": result.get("error_json"),
        "record_id": result.get("source_id") if result.get("source_kind") == "sandbox" else None,
    }


@router.get("/api/video/jobs/{job_id}")
async def get_video_job(job_id: str, user: CurrentUser = Depends(get_current_user)):
    job = VideoDispatchRepo().get_job(job_id)
    if job is None or (not user.is_admin and job.get("owner") != user.owner_key):
        raise HTTPException(status_code=404, detail="job not found")
    dispatch_phase = str(job.get("state") or "unknown")
    try:
        runtime = _dispatch_runtime()
        dispatch_phase = await run_in_threadpool(
            runtime.service.job_phase, job_id
        )
    except Exception:  # noqa: BLE001 - 诊断阶段不能阻断 job 可见性
        pass
    return {
        "job_id": job.get("job_id"),
        "state": job.get("state"),
        "dispatch_phase": dispatch_phase,
        "profile_id": job.get("profile_id"),
        "queue_deadline_at": job.get("queue_deadline_at"),
        "accepted_at": job.get("accepted_at"),
        "error_detail": job.get("error_json"),
        "source_kind": job.get("source_kind"),
        "record_id": job.get("source_id") if job.get("source_kind") == "sandbox" else None,
    }
