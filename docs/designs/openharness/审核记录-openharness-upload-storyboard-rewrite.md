# OpenSpec 变更实施审核记录：openharness-upload-storyboard-rewrite

> 日期：2026-12-23
> 审核性质：按规格逐条核对实现与验收证据的实施审核记录（对应任务 8.3）。**严格区分 OpenSpec 格式校验与实施验收，不以格式通过替代实施验收，也不以实施通过掩盖格式警告。**

---

## 1. 用户决定与授权记录在案

本变更 1.6、6.1 为硬用户门禁。实施过程中通过结构化提问取得用户明确选择，其余用户决策一并记录：

| 事项 | 用户决定 | 落点 |
| --- | --- | --- |
| POC 1.6 是否进入后端集成 | **同意进入集成**（POC 报告与 1.6 同剧本对比交付后确认） | 任务 1.6 勾选，进入第 2–8 组 |
| 任务 6.1 Sidecar 镜像与 Compose 变更 | **授权方案 B：复用本地 `design-agent-platform:latest` 作为 Sidecar 基础镜像** | `Dockerfile.openharness` 纯离线构建；`docker-compose.yml` diff 仅新增 `openharness` 服务（+18 行、0 删除，不映射宿主机/公网端口） |
| 3.1 跳过清洗后 `extract_cast` 误抽「制作说明」等标签角色 | **最小过滤标签名角色** | `script_agent.py` 仅剔除固定非角色标签名条目，不动 `original_text`、行号与空清单行为 |
| 4.2 弱校验 `location` 场景命中口径 | **允许素材清单场景名 ∪ 剧本 `settings` 场景名**（虚构地点仍判违规） | `core/openharness_validator.py` `allowed_location_names` |
| 审核后长度闸门调整（用户提问「1500 是否保守、5000 或不限行不行」） | **默认 `max_script_chars=5000` + Sidecar `OH_MAX_TOKENS=65536`**（`0` 保留可手动设不限） | `config.py`、`config.yaml.example`、Sidecar `app.py`、`docker-compose.yml`（仅 `openharness` 块内默认值）、`.env`/`.env.example`、规格与 design |
| 外部审核收口范围（用户多选） | **全部实施三项**：① 文档与规格收口（审核 1/2/5/6/7 项）② 改超限报错文案（审核 3 项）并**前端新增提示「剧本字数不超过5000字」** ③ Sidecar 凭据 env 注入（审核 8 项）+ `elapsed_ms` 计时修正（审核 4 项指标口径） | 见本文件 §2、§3、§6、§7 及 `tasks.md` 审核收口复测补充 |

其他默认约束遵守情况：未修改任何既有 Dockerfile、后端/前端构建方式；后端测试与验证全部在既有 `video-claw-backend-test:latest` 容器中执行（未因测试构建任何镜像）；Sidecar 镜像仅在第 6 组取得授权后构建。

---

## 2. OpenSpec 格式校验结果（与实施验收分开）

| 命令 | 退出码 | 输出结论 |
| --- | --- | --- |
| `openspec validate openharness-upload-storyboard-rewrite`（非 strict） | **0** | `Change 'openharness-upload-storyboard-rewrite' is valid`（零 WARNING） |
| `openspec validate openharness-upload-storyboard-rewrite --strict` | **0** | `Change 'openharness-upload-storyboard-rewrite' is valid`（零 WARNING） |

历史情况与收口说明：初版实施交付时 `--strict` 退出码 1，仅有 2 条 `script-import` MODIFIED Requirement 文本 >500 字符 WARNING。外部审核建议精炼非 MUST 展开句消除告警；在 `/tmp` 临时副本验证退出码 0 并经用户确认后，已在仓库内完成精炼：**Requirement 名称不变、全部 Scenario 名称与文本不变、所有 MUST/SHALL 规范语义保留**，仅压缩展开说明措辞。同时按审核第 5 项将「只解析标准输出的单行结果」修订为与实际实现一致的表述（读取 `type=result` JSON 结果行并提取 `text` 中的完整任务 JSON 对象，兼容前导文字/围栏/平铺 `episodes` 包装，含 `rc=0` 截断伪成功判失败 Scenario），并将模型凭据约束更新为优先经子进程环境变量注入、不得暴露在命令行参数中。`openspec instructions apply` 仍返回 `state: all_done`（27/27）。

---

## 3. 自动化测试与回归证据（全部在既有 Docker 测试环境内）

### 3.1 后端 pytest（`video-claw-backend-test:latest`，`uv run --no-sync python -m pytest`，`VC_REFERENCE_GENERATION__ENABLE=true`）

- 新增测试文件（共 **41** 项断言用例，全部通过）：
  - `tests/test_openharness_config_mode.py`（10 项，含 `clean_oh_env` 全局 `Config` 快照恢复隔离）
  - `tests/test_openharness_import_branch.py`（3 项 + 与既有导入回归同跑）
  - `tests/test_openharness_storyboard_agent.py`（22 项）
  - `tests/test_openharness_engine.py`（6 项，含下游 `completed` 执行记录下的 `force_regenerate` 原子提交回归）
