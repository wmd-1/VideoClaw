# 迁移服务器测试问题调查记录（Q1–Q6）

- 日期：2026-12-09
- 代码基线：`main`（HEAD `9683ee5`，工作树干净）
- 状态：**仅调查，未修改任何代码**
- 说明：本文区分“已确认（代码可证）/ 高概率假设 / 待补证据”，避免把推测当成结论。

> **2026-12-10 实施后注**：本文为调查快照。`tmp_verify/test_q3_probe.py` 已删除，
> 由 `backend/tests/test_video_dispatch_service.py` 的正式用例替代；diagnostics 已改为
> attempt 级 `error_detail`；`handleResumeProject` 的 waitingStage 跳转已修复。
> 当前实施与验证状态以 [设计文档第十一节](../designs/迁移服务器测试问题修复方案-2026-12-09.md) 为准。

## 2026-12-09 四次审核修正（当前有效口径）

> 以下早期小节保留调查历史；与本节冲突时以本节为准。

- `sessions.status` 是**当前阶段状态**（`core/orchestrator.py:1185`），不是会话生命周期；Q1 不能用它证明“从未 stopped”；Q5 的 `completed/current_stage=storyboard` 是“分镜完成待确认”，不是不一致。
- Q1 时间线：attempt 开始 `12-08 17:35:20`，槽隔离 `18:13:33`；diagnostics 采样约 `12-09 14:31:14`；`sessions.updated_at=14:47:38` 晚于采样，不能用它描述整夜。
- **Q1 已定性为 `wait()` 超时**：video 阶段 `stage_progress.updated_at=1796737515.7006888`（21:45:15.7），attempt 开始 `1796722520.982`（17:35:20.98），差值 **14994.7s**，等待上限 **15000s**，只差 5.3s；进度无“已停止”、作业无 cancel。`stop_session` 不取消仍是代码缺口，但不是本现场根因。
- 隔离槽**无自动释放路径**：`may_release_slot` 仅 success 或 failure+drain_confirmed；生产 transport 的 `drain_confirmed` 恒为 False；隔离槽仍被轮询（`has_pending_work`）。模型日志已确认整夜是 **GET status poll**，不是生成。
- `cancel()` 只对远端 success 返回 True；对运行中作业只代表“取消请求已发”，不代表排空；方案需区分这两件事。
- Q3 `CapacitySnapshot.free_for()` 不扣已占实例（`core/video_dispatch.py:47`）；公平分母必须按实际空闲实例数。
- Q5：本机 Qwen 超时在**角色设计**阶段，不是改写；改写失败未复现，不能据此闭环。推进视频的代码机制是：分镜完成写入占位片段（`orchestrator.py:2505`）→ 有未选中片段时 video 阶段置 waiting（`:2615`）→ 前端把下游 waiting 显示为“后续阶段已推进”（`WorkflowPanel.tsx:2616`）。前端阶段列表来自 `/api/stages` 运行时开关（`api/routers/stages.py:30`），没有“前端构建期 H3 开关”线索。
- 重试：代码没有自动重试，只有手动“重新生成”（`VideoStage.tsx:882`）；7 次重试的触发人和时间未闭环，“片段 01/08/11/13/14”也与用户说的“片段 2”对不上。去重只拦同片段**重复在途**，不能因已有成功版本拒绝重新生成。
- Q4：池提示每 30 秒或 focus 刷新，且与其它操作提示共用 `dispatchNotice`；进入视频阶段应强制刷新一次。
- diagnostics 的 `error_detail` 取的是 job.error_json，不是 attempt.error_json；`poll_unknown` 原因不会显示（`db/repositories/video_dispatch.py:474`）。
- 探针文件 `tmp_verify/test_q3_probe.py` 存在于本工作区（15KB，17:59），但未纳入正式测试；需固化为 Docker 环境用例（2026-12-10 已删除并由 `tests/test_video_dispatch_service.py` 正式用例替代）。

### 用户决策（2026-12-09）

- 隔离槽：success 自动释放；failure/404 由管理员确认“已排空”后走 release；不做超时自动释放。
- 重试去重：只拦同 session/segment 的重复在途作业；已有成功版本允许重新生成。
- 迁移配置：`max_running_jobs=3` 与“确认 SGLang `.status` 后释放 `pika-02`”可先做；
  `queue_timeout_seconds=21600` 需与“隔离立即 needs_review + wait_timeout 解耦”同批上线，
  否则干等从 4h10m 变 9h10m。不重启后端，用 reload 接口。
- Q5 改写失败证据仍需迁移机接口返回；取不到则停下汇报。

## 总览

| 编号 | 现象摘要 | 当前判断 | 优先级 |
|---|---|---|---|
| Q1 | 会话停止后远端作业继续跑整夜，MinIO 反复新建“片段2” | `94751f…`（xuew_4）是 unknown/poll_unknown 孤儿。**已定性为 `wait()` 超时**：video 完成时间与 attempt 开始相差 14994.7s，上限 15000s；无停止/取消记录。模型日志确认整夜是 **GET status poll**，不是生成。会话最终跑完全部阶段；隔离槽无自动释放；重复文件夹是手动重生成，归因未闭环 | P0 |
| Q2 | 停止后 DB 为 unknown，埋点仍显示 running，且未发现 Q1 的远端作业 | running=1 是 `xuew_4`/`1796711331218` 的 unknown job；`sessions.status` 是阶段状态，不能判断执行是否仍在等待；接口按 owner 汇总、不返回 source_id/execution，导致跨会话误判。需按执行/等待状态判 orphaned，而不是 sessions.status | P1 |
| Q3 | 2/3 个实例、最多 10 个用户时，A 占满槽后才轮到 B/C | 生产 `max_running_jobs=8` > 物理 3 槽时，`for` 跑满整圈把 cursor 归位，先到者持续补位；窗口=2 单独无效。需修 cursor/选择算法，max-min 必须配真 LRU；补生产配置测试 | P1 |
| Q4 | busy 显示“暂无就绪”；视频阶段无空闲实例时无提示 | 全局横幅存在，但 busy 文案错误；缺少视频阶段局部提示；queue_full/pool_draining 未单独映射 | P1 |
| Q5 | 分镜静置后未确认却推进到视频；改写空态；重启后第一次“继续生成”失败、第二次成功 | “推进视频”有两条前端路径：分镜占位片段→video waiting→downstream banner；以及 `handleResumeProject` 同会话快路径把 waitingStage(video) 设为 activeStage。后端没有自动 continue。本机和迁移机都会出现；本机 Qwen 超时在角色设计，不能解释改写失败；改写“继续生成”失败仍需迁移机接口返回/日志 | P1 |
| Q6 | 早期两次视频生成失败，之后均成功；失败任务与 Q1 是同一隔离尝试 | 94751f/6575b539 是 unknown/poll_unknown 隔离作业；但会话状态/时间线不能证明它属于“早期两次失败”；8021 另有 5 个 queue_timeout。三者需分开取证 | P0（与 Q1 合并） |

