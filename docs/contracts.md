# 数据契约与接口

共享接口由 `contextguard.contracts` 导出。数据模型以 Pydantic V2 描述，拒绝未知字段，可通过 `model_dump_json()` 和 `model_validate_json()` 往返。服务端对象的权限来自其调用边界，类型校验只检查结构和可表达的约束。

## 时间、版本和权限

- 所有时间输入使用有时区的 `datetime` 或包含秒与显式 UTC 偏移的 ISO 8601 时间戳，例如 `2026-07-18T08:00:00+08:00`，模型内统一转为 UTC。业务查询始终显式传入 `as_of`，评测同时固定 `knowledge_snapshot_id`。知识快照决定可见数据版本，`as_of` 决定适用的业务时间。
- `KnowledgeRecord.knowledge_id` 标识一个知识版本，`document_id` 关联原始文档，`version` 是业务版本标签。稳定知识链以 `supersedes` 指向前驱版本的 `knowledge_id`。发布服务验证前驱存在、归属同链、无环，以及同链正式版本的有效区间不重叠。回退通过发布新版本保留历史。
- 有效期为左闭右开区间 `[effective_from, effective_to)`。缺少 `effective_to` 表示开放结束时间。`active` 表示已批准版本，仍须通过有效期检查。`superseded` 表示已被接替的正式版本，要求结束时间。`pending` 表示待确认。`revoked` 表示已撤销，当前快照内禁止返回其内容。
- `source_type` 标记来源类别，`source_uri` 应能定位实际来源。较大的 `authority_level` 表示更高来源权威性。具体分级由知识治理制定。权威性不改变 ACL、时效或状态。
- `global` 记录无 `project_id`，`project` 记录必须提供 `project_id`。两种范围都必须满足 `allowed_roles`。空角色集合拒绝所有角色，角色按精确标识匹配。服务端认证模块建立 `UserContext`，其中 `current_project`（如有）须在 `allowed_projects` 中。客户端、提示词和 LLM 工具调用不得构造、变更或覆盖该身份。

## 检索签发与证据规则

`RetrievalRequest` 提供查询、候选项目、可信身份、`as_of`、`top_k` 和两个查询开关。空项目集合表示未请求任何项目范围。服务端可以结合当前项目解析自然语言提议，之后将解析结果提交给策略校验。

`PermissionPolicy.authorize` 对项目集合做显式授权。任何请求项目超出 `allowed_projects` 都抛出 `AccessDenied`。它在同一个快照中筛选请求项目和符合角色的全局记录，再以不可变的进程内 `AuthorizedRetrievalRequest` 绑定请求、快照和候选 `knowledge_id`。只有可信策略可通过正常调用链构造该对象。它是 Python 信任边界约定，禁止从 HTTP 参数、LLM 输出或工具调用参数反序列化。

`Retriever.retrieve` 只接收核准对象。空候选集合返回空结果。关键词和向量后端都必须在检索和排序前应用候选版本与快照过滤，避免全库排名后过滤带来的越权与召回损失。后端返回条目还应核对候选 ID 与快照。

| 检索模式 | 证据资格 |
| --- | --- |
| `include_history=false` | 查询时点内有效的 `active` 可标为 `current_rule`。调用方以当前业务时点执行当前规则查询。 |
| `include_history=true` | 以历史查询时点读取快照。适用的正式版本标为 `historical_rule`。已结束且在查询时点之前的正式版本可作为 `historical_background`。未来才生效的版本排除。 |
| `include_pending=true` | 符合核准范围、查询时点内的 `pending` 可标为 `pending_background`。它只支持待确认说明。 |
| 任意模式 | `revoked` 排除。 |

`Evidence` 关联知识版本、chunk、项目、原始来源和排序分值。`RetrievalResult` 包含请求 ID、证据、策略、快照及耗时。`ExcludedSummary` 只包含授权候选中的固定分类计数。未获授权记录的数量、标识、来源和内容留在权限边界内。

## Agent、反馈、评测和 Trace

