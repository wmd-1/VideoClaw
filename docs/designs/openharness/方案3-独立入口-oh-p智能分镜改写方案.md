# VideoClaw 引入 OpenHarness 智能分镜改写方案（方案三｜已实施）

> **实施状态（2026-12-23）**：本方案为**最终采纳并已实施完成**的方案（OpenSpec 变更 `openharness-upload-storyboard-rewrite`，27/27 任务完成，非 strict 与 `--strict` 校验退出码均为 0）。方案一、方案二及本方案早期独立入口版本均**未采用**，方案一、方案二文件名已标注「未采用」。实施落点、最终校准参数与验收结果见第十五节，以及同目录《POC报告》与《审核记录》。

> **实测修订注（2026-12-23 补充）**：本方案为早期设计稿，其中两处已被 POC 与实施实测结论修正：① OpenHarness 0.1.9 的 `-p` 模式未接入 CLI `--disallowed-tools`/`--allowed-tools`（仅写参数无效），真实只读护栏为 `OPENHARNESS_CONFIG_DIR/settings.json` 的 `permission.denied_tools`（wrapper 已实现并实测拦截）；② 单次输出预算与长度闸门经 65536 `max_tokens` 复测校准，最终默认 `max_script_chars=5000`（`0` 可手动设不限）、`max_turns=12`、Sidecar `OH_MAX_TOKENS=65536`。权威口径以已同步的主规格、OpenSpec 归档设计与《POC报告》补遗、《审核记录》为准。

> 日期：2026-12-22
> 修订：2026-12-23（按最新决策取消独立入口，改为直接替换现有「上传剧本」链路；落实第二至第五轮外部审核的必修意见与补充建议；补充第十五节实施情况与验收结果并同步最终校准参数）
> 文件名沿用历史命名；方案内容已不含独立入口。
> 运行时依据：《handoff-from-design-agent-platform.md》中经 OpenHarness 源码核实的 `oh -p` 调用契约。

---

## 一、方案定位与决策

### 1.1 方案演进

| 方案 | 核心思路 | 结论 |
| --- | --- | --- |
| 方案1-替换主工作流模式（未采用） | 主工作流内新增「智能分镜与改写」复合阶段 | **未采用**：新增阶段需要改阶段顺序、停点与恢复逻辑 |
| 方案2-独立入口模式（未采用） | 独立 Pipeline 任务体系 + 结果导入主工作流 | **未采用**：需另建任务执行器与「任务导入会话」接口，与主流程并存两套产物消费路径 |
| 方案三（前版） | 独立入口创建主流程会话，复用阶段 | **未采用**：仍需新增侧栏入口、创建页与前端开关 |
| **方案三（本版，最终）** | **直接替换现有「上传剧本」链路：不清洗剧本，分镜与改写底层换为 OpenHarness 单次全量输出，其余阶段原样复用** | **最终实施方案，已实施完成** |

### 1.2 核心设计

1. **不新增入口**：用户仍从现有首页选择「上传剧本」创建会话；后端在创建时按功能开关把模式固化到会话 `meta.storyboard_rewrite_mode`（`openharness` / `native`），之后不再变化。
2. **剧本不做清洗**：openharness 模式下，剧本阶段跳过现有规则清洗与模型裁决，直接以 `script_import.build_import_artifact` 解析原始全文（该函数只贴标签、不改正文），保留人物/场景清单提取供角色阶段使用；分镜与改写以原始全文为唯一事实来源，内容清洗完全交给 OpenHarness。
3. **角色阶段原样复用**：`character_design` 阶段不变，支持 AI 生成与用户上传两种方式；OpenHarness 执行分镜时读取该阶段已选中的图片与描述。
4. **分镜与改写一次完成**：`storyboard` 阶段在 openharness 模式下由新增的 `OpenHarnessStoryboardAgent` 执行，单次 `oh -p` 调用一次完成剧本理解、分镜规划与全部片段的提示词改写；`storyboard` 与 `prompt_rewrite` 在同一次状态提交中原子落库。`prompt_rewrite` 阶段保留现有 `PromptRewriteAgent`：条目已完整时按其现有逻辑直接完成，之后继续提供编辑、单条重生成、修订与版本能力。
5. **灵感生成链路不变**：`script_source=idea` 的会话一律走原生 `StoryboardAgent`。

### 1.3 要解决的问题

| 现有方式 | 缺点 | 新模式对策 |
| --- | --- | --- |
| 导入剧本 | 规则清洗难以覆盖各种非镜头内容（第一幕、AI 提示词等），分镜与改写又保持原文，导致多余镜头 | 不依赖预清洗，智能体从全文语义出发识别并跳过非镜头内容并输出忽略清单；同时保留有价值的视觉描述 |
| 灵感生成（对照） | 生成过程可能大幅修改原剧本 | 不在本次范围内；新模式以用户上传剧本为唯一事实来源，提示词与后端校验双重约束「严格遵循文档、不打乱时序」 |

---

## 二、范围界定

### 2.1 新增与针对性调整

| 类型 | 内容 |
| --- | --- |
| 后端新增 | `OpenHarnessStoryboardAgent`（openharness 模式下的分镜阶段执行器）、OpenHarness HTTP Client、OpenHarness 产物弱校验器、后端侧素材描述（grounding）组装 |
| 创建接口 | `/api/project/start` 请求与响应结构不变；后端在 `script_source=upload` 且功能开启时写入 `meta.storyboard_rewrite_mode="openharness"`，否则写 `"native"`（响应 `params` 可透出该字段供前端提示，可选） |
| 配置链路（`config.py`） | `Config` 是显式属性类，新增开关不会自动生效。需同步六处：`DEFAULT_CONFIG` 默认段、`_coerce_config` 分段归一化、`Config` 显式属性、`_apply_env_overrides` 环境变量覆盖、`_strip_env_overridden` 保存时剥离 env 覆盖值、`Config._update_config_locked` 运行时刷新；完整清单见 9 节 |
| 剧本阶段 | `ScriptWriterAgent._run_import_script` 增加 openharness 分支：跳过 `script_cleaning` 与模型裁决，`build_import_artifact` 直接接收原文与原文行号，其余（读取上传文件、归属校验、人物/场景推断、产物结构）与现有上传路径一致，细节见 4.2 |
| 引擎调整（两处） | ① 阶段执行时 agent 工厂按会话 `meta.storyboard_rewrite_mode` 解析（`orchestrator.py` 中 `agent = self.agent_factories[stage]()` 的单点）；② `_finish_stage` 支持合并阶段结果携带的 `extra_artifacts`（仅允许 STORYBOARD 阶段写入 `prompt_rewrite`），并在合并后就地更新 `prompt_rewrite` 状态、清除其 reconfirm 标记；不改动 `_recalculate_all_statuses` 签名 |
| 运行时新增 | OpenHarness Sidecar（FastAPI wrapper + `oh -p` + Ref2VA 分镜改写 Skill） |
| 前端 | 可选：分镜阶段内只读展示「忽略清单」；其余界面不改 |

### 2.2 复用现有实现（不改动）

- `character_design` 阶段：`CharacterDesignerAgent` 及其生成 / 上传 / 选中 / 版本能力。
- `prompt_rewrite` 阶段：`PromptRewriteAgent`（openharness 模式下作为「确认与编辑」阶段）。
- `reference_generation` 阶段（按现有开关）、`VideoDirectorAgent` 视频生成、`VideoEditorAgent` 后期制作。
- 会话持久化、停点确认、取消、失败恢复、进度事件、版本历史、前端创建后按阶段顺序推进的执行链。
- 灵感生成链路与功能关闭时的上传剧本链路：`meta.storyboard_rewrite_mode="native"` 时一律走现有 Agent。

### 2.3 明确不做

- 不新增侧栏入口、创建页、Pipeline 任务类型或导入接口。
- 不新增工作流阶段，不修改 `WorkflowStage` 与 `get_stage_order()`。
- 不新增 `script_source` 取值：继续使用现有 `upload`，沿用其文件归属校验。
- 不对剧本做清洗：openharness 模式下不调用 `script_cleaning`，也不要求用户预先整理剧本。
- 不逐段、逐集调用模型：分镜与改写一律单次 `oh -p` 全量输出；校验不通过时的修正重试同样是整任务重试。
- 会话创建后不在 native 与 openharness 之间切换；功能关闭不影响已创建会话的模式（模式已固化在 `meta`）。
- 首期固定 Ref2VA。