## Q1 会话停止后远端仍在运行，反复新建“片段2”

### 已知证据

用户提供的 diagnostics（两次采样，age_ms 分别为 75,353,691 与 4,117,280）：

- `attempt_id=6575b5391be44723b88c35f6e711dd8b`
- `job_id=94751f042da34fdbb92fbcfcad1b6bda`
- `remote_job_id=63e210df-f0f2-49f6-8823-2486c42cc7e1`
- `submission_state=unknown`
- `quarantine_reason=engine_drain_unconfirmed`
- `job_state=reconciling`
- `instance_id=pika-sglang-02`
- 同一远端 id 在视频模型后台整夜出现；重启后端+模型后该 id 请求变 404。
- MinIO 在会话 `1796709999637` 下每次新建文件夹，只有一个相同的“片段2”。

### 已核对代码

1. **停止会话不取消调度作业**
   - `core/orchestrator.py:2235 stop_session()` 只做：停止 cast 重解析、设置 session/run 停止事件、把 running 阶段改为 stopped。
   - 对比 `core/orchestrator.py:4429 delete_session()`：删除路径在 `:4462` 调用
     `dispatch_runtime.service.cancel_source("workflow", session_id, transport_factory=...)`。
   - 结论：**会话停止路径没有 dispatch cancel_source**。SSE 断开本身不是问题（任务会被 `track_background_task` 转入后台，`combined_cancel_check` 仍生效）；真正的缺口是阶段执行已结束/等待循环已退出，或 stop 只置停止事件而未取消 dispatch 作业。
   - 更关键：即使 `wait()` 的取消分支运行，也只调用 `self._dispatch.cancel_job(job_id)`（`core/video_generation_service.py:524`），**没有传 transport_factory**；`cancel_job()` 因此拿不到 transport，远端取消被跳过。所以只给 stop_session 加 cancel_source 还不够。

2. **unknown 状态不发送远端取消**
   - `core/video_dispatch_service.py:2583 cancel_job()`：
     - 只有 `state == "submitted" and remote_job_id` 分支会调用 `transport.cancel(...)`；
     - attempt 的 `submission_state` 只到 `prepared/submitting/submitted/unknown` 等；`running/reconciling` 是 job state，不是 attempt 状态。当前只有 `submitted` 发远端 cancel；`unknown`（以及 job 已 running/reconciling 但 attempt state 非 submitted）落到最后一个 `else`。
   - 因此 Q1 的 attempt 虽然是 unknown，但从未向模型发送 cancel；模型继续生成同一远端 id。
   - 即使补发 cancel，`CustomVideoTransport.cancel()` 在远端 404/已 success 时也只返回 False（`core/video_dispatch_transport.py`），不能把“取消请求已发”当成排空；槽位仍需隔离/人工核对。

3. **隔离尝试仍被 reconcile 轮询**
   - `core/video_dispatch_service.py:1449 _reconcile_once()` 对 `list_active_attempts()` 的每条 attempt 调用 `transport.poll()`。
   - `_quarantine_attempt()` 对已隔离 attempt 直接返回，但外层循环仍会继续 poll；已有 cancelled 宽限、heartbeat/stale 跳过与管理员释放端点，**未覆盖的是 `engine_drain_unconfirmed + unknown + remote_id` 这条自动 poll 路径**，没有针对性跳过/退避。
   - 结果：`engine_drain_unconfirmed` 槽位会一直被轮询；模型重启后每次 poll 得到 404，但本地 unknown/reconciling 继续持有。
   - 另外 `_postprocess_attempt()` 只在 job `cancel_requested` 或 failed/cancelled 时丢弃；unknown/reconciling 不在丢弃条件内。

4. **完成回执不会重复发布同一 attempt**
   - `VideoDispatchRepo.record_remote_completion()` 要求 `attempt.postprocess_state == "none"`，同一 attempt 不会因重复 poll success 重复发布。
   - 因此“每次新建文件夹”更可能来自：新 attempt/新 execution（每次重新提交后模型因某种原因复用同一 remote id），或模型侧自行输出；需要日志/SQL 才能定论。

### 当前结论

- **已确认代码缺口**：停止会话没有取消 dispatch；`wait()` 取消不传 transport_factory；unknown 状态不发送远端 cancel；隔离 attempt 仍被无限轮询。这些缺口与 Q1 现象吻合。
- **不要把“代码缺口”当成“根因已完整证明”**：MinIO 反复新建文件夹的来源、模型为何整夜跑同一 id，仍需日志/SQL 定论。

### 待补证据

```sql
-- 该会话所有 job
SELECT job_id, state, cancel_requested, batch_id, execution_id, source_id,
       created_at, updated_at, error_json
FROM video_dispatch_jobs
WHERE source_id = '1796709999637'
ORDER BY created_at;

-- 上述 job 的 attempt/后处理状态
SELECT attempt_id, job_id, submission_state, postprocess_state,
       remote_job_id, started_at, finished_at, next_retry_at, completion_json
FROM video_dispatch_attempts
WHERE job_id = '94751f042da34fdbb92fbcfcad1b6bda';

-- 是否还有别的 job 共用同一 remote id / 同一片段 id
SELECT job_id, state, execution_id, snapshot_json->>'request' AS request
FROM video_dispatch_jobs
WHERE snapshot_json->'request'->>'save_path' LIKE '%1796709999637%';
```

