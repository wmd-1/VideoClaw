#!/opt/venv/bin/python
# -*- coding: utf-8 -*-
"""Sidecar 容器内契约测试（在 Sidecar 容器内以 /opt/venv/bin/python 执行，不依赖外部 pytest）。

覆盖任务 6.2 / 6.3：
- 真实 oh --dry-run 启动自检与 /healthz（skill_loaded / model_configured / dry_run_ok）；
- verify_skill.py sha256 校验通过；
- 模型未配置返回 503 model_not_configured；
- 非 0 退出、空文本（rc=0）、非 JSON 输出映射 502 且不透传 stderr / 凭据；
- 超时终止子进程组（含孙进程）映射 504；
- asyncio 信号量并发上限；
- /cancel 主动取消与客户端断开均终止子进程；
- 参数错误 422。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

PASS_COUNT = 0
APP_DIR = "/opt/oh-wrapper-src" if os.path.exists("/opt/oh-wrapper-src/app.py") else "/opt/oh-wrapper"


def ok(name: str, detail: str = "") -> None:
    global PASS_COUNT
    PASS_COUNT += 1
    print(f"PASS {name}{(' — ' + detail) if detail else ''}", flush=True)


def http(method: str, url: str, body: dict | None = None, timeout: float = 30) -> tuple[int, dict, str]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {}
        return exc.code, parsed, raw


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(env_extra: dict, port: int) -> subprocess.Popen:
    env = dict(os.environ)
    for k, v in env_extra.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = str(v)
    for pkey, baked in (("OH_SYSTEM_PROMPT_PATH", "/opt/oh-wrapper/prompts/system_zh.txt"), ("OH_TASK_TEMPLATE_PATH", "/opt/oh-wrapper/prompts/storyboard_task_zh.txt")):
        cur = env.get(pkey, "")
        if pkey not in env_extra and cur and not os.path.exists(cur):
            env[pkey] = baked
    # 重定向到临时文件而非 PIPE：避免中途不读管道导致缓冲区写满阻塞 uvicorn 事件循环
    log_path = f"/tmp/oh_contract_server_{port}.log"
    fh = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        ["/opt/venv/bin/python", "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port), "--app-dir", APP_DIR],
        env=env, cwd=APP_DIR, stdout=fh, stderr=subprocess.STDOUT,
    )
    proc._log_fh = fh
    proc._log_path = log_path
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 60
    while time.time() < deadline:
        if proc.poll() is not None:
            fh.flush()
            out = open(log_path, encoding="utf-8").read() if os.path.exists(log_path) else ""
            raise RuntimeError(f"uvicorn exited early: {out[-1500:]}")
        try:
            code, body, _ = http("GET", base + "/healthz", timeout=3)
            if code == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.4)
    proc.kill()
    raise RuntimeError("uvicorn did not become healthy within 60s")


def stop_server(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()
        proc.wait(timeout=5)
    fh = getattr(proc, "_log_fh", None)
    if fh is not None:
        fh.close()


def make_mock_oh(path: str) -> str:
    mock_code = r'''#!/opt/venv/bin/python
import json, os, subprocess, sys, time, fcntl

argv = sys.argv[1:]

def emit_result(text_str):
    if "--output-format" in argv and argv[argv.index("--output-format") + 1] == "stream-json":
        if text_str:
            print(json.dumps({"type": "assistant_delta", "text": text_str}, ensure_ascii=False), flush=True)
        print(json.dumps({"type": "assistant_complete", "text": text_str}, ensure_ascii=False), flush=True)
    else:
        print(json.dumps({"type": "result", "text": text_str}, ensure_ascii=False), flush=True)
if "--dry-run" in argv:
    print(json.dumps({
        "mode": "dry-run",
        "settings": {"model": "mock-model", "base_url": "http://mock-gw/v1", "api_format": "openai"},
        "skills": [{"name": "videoclaw-ref2va-storyboard", "source": "user"}],
        "readiness": {"level": "ready"},
    }))
    sys.exit(0)

prompt = argv[argv.index("-p") + 1] if "-p" in argv else ""
api_key = ""
if "--api-key" in argv:
    api_key = argv[argv.index("--api-key") + 1]

if "SCENARIO_TRACE" in prompt:
    print(json.dumps({"type": "tool_started", "tool_name": "read_file", "tool_input": {"path": "/skill/ref-en.txt"}}, ensure_ascii=False), flush=True)
    print(json.dumps({"type": "tool_completed", "tool_name": "read_file", "output": "ref guide content", "is_error": False}), flush=True)
    print(json.dumps({"type": "system", "message": "自检完成\n第二行说明"}), flush=True)
    emit_result(json.dumps({"storyboard": {"episodes": []}, "prompt_rewrite": {"items": []}}, ensure_ascii=False))
    sys.exit(0)

if "SCENARIO_CHECK_ENV_KEY" in prompt:
    # 凭据必须经环境变量到达子进程，且不出现在 argv
    env_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or ""
    if "--api-key" in argv or not env_key:
        emit_result(json.dumps({"env_ok": False}))
        sys.exit(0)
    emit_result(json.dumps({"env_ok": True, "key_echo": env_key, "max_tokens_env": os.environ.get("OPENHARNESS_MAX_TOKENS")}))
    sys.exit(0)

if "SCENARIO_FAIL_EXIT" in prompt:
    print("fatal error token=" + api_key, file=sys.stderr)
    sys.exit(7)
if "SCENARIO_EMPTY" in prompt:
    emit_result("")
    sys.exit(0)
if "SCENARIO_BAD_JSON" in prompt:
    emit_result("I cannot produce JSON right now")
    sys.exit(0)

if "SCENARIO_COUNT" in prompt:
    lock_path = "/tmp/oh_concurrency_state.json"
    lock_fd = open("/tmp/oh_concurrency.lock", "w")
    fcntl.flock(lock_fd, fcntl.LOCK_EX)
    st = {"active": 0, "max_active": 0}
    if os.path.exists(lock_path):
        st = json.load(open(lock_path))
    st["active"] += 1
    st["max_active"] = max(st["max_active"], st["active"])
    json.dump(st, open(lock_path, "w"))
    fcntl.flock(lock_fd, fcntl.LOCK_UN)
    time.sleep(1.2)
    fcntl.flock(lock_fd, fcntl.LOCK_EX)
    st = json.load(open(lock_path))
    st["active"] -= 1
    json.dump(st, open(lock_path, "w"))
    fcntl.flock(lock_fd, fcntl.LOCK_UN)

if "SCENARIO_SLEEP" in prompt:
    # 孙进程用于验证进程组整体被杀
    child = subprocess.Popen(["sleep", "300"])
    print(f"started_child_pid={child.pid}", file=sys.stderr, flush=True)
    time.sleep(300)

if "SCENARIO_LONG" in prompt:
    time.sleep(120)

if "DURATION_ESTIMATE_TASK" in prompt:
    if "DUR_BAD_OUTPUT" in prompt:
        emit_result("模型没有按约定给出秒数")
        sys.exit(0)
    if "DUR_SLOW_SCRIPT" in prompt:
        child = subprocess.Popen(["sleep", "300"])
        time.sleep(300)
    dur_obj = {"estimated_total_seconds": 88, "low_seconds": 85, "high_seconds": 90, "rationale": "合并同镜头画面与提示词描述后评估", "scenes": [{"name": "场景一", "seconds": 13}], "episode_seconds": [{"episode_number": 1, "seconds": 88}]}
    emit_result(json.dumps(dur_obj, ensure_ascii=False))
    sys.exit(0)

if "SCENARIO_LITERAL_NL" in prompt:
    # 字符串值内含真实换行（未转义 \n）的任务 JSON
    raw_obj = '{"storyboard": {"episodes": [{"episode_number": 1, "segments": []}]}, "prompt_rewrite": {"items": [{"id": "s1", "rewritten_prompt": "第一行\n第二行"}]}}'
    emit_result(raw_obj)
    sys.exit(0)

if "SCENARIO_TRUNCATED_JSON" in prompt:
    # 约 40k 字符的半截 JSON（模拟 max_tokens 截断）
    raw_obj = '{"storyboard": {"episodes": [{"episode_number": 1, "segments": [' + '{"segment_id":"seg_01_01","content":"' + ("雨夜街道" * 10000)
    emit_result(raw_obj)
    sys.exit(0)

if "SCENARIO_PREFIX_TRUNC" in prompt:
    raw_obj = '好的，结果如下：\n{"storyboard": {"episodes": [{"episode_number": 1, "segments": [' + '{"segment_id":"seg_01_01","content":"' + ("雨夜街道" * 10000)
    emit_result(raw_obj)
    sys.exit(0)

print("mock normal stderr secret=" + (os.environ.get("OPENAI_API_KEY") or ""), file=sys.stderr, flush=True)

task = {"storyboard": {"episodes": []}, "prompt_rewrite": {"items": []}, "cleaning_report": {"ignored": []}, "self_check": {}, "echo_key": api_key}
emit_result(json.dumps(task))
'''
    with open(path, "w") as fh:
        fh.write(mock_code)
    os.chmod(path, 0o755)
    return path


def count_proc(pattern: str) -> int:
    out = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
    return sum(1 for ln in out.splitlines() if pattern in ln and "ps -eo" not in ln and "contract_test.py" not in ln)


def main() -> None:
    # 0) verify_skill.py 在容器内直接执行通过（任务 6.3）
    res = subprocess.run(["/opt/venv/bin/python", "/opt/oh-wrapper/verify_skill.py"], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert "OK:" in res.stdout
    ok("6.3 verify_skill_sha256", "references sha256 与 VERSION 一致")

    gw_key = os.environ.get("CONTRACT_REAL_OH_API_KEY", "")
    gw_url = os.environ.get("CONTRACT_REAL_OH_BASE_URL", "https://ws-yivbyk62whpmimlx.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")

    # 1) 真实 oh dry-run 自检 + /healthz（有模型配置）
    if gw_key:
        p_real = free_port()
        proc = start_server({"OH_MODEL": "deepseek-v4.1-flash-1017", "OH_BASE_URL": gw_url, "OH_API_KEY": gw_key}, p_real)
        try:
            code, hz, _ = http("GET", f"http://127.0.0.1:{p_real}/healthz")
            assert code == 200 and hz["status"] == "ok" and hz["model_configured"] is True
            assert hz["skill_loaded"] is True and hz["dry_run_ok"] is True, hz
            ok("6.2 real_oh_dry_run_healthz", f"skill_loaded={hz['skill_loaded']} dry_run_ok={hz['dry_run_ok']} readiness={hz['readiness']}")
        finally:
            stop_server(proc)

    # 2) 模型未配置：/healthz 报 model_configured=false，POST 返回 503 model_not_configured
    p_un = free_port()
    proc = start_server({"OH_MODEL": "", "OH_BASE_URL": "", "OH_API_KEY": ""}, p_un)
    try:
        code, hz, _ = http("GET", f"http://127.0.0.1:{p_un}/healthz")
        assert code == 200 and hz["model_configured"] is False and hz["skill_loaded"] is True
        code, body, _ = http("POST", f"http://127.0.0.1:{p_un}/storyboard-rewrite", {"script_text": "hello", "asset_manifest": ""})
        assert code == 503 and (body.get("detail") or {}).get("code") == "model_not_configured", body
        ok("6.2 model_not_configured_503")
    finally:
        stop_server(proc)

    # 3) Mock oh 场景测试
    os.makedirs("/tmp/oh_mock", exist_ok=True)
    mock_bin = make_mock_oh("/tmp/oh_mock/mock_oh.py")
    mock_env = {
        "OH_BIN": mock_bin,
        "OH_MODEL": "mock-model",
        "OH_BASE_URL": "http://mock-gw/v1",
        "OH_API_KEY": "sk-secret-mock-credential-xyz",
        "OH_REQUEST_TIMEOUT": "5",
        "OH_MAX_CONCURRENCY": "2",
        "OH_MAX_TOKENS": None,
    }
    pm = free_port()
    proc = start_server(mock_env, pm)
    base = f"http://127.0.0.1:{pm}"
    try:
        # dry-run mock 自检通过
        _, hz, _ = http("GET", base + "/healthz")
        assert hz["skill_loaded"] is True

        # 凭据经子进程 env 注入、不出现在 argv，且 max_tokens 默认 65536 写入 settings.json 与子进程环境
        code, body, raw = http("POST", base + "/storyboard-rewrite", {"script_text": "SCENARIO_CHECK_ENV_KEY", "options": {"timeout": 10}})
        assert code == 200 and (body.get("result") or {}).get("env_ok") is True, (code, body)
        assert body["result"].get("max_tokens_env") == "65536", body
        # wrapper 对 key_echo 做了 _redact 脱敏，原始响应不含明文凭据
        assert "sk-secret-mock-credential-xyz" not in raw and body["result"].get("key_echo") == "***REDACTED***", body
        settings_disk = json.load(open("/root/.openharness/settings.json", encoding="utf-8"))
        assert settings_disk.get("max_tokens") == 65536, settings_disk
        ok("6.2 api_key_env_injection_and_max_tokens_65536")

        # 422 参数错误
        code, _, _ = http("POST", base + "/storyboard-rewrite", {"script_text": "   ", "asset_manifest": ""})
        assert code == 422, code
        code, _, _ = http("POST", base + "/storyboard-rewrite", {"script_text": "ok", "options": {"input_mode": "T2VA"}})
        assert code == 422, code
        ok("6.2 invalid_params_422")

        # 非 0 退出、空文本、坏 JSON → 502 且不透传 stderr / 凭据
        for tag, scenario in (("non_zero_exit", "SCENARIO_FAIL_EXIT"), ("empty_text_rc0", "SCENARIO_EMPTY"), ("bad_json", "SCENARIO_BAD_JSON")):
            rid_f = f"ct_fail_{tag}"
            code, body, raw = http("POST", base + "/storyboard-rewrite", {"request_id": rid_f, "script_text": f"{scenario} test", "options": {"timeout": 20}})
            assert code == 502 and (body.get("detail") or {}).get("code") == "oh_failed", (code, body)
            assert "sk-secret-mock-credential-xyz" not in raw and "fatal error token=" not in raw
            ok(f"6.2 failure_502_{tag}")

        # 超时终止进程组（含孙进程 sleep 300）
        t0 = time.time()
        code, body, _ = http("POST", base + "/storyboard-rewrite", {"request_id": "ct_timeout_log", "script_text": "SCENARIO_SLEEP", "options": {"timeout": 2}}, timeout=20)
        dt = time.time() - t0
        assert code == 504 and (body.get("detail") or {}).get("code") == "timeout", (code, body)
        time.sleep(0.5)
        left = count_proc("sleep 300")
        assert left == 0, f"超时后仍有残留子进程: {left}"
        assert dt < 8, dt
        ok("6.2 timeout_504_kills_process_group", f"dt={dt:.1f}s")
        # 超时路径同样落盘 meta 并记录 termination_reason
        tmeta = json.load(open("/logs/openharness/oh-ct_timeout_log.meta.json", encoding="utf-8"))
        assert tmeta.get("termination_reason") == "timeout", tmeta

        # 并发限制 max=2
        if os.path.exists("/tmp/oh_concurrency_state.json"):
            os.remove("/tmp/oh_concurrency_state.json")
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(http, "POST", base + "/storyboard-rewrite", {"script_text": f"SCENARIO_COUNT {i}", "options": {"timeout": 20}}, 30) for i in range(6)]
            results = [f.result() for f in futs]
        assert all(r[0] == 200 for r in results), [r[0] for r in results]
        st = json.load(open("/tmp/oh_concurrency_state.json"))
        assert st["max_active"] <= 2 and st["max_active"] >= 1, st
        ok("6.2 concurrency_semaphore_max_2", f"max_active={st['max_active']}")

        # /cancel 主动取消
        import threading
        resp_holder = {}

        def _do_cancel_req():
            resp_holder["r"] = http("POST", base + "/storyboard-rewrite", {"request_id": "rid_cancel_x", "script_text": "SCENARIO_LONG", "options": {"timeout": 60}}, 30)

        th = threading.Thread(target=_do_cancel_req)
        th.start()
        time.sleep(1.2)
        code_c, body_c, _ = http("POST", base + "/storyboard-rewrite/rid_cancel_x/cancel")
        th.join(timeout=10)
        code_r, body_r, _ = resp_holder.get("r", (0, {}, ""))
        assert code_c == 200 and body_c.get("cancelled") is True
        assert code_r == 502 and (body_r.get("detail") or {}).get("code") == "cancelled", (code_r, body_r)
        time.sleep(0.3)
        assert count_proc("sleep 120") == 0
        ok("6.2 explicit_cancel_endpoint_kills_child")

        # 客户端断开 → wrapper 终止子进程
        sock = socket.create_connection(("127.0.0.1", pm), timeout=5)
        payload = json.dumps({"request_id": "rid_disc_x", "script_text": "SCENARIO_LONG"}).encode("utf-8")
        req_text = (
            f"POST /storyboard-rewrite HTTP/1.1\r\nHost: 127.0.0.1:{pm}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\nConnection: close\r\n\r\n"
        ).encode("utf-8") + payload
        sock.sendall(req_text)
        time.sleep(1.0)
        sock.close()
        deadline = time.time() + 8
        gone = False
        while time.time() < deadline:
            if count_proc("mock_oh.py") == 0:
                gone = True
                break
            time.sleep(0.4)
        assert gone, "客户端断开后 mock_oh 子进程未被及时终止"
        ok("6.2 client_disconnect_kills_child")

        # 正常返回不含明文凭据（wrapper 对输出做脱敏）
        code, body, raw = http("POST", base + "/storyboard-rewrite", {"request_id": "ct_ok_log", "script_text": "normal ok", "options": {"timeout": 10}})
        assert code == 200 and isinstance(body.get("result"), dict)
        assert "sk-secret-mock-credential-xyz" not in raw
        ok("6.2 success_200_and_secret_redacted")

        # 日志落盘核对：成功写 stdout/stderr/meta 且 stderr 中密钥脱敏；解析失败额外写 result_text.txt；运行日志文件非空
        ok_err = open("/logs/openharness/oh-ct_ok_log.stderr.log", encoding="utf-8").read()
        ok_out = open("/logs/openharness/oh-ct_ok_log.stdout.log", encoding="utf-8").read()
        ok_meta = json.load(open("/logs/openharness/oh-ct_ok_log.meta.json", encoding="utf-8"))
        assert "mock normal stderr secret=***REDACTED***" in ok_err and "sk-secret-mock-credential-xyz" not in (ok_err + ok_out), ok_err
        assert ok_meta.get("parse_ok") is True and ok_meta.get("rc") == 0, ok_meta
        rt = open("/logs/openharness/oh-ct_fail_bad_json.result_text.txt", encoding="utf-8").read()
        assert rt == "I cannot produce JSON right now", rt[:80]
        fmeta = json.load(open("/logs/openharness/oh-ct_fail_bad_json.meta.json", encoding="utf-8"))
        assert fmeta.get("parse_ok") is False, fmeta
        import glob as _glob
        sidecar_logs = _glob.glob("/logs/openharness/sidecar-*.log")
        assert sidecar_logs and any(os.path.getsize(p) > 0 for p in sidecar_logs), sidecar_logs
        ok("log_files_persisted_and_redacted")

        # 解析器容错与截断识别边界单测（经 mock HTTP 调用）
        code, body, raw = http("POST", base + "/storyboard-rewrite", {"request_id": "ct_literal_nl", "script_text": "SCENARIO_LITERAL_NL", "options": {"timeout": 10}})
        assert code == 200 and body["result"]["storyboard"]["episodes"][0]["episode_number"] == 1, (code, body)
        code, body, _ = http("POST", base + "/storyboard-rewrite", {"request_id": "ct_trunc", "script_text": "SCENARIO_TRUNCATED_JSON", "options": {"timeout": 10}})
        assert code == 502 and "截断" in (body.get("detail") or {}).get("message", ""), (code, body)
        assert "sk-secret-mock-credential-xyz" not in open("/logs/openharness/oh-ct_trunc.result_text.txt", encoding="utf-8").read()
        sys.path.insert(0, APP_DIR)
        from oh_json import extract_task_json
        wrapped, wdiag = extract_task_json('{"result": {"storyboard": {"episodes": []}, "prompt_rewrite": {"items": []}}}')
        assert wrapped and "storyboard" in wrapped and wrapped is not None, wdiag
        md_text, mdiag = extract_task_json("# 分镜方案\n" + "第一镜：雨夜街道。" * 5000)
        assert md_text is None and mdiag.get("suspected_truncation") is False, mdiag.get("suspected_truncation")
        ok("parser_strict_false_wrap_and_truncation_detection")

        # 审核补充：前导说明文字 + 半截 JSON 判为疑似截断并留存 result_text；长/特殊 rid 哈希后缀防撞名
        code, body, _ = http("POST", base + "/storyboard-rewrite", {"request_id": "ct_prefix_trunc", "script_text": "SCENARIO_PREFIX_TRUNC", "options": {"timeout": 10}})
        assert code == 502 and "截断" in (body.get("detail") or {}).get("message", ""), (code, body)
        rt2 = open("/logs/openharness/oh-ct_prefix_trunc.result_text.txt", encoding="utf-8").read()
        assert rt2.startswith("好的，结果如下：\n{") and len(rt2) > 39000, len(rt2)
        pmeta = json.load(open("/logs/openharness/oh-ct_prefix_trunc.meta.json", encoding="utf-8"))
        assert pmeta.get("diag", {}).get("suspected_truncation") is True, pmeta.get("diag")
        sys.path.insert(0, APP_DIR)
        import app as _wrapper_app
        assert (_wrapper_app.__file__ or "").startswith(APP_DIR), _wrapper_app.__file__
        r1 = _wrapper_app._safe_log_token("same-prefix-" + "a" * 100 + "1")
        r2 = _wrapper_app._safe_log_token("same-prefix-" + "a" * 100 + "2")
        assert r1 != r2 and len(r1) <= 64, (r1, r2)
        ok("parser_prefix_truncation_and_rid_collision_safe")

        # 加固 Task 2：{"result": [task]} 数组包装（含前导/尾部说明文字）不被 skip 优化漏掉且能解出任务对象
        inner_task = '{"storyboard": {"episodes": [{"episode_number": 1, "segments": []}]}, "prompt_rewrite": {"items": []}}'
        t_arr, d_arr = extract_task_json('{"result": [' + inner_task + ']}')
        assert t_arr is not None and "storyboard" in t_arr, d_arr
        t_pa, d_pa = extract_task_json('说明文字：\n{"result": [' + inner_task + ']}\n尾部说明')
        assert t_pa is not None and "storyboard" in t_pa and d_pa.get("candidate_mode") == "raw_decode_task", d_pa
        ok("parser_array_wrapper_and_list_key_scan")

        # 加固 Task 1：系统提示词文件缺失时启动 ERROR 告警、/healthz 报 degraded + prompts_ok=false 且 POST 503
        pp = free_port()
        p_bad_prompt_env = dict(mock_env)
        p_bad_prompt_env["OH_SYSTEM_PROMPT_PATH"] = "/tmp/oh_missing_system_prompt_for_contract.txt"
        if os.path.exists(p_bad_prompt_env["OH_SYSTEM_PROMPT_PATH"]):
            os.remove(p_bad_prompt_env["OH_SYSTEM_PROMPT_PATH"])
        proc_bp = start_server(p_bad_prompt_env, pp)
        try:
            code, hz, _ = http("GET", f"http://127.0.0.1:{pp}/healthz")
            assert code == 200 and hz.get("status") == "degraded" and hz.get("prompts_ok") is False, hz
            code, body, _ = http("POST", f"http://127.0.0.1:{pp}/storyboard-rewrite", {"script_text": "ok", "options": {"timeout": 5}})
            assert code == 503 and (body.get("detail") or {}).get("code") == "model_not_configured" and "提示词模板未就绪" in (body.get("detail") or {}).get("message", ""), (code, body)
            # 时长评估不依赖分镜任务模板与 Skill：分镜模板缺失时仍可用
            code_d, body_d, _ = http("POST", f"http://127.0.0.1:{pp}/duration-estimate", {"script_text": "DUR 样例", "options": {"timeout": 10}})
            assert code_d == 200 and (body_d.get("result") or {}).get("estimated_total_seconds") == 88, (code_d, body_d)
        finally:
            stop_server(proc_bp)
        time.sleep(0.2)
        import glob as _glob2
        log_txt = "\n".join(open(p, encoding="utf-8").read() for p in _glob2.glob("/logs/openharness/sidecar-*.log"))
        assert "提示词模板未就绪" in log_txt, "startup error log not found"
        ok("prompt_files_missing_degraded_503")

        # /duration-estimate：正常返回与 task_kind 落盘、422/502/504 与失败 result_text 落盘
        code, body, _ = http("POST", base + "/duration-estimate", {"request_id": "ct_dur_ok", "script_text": "第1场 夜晚", "options": {"timeout": 20}})
        assert code == 200 and (body.get("result") or {}).get("estimated_total_seconds") == 88 and body["result"].get("low_seconds") == 85, (code, body)
        dmeta = json.load(open("/logs/openharness/oh-ct_dur_ok.meta.json", encoding="utf-8"))
        assert dmeta.get("task_kind") == "duration_estimate" and dmeta.get("parse_ok") is True, dmeta
        ok("duration_estimate_200_and_task_kind_logs")

        code, _, _ = http("POST", base + "/duration-estimate", {"script_text": "  "})
        assert code == 422, code
        code, body, _ = http("POST", base + "/duration-estimate", {"request_id": "ct_dur_bad", "script_text": "DUR_BAD_OUTPUT", "options": {"timeout": 20}})
        assert code == 502 and (body.get("detail") or {}).get("code") == "oh_failed", (code, body)
        assert open("/logs/openharness/oh-ct_dur_bad.result_text.txt", encoding="utf-8").read() == "模型没有按约定给出秒数"
        code, body, _ = http("POST", base + "/duration-estimate", {"request_id": "ct_dur_to", "script_text": "DUR_SLOW_SCRIPT", "options": {"timeout": 2}}, timeout=20)
        assert code == 504 and (body.get("detail") or {}).get("code") == "timeout", (code, body)
        time.sleep(0.4)
        assert count_proc("sleep 300") == 0
        ok("duration_estimate_422_502_504_and_kills_group")

        # oh -p 中间过程日志：stream-json 实时事件、人类可读 process.log 与 meta 索引
        code, body, _ = http("POST", base + "/storyboard-rewrite", {"request_id": "ct_trace", "script_text": "SCENARIO_TRACE", "options": {"timeout": 20}})
        assert code == 200 and isinstance(body.get("result"), dict), (code, body)
        proc_log = open("/logs/openharness/oh-ct_trace.process.log", encoding="utf-8").read()
        assert "工具调用 read_file" in proc_log and "工具返回 read_file" in proc_log and "自检完成 第二行说明" in proc_log and "\n第二行说明" not in proc_log and "[结束]" in proc_log, proc_log[:400]
        # stdout.log 为可读多行格式化 JSON（非单行转义信封）
        stdout_pretty = open("/logs/openharness/oh-ct_trace.stdout.log", encoding="utf-8").read()
        assert "storyboard" in json.loads(stdout_pretty) and "\n  " in stdout_pretty and "\\n" not in stdout_pretty[:120], stdout_pretty[:150]
        # sidecar 总日志对纯文本轮次也有 [oh-process] 助手轮次完成记录，且无 pending task 警告
        import glob as _g3
        side_txt = "\n".join(open(f, encoding="utf-8").read() for f in _g3.glob("/logs/openharness/sidecar-*.log"))
        assert "[oh-process]" in side_txt and "助手轮次完成" in side_txt, "missing assistant_complete in sidecar log"
        for srv_log in _g3.glob("/tmp/oh_contract_server_*.log"):
            srv_txt = open(srv_log, encoding="utf-8").read()
            assert "Task was destroyed but it is pending" not in srv_txt, srv_log
        stream_lines = [json.loads(ln) for ln in open("/logs/openharness/oh-ct_trace.stream.jsonl", encoding="utf-8").read().splitlines() if ln.strip()]
        assert any(x.get("type") == "tool_started" for x in stream_lines) and any(x.get("type") == "assistant_delta" for x in stream_lines), len(stream_lines)
        tmeta2 = json.load(open("/logs/openharness/oh-ct_trace.meta.json", encoding="utf-8"))
        assert tmeta2.get("log_files", {}).get("process_log") and tmeta2.get("log_files", {}).get("stream_jsonl"), tmeta2.get("log_files")
        ok("oh_stream_json_intermediate_process_logs")
    finally:
        stop_server(proc)

    print(f"SIDECAR CONTRACT SUMMARY: {PASS_COUNT} PASS checks completed", flush=True)


if __name__ == "__main__":
    main()
