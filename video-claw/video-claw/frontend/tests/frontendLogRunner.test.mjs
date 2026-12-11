import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const RUNNER = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../scripts/frontend-log-runner.cjs',
);

function makeTempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'vc-runner-'));
}

function writeServerScript(dir, body) {
  const file = path.join(dir, 'fake-server.js');
  fs.writeFileSync(file, body, 'utf8');
  return file;
}

function runRunner({ env, destroyStdout = false }) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [RUNNER], {
      env: { ...process.env, ...env },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let stderr = '';
    child.stderr.on('data', (chunk) => {
      stderr += String(chunk);
    });
    if (destroyStdout) {
      child.stdout.destroy();
    } else {
      child.stdout.on('data', () => {});
    }
    const timer = setTimeout(() => {
      child.kill('SIGKILL');
      reject(new Error(`runner did not exit in time; stderr=${stderr}`));
    }, 15000);
    child.on('error', (err) => {
      clearTimeout(timer);
      reject(err);
    });
    child.on('close', (code, signal) => {
      clearTimeout(timer);
      resolve({ code, signal, stderr });
    });
  });
}

test('退出不丢尾：close 收尾、退出码透传、stdout 与文件双写', async () => {
  const dir = makeTempDir();
  const logDir = path.join(dir, 'logs');
  const server = writeServerScript(
    dir,
    "console.log('tail-line-1'); console.log('tail-line-2'); console.error('tail-err-1'); process.exitCode = 7;\n",
  );
  const { code } = await runRunner({
    env: {
      VC_FRONTEND_SERVER_JS: server,
      VC_FRONTEND_SERVER_CWD: dir,
      VC_FRONTEND_LOG_DIR: logDir,
      VC_FRONTEND_LOG_STAMP: 'run-a',
    },
  });
  assert.equal(code, 7);
  const text = fs.readFileSync(path.join(logDir, 'server-run-a.log'), 'utf8');
  assert.ok(text.includes('tail-line-1'));
  assert.ok(text.includes('tail-line-2'));
  assert.ok(text.includes('tail-err-1'));
});

test('下游 stdout 断开（EPIPE）不丢文件日志、不卡死', async () => {
  const dir = makeTempDir();
  const logDir = path.join(dir, 'logs');
  const lines = Array.from({ length: 200 }, (_, index) => `bulk-${index}`);
  const server = writeServerScript(
    dir,
    `${lines.map((line) => `console.log('${line}');`).join('')}process.exitCode = 0;\n`,
  );
  const { code } = await runRunner({
    env: {
      VC_FRONTEND_SERVER_JS: server,
      VC_FRONTEND_SERVER_CWD: dir,
      VC_FRONTEND_LOG_DIR: logDir,
      VC_FRONTEND_LOG_STAMP: 'run-epipe',
    },
    destroyStdout: true,
  });
  assert.equal(code, 0);
  const text = fs.readFileSync(path.join(logDir, 'server-run-epipe.log'), 'utf8');
  assert.ok(text.includes('bulk-0'));
  assert.ok(text.includes('bulk-199'));
});

test('spawn 失败时退出码为 1（不被 close 覆盖）', async () => {
  const dir = makeTempDir();
  const server = writeServerScript(dir, 'process.exitCode = 0;\n');
  const { code, stderr } = await runRunner({
    env: {
      VC_FRONTEND_SERVER_JS: server,
      VC_FRONTEND_SERVER_CWD: path.join(dir, 'missing-cwd'),
      VC_FRONTEND_LOG_DIR: path.join(dir, 'logs'),
    },
  });
  assert.equal(code, 1);
  assert.ok(stderr.includes('无法启动 next server'));
});

test('日志目录不可写时降级为仅转发，不阻断服务', async () => {
  const dir = makeTempDir();
  const blocked = path.join(dir, 'blocked');
  fs.writeFileSync(blocked, 'not-a-dir');
  const server = writeServerScript(dir, "console.log('alive'); process.exitCode = 0;\n");
  const { code } = await runRunner({
    env: {
      VC_FRONTEND_SERVER_JS: server,
      VC_FRONTEND_SERVER_CWD: dir,
      VC_FRONTEND_LOG_DIR: path.join(blocked, 'logs'),
    },
  });
  assert.equal(code, 0);
  assert.equal(fs.existsSync(path.join(blocked, 'logs')), false);
});

