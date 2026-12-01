# ContextGuard

**A Knowledge Agent Harness for Dynamic Multi-Project Teams**

面向动态多项目团队的可信知识问答 Agent Harness。

ContextGuard 面向同时维护多个项目的产品与运营团队。目标是让每次问答都遵守项目权限、知识生效时间与版本规则，并把实际支持结论的证据带回给用户。

当前交付 Phase 0 的 Python 工程、共享契约、LLM 适配层和 JSONL Trace。后续阶段将实现知识仓储、混合检索、问答编排、反馈审批、评测和 Web Demo。

## 本地验证

需要 Python 3.12 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。默认安装适用于 CPU 开发和离线测试。

```powershell
uv sync --locked
uv run --locked python -c "import contextguard; print(contextguard.__file__)"
uv run --locked pytest
```

首次同步通常需要访问 Python 包索引。离线测试不调用模型服务。可选依赖组为 `retrieval`（Qdrant、BM25 和中文分词）、`embedding`（Sentence Transformers，后续可配置 BGE CPU 编码）和 `web`（FastAPI、Streamlit）。按需通过 `uv sync --locked --extra <group>` 安装。

## 真实模型配置

需要真实调用时，复制 `.env.example` 为 `.env`，填写 `CONTEXTGUARD_LLM_MODEL` 和 `CONTEXTGUARD_LLM_API_KEY`。其他配置项见模板。模型和 API Key 由实际供应商提供。若在 shell 中已设置这些变量，可直接通过 Python 启动。

```powershell
uv run --locked --env-file .env python
```

```python
from contextguard.contracts import ChatMessage, LLMRequest
from contextguard.models import LLMSettings, OpenAICompatibleLLMProvider

request = LLMRequest(messages=(ChatMessage(role="user", content="请用一句话打招呼。"),))
with OpenAICompatibleLLMProvider(LLMSettings.from_env()) as provider:
    response = provider.complete(request)
    print(response.content)
```

## 开发入口

- [AGENTS.md](AGENTS.md) 说明并行阶段的文件归属和冻结约定。
- [总体架构](docs/architecture.md)、[数据契约](docs/contracts.md) 和 [路线图](docs/roadmap.md) 说明各模块如何衔接。
- [Phase 0 验收记录](docs/phase0_report.md) 和 [开发日志](docs/development_log.md) 记录本阶段的实际验证和设计决策。
