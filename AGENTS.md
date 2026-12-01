# ContextGuard 开发约定

所有 Codex 开发窗口开始工作前必须先阅读本文件，以及 `docs/architecture.md`、`docs/contracts.md` 和所属阶段文档（如已存在）。

## 历史归属（Phase 1，已集成）

| 阶段 | 可写路径 |
| --- | --- |
| Phase 1A | `src/contextguard/knowledge/`、`tests/knowledge/`、`scripts/knowledge/`、`docs/phase1a_knowledge.md` |
| Phase 1B | `src/contextguard/retrieval/`、`baselines/`、`tests/retrieval/`、`tests/baselines/`、`scripts/retrieval/`、`docs/phase1b_retrieval.md` |
| Phase 1C | `data/raw/`、`data/knowledge/`、`data/benchmark/`、`src/contextguard/evaluation/`、`tests/evaluation/`、`scripts/evaluation/`、`docs/phase1c_evaluation.md` |

## 历史归属（Phase 2，已集成）

| 阶段 | 可写路径 |
| --- | --- |
| Phase 2A | `src/contextguard/harness/runtime/`、`src/contextguard/harness/session/`、`src/contextguard/tools/`、`prompts/runtime/`、`tests/runtime/`、`scripts/runtime/`、`docs/phase2a_runtime.md` |
| Phase 2B | `src/contextguard/harness/evidence/`、`src/contextguard/harness/context/`、`prompts/evidence/`、`tests/evidence/`、`scripts/evidence/`、`docs/phase2b_evidence.md` |
| Phase 2C | `src/contextguard/evaluation/integration/`、`scripts/experiments/`、`tests/experiment_integration/`、`results/baselines/`、`docs/phase2c_baselines.md` |

## 历史归属（Phase 3，统一集成阶段可跨模块修改）

| 阶段 | 可写路径 |
| --- | --- |
| Phase 3A | `src/contextguard/feedback/`、`tests/feedback/`、`scripts/feedback/`、`results/regression/`、`docs/phase3a_feedback.md` |
| Phase 3B | `app/`、`tests/app/`、`scripts/web/`、`docs/phase3b_web.md` |

并行期间冻结公共契约、`pyproject.toml`、`uv.lock`、`AGENTS.md`、基础知识仓储和检索模块、模型、公共评测框架与固定数据。各窗口仅修改其归属路径。需要变更公共文件时，在所属阶段文档中记录动机、兼容影响、拟议变更和测试计划，交由集成阶段处理。

Runtime 与 Evidence Engine 通过公共 Protocol 和依赖注入组合。双方测试可各自注入替身，禁止直接导入对方尚未完成的实现。

Phase 3 并行期间同时冻结 `application.py`、Runtime 与 Evidence Engine。3A 通过治理、快照发布契约开发，3B 通过 Web 服务契约开发，可显式注入 Fake Governance Service。二者使用独立 SQLite、索引和输出路径。各进程不得打开相同的 Qdrant local 目录。

## Phase 4 集成与发布

由统一窗口接线和验收。固定知识与评测数据只读。后端以独立工作区持有 SQLite、Qdrant、治理状态和 Trace。Streamlit 只调用本地 API。问答与候选回归透过同一 HTTP 请求账本计数。只在完整浏览器闭环、离线回归和安全审查通过时创建正式 V1 tag。提交后由用户决定是否推送。

## 工程约定

- Windows 可令 `PYTHONPATH` 指向项目的 `.phase0-tools`，然后使用 `python -m uv`。完整环境同步和测试命令见 README。
- 窗口分别运行 `pytest tests/runtime`、`pytest tests/evidence`、`pytest tests/experiment_integration`。测试在各自的 `tmp_path` 中创建 SQLite、Qdrant 和 Trace。每个进程或实验使用独立的可写运行目录。固定数据目录只读，实验库使用独立副本，禁止修改已验收的知识快照。
- 时间输入必须带时区。评测固定 `as_of`、知识快照与相关配置。保存真实运行结果和失败原因。
- 只使用可信服务端构造的 `UserContext`。检索前由权限策略核准项目、角色和候选记录。历史和待确认知识遵守契约中的证据资格。
- 通过环境配置模型。严禁提交凭据，日志和 Trace 仅写入审查过的可观察摘要。禁止索取或保存隐藏推理。
- 单元测试可以注入 Fake LLM。正式评测拒绝任何含 Fake LLM 来源的运行。
- 禁止未经用户授权推送或发布项目内容。
