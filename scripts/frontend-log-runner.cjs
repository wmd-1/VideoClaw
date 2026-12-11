#!/usr/bin/env node
/**
 * 前端容器入口包装：把 Next.js standalone 服务端的 stdout/stderr
 * 原样转发给 docker logs，同时追加写入宿主机挂载目录（data/logs/frontend）。
 *
 * 用法（docker-compose.yml frontend.command）：
 *   node /opt/frontend-log-runner.cjs
 *
 * 环境变量：
 *   VC_FRONTEND_LOG_DIR        日志目录（默认 /logs）
 *   VC_FRONTEND_LOG_MAX_BYTES  单文件轮转阈值（默认 32MB，.1/.2/.3 备份）
 *   VC_FRONTEND_LOG_STAMP      日志文件名时间后缀（默认容器启动本地时间含毫秒；
 *                             注入值白名单清洗并限长 64 字符，测试可注入）
 *   VC_FRONTEND_LOG_UID/GID    Next 子进程降权后的用户（默认 100/101，即镜像内 nextjs）
 *   VC_FRONTEND_SERVER_JS      入口脚本（默认 /app/server.js，测试可注入）
 *   VC_FRONTEND_SERVER_CWD     子进程工作目录（默认 /app，测试可注入）
 *
 * 说明：
 * - 容器以 root 启动（compose user: "0:0"）仅为写入宿主机挂载目录；
 *   Next.js 服务进程在 wrapper 内降回非 root（uid 100）运行。
 * - 以 child "close" 事件收尾（stdio 已排空），不丢尾部日志；退出码用
 *   process.exitCode 交给事件循环自然退出。
 * - stdout 背压：下游（docker logs）阻塞时暂停子进程读取，避免内存放大。
 * - standalone 产物只依赖 /app 下的只读挂载，本脚本不修改任何产物；
 *   日志写入失败时仅告警并继续转发 stdout，不影响服务启动。
 */
"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const LOG_DIR = process.env.VC_FRONTEND_LOG_DIR || "/logs";

function resolveStamp() {
  const raw = String(process.env.VC_FRONTEND_LOG_STAMP || "").trim();
  if (raw) {
    // 与后端清洗规则对齐：非法字符折叠、去首尾点、限长 64，空值回退 run
    const safe = raw
      .replace(/[^A-Za-z0-9_.-]+/g, "_")
      .replace(/^\.+/, "")
      .replace(/\.+$/, "")
      .slice(0, 64);
    return safe || "run";
  }
  const now = new Date();
  const pad = (value) => String(value).padStart(2, "0");
  const date = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}`;
  const time = `${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  const millis = String(now.getMilliseconds()).padStart(3, "0");
  // 含毫秒：避免同秒重启复用同一文件而混写
  return `${date}-${time}${millis}`;
}

// 文件名带本次部署（容器启动）时间后缀，与历史部署日志共存
const STAMP = resolveStamp();
const LOG_FILE = path.join(LOG_DIR, `server-${STAMP}.log`);
const SERVER_JS = process.env.VC_FRONTEND_SERVER_JS || path.join("/app", "server.js");
const SERVER_CWD = process.env.VC_FRONTEND_SERVER_CWD || "/app";
const DEFAULT_MAX_BYTES = 32 * 1024 * 1024;
const parsedMax = Number(process.env.VC_FRONTEND_LOG_MAX_BYTES || "");
const MAX_BYTES =
  Number.isFinite(parsedMax) && parsedMax >= 64 * 1024 ? Math.floor(parsedMax) : DEFAULT_MAX_BYTES;
const BACKUPS = 3;

let fd = null;
let size = 0;

function openLog() {
  try {
    fs.mkdirSync(LOG_DIR, { recursive: true });
    fd = fs.openSync(LOG_FILE, "a");
    size = fs.fstatSync(fd).size;
  } catch (err) {
    console.error(`[frontend-log] 无法写入 ${LOG_FILE}: ${err.message}；仅转发 stdout`);
    fd = null;
  }
}

function rotateIfNeeded() {
  if (!fd || size < MAX_BYTES) return;
  try {
    fs.closeSync(fd);
  } catch {
    /* 关闭失败继续轮转 */
  }
  // 先置空：后续任一 rename/open 失败都必须断写，不能悬空已关闭的描述符
  fd = null;
  try {
    for (let index = BACKUPS - 1; index >= 1; index -= 1) {
      const from = `${LOG_FILE}.${index}`;
      const to = `${LOG_FILE}.${index + 1}`;
      if (fs.existsSync(from)) fs.renameSync(from, to);
    }
    if (fs.existsSync(LOG_FILE)) fs.renameSync(LOG_FILE, `${LOG_FILE}.1`);
    fd = fs.openSync(LOG_FILE, "a");
    size = 0;
  } catch (err) {
    // 轮转任一阶段失败：降级为不落盘，不影响 stdout 转发
    console.error(`[frontend-log] 轮转失败，后续仅转发 stdout: ${err.message}`);
    fd = null;
  }
}

function writeLog(chunk) {
  if (!fd) return;
  try {
    rotateIfNeeded();
    if (!fd) return;
    fs.writeSync(fd, chunk);
    size += chunk.length;
  } catch (err) {
    console.error(`[frontend-log] 写入失败: ${err.message}`);
  }
}

function closeLog() {
  if (!fd) return;
  try {
    fs.closeSync(fd);
  } catch {
    /* 退出路径忽略 */
  }
  fd = null;
}

function forward(stream, target) {
  target.on("error", () => {
    // 下游（docker logs）断开：恢复读取，避免子进程 stdout 永久暂停
    stream.resume();
  });
  stream.on("data", (chunk) => {
    writeLog(chunk);
    try {
      if (target.write(chunk) === false) {
        stream.pause();
        target.once("drain", () => stream.resume());
      }
    } catch {
      // 下游已关闭（EPIPE/ERR_STREAM_DESTROYED）：忽略转发，文件日志已保留
      stream.resume();
    }
  });
}

openLog();

const spawnOptions = {
  cwd: SERVER_CWD,
  stdio: ["ignore", "pipe", "pipe"],
  env: process.env,
};
const targetUid = Number(process.env.VC_FRONTEND_LOG_UID || 100);
const targetGid = Number(process.env.VC_FRONTEND_LOG_GID || 101);
if (typeof process.getuid === "function" && process.getuid() === 0 && Number.isInteger(targetUid) && Number.isInteger(targetGid)) {
  // 容器以 root 进入（只为写挂载日志）；服务进程降回镜像原有非 root 用户
  spawnOptions.uid = targetUid;
  spawnOptions.gid = targetGid;
}

const child = spawn(process.execPath, [SERVER_JS], spawnOptions);

forward(child.stdout, process.stdout);
forward(child.stderr, process.stderr);

for (const signal of ["SIGTERM", "SIGINT"]) {
  process.on(signal, () => {
    child.kill(signal);
  });
}

child.on("error", (err) => {
  console.error(`[frontend-log] 无法启动 next server: ${err.message}`);
  closeLog();
  process.exitCode = 1;
});

// "close" 在子进程 stdio 全部排空后触发，保证尾部日志已写入文件
child.on("close", (code) => {
  closeLog();
  // 被信号终止（docker stop / restart）按 0 退出，避免误报异常退出；
  // spawn 失败已置 1，不得被 close 覆盖
  if (process.exitCode === undefined) {
    process.exitCode = code === null ? 0 : code;
  }
});
