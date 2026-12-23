# -*- coding: utf-8 -*-
"""OpenHarness Sidecar FastAPI Wrapper（openharness-upload-storyboard-rewrite 6.2）。

端点：
- GET /healthz
- POST /storyboard-rewrite
- POST /storyboard-rewrite/{request_id}/cancel
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import tempfile
import time
import uuid
from contextlib import asynccontextmanager, suppress
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from oh_json import parse_oh_stdout
from verify_skill import verify_skill

logging.basicConfig(level=os.environ.get("OH_LOG_LEVEL", "INFO"))
logger = logging.getLogger("openharness-wrapper")

SKILL_NAME = "videoclaw-ref2va-storyboard"
DEFAULT_SKILL_DIR = "/root/.openharness/skills/videoclaw-ref2va-storyboard"
OH_CONFIG_DIR = "/root/.openharness"
OH_BIN = os.environ.get("OH_BIN", "/opt/venv/bin/oh")
if not os.path.exists(OH_BIN):
    OH_BIN = os.environ.get("OH_BIN", "oh")
OH_MODEL = os.environ.get("OH_MODEL", "").strip()
OH_BASE_URL = os.environ.get("OH_BASE_URL", "").strip()
OH_API_KEY = os.environ.get("OH_API_KEY", "")
OH_API_FORMAT = os.environ.get("OH_API_FORMAT", "openai").strip() or "openai"
OH_REQUEST_TIMEOUT = int(os.environ.get("OH_REQUEST_TIMEOUT", "600"))
OH_MAX_CONCURRENCY = max(1, int(os.environ.get("OH_MAX_CONCURRENCY", "2")))
OH_MAX_TURNS = max(1, min(20, int(os.environ.get("OH_MAX_TURNS", "12"))))
OH_MAX_TOKENS = max(4096, int(os.environ.get("OH_MAX_TOKENS", "65536")))
OH_SKILL_DIR = os.environ.get("OH_SKILL_DIR", DEFAULT_SKILL_DIR)
SYSTEM_PROMPT_PATH = os.environ.get("OH_SYSTEM_PROMPT_PATH", "/opt/oh-wrapper/prompts/system_zh.txt")
TASK_TEMPLATE_PATH = os.environ.get("OH_TASK_TEMPLATE_PATH", "/opt/oh-wrapper/prompts/storyboard_task_zh.txt")
WRAPPER_TIMEOUT_DEFAULT = float(os.environ.get("OH_REQUEST_TIMEOUT", str(OH_REQUEST_TIMEOUT)))

# 只读护栏：openharness 0.1.9 的 -p 模式不消费 CLI --allowed-tools，真实生效点是
# <OPENHARNESS_CONFIG_DIR>/settings.json 的 permission.denied_tools。
DENIED_TOOLS = [
    "bash", "write_file", "edit_file", "notebook_edit", "image_generation",
    "web_fetch", "web_search", "agent", "task_create", "team_create", "cron_create",
    "mcp_auth", "config", "enter_worktree",
]
DISALLOWED_CLI = ",".join(DENIED_TOOLS)

SYSTEM_PROMPT_OVERRIDE = """

