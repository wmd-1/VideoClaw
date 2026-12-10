#!/usr/bin/env bash
# 强制取消/释放全部视频任务（管理员兜底）。
#
# 效果：
#   - 所有非终态视频作业置为 cancelled（标记 operator_force_released）
#   - 所有 active attempt 置为 terminal
#   - 清空全部活动槽与隔离槽（含 quarantine_reason）
#   - reconcile 不再看到 active attempt，因此停止对远端 job 的轮询
#   - 不发送远端 DELETE；远端任务可能继续运行，可重启远端模型服务或重新生成
#
# 用法：
#   VIDEOCLAW_ADMIN=<管理员登录名> ./scripts/video-force-release-all.sh
#   VIDEOCLAW_ADMIN=admin ./scripts/video-force-release-all.sh --yes
#   BASE=http://127.0.0.1:8500 VIDEOCLAW_ADMIN=admin ./scripts/video-force-release-all.sh --yes
#   REASON="迁移窗口强制释放" VIDEOCLAW_ADMIN=admin ./scripts/video-force-release-all.sh --yes
#
# 退出码：0 成功；1 请求失败；2 参数/依赖缺失。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ -z "${BACKEND_PORT:-}" && -f .env ]]; then
  BACKEND_PORT="$(grep -E '^[[:space:]]*(export[[:space:]]+)?BACKEND_PORT=' .env | tail -1 | cut -d= -f2- || true)"
  BACKEND_PORT="${BACKEND_PORT//[\"\'[:space:]]/}"
fi
BASE="${BASE:-http://127.0.0.1:${BACKEND_PORT:-8500}}"
ADMIN="${VIDEOCLAW_ADMIN:-}"
REASON="${REASON:-管理员强制释放全部视频任务}"
CONFIRM=0
for arg in "$@"; do
  case "$arg" in
    -y|--yes) CONFIRM=1 ;;
    -h|--help)
      sed -n '2,25p' "$0"
      exit 0
      ;;
    *)
      echo "未知参数：$arg（支持 --yes / --help）" >&2
      exit 2
      ;;
  esac
done

command -v curl >/dev/null 2>&1 || {
  echo "缺少依赖：curl" >&2
  exit 2
}
if [[ -z "$ADMIN" ]]; then
  echo "必须设置 VIDEOCLAW_ADMIN=<管理员登录名>（请求头 X-User-Login-Name）" >&2
  exit 2
fi

TMP="$(mktemp -t videoclaw-force.XXXXXX)"
trap 'rm -f "$TMP"' EXIT

show_json() {
  if command -v python3 >/dev/null 2>&1; then
    python3 -m json.tool "$1" 2>/dev/null || cat "$1"
  else
    cat "$1"
  fi
  echo
}

echo "后端：$BASE"
echo "管理员：$ADMIN"
echo "读取诊断快照..."
code="$(curl -sS -o "$TMP" -w '%{http_code}' -m 15 \
  "$BASE/api/video/resources/diagnostics" \
  -H "X-User-Login-Name: $ADMIN" || true)"
if [[ "$code" != "200" ]]; then
  echo "读取诊断失败（HTTP ${code:-?}）：" >&2
  show_json "$TMP" >&2
  exit 1
fi
show_json "$TMP"

if [[ "$CONFIRM" != "1" ]]; then
  printf '确认强制取消并释放全部任务？本地轮询会立即停止，远端任务可能继续运行。输入 yes 继续：'
  read -r answer || exit 2
  [[ "$answer" == "yes" ]] || {
    echo "已取消"
    exit 2
  }
fi

# 去掉换行/制表符等控制字符，再做最小 JSON 转义。
REASON="${REASON//$'\n'/ }"
REASON="${REASON//$'\r'/ }"
REASON="${REASON//$'\t'/ }"
SAFE_REASON="${REASON//\\/\\\\}"
SAFE_REASON="${SAFE_REASON//\"/\\\"}"
payload="{\"confirmed\":true,\"reason\":\"$SAFE_REASON\"}"
echo "提交强制释放..."
code="$(curl -sS -o "$TMP" -w '%{http_code}' -m 30 \
  -X POST "$BASE/api/video/resources/force-release-all" \
  -H 'Content-Type: application/json' \
  -H "X-User-Login-Name: $ADMIN" \
  -d "$payload" || true)"
if [[ "$code" != "200" ]]; then
  echo "强制释放失败（HTTP ${code:-?}）：" >&2
  show_json "$TMP" >&2
  exit 1
fi
show_json "$TMP"

echo "复核诊断..."
code="$(curl -sS -o "$TMP" -w '%{http_code}' -m 15 \
  "$BASE/api/video/resources/diagnostics" \
  -H "X-User-Login-Name: $ADMIN" || true)"
if [[ "$code" != "200" ]]; then
  echo "复核诊断失败（HTTP ${code:-?}），请稍后手工复查。" >&2
  exit 1
fi
show_json "$TMP"

echo "完成：本地账本已清空，reconcile 不会再轮询这些远端 job。"
echo "远端模型仍在生成时，可重启远端服务或稍后重新生成；共享池会先看 metrics 再派发。"
