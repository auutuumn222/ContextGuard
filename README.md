# ContextGuard

**A Knowledge Agent Harness for Dynamic Multi-Project Teams**

面向动态多项目团队的可信知识问答 Agent Harness。

ContextGuard 面向同时维护多个项目的产品与运营团队。目标是让每次问答都遵守项目权限、知识生效时间与版本规则，并把实际支持结论的证据带回给用户。

Phase 4 将真实知识治理接入 Web 工作台。发布与回退通过同一后端生效，原有对话在下一轮使用当前正式快照。`v0.9.0-alpha` 保留为 Phase 4 集成前归档。发布结果和验收范围见 [Phase 4 验收报告](docs/phase4_v1_release.md)。

## 项目展示站

Phase 4.1 的静态展示站位于 `site/`，提供交互架构、六个预设演示、真实工作台截图和 V1 验证结果。问答使用已审查的运行记录，知识更新按钮驱动浏览器内的流程演示。完整 Agent 的启动方式见下方 Web Demo。

```powershell
python -m http.server 8000 --bind 127.0.0.1 --directory site
```

打开 [在线展示站](https://auutuumn222.github.io/ContextGuard/) 或 [本地展示站](http://127.0.0.1:8000/)。数据来源、审查范围和部署方式见 [Phase 4.1 交付记录](docs/phase4_1_pages.md)。

## 架构与技术栈

```mermaid
flowchart LR
    CLI[CLI] --> Runtime[Agent Runtime]
    UI[Streamlit] --> API[FastAPI]
    API --> Runtime
    Runtime --> ACL[项目与角色授权]
    ACL --> Search[BGE · Qdrant · BM25 · RRF]
    Search --> Evidence[Evidence Engine]
    Evidence --> Context[Context Builder]
    Context --> LLM[OpenAI-compatible LLM]
    LLM --> Verify[Answer Verification]
    Runtime --> Trace[结构化 JSONL Trace]
    Governance[反馈 · 审批 · 回归 · 发布 · 回退] --> Snapshots[SQLite 知识快照]
    Snapshots --> ACL
    Evaluation[evaluator_v2] --> Runtime
    Evaluation --> Baselines[Direct LLM · Vanilla RAG · Metadata-aware RAG]
```

- **时态与权限**。服务端绑定可信身份、项目、角色、知识快照及查询时点，先核准候选再检索。当前、历史及待确认知识各有证据资格。
- **混合检索与回答核验**。CPU BGE 和 Qdrant local 负责向量检索，中文 BM25 负责关键词检索，RRF 合并排序。Evidence Engine 检查证据充分性及冲突，Context Builder 组装授权上下文，Answer Verification 核验引文与主张。
- **有限步 Agent Runtime**。支持多轮澄清、项目切换、补检索、人工确认和带引用回答。模型动作通过策略校验，Trace 记录可观察动作和结果。
- **工程栈**。Python 3.12、uv、Pydantic、HTTPX、SQLite、Sentence Transformers、FastAPI、Streamlit 和 pytest。

## 项目目录

| 路径 | 内容 |
| --- | --- |
| `src/contextguard/` | 契约、知识仓储、检索、Runtime、证据与上下文、治理、评测 |
| `app/` | FastAPI、Streamlit、Web 启动器及已审查的 Demo 截图 |
| `baselines/`、`prompts/`、`configs/` | 基线、提示词及配置模板 |
| `data/raw/`、`data/knowledge/` | 60 份虚构业务文档和固定合成知识快照 |
| `data/benchmark/` | 120 道合成题，40 道开发题、60 道固定测试题、20 道更新回归题 |
| `scripts/`、`tests/` | 启动、实验、反馈演示及自动化测试 |
| `docs/`、`results/` | 技术与阶段文档、按文件归档的实验结果 |

## 本地验证

需要 Python 3.12 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。默认安装适用于 CPU 开发和离线测试。

```powershell
uv sync --locked
uv run --locked python -c "import contextguard; print(contextguard.__file__)"
uv run --locked pytest
```

首次同步通常需要访问 Python 包索引。离线测试不调用模型服务。可选依赖组为 `retrieval`（Qdrant、BM25 和中文分词）、`embedding`（Sentence Transformers，后续可配置 BGE CPU 编码）和 `web`（FastAPI、Streamlit）。按需通过 `uv sync --locked --extra <group>` 安装。

## 真实模型配置

需要真实调用时，复制 `.env.example` 为本地 `.env`，通过 `CONTEXTGUARD_LLM_API_KEY` 配置模型凭据。`CONTEXTGUARD_LLM_BASE_URL` 与 `CONTEXTGUARD_LLM_MODEL` 分别配置服务地址与模型。已验证的配置使用 ModelScope `https://api-inference.modelscope.cn/v1`、`Qwen/Qwen3.5-35B-A3B`、非流式、`CONTEXTGUARD_LLM_CHAT_TEMPLATE_ENABLE_THINKING=false`。CLI 用 JSON 动作，兼容纯文本 JSON。检索使用 CPU BGE。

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
uv sync --locked --extra retrieval --extra embedding --extra web
uv run --locked --extra retrieval --extra embedding --env-file .env python scripts/run_agent.py --identity manager --workspace results/demo-live
```

已有项目内 uv 的 Windows 环境也可使用以下命令。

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

## Web Demo

在仓库根目录执行。先同步 `retrieval`、`embedding` 和 `web` 可选依赖。三个命令分别启动真实模型、离线问答和反馈审批测试模式。

```powershell
.\scripts\web\start_demo.ps1 -Workspace web-demo-my-release
.\scripts\web\start_demo.ps1 -Offline
.\scripts\web\start_demo.ps1 -Offline -FakeGovernance -Workspace web-demo-qa
```

默认 Streamlit 地址为 `http://127.0.0.1:8501`，FastAPI 健康检查为 `http://127.0.0.1:8765/health`。Web 包含知识问答、知识管理、反馈与审批及评测中心。启动参数、模式和截图见 [Phase 3B 验收](docs/phase3b_web.md)。

真实模式从本地 `.env` 加载模型配置。每个并行后端使用不同的工作区和端口。换一个新的 `web-demo-*` 工作区即可从初始知识重新演示。使用同名工作区可恢复正式快照与治理状态。按 Ctrl+C 关闭。[网页操作指南](docs/demo_guide.md)

## 知识反馈与更新

用户提交纠错并关联答复、Trace 和支持材料。知识负责人生成提案并人工审批，治理服务在私有分支构建候选快照和向量索引。候选通过确定性检查和真实 Agent 问答回归后，发布者切换服务指针。回退时重新核验并恢复已验收快照，审批、发布和回退均留审计事件。真实闭环可通过 [Phase 3A CLI](docs/phase3a_feedback.md#powershell-cli) 独立复现。

## 测试与评测

```powershell
uv run --locked --extra retrieval --extra embedding --extra web pytest -q -rs
uv run --locked --extra retrieval --extra embedding --env-file .env python scripts/experiments/run_baselines.py --run-id pilot-dev --output results/baselines/pilot-dev --pilot-case CG-001 --max-requests 20
```

统一实验入口支持 Direct LLM、Vanilla RAG、Metadata-aware RAG 和 ContextGuard Agent Harness。`evaluator_v2` 分别记录答案、时态、证据引用与支持度、行为、路由和权限。开发 Pilot 使用独立输出目录。固定测试和更新回归保留独立题集，正式评测要求真实模型来源。实验参数见 [Phase 2C](docs/phase2c_baselines.md) 和 [Phase 2.4](docs/phase2_4_agent_integration.md)。

## 已有真实验证

| 范围 | 已观察结果 |
| --- | --- |
| 模型兼容与 Agent | 已归档 ModelScope 能力探针和带引用问答、澄清及治理场景的真实 Smoke 记录。见 [Phase 2.3](docs/phase2_3_llm_integration.md) 和 [Phase 2.4](docs/phase2_4_agent_integration.md)。 |
| 四方法开发 Pilot | 同一开发题比较四种方法。记录保留 Agent 的证据不足状态和 Metadata-aware RAG 的引文缺失。详见 [单题 Pilot 报告](results/baselines/phase24-pilot/summary.json)。 |
| 治理闭环 | 合成商家规则待审批时为 120 元，发布后为 150 元，回退后恢复 120 元。历史规则仍为 120 元，无关项目结果为 20 元。见 [真实治理报告](results/regression/phase3a-live-20261201/report.json)。 |
| Web Smoke | 真实模型完成 API 问答和澄清恢复，浏览器问答可查看实际引用与 Trace。见 [Web 运行记录](results/web-demo-live/web-smoke.json) 和 [浏览器验证](docs/phase3b_web.md#modelscope-问答)。 |
| 工程测试 | Phase 4 集成前 205 项通过，集成后 209 项通过，均无跳过。 |

## 当前限制

- Web 使用服务端模拟身份，只用于本地合成演示。可显式启动 Fake Governance 测试模式。真实发布门禁要求真实 Agent 回归。
- 真实结果覆盖特定合成场景、Smoke 和单题开发 Pilot。正式全评测、固定测试集及正式更新回归尚未执行，当前没有正式问答准确率。
- Qdrant local 由单进程持有。并行运行须独立工作区，Web 模拟身份和会话在进程重启后需要重新选择。

## 开发入口

- [AGENTS.md](AGENTS.md) 说明并行阶段的文件归属和冻结约定。
- [总体架构](docs/architecture.md)、[数据契约](docs/contracts.md) 和 [路线图](docs/roadmap.md) 说明各模块如何衔接。
- [Phase 0 验收记录](docs/phase0_report.md) 和 [开发日志](docs/development_log.md) 记录本阶段的实际验证和设计决策。
- [Phase 2.0 集成验收](docs/phase2_integration.md) 记录真实索引、基线冒烟与下一轮冻结边界。
- [Phase 2.4 Agent Harness 验收](docs/phase2_4_agent_integration.md) 记录实际联测、评分校准和 Phase 3 边界。
- [Phase 3A 治理验收](docs/phase3a_feedback.md) 和 [Phase 3B Web 验收](docs/phase3b_web.md) 记录两条开发线的成果、实际运行及待集成边界。
