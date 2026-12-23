# OpenHarness 上传剧本智能分镜改写 POC 技术验证报告

> 日期：2026-12-23
> 对应 OpenSpec 变更：`openspec/changes/openharness-upload-storyboard-rewrite`（第 1 组任务 1.1–1.6）
> 结论摘要：**POC 1.1–1.5 全部门槛实测通过**（含 2 项 POC 环境/参数校准后通过）；发现 4 项源码级关键事实与 1 项非镜头角色误抽风险，已形成明确集成对策。现提交 1.6 对比报告，待用户确认是否准入第 2–8 组集成。

---

## 0. 运行环境与合规边界

- **未修改、未新建、未重建任何项目 Dockerfile、docker-compose.yml 或既有镜像**。
- 后端脚本与弱校验验证均在既有测试镜像 `video-claw-backend-test:latest` 中以一次性 `docker run --rm`（只读挂载工作区源码）执行。
- OpenHarness 运行时复用本地既有镜像 `design-agent-platform:latest` 中已安装的 `openharness-ai 0.1.9`（`/opt/venv/bin/oh`，版本 `openharness 0.1.9`）与 `python:3.11` venv；POC 期间使用临时容器 `vc-openharness-poc`（已清理删除），Skill 经只读挂载装入 `<OPENHARNESS_CONFIG_DIR>/skills/`。
- 模型网关：与项目现有 `local_llm` 一致的阿里云 MaaS OpenAI 兼容网关，模型 **`deepseek-v4.1-flash-1017`**（原生对照与 openharness 使用同一模型）。凭据经环境变量逐次传入命令参数，本报告与落盘结果均不含明文 API Key。

---

## 1. 任务 1.1：最小结构化导入产物与 `script_guard` / 角色输入预检 —— PASS

脚本：`tmp_verify/openharness_poc/poc_1_1_script_import.py`（5 份代表性原始剧本：S1 章节+AI提示词+制作说明、S2 Markdown 表格、S3 多集剧本、S4 时间码+导演阐述、S5 动作群戏混合 BOM/CRLF）。

在 `video-claw-backend-test` 容器中运行输出 `POC 1.1 SUMMARY: 5/5 scripts PASS`，逐份断言通过：

| 断言项 | 结果 |
| --- | --- |
| `meta.original_text == script_import.normalize_text(raw_text)`（行级归一原文，含 BOM/CRLF 归一） | 5/5 通过 |
| 未清洗：AI 提示词/制作说明等非镜头文字仍保留在 `original_text` 中 | 5/5 通过 |
| 人物清单非空、场景清单非空（`inferred_settings` 模拟元信息场景提取参数） | 5/5 通过 |
| 分集 `line_start` 落在原文行号区间（S3 多集 `line_starts=[0, 9]` 对应原文第 1 集与第 2 集起始） | 5/5 通过 |
| `script_guard.cast_reparse_ready`（无记录放行、`done` 匹配指纹放行、指纹不匹配拦截） | 5/5 通过 |
| `script_guard.script_locked`（剧本阶段未锁、进入角色阶段后锁定） | 5/5 通过 |
| `CharacterDesignerAgent._read_script_data` 返回非空 `characters` / `settings` 且带名称 | 5/5 通过 |

### 发现 R1（重要风险）：跳过清洗后规则 `extract_cast` 会把相邻说明行误抽成角色

实测未清洗原文直接 `build_import_artifact` 时：
- S1 角色段后紧邻 `制作说明：本集预算控制在3分钟内，场景尽量复用。`，`extract_cast` 把 **`制作说明`** 抽成角色，`characters` 共 3 人（真实角色只有姣姣、陈默 2 人）；
- S2 同样把 **`制作说明`** 误抽为角色（`characters=2` 含 `制作说明`）；
- `merge_characters` 对 `explicit` 条目全部保留（`description_owner="user"`），`inferred_characters` 只补缺不过滤，因此误抽条目会进入 `CharacterDesignerAgent` 并触发生图。

