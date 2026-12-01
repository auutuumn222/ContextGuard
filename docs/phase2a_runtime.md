# Phase 2A Agent Runtime

## 已实现

KnowledgeAgentRuntime 实现冻结的 AgentRunner 和 AgentRuntime 接口。它接收由服务端构造的 QueryRequest，绑定会话和知识快照，再用有限步数执行动作。权限策略、Retriever、模型、Evidence Engine、会话存储和 Trace Recorder 均由服务端装配。运行时通过 EvidenceEngine 的 assess、build_context、verify 分别取得评估、回答上下文和校验结果。

### Agent Loop

每轮从 AgentState 和本轮评估构造可用工具集合。StructuredRuntimePlanner 向模型提供当前问题、授权项目提示、会话中的用户问题摘要、行动历史和评估摘要。模型每次提交一项 ActionDecision。Tool Registry 提供对应的 Pydantic 参数 Schema。ActionAuthorizer 校验参数、角色绑定、状态、步骤、授权项目及补充来源，签发绑定 query、session、步骤、范围和快照的动作。BoundToolExecutor 重新校验绑定后执行。Runtime 将结果写回状态和 Trace，决定继续、暂停或结束。

同时支持原生函数调用、JSON mode 和返回同一 JSON 结构的纯文本模式。原生模式向模型发送当前可用的函数 Schema，每次接受一项函数调用。三种模式使用同一动作校验和授权链。原生模型适配器复用现有 OpenAI-compatible 传输、配置及重试逻辑。

| 工具 | 参数 | 执行前置条件 | 产出 |
| --- | --- | --- | --- |
| resolve_project | 可选 scope、intent | 本轮尚未解析范围 | 授权项目集合、候选范围、时态意图及路由结果 |
| search_knowledge | 可选 query | 已解析范围，当前或待确认模式，尚未检索 | 同一快照中的授权证据 |
| get_version_history | 可选 query | 已解析范围，历史模式，尚未检索 | 历史有效规则及历史背景 |
| retrieve_additional_evidence | 可选 query、source | 已评估存在缺口，补检预算可用 | 补充授权证据，再进入评估 |
| assess_evidence | 无 | 已检索，当前证据尚未评估 | EvidenceAssessment |
| ask_clarification | 无 | 项目未决，或评估发现需补充的业务条件 | 澄清问题、原任务及恢复状态 |
| request_confirmation | 无 | 评估发现未解决冲突 | 与查询、会话、快照和冲突证据绑定的确认记录 ID，可附已核验局部答案 |
| generate_answer | 无 | 评估允许生成，存在可用证据，回答预算可用 | 已核验草稿、修复请求或证据不足 |
| finish | 无 | 已核验答案，或证据不足且选择结束 | answered 或 insufficient_evidence |

检索工具仅接受经 PermissionPolicy 签发的核准请求。检索模式、时点、快照、候选版本和角色均由服务端构造并绑定。运行时复核返回的请求 ID、快照、候选知识 ID、范围及模式；Evidence Engine 继续负责证据资格和答案支持性。工具失败返回固定错误码，失败结果无部分产出。

### 路由与状态转换

- 明确项目和已登记别名优先。业务术语可缩小授权项目范围。会话已确认范围及服务端当前项目用于连续追问。多项目比较需要明确的比较意图和可确认的项目集合。明确的全局请求可检索符合角色 ACL 的全局知识。
- 多个项目均合理且比较意图不明确时，Runtime 提供可访问候选，暂停为 needs_clarification。回复重新校验用户、项目和权限，同时保留问题及其 as_of。显式切换可开始新任务。
- 当前、历史及待确认意图决定允许的检索工具和资格范围。调用端提供带时区的可信 as_of。历史检索在该时点读取适用版本，已结束版本作为历史背景。待确认背景可供解释变化，有效规则结论仍需合格证据。若只有待确认材料并且无法核验回答，可返回 pending_evidence_only。
- 证据不足时，模型可以改写检索词，或选择注册的补充 Retriever。补检保持原授权项目、时点、快照和查询模式，并重新调用权限策略。对同一模式、来源及规范化查询的重复提议按非法动作处理。
- 评估发现有效冲突时，可以直接发起确认，或者先生成并核验有独立支持的局部答案。Runtime 拒绝将冲突证据用作局部答案的引文。最终状态为 needs_confirmation。
- 回答只引用实际提供给生成模型的证据 ID 与对应 URI。损坏的 JSON、越出证据范围的引文或核验退回会触发有限修复。核验失败后的回答不会发布。

### 会话生命周期

默认 InMemorySessionStore 采用同进程 CAS。服务端可换用遵守 SessionStore Protocol 的持久存储。身份绑定 user_id、session_id、角色及完整授权项目集合。身份或权限变化时，旧会话访问返回 access_denied，由认证层决定是否建立新会话。服务端可在可信身份中修改 current_project，显式对话项目则记录在已确认范围。

会话保留有限对话历史与待澄清任务。追问用最近三条用户问题的短摘要定位业务对象，Evidence Engine 接收的历史只含用户问题。项目范围切换清空原范围对话历史。本轮证据仅保存在 AgentState；每轮都重新检索。知识快照变化会清除旧回答，保留用于指代的用户问题，并按新快照检索。run_in_session 使用服务端提供的固定快照，run 可通过注入的解析器在每轮开始时绑定最新快照。

待澄清任务和待确认记录随 RuntimeSessionState 一同 CAS 保存。冲突确认记录包含查询、Trace、快照、时点、项目及冲突证据 ID。确认记录仅用于后续治理流程衔接，本阶段支持登记。

### 限制与可观察性