---

## 三、总体架构

```text
首页「上传剧本」→ POST /api/project/start（script_source=upload，请求不变）
   │  后端：功能开启 → meta.storyboard_rewrite_mode = "openharness"（否则 "native"）
   ▼
主流程 Session（前端按现有 stageOrder 逐阶段执行，无新增阶段）
   │
   ├─ script_generation      ScriptWriterAgent 上传分支 [openharness 模式]
   │                         读取上传文件 → 跳过清洗 → build_import_artifact(原始全文)
   │                         → episodes（原文）/ characters / settings / meta.original_text
   │
   ├─ character_design       现有 CharacterDesignerAgent：AI 生成 或 用户上传 → 选定图片
   │
   ├─ storyboard             [openharness 模式] OpenHarnessStoryboardAgent（工厂按 meta 解析）
   │        ├── 组装输入：原始全文 + 素材清单（角色阶段选定图片 + 后端生成的视觉描述）
   │        ├── HTTP 调用 Sidecar → 单次 oh -p → 一次性输出全部分镜与提示词
   │        ├── 解析 → 弱校验 → 不通过则整任务修正重试（有限次）
   │        ├── 回填指纹等后端字段
   │        └── 返回 storyboard 产物 + extra_artifacts.prompt_rewrite（同一次状态提交）
   │
   ├─ prompt_rewrite         现有 PromptRewriteAgent：条目已完整 → 直接完成；
   │                         之后提供编辑 / 单条重生成 / 修订 / 版本（原生能力）
   │
   ├─ reference_generation   现有阶段（按开关）
   ├─ video_generation       现有 VideoDirectorAgent
   └─ post_production        现有 VideoEditorAgent

Docker 内网：
VideoClaw Backend ──HTTP──▶ OpenHarness Sidecar
                               ├── FastAPI Wrapper（POST /storyboard-rewrite、GET /healthz）
                               ├── OpenHarness Runtime（openharness-ai）
                               ├── Ref2VA 分镜改写 Skill
                               └── H3 改写规范 references（与后端知识资产同源）
```

---

## 四、上传剧本链路设计

### 4.1 模式固化

- `start_project` 现有逻辑不变；新增一行判定：`script_source == "upload" and Config.OPENHARNESS_ENABLED` → `meta["storyboard_rewrite_mode"] = "openharness"`，否则 `"native"`（`Config.OPENHARNESS_ENABLED` 的配置链路见 2.1）。
- 该字段登记进 `SESSION_META_KEYS`。登记的目的不是透出（`public_session_meta` 只过滤 `_` 前缀键，无需登记即可透出到 `_session_meta`），而是让 `_drop_injected_params` 在剧本干预回写时把它当作注入参数剔除，避免它随 `input_data` 回显被写进剧本产物。
- 前端创建后的推进链不变：`WorkflowPanel` 在 `startProject` 之后按 `stageOrder` 依次 `runStage`（从 `script_generation` 开始），不需要新的起始阶段信号。

### 4.2 剧本阶段：最小结构化（不清洗）

`ScriptWriterAgent._run_import_script` 在 openharness 模式下的分支，按现有函数逐项替换清洗依赖：

| 环节 | 现有上传路径 | openharness 分支 |
| --- | --- | --- |
| 读取与归属校验 | `FileReader.extract_text` + `_resolve_uploaded_document` | 不变 |
| 行与候选 | `lines = split_lines(raw_text)`、`detect_candidates(lines)` | 不变（`split_lines` 内部已做 BOM/零宽字符清理与换行统一） |
| 分集边界裁决 | 模型返回原文行号 `llm_starts` | 不变 |
| 场景抽取 | `inferred_settings` + 原文行号 `heading_mapping` | 不变 |
| 元信息与人物推断 | `meta_data`（title / mood / film_type / subject_mode / characters / settings） | 不变 |
| 规则清洗与模型裁决 | `script_cleaning.clean_script` → `_clean_estimate_with_model` → `apply_model_decisions` | **跳过**（这是 `script_cleaning` 唯一的生产调用点） |
| 产物组装 | `build_import_artifact(clean_text, llm_start_lines=clean_starts, setting_by_heading_line=clean_heading_mapping, …)`，其中 `clean_starts` / `clean_heading_mapping` 经 `cleaning.line_map` 换算为清洗后行号 | `build_import_artifact(raw_text, llm_start_lines=llm_starts, setting_by_heading_line=heading_mapping, …)`，**直接传原文行号**，不再经 `line_map` 换算，否则分集切片与 `scene_spans` 错位 |
| `title` / `mood` 回退 | `meta_data` 为空时取 `cleaning.meta` | `meta_data` 为空时取 `script_import.extract_meta(lines)`（`build_import_artifact` 内部也用它生成 `meta`） |
| 行标注后处理 | 用 `cleaning.line_info` 补写叠加层 / 时间码 / 说话人 / 逐行时长 | **跳过**；行标注保留 `build_import_artifact.annotate_lines` 的规则标签（只贴标签，不影响正文） |
| 目标时长 | 用户填写 > 剧本标注（`parse_script_duration_labels(lines)`）> 表格时间码合计（来自 `cleaning.line_info`）> 默认 | 保留用户填写 / 剧本标注 / 默认三级；**跳过依赖 `cleaning.line_info` 的时间码合计分支**；`script_estimate.refresh_artifact` 保留（其估算走 `StoryboardAgent._annotate_episode_script` 的规则计时，标注缺逐行时长时按文本长度规则回退，不依赖清洗写入的 `model_duration` / `overlay`） |
| 产物 meta | `meta.duration_budget="advisory"`、`meta.raw_source_text`、`meta.import_summary`（清洗统计） | 前两者保留；`meta.import_summary = {"mode": "openharness", "cleaning_skipped": true}` |

产物结构（`episodes` / `characters` / `settings` / `line_annotations` / `scene_spans` / `meta.original_text`）与现有上传路径同形：

- `episodes`：按集标题切分的原文（无法识别时整篇一集）；
- `characters` / `settings`：规则提取的显式人物/场景 + 现有模型推断结果；缺少 `character_id` / `setting_id` 时由 `script_revision.item_id` 按名称派生，与现有行为一致；
- `meta.original_text`：`normalize_text(raw_text)` 的结果（去 BOM/零宽字符、统一换行，不改正文）。**传给 OpenHarness 的「原始全文」一律取 `meta.original_text`**，与后端 `source_text` 定位校验使用同一份归一化文本，避免因换行/BOM 差异定位失败。

空清单处理：若规则提取与模型推断均未得到人物/场景，角色阶段将按现有行为抛出「未能从剧本中读取到角色或场景描述数据」；用户可通过现有剧本手动编辑（`modified_script`）补充人物设定后重跑。该行为与当前上传路径一致，不新增降级逻辑。

`script_guard` 预检：`build_import_artifact` 产物形状与现有上传产物相同，剧本锁与 `cast_reparse_ready` 判定预期不变；但必须在 POC 前用最小结构化产物实际验证一次，确认角色/分镜阶段门禁不被拦截（见阶段一第 1 项）。

### 4.3 角色阶段与素材来源

分镜执行时从 `character_design` 产物读取：

- 人物条目：名称、`description` / `h3_description`、`voice_description`、`selected` 图片路径。
- 场景条目：名称、`description`、`selected` 图片路径。

未选定图片的人物/场景不进入素材清单（与现有 Ref2VA 取图口径一致）。

### 4.4 素材描述与编号

**素材描述在后端生成（不在 Sidecar 内生成）**：`OpenHarnessStoryboardAgent` 在后端进程内、以当前 `session_id` 复用现有 VLM grounding 能力（`PromptRewriteAgent._grounding_describe` 的提示词与会话级 `grounding_cache`），为每张选定图片生成客观视觉描述，连同名称与设定说明组成素材清单文本传给 wrapper。多模态直读作为 POC 验证项，首期以文本描述为准。

