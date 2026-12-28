# -*- coding: utf-8 -*-
"""OpenHarness Sidecar FastAPI Wrapper（openharness-upload-storyboard-rewrite 6.2）。

端点：
- GET /healthz
- POST /storyboard-rewrite
- POST /storyboard-rewrite/{request_id}/cancel
"""
from __future__ import annotations

import asyncio
import hashlib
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
from logging.handlers import RotatingFileHandler
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from oh_json import parse_duration_estimate_stdout, parse_oh_stdout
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
OH_LOG_DIR = os.environ.get("OH_LOG_DIR", "/logs/openharness").strip() or "/logs/openharness"
_FILE_LOG_HANDLER: Optional[RotatingFileHandler] = None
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


def _safe_log_token(value: Any, limit: int = 64) -> str:
    raw = str(value or "")
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", raw)[:limit]
    if not cleaned:
        return uuid.uuid4().hex
    if len(cleaned) > limit - 9 or re.sub(r"[^A-Za-z0-9_.-]", "", raw) != cleaned:
        # 超长截断或含特殊字符替换时附加原值哈希后缀，避免不同 rid 映射到同一文件名
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        prefix = cleaned[: limit - 9].rstrip("_") or "rid"
        return f"{prefix}_{digest}"
    return cleaned


def _setup_file_logging() -> Optional[str]:
    """将 wrapper 与 uvicorn 运行日志同时写入 OH_LOG_DIR/sidecar-<stamp>.log（轮转），保留 stdout。"""
    global _FILE_LOG_HANDLER
    try:
        os.makedirs(OH_LOG_DIR, exist_ok=True)
        stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        path = os.path.join(OH_LOG_DIR, f"sidecar-{stamp}.log")
        handler = RotatingFileHandler(path, maxBytes=20 * 1024 * 1024, backupCount=5, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s"))
        handler.setLevel(os.environ.get("OH_LOG_LEVEL", "INFO").upper())
        root = logging.getLogger()
        root.addHandler(handler)
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)
        _FILE_LOG_HANDLER = handler
        return path
    except Exception as exc:  # noqa: BLE001
        logger.warning("[log] 初始化日志目录失败 %s: %s（仅保留控制台日志）", OH_LOG_DIR, type(exc).__name__)
        return None


