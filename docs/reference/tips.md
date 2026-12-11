#### 压缩项目

默认一次传完整包，不分卷。源码和依赖分开打：**源码用 zip，`node_modules` 用 tar**。原因见下方「为什么源码用 zip、依赖用 tar」。

**源码包（zip）**：

```bash
cd /home/wmd/projects
zip -r VideoClaw.zip VideoClaw \
    -x 'VideoClaw/data/*' -x 'VideoClaw/data' \
    -x 'VideoClaw/.git/*' -x 'VideoClaw/.git' \
    -x 'VideoClaw/tmp_verify/*' -x 'VideoClaw/tmp_verify' \
    -x '*/node_modules/*' -x '*/node_modules' \
    -x '*/__pycache__/*' -x '*/__pycache__' \
    -x '*/.next/*' -x '*/.next' \
    -x '*/.next-runtime/*' -x '*/.next-runtime'
```

**依赖包（tar，保留符号链接）**：

```bash
cd /home/wmd/projects/VideoClaw/video-claw/video-claw/frontend
tar czf /home/wmd/projects/frontend-node_modules.tar.gz node_modules
```

目标机器还原（源码 zip + 依赖 tar，`data/` 用目标机自己的，前端产物到目标机重新构建）：

```bash
cd /model_nas/models/wmd
unzip -q VideoClaw.zip

cd /model_nas/models/wmd/JiaoXin-Video/video-claw/video-claw/frontend
rm -rf node_modules
tar xzf /model_nas/models/wmd/frontend-node_modules.tar.gz
```

**只要源码的精简版**（只排除 `data`，适合同机备份）：

```bash
cd /home/wmd/projects
zip -r VideoClaw.zip VideoClaw -x 'VideoClaw/data/*' -x 'VideoClaw/data'
```

**为什么源码用 zip、依赖用 tar**：

- 源码里有超长中文路径（`.qoder/repowiki/knowledge/zh/...` 下最长约 202 字节）。tar 会用 PAX 扩展头存长路径，旧版 tar / busybox tar / bsdtar 解压时可能跳过这些条目，表现为 `backend` 等目录「丢失」；zip 对长中文路径更稳。
- 源码范围内没有符号链接（已确认 0 个），zip 不保留符号链接不会影响源码。
- `node_modules/.bin/next`、`eslint`、`tsc` 都是符号链接。用 zip 打包解压后它们会变成普通文本，导致 `next build` 报 `Cannot find module '../server/require-hook'`，并且 `react` / `next` 的 `package.json` 等文件也会丢失。因此 `node_modules` 必须用 tar，且目标机解压用 `tar xzf`，不要用 `unzip`。
- 前端 `.next`、`.next-runtime` 是构建产物，不随包迁移；到目标机按 README「快速开始」步骤 2 重新构建并组装 `.next-runtime`。

**校验**（可选，传大文件后建议做）：

```bash
md5sum VideoClaw.zip frontend-node_modules.tar.gz   # 源端与目标端对比
unzip -tq VideoClaw.zip && echo "zip OK"
tar tzf frontend-node_modules.tar.gz > /dev/null && echo "tar OK"
```