## 本次任务输出形式覆盖说明（最高优先级）
1. 本次为「分镜与提示词一次性输出」任务：上方规则 8 中「以纯文本代码块完整输出、代码块外只允许一行模式说明」**不适用于整体回复**。整体回复必须是一个不含 markdown 代码围栏的 JSON 对象；
2. 六段式结构、标签与时间记法规范仅约束每个 `items[].rewritten_prompt` 字符串内部；时长以每段 `total_duration`（5–15 秒）为准；
3. **禁止输出任何前导说明文字**：工具调用轮次的可见文本必须为空，不要写「我先加载 skill」之类的话；完成所有工具调用后，直接输出最终 JSON 对象。
"""

_RUNNING: Dict[str, Dict[str, Any]] = {}
_SEMAPHORE: Optional[asyncio.Semaphore] = None


class StoryboardRewriteRequest(BaseModel):
    session_id: str = ""
    request_id: str = ""
    script_text: str
    asset_manifest: str = ""
    options: Dict[str, Any] = Field(default_factory=dict)


def _write_settings_json() -> None:
    os.makedirs(OH_CONFIG_DIR, exist_ok=True)
    settings_path = os.path.join(OH_CONFIG_DIR, "settings.json")
    payload = {
        "permission": {
            "mode": "default",
            "denied_tools": list(DENIED_TOOLS),
            "denied_commands": ["*"],
        },
        "max_tokens": OH_MAX_TOKENS,
    }
    with open(settings_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)


def _build_system_prompt() -> str:
    base = ""
    if os.path.exists(SYSTEM_PROMPT_PATH):
        with open(SYSTEM_PROMPT_PATH, "r", encoding="utf-8") as fh:
            base = fh.read().strip()
    return (base + "\n" + SYSTEM_PROMPT_OVERRIDE) if base else SYSTEM_PROMPT_OVERRIDE.strip()


def _render_task_prompt(script_text: str, asset_manifest: str, extra_instructions: str) -> str:
    with open(TASK_TEMPLATE_PATH, "r", encoding="utf-8") as fh:
        template = fh.read()
    retry_section = ""
    extra = str(extra_instructions or "").strip()
    if extra:
        retry_section = "\n\n【上次输出修正要求】\n" + extra
    ref_dir = os.path.join(OH_SKILL_DIR, "references")
    return template.format(
        ref_en_path=os.path.join(ref_dir, "ref-en.txt"),
        base_en_path=os.path.join(ref_dir, "base-en.txt"),
        asset_manifest=asset_manifest or "（暂无已选中参考图）",
        script_text=script_text,
        retry_section=retry_section,
    )


def _redact(text: str) -> str:
    if not text:
        return ""
    out = str(text)
    if OH_API_KEY:
        out = out.replace(OH_API_KEY, "***REDACTED***")
    return out


def _apply_api_key_credentials(cmd: list[str], env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """凭据优先经子进程环境变量注入，避免出现在 /proc/<pid>/cmdline 命令行参数中。"""
    if not OH_API_KEY:
        return cmd, env
    fmt = (OH_API_FORMAT or "").strip().lower()
    if fmt == "openai":
        env["OPENAI_API_KEY"] = OH_API_KEY
        env["OPENHARNESS_OPENAI_API_KEY"] = OH_API_KEY
        return cmd, env
    if fmt == "anthropic":
        env["ANTHROPIC_API_KEY"] = OH_API_KEY
        return cmd, env
    return cmd + ["--api-key", OH_API_KEY], env


def _kill_process_group(proc: Optional[asyncio.subprocess.Process]) -> None:
    if proc is None or proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def _run_dry_run_probe() -> Dict[str, Any]:
    env = dict(os.environ, OPENHARNESS_CONFIG_DIR=OH_CONFIG_DIR, OPENHARNESS_MAX_TOKENS=str(OH_MAX_TOKENS))
    cmd = [
        OH_BIN, "--dry-run", "-p", "probe", "--output-format", "json",
        "--max-turns", str(OH_MAX_TURNS), "--api-format", OH_API_FORMAT,
    ]
    if OH_BASE_URL:
        cmd += ["--base-url", OH_BASE_URL]
    cmd, env = _apply_api_key_credentials(cmd, env)
    if OH_MODEL:
        cmd += ["-m", OH_MODEL]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd="/tmp", env=env, start_new_session=True,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=45)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[selfcheck] dry-run exception: %s", type(exc).__name__)
        return {"dry_run_ok": False, "detail": f"dry-run 异常: {type(exc).__name__}"}
    if proc.returncode != 0:
        logger.warning("[selfcheck] dry-run non-zero exit=%s stderr=%s", proc.returncode, _redact(err.decode("utf-8", "replace"))[-300:])
        return {"dry_run_ok": False, "detail": f"dry-run 退出码 {proc.returncode}"}
    try:
        data = json.loads(out.decode("utf-8", "replace").strip())
    except Exception:
        return {"dry_run_ok": False, "detail": "dry-run stdout 非 JSON"}
    skills = [s for s in (data.get("skills") or []) if isinstance(s, dict) and s.get("name") == SKILL_NAME]
    settings_info = data.get("settings") or {}
    gateway_ok = bool(settings_info.get("base_url") == OH_BASE_URL) if OH_BASE_URL else True
    model_ok = bool(settings_info.get("model") == OH_MODEL) if OH_MODEL else True
    skill_ok = len(skills) == 1
    ready = (data.get("readiness") or {}).get("level")
    dry_ok = skill_ok and gateway_ok and model_ok and (ready == "ready" if (OH_MODEL and OH_BASE_URL and OH_API_KEY) else True)
    return {
        "dry_run_ok": dry_ok,
        "skill_registered": skill_ok,
        "gateway_resolved": gateway_ok and model_ok,
        "readiness": ready,
        "oh_version": data.get("entrypoint") or "",
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _SEMAPHORE
    _SEMAPHORE = asyncio.Semaphore(OH_MAX_CONCURRENCY)
    _write_settings_json()
    ok_files, file_errs, skill_version = verify_skill(OH_SKILL_DIR)
    probe_info = await _run_dry_run_probe()
    app.state.selfcheck = {
        "skill_loaded": ok_files,
        "skill_version": skill_version,
        "skill_errors": file_errs,
        **probe_info,
    }
    logger.info("[startup] selfcheck complete: %s", {k: v for k, v in app.state.selfcheck.items() if k != "skill_errors"})
    yield
    # 关闭时终止仍在运行的子进程组
    for entry in list(_RUNNING.values()):
        _kill_process_group(entry.get("proc"))


app = FastAPI(title="VideoClaw OpenHarness Sidecar", lifespan=lifespan)


@app.get("/healthz")
async def healthz() -> Dict[str, Any]:
    sc = getattr(app.state, "selfcheck", {}) or {}
    return {
        "status": "ok",
        "model_configured": bool(OH_MODEL and OH_BASE_URL and OH_API_KEY),
        "skill_loaded": bool(sc.get("skill_loaded")),
        "dry_run_ok": bool(sc.get("dry_run_ok")),
        "readiness": sc.get("readiness"),
        "skill_version": sc.get("skill_version") or "",
        "openharness_version": "0.1.9",
    }


@app.post("/storyboard-rewrite/{request_id}/cancel")
async def cancel_storyboard_rewrite(request_id: str) -> Dict[str, Any]:
    entry = _RUNNING.get(request_id)
    if not entry:
        return {"cancelled": False, "request_id": request_id}
    entry["reason"] = "cancelled"
    event: Optional[asyncio.Event] = entry.get("cancel_event")
    if event is not None:
        event.set()
    _kill_process_group(entry.get("proc"))
    return {"cancelled": True, "request_id": request_id}


@app.post("/storyboard-rewrite")
async def storyboard_rewrite(body: StoryboardRewriteRequest, request: Request):
    script_text = str(body.script_text or "")
    if not script_text.strip():
        raise HTTPException(status_code=422, detail={"code": "invalid_request", "message": "script_text 不能为空"})
    mode_opt = str((body.options or {}).get("input_mode") or "Ref2VA")
    if mode_opt != "Ref2VA":
        raise HTTPException(status_code=422, detail={"code": "invalid_request", "message": f"首期仅支持 Ref2VA，收到 {mode_opt}"})

    sc = getattr(app.state, "selfcheck", {}) or {}
    if not (OH_MODEL and OH_BASE_URL and OH_API_KEY) or not sc.get("skill_loaded", False):
        raise HTTPException(
            status_code=503,
            detail={"code": "model_not_configured", "message": "OpenHarness 模型未配置或技能未正确加载（检查 OH_MODEL / OH_BASE_URL / OH_API_KEY 与 /healthz）"},
        )

    rid = str(body.request_id or "").strip() or uuid.uuid4().hex
    opts = body.options or {}
    timeout_s = float(opts.get("timeout") or WRAPPER_TIMEOUT_DEFAULT)
    max_turns = int(opts.get("max_turns") or OH_MAX_TURNS)
    max_turns = max(1, min(20, max_turns))
    extra_instructions = str(opts.get("extra_instructions") or "")
    prompt = _render_task_prompt(script_text, body.asset_manifest, extra_instructions)
    system_prompt = _build_system_prompt()

    started = time.monotonic()
    work_dir = tempfile.mkdtemp(prefix=f"oh_{rid[:12]}_", dir="/tmp")

    entry: Dict[str, Any] = {"proc": None, "cancel_event": asyncio.Event(), "reason": ""}
    _RUNNING[rid] = entry
    proc: Optional[asyncio.subprocess.Process] = None
    comm_task: Optional[asyncio.Task] = None
    watchers: list[asyncio.Task] = []

    try:
        assert _SEMAPHORE is not None
        async with _SEMAPHORE:
            # 排队期间若已被取消则不启动子进程
            if entry["cancel_event"].is_set():
                raise HTTPException(status_code=502, detail={"code": "cancelled", "message": "调用在排队期间被取消"})

            # 计时从拿到执行并发额度后开始，超时与 elapsed_ms 均只衡量实际 oh 执行阶段
            started = time.monotonic()
            cmd = [
                OH_BIN, "-p", prompt,
                "--output-format", "json",
                "--append-system-prompt", system_prompt,
                "--disallowed-tools", DISALLOWED_CLI,
                "--max-turns", str(max_turns),
                "--api-format", OH_API_FORMAT,
                "--base-url", OH_BASE_URL,
                "-m", OH_MODEL,
            ]
            env = dict(os.environ, OPENHARNESS_CONFIG_DIR=OH_CONFIG_DIR, OPENHARNESS_MAX_TOKENS=str(OH_MAX_TOKENS))
            cmd, env = _apply_api_key_credentials(cmd, env)
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=work_dir,
                env=env,
                start_new_session=True,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            entry["proc"] = proc
            comm_task = asyncio.create_task(proc.communicate())
            cancel_task = asyncio.create_task(entry["cancel_event"].wait())

            async def _watch_disconnect() -> bool:
                while True:
                    if await request.is_disconnected():
                        return True
                    await asyncio.sleep(0.5)

            disc_task = asyncio.create_task(_watch_disconnect())
            watchers = [cancel_task, disc_task]

            done, _pending = await asyncio.wait(
                {comm_task, cancel_task, disc_task},
                timeout=timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if comm_task not in done:
                if entry["cancel_event"].is_set():
                    reason = "cancelled"
                elif disc_task in done and disc_task.result() is True:
                    reason = "client_disconnected"
                else:
                    reason = "timeout"
                entry["reason"] = reason
                _kill_process_group(proc)
                with suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(comm_task), timeout=5.0)
                logger.info("[oh] terminated rid=%s reason=%s elapsed=%.1fs", rid, reason, time.monotonic() - started)
                if reason == "timeout":
                    raise HTTPException(status_code=504, detail={"code": "timeout", "message": f"oh 调用超时（超过 {timeout_s:g}s），子进程组已终止"})
                if reason == "cancelled":
                    raise HTTPException(status_code=502, detail={"code": "cancelled", "message": "oh 调用已按请求取消并终止子进程组"})
                raise HTTPException(status_code=502, detail={"code": "client_disconnected", "message": "客户端断开，已终止 oh 子进程组"})

            out_bytes, err_bytes = comm_task.result()
    finally:
        for t in watchers:
            if not t.done():
                t.cancel()
            with suppress(BaseException):
                await t
        if proc is not None and proc.returncode is None:
            _kill_process_group(proc)
            if comm_task is not None:
                with suppress(BaseException):
                    await asyncio.wait_for(asyncio.shield(comm_task), timeout=5.0)
        _RUNNING.pop(rid, None)
        shutil.rmtree(work_dir, ignore_errors=True)

    rc = proc.returncode if proc is not None else -1
    elapsed_ms = int((time.monotonic() - started) * 1000)
    stderr_text = err_bytes.decode("utf-8", "replace")
    if rc != 0:
        logger.warning("[oh] non-zero exit=%s rid=%s stderr=%s", rc, rid, _redact(stderr_text)[-300:])
        raise HTTPException(status_code=502, detail={"code": "oh_failed", "message": f"oh 进程退出码非 0（exit={rc}）"})

    stdout_text = out_bytes.decode("utf-8", "replace")
    task, parse_err, diag = parse_oh_stdout(stdout_text)
    if task is None:
        logger.warning("[oh] parse failed rid=%s err=%s diag=%s stderr=%s", rid, parse_err, {k: diag.get(k) for k in ("text_len", "candidate_mode")}, _redact(stderr_text)[-200:])
        # 错误统一映射为错误码，不透传 stderr 原文
        msg = "oh 结果为空（模型可能调用失败）" if parse_err and "为空" in parse_err else (parse_err or "oh 输出解析失败")
        raise HTTPException(status_code=502, detail={"code": "oh_failed", "message": msg})

    # 防御性脱敏：确保任何字符串字段不含凭据
    serialized = _redact(json.dumps(task, ensure_ascii=False))
    clean_task = json.loads(serialized)
    return {
        "result": clean_task,
        "meta": {
            "model": OH_MODEL,
            "elapsed_ms": elapsed_ms,
            "openharness_version": "0.1.9",
            "skill_version": sc.get("skill_version") or "",
        },
    }


__all__ = ["app"]