后端日志建议抓取：

```bash
grep -E '\[video_generation\]|dispatched session=1796709999637|63e210df|postprocess|engine_drain_unconfirmed' backend.log | tail -300
```

MinIO 侧记录每次新文件夹的路径/对象名，确认是否带新的 execution_id 或 attempt_id。

### 拟修复方向（未实施）

1. `cancel_job()`：**只要 attempt 有 `remote_job_id`，无论 submission_state 是 prepared/submitting/submitted/unknown，都尝试 `transport.cancel()`**；注意 `cancel()` 只对远端 success 返回 True，运行中作业只能标记“取消请求已发”，保持 reconciling；失败/404 不放槽。`wait()` 路径需要注入 transport_factory。
2. `stop_session()`：设置停止事件后调用 `cancel_source("workflow", session_id, transport_factory=dispatch_runtime.transport_factory)`，与删除路径一致；这是主修复，不是防御性项；同时修复 `wait()` 取消不传 transport_factory 的问题。
3. `_reconcile_once()`：对 `quarantine_reason` 非空的 attempt 改为**指数退避轮询**（保留 success 回收能力）；failure/404 的自动释放规则必须先定（当前 `may_release_slot` 只接受 drain_confirmed，生产 transport 永不提供）。
4. `_postprocess_attempt()` 已有基于 `cancel_requested` 的丢弃、发布前二次复核、CAS 与补偿删除；Q1 需要补的是 **stopped 会话/unknown 状态** 的覆盖和测试，避免重复实现。
5. 补测试：
   - unknown + remote_id + cancel_job → 调用了 transport.cancel，但运行中仍保持 reconciling；
   - stop_session → cancel_source 被调用；
   - quarantined attempt → reconcile 改为退避，不是 0.5s 一次；
   - 取消后的 postprocess 不发布。

#### 回传证据分析（2026-12-09，日志已丢失）

回传内容：`video_profiles.yaml` 的 `video_dispatch` 段、会话 1796709999637 的 MinIO 对象清单、`video_dispatch_jobs` 27 行与 attempt 前 2 行（其余因重启丢失）。

已证明：

- 配置为 `max_running_jobs: 8`、`queue_timeout_seconds: 3600`；profile 固定 `pika-h3-flex-pool`（3 实例）。Q3 的“全局上限 > 物理槽位”条件在生产成立。
- 执行 `8021bd7625294641a5504557f6ec4497` 的 17 个 job 同一时刻入队（`accepted_at=1796726897899`，deadline 晚 3600s），结果 **12 succeeded + 5 failed**，失败 `error_code` 全部是 `queue_timeout`（seg_01_01/08/11/13/14）。
- 后续执行 `d45755…(seg_01_01)`、`49ab8e…(seg_01_08)`、`528635…(seg_01_11)`、`0e6553…(seg_01_14)`、`7e3b3c…(seg_01_13)` 正好是这 5 个失败片段的重试；另有 `82531b…(seg_01_01)`、`ab3ba9…(seg_01_08)` 二次重试。每次重试都是新的 execution_id 和新的 MinIO 文件夹。
- MinIO 清单中同一 execution 内没有重复 object key；重复的“片段”是不同 execution_id 下的新对象。结合 `request_key`/`batch_id` 按执行生成，**“反复新建文件夹”更可能是失败片段重试/重新执行，而不是同一 attempt 的 postprocess 重复发布**。
- 早期 3 个成功 job（execution 2405/2623/1035）的 attempt 均为 terminal/complete，`completion_json.publication_done=true`；没有看到同一 attempt 重复发布。

不能证明（日志/行缺失）：

- Q1 的 `job_id=94751f…` / `attempt_id=6575b539…` / `remote_job_id=63e210df…` **不在**那 27 个 job 里——后来确认它属于**另一个会话** `1796711331218`（见下节），不是 1796709999637；两件事不能混为一谈。
- `running=1`（Q2）与 1796709999637 无关；它很可能是 `1796711331218` 的 unknown job（按 owner 汇总），不是停止 1796709999637 未生效。
- Q6 的“早期两次失败”不一定是模型 transient；8021 批次已有 5 个 `queue_timeout`，而 94751f 是另一个会话的 unknown attempt；两者需分开。

#### Q1 补证（2026-12-09 第二次查询）

已确认：

- `94751f…`：`source_kind=workflow`、**`source_id=1796711331218`**、`owner=54d24c7b08ff75b3`、`state=unknown`、`cancel_requested=false`。
- 会话 `1796711331218`：`owner=xuew_4`、`status=completed`、`current_stage=post_production`、`updated_at=1796798858388`。注意：`sessions.status` 是**当前阶段状态**（`orchestrator.py:1185`），不是生命周期，不能据此证明“从未 stopped”；且 `updated_at` 晚于 Q1 采样（见下）。
- 时间线：attempt 开始 `12-08 17:35:20`，槽隔离 `18:13:33`；diagnostics 采样约 `12-09 14:31:14`；`sessions.updated_at=14:47:38`，比采样晚 16 分钟。
- 会话最终 `status_json`：除 reference_generation 外全部 completed；video_generation 在 `1796737515`（12-08 21:45）完成，post_production 在 14:47 完成——会话后续跑完，未知作业是**早期执行遗留的孤儿**。
- 模型后台日志：`GET /v1/videos/63e210df-f0f2-49f6-8823-2486c42cc7e1` 返回 `200 OK`，未见 POST/generate；整夜请求是 **status poll**，不是生成。需要 response body 的 status 解释为何 attempt 仍为 unknown。
- `6575b539…`：`submission_state=unknown`、`postprocess_state=none`、`remote_job_id=63e210df…`、`instance_id=pika-sglang-02`、`started_at=1796722520982`、`error_json={"reason":"poll_unknown","detail":{"error":"自定义视频任务 … 查询不到状态"}}`。
- 槽 `pika-h3-flex-sgalng-dev-1127-02`：`active_attempt_id=6575b539…`、`quarantine_reason=engine_drain_unconfirmed`、`heartbeat_at=1796724813818`；`metadata_json.job_id=2caa9093…` 与 active attempt 的 job 不一致，属历史残留；释放/派发以 `active_attempt_id` 和 attempt 的 `job_id` 为准。