| 契约 | 语义 |
| --- | --- |
| `QueryRequest` | 问题、可信身份、显式时点和当前会话可读取的历史。 |
| `AgentState` | 解析后的已授权项目、意图、证据冲突、缺失信息、步骤预算和工具调用记录。 |
| `AgentResponse` | `answered` 要求答案及引文。其他状态支持澄清、证据不足、确认、拒绝和错误。澄清提供问题，确认提供请求 ID。引用只指向用于支持对应结论的证据。 |
| `FeedbackRecord` | 用查询及 Trace ID 关联原回答，记录纠错、证据 URI、负责人、审批人和时间、前驱及应用版本和快照。 |
| `BenchmarkCase` | 固定问题、用户权限、时点和快照，描述期望答案、状态、项目、预期和禁止证据及标签。 |
| `FormalEvaluationInput` / `EvaluationResult` | 正式输入检查模型来源。结果分别保存答案、引用、行为与权限判定，另附延迟、Token 和错误原因。评分为空表示未能判定。 |
| `TraceEvent` | Trace 和步骤 ID、时间、耗时以及固定结构的工具名、可见证据 ID、计数、状态、错误码和 Token。 |

`AgentResponse.model_origins` 由调用者收集实际模型来源。`FormalEvaluationInput.model_origins` 还涵盖评测链调用。任一含 `fake` 即拒绝。空集合用于未调用模型的确定性路径。后续评测入口应在运行前检查所有已配置模型（包括评审），并在正式结果落盘前验证实际调用记录。

Trace 标签由内部生成，使用短 ID 或静态工具名。只记录当前调用范围可见的证据 ID。不要写入文档全文、原始提示词、用户输入、密钥、原始 HTTP 错误或隐藏推理。每个进程或运行使用独立 JSONL 文件，线程共享同一 recorder。读取缺失文件得到空序列，坏行报行号。跨进程共用一个文件由未来的存储层另行协调。

## Protocol 与异常语义

| 接口 | 输入与产出 | 失败和边界 |
| --- | --- | --- |
| `KnowledgeRepository` | 用快照 ID 读取，按 operation ID 原子发布，返回新快照和版本 ID | 缺失抛出 `RecordNotFound`，同一 operation 与相同载荷重放原结果，载荷冲突抛出 `WriteConflict` |
| `KnowledgeIngestionService` | 接收带可信操作者的批次，校验版本链并发布 | 未授权抛出 `AccessDenied`，版本或重放冲突抛出 `WriteConflict`，无效输入抛出 `ValueError` |
| `PermissionPolicy` | 将候选请求与快照转为核准请求 | 项目越权拒绝，角色缺权静默排除 |
| `Retriever` | 检索核准快照和版本，返回合格证据及安全汇总 | 无匹配返回空结果，索引不可用或错配抛出 `BackendError` |
| `EmbeddingProvider` | 同序返回固定维度向量，空输入得到空输出 | 计算失败抛出 `BackendError` |
| `LLMProvider` | 消息、可选温度和生成上限，返回文本、来源和可选 Token Usage | 配置、超时、网络、HTTP 或无效结构统一为 `ModelError` |
| `AgentRunner` | 消费用户查询，返回带引用、来源及 trace ID 的业务状态 | 权限失败返回 `access_denied`，运营失败返回 `error`，避免泄露诊断载荷 |
| `TraceRecorder` | 追加经过审查的可观察事件 | I/O 故障抛出 `BackendError` |
| `FeedbackService` | 提交、审核、原子应用与回退 | 操作者鉴权、比较预期更新时间并在发布前做回归。未授权、缺失或状态冲突分别用 `AccessDenied`、`RecordNotFound`、`WriteConflict` |
| `Evaluator` | 对已通过来源检查的输入评分 | 单例评分失败记录 `error_reason`，评测基础设施失败抛出 `BackendError` |

真实模型适配器使用同步 Chat Completions 文本协议。HTTP 超时逐次尝试按连接、读取、写入和连接池阶段生效，重试为初次尝试额外次数。超时、可重试网络异常及 408、429、500、502、503、504 采用有限退避。模型返回的 usage 缺失时保留为空。适配器不记录请求体、响应体和 Authorization，并禁用重定向。

- [OpenAI Chat API](https://developers.openai.com/api/reference/resources/chat)
- [Pydantic 时间类型](https://pydantic.dev/docs/validation/latest/api/pydantic/types/#pydantic.types.AwareDatetime)