- 全量 `pytest tests` 最终代码运行结果：**`3 failed, 1734 passed`**（日志 `tmp_verify/openharness_full_pytest_final.log`）。
- **审核收口复跑（默认 5000 与超限文案变更后）**：定向 4 个 openharness 测试文件 `41 passed`；全量 `pytest tests` 再次为 **`3 failed, 1734 passed`**（3 项失败与上述 HEAD 基线清单完全相同，零新增失败；日志 `tmp_verify/openharness_full_pytest_after5000.log`）。
- 严格 A/B 基线对照（用 `git archive HEAD` 导出未改动基线源码到独立临时目录、同一测试镜像与参数运行）：
  - 全量中唯一失败的 3 项在 HEAD 基线上同样失败：
    1. `tests/test_core_workflow_integration.py::test_cross_stage_patch_and_image_upload_commit_together`（基线单跑同样 `1 failed, 33 passed`）
    2. `tests/test_custom_image_capabilities.py::test_example_templates_register_expected_declarations`（基线单跑同样失败）
    3. `tests/test_custom_image_capabilities.py::test_example_templates_drive_expected_request_fields`（基线单跑同样失败）
  - 结论：**现有导入 / 分镜 / 改写 / 引擎 / 其余测试无新增失败**。
- 首轮全量曾出现 `test_session_snapshot` 3 项与 `test_user_space` 1 项失败，经排查为**本变更新增测试** `Config._update_config_locked` 直接改写全局 `Config` 未恢复导致的跨测试污染；已在 fixture 中加全量快照/`finally` 恢复，第二轮及最终轮全量均不再失败。这属于测试自身隔离修复，非生产代码绕过。
- ruff：既有测试镜像未内置 `ruff` 可执行文件（`Failed to spawn: ruff`），未修改镜像或联网装工具，未执行 ruff；语法与导入经 1734 项 pytest 导入覆盖验证。

### 3.2 前端（宿主机按项目约定）

- `npm run build`（带 `BACKEND_INTERNAL_URL=http://backend:8500`、`NEXT_PUBLIC_BACKEND_PORT=8500`）成功，含 `prebuild`/`postbuild` Chrome108 检查通过。
- `npm test`：**100 passed, 0 failed**。
- `npm run check:chrome108`：`[chrome108] OK：源码 app/components/lib 无 Chrome>108 API/CSS，产物 CSS 回退齐全`。
- 清空式组装 `.next-runtime` 并 `docker compose restart frontend` 生效（保留挂载目录 inode）。
- **审核收口补充（上传卡片「剧本字数不超过5000字」提示）**：重新构建（Chrome108 pre/post 通过）+ 100 项单测通过 + 清空组装 `.next-runtime` 重启前端后，在可见浏览器窗口（`visibilityState=visible`）核对「导入剧本」模式下三段文字全部可见，截图 `tmp_verify/oh_ui_max5000_hint.png`（已人工读图复核）。

### 3.3 Sidecar 镜像与契约测试（Sidecar 容器内执行）

- `docker build --pull=false --network=none -f Dockerfile.openharness -t video-claw-openharness:latest .` **纯离线构建成功**；构建期 `verify_skill.py` sha256 校验通过。
- 容器内契约测试（`openharness-sidecar/tests/contract_test.py`）在审核收口前的镜像上输出 12 项 PASS；**本次凭据 env 注入与 `OH_MAX_TOKENS=65536` 变更并纯离线增量重建镜像后，输出 13 项 PASS（`exit=0`）**，新增第 13 项 `api_key_env_injection_and_max_tokens_65536`（验证 `--api-key` 不在子进程 argv、key 经 `OPENAI_API_KEY` 到达子进程、响应已脱敏、未设 `OH_MAX_TOKENS` 时默认 `65536` 写入 `settings.json` 与子进程环境）：
  - `verify_skill.py` sha256 与 `VERSION` 一致；
  - 真实 `oh --dry-run -p probe` 启动自检：`/healthz` 返回 `status=ok, model_configured=true, skill_loaded=true, dry_run_ok=true, readiness=ready`；
  - 模型未配置：`/healthz` `model_configured=false` 且接口返回 `503 model_not_configured`；
  - 非 0 退出、`rc=0` 空文本、非 JSON 输出均映射 `502 oh_failed`，不透传 stderr、不泄露凭据；
  - 超时（2s）返回 `504 timeout` 并整组击杀子进程（含孙进程 `sleep 300` 0 残留）；
  - 信号量并发上限 `max_active=2`；`/cancel` 主动取消杀子进程；客户端断开自动杀子进程；参数错误 `422`；响应无明文凭据。