**编号语义（输入与输出分离）**：

- 输入侧 `<Asset N>`（全局固定）：素材清单按「场景在前、人物在后」编号，仅用于指认图片与描述。
- 输出侧 `<Picture N>`（逐段重编号）：每段提示词中的 `<Picture N>` 必须按该片段视频生成的实际入参顺序从 1 重新编号，规则与 `core.consumption.reference_assets_for_segment()` 一致：该段命中的场景图在前，该段 `characters` 顺序的人物图在后，按选中路径去重。**同时套用视频侧的数量上限**：参考图超过 `MAX_VIDEO_REFERENCE_IMAGES = 4`（`core/video_reference_gate`）时，先移除场景图，再按顺序截断到 4 个人物图。`reference_assets_for_segment()` 本身不做截断，而 `VideoDirectorAgent._get_segment_reference_assets` 会截断，因此 Skill 与后端校验都必须显式套用该规则，否则某段命中超过 4 张图时校验通过但视频实际入参更少、编号错位。

### 4.5 任务提示词模板

```text
使用skill的ref2va模式，我会上传若干个形象图片（具体说明见"图片说明"节），
接下来我会给你一个分镜脚本，帮我把脚本分割并改写为若干段5-15s的视频生成（1-n段），
要求严格遵循文档的内容，不要打乱时序，同时合理规划时间，不要语速过快。
要注意检查一下时序是否合适，话语、动画是否节奏适中，你可以适当修正，
总时长也可以变的，不需要遵循原剧本里的视频时长：

【图片说明】
<Asset 1>：场景·办公室——现代开放式办公区……
<Asset 2>：人物·姣姣——红色连衣裙、长卷发……
…

【分镜脚本】
<原始剧本全文>

【输出要求】
按 Skill 规定输出单个 JSON 对象，一次性给出全部分镜与每段提示词；每段提示词中的 <Picture N>
按该段参考图顺序（场景在前、该段人物按序、去重）从 1 重新编号；每段最多引用 4 张参考图，
超过 4 张时不引用场景图，只按顺序保留前 4 张人物图。
```

写入 Skill 的硬约束：

1. 严格遵循文档内容，不得打乱时序，不得遗漏有效剧情、台词与动作，不得凭空增加剧情。
2. 每段视频时长 5–15 秒（与 `StoryboardAgent.MIN_SEGMENT_DURATION=5` / `MAX_SEGMENT_DURATION=15` 一致），每个镜头 ≥2 秒。
3. 合理规划时间与语速，允许适当修正；总时长可调整，不需要遵循原剧本标注。
4. 非镜头内容不生成镜头，但其中有效的视觉描述应融入相邻镜头的描述中，并在忽略清单中登记被跳过的原文。

---

## 五、OpenHarness 编排设计

### 5.1 `oh -p` 调用契约

| 事实（handoff，源码核实） | 应对 |
| --- | --- |
| `--output-format json` 时 stdout 只有一行 `{"type": "result", "text": "..."}`，无流式事件 | 解析最后一行取 `text`；阶段进度用分阶段动画 + 心跳展示 |
| json 模式不输出错误事件，模型失败可能正常退出且 text 为空 | 退出码非 0 或 text 为空均判失败 |
| `-p` 模式审批回调恒为 True | `--disallowed-tools`（或 `--allowed-tools`）只保留读取类工具 |
| `max_turns` 默认 200 | 显式收紧（建议 `--max-turns 6`，POC 校准） |
| Skill 发现路径含 `~/.openharness/skills/` | Skill 安装到镜像内该目录 |
| 勿用 `--bare` | 不使用 |
| `--api-key` / `--base-url` / `--api-format` / `-m` 逐次覆盖配置 | 凭据经环境变量注入 wrapper，逐次传参，不落盘、不进日志 |
| `--settings` 可注入权限限制 | 与工具白名单双保险 |
| `oh --dry-run -p probe` 不调用模型 | 容器启动自检，结果进 `/healthz` |

### 5.2 调用命令形态

```bash
oh -p "<任务提示词>" \
  --output-format json \
  --append-system-prompt "<系统提示词>" \
  --disallowed-tools "<写入/执行类工具清单>" \
  --max-turns 6 \
  --api-format openai \
  --base-url "$OH_BASE_URL" \
  --api-key "$OH_API_KEY" \
  -m "$OH_MODEL"
```

- 系统提示词复用 `backend/prompts/prompt_rewrite/system_zh.txt`；SKILL.md 必须明确「六段式是 `rewritten_prompt` 字段内部的内容规范，整体回复必须是单个 JSON 对象」。两者能否稳定共存列为 POC 必验项，冲突时对系统提示词做最小适配，不另写改写标准。
- `asyncio.create_subprocess_exec` 执行，超时终止进程组；客户端取消或断开时 wrapper 同步终止子进程组。

### 5.3 Skill 设计

```text
~/.openharness/skills/videoclaw-ref2va-storyboard/
├── SKILL.md          # 读取剧本与素材清单 → 理解与清洗 → 全局分镜规划
│                     #   → 全部片段 Ref2VA 改写 → 自检 → 按 JSON 契约一次性输出
└── references/
    ├── base-en.txt   # 与 backend/prompts/prompt_rewrite/references 同源
    └── ref-en.txt    # 构建时拷贝，按 VERSION 中 sha256 校验
```

### 5.4 输出契约

单次调用一次性输出全部产物（不逐段调用），输出为单个 JSON 对象：

```json
{
  "storyboard": {
    "episodes": [
      {
        "episode_number": 1,
        "episode_title": "第1集",
        "segments": [
          {
            "segment_id": "seg_01_01",
            "segment_number": 1,
            "episode_number": 1,
            "location": "办公室",
            "characters": ["姣姣"],
            "scene_time": "日",
            "scene_space": "内",
            "scene_context": "第1集-第1场 日 内 办公室",
            "total_duration": 10,
            "shots": [
              {
                "shot_number": 1,
                "shot_type": "中景",
                "duration": 5,
                "unit_id": "u_0001",
                "source_unit_id": "u_0001",
                "part_index": 1,
                "part_count": 1,
                "source_text": "……（原文片段）",
                "content": "……（镜头描述，必须逐字包含 source_text）"
              }
            ]
          }
        ]
      }
    ]
  },
  "prompt_rewrite": {
    "items": [
      {
        "id": "seg_01_01",
        "rewritten_prompt": "……（Ref2VA 六段式提示词，<Picture N> 逐段编号）",
        "input_mode": "Ref2VA"
      }
    ]
  },
  "cleaning_report": {
    "ignored": [
      {"text": "第一幕", "reason": "章节标题，非镜头内容"}
    ]
  },
  "self_check": {"order_preserved": true, "dialogue_pace_ok": true, "notes": "……"}
}
```

字段口径（对齐现有 `StoryboardAgent._segment_from_shots` 与 `PromptRewriteAgent._make_item`）：

