# ContextGuard 开发约定

所有 Codex 开发窗口开始工作前必须先阅读本文件，以及 `docs/architecture.md`、`docs/contracts.md` 和所属阶段文档（如已存在）。

## 并行开发归属

| 阶段 | 可写路径 |
| --- | --- |
| Phase 1A | `src/contextguard/knowledge/`、`tests/knowledge/`、`scripts/knowledge/`、`docs/phase1a_knowledge.md` |
| Phase 1B | `src/contextguard/retrieval/`、`baselines/`、`tests/retrieval/`、`tests/baselines/`、`scripts/retrieval/`、`docs/phase1b_retrieval.md` |
| Phase 1C | `data/raw/`、`data/knowledge/`、`data/benchmark/`、`src/contextguard/evaluation/`、`tests/evaluation/`、`scripts/evaluation/`、`docs/phase1c_evaluation.md` |

并行期间冻结 Phase 0 公共文件和 `src/contextguard/contracts/`。禁止自行修改公共契约、`pyproject.toml`、`uv.lock`、`AGENTS.md` 或其他窗口负责的路径。需要变更接口、依赖或共享配置时，在所属阶段文档中记录动机、兼容影响、拟议变更和测试计划，由集成阶段处理。

## 工程约定

- 使用 `uv sync --locked` 建立环境，使用 `uv run --locked pytest` 运行测试。知识、检索与评测测试使用各自的 `tmp_path` 创建 SQLite 文件、Qdrant 本地索引及输出目录。并行实验使用独立的运行目录。
- 时间输入必须带时区。评测固定 `as_of`、知识快照与相关配置。保存真实运行结果和失败原因。
- 只使用可信服务端构造的 `UserContext`。检索前由权限策略核准项目、角色和候选记录。历史和待确认知识遵守契约中的证据资格。
- 通过环境配置模型。严禁提交凭据，日志和 Trace 仅写入审查过的可观察摘要。禁止索取或保存隐藏推理。
- 单元测试可以注入 Fake LLM。正式评测拒绝任何含 Fake LLM 来源的运行。
- 禁止未经用户授权推送或发布项目内容。