- **运行中 Sidecar 线上真实 `oh` 实测（非 mock）**：`docker-compose.yml` diff 仍仅为新增 `openharness` 服务（+18 行、0 删除，`ports=None`），容器 env `OH_MAX_TOKENS=65536`、`settings.json` `max_tokens=65536`。后端容器请求 `http://openharness:8002/healthz` 返回 200（`dry_run_ok=true, readiness=ready`）；真实 `POST /storyboard-rewrite` 调用返回 **200**（4 片段，`elapsed_ms=59110`，约 59.1s），运行中宿主机 `ps` 快照显示 `oh` 进程 **argv 不含 `--api-key`、不含 `sk-` 明文**（证据 `tmp_verify/sidecar_contract_after_env.log`、`oh_argv_ps_snapshot.log`、`live_oh_envkey_result.log`）。
- compose 服务运行核验：`docker compose config --services` 含 `openharness` 且既有 4 个服务不变；`docker port video-claw-openharness` 输出为空（无宿主机端口映射）；后端容器内访问 `http://openharness:8002/healthz` 返回 `skill_loaded: true`。收尾后再次运行 `verify_skill.py` 与 `/healthz` 均通过。

---

## 4. 真实端到端验收记录（任务 8.1 / 8.2）

### 4.0 环境限制与证据口径声明（必须阅读）

- 当前测试宿主机**无法连通任何外部 GPU 图像/视频推理服务**（实测 `http://192.168.1.10:8091/v1/models`、`http://192.168.1.10:30010/v1/models`、`http://53.192.56.195:30050`、`30051`、`53.192.29.2:30052`、`30053` 全部 `000` 连接失败）。
- LLM 网关可用：阿里云 MaaS `deepseek-v4.1-flash-1017`（供 Sidecar `oh -p` 真实智能体调用）与 DeepSeek 官方 `deepseek-flash`（供剧本导入元信息/场景提取与原生对照，实测 1.59s 正常返回）。
- 因此第 8 组的真实口径如下：
  - **真实运行的部分**：剧本阶段跳过清洗分支、角色上传参考图、真实 Sidecar 容器内 `oh -p` 全量智能体分镜与六段改写、弱校验与真实修正重试、双产物真实原子提交 DB、原生 `PromptRewriteAgent` 零改写模型调用完成、视频阶段真实 `VideoDirectorAgent` HTTP 提交/轮询/下载/MinIO 不可变发布、后期阶段真实 `VideoEditorAgent` ffmpeg 拼接、前端真实构建产物与浏览器界面。
  - **使用本地协议兼容替身与降级路径的部分**：
    - 视频生成因外部 GPU 不可达，使用内网临时 mock 视频服务（`vc-mock-video`，验收后已删除容器及配置中的 `mock-video-ref` 模型与 provider）提供 SGLang 兼容 `/v1/videos` HTTP 接口，MP4 由容器内 ffmpeg 真实编码生成。**这不是真实扩散模型视频推理**（已在对应证据处标明）。
    - 角色阶段采用规格允许的「**用户上传参考图**」方式（上传真实 PNG），未跑通「AI 生成图片」端到端（T2I 服务不可达；角色 Agent 代码本变更未改动）。「角色生成」端到端标为**环境受限未实跑**。
    - 灵感生成链路：创建时固化 `native` 已接口实测（会话 `1798013074844`），关闭开关后的上传原生链路已接口实测；灵感生成未继续跑完整条原生视频链（与 openharness 隔离、原生逻辑未改动，由全量原生单测回归保护）。
- 主验收会话：`1798013074700`（最终 DB 状态 `script_generation / character_design / storyboard / prompt_rewrite / video_generation / post_production` 全部为 `completed`）。

### 4.1 任务 8.1 端到端主链路证据

| 环节 | 实测结果 | 证据 |
| --- | --- | --- |
| 上传剧本 + 模式固化 | `POST /api/project/start` 用户传 `first_frame`，响应 `params.storyboard_rewrite_mode="openharness"`、`params.video_generation_mode="reference"` | 会话 `1798013074700` |
| 剧本免清洗 | `meta.import_summary={"mode":"openharness","cleaning_skipped":true}`；`meta.original_text` 保留 AI 提示词与制作说明；人物为 `['姣姣','陈默']`（误抽的「制作说明」已剔除）；场景 `['霓虹街道','便利店']` | 耗时 32.1s；产物落 DB |
| 角色（上传参考图） | 2 个人物 + 2 个场景全部上传 PNG 并选中，`character_design=completed` | `upload_image` 接口真实上传 |
| 智能分镜单次全量与原子提交 | 真实 Sidecar `oh -p` 输出分镜与全部六段提示词；首次运行产出 3 片段与 8 条忽略清单，`prompt_rewrite` 同事务落库且全部 `status=done`、`input_mode=Ref2VA`、`prompt_rewrite` 阶段直接 `completed`；首次运行期间发生 1 次真实弱校验修正重试后通过（两次 Sidecar 200） | 耗时 136.8s（首次 3 片段）；后端 DB 状态核验 |
| 改写阶段零模型调用完成 | 执行原生 `prompt_rewrite`：Sidecar `POST /storyboard-rewrite` 调用增量 **0**，返回「所有分镜均已有改写结果，无需重复调用模型」，随后 `/continue` 确认后为 `completed` | 耗时 15.0s |
| 提示词编辑能力 | 原生 `PromptRewriteAgent` 与改写编辑路径保留（手动编辑分镜后提示词正确置 pending，可重新生成；提示词页面提供编辑入口） | 单测 `assess_prompt_rewrite` 与 E2E 手改验证 |
| 视频生成 → 后期成片 | `video_generation=completed`（4 片段全 `selected`，真实 HTTP 提交/轮询/下载 MP4 与 MinIO 发布），`post_production=completed`（1 个成片，ffmpeg 实际拼接生成，含「下载本集」链接） | 视频 15.8s、成片 15.4s；截图 `tmp_verify/oh_e2e_video_generation.png`、`tmp_verify/oh_e2e_post_production.png`（播放器画面为 ffmpeg 测试源） |