| 字段 | 来源 | 说明 |
| --- | --- | --- |
| `shots[].unit_id` / `source_unit_id` / `part_index` / `part_count` | 智能体 | 与现有产物字段对齐；`source_unit_id` 标识来源原文单元，`part_index` / `part_count` 表示该单元被拆到第几部分 |
| `shots[].source_text` / `content` | 智能体 | `content` 必须逐字包含 `source_text`（与现有产物约束一致，供前端原文对照）；`source_text` 须为原文中的连续片段 |
| `shots[].duration` / `shot_type` | 智能体 | 后端归一化 `shot_type`、钳制时长 |
| `segments[].scene_time` / `scene_space` / `scene_context` | 智能体（可选） | 能识别场次信息时填写 |
| `segments[].total_duration` / `segment_id` | 后端 | 以镜头时长之和回填；`segment_id` 按 `seg_{ep:02d}_{n:02d}` 规范化并保证唯一 |
| `items[].id` / `name` / `index` / `episode` / `original_prompt` | 后端 | 由分镜经 `h3_modes.collect_segments` 派生（`original_prompt` 即 `shot_content`，与改写阶段同口径） |
| `items[].rewritten_prompt` / `input_mode` | 智能体 | 六段式结构：`subject_definitions`、`summary`、`retention_analysis`、`detailed_description`、`overall_soundscape`、`non_diegetic_music` |
| `items[].duration` | 后端 | 经 `collect_segments` → `resolve_effective_duration` 归一化，与视频阶段同源 |
| `items[].status` / `selected` / `versions` | 后端 | 按 `_make_item` 口径：`status="done"`、`selected=""`（选中版本路径字符串，非布尔）、`versions=[]`（可选记录首版 `source="openharness"`） |
| `items[].input_fingerprint` / `input_dimensions` | 后端 | 提交前按 `core.h3_modes.current_fingerprint` 计算，参数必须与改写阶段 `_input_fingerprint_parts` 完全同源：`style=resolve_style_key(input_data, session_meta)`（默认非空串，漏传会导致指纹不一致、改写阶段误判 stale 并重新调模型）、`grounding_model=resolve_grounding_model(input_data, session_meta)`，`h3_segments` 用同一 `collect_segments` 结果，`scene_map` 取 `reference_generation.scenes`（Ref2VA 下不参与），`artifacts` 为当前会话产物 |
| `items[].grounding` | 后端 | 与 `_make_item` 同结构（`image_hash` / `image_hashes` / `model` / `described`），哈希取该段实际参与描述生成的选中图片，`model` 取 `resolve_grounding_model(input_data, session_meta)` 的结果，与指纹计算使用的 `grounding_model` 为同一值 |
| `cleaning_report` / `self_check` | 智能体 | 写入 storyboard 产物顶层 `meta`：`{"source": "openharness", "cleaning_report": {...}, "self_check": {...}, "model": "...", "skill_version": "..."}`；`strip_internal` 只剥离 `_` 前缀键，该字段可落盘；下游 `collect_segments` 只读 `episodes`，前端只读展示 |

### 5.5 Wrapper 接口

```http
POST /storyboard-rewrite
{
  "session_id": "…",
  "script_text": "…（原始全文）",
  "asset_manifest": "…（素材清单文本，<Asset N>，含后端生成的视觉描述）",
  "options": {"input_mode": "Ref2VA", "language": "zh", "extra_instructions": "…"}
}
→ 200 {"result": {…5.4 结构…}, "meta": {"model": "…", "elapsed_ms": 0, "openharness_version": "…", "skill_version": "…"}}
→ 422 参数错误 / 502 oh 失败（含空文本、JSON 解析失败）/ 504 超时 / 503 模型未配置

GET /healthz → {"status": "ok", "model_configured": true, "skill_loaded": true}
```

- wrapper 内 `asyncio.Semaphore(2)` 限并发；超时默认 600s（可配）；错误统一映射为错误码，不透传 stderr；凭据不出现在响应与日志中。

### 5.6 调用粒度与修正重试

```text
组装输入（原始全文 + 素材清单）→ 单次 oh -p（全量输出）
   │
   ├── 失败（退出码 / 空文本 / 解析失败）→ 阶段失败（用户可重试阶段）
   │
   └── 成功 → 后端弱校验（第六节）
          ├── 通过 → 回填后端字段 → 双产物原子提交
          └── 不通过 → 整任务修正重试（最多 2 次）→ 仍不通过 → 阶段失败，不落任何产物
```

重试上下文预算：重试提示词 = 原始任务提示词（剧本 + 素材清单）+ 违规清单 + 仅不合规片段的 JSON 摘要，不附整份上一版输出；原始剧本长度设可配置上限，超限明确报错并提示拆分，不静默截断。

---

## 六、产物校验与提交

### 6.1 两套校验口径并存

现有 `StoryboardAgent` 对自身生成结果执行强校验（`content` 包含 `source_text`、`_validate_episode_source_coverage` 的拼接全等 + `part_index` 连续），这些校验只在其 `process` 路径内调用。OpenHarness 产物必然经过清洗与合并，因此：

| 产物来源 | 校验口径 |
| --- | --- |
| `StoryboardAgent`（native） | 现有强校验，不改动 |
| `OpenHarnessStoryboardAgent`（openharness） | 弱校验（6.2），不调用 `_validate_episode_source_coverage` |

下游均不套用强校验：`h3_modes.collect_segments` 只读 `segment_id`、`shots[].content`、`duration`、`total_duration`、`location`、`characters`；`PromptRewriteAgent` 只做条目完整性评估；`script_guard` 只做剧本锁与人物重解析就绪判定；`VideoDirectorAgent` 不做覆盖校验。

### 6.2 OpenHarness 产物弱校验清单

| 校验项 | 要求 |
| --- | --- |
| 结构 | episode / segment / shot 层级与字段齐全 |
| 片段时长 | 每段 5–15 秒 |
| 镜头时长 | 每镜头 ≥2 秒；镜头时长之和回填为 `total_duration` |
| 原文包含 | 每个 shot 的 `content` 逐字包含其 `source_text` |
| 原文可定位与时序 | 每个 `source_text` 经空白归一化后可在 `meta.original_text`（即传给 OpenHarness 的同一份归一化原文）中定位，且按全文位置单调不回退（不要求拼接全等） |
| ID 一致 | `segment_id` 唯一，与 `prompt_rewrite.items[].id` 一一对应 |
| 提示词完整性 | 每段 `rewritten_prompt` 非空且含 Ref2VA 六段结构 |
| 人物/场景引用 | `characters` / `location` 命中素材清单名称 |
| 图片引用 | 每段 `<Picture N>` 与 `reference_assets_for_segment()` 计算顺序一致，并套用与 `_get_segment_reference_assets` 相同的上限规则（超过 4 张先去场景、再截断人物）；校验实现优先复用同一函数或 `video_reference_gate` 常量，避免两处口径漂移 |
| 忽略清单 | `cleaning_report.ignored` 登记的文本不得作为任何 shot 的 `source_text`（允许其视觉信息融入 `content`，不做内容级比对） |
| 语速（软校验） | 台词字数 / 片段时长超阈值写入 `self_check.notes`，不判失败 |

### 6.3 双产物原子提交（引擎第二处调整）

现状（已核实）：`_finish_stage` 的 `apply(after)` 由 `_mutate` 在会话锁内对已提交状态的深拷贝执行，依次做 `_sync_artifacts_cross_stages`（STORYBOARD 分支会把已完成的改写条目置为 pending）、写入阶段产物、force_regenerate 的下游清空、分镜显式重跑的下游条目清理，并在中途调用 `_recalculate_all_statuses(after)`；`fn(after)` 返回后，`_commit` 才按「产物发生变化的阶段集合」一次性 CAS 提交到 DB。因此 `apply()` 内的全部内存变更（含本次新增的合并）都落在同一次提交里。

调整：

1. `apply()` 在上述清理逻辑**之后**合并 `result.get("extra_artifacts")`。
2. 合并后**就地更新 `prompt_rewrite` 的状态**（不改动 `_recalculate_all_statuses`：该函数没有单阶段入口，全部 9 处调用都传整个 state）：复刻现有重算中 `prompt_rewrite` 分支的规则（items 非空且全部为 done/failed → `completed`，否则 `waiting` / 空产物 `pending`）写入 `status["prompt_rewrite"]`，并按 `sync_progress_text` 同口径同步 `stage_progress["prompt_rewrite"]` 的文案与百分比。不做全量重算，因为全量重算会把当前分镜阶段刚确定的 stopped / waiting 状态重新归一。
3. **清除 `prompt_rewrite` 的待重新确认标记**：分镜显式重跑集时，`_prune_downstream_items_for_episodes` 会经 `_mark_downstream_reconfirm` 把 `prompt_rewrite` 标为 `reconfirm` 并写入 `stale_episodes`；openharness 模式下提示词已随分镜在同一次提交中全量重生成，该标记对 `prompt_rewrite` 已无意义，合并时一并清除：状态按第 2 点重算，`stage_progress["prompt_rewrite"]` 中的 `stale_episodes` / `stale_reason` / `stale_at` 三个键全部删除（`_mark_downstream_reconfirm` 同时写入这三个键，只删 `stale_episodes` 会让前端继续显示分镜重跑集的过期提示）。`reference_generation` / `video_generation` 的 reconfirm 语义不受影响。该清除仅在存在 `extra_artifacts` 时执行，原生模式不变。
4. 白名单：仅 STORYBOARD 阶段、仅 `prompt_rewrite` 键、仅会话 `meta.storyboard_rewrite_mode=="openharness"`；其他一律忽略并记告警。
5. 失败语义：`apply()` 内任一异常 → `_mutate` 不进入 `_commit`，分镜与提示词都不写入；`_commit` 阶段失败由 `PersistenceService` 回滚并驱逐缓存。两种情况都不会出现「分镜已更新、提示词仍是旧版」的中间态。
6. 回归要求：现有 Agent 不返回 `extra_artifacts`，无该字段时引擎行为与改造前一致；上述合并、状态更新与标记清除合并算作引擎第二处调整，不新增函数签名改动。