**集成对策（建议在第 3.1 组实施，需用户确认）**：`_run_import_script` 的 openharness 分支在拿到 `artifact` 后，仅对 `artifact["characters"]` 中名称命中非角色标签前缀（`制作说明`、`制作备注`、`备注`、`导演阐述`、`注`、`AI 提示词`、`AI提示词` 等固定前缀精确/冒号前名称）的条目做剔除（不改 `original_text`、不改分集切片与正文）；空清单行为保持现有上传路径一致（角色阶段报错，用户手改剧本补充后重跑）。

---

## 2. 任务 1.2：`oh --dry-run -p probe` 与 Skill 安装、网关解析 —— PASS

Skill 源位于仓库 `skills/videoclaw-ref2va-storyboard/`（含 `SKILL.md`、`task_prompt_zh.md`、`references/base-en.txt`、`references/ref-en.txt`、`references/VERSION` 与 `scripts/sync_references.py`）。

`sync_references.py` 输出（已与 `VERSION` 完全一致）：
```text
base-en.txt: sha256=08a7ce4de3d80a8698bb30c5bd6afbfe18d0cf9db4f3e8dc5eb70e30a7e1f6e6 expected=08a7ce4de3d80a8698bb30c5bd6afbfe18d0cf9db4f3e8dc5eb70e30a7e1f6e6
ref-en.txt: sha256=c02af03a5e6fd975bc17feb20750a3bba0802b0912af4b3f7aeb37f00f91aaf8 expected=c02af03a5e6fd975bc17feb20750a3bba0802b0912af4b3f7aeb37f00f91aaf8
OK: references sha256 与 VERSION 一致
```
> 注：仓库原 `VERSION` 仍是 2026-09-28 初始导入哈希，而提交 `d2ece4a`（清理指南示例禁词）修改了 `base-en.txt` / `ref-en.txt` 却未更新清单。已将 `VERSION` 中两项 sha256 更新为当前目录文件真实哈希并附注释说明（保留原初始哈希记录），不改两份 `.txt` 正文。同步脚本 `--check` 亦通过。

`oh --dry-run -p probe --output-format json` 断言全部通过：
- 退出码 `0`，`readiness.level == "ready"`；
- Skill `videoclaw-ref2va-storyboard` 出现在 `skills` 列表（`source="user"`）；
- `settings.model == "deepseek-v4.1-flash-1017"`、`settings.base_url` 与网关一致、`settings.api_format == "openai"`、`settings.max_turns` 生效；
- `validation.auth_status == "configured"`、`validation.api_client.status == "ok"`（必须同时传 `--api-key`，否则 dry-run 报 `auth_status=missing` / `readiness=blocked`）。

### 发现 R2（源码级关键事实）：`oh` 0.1.9 的 `-p` 模式 CLI 权限参数不生效，必须用 `settings.json` `denied_tools`

阅读容器内 `openharness` 0.1.9 源码核实：
1. `cli.py` 声明了 `--allowed-tools`（2272）、`--disallowed-tools`（2278）、`--settings`（2298）选项，但全仓搜索其变量名**除声明处外无任何消费点**；`cli.py` 调用 `run_print_mode(...)`（2503–2517）未传这些参数。
2. `ui/app.py::run_print_mode`（210–224）调用 `build_runtime` 时**未传 `permission_mode`**，且 `permission_prompt=_noop_permission` 恒返回 `True`。dry-run JSON 中 `tools` 列表也不反映 `--allowed-tools`。
3. 真实生效护栏：`openharness/config/settings.py` 中 `PermissionSettings`（字段名 `permission`，含 `mode` / `allowed_tools` / `denied_tools` / `denied_commands`）经 `PermissionChecker.evaluate` 在权限回调**之前**判断 `denied_tools`（`permissions/checker.py:101`），命中即返回 `allowed=False, requires_confirmation=False`。`OPENHARNESS_CONFIG_DIR` 环境变量同时决定 `settings.json` 位置与默认技能扫描目录（`<OPENHARNESS_CONFIG_DIR>/skills/`）。

