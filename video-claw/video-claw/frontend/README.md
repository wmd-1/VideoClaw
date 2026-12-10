This is a [Next.js](https://nextjs.org) project bootstrapped with [`create-next-app`](https://nextjs.org/docs/app/api-reference/cli/create-next-app).

## 浏览器基线：Chrome 108+

投产内网最低内核是 **Chrome 108**，而框架默认基线更高：

- Next 16 未配置 `browserslist` 时按 **chrome 111** 编译（`node_modules/next/dist/shared/lib/modern-browserslist-target.js`）；
- Tailwind CSS v4 的 Lightning CSS 目标在包内**硬编码**为 chrome 111 / firefox 128 / safari 16.4（`@tailwindcss/node/dist/index.js`），改 `browserslist` 也降不下来；
- Next 的现代 polyfill 只补到 `URL.canParse`；`03~yq9q893hmn.js` 是 `noModule` 的 legacy 包，Chrome 108 **不会执行**。

所以 `package.json` 显式声明 `browserslist`（production/development 均 `chrome >= 108`），并由
`scripts/check-chrome108.mjs` 做强制门禁：

| 时机 | 命令 | 检查内容 |
| --- | --- | --- |
| `prebuild`（自动） | `node scripts/check-chrome108.mjs` | `app/` `components/` `lib/` 的 TS/TSX/CSS：>108 的 API、CSS 特性、Tailwind 工具类、`<style jsx>` 模板块、`scrollbar-width` 兜底配对 |
| `postbuild`（自动） | `node scripts/check-chrome108.mjs --dist` | 产物 CSS：未被 `@supports` 包裹的 `color-mix(`/`lab(`/`oklch(`、`.scrollbar-hide` 的 `-webkit-` 兜底、`currentColor` 透明度类、`scrollbar-width` 兜底配对 |
| 手动 | `npm run check:chrome108` | 上两者一起跑（产物优先扫 `.next`，避免读到旧的 `.next-runtime`） |

命中任意一项即非零退出，`npm run build` / 镜像构建会直接失败。

### 写代码时避开这些（108 不支持且无 polyfill）

| 类别 | 不要用 | 替代写法 |
| --- | --- | --- |
| 颜色透明度 | `bg-current/50`、`border-current/20` 等 `*-current/NN` | 调色板颜色 + `/NN`（会生成 hex8 回退），如 `border-red-800/20` |
| 隐藏滚动条 | 内联 `scrollbarWidth`（Chrome 121+） | `.scrollbar-hide` 类（`app/globals.css`，自带 `::-webkit-scrollbar{display:none}`） |
| CSS 色彩函数 | `color-mix()`、`lab()`、`lch()`、`oklab()`、`oklch()`、`light-dark()` | 用调色板 hex；确需新色彩函数必须自带 `@supports` 顶层回退 |
| CSS 新特性 | `text-wrap: balance/pretty`、`field-sizing`、`interpolate-size`、anchor positioning、`@starting-style`、`@scope`、无前缀 `mask-*`、`background-clip: text` | 不用，或手写 `-webkit-` 前缀 + 降级样式 |
| ES2023+ API | `toSorted`/`toReversed`/`toSpliced`、`Object.groupBy`/`Map.groupBy`、`Promise.withResolvers`、`Array.fromAsync`、`String.isWellFormed`、`AbortSignal.any`、`Promise.try`、Iterator helpers、`Set.union` 等 | 用 ES2022 及以前的等价写法（`[...arr].sort()`、`Object.hasOwn`、手写分组等） |
| 其他 | React 19 的 `<ViewTransition>`（依赖 `document.startViewTransition`，111+）、`popover` 属性、`<search>` | 不用 |

已核实 108 可用、无需处理：`@property`(85)、`@layer`(99)、`:has`(105)、`@container`(105)、`inert`(102)、`aspect-ratio`(88)、`backdrop-filter`(76)、`gap` in flex(84)、`:focus-visible`(86)、`accent-color`(93)、`-webkit-line-clamp`、`structuredClone`(98)、`Array.prototype.at`(92)、`Object.hasOwn`(93)、`URL.canParse`(120，但 Next 现代 polyfill 已覆盖)。

### 门禁的已知边界

- 只扫 `app/` `components/` `lib/`；`next.config.ts` 与 `scripts/*.mjs` 只在 Node 侧执行，套用浏览器规则会误报。
- `scrollbar-width` 的兜底判定局限在同一份 CSS 文本内，跨文件配对会误报。
- `<style jsx>` 只识别反引号模板，不覆盖变量插值或单引号写法。
- 门禁不是“特性白名单”：上面「已核实可用」列表外的老特性不会逐条校验。

真机核验：使用 Chrome 108 离线包（Chrome for Testing `Linux_x64_1056889_chrome-linux.zip`，解压后
`chrome-linux/chrome --version` 应输出 `Chromium 108.0.5352.0`；包体不入库，向运维索取或在测试机留存），
以 `--headless=new --remote-debugging-port=9335` 启动后，用 CDP 采样 `getComputedStyle`、
`Runtime.exceptionThrown`、`/api/client-logs` 响应码即可复现。

## Getting Started

First, run the development server:

```bash
npm run dev
# or
yarn dev
# or
pnpm dev
# or
bun dev
```

Open [http://localhost:3000](http://localhost:3000) with your browser to see the result.

You can start editing the page by modifying `app/page.tsx`. The page auto-updates as you edit the file.

This project uses [`next/font`](https://nextjs.org/docs/app/building-your-application/optimizing/fonts) to automatically optimize and load [Geist](https://vercel.com/font), a new font family for Vercel.

## Learn More

To learn more about Next.js, take a look at the following resources:

- [Next.js Documentation](https://nextjs.org/docs) - learn about Next.js features and API.
- [Learn Next.js](https://nextjs.org/learn) - an interactive Next.js tutorial.

You can check out [the Next.js GitHub repository](https://github.com/vercel/next.js) - your feedback and contributions are welcome!

## Deploy on Vercel

The easiest way to deploy your Next.js app is to use the [Vercel Platform](https://vercel.com/new?utm_medium=default-template&filter=next.js&utm_source=create-next-app&utm_campaign=create-next-app-readme) from the creators of Next.js.

Check out our [Next.js deployment documentation](https://nextjs.org/docs/app/building-your-application/deploying) for more details.