不采用 `_sync_artifacts_cross_stages` 钩子的原因：该钩子只接收阶段 payload，把提示词产物塞进分镜产物传递会污染分镜产物契约；新增显式字段更可控。

### 6.4 改写阶段行为

进入 `prompt_rewrite` 阶段后，`PromptRewriteAgent.process` 按现有逻辑评估：条目完整（id 齐全、已完成、非失败）时直接完成并提示「所有分镜均已有改写结果，无需重复调用模型」。该阶段承担：确定性确认、人工编辑入口、单条重生成 / 修订 / 版本管理。

### 6.5 重做语义（三条不同路径）

| 操作 | 行为 |
| --- | --- |
| 分镜阶段重做（force regenerate 或显式重跑集） | 重新调用一次 `oh -p` 全量输出，分镜与提示词双产物同时刷新（提示词由 `extra_artifacts` 覆盖，并清除 `prompt_rewrite` 的 reconfirm 标记；参考图 / 视频阶段的待重新确认语义不变） |
| 用户手动编辑分镜 | 走现有 `modified_storyboard` 介入路径，不调用 `oh -p`；相关提示词按现有机制置为待重新生成 |
| 改写阶段 force regenerate | 原生 `PromptRewriteAgent` 全量重写，不调用 `oh -p` |

---

## 七、模式隔离

- 灵感生成会话与功能关闭时创建的上传会话：`meta.storyboard_rewrite_mode="native"`，所有阶段行为与改造前一致。
- 功能开关只影响新创建会话的模式；已创建会话按固化模式执行。
- 停点、取消、失败恢复复用现有阶段机制；openharness 分镜阶段失败时阶段进入失败状态，可重试；取消时客户端中止请求，wrapper 终止子进程组。
- 进度：`oh -p` json 模式无流式事件，阶段以「组装输入 → 智能体处理 → 校验 → 提交」分阶段动画与心跳呈现。

---

## 八、前端

- 创建流程、阶段导航、停点确认、取消、重试、角色阶段、改写阶段界面均不改；不新增构建期开关。
- 可选改动：分镜阶段复用 `StoryboardStage` 展示分镜；当 storyboard 产物 `meta.source == "openharness"` 时，增加只读「忽略清单」折叠区（被跳过的原文与原因）。
- 预期行为说明：开关是全局的，开启后新建的上传剧本会话一律走 openharness 模式，用户在同一环境里不能再选原生上传链路（只能关闭开关）。首页上传模式的现有文案「按原文保真解析，不重新生成」描述的是剧本阶段（仍然成立：剧本阶段不改正文），但分镜阶段会由智能体清洗并重新规划镜头。建议做最小文案调整，分两个位置：① 首页是创建前页面，拿不到会话 meta，改为读取现有 `GET /api/config` 返回的 `config.openharness.enabled`，为 true 时在上传模式提示旁追加「分镜与提示词由智能体按剧本内容重新规划」；② 创建后的工作流页面按 `/api/project/start` 响应 `params.storyboard_rewrite_mode` 显示同一提示——若决定实施这一处，2.1 中该字段的「可选透出」即改为必做。两处文案均为可选项，由实施时决定，不影响后端链路。

---

## 九、配置与部署

后端 `config.yaml` 新增（同时写入 `DEFAULT_CONFIG` 默认段）：

```yaml
openharness:
  enabled: false            # 默认关闭；开启后新建的上传剧本会话使用 openharness 模式
  base_url: http://openharness:8002
  timeout: 600
  max_turns: 12             # POC 校准值，范围 1–20
  max_concurrency: 2        # 范围 1–4，需与 Sidecar OH_MAX_CONCURRENCY 同步调整
  max_script_chars: 5000    # 原始剧本长度上限，65536 max_tokens 复测校准；0 表示手动设为不限
```

`config.py` 需同步以下六处（按现有 `h3_rewrite` 段的接法逐项对照，缺任何一处都会导致开关不生效、运行时改配置不更新或保存时把 env 覆盖值写回文件）：

| 触点 | 改动 |
| --- | --- |
| `DEFAULT_CONFIG` | 新增 `openharness` 默认段（与上文 yaml 一致） |
| `_coerce_config` | 新增 `openharness` 段归一化：`enabled` 经 `_as_bool`；`timeout` / `max_turns` / `max_concurrency` / `max_script_chars` 转 int 并按范围钳制（如 `max_turns` 1–20、`max_concurrency` 1–4）；`base_url` 转字符串 |
| `Config` 类 | 新增显式属性 `OPENHARNESS_ENABLED` / `OPENHARNESS_BASE_URL` / `OPENHARNESS_TIMEOUT` / `OPENHARNESS_MAX_TURNS` / `OPENHARNESS_MAX_CONCURRENCY` / `OPENHARNESS_MAX_SCRIPT_CHARS`，均经 `_get(CONFIG, "openharness.…", 默认值)` 读取 |
| `_apply_env_overrides` | 新增 `ENV_OPENHARNESS_PATTERN`；新增 `openharness_fields` 收集字典与匹配分支；新增写入段（类型转换后写入 `effective["openharness"]` 并 `env_fields.append("openharness.<field>")`）；把 `VC_OPENHARNESS_` 加入未识别前缀告警白名单。支持 `VC_OPENHARNESS__ENABLED` / `VC_OPENHARNESS__BASE_URL` / `VC_OPENHARNESS__TIMEOUT` / `VC_OPENHARNESS__MAX_TURNS` / `VC_OPENHARNESS__MAX_CONCURRENCY` / `VC_OPENHARNESS__MAX_SCRIPT_CHARS` |
| `_strip_env_overridden` | 新增 `openharness.` 前缀的恢复分支：经 `PUT /api/config` 保存时剥离被 env 覆盖的字段，避免把 env 值写回 `config.yaml` |
| `Config._update_config_locked` | 新增六个 `OPENHARNESS_*` 属性的刷新赋值，使运行时保存配置立即生效 |

配置的开启途径与可见性（已核实）：上述配置全部可经 `config.yaml` 或环境变量开启；`GET /api/config` 的脱敏按敏感键名递归进行、非分段白名单，`openharness.enabled` 不含敏感键，普通用户可见，无需改动脱敏逻辑；若希望管理员在设置页编辑 `openharness.*`，需向 `frontend/app/settings/page.tsx` 的 `GROUPS` 增加字段（可选项，首期不做）。

Sidecar：按用户明确授权的方案 B 实施，新增 `Dockerfile.openharness`（以本地既有 `design-agent-platform:latest` 为基础镜像，内置 `openharness-ai 0.1.9`、FastAPI 与 uvicorn，`--network=none` 纯离线构建，不改变既有前后端镜像构建方式）与 compose 服务 `openharness`（仅后端经 Docker 内网访问，无宿主机端口映射）；环境变量 `OH_MODEL` / `OH_BASE_URL` / `OH_API_KEY` / `OH_API_FORMAT` / `OH_REQUEST_TIMEOUT` / `OH_MAX_CONCURRENCY` / `OH_MAX_TURNS` / `OH_MAX_TOKENS=65536`。凭据优先经子进程环境变量注入（未知 api-format 才回退 `--api-key`），避免 argv 明文；Skill references 构建时从 `backend/prompts/prompt_rewrite/references/` 拷贝并按 `VERSION` 的 sha256 校验。后端测试仍在既有 Docker 测试环境内执行，未因测试触发额外镜像构建。

