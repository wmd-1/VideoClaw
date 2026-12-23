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
    proc = subprocess.Popen(
        ["/opt/venv/bin/python", "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port), "--app-dir", "/opt/oh-wrapper"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 60
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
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


def make_mock_oh(path: str) -> str:
    mock_code = r'''#!/opt/venv/bin/python
import json, os, subprocess, sys, time, fcntl

argv = sys.argv[1:]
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

if "SCENARIO_CHECK_ENV_KEY" in prompt:
    # 凭据必须经环境变量到达子进程，且不出现在 argv
    env_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or ""
    if "--api-key" in argv or not env_key:
        print(json.dumps({"type": "result", "text": json.dumps({"env_ok": False})}))
        sys.exit(0)
    print(json.dumps({"type": "result", "text": json.dumps({"env_ok": True, "key_echo": env_key, "max_tokens_env": os.environ.get("OPENHARNESS_MAX_TOKENS")})}))
    sys.exit(0)

if "SCENARIO_FAIL_EXIT" in prompt:
    print("fatal error token=" + api_key, file=sys.stderr)
    sys.exit(7)
if "SCENARIO_EMPTY" in prompt:
    print(json.dumps({"type": "result", "text": ""}))
    sys.exit(0)
if "SCENARIO_BAD_JSON" in prompt:
    print(json.dumps({"type": "result", "text": "I cannot produce JSON right now"}))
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

task = {"storyboard": {"episodes": []}, "prompt_rewrite": {"items": []}, "cleaning_report": {"ignored": []}, "self_check": {}, "echo_key": api_key}
print(json.dumps({"type": "result", "text": json.dumps(task)}))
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
            code, body, raw = http("POST", base + "/storyboard-rewrite", {"script_text": f"{scenario} test", "options": {"timeout": 20}})
            assert code == 502 and (body.get("detail") or {}).get("code") == "oh_failed", (code, body)
            assert "sk-secret-mock-credential-xyz" not in raw and "fatal error token=" not in raw
            ok(f"6.2 failure_502_{tag}")

        # 超时终止进程组（含孙进程 sleep 300）
        t0 = time.time()
        code, body, _ = http("POST", base + "/storyboard-rewrite", {"script_text": "SCENARIO_SLEEP", "options": {"timeout": 2}}, timeout=20)
        dt = time.time() - t0
        assert code == 504 and (body.get("detail") or {}).get("code") == "timeout", (code, body)
        time.sleep(0.5)
        left = count_proc("sleep 300")
        assert left == 0, f"超时后仍有残留子进程: {left}"
        assert dt < 8, dt
        ok("6.2 timeout_504_kills_process_group", f"dt={dt:.1f}s")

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
        code, body, raw = http("POST", base + "/storyboard-rewrite", {"script_text": "normal ok", "options": {"timeout": 10}})
        assert code == 200 and isinstance(body.get("result"), dict)
        assert "sk-secret-mock-credential-xyz" not in raw
        ok("6.2 success_200_and_secret_redacted")
    finally:
        stop_server(proc)

    print(f"SIDECAR CONTRACT SUMMARY: {PASS_COUNT} PASS checks completed", flush=True)


if __name__ == "__main__":
    main()
