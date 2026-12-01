# Phase 3A Feedback & Knowledge Update Loop

2026-12-01 在 Windows 上实现治理服务并完成真实模型闭环。商家增长项目单店首单补贴在提交前和待审批时为 120 元，发布后为 150 元，回退后恢复 120 元。历史查询仍能取得当时的 120 元，用户增长项目首购券前后均为 20 元。

## 反馈、审批和存储

`SQLiteGovernance` 实现冻结的 `FeedbackService` 和 `GovernanceService`，其 `release` 实现 `SnapshotReleaseService`。服务端用 `register_turn` 登记可信身份、会话、查询、回答、已上线快照和授权 Trace 检索事件，复核项目和版本 ACL 以及引用来源。普通用户提交纠错文本、支持材料 URI、分类及受权 Evidence ID、Knowledge ID。服务生成反馈身份、时间和 ID。相同提交返回原条目，用户可查看自身反馈。反馈只保存在治理库，支持材料由知识负责人审核。

分类覆盖回答错误、过期、缺失、冲突、规则状态不明确和来源权威性不明确。`capture_confirmation` 接受受信回执及 Runtime 的 `PendingConfirmation`，核对查询、时点、Trace、快照、项目和冲突证据。按用户、项目、分类和关联版本合并同一问题。无证据的缺口另用快照和规范化查询定位。保留重复触发的 Trace 和证据，工单须经人审。

SQLite 治理库保存反馈、回执、提案、候选绑定、回归结果、已上线标记和当前指针。审批角色、发布角色及全局权限由服务端配置，并与身份的项目授权共同校验。修改既有知识还需沿用其项目、主题和角色 ACL。演示分别以 `operator`、`knowledge_maintainer` 和 `project_manager` 提交、审批、发布。审批记录包含人、时间、决定和理由，审批 ID 即追加式审计事件 ID。

| 操作 | 反馈状态 | 变更状态 |
| --- | --- | --- |
| 纠错提交 | `submitted` | 等待形成提案 |
| 负责人形成提案 | `in_review` | `pending` |
| 审批或拒绝 | `approved` / `rejected` | `approved` / `rejected` |
| 构建私有候选 | `approved` | `approved`，附候选绑定 |
| 回归结束 | `approved` | `validated` / `failed` |
| 发布 | `applied` | `published` |
| 回退 | `rolled_back` | `rolled_back` |

构建和回归完成后比较工作流状态及基准指针再入库。重复审批、过期发布和非法状态转换返回 `WriteConflict`。反馈协议还比较预期 `updated_at`。负责人可用 `reopen_failed` 将失败反馈退回队列。修订后重新提案和审批，原候选、原审批及失败报告保留。

## 快照、回归、发布和回退

1. 以 SQLite Backup API 从已上线基准快照创建私有分支。调用 Phase 1A 仓储应用已审批变更并关闭前驱区间，支持新增、替代和撤销。已发布工件保持不可变，生效时间决定当前规则和历史规则的资格。
2. 为独立候选目录全量构建 Qdrant local，复用 CPU BGE、中文 BM25 和 RRF。BM25 在打开分支时从固定配置和规范分块重建。校验记录和语料指纹、Embedding 指纹、Dense/Sparse 版本和 Dense 点数。缓存按进程复用相同文本向量。同进程并发读共享该分支的 Qdrant 客户端。
3. 确定性门禁校验 Schema、版本链、有效区间、候选增量、无关项目的记录、ACL、实际混合检索、历史、未来、撤销及待确认资格。演示从固定 before 快照应用 Phase 1C 的 `publish-m_subsidy-v2` 事件。after 只提供新记录及同链对照，运行时由仓储生成前驱修订且逐条校对整个候选。
4. 问答通过 `AgentEvaluationRunner` 执行真实 Harness，由 `evaluator_v2` 评分。发布要求答案、动作、时效、权限、路由和实际引用分块通过，且观察到真实模型来源。默认要求真实问答回归。单元测试显式使用可控替身或确定性模式。五条独立开发用例覆盖前后变化、历史和无关项目，完整固定测试集及正式更新回归 20 题未运行。
5. 发布重新校验审批、回归报告、基准指针和候选绑定，并在同一个 SQLite 事务中更新服务指针、上线标记、反馈及审计。SQLite 与 Qdrant 的一致性来自预验证工件绑定和单指针。进程中断或候选竞争可能留下孤立私有分支。恢复时按已提交指针重开，工件不匹配时拒绝服务该快照。孤立候选的保留与清理留给部署策略。
6. `open_active` 为每个新请求重新取得完整工件组，并为请求固定该组。回退限于当前发布的已验收祖先，调用者须有所有被回退变更的发布权限。重验目标索引、版本链、待确认资格及受影响范围混合检索后，原子切换指针并追加审计。回退后仍可由可信管理路径复查原发布工件。