---

## 十、实施计划

### 阶段一：POC 技术验证（准入门槛）

1. 最小结构化剧本产物（`build_import_artifact` 直接解析原始全文）能通过 `script_guard` 门禁并顺利进入角色阶段（新增前置条件）。
2. `oh --dry-run -p probe` 通过：Skill 注册、网关解析正常。
3. 单次 `oh -p` 真实任务：单行 JSON 可解析，一次性输出全部分镜与提示词。
4. 六段式提示词正确出现在 `rewritten_prompt` 字段内（而非整体回复为纯文本）；`system_zh.txt` 与 JSON 契约可稳定共存。
5. `<Picture N>` 逐段重编号规则可被稳定遵循（以后端校验通过率为指标，样本需包含单段命中超过 4 张参考图的情形）。
6. 失败路径：网关断开、空文本、超时均可被判定失败。
7. 长剧本 token 预算：确定 `max_script_chars` 与输出长度可控性。
8. 后端生成素材描述的稳定性；多模态直读作为备选评估。
9. 与原生上传链路同剧本对比：多余镜头比例、剧情遗漏、时序保持、语速与节奏、耗时与成本。

任一门槛不通过，不进入阶段二。

### 阶段二：后端与运行时集成

1. OpenHarness Sidecar：镜像、wrapper、Skill、启动自检（compose 服务与镜像构建须先取得用户同意）。
2. `config.py` 配置链路（默认段 / `Config` 属性 / 环境变量覆盖）与 `start_project` 模式固化、`SESSION_META_KEYS` 登记。
3. `ScriptWriterAgent` 上传分支的 openharness 路径（跳过清洗、复用 `build_import_artifact` 与人物/场景推断）。
4. `OpenHarnessStoryboardAgent`：输入组装、后端 grounding、HTTP 调用、解析、弱校验、整任务重试、指纹与字段回填、`modified_storyboard` 介入兼容。
5. 引擎两处调整：agent 工厂按模式解析；`_finish_stage` 合并 `extra_artifacts`（含白名单与回归测试）。
6. `script_guard` 门禁验证收口。

### 阶段三：前端可选改动

分镜阶段「忽略清单」折叠展示。

### 阶段四：端到端验证

上传剧本 → 角色（生成 / 上传）→ 智能分镜（单次全量）→ 改写阶段确认与编辑 → 视频生成 → 后期成片；覆盖取消、超时、失败重试、分镜重做与手动编辑分镜两条路径；原生链路（灵感生成、关闭开关后的上传）全链路回归。

### 阶段五：试运行

默认关闭、按环境开启；收集多余镜头比例、剧情遗漏率、人工修改次数、阶段成功率、平均耗时与单次成本，达标后再考虑默认开启。

---

## 十一、验收标准

| 类别 | 验收标准 |
| --- | --- |
| 隔离性 | 灵感生成与关闭开关后的上传链路全链路行为与改造前一致；引擎调整有回归测试 |
| 剧本 | 原始全文原样保存，不调用清洗；角色阶段可正常获得人物/场景清单并通过门禁 |
| 原文保真 | 有效剧情、台词、动作无遗漏；`source_text` 可定位原文且顺序单调；`content` 包含 `source_text` |
| 清洗 | 章节标题、AI 提示词、制作备注等不生成镜头，忽略清单可核对 |
| 分镜 | 每段 5–15 秒；镜头 ≥2 秒；总时长可不同于剧本标注 |
| 提示词 | 每段均有符合 Ref2VA 六段结构的改写结果；指纹与视频阶段口径一致 |
| 参考图 | `<Picture N>` 与实际视频生成入参顺序一致 |
| 一次性 | 分镜与提示词由单次调用产出；改写阶段不再调用模型即可完成 |
| 原子性 | 分镜与提示词同事务落库；超时、空输出、格式错误、校验不通过均不产生半成品 |
| 角色 | 角色阶段生成与上传两种方式均可为智能分镜提供参考图 |
| 端到端 | 可完成上传 → 角色 → 智能分镜 → 改写确认 → 视频生成 → 后期成片 |

---

## 十二、风险与对策

| 风险 | 对策 |
| --- | --- |
| 智能体修改或遗漏原文 | 提示词硬约束 + `source_text` 定位与时序校验 + 忽略清单人工核对 |
| 非镜头内容识别不准 | 全文语义理解替代规则清洗；POC 用含大量干扰项的剧本专项验证 |
| `<Picture N>` 顺序错乱 | 输入 `<Asset N>` 与输出 `<Picture N>` 分离；提示词模板写明 4 张上限规则；后端按 `reference_assets_for_segment()` + 同一上限逐段校验；整任务重试 |
| 系统提示词与 JSON 契约冲突 | Skill 明确六段式仅约束 `rewritten_prompt`；POC 必验，冲突时最小适配 |
| 长剧本上下文超限 | `max_script_chars=5000` 与 `OH_MAX_TOKENS=65536` 配套闸门 + 超限明确报错（提示精简或拆分为多个独立项目/会话，不会自动合并）；重试只附违规清单与不合规片段摘要 |
| 素材描述质量不足 | 复用现有 VLM grounding 与会话级缓存；描述缺失时在素材清单中标注占位 |
| `oh -p` 错误静默 / 权限放行 | 退出码非 0 / 空文本 / 无法从 `type=result` 行提取完整 JSON（含 `rc=0` 截断伪成功）均判失败；OpenHarness 0.1.9 `-p` 模式不消费 CLI `--disallowed-tools`/`--allowed-tools`/`--settings`，真实只读护栏为 `OPENHARNESS_CONFIG_DIR/settings.json` 的 `permission.denied_tools` |
| 引擎调整影响原生流程 | 两处调整均为「无模式 / 无字段时行为不变」，配合原生链路全量回归 |
| 人物/场景提取为空 | 与现有上传路径行为一致（角色阶段报错），用户经剧本手动编辑补充后重跑 |
| 新模式成本高但质量未提升 | POC 同剧本对比，设质量门槛 |

---

## 十三、测试策略

- 后端单元与集成测试遵循项目规则，在既有 Docker 测试环境内执行，不新建测试镜像。新增路径至少覆盖：跳过清洗后的原文行号映射（`llm_starts` / `heading_mapping` 直接传入、分集切片与 `scene_spans` 不错位）、`meta.original_text` 与 OpenHarness 输入同源、忽略清单校验、弱校验各项、`extra_artifacts` 双产物同次提交与 `prompt_rewrite` 状态补算、分镜重做时的覆盖顺序。
- 原生链路回归：现有剧本导入 / 分镜 / 改写相关测试全部保持通过。
- Sidecar wrapper 契约测试在其自身容器内执行（dry-run 探针、失败路径、超时、并发、取消）。
- 前端如有改动，测试遵循现有约定在宿主机运行。
- 端到端验收：真实模型跑通完整链路。

---

## 十四、方案结论

采用：**直接替换现有「上传剧本」链路（功能开关控制、模式固化于会话 meta）+ 剧本阶段跳过清洗并复用 `build_import_artifact` 最小结构化 + 角色阶段原样复用（生成 / 上传）+ openharness 模式下分镜阶段由 `OpenHarnessStoryboardAgent` 单次 `oh -p` 一次性全量输出分镜与提示词 + `extra_artifacts` 同事务原子提交 + 改写阶段沿用原生确认与编辑能力** 的方案。

该方案不新增任何入口与阶段，引擎仅两处针对性调整，即可用 OpenHarness 的全文理解替代上传剧本的规则清洗，并以最少改动接入现有视频生成与后期链路。阶段一 POC（含 `script_guard` 门禁预检）与阶段二至四已于 2026-12-23 全部完成并通过用户准入，实施情况与验收结果见第十五节。

---

## 十五、实施情况与验收结果（2026-12-23）

### 15.1 任务进度与用户决策

OpenSpec 变更 `openharness-upload-storyboard-rewrite` 共 27 项任务全部完成（`openspec instructions apply` 返回 `all_done`）；`openspec validate` 非 strict 与 `--strict` 退出码均为 **0**、零 WARNING。硬门槛与后续决策均留有用户确认记录：

