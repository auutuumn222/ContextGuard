# ContextGuard

**A Knowledge Agent Harness for Dynamic Multi-Project Teams**

面向动态多项目团队的可信知识问答 Agent Harness。

ContextGuard 面向同时维护多个项目的产品与运营团队。目标是让每次问答都遵守项目权限、知识生效时间与版本规则，并把实际支持结论的证据带回给用户。

当前已完成 Phase 2.4 Agent Harness 集成。CLI 支持多轮澄清恢复、项目切换和带引用回答。统一实验入口支持三个基线与 ContextGuard Agent。反馈发布和 Web UI 进入 Phase 3 并行开发。

## 本地验证

需要 Python 3.12 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。默认安装适用于 CPU 开发和离线测试。

```powershell
uv sync --locked
uv run --locked python -c "import contextguard; print(contextguard.__file__)"
uv run --locked pytest
```

首次同步通常需要访问 Python 包索引。离线测试不调用模型服务。可选依赖组为 `retrieval`（Qdrant、BM25 和中文分词）、`embedding`（Sentence Transformers，后续可配置 BGE CPU 编码）和 `web`（FastAPI、Streamlit）。按需通过 `uv sync --locked --extra <group>` 安装。

## 真实模型配置

需要真实调用时，复制 `.env.example` 为本地 `.env` 并填写 ModelScope API Key。V1 固定使用 ModelScope `https://api-inference.modelscope.cn/v1`、`Qwen/Qwen3.5-35B-A3B`、非流式、`CONTEXTGUARD_LLM_CHAT_TEMPLATE_ENABLE_THINKING=false`。CLI 用 JSON 动作，兼容纯文本 JSON。检索使用 CPU BGE。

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

## Windows 启动完整 Agent

在仓库根目录运行。第一次启动会导入两个固定合成快照并构建索引。每个同时运行的进程使用不同的 `--workspace`。

```powershell
$env:PYTHONPATH = Join-Path $PWD '.phase0-tools'
$env:UV_CACHE_DIR = Join-Path $PWD '.uv-cache'
$env:PYTHONIOENCODING = 'utf-8'
python -m uv sync --locked --extra retrieval --extra embedding --extra web
python -m uv run --locked --extra retrieval --extra embedding --extra web --env-file .env python scripts/run_agent.py --identity manager --workspace results/demo-live
```

离线试用显式加 `--offline`，可以省略 `--env-file .env`。离线模式使用 Fake LLM、真实 BGE 和 Qdrant。已缓存模型时可设置 `HF_HUB_OFFLINE=1`。

可输入「补贴是多少钱？」后说明「商家增长项目的单店首单补贴」，继续问「那同一项补贴可申报的履约窗口是多少天？」。也可输入「切换到用户增长项目，首购券面额是多少？」或「商家增长项目在 2026-05-15 当时的近期开店履约门槛是多少单？」。

`/project <ID>` 切换受权项目，`/snapshot <ID>` 切换快照，`/asof <带时区时间>` 设置业务时点，`/reset` 创建新会话，`/quit` 退出。结果显示状态、引用、Token Usage、耗时和脱敏 Trace 摘要。

四方法小规模开发 Pilot 使用 `scripts/experiments/run_baselines.py --run-id <ID> --output results/baselines/<ID> --pilot-case <开发题ID> --max-requests <剩余额度>`，前缀与真实 CLI 相同。续跑传 `--resume` 并复用相同配置。独立 Smoke 使用 `scripts/run_agent.py --smoke <文件>`，可用 `--prior-smoke <已完成记录>` 延续已用次数。

## 开发入口

- [AGENTS.md](AGENTS.md) 说明并行阶段的文件归属和冻结约定。
- [总体架构](docs/architecture.md)、[数据契约](docs/contracts.md) 和 [路线图](docs/roadmap.md) 说明各模块如何衔接。
- [Phase 0 验收记录](docs/phase0_report.md) 和 [开发日志](docs/development_log.md) 记录本阶段的实际验证和设计决策。
- [Phase 2.0 集成验收](docs/phase2_integration.md) 记录真实索引、基线冒烟与下一轮冻结边界。
- [Phase 2.4 Agent Harness 验收](docs/phase2_4_agent_integration.md) 记录实际联测、评分校准和 Phase 3 边界。