推论（四次修正）：

- `sessions.status=completed` 不能证明会话从未停止；它只是 `current_stage=post_production` 的阶段状态。且 `updated_at=14:47:38` 晚于 Q1 采样 `14:31:14`，不能描述整夜期间的情况。
- **Q1 已定性为 `wait()` 超时**：video 阶段进度 `1796737515.7006888`（21:45:15.7）与 attempt 开始 `1796722520.982`（17:35:20.98）相差 **14994.7s**；等待上限 `queue_timeout(3600)+TIMEOUT_VIDEO(10800)+600=15000s`，只差 5.3s。进度无“已停止”，`cancel_requested=false`；没有 stop 记录。此前用 `sessions.status=completed` 推断“可能未停止”不成立。
- `stop_session` 不调 `cancel_source` 仍是代码缺口（其他停止场景会中招），但不是本次 wait 超时的根因；不能据此说“用户没停过”。
- 隔离槽**无自动释放路径**：`may_release_slot` 仅 success 或 failure+drain_confirmed；生产 transport 的 `drain_confirmed` 恒为 False；隔离槽仍被轮询。模型日志已确认整夜是 **GET status poll**，不是生成。
- `cancel()` 只对远端 success 返回 True；对运行中作业只代表“取消请求已发”。方案必须区分“取消请求”与“排空确认”，不能承诺 running 作业会被 cancel 停掉。
- `1796709999637` 的重复文件夹：代码没有自动重试，只有手动“重新生成”；7 次重试的触发人和时间未闭环，片段 01/08/11/13/14 与“片段2”对不上。
- Q2 的 `running=1` 是 `xuew_4`/`1796711331218` 的 unknown job；判断 orphaned 应看**执行是否仍在等待**，不能用 `sessions.status`。
- Q6 不能把 94751f 直接归为“早期两次失败”；需要重试作业受理时间与接口返回对齐。

**Q1 已证/待证：**

| 已证 | 待证 |
|---|---|
| 94751f 属于 1796711331218/xuew_4；attempt unknown/poll_unknown；槽 engine_drain_unconfirmed 占用 pika-02；cancel_requested=false | 模型 GET 返回的 status 是什么；为何 attempt 仍 unknown（状态映射/隔离处理） |
| **wait 超时**：video 完成 21:45:15.7 距 attempt 开始 14994.7s，上限 15000s；无停止/取消记录 | `[video_generation] finished` 日志（已丢失，时间线已足够定性） |
| sessions.status 是 current_stage 的阶段状态；会话最终跑完全部阶段；模型只有 GET 200 无 POST | 未知作业来自哪次执行/哪次重试；7 次重生成的触发人/时间 |
| 隔离槽无自动释放；cancel 只对 success 返回 True | “片段2”与 01/08/11/13/14 的对应 |

**Q5 已证/待证：**

| 已证 | 待证 |
|---|---|
| 分镜占位片段→video waiting→downstream banner；`handleResumeProject` 把 waitingStage(video) 设为 activeStage；sessions.status 语义；character_design stale progress；本机 Qwen 超时在角色设计 | 改写“继续生成”失败的真实错误码/响应体；迁移机会话 id 与接口返回；占位 waiting 是否应在确认前显示 |

结论修正：

- Q3 的 queue_timeout 不是假设：单 owner、17 片段、3 槽、1h 上限已实际导致 5 个失败。**静态 cap=2 会把单 owner 可用槽从 3 降到 2，使这类批次更容易超时**；建议 cap=2 只在“有其他 owner 排队”时生效（单 owner 放宽到全部槽位），同时把 `queue_timeout_seconds` 提到 3–6h。
- Q1 的重复文件夹：代码无自动重试，只有手动“重新生成”；7 次重试的触发人和时间未闭环，片段 01/08/11/13/14 与“片段2”对不上；“失败片段重试 → 新 execution”仍是假设，不是已证。
- 去重只拦同 session/segment 的**重复在途**作业；已有成功版本不得拒绝重新生成（保留多版本）。
- Q6 不归因为 instance/模型 transient，也不强行对齐 8021 重试链；94751f 与 8021 是两件事，需重试受理时间与接口返回对齐。

## Q2 埋点 running 与真实后台不一致

### 已核对代码

`db/repositories/analytics.py:97 running_summary()`：

- `seg_running` = job.state 不在 `queued/succeeded/failed/cancelled` 的所有 job；
- `seg_done` 只统计 `state='succeeded'`；
- `total_segments` 统计该 execution/batch 下所有 job，包括 cancelled；
- HAVING 条件要求 running>0 或（succeeded>0 且 queued>0）。

因此：

- 一个停止任务如果有 2 个 job 被取消、1 个 unknown/reconciling，会显示 `total=3, completed=0, running=1`，与 Q2 的 xuew_4 观测一致；这不是“埋点没更新”，而是**统计口径**：cancelled 不计完成，unknown/reconciling 计运行。
- 远端完成回执落账时 job 状态是 `downloading`（`db/repositories/video_dispatch.py:1350`），而 `downloading` 已落在 `seg_running` 口径内（`analytics.py:118`）；`succeeded` 只在后处理完成后写入。**正常流程不存在“succeeded 且 postprocess 活跃”**，上一版调查中的该推断删除。
- Q2 的 `running=1` 与 Q1 的 `reconciling` 一致，不能据此证明“埋点漏报”；真正的缺口是：`/api/analytics/running` 不返回隔离槽/attempt 年龄/后处理待办，`scripts/analytics.sh running` 也没有调用 `/api/video/resources/diagnostics`。

### 待补证据

```sql
SELECT owner, state, COUNT(*)
FROM video_dispatch_jobs
WHERE source_id IN ('1796709999637')
GROUP BY owner, state;

SELECT a.attempt_id, a.submission_state, a.postprocess_state, a.remote_job_id,
       j.owner, j.state
FROM video_dispatch_attempts a
JOIN video_dispatch_jobs j ON j.job_id = a.job_id
WHERE a.postprocess_state IN ('download_pending','publish_pending')
   OR a.submission_state IN ('unknown','submitting')
ORDER BY a.started_at;
```

