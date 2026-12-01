# ContextGuard

「新商家完成首单后，单店补贴是多少？」

这句话在演示里问了好几次。修订刚提交时，答案还是 **120 元**。负责人审批、跑完回归并发布后，回到同一个聊天窗口再问，答案变成了 **150 元**，引用也换成了新通知。按日期问 7 月 13 日的规则，还能查到旧版。回退后再问当前规则，答案恢复成 **120 元**。

ContextGuard 是给同时负责多个项目的产品和运营团队做的知识问答工具。团队里的同事可以直接问业务规则，顺手点开引用核对原文。遇到项目说不清、资料不够或规则打架时，系统会视情况追问、说明证据不足，或者请负责人确认。

V1.0 的真实浏览器演示用合成业务资料走完了这套流程。验收报告也保留了被门禁拦下的首轮回归，以及一次返回「证据不足」的历史查询。[V1.0 验收记录](docs/phase4_v1_release.md)

## Web Demo

想先看看问答页面，可以在 Windows PowerShell 里从仓库根目录运行下面两行。需要 Python 3.12 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。第一次加载 BGE 时需要已有缓存，或能访问 Hugging Face。

```powershell
uv sync --locked --extra retrieval --extra embedding --extra web
.\scripts\web\start_demo.ps1 -Offline -Workspace web-demo-first-look
```