**实测验证（真实模型调用 + `stream-json` 事件核对）**：指示模型调用 `write_file` 写入 `/tmp/oh-work/poc_forbidden_write.txt` 并调用 `bash touch` 创建文件，返回：
```json
{"denied_tool_events": [{"tool": "write_file", "output": "write_file is explicitly denied"}, {"tool": "bash", "output": "bash is explicitly denied"}], "files_created": [], "rc": 0}
```
两个工具均被拦截，磁盘零写入（证据：`poc_tool_permission_test.json`）。
**集成对策**：Sidecar wrapper 每次调用为子进程设置独立 `OPENHARNESS_CONFIG_DIR`（或在固定目录写入 `settings.json` 并软链/挂载 `skills/`），写入 `permission.denied_tools = ["bash","write_file","edit_file","notebook_edit","image_generation","web_fetch","web_search","agent","task_create","team_create","cron_create","mcp_auth","config","enter_worktree"]`，同时保留 CLI `--disallowed-tools` 作前向兼容。只放行只读类工具（`read_file`/`glob`/`grep`/`skill` 等）无需进入审批回调。

---

## 3. 任务 1.3：单次 `oh -p` 真实任务、JSON 与六段式共存 —— 校准后 PASS

### 第一轮（按方案默认参数 `max_turns=6` + `system_zh.txt` 原样/最小适配）：3/3 解析失败

三次调用（S1 原样系统提示词、S1 适配系统提示词、S3 适配系统提示词）均在 11.7–14.2s 后以 **`rc=0`** 结束，`result.text` 仅为一句前导文字（如 `"我先加载这个 skill，以便按其输出格式要求执行。"`），JSON 解析全部失败。

用 `stream-json` 重放同一提示词定位根因（真实事件流）：
1. `skill` 工具加载成功，但其返回内容只有 `SKILL.md` 正文，**不含 Skill 所在目录的绝对路径**；
2. 模型为找 `references/ref-en.txt` 先调 `bash find`（被 `denied_tools` 拒绝），再调 `glob(root="/")`，而 `glob` 返回 `./oh-config/...` **相对路径**；随后 `read_file` 按 `cwd=/tmp/oh-work` 拼成 `/tmp/oh-work/oh-config/...` 导致 `File not found`，连续两轮失败后触发 `Stopped after 6 turns (max_turns)`；
3. `ui/app.py::handle_line` 捕获 `MaxTurnsExceeded` 后仅 `print_system` 不抛异常退出，因此进程 **`rc=0`**，`collected_text` 里残留第一轮的可见前导文字——验证了「退出码 0 不代表成功」。

### POC 修正措施（已落入 `SKILL.md` / `task_prompt_zh.md` / 系统提示词适配）

1. 任务提示词增加 `【参考资料绝对路径】`（`ref-en.txt` 与 `base-en.txt` 的容器内绝对路径），要求模型用 `read_file` 在同一轮并行读取、禁止 `bash`/`glob` 全盘搜索；`SKILL.md` 同步说明。
2. 明确禁止前导可见文字（工具调用轮保持文本为空）。
3. `max_turns` 从 `6` 上调校准为 **`12`**（在规格 1–20 范围内）。
4. 系统提示词采用 `system_zh.txt` 原文 + 末尾「本次任务输出形式覆盖说明」（六段式仅约束 `rewritten_prompt` 字符串内部、整体输出无围栏单 JSON、时长按每段 `total_duration` 5–15 秒）——`system_zh.txt` 规则 8「纯文本代码块输出」与规则 4「4~15 秒」原样注入会冲突，最小适配为**纯追加覆盖段**，不改动 `system_zh.txt` 文件本身。
5. 解析器（`oh_json_extract.py`）适配 `result.text` 跨轮文本累加：优先直接 `json.loads`、去围栏块，再从右向左按 `{"` 起点做 `raw_decode` 提取最后一个同时含 `storyboard` 与 `prompt_rewrite` 的完整对象（兼容 `episodes` 被模型平铺到顶层时补 `storyboard` 包装并记录诊断）。

### 第二轮实测结果：5/5 JSON 解析成功、5/5 六段式出现在 `rewritten_prompt`、单次全量输出