### 拟修复方向（未实施）

- 先让 `scripts/analytics.sh` 聚合 `/api/video/resources/diagnostics`（隔离槽/年龄/attempt），或在 running 接口直接返回 `quarantined/stalled/postprocess_pending`；不要新造一套与 diagnostics 重复的查询。
- 保持现有字段兼容，新增：
  - `active_attempts` / `postprocess_segments`（postprocess_state 非 complete/discarded）；
  - `quarantined_segments`（slot quarantine_reason 非空）；
  - `stalled_segments`（unknown/reconciling 且 age 超阈值）。
- `running_segments` 的定义需明确：是“占用 GPU/远端在跑”，还是“本地未终态”。建议拆成 `running_segments`（真实提交且未终态）和 `stalled_segments`（unknown/reconciling）；cancelled 不计完成，但应单列 `cancelled_segments`，避免 total 对不上。
- 与 Q1 修复联动：取消后 postprocess 必须快速收口，避免“已停止但 postprocess 仍在跑”被算成运行。

## Q3 多实例多用户时的公平性（2/3 实例，10 用户）

### 已核对代码

`core/video_dispatch_service.py:756 dispatch_once()` 已有：

- `_owner_cursor` 按 owner 轮转；
- `_next_job()` 按 owner 内的 source cursor 轮转；
- `_execution_limit()` 默认允许 `min(成员数, max_concurrency_per_execution, profile 上限, global_limit)`，示例为 2。

但当前没有任何 **per-owner 上限**。另一个决定性变量是 `global_limit` 与物理槽位不一致：

- `global_limit` 来自 `max_running_jobs`（默认 8；`data/config/video_profiles.yaml:25`、1127 快照 `:6` 也是 8），物理槽位来自资源池实例数（本场景 3）；
- 内层 `for` 的 break 条件是 `total_inflight >= runtime.global_limit`（`:815`），不是物理槽位；
- `global_limit == 物理槽位` 时（上一版探针用的 3），第 4 个 owner 前 break，cursor 停在 `[u3...]`，跨 tick 轮转；
- 生产 `global_limit=8` 时，物理槽满（3）也到不了 8，`for` 跑满 `len(owners)` 次，deque 完整旋转一圈回到 `[u0..u9]`；下一 tick 仍从 u0 开始，先到者持续补位。**这是生产行为，上一版探针没有复现它。**

补充：`max_concurrency_per_execution=2` 是 batch/execution 级，不是 owner 级；在总槽数=2 时把每用户限为 2 **不能**保证 3 个用户轮转。用户补充的真实目标是 **3 个实例、可能 10 个用户同时使用，每个用户都要轮到**，而不是 A 的全部片段完成后再轮到 E/F/G。

审核指出的三个关键点成立：

1. cap 的计算基准不能是 `runtime.global_limit`（默认 8，见 `core/video_dispatch_service.py:3070`）；实际可派发槽位来自资源池实例数与 `capacity.free_for()`，必须用**实际可派发实例数**。
2. `_next_job()` 的跳过要分两类：
   - **作业自身不可派发**：`_contract_missing`、`limit<=0/used>=limit`、`blocked_jobs`；
   - **本轮暂无空闲槽**：`capacity.free_for() <= 0`。
   C 在第一轮属于后者（A/B 已占槽）。公平统计**只能排除前者，不能排除后者**；否则 C 不计入 owner 数，cap 会退回 2，A 又能占满。
3. 新增 `owner_active` 后，`capacity.consume()` 必须同一 tick 同步更新 owner 计数；否则同一轮内同一 owner 可能被重复选中。

动态公平只约束**新派发**，不回溯已在途作业；若 B/C 在 A 已占满两槽后才发起，仍需等 A 完成一个片段，这是固有延迟。

### 实测（生产配置复测）

上一版探针用的是 `max_running=3`（等于物理槽位），它让内层 `for` 提前 break、cursor 停在半途，才会看到轮转。本轮用生产配置 `max_running_jobs=8` + 3 个物理槽复测：

场景 A：10 owner × 4 片段同时入队：

```
tick1 grants: [u0, u1, u2]
cursor after tick1: [u0, u1, ..., u9]        # 完整旋转一圈，归位
u0 completed -> next grants: [u0]            # A 补自己的第 4 个
u1 completed -> next grants: [u0]            # A 继续补
u2 completed -> next grants: [u0]
u0 completed -> next grants: [u1]            # A 清空后才轮到 B；B 同样连续补 3 次
u1 completed -> next grants: [u1]
u1 completed -> next grants: [u1]
u1 completed -> next grants: [u2]
```

场景 B：u0 先到，u1–u9 后到：

```
first solo tick grants: [u0, u0, u0]
u0 completed -> next grants: [u0]            # A 先补满
u0 completed -> next grants: [u1]            # 之后 B 连续补 3 次
u0 completed -> next grants: [u1]
u0 completed -> next grants: [u1]
u1 completed -> next grants: [u1]
u1 completed -> next grants: [u2]
```

结论（撤回上一版“审核论据不成立”）：

- 上一版结论只在 `global_limit == 物理槽位` 时成立；生产 `global_limit=8 > 3` 时，`for` 跑满一圈把 cursor 归位，**先到者持续补位直到自己的队列清空**，与用户现象一致。审核这一条正确。
- `_owner_cursor` 对完全相同的 `[u0..u9]` 初始顺序，每 tick 都从 u0 开始；新 owner 追加到队尾（`:807-809`）进一步放大先到者优势。
- 探针文件仍在 `tmp_verify/test_q3_probe.py`（未被 git 跟踪，所以 `git grep`/`git log` 找不到；跑完的 `backend/tests/test_q3_probe.py` 副本已删除）。场景已可复现，Q3 代码落地时应固化为正式测试（2026-12-10 已完成）。

### 方案对比（生产配置实测）