前端截图证据（7.1 / 7.2 / 8.1 分开对应，不混用一张图证明多项）：
- `tmp_verify/oh_ui_7_2_before_create.png`：7.2 创建前首页上传模式「按原文保真解析，不重新生成」+ 紫色「分镜与提示词由智能体按剧本内容重新规划」。
- `tmp_verify/oh_ui_7_2_after_create_banner.png`：7.2 创建后分镜页顶部紫色「分镜与提示词由智能体按剧本内容重新规划」。
- `tmp_verify/oh_ui_7_1_ignored_list.png`：7.1「忽略清单（智能体跳过非镜头内容 8 条） 只读」折叠展开，含原文与原因、无编辑控件。
- `tmp_verify/oh_e2e_prompt_rewrite.png`：8.1 改写阶段 4/4 已完成、六段式提示词（`subject_definitions` 等）与「参考图模式」标签。
- `tmp_verify/oh_e2e_video_generation.png`：8.1 视频阶段 4 个片段卡片与播放器。
- `tmp_verify/oh_e2e_post_production.png`：8.1 后期剪辑 1/1 完成、4 分镜总计 36s 与视频播放器。
- `tmp_verify/oh_e2e_storyboard_final.png`：8.2 分镜重做后分镜页 `completed`（4 片段/6 镜头/36s），无提示词待重新确认/过期集横幅。
- 注：截图顶部全局黄色条「暂无就绪的视频生成模型，请稍后刷新重试」为既有前端读取外部视频池健康状态的提示（外部 GPU 池不可达），非本链路报错；各阶段实际均 `completed`。

### 4.2 任务 8.2 异常与重做路径逐项证据（均在会话 `1798013074700` 或独立会话上真实接口执行）

| 场景 | 实测结果 | 证据摘要 |
| --- | --- | --- |
| 取消 | 独立会话 `1798014683219` 分镜 `oh -p` 子进程运行期间调用 `POST /api/project/{sid}/stop`（200）：11.79s 内 SSE 结束，`storyboard` 状态 `stopped`，Sidecar 残留 `oh` 子进程 **0**，未写入任何 openharness 半成品分镜 | `tmp_verify/e2e_out/cancel_test_result.json` |
| 超时 | `openharness.timeout` 临时调为 10s 后 `force_regenerate` 分镜：15.0s 内以 `error` 收口；前后旧 `storyboard` 与 `prompt_rewrite` 产物**逐字节相等**（未写入半成品，未污染旧快照） | `tmp_verify/e2e_phase2b.log` |
| 失败重试（用户重试阶段） | 恢复 `timeout=600` 后重试分镜阶段成功，`storyboard` 与 `prompt_rewrite` 均 `completed`（97.3s）；此外真实运行中多次由弱校验触发整任务修正重试（如 `content_missing_source`）成功（有后端 `[OpenHarnessStoryboard] ... retrying whole task` 日志） | 后端容器日志与 `e2e_phase2b.log` |
| 分镜重做（双产物刷新并清除标记） | `force_regenerate` 重做分镜（耗时 158.1s）：双产物全量刷新、手改标记被覆盖清除，`prompt_rewrite` 为 `completed` 且 `status` 非 `reconfirm`、`stage_progress` 中 `stale_episodes/stale_reason/stale_at` 三键均不存在；显式重跑第 1 集（`regenerate_episodes:[1]`，137.0s）同样刷新双产物并清除三键，浏览器核对无过期横幅 | `oh_e2e_storyboard_final.png` + `e2e_phase2b.log` |
| 手动编辑分镜（提示词置待重新生成） | `modified_storyboard` 介入：Sidecar `POST /storyboard-rewrite` 增量 **0**，手改内容落库，3 条相关提示词条目全部置 `pending`，`prompt_rewrite` 阶段 `waiting` | `e2e_phase2b.log` |
| 关闭开关后的原生上传链路 | `PUT /api/config` 关闭 `openharness.enabled` 后新建上传会话：`storyboard_rewrite_mode="native"`，执行剧本阶段走原生 `script_cleaning`（`import_summary` 含 `removed_lines=2` 等清洗统计、无 `cleaning_skipped:true`）；既有已固化会话 `meta.storyboard_rewrite_mode` 仍为 `openharness`；测试后已恢复开关开启 | `e2e_phase2b.log`；当前测试环境 `openharness.enabled=true` |