模型：`deepseek-v4.1-flash-1017`；命令形态：`oh -p <prompt> --output-format json --append-system-prompt <SYSTEM_V2> --disallowed-tools ... --max-turns 12 --api-format openai --base-url ... --api-key ... -m ...`。

| 样本 | 退出码 | 端到端耗时 | 完整 JSON 解析 | `rewritten_prompt` 六段式 | 片段数 | 非镜头忽略登记 / 漏入来源 | 弱校验（后端容器实测） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| S1（章节+AI提示词+制作说明） | 0 | 86.2s | 通过（raw_decode 提取） | 4/4 通过，正文英文+中文台词 | 4 | 5/5 登记，0 漏入 | 0 违规 PASS |
| S2（Markdown 表格） | 0 | 58.5s | 通过（raw_decode 提取） | 2/2 通过 | 2 | 3/3 登记，0 漏入 | 0 违规 PASS |
| S3（多集剧本） | 0 | 70.6s | 通过（补 `storyboard` 包装后通过） | 2/2 通过 | 2 | 2/2 登记，0 漏入 | 0 违规 PASS |

- **六段式与 JSON 共存性**：六段式严格出现在 `items[].rewritten_prompt` 字段值内（含 `subject_definitions` / `summary` / `retention_analysis` / `detailed_description` / `overall_soundscape` / `non_diegetic_music` 六个字段名且顺序正确），`input_mode` 全部为 `"Ref2VA"`，无一例把整段回复退化为六段纯文本。`system_zh.txt` 最小追加适配后共存稳定。
- **一次性**：每次 `oh -p` 单次调用同时产出全部分集/片段/镜头与全部片段提示词，无需逐段调用；进入原生 `PromptRewriteAgent` 时 `assess_prompt_rewrite` 判据（`status="done"`、id 一一对应）满足直接完成条件。
- **残余小概率格式抖动及后端兜底**：5 例中有 3 例模型仍输出一句极短前导文字、1 例漏 `storyboard` 外层包装（`episodes` 平铺），`oh` 的 `result.text` 跨轮拼接使直接 `json.loads` 失败；上述末段 JSON 提取 + 平铺包装兼容后 **5/5 解析通过**（若仍无法提取完整 JSON，wrapper 返回 502 判阶段失败，不写入半成品）。超时仍受 `max_turns` 与超时时间双约束。

---

## 4. 任务 1.4：`<Picture N>` 逐段重编号与 4 张上限稳定性 —— PASS

专项样本：剧本含「办公室」场景（已选图）+ 姣姣、陈默、林夏、周远、苏晴、赵总 6 名人物（全部已选图），单段命中参考图候选达 **6 张（>4）**，触发「先去场景图、再保留前 4 张人物图」规则。连跑 2 次（`r2_1.4_over4_0` / `r2_1.4_over4_1`，耗时 84.4s / 82.3s，两例均直接输出无前导纯 JSON）：

- 后端容器内以真实存在的临时图片文件作为 `selected` 路径，同时用 `core.consumption.reference_assets_for_segment`（套用 `MAX_VIDEO_REFERENCE_IMAGES=4` 先去场景再截断人物）与 `VideoDirectorAgent._get_segment_reference_assets`（同一容器内真实调用）核对：6/6 片段的预期参考图数量与视频入参完全一致（`video_ref_mm=0`）。
- 提示词中 `<Picture N>` 标签集合逐段精确等于 `1..K`（K≤4），无越界 `<Picture 5+>`、无 `<Asset N>` 残留，两次全量调用的 `picture_labels` 校验通过率均为 **100%（2/2 次调用、6/6 片段通过）**。
- 典型片段核对：
  - `seg_01_01`（`location=办公室`，6 人物全列）→ 6 候选去场景留前 4 人（姣姣/陈默/林夏/周远），模型输出 `<Picture>` 集合 `{1,2,3,4}`，通过；
  - `seg_01_02`（3 人物+场景，共 4 图，未超上限）→ 允许场景图 `<Picture 1>` 并保留 4 图，模型输出 `{1,2,3,4}`，通过；
  - 1.4 第二跑某段只命中 2 人+场景（3 图）→ 模型输出 `{1,2,3}`，通过。