| 方案 | 10 owner 同时入队的实际顺序 | 单 owner 独占 |
|---|---|---|
| 现状 | u0,u1,u2 → u0×3 → u1×3 → u2×3…；u3–u9 在首批 owner 清空前零派发 | 用满 3 槽 |
| dispatch 窗口=2 | u0,u1,u2 → u0,u0,u1,u0,u1,u1,u2,u2…；A/B 交替补位，u3–u9 仍饿死 | 只用 2 槽 |
| max-min（cursor 当 tie-break） | u0/u1/u2 轮番补位（cursor 每 tick 归位），u3–u9 零派发 | 用满 3 槽 |
| max-min + 真 LRU（显式 last_granted） | u0,u1,u2 → u3,u4,…,u9,u0；10 个 owner 完整轮转 | 用满 3 槽 |

- **窗口=2 单独不能解决生产公平性**：cursor 每 tick 归位，A/B 会持续补位，u3–u9 仍拿不到槽（实测）。它只能作为可选的 per-owner 上限，必须和“cursor/选择算法修复”叠加。
- **max-min 必须配真 LRU**：用现有 cursor 当 tie-break 时，cursor 归位会让刚完成的 owner 再次优先，实测仍是 `u0→u0`；只有显式“最久未派发优先”才能得到 `u3→u4→…`。
- 另一个更小的修复：把内层 `for` 的 break 条件从 `global_limit` 改成**物理可派发槽位耗尽**（或记录最后派发位置，避免整圈空转把 cursor 归位）。这样会复现上一版 `global_limit=3` 探针的轮转行为，可单独用，也可与 max-min/cap 组合。
- “3 槽属于 3 个不同 owner”与“单 owner 用满 3 槽”在非抢占下仍冲突，取舍需产品确认（见下）。

**落地位置的关键结论**：无论选哪种，都不应改 `video_agent` 的入队窗口。

- `video_agent` 当前一次性 `submit` 全部 items（`core/agents/video_agent.py:934`），改成滚动 `submit/wait` 会连带修改进度、失败映射、多 batch 统计、停止/重启恢复和按批超时，且与 Q1 的 wait/cancel 修复同链路。
- dispatch 层已有 `owner`（用户级 `owner_key`）与槽位/attempt 账本，新增 `owner_inflight_counts()`（一条聚合 SQL，与 `execution_inflight_counts()` 同口径）即可；窗口按 owner 计数天然跨 session，不需要 agent 进程内变量。

**结论（产品已确认，2026-12-09）**：采用 **max-min + 真 LRU + 动态 cap=2**。先修“cursor 每 tick 归位”（循环边界/选择算法），再上 max-min；多 owner 竞争时 cap=2 为新人预留 1 槽，单 owner 时用满 3 槽。窗口=2 单独用不够，不作为独立方案。

**回传证据的补充（cap 口径已确认）**：8021 批次单 owner 17 片段、3 槽、1h 已出现 5 个 `queue_timeout`。静态 cap=2 会把单 owner 槽位降到 2，可能加重超时。用户已确认采用**动态 cap**：只有其他 owner 有可派发排队作业时才限 2，单 owner 时放宽到全部槽位；`queue_timeout_seconds` 迁移机初始设 21600（6h），再按 p95 校准。完整方案见 [迁移服务器测试问题修复方案-2026-12-09.md](../designs/迁移服务器测试问题修复方案-2026-12-09.md)。

### 落地前必须补齐（共同）

- **循环边界**：内层 `for` 的 break 用的是 `global_limit`（8）而不是物理可派发槽位（3），物理槽满后仍跑完整圈，把 cursor 旋转归位；需改成“物理容量耗尽即停”或按最后派发位置推进 cursor，并补 `max_running_jobs=8` 的回归用例。
- **取舍已确认（动态 cap）**：有其他 owner 排队时 cap=2，为新人预留 1 槽；单 owner 时用满 3 槽，避免 17 片段这类批次被额外拖长。
- 区分“作业自身不可派发”（contract/limit/blocked）与“本轮无空闲槽”（capacity），公平分母只排除前者（审核第 2 点成立）；
- 同一 tick 内 `capacity.consume()` 与 `owner_active` 同步；
- 隔离/unknown 槽的公平豁免与 Q1 联动；
- `queue_deadline_at`/`queue_timeout` 在 3 槽 10 用户下的等待评估；
- 测试：3 实例/10 owner、2/3、1 独占、隔离槽豁免，断言“未轮到的 owner 优先”且单 owner 用满槽。

## Q4 资源池 busy/未就绪时的前端提示

### 已核对代码

`frontend/components/WorkflowPanel.tsx` 的 `refreshDispatchNotice()`：

```ts
if (payload.dispatch_stopped || !payload.dispatch_enabled) {
  setDispatchNotice('视频资源拥堵，请稍后再试');
} else if (!payload.profiles.some(p => p.dispatchable)) {
  setDispatchNotice('暂无就绪的视频资源池；自动模式会提示配置引导。');
} else {
  setDispatchNotice('');
}
```

- 全局横幅是存在的（`WorkflowPanel.tsx:2767` 渲染 `dispatchNotice`）；问题是 `profile.state === 'busy'` 时 `dispatchable` 为 false，命中“暂无就绪”，而不是“拥堵”。
- `VideoStage` 没有资源池状态 props/局部提示；用户进入视频阶段时，全局横幅只按池状态显示，缺少“视频阶段无空闲实例/未就绪”的局部提示。
- `queue_full`/`pool_draining` 等错误码目前会落到通用文案，需单独映射。

### 拟修复方向（未实施）

- 全局提示分支改为：
  - `dispatch_stopped || !dispatch_enabled` → 拥堵；
  - 任一 profile `state === 'busy'` → 拥堵；
  - 当前阶段是 `video_generation` 且无 `dispatchable` → 拥堵（无论 busy/not_ready）；
  - 其余无就绪池 → “暂无就绪…”（配置引导）。
- 需要把 `activeStage` 以 ref/state 传入刷新函数，避免闭包旧值；或拆成“资源池状态 + 当前阶段”派生的 notice。
- 可加 VideoStage 局部横幅（在开始生成前就可见），避免用户点“生成”后才看到失败。
- 前端补一个纯函数测试：busy / not_ready / video stage 三种组合的 notice 文案。