| 决策事项 | 用户决定 |
| --- | --- |
| 1.6 POC 准入 | 同意进入第 2–8 组后端、运行时、前端与 E2E 集成 |
| 6.1 Sidecar 镜像与 Compose | 授权方案 B：以本地 `design-agent-platform:latest` 为基础纯离线构建，compose diff 仅新增 `openharness` 内网服务（不映射宿主机端口） |
| 3.1 跳清洗后标签误抽角色 | 仅最小过滤固定非角色标签名条目，不动 `original_text` 与切片 |
| 4.2 弱校验地点口径 | 采用「素材清单场景名 ∪ 剧本 `settings` 场景名」，虚构地点仍判违规 |
| 审核后长剧本闸门调整 | 复测确认后默认改为 `max_script_chars=5000` + Sidecar `OH_MAX_TOKENS=65536`（`0` 可手动设不限），前端上传卡片同步展示「剧本字数不超过5000字」 |
| 审核收口范围 | 文档与规格同步、超限报错改为「精简或拆分为多个独立项目/会话（各项目独立成片，不自动合并）」、Sidecar 凭据子进程环境变量注入与 `elapsed_ms` 计时修正 |

### 15.2 实施落点

| 分组 | 实际落点 |
| --- | --- |
| 配置与模式固化 | `config.py` 六触点（默认段、`_coerce_config` 归一化、显式属性、`ENV_OPENHARNESS_PATTERN` 覆盖、`_strip_env_overridden` 剥离、`_update_config_locked` 刷新）；`api/routers/workflow.py::start_project` 按上传+开关固化 `meta.storyboard_rewrite_mode`，openharness 会话固定 `video_generation_mode=reference` 并在响应 `params` 透出；`SESSION_META_KEYS` 登记；`config.yaml.example`、`.env.example` 同步 |
| 剧本免清洗分支 | `core/agents/script_agent.py::_run_import_script` 增加 openharness 分支：跳过 `script_cleaning` 与模型裁决，原文与原文行号直传 `build_import_artifact`，`title`/`mood` 回退 `extract_meta`，跳过依赖 `cleaning.line_info` 的行标注后处理与时间码合计，保留 `script_estimate.refresh_artifact`，`meta.import_summary` 记录 `cleaning_skipped: true` |
| Agent / 校验 / 客户端 / Skill | 新增 `core/openharness_client.py`（超时、取消中止并通知 wrapper、并发信号量、错误码映射、凭据不进日志）、`core/openharness_validator.py`（11 项弱校验 + 语速软提示）、`core/agents/openharness_storyboard_agent.py`（后端会话级 grounding 缓存、弱校验不过最多 2 次整任务修正重试、同源指纹、`extra_artifacts` 与 `modified_storyboard` 兼容）；`prompts/openharness/storyboard_task_zh.txt` 与 `skills/videoclaw-ref2va-storyboard/`（含 references 同步与 sha256 校验脚本）；同步更新 `references/VERSION` 中滞后于 `d2ece4a` 的两项过期哈希 |
| 引擎两处调整与额外修复 | `_resolve_stage_factory` 按会话 meta 解析 STORYBOARD 执行器；`_finish_stage` 在同步钩子 / `force_regenerate` 下游清空 / 显式重跑孤儿清理之后白名单合并 `extra_artifacts` 并同步 `prompt_rewrite` 状态与进度、清除 `stale_*` 与 reconfirm。另修复既有 `force_regenerate` 对终态（`completed`）下游执行重复下发 `finish(interrupted)` 触发 `CommitStale` 导致原子提交回滚的缺陷（仅 `status == "running"` 才下发）并补回归测试 |
| Sidecar 与部署 | 新增 `Dockerfile.openharness`、`openharness-sidecar/`（FastAPI wrapper、`oh_json.py`、`verify_skill.py` 与 13 项契约测试）、`docker-compose.yml` 内网 `openharness` 服务、`.dockerignore` 放行 `SKILL.md` |
| 前端 | `StoryboardStage.tsx` 只读「忽略清单」折叠区；`HomePage.tsx` 创建前读 `GET /api/config` 显示智能体规划与「剧本字数不超过5000字」提示；`WorkflowPanel.tsx` 创建后按响应 `params.storyboard_rewrite_mode` 显示提示并兼容刷新恢复 |

### 15.3 关键实测校准与源码事实

1. **只读护栏**：`openharness-ai 0.1.9` 的 `-p` 模式未在 `cli.py` 中接入 `--allowed-tools` / `--disallowed-tools` / `--settings`，审批回调恒 True；wrapper 改用 `OPENHARNESS_CONFIG_DIR/settings.json` 的 `permission.denied_tools` 实现真实拦截（`bash`/`write_file` 实测 denied 且 0 文件落盘）。
2. **JSON 解析与轮数**：`oh` 的 `result.text` 跨轮拼接可能带前导文字、代码围栏或平铺 `episodes`；wrapper 读取 `type=result` 结果行并从 `text` 末段提取完整任务 JSON，Skill 给出 references 绝对路径、`max_turns=12`、禁止前导可见文字。
3. **输出预算**：`OPENHARNESS_MAX_TOKENS=65536` 复测下，2708 字 24 段（74,917 字符，169.5s）、4668 字 42 段（97,458 字符，232.8s）、4667 字 42 段（114,380 字符，288.5s）均完整产出，最后一例经正式 `validate_openharness_output` **0 违规、0 软提示**一次通过；据此定默认 `max_script_chars=5000` + `OH_MAX_TOKENS=65536`。
4. **凭据注入**：核实 0.1.9 支持环境变量鉴权，wrapper 改为子进程 `env` 注入（未知 `api-format` 才回退 `--api-key`），线上真实 `oh` 运行 `ps` 快照确认 argv 不含密钥。
5. **测试隔离**：新增测试 fixture 对 `Config` 类属性做快照与 `finally` 恢复，消除首轮全量中污染 `test_session_snapshot` / `test_user_space` 的问题。

### 15.4 验证结果

| 类别 | 结果 |
| --- | --- |
| POC 1.1–1.6 | 原文直解析 5/5 PASS；5 例真实 `oh -p` 全量 JSON 解析与弱校验 0 违规；超 4 图 `<Picture N>` 2/2 与视频实际入参一致；失败路径（网关断开、`rc=0` 空文本/截断、超时、越权写工具）均正确判定；同模型对比原生多余镜头比例 25%/20%/20%（合计 21.7%）→ openharness **0%**，有效台词保留与时序均为 100%/0 回退，且含全部提示词单次耗时更短 |
| 后端 pytest | 全量在既有 `video-claw-backend-test:latest` 容器执行：`1734 passed, 3 failed`；3 项失败经 `git archive HEAD` 基线 A/B 单跑证实为既有失败，零新增失败；新增 41 项 openharness 测试全过；测试镜像未内置 ruff，未改动镜像 |
| Sidecar | `--network=none` 纯离线构建，构建期 sha256 校验通过；容器内契约测试 **13/13 PASS**；`/healthz` 报告 `skill_loaded:true, model_configured:true, dry_run_ok:true`；线上真实 `oh` 调用 200 且 argv 无密钥 |
| 前端 | `npm run build`（含 Chrome108 pre/post 门禁）、`npm test` 100 passed、浏览器截图核对 7.1/7.2 与 5000 字提示均通过 |
| E2E | 主验收会话 `1798013074700` 剧本/角色/分镜/改写/视频/后期全部 `completed`，`PromptRewriteAgent` 零改写模型调用完成；取消（11.8s 停流、Sidecar 0 残留 `oh`、0 半成品）、10s 超时（旧双产物逐字节不变）、失败后重试、分镜重做与显式重跑清标记、手改置 pending、关闭开关走原生清洗均已实测通过 |

### 15.5 环境限制与未实跑口径