---

## 5. 规格逐条核对矩阵（摘要）

| 规格 / 要求 | 实现落点 | 验证证据 |
| --- | --- | --- |
| 上传会话模式必须由开关固化（`meta.storyboard_rewrite_mode`、生命周期内不切换） | `workflow.py::start_project`、`SESSION_META_KEYS` | `test_openharness_config_mode.py` + E2E 创建与开关切换实测 |
| openharness 视频模式固定 `reference`（含非参考选择被覆盖、前置校验按 reference 跑） | `start_project` 在前置校验前固定 `effective_mode` | 5 组参数化 pytest + E2E 用户传 `first_frame` 实测固定 `reference` |
| 分镜输入取自 `meta.original_text`（与定位校验同源） | `OpenHarnessStoryboardAgent.process` 读 `meta.original_text` | `test_agent_*` 与 POC 原文含 BOM/CRLF 归一验证 |
| 分镜与提示词单次调用一次性产出 | 单次 `oh -p`（Sidecar wrapper 单次子进程） | E2E 单次全量产出多段分镜与提示词；非逐段调用 |
| 弱校验不过整任务修正重试至多 2 次，耗尽失败不写产物；超限前置报错不静默截断 | `MAX_CORRECTION_RETRIES = 2`、超限消息含「精简至上限以内，或拆分为多个独立项目/会话（各项目独立成片，不会自动合并）」 | `test_agent_retry_exhaustion` / `test_agent_retries_only_violations...` + 线上 `content_missing_source` 真实重试成功日志 |
| `oh -p` 契约：非交互、读取 `type=result` 行并提取 `text` 中完整任务 JSON、rc 非 0 / text 空 / 无法提取完整 JSON（含截断 `rc=0`）判失败、收紧轮数、不跳过技能发现、超时被杀进程组、凭据优先经子进程 env 逐次注入且不进 argv/日志/响应 | Sidecar `app.py` | POC 1.3/1.5 实测 rc=0 空文本/截断截获 + Sidecar 13 契约检查（含 env 凭据不进 argv）+ 线上真实 `oh` 运行 `ps` 快照验证；源码核实 0.1.9 CLI 权限参数不生效并用 `settings.json denied_tools` 落地只读护栏（有实测拦截证据） |
| 运行时健康自检与模型未配置可读失败 | wrapper `lifespan` dry-run probe + `/healthz` + 503 | `/healthz` `skill_loaded:true`、契约测试 `model_not_configured` 503 |
| 弱校验清单全部 11 项（不套用原生覆盖强校验） | `core/openharness_validator.py` | 逐项正反单测 + POC 5 例 + 16 段边界样本实测 |
| `<Picture N>` 与视频实际入参顺序一致并套用 4 张上限 | `expected_segment_picture_paths` 复用 `reference_assets_for_segment` 与 `MAX_VIDEO_REFERENCE_IMAGES` | 超 4 图样本 2/2 通过、`video_ref_mm=0`、单测 `pic_out_of_range` |
| 素材描述在后端按会话生成、只含已选中图片、会话级缓存复用、输入/输出编号分离 | `_build_asset_manifest` 复用 `_grounding_describe` 与 `grounding_cache` | 单测断言未选中不进入清单、二次调用 VLM 增量=0 |
| 双产物同次提交与状态同步、重做清标记保留参考/视频标记、提交失败全不落 | `orchestrator.py::_finish_stage` 白名单合并 | 真实 DB 提交/清缓存重读单测 + 提交异常回滚单测 + E2E 重做实测 |
| 条目字段与指纹与原生改写同源、原生改写不重复调用模型 | `_make_item` + `current_fingerprint`（参数同源 `_input_fingerprint_parts`） | 单测断言与 `_input_fingerprint_parts` 相等、原生 `PromptRewriteAgent` 运行 `forbid_rewrite` 0 调用完成；E2E Sidecar 增量 0 |
| 保持原文时序并允许重规划、非镜头内容不生成镜头并登记忽略清单 | Skill 硬约束 + `meta.source` + 忽略清单前端只读展示 | POC 对比多余镜头 21.7%→0% + 7.1 浏览器截图 |
| 配置开关六触点完整 | `config.py` | 归一化/env 覆盖/保存剥离/运行时刷新单测全过 |
| 分镜重做与手动编辑不同路径、提示词阶段重做用原生实现 | `OpenHarnessStoryboardAgent` `modified_storyboard` 分支、引擎工厂只分叉 STORYBOARD | 单测 + E2E 手改/重做实测；`PROMPT_REWRITE` 工厂始终为原生 `PromptRewriteAgent` |
| MODIFIED 各原生能力限定为原生模式 | 规格 delta 保留主文本与全部 Scenario（含新增 openharness Scenario），实现均按 `storyboard_rewrite_mode` 分支隔离 | 原生导入/分镜/改写/引擎全量回归无新增失败 |