## Q5 分镜后静置却推进到视频；改写空态；重启后第一次失败、第二次成功

### 已知现象

- 分镜结束后静置，未点“确认并继续”，但推进 到了“视频生成”；
- “改写”阶段为空，点开显示“后续阶段已推进，请前往处理后续产物；上游确认不会隐式重跑。”；
- **本机**上改写阶段点“继续生成”第一次失败、第二次正常（之前误记为迁移服务器）。

### 本机复现数据（2026-12-09）

- 会话 `1796779228674`（wmd）：`status=completed`、`current_stage=storyboard`。
  **`sessions.status` 只是 current_stage 的阶段状态**（`orchestrator.py:1185`）；`completed/current_stage=storyboard` 是“分镜执行结束、等待确认”，不是会话完成与阶段不一致。
- `status_json` 中 script_generation/character_design/storyboard 为 completed，
  **video_generation=waiting**，prompt_rewrite/reference_generation/post_production=pending。
- `stage_progress`：storyboard 100%；character_design 仍显示“已取消”，但 artifact 已 completed；
  这是 stop 后未清理的 stale progress。
- 后端日志：01:28:59 `Qwen-Image` 调用超时（`192.168.1.10:8091`），随后两次 stop signal；
  01:29:23/01:33:59/01:34:04 角色图上传成功；01:35:25 continue character_design；
  01:38:20 storyboard completed，同一时刻创建 video_generation working（clips pending）。
- 结论（四次修正）：
  1. Qwen-Image 超时发生在**角色设计**阶段；它解释了角色图首次失败/重试成功，**不能解释“改写阶段继续生成失败”**（改写用 LLM/VLM）。改写失败未在本机复现，仍需迁移机接口返回/日志。
  2. “推进到视频”的直接机制已由代码确认：分镜完成写入占位片段（`orchestrator.py:2505`）→ 有未选中片段时 video 阶段置 waiting（`:2615`）→ 前端把下游 waiting 显示为“后续阶段已推进”（`WorkflowPanel.tsx:2616`）。这不是后端自动 continue，也不必须依赖 autoMode。
  3. `VC_H3_REWRITE__ENABLE=true`，但 prompt_rewrite pending 且无 artifact，video_generation 已 waiting；前端阶段列表来自 `/api/stages` 运行时开关（`stages.py:30`），**没有“前端构建期 H3 开关”线索**。需检查 video waiting 是否只是占位片段导致，以及改写阶段是否应在 video 前完成。
  4. character_design 的“已取消”进度是 stop 后未清理的 stale progress。

### 已核对代码

- 提示文案来自 `frontend/components/WorkflowPanel.tsx:2616` 的 `downstreamStage` 横幅：当前阶 段有后续阶段处于 running/completed/error/waiting/stopped 时显示。
- **activeStage 跳到视频的直接路径**：`handleResumeProject` 同会话快路径（`WorkflowPanel.tsx:905-918`）
  用 `runningStage || waitingStage || lastCompleted` 选择阶段；video_generation 因占位片段处于
  waiting 时，会直接 `setActiveStage('video_generation')`，即使 `current_stage=storyboard`。
  这是“静置后推进到视频”的直接前端原因，比 downstream banner 更直接。
- 后端唯一显式推进入口是 `core/orchestrator.py:3729 _continue_workflow()`；它会：
  - 校验 prompt rewrite `assess_prompt_rewrite`（仅在 target 是 prompt_rewrite 时）；
  - 校验 storyboard coverage；
  - 把目标阶段置 completed，`current_stage` 指向刚确认的目标阶段；响应里的 `next_stage` 才是下一阶段。
- 前端自动推进只发生在 `autoModeRef.current === true` 时：`handleStartProject`（`WorkflowPanel.tsx:1631`）与 `handleConfirmStage`（`:1820`、`:1849`）；TopBar 也可手动切换 autoMode。
- `autoMode` 初始为 false；`handleStartProject` 可由 HomePage 的 `autoMode` 覆盖（`一键生成`），不是 localStorage 持久化；后端全仓库无 `auto_mode` 字段匹配，自动推进 100% 由前端编排。
- “未点确认却看到视频阶段”的直接原因已确认：分镜占位片段使 video_generation 处于 waiting，
  前端 downstream 横幅据此显示“后续阶段已推进”；这不是 `_continue_workflow` 实际推进。
- autoMode 只解释“自动调用 continue”，不解释 waiting 占位横幅；两者需分开。
- `assess_prompt_rewrite()` 不会“无 items 却放行”：`canContinue = meaningful and not missing and not incomplete and not storyboard_reconfirm`（`core/prompt_rewrite_quality.py:31-61`），空改写会抛 `PromptRewriteIncompleteError`。
- 真正的跳过校验路径是**目标阶段被禁用/隐藏时的早退**：`_continue_workflow()` 在 `:3765-3777` 直接跳到下一启用阶段，不校验被隐藏的 prompt_rewrite。
- “重启后第一次失败、第二次成功”需按错误码排查：`CommitConflict`、状态恢复/`resyncSessionView`、或 `PromptRewriteIncompleteError`；不能笼统归因为模型缓存。

### 待补证据

```sql
-- 会话状态与阶段时间线（如表结构支持）
SELECT * FROM sessions WHERE session_id = '1796779228674';
-- artifact/工作层中的 prompt_rewrite/storyboard
SELECT stage, payload_json, updated_at
FROM session_stage_artifacts
WHERE session_id = '1796779228674'
ORDER BY updated_at;
```

后端日志：

```bash
grep -E '1796779228674|continue_workflow|prompt_rewrite|PromptRewrite|auto_mode|执行链' backend.log | tail -300
```

另外确认：该会话启动时是“逐步创作”还是“一键生成”；改写“继续生成”走的是
`/api/project/<sid>/execute/prompt_rewrite` 流式接口（不是 `/continue`），需保存 SSE 事件。

### 拟修复方向（未实施）