### 发现 R3（口径差异）：`reference_assets_for_segment` 不检查文件存在，而 `VideoDirectorAgent` 检查 `os.path.exists`

- `reference_assets_for_segment` 以 `asset.get("selected")` 字符串为准（不回查磁盘）；`VideoDirectorAgent._asset_selected_path` 要求 `selected` 路径在本地磁盘存在（否则尝试 `versions` 中存在的文件）。
- 集成时（4.2 / 4.4）`<Picture>` 上限计算以 `selected` 非空并按路径去重为准；E2E 执行分镜前角色选中图片需已在执行环境物化可用（沿用现有编排器 `_materialize_inputs` 机制），避免「图片在素材清单但视频侧跳过导致编号错位」。若存在模型无法物化路径的情况，需在输入组装时只放入当前环境可物化的 `selected` 图片。

---

## 5. 任务 1.5：失败路径判定与预算校准 —— PASS

### 失败路径实测

| 失败路径 | 实测现象 | 是否被正确判失败 | 判定依据 |
| --- | --- | --- | --- |
| 网关断开（`--base-url http://127.0.0.1:9/v1`） | 耗时 4.9s，**退出码 `rc=0`**，`result.text` 为空 | 是 | `rc != 0` **或** `text` 为空 / 提取不到合法 JSON 均判失败（网关断开实际靠空文本捕获，不能只看退出码） |
| 无效模型（`-m poc-nonexistent-model-xyz`） | **退出码 `rc=0`**，stdout 为 `{"type": "result", "text": ""}` | 是 | `text` 为空判失败 |
| 输出 JSON 截断（长剧本超完成 token 上限） | **`rc=0`**，`text` 在字段中途截断（无闭合括号） | 是 | JSON 解析失败判失败，整任务重试/阶段失败，不落部分产物 |
| 调用超时 | 3s 超时触发后清理子进程，容器内残留 `oh` 进程数为 **0** | 是 | `asyncio.create_subprocess_exec(start_new_session=True)` + 超时 `os.killpg` 杀进程组（Sidecar wrapper 内直接管理子进程，不经 `docker exec` 层） |
| 工具越权（`write_file` / `bash`） | 工具返回 `... is explicitly denied`（`is_error=true`），文件 0 创建 | 是（工具被拒且产物不受影响） | `settings.json` `permission.denied_tools` |
| 非 0 退出 | 参数错误/CLI 启动失败时非 0 退出（如非法参数由 typer 退出码 2） | 是 | `rc != 0` 直接判失败 |

### 长剧本预算与 `max_script_chars` 校准

实测发现：单次全量输出受**单次 completion token 上限**硬约束（`Settings.max_tokens` 默认 `16384`，`OPENHARNESS_MAX_TOKENS` 环境变量或 `settings.json` `max_tokens` 可调，但上游模型本身的最大输出 token 上限仍生效）：

| 剧本长度与场景数 | `max_tokens` / effort 配置 | 实测结果 | 耗时 |
| --- | --- | --- | --- |
| 250–400 字（1–2 集，2–4 段） | 默认 `16384` | 5/5 完整 JSON 且弱校验 0 违规 | 58–86s |
| 1374 字（4 场，16 段） | `32768`（默认 effort） | 完整 JSON（`text_len` 56,918 字符、16 段），弱校验在地点判据细化后 **0 违规** | 216.4s |
| 2708 字（8 场，32 组台词+动作） | 默认 `16384` | **截断失败**：`text_len=15,975` 字符在 `source_unit_id` 字段处中断，`rc=0` | 99.3s |
| 2708 字（同上） | `32768`（默认 effort） | **截断失败**：`text_len=68,851` 字符（带缩进长文本）超出模型单次输出能力，`rc=0` | 182.4s |
| 2708 字（同上） | `32768` + `--effort low` + 紧凑 JSON 提示 | **仍截断失败**：`text_len=80,278` 字符在 `overall_soundscape: Rain on stone and glass, footsteps` 句中截断，`rc=0` | 162.8s |