def _persist_run_logs(safe_rid: str, run_state: Dict[str, Any]) -> Dict[str, str]:
    """保存单次 oh -p 的完整 stdout / stderr / 元数据 JSON，失败时额外存 result.text 原文（全部脱敏）。"""
    saved: Dict[str, str] = {}
    try:
        os.makedirs(OH_LOG_DIR, exist_ok=True)
        base = os.path.join(OH_LOG_DIR, f"oh-{safe_rid}")
        out_path = base + ".stdout.log"
        err_path = base + ".stderr.log"
        meta_path = base + ".meta.json"
        # stdout.log 直接存可读的格式化 JSON 正文（解析成功）或未转义原文（解析失败），不存带转义的单行信封
        readable_out = run_state.get("readable_result_text")
        if readable_out is None:
            readable_out = run_state.get("result_text") if run_state.get("result_text") is not None else (run_state.get("stdout_text") or "")
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(_redact(str(readable_out)).rstrip("\n") + "\n")
        with open(err_path, "w", encoding="utf-8") as fh:
            fh.write(_redact(run_state.get("stderr_text") or ""))
        saved = {"stdout": out_path, "stderr": err_path, "meta": meta_path}
        if isinstance(run_state.get("extra_log_files"), dict):
            saved.update(run_state["extra_log_files"])
        if run_state.get("save_result_text") and run_state.get("result_text") is not None:
            rt_path = base + ".result_text.txt"
            with open(rt_path, "w", encoding="utf-8") as fh:
                fh.write(_redact(str(run_state.get("result_text") or "")))
            saved["result_text"] = rt_path
        meta = {k: v for k, v in run_state.items() if k not in ("stdout_text", "stderr_text", "result_text", "readable_result_text", "extra_log_files")}
        meta["log_files"] = saved
        meta["saved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(meta_path, "w", encoding="utf-8") as fh:
            fh.write(_redact(json.dumps(meta, ensure_ascii=False, indent=2, default=str)))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[log] 保存单次 oh 运行日志失败 rid=%s: %s", safe_rid, type(exc).__name__)
    return saved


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


def _check_prompts_ready() -> Dict[str, Any]:
    problems: list[str] = []
    for label, path in (("系统提示词", SYSTEM_PROMPT_PATH), ("任务模板", TASK_TEMPLATE_PATH)):
        try:
            if not os.path.isfile(path):
                problems.append(f"{label}文件不存在: {path}")
                continue
            with open(path, "r", encoding="utf-8") as fh:
                content = fh.read()
            if not content.strip():
                problems.append(f"{label}文件为空: {path}")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{label}读取失败: {path} ({type(exc).__name__})")
    return {"prompts_ok": not problems, "prompt_errors": problems}


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _SEMAPHORE
    _SEMAPHORE = asyncio.Semaphore(OH_MAX_CONCURRENCY)
    log_file = _setup_file_logging()
    app.state.log_file = log_file
    _write_settings_json()
    ok_files, file_errs, skill_version = verify_skill(OH_SKILL_DIR)
    probe_info = await _run_dry_run_probe()
    prompt_check = _check_prompts_ready()
    app.state.selfcheck = {
        "skill_loaded": ok_files,
        "skill_version": skill_version,
        "skill_errors": file_errs,
        **probe_info,
        **prompt_check,
    }
    if not prompt_check["prompts_ok"]:
        logger.error("[startup] 提示词模板未就绪，/healthz 报 degraded 且拒绝分镜请求: %s", prompt_check["prompt_errors"])
    logger.info("[startup] selfcheck complete: %s", {k: v for k, v in app.state.selfcheck.items() if k != "skill_errors"})
    yield
    # 关闭时终止仍在运行的子进程组
    for entry in list(_RUNNING.values()):
        _kill_process_group(entry.get("proc"))
    if _FILE_LOG_HANDLER is not None:
        with suppress(Exception):
            logging.getLogger().removeHandler(_FILE_LOG_HANDLER)
            _FILE_LOG_HANDLER.close()


app = FastAPI(title="VideoClaw OpenHarness Sidecar", lifespan=lifespan)


@app.get("/healthz")
async def healthz() -> Dict[str, Any]:
    sc = getattr(app.state, "selfcheck", {}) or {}
    prompts_ok = bool(sc.get("prompts_ok", True))
    return {
        "status": "ok" if prompts_ok else "degraded",
        "prompts_ok": prompts_ok,
        "prompt_errors": sc.get("prompt_errors") or [],
        "model_configured": bool(OH_MODEL and OH_BASE_URL and OH_API_KEY),
        "skill_loaded": bool(sc.get("skill_loaded")),
        "dry_run_ok": bool(sc.get("dry_run_ok")),
        "readiness": sc.get("readiness"),
        "skill_version": sc.get("skill_version") or "",
        "openharness_version": "0.1.9",
        "log_dir": OH_LOG_DIR,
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


class DurationEstimateRequest(BaseModel):
    session_id: str = ""
    request_id: str = ""
    script_text: str
    options: Dict[str, Any] = Field(default_factory=dict)


DURATION_SYSTEM_PROMPT = (
    "你是专业影视时长评估助手。不调用任何工具，直接通读用户给出的剧本全文，一次性只输出要求的 JSON 对象，不要代码围栏。"
)
DURATION_ESTIMATE_PROMPT = """DURATION_ESTIMATE_TASK：请通读下面整本剧本，评估按正常影视节奏拍成片后的真实总时长（秒）。

评估要求：
1. 通读整篇剧情、场景划分、台词与动作，不要按“行数”机械相加。
2. 同一场景/镜头的【画面】描述、【AI提示词】、镜头说明是对同一个画面的不同描述，只能计一次时间，不能重复累加；【配乐／音效】【字幕】【过渡】【制作提示】等制作说明本身不额外占时长（画面需要停留的时间计入对应镜头）。
3. 说话台词按自然语速估算（中文约 4–4.5 字/秒，年长或情绪激动角色适当放缓）；现场对白与画外对白若同时发生只计一次；纯动作/转场/定帧镜头按真实动作所需时间估算（通常每镜头 3–6 秒）。
4. 剧本自带的时长标注（如“全片约 X–Y 秒”“≤N秒”）仅作参考，请结合全文判断其合理性，给出更可信的总时长与上下限区间；若剧本为多集，另给 episode_seconds 按集秒数。

只输出一个 JSON 对象（不含 Markdown 代码围栏）：
{{"estimated_total_seconds": 整数秒, "low_seconds": 整数下限秒, "high_seconds": 整数上限秒, "rationale": "80字以内依据说明", "scenes": [{{"name": "场景名", "seconds": 整数秒}}], "episode_seconds": [{{"episode_number": 1, "seconds": 整数秒}}]}}

【剧本全文】
{script_text}
"""


@app.post("/storyboard-rewrite")
async def storyboard_rewrite(body: StoryboardRewriteRequest, request: Request):
    script_text = str(body.script_text or "")
    if not script_text.strip():
        raise HTTPException(status_code=422, detail={"code": "invalid_request", "message": "script_text 不能为空"})
    mode_opt = str((body.options or {}).get("input_mode") or "Ref2VA")
    if mode_opt != "Ref2VA":
        raise HTTPException(status_code=422, detail={"code": "invalid_request", "message": f"首期仅支持 Ref2VA，收到 {mode_opt}"})
    sc = _check_service_ready()
    rid = str(body.request_id or "").strip() or uuid.uuid4().hex
    opts = body.options or {}
    timeout_s = float(opts.get("timeout") or WRAPPER_TIMEOUT_DEFAULT)
    max_turns = max(1, min(20, int(opts.get("max_turns") or OH_MAX_TURNS)))
    prompt = _render_task_prompt(script_text, body.asset_manifest, str(opts.get("extra_instructions") or ""))
    return await _execute_oh_job(
        rid=rid, session_id=str(body.session_id or ""), script_text=script_text,
        prompt=prompt, system_prompt=_build_system_prompt(), timeout_s=timeout_s, max_turns=max_turns,
        request=request, sc=sc, task_kind="storyboard_rewrite", parser=parse_oh_stdout,
    )


@app.post("/duration-estimate")
async def duration_estimate(body: DurationEstimateRequest, request: Request):
    script_text = str(body.script_text or "")
    if not script_text.strip():
        raise HTTPException(status_code=422, detail={"code": "invalid_request", "message": "script_text 不能为空"})
    # 时长评估不加载分镜 Skill 或分镜任务模板，只要求模型凭据已配置（自带评估提示词）
    sc = getattr(app.state, "selfcheck", {}) or {}
    if not (OH_MODEL and OH_BASE_URL and OH_API_KEY):
        raise HTTPException(
            status_code=503,
            detail={"code": "model_not_configured", "message": "OpenHarness 模型未配置（检查 OH_MODEL / OH_BASE_URL / OH_API_KEY）"},
        )
    opts = body.options or {}
    timeout_s = max(5.0, min(600.0, float(opts.get("timeout") or float(os.environ.get("OH_DURATION_TIMEOUT", "120")))))
    max_turns = max(1, min(5, int(opts.get("max_turns") or 3)))
    return await _execute_oh_job(
        rid=str(body.request_id or "").strip() or uuid.uuid4().hex,
        session_id=str(body.session_id or ""), script_text=script_text,
        prompt=DURATION_ESTIMATE_PROMPT.format(script_text=script_text), system_prompt=DURATION_SYSTEM_PROMPT,
        timeout_s=timeout_s, max_turns=max_turns, request=request, sc=sc,
        task_kind="duration_estimate", parser=parse_duration_estimate_stdout,
    )


def _check_service_ready() -> Dict[str, Any]:
    sc = getattr(app.state, "selfcheck", {}) or {}
    if not sc.get("prompts_ok", True):
        raise HTTPException(
            status_code=503,
            detail={"code": "model_not_configured", "message": "OpenHarness 提示词模板未就绪（检查提示词/模板挂载）：" + "; ".join(sc.get("prompt_errors") or [])},
        )
    if not (OH_MODEL and OH_BASE_URL and OH_API_KEY) or not sc.get("skill_loaded", False):
        raise HTTPException(
            status_code=503,
            detail={"code": "model_not_configured", "message": "OpenHarness 模型未配置或技能未正确加载（检查 OH_MODEL / OH_BASE_URL / OH_API_KEY 与 /healthz）"},
        )
    return sc


async def _execute_oh_job(*, rid: str, session_id: str, script_text: str, prompt: str, system_prompt: str,
                          timeout_s: float, max_turns: int, request: Request, sc: Dict[str, Any],
                          task_kind: str, parser) -> Dict[str, Any]:
    started = time.monotonic()
    safe_rid = _safe_log_token(rid)
    work_dir = tempfile.mkdtemp(prefix=f"oh_{safe_rid[:12]}_", dir="/tmp")

    entry: Dict[str, Any] = {"proc": None, "cancel_event": asyncio.Event(), "reason": ""}
    _RUNNING[rid] = entry
    proc: Optional[asyncio.subprocess.Process] = None
    comm_task: Optional[asyncio.Task] = None
    stderr_task: Optional[asyncio.Task] = None
    watchers: list[asyncio.Task] = []
    run_state: Dict[str, Any] = {
        "task_kind": task_kind,
        "request_id": rid,
        "session_id": session_id,
        "model": OH_MODEL,
        "max_tokens": OH_MAX_TOKENS,
        "max_turns": max_turns,
        "timeout_s": timeout_s,
        "script_chars": len(script_text),
        "stdout_text": "",
        "stderr_text": "",
        "rc": None,
        "termination_reason": "",
        "parse_ok": None,
        "parse_err": None,
        "diag": {},
        "result_text": None,
        "save_result_text": False,
    }
    stream_fh = None
    proc_fh = None
    collected_parts: list[str] = []
    stream_path = os.path.join(OH_LOG_DIR, f"oh-{safe_rid}.stream.jsonl")
    process_path = os.path.join(OH_LOG_DIR, f"oh-{safe_rid}.process.log")
    try:
        os.makedirs(OH_LOG_DIR, exist_ok=True)
        stream_fh = open(stream_path, "w", encoding="utf-8")
        proc_fh = open(process_path, "w", encoding="utf-8")
        run_state["extra_log_files"] = {"process_log": process_path, "stream_jsonl": stream_path}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[log] 过程日志文件创建失败 rid=%s: %s", rid, type(exc).__name__)

    def _record_stream_line(line: str) -> None:
        safe_line = _redact(line)
        if stream_fh is not None:
            with suppress(Exception):
                stream_fh.write(safe_line + "\n")
                stream_fh.flush()
        try:
            ev = json.loads(line, strict=False)
        except Exception:
            ev = None
        ts = time.strftime("%H:%M:%S")
        summary = None
        if isinstance(ev, dict):
            etype = str(ev.get("type") or "")
            if etype == "assistant_delta":
                collected_parts.append(str(ev.get("text") or ""))
                return
            if etype == "tool_started":
                tname = str(ev.get("tool_name") or "")
                tinput = _redact(json.dumps(ev.get("tool_input"), ensure_ascii=False, default=str))[:500]
                summary = f"{ts} → 工具调用 {tname} 输入: {tinput}"
                logger.info("[oh-process] rid=%s 工具调用 %s", rid, tname)
            elif etype == "tool_completed":
                tname = str(ev.get("tool_name") or "")
                tout = _redact(str(ev.get("output") or "")).replace("\n", " ⏎ ")[:600]
                summary = f"{ts} ← 工具返回 {tname} is_error={bool(ev.get('is_error'))} 输出: {tout}"
                logger.info("[oh-process] rid=%s 工具返回 %s err=%s", rid, tname, bool(ev.get("is_error")))
            elif etype == "assistant_complete":
                atxt = _redact(str(ev.get("text") or ""))
                atxt_preview = atxt[:300].replace("\n", " ")
                summary = f"{ts} ◆ 助手轮次完成（{len(atxt)}字）: {atxt_preview}"
                logger.info("[oh-process] rid=%s 助手轮次完成（%d字）: %s", rid, len(atxt), atxt_preview[:160])
            else:
                msg = _redact(str(ev.get("message") or ev.get("phase") or etype)).replace("\n", " ").replace("\r", " ")[:600]
                summary = f"{ts} [{etype}] {msg}"
                logger.info("[oh-process] rid=%s %s: %s", rid, etype, msg[:160])
        else:
            summary = f"{ts} [raw] {_redact(line)[:500]}"
        if proc_fh is not None and summary:
            with suppress(Exception):
                proc_fh.write(summary + "\n")
                proc_fh.flush()

    async def _pump_stdout_and_wait() -> tuple[bytes, bytes]:
        try:
            async for raw_line in proc.stdout:
                sline = raw_line.decode("utf-8", "replace").rstrip("\r\n")
                if sline.strip():
                    _record_stream_line(sline)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[oh] stdout 流读取异常 rid=%s: %s", rid, type(exc).__name__)
        try:
            rc = await asyncio.wait_for(proc.wait(), timeout=5.0)
        except Exception:  # noqa: BLE001
            rc = proc.returncode if proc.returncode is not None else -1
        try:
            err_bytes = await asyncio.wait_for(stderr_task, timeout=5.0)
        except Exception:  # noqa: BLE001
            err_bytes = b""
        result_line = json.dumps({"type": "result", "text": "".join(collected_parts).strip()}, ensure_ascii=False)
        return result_line.encode("utf-8"), err_bytes

    try:
        assert _SEMAPHORE is not None
        async with _SEMAPHORE:
            # 排队期间若已被取消则不启动子进程
            if entry["cancel_event"].is_set():
                run_state["termination_reason"] = "cancelled_queued"
                raise HTTPException(status_code=502, detail={"code": "cancelled", "message": "调用在排队期间被取消"})

            # 计时从拿到执行并发额度后开始，超时与 elapsed_ms 均只衡量实际 oh 执行阶段
            started = time.monotonic()
            cmd = [
                OH_BIN, "-p", prompt,
                "--output-format", "stream-json",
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
                limit=4 * 1024 * 1024,
            )
            entry["proc"] = proc
            stderr_task = asyncio.create_task(proc.stderr.read())
            comm_task = asyncio.create_task(_pump_stdout_and_wait())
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
                run_state["termination_reason"] = reason
                _kill_process_group(proc)
                with suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(comm_task), timeout=5.0)
                if comm_task.done() and not comm_task.cancelled():
                    with suppress(Exception):
                        partial_out, partial_err = comm_task.result()
                        run_state["stdout_text"] = partial_out.decode("utf-8", "replace")
                        run_state["stderr_text"] = partial_err.decode("utf-8", "replace")
                if proc is not None:
                    run_state["rc"] = proc.returncode
                logger.info("[oh] terminated rid=%s reason=%s elapsed=%.1fs", rid, reason, time.monotonic() - started)
                if reason == "timeout":
                    raise HTTPException(status_code=504, detail={"code": "timeout", "message": f"oh 调用超时（超过 {timeout_s:g}s），子进程组已终止"})
                if reason == "cancelled":
                    raise HTTPException(status_code=502, detail={"code": "cancelled", "message": "oh 调用已按请求取消并终止子进程组"})
                raise HTTPException(status_code=502, detail={"code": "client_disconnected", "message": "客户端断开，已终止 oh 子进程组"})

            out_bytes, err_bytes = comm_task.result()
            run_state["stdout_text"] = out_bytes.decode("utf-8", "replace")
            run_state["stderr_text"] = err_bytes.decode("utf-8", "replace")
            run_state["rc"] = proc.returncode if proc is not None else -1

        rc = run_state.get("rc") if run_state.get("rc") is not None else -1
        run_state["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        stderr_text = str(run_state.get("stderr_text") or "")
        stdout_text = str(run_state.get("stdout_text") or "")
        hint = f"（原始输出已存至 Sidecar 日志目录 oh-{safe_rid}.*）"

        if rc != 0:
            logger.warning("[oh] non-zero exit=%s rid=%s stderr=%s", rc, rid, _redact(stderr_text)[-300:])
            raise HTTPException(status_code=502, detail={"code": "oh_failed", "message": f"oh 进程退出码非 0（exit={rc}）{hint}"})

        task, parse_err, diag = parser(stdout_text)
        if task is None:
            result_text = diag.pop("result_text", None)
            run_state.update({
                "parse_ok": False,
                "parse_err": parse_err,
                "diag": diag,
                "result_text": result_text,
                "save_result_text": True,
            })
            safe_diag = {k: v for k, v in diag.items() if k not in ("preview_head", "preview_tail")}
            logger.warning(
                "[oh] parse failed rid=%s err=%s diag=%s preview_head=%r preview_tail=%r stderr_tail=%s",
                rid, parse_err, safe_diag,
                _redact(str(diag.get("preview_head") or "")),
                _redact(str(diag.get("preview_tail") or "")),
                _redact(stderr_text)[-200:],
            )
            # 错误统一映射为错误码，不透传 stderr 原文
            msg = "oh 结果为空（模型可能调用失败）" if parse_err and "为空" in parse_err else (parse_err or "oh 输出解析失败")
            raise HTTPException(status_code=502, detail={"code": "oh_failed", "message": f"{msg}{hint}"})

        run_state["parse_ok"] = True
        run_state["diag"] = diag

        # 防御性脱敏：确保任何字符串字段不含凭据
        serialized = _redact(json.dumps(task, ensure_ascii=False))
        clean_task = json.loads(serialized)
        run_state["readable_result_text"] = json.dumps(clean_task, ensure_ascii=False, indent=2)
        return {
            "result": clean_task,
            "meta": {
                "model": OH_MODEL,
                "elapsed_ms": run_state["elapsed_ms"],
                "openharness_version": "0.1.9",
                "skill_version": sc.get("skill_version") or "",
            },
        }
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
            run_state["rc"] = proc.returncode
        if run_state.get("rc") is None and proc is not None:
            run_state["rc"] = proc.returncode
        if not run_state.get("termination_reason") and entry.get("reason"):
            run_state["termination_reason"] = str(entry.get("reason"))
        _RUNNING.pop(rid, None)
        shutil.rmtree(work_dir, ignore_errors=True)
        if run_state.get("elapsed_ms") is None or "elapsed_ms" not in run_state:
            run_state["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        if proc_fh is not None:
            with suppress(Exception):
                proc_fh.write(
                    f"[结束] rc={run_state.get('rc')} elapsed_ms={run_state.get('elapsed_ms')} "
                    f"termination_reason={run_state.get('termination_reason') or '-'}\n"
                )
                proc_fh.flush()
                proc_fh.close()
        if stream_fh is not None:
            with suppress(Exception):
                stream_fh.flush()
                stream_fh.close()
        for extra_task in (stderr_task, comm_task):
            if extra_task is not None and not extra_task.done():
                extra_task.cancel()
                with suppress(BaseException):
                    await extra_task
        saved_logs = _persist_run_logs(safe_rid, run_state)
        if saved_logs:
            logger.info("[oh] run logs saved rid=%s meta=%s", rid, saved_logs.get("meta"))




__all__ = ["app"]
