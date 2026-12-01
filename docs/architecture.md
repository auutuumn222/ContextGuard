# 总体架构

ContextGuard 的 V1 面向动态、多项目团队。服务端负责项目与角色授权、知识快照和证据资格。LLM 负责在约束内理解问题和组织回答。

```mermaid
flowchart LR
    UI[Streamlit] --> API[FastAPI 和服务端身份]
    API --> Runner[Agent Runner]
    Runner --> Policy[Permission Policy]
    Policy --> Repo[知识快照和 ACL]
    Policy --> Retriever[Retriever]
    Retriever --> Index[受限关键词和向量检索]
    Retriever --> Runner
    Runner --> Models[LLM Provider]
    Runner --> Trace[JSONL Trace]
    API --> Feedback[反馈、审批和回退]
    Feedback --> Repo
    Evaluation[Benchmark 与 Evaluation] --> Runner
```

| 模块 | 职责 | 当前状态 |
| --- | --- | --- |
| `contracts` | 数据契约、错误语义、模块接口 | 已实现 |
| `models` | OpenAI-compatible 文本补全和离线 Fake LLM | 已实现 |
| `observability` | 可观察事件的 JSONL 写入与读取 | 已实现 |
| `knowledge` | SQLite、文档接入、ACL、版本链、快照 | 已实现，Phase 2.0 已接入合成语料 |
| `retrieval` 与 `baselines` | 基于核准范围的 BM25、Qdrant、Embedding、RRF 和基线 | 已实现，Phase 2.0 已验证真实 BGE 索引 |
| `evaluation` 与 `data` | 样本、快照、评测和结果分析 | 已实现，Phase 2.0 已连接三种基线 |
| `harness` 与 `tools` | 有限步数编排、上下文、多轮状态和证据工具 | Phase 2.4 已接入完整 Runtime 和 Evidence Engine |
| `feedback` | 人工纠错、审批、回归、发布与回退 | Phase 3A 已独立完成真实模型闭环 |
| `app` | FastAPI 和 Streamlit Demo | Phase 4 调用真实治理与当前正式快照 |

## 请求与证据流

1. API 解析认证信息并构造 `UserContext`。用户问题、会话文本或 LLM 输出中的项目名只作为建议。
2. Agent 绑定查询时间与知识快照。权限策略核准项目范围，并在快照内筛选满足角色 ACL 的知识版本。
3. Retriever 在候选版本 ID 内运行关键词与向量检索，应用时间与状态规则，再排序并返回证据与安全汇总。
4. Agent 在固定步数内迭代，按需澄清、补检索和确认冲突。正式答案引用支持其结论的合格来源。
5. Trace 保存步骤结果和标记。反馈流程通过独立审批更新知识，后续回归使用固定快照比较。

集成入口用同一套 SQLite 记录、授权策略和稳定分块供给 BM25 与 Qdrant local。每份快照对应独立的 Qdrant 目录。基线结果通过 `Runner` 投影为统一评测观测。完整编排采用项目内的轻量接口。

## Phase 2.4 组合与生命周期

`create_application` 打开 SQLite 知识快照、按快照校验或创建 Qdrant、建立中文 BM25 及 RRF Hybrid，注入 `KnowledgeAgentRuntime`、`GovernedEvidenceEngine`、Tool Registry、会话与 Trace。入口服务构造可信身份。资源由同一进程持有，退出时先等待 Runtime 工作线程，再关闭索引与 HTTP 客户端。

模型从允许集合提议动作，Runtime 校验约束再执行。检索使用绑定快照、项目和角色 ACL 的候选集。Evidence Engine 复核真实分块，评估充分性及冲突，构建签发的上下文。Runtime 将实际签发消息交给模型，再用同一个上下文核验候选答案。补检、澄清、确认、修复和结束由当前状态及运行预算决定。

评测端投影三种基线和完整 Harness 的返回。动作、冲突判断、生成、修复和核验共用模型预算。端到端、检索、模型和编排耗时分开报告。Phase 3 的 FastAPI 接收可信身份后调用公共服务，Streamlit 通过 API 读取业务状态和脱敏资料。

## Phase 4 快照切换

Web 对话拥有一个服务端会话 ID，每轮读取治理库中的当前正式快照并固定其 SQLite、Dense 和 Sparse 工件。构建和回归在候选独立目录执行。审批、校验、回归报告关联和活动指针的比较交换由治理库维护。索引与 SQLite 工件经过校验后才允许提交指针，跨文件系统没有分布式事务。已受理的请求持有旧工件租约，读取访问按原答复快照复核。释放租约前先等待 Runtime 工作者关闭。

Streamlit 的身份切换保留各模拟身份独立的对话。服务端不会将旧答复当作新规则。待确认事项由可信 Runtime 结果登记，反馈和发布均保存在独立工作区。
