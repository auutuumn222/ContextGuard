# Phase 2.0 基础设施集成验收

2026-12-01 在 `.` 执行。Windows x64，Python 3.12.7，项目内 uv 0.13.10。**Phase 2A、2B、2C 已具备并行开发条件。真实 LLM 联测等待供应商配置。**

## Phase 1 源码与接口审查

| 模块 | 实际接入及修复 |
| --- | --- |
| Phase 1A 知识 | 审查了 SQLite 事务、版本链、ACL、分块和导入路径。原发布接口生成内部 ID，集成新增可选的显式快照 ID 与 CAS 发布子协议。项目和角色范围由服务端登记，合成接入从已验证资产派生登记值。 |
| Phase 1B 检索 | 原索引具备独立分块器。正式集成改用 SQLite 的规范分块、同一快照 ID 和知识策略。检索资格统一使用仓储的 `classify_evidence`。原分块入口仍服务于独立实现与测试。发布后的索引按快照、分块指纹、模型配置和 Qdrant 点数校验，查询时复核候选。 |
| Phase 1C 评测 | `BenchmarkCase`、`KnowledgeRecord` 和证据状态沿用共享契约。`ObservedResponse` 是评测侧投影，保留无引文的 Direct LLM 输出。`BaselineEvaluationRunner` 将三种方法的实际项目、检索、引用和来源投影到 `Observation`，开发子集报告精确案例 ID。 |

进入集成前，Phase 1 的工作树变化均在各自历史归属内。独立检索分块与仓储分块的身份问题已解决，`KnowledgeChunk` 为共享类型。历史兼容入口 `RepositoryPermissionPolicy` 仍可与独立仓储一起使用。正式接入用具备项目和角色登记的 `KnowledgePermissionPolicy`。知识发布的默认项目注册表保留兼容能力；正式合成接入从验证后的语料取得项目和角色。硬编码的测试回答仅位于现有测试及历史 Fake Smoke 夹具。新增离线基线从实际请求引用片段，避免读取答案、标签和预期证据。

现有 BM25 计算在项目内实现，中文分词依赖已声明的 jieba。Qdrant、Sentence Transformers、Torch 来自已声明的 extras 及锁文件，不依赖全局 Python 包。未来仍需测量规模与检索质量。OpenAI-compatible 适配器的 JSON mode 与原生工具探针补齐了联测入口。

## 完整测试

先用 Phase 0 项目内 uv 执行 `python -m uv sync --locked --extra retrieval --extra embedding`。锁文件离线校验通过。实际安装 jieba 0.42.1、Qdrant Client 1.20.0、Sentence Transformers 5.7.0、Torch 2.15.0。测试使用实际 Qdrant local 和中文分词路径覆盖以前跳过的用例。

| 检查 | 结果 |
| --- | --- |
| `python -m uv run --locked --offline --extra retrieval --extra embedding pytest -q -rs` | **101 passed，0 skipped，40.89 秒** |
| 独立 Runtime 契约测试 `tests/runtime` | 3 passed |
| 独立 Evidence 契约测试 `tests/evidence` | 2 passed |
| 独立实验集成测试 `tests/experiment_integration` | 2 passed |

此前 12 个跳过项已实际执行。原检索与基线断言保留。一次中间验证发现转发对话历史改变了原三种单轮基线的消息结构，已恢复原行为。对话历史由后续 Runtime 集成。

## 正式合成知识与真实索引

用 Phase 1C 的两份 JSONL 原样接入。校验了原始来源、快照哈希、版本与前驱、人工标注冲突、回放及 120 道题的证据 ID。SQLite 逐记录与原快照相等，分块留存知识版本及稳定 ID。固定测试集、清单、rubric 和数据文件保持原有字节。

| SQLite 与 Qdrant 快照 | 记录 | 规范分块 | Dense 索引版本 | Sparse 索引版本 |
| --- | ---: | ---: | --- | --- |
| `synthetic-2026-07-before` | 57 | 459 | `2f6b30a5e4b8aa5cdb96b682b91fafd595d46137d729527af167e5f5022934c0` | `56f09f22b9415630e1b22794b400c3fdad43d369db62392b85ad2a0b67b527f9` |
| `synthetic-2026-07-after` | 60 | 483 | `3d94b4934a2acb9a8bd968dca88514bbf07226496b9d65d48ee967f2b2eb82e1` | `7296c1bd8742dcf61d5b7cbae7345ea2dbcc59b83d0a876903c9bce64169561d` |

实际运行 CPU `BAAI/bge-small-zh-v1.5`，revision `7999e1d3359715c523056ef9478215996d62a620`，维度 512。使用已缓存真实权重、Qdrant local 及中文 BM25。重开后校验两份索引。