- 若确认是 auto 模式：在 UI 明确显示“自动模式”（当前 TopBar 已有手动/自动标签，可强化提示）；若要写会话/日志，需要后端新增字段传递，不能同时声称“不改行为”。
- 若确认存在隐式 continue/旧链复活：确保 `stop_session` 同时取消 dispatch（见 Q1），并让 `_continue_workflow` 拒绝无 prompt rewrite 产物却推进到视频的路径（当 prompt rewrite 启用时）。
- 改写阶段空态且下游已推进时，前端不应只显示“后续已推进”，应提供“补齐改写产物/回到分镜重跑”的可执行入口，而不是让“继续生成”反复失败。
- 第一次失败/第二次成功需按错误码定位：`CommitConflict`、状态恢复/`resyncSessionView`、或 `PromptRewriteIncompleteError`；不要笼统归因为 artifact/模型缓存。

## Q6 早期两次视频生成失败，之后均成功

- 用户补充日志与 Q1 是同一 attempt：
  - `engine_drain_unconfirmed`、`submission_state=unknown`、`job_state=reconciling`、`remote_job_id=63e210df...`，age_ms 4,117,280。
- 说明“失败任务”没有真正收口，而是一直占着隔离 槽；其他片段成功，导致“只有一个任务异常”的观感 。
- **回传证据修正**：8021 批次已有 5 个 `queue_timeout` 失败，且后续重试正好对应这 5 个片段；早期的“两次失败”更可能是排队超时/重试链，而不是实例/模型 transient。暂不归因为冷启动；需要 94751f/6575b539 的 error_json 才能最终绑定。
- 失败后的隔离/取消/重试策略仍需修，详见 Q1；若后续证据证明是模型 transient，再补 warm-up 预检。

## 建议实施顺序

1. **P0 Q1/Q6**：停止会话取消 dispatch（传 transport_factory）；unknown 也发远端 cancel；隔离 attempt 退避轮询 + 定释放规则；验证 postprocess 丢弃/补偿。补测试。
2. **P1 Q4**：busy/视频阶段拥堵提示；纯函数测试。
3. **P1 Q3**：先修 dispatch 循环边界/cursor 每 tick 归位（`global_limit` vs 物理槽位），再上 max-min + 真 LRU；窗口=2 仅作可选 cap。补 3 实例/10 用户且 `max_running_jobs=8` 的正式测试。
4. **P1 Q2**：埋点拆 running/stalled/postprocess/quarantined；与 Q1 收口联动。
5. **P1 Q5**：先拿 session status/artifact/日志，确认 auto 模式或隐式 continue，再改。
6. 部署到迁移服务器后复测：停止后远端 job 在合理时间内消失；埋点不再把已停止任务算 running；3 实例 10 用户下任一时刻最多 3 个 owner 在途且释放后优先未轮到者；busy/未就绪提示正确；分镜静置不自动推进（手动模式）。

## 当前状态

- 代码未修改；本文档未提交。
- 本文只记录调查，不代表上述修复已实施。

## 修订记录

### 2026-12-09 三次审核修正（生产配置复测）

- 撤回二次修正中“审核 `_owner_cursor` 归位论据不成立”的结论。二次探针用的是 `max_running=3`（等于物理槽位），内层 `for` 提前 break 才出现轮转；生产 `max_running_jobs=8` 时物理槽满也到不了 8，`for` 跑满一圈把 cursor 归位，先到者持续补位。审核这一条正确。
- 用 `max_running_jobs=8` 复测：同时入队 u0,u1,u2 后，首批 owner 各自连续补位到队列清空，u3–u9 零派发；窗口=2 下 u0/u1 交替补位，u3–u9 仍饿死；max-min 用 cursor 当 tie-break 仍是 u0/u1/u2 轮番补位；只有 max-min + 显式 last_granted 得到 u3→u4→…→u9→u0 完整轮转。
- 结论改为：先修循环边界/cursor 归位，再用 max-min + 真 LRU；窗口=2 只能作为可选 per-owner cap，不能单独作为 Q3 修复。

### 2026-12-09 二次审核修正

- Q1：补充 `VideoGenerationService.wait()` 取消分支调用 `cancel_job(job_id)` **未传 transport_factory**（`core/video_generation_service.py:524`）；`cancel_job()` 只在 `submitted` 分支发远端 cancel。仅给 `stop_session` 加 `cancel_source` 不够，必须同时修 unknown 分支与 transport 传递。`cancel_source` 最终仍走 `cancel_job`。
- Q1：`cancel_job()` 已无条件写 `cancel_requested`；`_postprocess_attempt()` 已有丢弃/二次复核/CAS/补偿，拟修复不应重复实现。隔离 attempt 已有 cancelled 宽限、heartbeat/stale 跳过与管理员释放端点；“无退避/释放机制”的旧表述已收窄为“`engine_drain_unconfirmed + unknown + remote_id` 组合未被覆盖”。
- Q1：`transport.cancel()` 在远端 404/已 success 时返回 False，不能视为排空证明。
- Q2：删除“succeeded 且 postprocess 活跃看不见”的推断；`downloading` 已计入 running，`succeeded` 只在后处理完成后写入；running=1 与 reconciling 一致。
- Q3：纠正“同一轮 A 直接拿第二槽”的表述；`dispatch_once()` 每轮每 owner 只取一次（`:812-827`），A 的第二槽只能发生在后续 tick；`A 占两槽` 是待证现象，需 B/C 的 contract/capacity/blocked_jobs 证据；静态 cap=2 不能保证 3 用户轮转，候选方案为 max-min fair 或多 owner 时 cap=1。
- Q4：全局横幅存在（`WorkflowPanel.tsx:2767`），问题是 busy 文案错误、缺视频阶段局部提示、queue_full/pool_draining 未映射。
- Q5：`assess_prompt_rewrite()` 不会让空 items 通过；跳过路径是目标阶段被禁用/隐藏时的早退（`core/orchestrator.py:3765-3777`）。后端无 `auto_mode` 字段匹配，自动推进只在前端；行号修正为 `2666`、`1631`、`1820/1849`。
- 行号修正：`delete_session` 在 `core/orchestrator.py:4429`，`cancel_source` 在 `:4462`。
- 结论：本文是问题清单与待证假设，不应直接作为“根因已证明”的修复依据；Q1/Q6 与 Q4 可先修，Q3/Q5 需补证据或政策确认。
