# 决策：前端浏览器基线定为 Chrome 108

- 状态：已采纳（随 `54f4ca1` / `c7442cf` 落地）
- 日期：2026-12-07（2026-12-10 复核新提交后仍有效）
- 适用范围：`video-claw/video-claw/frontend`（Next.js 16 + React 19 + Tailwind CSS 4）

## 背景

投产内网浏览器最低内核为 **Chrome 108**。而当前技术栈的默认编译基线更高：

| 事实 | 证据 |
| --- | --- |
| Next 16 未配置 browserslist 时按 chrome 111 编译 | `node_modules/next/dist/shared/lib/modern-browserslist-target.js`：`chrome 111 / edge 111 / firefox 111 / safari 16.4` |
| Tailwind v4 的 Lightning CSS 目标在包内硬编码，改 browserslist 也降不下来 | `node_modules/@tailwindcss/node/dist/index.js`：`targets: { safari: 16.4, ios_saf: 16.4, firefox: 128, chrome: 111 }` |
| Next 现代 polyfill 只覆盖到 `URL.canParse` 一档 | 产物 `0wj8l4fwydekq.js` 内的现代 polyfill 只补 `Array.at`、`Object.hasOwn`、`URL.canParse`、`Object.fromEntries`、`Promise.finally`、`flat/flatMap`、`trimStart/trimEnd`、`Symbol.description` |
| legacy core-js 包在 108 不执行 | `03~yq9q893hmn.js` 带 `noModule`，模块化浏览器（含 108）不会加载，其中的 `Promise.withResolvers`/`Map.groupBy` 不能当兜底 |

Chrome 108 与 111 的关键差异（实测 `CSS.supports` 全部为 false）：`color-mix()`(111)、`lab()`/`lch()`/`oklab()`/`oklch()`(111)、`scrollbar-width`(121)、无前缀 `background-clip: text`(120)、`mask-*`(120)；JS 侧 `toSorted` 等 ES2023 方法(110+) 无 polyfill。

## 决策

1. 把 **Chrome 108 作为正式支持基线**，在 `package.json` 显式声明 `browserslist`（production / development 均 `chrome >= 108`），让 Turbopack/SWC 按 108 降级并让新 API 缺口暴露在构建期。
2. 新增构建期门禁 `scripts/check-chrome108.mjs`，与构建生命周期绑定：
   - `prebuild` 扫源码（`app/` `components/` `lib/` 的 TS/TSX/CSS、`<style jsx>` 模板块、`scrollbar-width` 兜底配对）；
   - `postbuild` 扫产物 CSS（未受 `@supports` 保护的 `color-mix(`/`lab(`/`oklch(`、`.scrollbar-hide` 的 `-webkit-` 兜底、`currentColor` 透明度类、`scrollbar-width` 兜底配对）。
   - 命中即非零退出；`Dockerfile.frontend` 走 `npm run build`，镜像构建同样会被拦下。
3. 维护「禁用清单 + 替代写法」，以 `video-claw/video-claw/frontend/README.md` 的「浏览器基线：Chrome 108+」为准（本文不重复维护清单，避免两处漂移）。

## 落地时一并修复的存量问题

| 问题 | 108 上的表现 | 处理 |
| --- | --- | --- |
| 三处内联 `scrollbarWidth: 'none'` + 未定义的 `scrollbar-hide` 类 | 版本缩略图横条露出 6px 滚动条 | 在 `globals.css` 定义 `.scrollbar-hide`（`scrollbar-width` + `::-webkit-scrollbar{display:none}`），删除内联样式 |
| `border-current/20`、`bg-current/10`（时长提示条 4 处） | Tailwind 对 `currentColor` 的 alpha 只能回退成实色，20% 边框渲染成 100% | 改为状态色显式透明度（`border-red-800/20` 等），产物生成 hex8 回退 |
| `animate-in fade-in slide-in-from-bottom-2`（首页两个浮层） | 属 `tailwindcss-animate` 的类，项目未安装 → 无动画 | 改为 `globals.css` 的 `.ds-pop-in`（含 `prefers-reduced-motion` 降级） |
| `navigator.clipboard.writeText` 无兜底 | http 内网（非安全上下文）直接抛 `TypeError` | 抽 `copyWithExecCommand`，权限被拒也回退 |

## 被否方案

- **引入 core-js 全量 polyfill**：只能补 JS，补不了 CSS（`color-mix`/`scrollbar-width` 等），且会显著增大包体、改变现有按浏览器裁剪 polyfill 的策略。
- **升级或降级框架**：Tailwind v4 的 CSS 目标已固定在 chrome 111，升级不解决；降级 Next/Tailwind 的迁移成本远高于本次改动。
- **只在文档写要求、不做门禁**：同类问题已连续两轮回归（`currentColor` 透明度、死动画类），纯文档约束不可靠。
- **为浮层动画引入 `tailwindcss-animate`**：为一个 140ms 过渡引入新依赖不划算，8 行 CSS 足够。

## 后果与维护

- 新增 CSS/JS 特性时，先看 frontend README 的禁用清单；确需新特性必须自带 `@supports`/`-webkit-` 回退，并同步扩展 `check-chrome108.mjs` 的 `FORBIDDEN_*`。
- 真机核验方法：Chrome for Testing 108 离线包（`Linux_x64_1056889_chrome-linux.zip`，解压后 `chrome-linux/chrome --version` 应为 `Chromium 108.0.5352.0`；包体不入库，向运维索取或在测试机留存），以 `--headless=new --remote-debugging-port` 启动，用 CDP 采样 `getComputedStyle`、`Runtime.exceptionThrown`、`/api/client-logs` 响应码。
- 本决策的失效条件：投产浏览器基线升到 111 及以上并确认不再回退到 108。届时改 `browserslist`、收紧门禁清单，并按新基线重跑一轮真机验收。

## 验证记录（Chrome 108.0.5352.0）

| 项 | 结果 |
| --- | --- |
| `CSS.supports('color','color-mix(in lab, red, red)')` / `lab()` / `scrollbar-width` | 均为 false（基线成立） |
| `.scrollbar-hide` 容器滚动条高度 | 2px（仅边框），未加类对照条 17px |
| 真实剧本页时长提示条 | input 边框 `rgba(149,61,0,0.2)`、调整目标按钮底色 `rgba(149,61,0,0.1)`；修复前为 `rgb(180,83,9)` 实色 |
| 首页「每集时长」浮层动画 | early `opacity:0 / translateY(8px)` → late `opacity:1 / translateY(0)` |
| 2026-12-10 新提交（客户端日志上报等）冒烟 | 首页/设置页正常，`0` 异常、`0` console error，`/api/client-logs` 3 次上报均 `202` |