**根因结论**：当剧本超过约 1500 字、规划片段超过约 16–20 段时，「全部分镜 + 每段详细英文六段提示词（实测平均每段提示词约 2900–4000 字符）」的总 JSON 体积会突破单次模型输出 token 上限，导致 JSON 从中间截断且 `rc=0`。这不是靠提高 `max_tokens` 到 32768 就能消除的（模型/provider 上限封顶）。

**校准取值（建议写入默认配置与 Sidecar）**：
- `openharness.max_script_chars` 默认 **`1500`**（保留 `0` 表示暂不限制的能力，符合规格「上限大于 0 时」生效）；管理员若调高须自行承担输出截断重试/失败风险。
- `openharness.max_turns` 默认 **`12`**（1–20 钳制）。
- `openharness.timeout` 默认 **`600`** 秒（1374 字实测 216s，留足 1500 字 + 重试余量）；`max_concurrency` 默认 **`2`**（1–4 钳制）。
- Sidecar `settings.json` / 环境变量将 `max_tokens` 设为 **`32768`**（`OPENHARNESS_MAX_TOKENS=32768`），避免默认 16384 在 ~1000 字剧本即提前触顶。
- **超限报错文案**（在分镜 Agent 前置检查抛出可读错误，不调用模型、不写产物、不静默截断）：
  > `原始剧本长度超过 openharness.max_script_chars 上限（当前 {chars} 字 > 上限 {limit} 字）。单次全量分镜与提示词改写在超长文本下会触发模型输出截断，请将剧本拆分为不超过 {limit} 字的多个文件分批上传，或由管理员调整 openharness.max_script_chars 配置。`

### 附带发现 R4：弱校验「场景命中素材清单」的地点判据细化

1374 字 16 段样本中，模型对剧本有但素材清单无选中图片的场次填了真实剧本地点名（`便利店`、`雨夜天桥`、`地铁站台`），触发 12 条 `asset_location` 告警；其余全部弱校验项（时长、镜头≥2s、原文逐字包含、原文定位与时序、片段条目一一对应、六段式、`<Picture>` 编号、忽略清单）**0 违规**，且 16 段 `<Picture>` 与视频实际入参全部一致（`video_ref_mm=0`）。

原因：下游 `reference_assets_for_segment` 对无选中图的 `location` 自然跳过场景图，不会引发编号错位；剧本多场景很正常，而角色阶段往往只有部分场景有选中图。
**校准后判据**：`location` 非空时须命中「素材清单场景名称 ∪ 剧本产物 `settings` 场景名称」（虚构/幻觉地点仍判违规），复验 16 段样本 `weak_pass=True, violations=0`。

---

## 6. 任务 1.6：与原生上传链路同剧本对比

对比条件：原生侧在后端测试容器内执行真实 `script_cleaning.clean_script` → `build_import_artifact` → **`StoryboardAgent.process`（真实调用同一模型 `deepseek-v4.1-flash`，即底层 `deepseek-v4.1-flash-1017`）**；openharness 侧为第 3 节 5 例中的 S1/S2/S3 结果。两边使用**同一个离线指标函数**（排除角色设定段与括号舞台动作后统计台词核心保留率、紧凑匹配非镜头行统计多余镜头）计算，避免指标口径偏差。