---

## 6. 实施过程中发现并已处理的问题（含超出原方案文字的新事实）

1. **OpenHarness 0.1.9 CLI 参数失效**（关键 POC 事实）：`--allowed-tools` / `--disallowed-tools` / `--settings` 在 `cli.py` 声明但未传入 `run_print_mode`，`-p` 审批回调恒 True。已通过 `OPENHARNESS_CONFIG_DIR/settings.json` 的 `permission.denied_tools` 实现真实只读拦截（`bash`/`write_file` 实测 denied 且 0 文件写入），并在 SKILL/提示词给 references 绝对路径解决并行读取失败。
2. **单次输出 token 预算边界与闸门上调**：POC 阶段 2708 字在 16k/32k `max_tokens` 下 3/3 截断，故校准了保守默认 `max_script_chars=1500`、`max_tokens=32768`。2026-12-23 应用户提问补测 `OPENHARNESS_MAX_TOKENS=65536`（`stream-json` 未出现 provider `max_tokens` 拒绝/钳制事件）：2708 字 24 段 169.5s 完整产出；4668 字 42 段 232.8s 完整产出；4667 字 42 段（114,380 字符紧凑 JSON）288.5s 完整产出，且在后端测试容器经正式 `validate_openharness_output` **0 违规、0 软提示**一次通过（`tmp_verify/openharness_poc/out/gate_4800_weak.json`）。经用户确认，默认改为 **`max_script_chars=5000` + Sidecar `max_tokens=65536`**（`0` 仍可手动设不限），并保留 5000 硬闸门防止超长剧本在单次全量输出物理装不下时白跑多次超时/重试。
3. **既有引擎 `force_regenerate` 收尾围栏缺陷（影响本变更重做验收）**：`_finish_stage.execution_states` 原先对所有有 `execution_id` 的下游阶段无条件下发 `finish(interrupted)`，而 `commits.py::finish_execution` 对非 `running`（如已 `completed`）记录抛 `CommitStale`，导致分镜重做在已有下游完成执行记录时整批原子提交被回滚丢弃（E2E 实测复现：`late finish ignored`、阶段停在 `running`）。已在 `core/orchestrator.py` 加最小守卫（仅 `previous.get("status") == "running"` 才下发 `finish/interrupted`）并新增回归测试，修复后 E2E `force_regenerate` 重做与显式重跑集全部通过，全量回归无新增失败。
4. **`VERSION` 清单过期**：`d2ece4a` 改了 `base-en.txt`/`ref-en.txt` 未更新 `VERSION`；已更新 `VERSION` 中两项 sha256 并注释历史初始哈希，使 Skill 同步严格按 `VERSION` 校验通过（未改两份 `.txt` 正文）。
5. **测试隔离修复**：本变更新增测试 `Config._update_config_locked` 调用后未恢复 `Config` 全量类属性，首轮全量污染了后续 MinIO/dsn 断言；已通过 fixture 快照恢复修复并在后续全量中证实清零。
6. **凭据 env 注入与超时计时核实（审核第 4、8 条）**：核实 `openharness-ai 0.1.9` 支持 `OPENAI_API_KEY`/`OPENHARNESS_OPENAI_API_KEY`（openai 格式）与 `ANTHROPIC_API_KEY`（anthropic 格式）环境变量鉴权（不传 `--api-key` 时 dry-run `auth_status=configured` 且真实 `oh -p` 调用成功）。wrapper 已改为子进程 `env` 注入（未知格式才回退 `--api-key`），消除命令行参数泄露面。审核第 4 条「排队等待计入 `timeout_s` 可能触发 504」经源码核实**不成立**（`asyncio.wait(timeout=timeout_s)` 在 `_SEMAPHORE` 块内第 313 行，排队不计入超时）；本次仅将 `started` 移入拿锁后使 `elapsed_ms` 精确衡量实际执行耗时。另查明 `OPENHARNESS_CONFIG_DIR` 下会写 `data/session-memory/`（容器内默认路径可写，正常；外部只读挂载该目录时需注意）。
7. **外部审核其余条目收口台账**：第 1 条（8.1 行内已并列实跑/受限口径）、第 2 条（`--strict` 已归零）、第 3 条（超限文案改为多独立项目/会话不自动合并 + 前端字数提示）、第 5 条（解析规格措辞已同步）、第 6 条（`design.md` Open Questions 已回填已决策）均已落地；第 7 条弱校验权衡见 §7 登记。
8. **测试过程中误用 `PUT /api/config` 导致配置重置及恢复说明（如实记录）**：测试环境更新 `max_script_chars` 时误将请求体写为 `{"openharness": ...}`（正确结构为 `{"values": ...}`），因 `Config.update_config` 先与 `DEFAULT_CONFIG` 合并再整文件覆盖，导致 `data/config/config.yaml` 被写为纯默认配置（`openharness.enabled=false`、模型与自定义供应商被置空）。随后已通过宿主机直接写入完整 YAML 并重启后端恢复：凭据取自 `.env` 的 `OH_API_KEY`/`OH_BASE_URL`（与原 `local_llm` 备份 key 逐一比对一致），`api_providers` 本地服务地址与视频池自定义模型取自 `data/config/1127/config.yaml`，默认 `llm/vlm` 取今日所有会话 meta 使用的 `deepseek-flash`（自定义模型指向持久自定义供应商 `local_llm` → 上游已验证可用的 `deepseek-v4.1-flash-1017`），`admin_logins` 等仍由容器既有 `VC_*` 环境变量提供。恢复后已验证重启零自定义模型忽略警告、`Config.OPENHARNESS_ENABLED=true`、`Config.OPENHARNESS_MAX_SCRIPT_CHARS=5000`，并经后端解析链路对 `deepseek-flash` 发真实 LLM 请求返回 **200**。`data/config/video_profiles.yaml` 未受影响。被覆盖的默认文件留档于 `tmp_verify/backups/config_yaml_wiped_20261223.yaml`。