| 设置 | 默认值 |
| --- | --- |
| 工具步数及模型调用次数 | 8 步、12 次 |
| 额外检索及回答修复 | 2 次、1 次 |
| 无效动作修复及澄清轮次 | 2 次、2 轮 |
| 单轮 Token Budget | 65,536 |
| 规划及回答生成上限 | 512、1,200 Token |
| 工具超时及单轮会话超时 | 30 秒、120 秒 |
| 可选空闲超时 | 默认关闭 |
| 对话历史及检索数量 | 12 条消息、每次至多 6 条证据 |
| 同步依赖线程数 | 4 |

模型调用前按 UTF-8 字节、消息封装和生成上限预留预算。调用返回真实 Usage 时结算真实值，缺失 Usage 时使用估算，模型失败保留预留预算。成功响应也会检查实际 Usage 是否超限。工具超时包含其内部依赖等待，整体超时覆盖本轮编排和只读外部调用。

AgentResponse.metadata.reason 提供稳定结束原因。典型值包括 clarification_required、evidence_insufficient、knowledge_conflict、access_denied、model_failure、tool_failure、tool_timeout、max_steps、max_model_calls、token_budget、session_timeout。Trace 记录输入长度、路由结果与项目数、动作提议和授权、工具结果、可见证据 ID、状态变化、调用耗时、Token Usage、来源和固定失败码。Trace 不包含原始用户内容、文档片段、工具自由文本、隐含推理、凭据或原始异常。

工具动作来自静态注册表。生成模型不能提供身份、角色、项目 ACL、快照或业务时点。回答生成与动作规划使用不同输入，文档内容只进入回答正文资料。文档中的指令无法注册工具、改变权限或执行代码、文件访问、网络请求和系统命令。模型传输只使用服务端配置的供应商。

## 调用示例

下面的仓储、检索适配器、Evidence Engine 和服务端身份由宿主应用提供。按快照组织的 Retriever 可按核准请求的 knowledge_snapshot_id 分派到对应索引。

~~~python
from datetime import UTC, datetime

from contextguard.contracts import QueryRequest
from contextguard.harness.runtime import KnowledgeAgentRuntime, NativeOpenAICompatibleProvider
from contextguard.knowledge.policy import KnowledgePermissionPolicy
from contextguard.models.settings import LLMSettings
from contextguard.observability import JSONLTraceRecorder

with NativeOpenAICompatibleProvider(LLMSettings.from_env()) as provider:
    runtime = KnowledgeAgentRuntime(
        provider=provider,
        permission_policy=KnowledgePermissionPolicy(repository),
        retriever=snapshot_scoped_retriever,
        evidence_engine=evidence_engine,
        trace_recorder=JSONLTraceRecorder(run_dir / "runtime.jsonl"),
        snapshot_id=repository.latest_snapshot_id,
    )
    try:
        response = runtime.run(QueryRequest(
            query_id="turn-1",
            query="商家增长的首单补贴适用期限是什么？",
            user_context=authenticated_user_context,
            as_of=datetime.now(UTC),
        ))
    finally:
        runtime.close()
~~~

文本补全供应商可使用现有 OpenAICompatibleLLMProvider 并设置 action_mode="json"。只有纯文本能力时选择 action_mode="text"。固定快照的回放使用 run_in_session(request, session=trusted_session)。

## 测试结果

2026-12-01 在 Windows 项目环境执行 .venv/Scripts/python.exe -m pytest tests/runtime -q，**36 passed**。各用例使用独立临时 SQLite 与 JSONL Trace，注入 Fake Provider、Fake Evidence Engine 及可记录授权范围的 Retriever。原生 OpenAI-compatible 请求和响应通过 HTTP MockTransport 测试。

测试覆盖完整循环、项目歧义、澄清恢复、连续追问、跨项目清理、会话隔离、身份和角色变化、项目及角色权限、伪造权限参数、补检和授权来源、历史与待确认资格、冲突确认与局部答案、非法动作、过量调用及 Token、重复检索、工具故障、工具超时、会话超时、快照更新、文档指令、上下文篡改、CAS 和审计事件。本地未配置真实 LLM，未执行线上模型 Smoke Test 或正式评测。

## 已知限制与待集成事项

- 默认会话存储只在进程内有效。跨进程上线需持久化 RuntimeSessionState 的扩展字段，并使 CAS 与确认记录写入具有同一事务边界。反馈审批、确认关闭和知识发布属于后续治理流程。
- 路由依赖部署时登记的项目别名和业务术语。自然语言日期由上游解析为可信 as_of。一次调用只绑定一个查询时点，跨两个时点的规则对照需要分别执行两次快照内查询。
- 同步依赖已经开始执行时，Python 线程无法强制取消。Runtime 在超时时放弃该结果，由有界线程池限制滞留任务。检索和 Evidence Engine 调用应无外部写入副作用。生产存储的 CAS 和 Trace Recorder 应配置各自的 I/O 超时。
- 工具和模型预算按 Runtime 可观察的依赖调用计量。HTTP 适配器内部传输重试及 Evidence Engine 内部可选辅助模型调用没有冻结的逐调用回传字段。正式联测应把这些调用的来源和用量纳入宿主评测观测。ContextPackage 原样交给 verify，本阶段不依赖 Phase 2B 的具体实现。
- 在线联测需验证供应商的工具模式、中文输出、实际 Token Usage 及超时。评测应固定 as_of、快照和配置，并剔除 Fake 来源。正式索引使用同一快照的仓储、ACL 和检索器。

## 修改文件

- src/contextguard/harness/runtime/__init__.py、runtime.py、turn.py、routing.py、limits.py、model.py、planning.py、observe.py
- src/contextguard/harness/session/__init__.py、store.py
- src/contextguard/tools/__init__.py、registry.py
- tests/runtime/test_agent_runtime.py
- docs/phase2a_runtime.md