test('每次部署（不同 stamp）生成不同日志文件，旧部署日志保留', async () => {
  const dir = makeTempDir();
  const logDir = path.join(dir, 'logs');
  const serverA = writeServerScript(dir, "console.log('deploy-a'); process.exitCode = 0;\n");
  const runA = await runRunner({
    env: {
      VC_FRONTEND_SERVER_JS: serverA,
      VC_FRONTEND_SERVER_CWD: dir,
      VC_FRONTEND_LOG_DIR: logDir,
      VC_FRONTEND_LOG_STAMP: 'deploy-a',
    },
  });
  assert.equal(runA.code, 0);
  const serverB = writeServerScript(dir, "console.log('deploy-b'); process.exitCode = 0;\n");
  const runB = await runRunner({
    env: {
      VC_FRONTEND_SERVER_JS: serverB,
      VC_FRONTEND_SERVER_CWD: dir,
      VC_FRONTEND_LOG_DIR: logDir,
      VC_FRONTEND_LOG_STAMP: 'deploy-b',
    },
  });
  assert.equal(runB.code, 0);
  const textA = fs.readFileSync(path.join(logDir, 'server-deploy-a.log'), 'utf8');
  const textB = fs.readFileSync(path.join(logDir, 'server-deploy-b.log'), 'utf8');
  assert.ok(textA.includes('deploy-a') && !textA.includes('deploy-b'));
  assert.ok(textB.includes('deploy-b') && !textB.includes('deploy-a'));
});

test('超长/异常 stamp 被清洗截断，不导致日志落盘降级', async () => {
  const dir = makeTempDir();
  const logDir = path.join(dir, 'logs');
  const server = writeServerScript(dir, "console.log('sane'); process.exitCode = 0;\n");

  const longRun = await runRunner({
    env: {
      VC_FRONTEND_SERVER_JS: server,
      VC_FRONTEND_SERVER_CWD: dir,
      VC_FRONTEND_LOG_DIR: logDir,
      VC_FRONTEND_LOG_STAMP: 'x'.repeat(200),
    },
  });
  assert.equal(longRun.code, 0);
  const longFile = path.join(logDir, `server-${'x'.repeat(64)}.log`);
  assert.ok(fs.existsSync(longFile));
  assert.ok(fs.readFileSync(longFile, 'utf8').includes('sane'));

  const weirdRun = await runRunner({
    env: {
      VC_FRONTEND_SERVER_JS: server,
      VC_FRONTEND_SERVER_CWD: dir,
      VC_FRONTEND_LOG_DIR: logDir,
      VC_FRONTEND_LOG_STAMP: '../..//',
    },
  });
  assert.equal(weirdRun.code, 0);
  const entries = fs.readdirSync(logDir);
  // 路径穿越字符被折叠：目录下只有普通文件，没有子目录
  assert.ok(entries.every((name) => fs.statSync(path.join(logDir, name)).isFile()));
  assert.ok(entries.some((name) => name.startsWith('server-') && name.endsWith('.log')));
});

test('轮转 rename 失败时降级为仅转发，不悬空 fd、不刷错、不阻断退出', async () => {
  const dir = makeTempDir();
  const logDir = path.join(dir, 'logs');
  // .1/.2/.3 同时用非空目录占位：备份链第一步 rename(.2 -> .3) 即失败
  for (const name of ['server-run-rot.log.1', 'server-run-rot.log.2', 'server-run-rot.log.3']) {
    fs.mkdirSync(path.join(logDir, name), { recursive: true });
    fs.writeFileSync(path.join(logDir, name, 'keep.txt'), 'occupied');
  }
  const server = writeServerScript(
    dir,
    "console.log('y'.repeat(70000)); setTimeout(() => { console.log('tail-chunk'); process.exitCode = 0; }, 200);\n",
  );
  const { code, stderr } = await runRunner({
    env: {
      VC_FRONTEND_SERVER_JS: server,
      VC_FRONTEND_SERVER_CWD: dir,
      VC_FRONTEND_LOG_DIR: logDir,
      VC_FRONTEND_LOG_MAX_BYTES: '65536',
      VC_FRONTEND_LOG_STAMP: 'run-rot',
    },
  });
  assert.equal(code, 0);
  assert.ok(stderr.includes('轮转失败'));
  // 降级后不应后续每块都刷错：提示只出现一次
  assert.equal(stderr.split('轮转失败').length - 1, 1);
  // 降级后不再写文件（只保留轮转前的内容），且进程正常退出不卡死
  assert.equal(fs.existsSync(path.join(logDir, 'server-run-rot.log')), true);
  assert.equal(fs.statSync(path.join(logDir, 'server-run-rot.log.1')).isDirectory(), true);
});