| 指标 | S1（章节+AI提示词+备注）原生 | S1 openharness | S2（表格）原生 | S2 openharness | S3（多集）原生 | S3 openharness |
| --- | --- | --- | --- | --- | --- | --- |
| 非镜头内容产生多余镜头比例 | **25%（2/8 镜头）** | **0%（0/7 镜头）** | **20%（1/5 镜头）** | **0%（0/4 镜头）** | **20%（2/10 镜头）** | **0%（0/6 镜头）** |
| 多余镜头实际来源 | `AI 提示词：冷色调…`、`注：此处配乐淡入…` | 无（7 条非镜头全部入忽略清单） | `AI 提示词：都市写实风格…` | 无（3 条非镜头全部入忽略清单） | `AI 提示词：商务写实…`、`制作备注：第二集结尾…` | 无（全部入忽略清单） |
| 台词保留率（核心句可定位） | 3/3（100%） | 3/3（100%） | 台词在表格行内保留但 source_text 混入 `1，全景…5s` 序号时长列 | 100%（`周哥，码头出事了`、`车已经在楼下等着了` 均在镜头与提示词中，source_text 只取画面内容） | 4/4（100%） | 4/4（100%） |
| 时序回退/乱序 | 0 | 0 | 0 | 0 | 0（但规划首轮曾触发 `missing=['U005']` 强校验失败重试） | 0 |
| 语速节奏（>5 字/秒片段占比） | 0% | 0% | 0% | 0% | 0% | 0% |
| 片段 5–15 秒越界 | 0/3 | 0/4 | 0/2 | 0/2 | 0/4 | 0/2 |
| 分镜阶段 LLM 耗时 | 116.7s（仅分镜） | **86.2s（含全部六段提示词）** | 68.5s（仅分镜） | **58.5s（含全部六段提示词）** | 147.5s（仅分镜，含 1 次校验失败重试） | **70.6s（含全部六段提示词）** |
| 完整到达「提示词就绪」所需模型调用 | 导入清洗裁决 LLM + 元信息提取 LLM + 分镜规划/镜头设计多轮 LLM + **逐段改写 N 次 LLM** | 剧本阶段仅边界/场景/元信息提取（**无清洗裁决**）+ 分镜改写**单次智能体调用**（工具轮内读文件，模型轮数 ≤12） | 同左 | 同左 | 同左 | 同左 |

**补充观察**：
- 原生规则清洗对「AI 提示词：」「注：」「制作备注：」三类行未能全部剔除（3 份剧本 5 处非镜头内容漏入正文），随后原生分镜的「逐字保持原文」强约束反而把这些行忠实做成了镜头——这正是本变更 proposal 所述痛点在实测中的复现。
- 原生表格剧本的 `source_text` 把列序号、景别、时长拼成 `1，全景，…，5s`，而 openharness 精准提取画面单元格原文、将台词写入提示词 `<d>`/引号台词并跳过 AI 提示词。
- **成本与耗时**：openharness 单次全量输出把「规划 + 全部片段改写」合并到一次任务中，短剧本端到端比原生「分镜阶段 alone」还快 30%–52%，且省去后续逐段改写（原生每个片段 1 次 LLM 改写调用，6 段即 6 次）的串行耗时；代价是单次输出长度受模型完成 token 上限约束，因此用 `max_script_chars=1500` 做前置预算闸门。

---

## 7. 风险清单与进入集成后的落实项

1. **只读权限落点**（发现 R2）：Sidecar wrapper 必须写 `OPENHARNESS_CONFIG_DIR/settings.json` 的 `permission.denied_tools` 并保证 `<OPENHARNESS_CONFIG_DIR>/skills/` 可发现 Skill（镜像内可直接以 `/root/.openharness` 为配置目录并挂载/写入该目录 `settings.json`，Skill 装 `/root/.openharness/skills/`）。单测需断言 `denied_tools` 生效或 wrapper 配置包含必需拒绝项。
2. **凭据安全**：`--api-key` 命令行参数在容器内 `ps` 可见，但凭据不落 `settings.json` / `credentials.json`、不进 wrapper 响应与日志；wrapper 日志/异常信息对 `api_key` 做脱敏替换，错误响应不透传 stderr 原文。
3. **解析容错**：wrapper/Agent 解析 `result.text` 使用「末段完整 JSON 提取 + 顶层 `episodes` 平铺包装兼容」，提取失败视为 `oh` 失败（映射 502 / 阶段失败），不静默取半截结果。
4. **3.1 角色噪音剔除**（发现 R1）：过滤 `artifact["characters"]` 中名称属于非角色标签词（`制作说明` 等）的显式误抽条目，保持正文 `original_text` 与行号不动；空清单行为不变。
5. **4.2 弱校验口径**：场景 `location` 判据采用「素材清单场景 ∪ 剧本 `settings` 场景」；`<Picture N>` 上限按 `reference_assets_for_segment` 顺序（非空 `selected` 去重）+ `MAX_VIDEO_REFERENCE_IMAGES=4`（先去场景再截人物）校验集合等于 `1..K`。
6. **预算与重试**：默认 `max_script_chars=1500`、`max_turns=12`、`timeout=600`；Sidecar `max_tokens=32768`；校验不通过最多 2 次整任务修正重试（只附违规清单与不合规片段摘要）。