打开 [本地工作台](http://127.0.0.1:8501)，选「跨项目经理」，把开头的问题贴进去。点回答下方的引用可以看原始片段，切到 **Agent Trace** 可以看这轮问答是怎么找资料和核验答案的。离线问答使用 Fake LLM，检索使用本地 BGE 和 Qdrant。

想亲手走一遍纠错、审批和发布，先按[真实模型配置](#真实模型配置)填写本地 `.env`，再用下面的第一条命令。第二条适合离线试用模拟审批界面。

```powershell
.\scripts\web\start_demo.ps1 -Workspace web-demo-my-release
.\scripts\web\start_demo.ps1 -Offline -FakeGovernance -Workspace web-demo-qa
```

按 Ctrl+C 关闭。下次用同一个名字启动，还能看原来的治理记录和生效快照。想从头演示就换个新的 `web-demo-*` 名称。需要同时运行多个后端时，用不同的工作区和端口。[逐步演示指南](docs/demo_guide.md) · [后端健康检查](http://127.0.0.1:8765/health)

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

- **先确定能查哪些资料。** 服务端根据身份、项目、角色和查询时间筛选候选。已生效的规则、历史版本和待确认的资料，各有自己的取证规则。
- **找到资料后，还要核验答案。** 向量检索用 CPU BGE 和 Qdrant，关键词检索用中文 BM25，两路结果通过 RRF 合并。Evidence Engine 检查证据是否够用、有无冲突，回答生成后再核对引文是否支持结论。
- **把关键步骤留在 Trace 里。** Agent 可以追问、切项目、补找证据或请人确认。Runtime 校验模型提议的动作，并记录实际执行的步骤和结果。

Web 工作台用 FastAPI 和 Streamlit，知识和治理记录存于 SQLite。[总体架构](docs/architecture.md) · [数据契约](docs/contracts.md)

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

第一次配置时，把 `.env.example` 复制成 `.env`，填上你自己的 `CONTEXTGUARD_LLM_API_KEY`。模板里的地址和模型已经填好，验收用的是 ModelScope 的 `https://api-inference.modelscope.cn/v1` 和 `Qwen/Qwen3.5-35B-A3B`。需要改这两项时，分别设置 `CONTEXTGUARD_LLM_BASE_URL` 和 `CONTEXTGUARD_LLM_MODEL`。

演示使用非流式请求，`CONTEXTGUARD_LLM_CHAT_TEMPLATE_ENABLE_THINKING=false`。CLI 使用 JSON 动作，也兼容纯文本 JSON。想单独确认模型能连通，可以先发一句简单问候。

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

## 从头检查知识库和索引

如果你想单独跑知识导入、索引构建和冒烟测试，可以按下面的顺序执行。命令沿用项目内的 uv。已经安装全局 uv 的话，省略前两行，把 `python -m uv` 换成 `uv`。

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

## 知识反馈与更新

如果发现回答用的是过期规则，可以直接在那条回答下提交纠错。负责人能看到原问题、回答、Trace 和支持材料，再决定是否审批。批准后，系统为候选版本单独构建快照和索引。

候选要通过规则检查和真实问答回归，才能发布给查询端。如果发布后需要回退，系统会重新核验并恢复上一份已验收的快照。审批、发布和回退都有审计记录。也可以从命令行跑完整流程。[治理 CLI](docs/phase3a_feedback.md#powershell-cli)

## 测试与评测

```powershell
uv run --locked --extra retrieval --extra embedding --extra web pytest -q -rs
uv run --locked --extra retrieval --extra embedding --env-file .env python scripts/experiments/run_baselines.py --run-id pilot-dev --output results/baselines/pilot-dev --pilot-case CG-001 --max-requests 20
```

统一实验入口支持 Direct LLM、Vanilla RAG、Metadata-aware RAG 和 ContextGuard Agent Harness。`evaluator_v2` 分别记录答案、时态、证据引用与支持度、行为、路由和权限。开发 Pilot 使用独立输出目录。固定测试和更新回归保留独立题集，正式评测要求真实模型来源。实验参数见 [Phase 2C](docs/phase2c_baselines.md) 和 [Phase 2.4](docs/phase2_4_agent_integration.md)。

## 目前跑到了哪一步

| 范围 | 实际跑过的内容 |
| --- | --- |
| V1.0 浏览器演示 | 问答、纠错、审批、回归、发布和回退。首轮回归拦下了未通过核验的新版回答，重新审批后的五道真实问答回归全部通过。[V1.0 验收](docs/phase4_v1_release.md) |
| 单题开发对比 | 用同一道开发题对比四种方法。Agent 返回证据不足，Metadata-aware RAG 的回答缺少可核对的引文。[单题 Pilot 报告](results/baselines/phase24-pilot/summary.json) |
| 早期独立验证 | 已验证 ModelScope 接口、治理命令行闭环和 Web 问答及澄清恢复。[模型联测](docs/phase2_3_llm_integration.md) · [治理报告](results/regression/phase3a-live-20261201/report.json) · [Web 运行记录](results/web-demo-live/web-smoke.json) |
| 工程测试 | Phase 4 集成前 205 项通过，集成后 209 项通过，两次均无跳过。 |

## 当前限制

- 网页里的角色是本地演示用的预设身份。正式发布仍需要经过真实 Agent 问答回归。
- 目前的真机结果来自合成场景、冒烟测试和一个开发题。完整开发集、60 道固定测试题和 20 道正式更新回归题都留待 Phase 5，正式问答准确率尚未测定。
- Qdrant local 由单进程持有，并行运行请用各自的工作区。重启后可以查看治理记录，聊天会话需要重新建立。

## 开发入口

- [AGENTS.md](AGENTS.md) 说明并行阶段的文件归属和冻结约定。
- [总体架构](docs/architecture.md)、[数据契约](docs/contracts.md) 和 [路线图](docs/roadmap.md) 说明各模块如何衔接。
- [Phase 0 验收记录](docs/phase0_report.md) 和 [开发日志](docs/development_log.md) 记录本阶段的实际验证和设计决策。
- [Phase 2.0 集成验收](docs/phase2_integration.md) 记录真实索引、基线冒烟与下一轮冻结边界。
- [Phase 2.4 Agent Harness 验收](docs/phase2_4_agent_integration.md) 记录实际联测、评分校准和 Phase 3 边界。
- [Phase 3A 治理验收](docs/phase3a_feedback.md) 和 [Phase 3B Web 验收](docs/phase3b_web.md) 记录两条开发线的成果、实际运行及待集成边界。