## 7. 未处理的必修项与遗留说明

- **未处理的实施必修项：0**（规格实施行为均已实现并有测试或实测证据；受限环境未实跑项已在 §4.0 与 `tasks.md` 8.1 行内明确标注，不作完成夸大）。
- **格式校验警告：0**（非 strict 与 `--strict` 均退出码 0、零 WARNING）。
- **弱校验已知设计权衡登记（审核第 7 条，非缺陷）**：
  1. `location`/`cursor` 在 `source_not_found` 或 `source_order` 时不推进游标：这两类违规本身已产生硬违规并使本次输出判失败，不推进只会连带多标后续片段，**不会放过任何违规**，仅影响重试反馈列表的长度分布；
  2. 忽略清单文本短于 6 字时仅做全等比对、≥6 字才做子串包含比对：为避免常见短词误伤正文片段而设的防误报阈值；
  3. 模型漏报 `segments[].total_duration` 时不判违规、由后端按镜头时长之和回填：这是设计 5.4 明确规定的后端职责（回填后再做 5–15s 总时长硬校验），非实现偏差。
- **运维注意（部署与调参时须知）**：
  - 后端 `OPENHARNESS_MAX_CONCURRENCY`（后端限流信号量）与 Sidecar `OH_MAX_CONCURRENCY`（子进程并发上限，默认均 2）是两套独立配置，调大时需两处同步调整；并发数本身不影响单次超时（`timeout_s` 只在拿到 Sidecar 执行信号量后计时）。
  - `max_script_chars` 与 `OH_MAX_TOKENS` 配套关系：5000 字闸门在 `OH_MAX_TOKENS=65536` 下已实测 42 段规模通过；若调低 `OH_MAX_TOKENS` 应同步调低 `max_script_chars`，否则长剧本可能在输出预算耗尽后截断判失败。若脚本节奏极快使 5000 字产出 >55 段，单次输出 token 数可能逼近 65536 预算边缘，此时弱校验/截断会走失败路径；`max_script_chars=0`（不设限）仅建议在确认所用模型支持更大输出预算时手动开启。
  - `PUT /api/config` 是**全量覆盖语义**且请求体为 `{"values": 完整配置对象}`：传部分字段会把其余段重置为默认值；运维脚本改单字段时建议改 YAML 后重启，或先读文件态完整配置再整体提交（不要直接回传经 `'***'` 脱敏的 GET 响应）。
  - 凭据 env 注入消除了 `ps`/`cmdline` 明文，但按 Linux 机制同容器 root 仍可读 `/proc/<pid>/environ`；内网单租户 Sidecar 下可接受。
- **环境受限未实跑项**：
  - 真实扩散模型视频推理（外部 GPU 视频服务不可达，本组用本地协议 mock 验证全链路代码与成片拼接）；
  - 角色「AI 生成」端到端（T2I 服务不可达，本组用规格允许的「上传」路径验证；角色 Agent 未改动）；
  - 灵感生成全链到成片（仅实测创建固化 `native` 与原生单测回归）。
- 当前本地测试环境状态：Sidecar 容器 `video-claw-openharness` 运行中且健康（`OH_MAX_TOKENS=65536`）；`openharness.enabled=true`、`max_script_chars=5000`（测试环境开启；代码 `DEFAULT_CONFIG` 默认 `enabled=false` 不变）。临时 mock 视频容器与测试自定义模型已清理；探针临时容器均已删除。

## 8. 审核结论

