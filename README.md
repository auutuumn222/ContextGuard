# ContextGuard

**A Knowledge Agent Harness for Dynamic Multi-Project Teams**

面向动态多项目团队的可信知识问答 Agent Harness。

ContextGuard 面向同时维护多个项目的产品与运营团队。目标是让每次问答都遵守项目权限、知识生效时间与版本规则，并把实际支持结论的证据带回给用户。

当前已完成 Phase 2.0 基础集成。合成知识可发布到 SQLite、建真实 BGE/Qdrant 索引，并由统一评测器调用三种基线。Agent Runtime 和 Evidence Engine 进入下一轮并行开发。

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

## Phase 2.0 本地验收

以下 PowerShell 命令使用 Phase 0 的项目内 uv。使用全局 uv 的环境可去掉前两行，并把 `python -m uv` 换成 `uv`。第一次加载 BGE 需要模型缓存或访问 Hugging Face。

```powershell
$env:PYTHONPATH = Join-Path $PWD '.phase0-tools'
$env:UV_CACHE_DIR = Join-Path $PWD '.uv-cache'
python -m uv sync --locked --extra retrieval --extra embedding
python -m uv run --locked --extra retrieval --extra embedding pytest -q -rs
python -m uv run --locked --extra retrieval --extra embedding python scripts/integration.py check
python -m uv run --locked --extra retrieval --extra embedding python scripts/integration.py init-knowledge
python -m uv run --locked --extra retrieval --extra embedding python scripts/integration.py build-index
python -m uv run --locked --extra retrieval --extra embedding python scripts/integration.py verify
python -m uv run --locked --extra retrieval --extra embedding python scripts/integration.py smoke --offline --output results/dev-smoke-1
```

初始化和索引默认写入 `results/phase2-integration/`。并行运行传入各自的 `--workspace` 和新 `--output`。已有有效索引会按快照、分块和 Embedding 配置校验并重用。重建失败索引使用新的 workspace。可设置 `HF_HUB_OFFLINE=1` 使用已缓存的固定 BGE revision。在真实模型环境运行时，通过 uv 加载 `.env`，并从 smoke 命令移除脚本的 `--offline`。

```powershell
python -m uv run --locked --extra retrieval --extra embedding --env-file .env python scripts/integration.py llm-probe
python -m uv run --locked --extra retrieval --extra embedding --env-file .env python scripts/integration.py smoke --output results/live-dev-smoke-1
```

## 开发入口

- [AGENTS.md](AGENTS.md) 说明并行阶段的文件归属和冻结约定。
- [总体架构](docs/architecture.md)、[数据契约](docs/contracts.md) 和 [路线图](docs/roadmap.md) 说明各模块如何衔接。
- [Phase 0 验收记录](docs/phase0_report.md) 和 [开发日志](docs/development_log.md) 记录本阶段的实际验证和设计决策。
- [Phase 2.0 集成验收](docs/phase2_integration.md) 记录真实索引、基线冒烟与下一轮冻结边界。