当前测试宿主机无法连通外部 GPU 图像/视频服务，因此：视频生成与后期使用本地 SGLang 协议兼容 mock 服务（返回容器内 ffmpeg 真实编码 MP4）走通真实 HTTP 提交/轮询/下载/MinIO 发布/ffmpeg 拼接代码，**非真实扩散模型视频推理**；角色阶段采用「用户上传参考图」，**未实跑「AI 生成图片」**（角色 Agent 未改动）；灵感生成仅实测创建固化 `native` 与原生单测回归，未跑完整条链路。上述限制已在《POC报告》《审核记录》与 `tasks.md` 验证说明中如实标注，不作完成夸大。

### 15.6 文档与证据索引

- 同目录《POC报告-OpenHarness上传剧本智能分镜改写.md》（含 §1.5 与长剧本 `max_tokens=65536` 补遗）
- 同目录《审核记录-openharness-upload-storyboard-rewrite.md》（用户决策、逐条规格核对矩阵、测试与 E2E 证据、审核意见收口台账、运维注意事项）
- 方案一《方案1-替换主工作流模式（未采用）.md》与方案二《方案2-独立入口模式（未采用）.md》均**未实施**，仅作决策留档
- 验证产物位于 `tmp_verify/`（POC、全量 pytest 日志、Sidecar 契约日志、E2E 阶段日志与浏览器截图）

---

## 附录：外部审核意见处理记录

### 第五轮（针对第四轮修订）

| 审核项 | 处理 |
| --- | --- |
| 指纹回填漏 `style` 维度 | 5.4 改为与 `_input_fingerprint_parts` 完全同源的调用：`style=resolve_style_key(...)`、`grounding_model=resolve_grounding_model(...)`、同一 `collect_segments` 结果、同一 `scene_map` / `artifacts` |
| 清除标记需补全 `stale_*` 三键 | 6.3 第 3 点改为同时删除 `stale_episodes` / `stale_reason` / `stale_at` |
| 9 节脱敏表述待确认 | 定案为按敏感键名递归脱敏，`openharness.enabled` 普通用户可见，无需改动脱敏逻辑；设置页 `GROUPS` 列为可选 |
| 8 节文案②的依赖 | 若实施创建后提示，则响应 `params.storyboard_rewrite_mode` 的透出改为必做 |

### 第四轮（针对第三轮修订）

| 审核项 | 处理 |
| --- | --- |
| `config.py` 改动不止「三处」 | 2.1 / 9 节改为六触点完整清单（含 `_coerce_config`、`_strip_env_overridden`、`_update_config_locked`），并按现有 `h3_rewrite` 段的接法逐项对照 |
| 「单阶段重算」无现成实现，引擎调整数量矛盾 | 6.3 改为合并点后就地复刻 `prompt_rewrite` 分支规则（不改 `_recalculate_all_statuses` 签名），合并、状态更新、标记清除仍归入引擎第二处调整 |
| 合并点与分镜显式重跑的 reconfirm 标记冲突 | 6.3 第 3 点定案：openharness 模式下提示词随分镜同事务全量重生成，合并时清除 `prompt_rewrite` 的 reconfirm 与 `stale_episodes`；参考图 / 视频阶段语义不变；仅在存在 `extra_artifacts` 时执行 |
| 8 节文案建议与首页结构不匹配 | 8 节改为：创建前读 `GET /api/config` 的 `openharness.enabled`，创建后读响应 `params.storyboard_rewrite_mode` |
| 4.5 模板未提 4 张上限 | 【输出要求】已同步写入上限规则 |
| 6.2 原文基准未统一 | 已写明以 `meta.original_text` 为定位基准 |
| `script_estimate` 是否依赖清洗字段 | 4.2 已注明其走 `StoryboardAgent` 规则计时、缺逐行时长时按文本长度回退 |
| `items[].grounding` 口径 | 5.4 已对齐 `_make_item` 结构，并要求与 `current_fingerprint` 使用同一 `resolve_grounding_model` 结果 |
| 12 节风险表未提上限 | 已同步 |

### 第三轮（针对「直接替换上传剧本链路」版本）

| 审核项 | 处理 |
| --- | --- |
| `Config.OPENHARNESS_ENABLED` 不会自动生效 | 2.1 / 9 补齐 `config.py` 三处改动：`DEFAULT_CONFIG` 默认段、`Config` 显式属性、`ENV_OPENHARNESS_PATTERN` 环境变量覆盖与告警白名单 |
| 事务表述错误且合并后缺状态重算 | 6.3 改为「`_mutate` 深拷贝上执行 `apply()` → `_commit` 一次 CAS 提交」；合并后补做 `prompt_rewrite` 单阶段重算，并说明不做全量重算的原因（避免冲掉当前阶段的 stopped / waiting） |
| 跳过清洗后行号空间与后处理未适配 | 4.2 以对照表逐项写明：`llm_starts` / `heading_mapping` 直接传原文行号、`title` / `mood` 回退 `extract_meta`、跳过依赖 `cleaning.line_info` 的行标注后处理与时间码合计分支、传给 OpenHarness 的原文取 `meta.original_text` |
| `<Picture N>` 校验与视频入参上限不一致 | 4.4 / 6.2 套用与 `_get_segment_reference_assets` 相同的 4 张上限规则（先去场景、再截断人物），校验优先复用同一函数或 `video_reference_gate` 常量 |
| `SESSION_META_KEYS` 登记作用写错 | 4.1 改为「供 `_drop_injected_params` 在干预回写时剔除注入参数，避免污染剧本产物」 |
| 产品文案与全局开关的用户预期 | 8 节写明预期行为，并建议一处最小文案调整 |
| 测试范围 | 13 节列出新增路径的覆盖项 |
| Sidecar / Compose 需用户授权 | 9 节与阶段二第 1 项明确标注 |

### 第二轮（针对「独立入口 + 复用主流程」版本）

| 审核项 | 处理 |
| --- | --- |
| `script_source=raw` 为无效值且绕过文件归属校验 | 已取消该取值；沿用现有 `upload`，文件归属校验不变（4.2） |
| 最小结构化产物无法喂给角色阶段 | 不再新建 Agent；上传分支直接复用 `script_import.build_import_artifact` 与现有人物/场景推断，产物结构与现有上传路径一致；空清单行为与现状一致并写明处理（4.2） |
| `extra_artifacts` 机制不存在 | 明确为引擎第二处调整：在 `_finish_stage.apply()` 现有同步 / 清理逻辑之后合并，同事务原子提交，附白名单与失败语义；说明不采用同步钩子的原因（6.3） |
| `create_session` 无法定位起始阶段 | 随架构消解：前端创建后按现有 `stageOrder` 逐阶段 `runStage`，无需新信号（4.1） |
| 模式解析点与 agent 工厂冲突 | 唯一模式来源为创建时固化的会话 meta；剧本阶段读 meta 决定跳过清洗，工厂仅 STORYBOARD 一处分叉（4.1 / 2.1） |
| `script_guard` 门禁 | 列为 POC 第 1 项前置条件（阶段一） |
| force regenerate 语义 | 6.5 区分三条路径：分镜重做重新调 `oh -p`；手动编辑分镜走原生过期机制；改写阶段重做为原生全量重写 |
| `meta.source` 写入位置 | 5.4 明确写入 storyboard 产物顶层 `meta`，并说明 `strip_internal` 只剥离 `_` 前缀键 |
| `selected` 应为版本路径字符串 | 5.4 改为按 `_make_item` 口径初始化为空串 |
| grounding 应在后端生成 | 4.4 明确在后端进程内以 `session_id` 复用现有能力，Sidecar 不调用 VLM |

### 第一轮（针对 Pipeline 独立模块版本，仍适用项）

| 审核项 | 处理 |
| --- | --- |
| 产物契约字段缺失、`content` 须包含 `source_text` | 5.4 已补齐并逐字段标注来源 |
| 强校验与弱校验口径矛盾 | 6.1 明确两套口径并存并列出下游不套用强校验的依据 |
| `<Picture N>` 全局编号与逐段重排冲突 | 4.4 输入 `<Asset N>` 与输出 `<Picture N>` 分离 |
| 人物设计表述不一致 | 角色阶段原样复用（生成 / 上传） |
| 系统提示词与 JSON 契约、修正重试预算、指纹回填 | 5.2 / 5.6 / 5.4 分别给出结论 |