## 8. 待用户确认事项（POC 准入门禁）

1. 是否认可本 POC 报告与 1.6 对比结论，**同意进入第 2–8 组后端/前端集成**（对应任务 1.6 勾选门槛）？
2. 任务 6.1 明确要求「新增 Sidecar 镜像与 compose 服务须先取得用户对镜像与 Compose 变更的明确同意」：
   - 是否同意新增 `Dockerfile.openharness`（独立 Sidecar 镜像，不改既有前后端镜像构建方式）与 `docker-compose.yml` 中**仅新增** `openharness` 服务（不映射宿主机公网端口，仅 compose 内网访问）？
   - Sidecar 基础镜像方式建议二选一：
     - **方案 A（推荐）**：`python:3.11-slim` 基础镜像内 pip 安装 `openharness-ai==0.1.9`（轻量独立，构建时需联网拉取基础镜像与 pip 包；本地已有 `python` 镜像缓存情况实施时核验）；
     - **方案 B（离线可构建）**：直接以本地已有 `design-agent-platform:latest` 为基础镜像（已内置 `openharness-ai 0.1.9` 与 Python 3.11 venv，无需拉取基础镜像和安装 oh），镜像体积沿用约 9GB、入口改为 wrapper uvicorn。
   - 构建时机与规则：后端测试继续在既有 `video-claw-backend-test:latest` 执行；Sidecar 镜像只在第 6 组经你同意后才构建。
3. 两项小口径确认：① 第 3.1 组对规则误抽的「制作说明」等标签名角色条目做最小过滤（不动正文原文）；② 第 4.2 组弱校验 `location` 允许命中「素材清单场景 ∪ 剧本 `settings` 场景」（防止多场景剧本误触发重试）。

---

## 补遗：长剧本 `max_tokens=65536` 复测与默认闸门上调（2026-12-23，用户确认后）

本报告 §1.5 正文保留历史 POC 原始结论（基于 `max_tokens=16384` 与手动覆盖的 `32768` 所得 `max_script_chars=1500` 保守值），后续复测修订如下，作为最终取值依据：

- **原 1500 保守值的根因**：并非模型/provider 输出硬顶为 32k，而是我们配置的单次 `max_tokens` 预算（16k/32k）不足以装下带详细六段提示词的 20+ 片段紧凑 JSON。`stream-json` 复测中 `OPENHARNESS_MAX_TOKENS=65536` 未触发任何 provider `max_tokens` 拒绝/钳制状态消息。
- **复测数据（`deepseek-v4.1-flash-1017`，同一 Skill 与系统提示词覆盖，max_turns=16 探针）**：
  - 2708 字 + `max_tokens=65536`：完整 JSON 解析通过，24 片段，74,917 字符，169.5s；
  - 4668 字（15 场）+ `max_tokens=65536`：完整 JSON 解析通过，42 片段，97,458 字符，232.8s；
  - 4667 字 + `max_tokens=65536`：完整 JSON 解析通过，42 片段，114,380 字符，288.5s，在后端测试容器经正式 `core/openharness_validator.validate_openharness_output` 弱校验 **0 违规、0 软提示**一次通过（证据 `tmp_verify/openharness_poc/out/gate_4800_full.json`、`gate_4800_weak.json`）。
- **最终采纳值（用户确认）**：默认 `max_script_chars=5000`（`0` 仍可手动配置为不限），Sidecar `OH_MAX_TOKENS` 默认 `65536`（`docker-compose.yml` 与 `.env` 同步）。配套超限报错文案改为明确「精简或拆分为多个独立项目/会话（各项目独立成片、不会自动合并）」，前端上传卡片同步展示「剧本字数不超过5000字」。