## 实际运行

模型为 ModelScope `Qwen/Qwen3.5-35B-A3B`，非流式，关闭思考，JSON 动作。数据版本 `contextguard-bench-1.0.0`，当前题业务时点为 `2026-07-20T09:00:00+08:00`，历史题为 `2026-07-13T09:00:00+08:00`。两次运行共 **37 / 60 次请求、33,027 Token**（输入 29,987，输出 3,040），全部九次问答有用量。首轮消耗 8 次请求和 7,452 Token，重审后消耗 29 次和 25,575 Token。沿用同一个持久请求账本，未运行兼容性探针。

| 实际场景 | 答案及知识版本 | 请求 | Token | 端到端耗时 |
| --- | --- | ---: | ---: | ---: |
| 提交前 | 120 元，`m_subsidy-v1` | 4 | 3,700 | 6.59 s |
| 待审批 | 120 元，`m_subsidy-v1` | 4 | 3,752 | 6.16 s |
| 门禁基准 | 120 元，`m_subsidy-v1` | 4 | 3,683 | 6.50 s |
| 门禁候选 | 150 元，`m_subsidy-v2` | 4 | 3,655 | 6.22 s |
| 门禁历史 | 120 元，`m_subsidy-v1` | 4 | 3,696 | 5.69 s |
| 无关项目基准 | 20 元，`u_coupon-v1` | 4 | 3,306 | 5.58 s |
| 无关项目候选 | 20 元，`u_coupon-v1` | 5 | 3,809 | 6.41 s |
| 发布后正式查询 | 150 元，`m_subsidy-v2` | 4 | 3,745 | 6.46 s |
| 回退后正式查询 | 120 元，`m_subsidy-v1` | 4 | 3,681 | 5.82 s |

反馈 ID 为 `0fc48e4ab78945bb8c4ba0b13d1e89c3`。初次候选 `release-51c1aab501c9492ea3c6963bb0a1661e` 通过确定性门禁，但问答对照的记录筛选选到了同主题的办理附件，引发 `ValueError`。失败报告为 `9a117b83f4ca40bf88549136e5c6a0fc`，正式指针保留在 before。按文档链修正对照记录选择后重新审批，沿用原门禁及评分标准。

| 有效工件或事件 | ID |
| --- | --- |
| 重审变更 | `141d102cddfc49ec9bf8615ccf08af0e` |
| 审批 | `f2b2c4fa78334b05b1bcc0e862932246` |
| 回归 | `b8a0994613bb4779a9a94b70ad10b882` |
| 基准快照 | `synthetic-2026-07-before` |
| 已发布候选快照 | `release-59559901d3774d729fb6fc635361f916` |
| 基准 Dense 版本 | `2f6b30a5e4b8aa5cdb96b682b91fafd595d46137d729527af167e5f5022934c0` |
| 基准 Sparse 版本 | `56f09f22b9415630e1b22794b400c3fdad43d369db62392b85ad2a0b67b527f9` |
| 候选 Dense 版本 | `9005b472c310e27a69203529ba4978d8d02a069f143c5427cc0d66ea5c1f41c3` |
| 候选 Sparse 版本 | `b4c19149ed4b488a91898216cb62b3118bc145d6733d817fee98c724ab1a0faa` |
| 发布 | `f38969e9aa504b46840e9838a1690b4a` |
| 回退 | `80461f4319934783b519ebfb68084595` |

基准为 57 条知识、459 个分块，冷启动索引耗时 39.27 秒。发布候选为 58 条、467 个分块，构建耗时 26.41 秒，BGE 缓存命中 310 次、未命中 157 次。首次候选复用同进程基准向量，耗时 5.57 秒，命中 464 次、未命中 3 次。重审后的确定性与真实模型回归合计 31.31 秒。发布后 Evidence ID 为 `ev-b3020753b4e5e2971e4c7ac16608c44f4a761c8df5402805dc496a38782d1511`，旧版为 `ev-c335a3b3f3b1b106cabb5a38239db3a5721d832b22d0c75bb93a7f3ccc88d03e`。

[运行报告](../results/regression/phase3a-live-20261201/report.json) 保存两次回归、回答、证据、审批和指针事件。[逐题回答](../results/regression/phase3a-live-20261201/answers.jsonl) 有 Trace ID、评分、耗时及 Token Usage。[结构化 Trace](../results/regression/phase3a-live-20261201/agent.trace.jsonl) 与报告和逐题回答一并归档。治理 SQLite、请求账本和索引保存在同一运行工作区，继续由 Git 忽略。

## PowerShell CLI