- Dense、Sparse、Hybrid 各执行 4 次，共 12 次。发布对照 `CG-101/CG-102` 在不同快照命中各自的预期知识版本。历史 `CG-002` 命中历史版本，其 Hybrid 证据资格为 `historical_rule`。
- 角色探针 `CG-089` 的受限版本未进入授权集合、候选或返回结果；越权项目申请抛出 `AccessDenied`。每次返回的分块、来源及资格均与该身份可读的 SQLite 分块匹配。错配快照被 Qdrant 索引拒绝。
- Vanilla RAG 保留对照方法的 ACL 内 Dense 策略，正式规则资格由 Metadata-aware 路径实施。下一阶段 Runtime 应从可信上下文解析项目与历史模式，完成真实澄清与拒绝行为。

## 真实 LLM 与基线

环境检查未发现已配置的 `CONTEXTGUARD_LLM_MODEL` 或 `CONTEXTGUARD_LLM_API_KEY`，工作区无 `.env`。实际执行 `llm-probe` 得到配置错误，未发出供应商请求。中文回答、真实 JSON、Token Usage、线上超时与原生工具能力均待验证。本地 HTTP Mock 覆盖 JSON mode、工具 wire 格式、超时、重试和错误处理。

将 `.env.example` 复制为 `.env` 并在本地设置模型及 API Key。兼容供应商可设置 `CONTEXTGUARD_LLM_BASE_URL`。README 提供加载 `.env` 后的 `llm-probe` 和真实基线命令。接受自由文本的供应商可用 Pydantic 校验 JSON Action Decision；模型建议仍经过 Runtime 授权。

基线使用开发集前 5 题 `CG-089`、`CG-001`、`CG-090`、`CG-074`、`CG-002`。三种方法由同一个 `run_evaluation` 执行，评测器输入包含用例用户身份、时点和快照。RAG 使用真实 BGE 与 Qdrant，文本生成显式标记 Fake，报告模式为 `framework_smoke`。

| 方法 | 逐题记录 | 引用数 | JSONL Trace 事件 | 运行错误 |
| --- | ---: | ---: | ---: | ---: |
| Direct LLM | 5 | 0 | 5 | 0 |
| Vanilla RAG | 5 | 5 | 10 | 0 |
| Metadata-aware RAG | 5 | 5 | 10 | 0 |

输出位于本地忽略目录 `results/phase2-smoke-final/`，含各方法的 `summary.json`、`cases.jsonl`、`cases.csv` 和方法级 JSONL Trace。三种方法在这些观测中均无已检出的未授权检索或披露。替身未提供 Token Usage。逐题报告保留实际的答案、引用和行为判分失败。这次运行仅验收联通，未做固定测试集的 Prompt 调优或正式计分。

## 下一轮接口与所有权

新增 `AgentAction`、`ActionDecision`、`AuthorizedAgentAction`、`ToolResult`、`EvidenceAssessment`、`ContextPackage`、`SessionState`、`AnswerVerification` 与对应 Protocol。动作提议与执行授权分别建模。Runtime 注入 Evidence Engine，两边可独立使用契约替身。接口、输入、输出和失败行为见 [contracts.md](contracts.md)。

| 阶段 | 可写路径 |
| --- | --- |
| Phase 2A | `src/contextguard/harness/runtime/`、`src/contextguard/harness/session/`、`src/contextguard/tools/`、`prompts/runtime/`、`tests/runtime/`、`scripts/runtime/`、`docs/phase2a_runtime.md` |
| Phase 2B | `src/contextguard/harness/evidence/`、`src/contextguard/harness/context/`、`prompts/evidence/`、`tests/evidence/`、`scripts/evidence/`、`docs/phase2b_evidence.md` |
| Phase 2C | `src/contextguard/evaluation/integration/`、`scripts/experiments/`、`tests/experiment_integration/`、`results/baselines/`、`docs/phase2c_baselines.md` |

原定路径全部创建，共 18 个路径，测试核对了同名及父子相交。公共契约、依赖、基础仓储和检索、模型、统一评测核心和固定资产在并行期冻结。每个窗口使用独立 SQLite、Qdrant 和 Trace 路径，实验也使用独立输出目录。本地命令见 [README](../README.md)。

## Git

本地统一集成提交由 `git log --format=%H --diff-filter=A -1 -- docs/phase2_integration.md` 定位。暂存区检查通过，常见凭据模式、数据库路径和模型二进制文件无命中。最大的暂存文件是 70,146 字节的合成知识快照。运行库、索引、环境凭据和本次 Smoke 输出按忽略规则留在本机。Phase 1 的正式资产均为合成资料。未配置远程仓库。