实施与验收证据支持 **27/27 任务完成**；任务 8.3 审核记录已交付且无未处理的实施必修项。经用户确认的审核收口（默认 `max_script_chars=5000` + `OH_MAX_TOKENS=65536`、超限独立项目文案与前端字数提示、Sidecar 凭据 env 注入、`--strict` 精炼归零与规格/design 同步）均已实测通过：后端全量 `1734 passed, 3 failed`（无新增失败）、Sidecar 契约 13/13 PASS、线上真实 `oh` env 凭据调用 200 且 argv 无密钥、前端构建/100 单测/截图通过，OpenSpec 非 strict 与 `--strict` 均退出码 0。环境受限未实跑项已在 §4.0、§7 与 `tasks.md` 8.1 明确声明。Git 提交与 `openspec archive` 按项目规范留待用户确认后执行。

---

## 后补加固与迁移部署口径（2026-12-24，OpenSpec 归档后的运维跟进）

本小节为归档后的运行加固记录，未走新的 OpenSpec 变更；相关代码改动以工作区最新版本为准。

### 1. 迁移与日常更新统一口径（以此为准）

- **首次部署/同步到迁移服务器**：
  1. 同步宿主机目录（均为只读挂载源，缺一不可）：`openharness-sidecar/`、`video-claw/video-claw/backend/prompts/`、`skills/videoclaw-ref2va-storyboard/`；
  2. 准备依赖镜像 `video-claw-openharness:latest`（仅提供 Python 与依赖环境）：首次可在具备本地 `design-agent-platform:latest` 基础镜像的机器上离线构建一次（`docker build --pull=false --network=none -f Dockerfile.openharness -t video-claw-openharness:latest .`），或在本机 `docker save` 后传至迁移机 `docker load`；
  3. 配置迁移机 `.env`（`OH_MODEL`/`OH_BASE_URL`/`OH_API_KEY`/`OH_API_FORMAT`，建议 `OH_MAX_TOKENS=65536`）并确认后端 `openharness` 配置（`enabled` 按需、`max_script_chars=5000`）；
  4. 执行 **`docker compose up -d openharness`**：因为首次引入了 volume 挂载与 `entrypoint` 覆盖，`restart` 不会加载新挂载与启动命令，必须用 `up -d`。此前回复中「每次迁移/改代码都离线重建 Sidecar 镜像」的说法作废。
- **日常改代码 / 提示词 / Skill（免重建）**：Sidecar 的 wrapper 代码（`/opt/oh-wrapper-src`）、提示词模板（`/opt/sidecar-prompts/...`）与 Skill 均按目录从宿主机只读挂载进容器，修改宿主机文件后执行 **`docker compose restart openharness`** 即生效，无需 `docker build`。
- **日志落盘**：Sidecar 运行日志与每次 `oh -p` 的 stdout/stderr/meta（解析失败另存 `result_text.txt`）落在宿主机 `data/logs/openharness/`，随 `data/` 一起迁移，均已对 `OH_API_KEY` 脱敏。

### 2. 加固项与实测结论

- **模板自检门禁（加固）**：`lifespan` 校验系统提示词与任务模板文件均存在且非空；缺失时写入启动 `ERROR` 日志、`/healthz` 返回 `status="degraded"` 且 `prompts_ok=false`（HTTP 仍为 200 以兼容健康探测），`POST /storyboard-rewrite` 返回 503（`model_not_configured`，后端 Client 可直接识别）。
- **解析容错增强**：`strict=False` 容忍字符串内真实换行；支持 `result`/`data` 字典或单元素数组包装解包；`_has_task_keys` 支持 `list` 递归避免 skip 优化漏掉数组内任务对象；支持「前导文字 + 半截 JSON」的疑似 token 截断识别与明确文案。
- **复测证据**（均为既有镜像/挂载实测）：契约测试 **18/18 PASS**（含模板缺失 degraded/503、数组包装解析用例）；后端 Docker 测试容器内 4 个 openharness 测试文件 **41 passed**；运行态真实 `oh` 成功 200、超时 504、宿主机落盘齐全、API Key 零泄露、Sidecar 残留 `oh` 进程 0；挂载代码免构建 restart 热更新实测生效。

### 3. 已知边界与未完成定因项（登记即可，非阻塞）

- `_unclosed_json_state` 对字符串内未转义双引号可能误判引号状态，只影响「疑似截断」的提示文案分类，不影响拒绝残缺 JSON 的判定。
- 镜像内 `/opt/oh-wrapper` 仍保留一份构建时旧副本，运行态 `entrypoint` 只使用挂载目录 `/opt/oh-wrapper-src`，不读取旧副本；镜像依赖层与宿主代码需保持版本配套。
- 迁移服务器曾出现的 `text_len=40080, candidate_mode=''` 502 尚未在迁移机复测取证。按上述「up -d」部署后复跑一次：若仍 502，取回 `data/logs/openharness/oh-<request_id>.result_text.txt` 与 `.meta.json` 定因；若需改 Skill/提示词或调整 token 预算，属于行为变更，须先由用户拍板。