从仓库根目录执行。需已同步 `retrieval`、`embedding` extras，并按 README 配置 `.env`。各进程使用独立工作区。使用现有 BGE 缓存时可设 `HF_HUB_OFFLINE=1`。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
$env:HF_HUB_OFFLINE = '1'
$env:UV_CACHE_DIR = Join-Path $PWD '.uv-cache'
$uv = 'uv'
$demo = 'scripts/feedback/demo_feedback_loop.py'
$work = 'results/regression/phase3a-reproduction'
& $uv run --no-sync --env-file .env python $demo --workspace $work --max-requests 60 run
```

逐步操作的 ID 从前一步的 JSON 返回取得。`ask`、`validate` 和 `retry` 使用模型配置。

```powershell
$work = 'results/regression/phase3a-staged'
& $uv run --no-sync python $demo --workspace $work init
& $uv run --no-sync --env-file .env python $demo --workspace $work ask
& $uv run --no-sync python $demo --workspace $work submit --query-id $queryId --trace-id $traceId
& $uv run --no-sync python $demo --workspace $work feedback
& $uv run --no-sync python $demo --workspace $work queue
& $uv run --no-sync python $demo --workspace $work propose $feedbackId
& $uv run --no-sync python $demo --workspace $work approve $changeId --reason '核对修订通知'
& $uv run --no-sync python $demo --workspace $work prepare $changeId
& $uv run --no-sync --env-file .env python $demo --workspace $work validate $changeId
& $uv run --no-sync python $demo --workspace $work report $reportId
& $uv run --no-sync python $demo --workspace $work publish $changeId
& $uv run --no-sync --env-file .env python $demo --workspace $work ask
& $uv run --no-sync python $demo --workspace $work history
& $uv run --no-sync python $demo --workspace $work rollback $changeId --expected-snapshot $candidateId --reason '回退演示'
```

驳回用 `reject $changeId --reason '材料待核实'`。失败演示可用同一工作区的 `retry $changeId` 重新提交审批并继续计数。若同一验收分多个工作区运行，通过 `--max-requests` 传入剩余额度。

## 离线测试

最终全仓执行为 **205 passed，0 failed，0 skipped**，耗时 109.12 秒。发布竞争、并发读、失败重审及新增/撤销均纳入本次运行。

```powershell
.venv/Scripts/python.exe -m pytest tests/feedback tests/runtime tests/evidence tests/experiment_integration -q -rs -p no:cacheprovider
.venv/Scripts/python.exe -m pytest -q -rs -p no:cacheprovider
```

各用例使用独立 `tmp_path`、真实 SQLite、Qdrant local 和 BM25，以及可控 Embedding。覆盖反馈范围与去重、确认请求、审批及拒绝、失败重审、候选替代与新增/撤销、并发发布、索引故障、回退权限、回退查询和审计。

## Phase 4 接线与限制

| Web 或应用操作 | 接入方式 |
| --- | --- |
| 提交反馈及查询本人反馈 | 在可信身份边界登记 `register_turn`，再调用 `submit`、`list_feedback`、`feedback_detail`。HTTP 输入只提供纠错字段、证据引用与分类。 |
| Runtime 确认与待审批 | 将 `PendingConfirmation` 或可信证据缺口转入 `capture_confirmation`。用 `list_pending_feedback` 读取未形成提案的工单，`list_pending_changes` 查看提案状态。 |
| 查看变更、候选和回归 | 调用 `propose`、`get_change` 或 `change_detail`、`release.prepare`、`validate_change`、`get_regression_result`。候选工件留在可信治理路径。 |
| 审批、发布和回退 | `review_change` 或 `review` 可传理由，发布用 `release.activate` 或 `apply`，回退用 `release.rollback`。用 `list_publications` 和 `audit_history` 查看状态与历史。 |
| 活跃指针和长会话 | 在组合层接入 `open_active`。会话快照改变时清除旧证据和旧核准范围，重新授权后检索。审计历史使用经过授权的快照选择。 |

CLI 已用同一模拟身份验证发布前后及回退后的新请求重新取证。现有 Web 长会话切换和 Runtime 自动登记回调待 Phase 4 接线。可在保持现有契约兼容的基础上扩展 Web 转发，集成时补测跨发布多轮、自动登记及并发 Web 请求。Qdrant local 工作区由一个进程持有，跨实例部署需独立的索引服务及指针协调。演示真实结果覆盖本次合成事件，大规模空间、备份和候选保留策略仍待量测。

## 交付路径

- `src/contextguard/feedback/` 包含回执、审批、审计、候选工件、发布回退和回归。
- `scripts/feedback/demo_feedback_loop.py` 包含真实演示和分步 CLI。
- `tests/feedback/test_governance.py` 包含独立工作区测试。
- `results/regression/phase3a-live-20261201/` 包含实际本地运行工件和报告。
- `docs/phase3a_feedback.md` 为本阶段验收与接线说明。
