# Phase 3B · Web Demo & Visualization

ContextGuard Knowledge Agent Harness 的本地工作台面向动态多项目团队。四个页面按 [公共契约](contracts.md) 共用服务端模拟身份、项目权限、知识快照与业务查询时点。2026-12-01 在 Windows 上验证。

## 启动

在仓库根目录执行。项目 `.venv` 应包含锁定的 `retrieval`、`embedding` 和 `web` extras。首次加载 BGE 需要模型缓存或网络。

```powershell
# 真实 ModelScope，读取本地 .env
.\scripts\web\start_demo.ps1

# Fake LLM，真实 BGE、SQLite、Qdrant、BM25 和 RRF
.\scripts\web\start_demo.ps1 -Offline

# 独立验证纠错、本人查询和审核
.\scripts\web\start_demo.ps1 -Offline -FakeGovernance -Workspace web-demo-qa
```

- Streamlit 从 [127.0.0.1:8501](http://127.0.0.1:8501) 访问。FastAPI 健康检查位于 [127.0.0.1:8765/health](http://127.0.0.1:8765/health)。
- 启动器检查环境和端口，等 FastAPI 就绪再启动 Streamlit。终端显示地址后可打开浏览器。按 Ctrl+C 关闭两端，FastAPI 等待 Runtime 的受限工作线程，随后释放 Qdrant 和模型 HTTP 客户端。
- `-ApiPort`、`-WebPort` 可更改端口。`-Workspace web-demo-<name>` 在 `results/` 下选择专用工作区。并行启动须使用不同的工作区和端口。使用已缓存的模型时，可先设置 `$env:HF_HUB_OFFLINE = '1'`。
- 真实模式沿用 V1 的 ModelScope、Qwen/Qwen3.5-35B-A3B、非流式、关闭思考和 JSON Action Decision。仅后端加载配置，前端进程环境移除模型配置项。HTTP DTO、健康检查和截图只含公开模型标签。
- 后端通过 SQLite 账本 `results/web-demo-phase3b-budget.sqlite` 在工作区和重启之间累计 Phase 3B 请求。计数在每次供应商 HTTP 尝试前写入，包括失败和兼容回退。`-MaxRequests` 可为同一账本设置 1 至 30 次的累计上限。HTTP 402 或 429 会写入停止状态。真实模式串行处理 Agent 轮次。

## 架构

```mermaid
flowchart LR
    Browser[浏览器] --> UI[Streamlit]
    UI -->|本机 HTTP| API[FastAPI]
    API --> Web[WebApplicationService 适配]
    Web --> App[Application Factory 和 Runtime]
    App --> Store[SQLite 与固定快照]
    App --> Search[CPU BGE · Qdrant · BM25 · RRF]
    App --> LLM[ModelScope 或明确标记的 Fake LLM]
    App --> Trace[JSONL Trace]
    Web --> Gov[GovernanceService 与治理读取适配]
    Web --> Eval[已发布评测报告]
```

Uvicorn 和工厂在同一后端进程内使用一个生命周期。Streamlit 单独运行，rerun 只发送 HTTP 请求。服务端从预定义身份生成 `UserContext`，Streamlit 的服务端会话持有随机令牌。每个令牌绑定独立的 Web 会话所有权。客户端只提交模拟身份标识、项目选择和业务输入。查阅知识和历史时，服务先经原有 Permission Policy 取得候选 ID，再读取对应快照里的记录。健康接口不输出身份凭据。

问答调用冻结的 `AgentApplication.run`，连续轮次使用同一可信会话 ID。澄清保留原查询时点，显式日期沿用 CLI 的日期规则。检索代理原样交回运行结果，并从本轮实际检索与 Trace 交集、签发上下文、核验引文和冲突事件生成证据面板。每次取证再次验证会话所有权、项目和记录 ACL。Trace 只序列化结构化事件，返回前过滤不可见证据 ID。指标来自真实轮次，缺失时显示未记录。

## 页面

| 页面 | 可用行为 |
| --- | --- |
| 知识问答 | 示例问题、同会话追问、项目切换、澄清恢复、历史日期、终止状态和会话重置。点击回答上的引用编号打开证据。Evidence 显示实际文本、来源、版本、时效和核验；Agent Trace 在非流式轮次结束后显示真实步骤和安全错误码。 |
| 知识管理 | 按授权范围显示来源文档、版本记录、分块、项目、时点适用、历史和待确认数量。目录支持项目、主题、状态、版本及标题或正文关键词筛选。版本详情显示生效区间、替代关系、来源、更新时间和正文。快照页列出实际 Dense、Sparse 索引标识。 |
| 反馈与审批 | 回答下可选择反馈类别、填写建议并关联实际证据。个人列表显示状态、提交与审核时间、审核理由。知识负责人可查看权限内的冲突确认和反馈上下文，在测试模式批准或拒绝。候选、回归与发布区域读取已接入的治理查询数据。 |
| 评测中心 | 从固定清单和验证后的数据文件计算合成文档、分割数量和场景分布。浏览服务端发布列表中的报告。方法对比显示可观测指标，逐题失败元数据据报告显示，开发题正文和答案按项目、角色及证据 ACL 裁剪。固定评测题正文不进入 Demo。 |

UI 使用浅色工作区、深蓝页头、统一状态标签和双栏问答。知识目录和方法对比用可滚动表格，场景类别用条形图。问答示例从原始合成知识和开发场景编写。澄清示例适合无起始项目的跨项目经理，权限示例适合商家运营。

## HTTP 接口

除健康检查和模拟身份目录及选择外，接口需要服务端签发的 Bearer 令牌。API 校验输入，业务拒绝、不可见、状态冲突、治理未接入分别返回 403、404、409、503。Agent 业务状态位于问答 DTO 中。

| 路径 | 用途 |
| --- | --- |
| `GET /health`、`GET /identities`、`POST /identities` | 服务就绪、模型/治理模式、预设身份和令牌 |
| `GET /projects`、`GET /snapshots` | 项目范围与按时点、权限计算的快照信息 |
| `POST /sessions`、`DELETE /sessions/{session_id}` | 创建和清除服务端会话 |
| `POST /sessions/{session_id}/chat`、`POST /sessions/{session_id}/clarification` | 新问题与澄清恢复 |
| `GET /sessions/{session_id}/answers/{trace_id}` 及其 `/evidence/{evidence_id}`、`/trace` | 回答、实际证据详情和脱敏运行记录 |
| `GET /knowledge/{snapshot_id}`、`GET /knowledge/{snapshot_id}/{knowledge_id}/history` | 按授权检索目录和版本链 |
| `POST /sessions/{session_id}/feedback`、`GET /feedback/mine` | 通过治理端口提交反馈、查询本人记录 |
| `GET /approvals`、`POST /approvals/{feedback_id}`、`GET /regression/{report_id}` | 审核范围、CAS 审核与授权回归读取 |
| `GET /evaluation`、`GET /evaluation/{report_id}` | 数据集概览及指定发布报告 |

评测发布使用服务端 `CONTEXTGUARD_WEB_REPORTS` 逗号分隔标识，在 `results/baselines/` 下匹配同名目录和固定文件名。默认发布本地 `phase24-pilot`（文件存在时）及已知 `framework-smoke`。支持统一多方法开发产物与通用评测 runner 的报告格式。固定测试或更新正式报告要求实际用例覆盖和真实来源。当前本地只有 Fake Runner 验证和四方法单题 Pilot，正式固定测试集、全开发集与更新回归仍待执行。Pilot 可看到 Agent 的证据不足和 Metadata-aware RAG 的引文缺失。工程测试不计入问答指标。

## 治理接线与 Phase 4

- 正式启动时治理未接入，提交控件禁用，相应 API 返回治理不可用。没有生成候选、回归通过、发布成功或新版问答的模拟记录。
- `-Offline -FakeGovernance` 显式注入 `FakeGovernanceService`，独立验证提交、本人反馈、项目及角色校验、原问题与回答、材料、批准和拒绝。状态只在后端当前进程保存。审核调用冻结的 `FeedbackService.review` 并携带 `expected_updated_at`。快照仍使用固定只读知识资产。
- Phase 4 在工厂生命周期内注入真实 `GovernanceService` 和受权读取适配器。当前公共契约没有反馈列表、原始问答查询、带理由的发布审计、回退详情、问答前后对比与无关项目回归详情的查询 DTO。建议在集成阶段补充查询接口和候选、回归、发布、回退操作的绑定参数。现有 Web 方法保持兼容。验证应覆盖本人查询、项目 ACL、角色隔离、候选不可见、审核 CAS、失败保留旧快照、回退、重新回答和无关项目回归。
- Runtime 没有共享的证据详情和历史日期解析查询端口。Phase 3B 在组合阶段包裹现有 Retriever，并使用工厂相同的日期识别规则。Phase 4 可将带 Trace 绑定的证据观察和明确日期解析暴露为公共辅助接口。验证以真正提供给模型的引文、背景、冲突和授权隔离为准。
- 会话、令牌和问答详情随进程重启失效。清除会话撤销 Web 读取权限，历史脱敏 JSONL Trace 仍保存在对应工作区。模拟身份可以在本机选择，适用合成 Demo。

## 验证与运行记录

离线测试覆盖健康、模拟身份和项目授权、正常问答、多轮、澄清恢复、版本历史、正文筛选、证据与 Trace 的归属、快照索引、反馈审核、模型失败提示、数据集聚合、报告来源标记、会话清除、持久请求预算和 Qdrant 关闭后重开。

```powershell
$env:HF_HUB_OFFLINE = '1'
.venv\Scripts\python.exe -m pytest -q tests/app tests/runtime tests/evidence tests/experiment_integration
```

Phase 3B 单独运行 7 项通过。合并 Runtime、Evidence 和实验集成回归后共 79 项通过。Windows 启动器实际启动了 FastAPI、Streamlit，并阻止了重复使用已监听端口的启动。Ctrl+C 时 Uvicorn 完成 lifespan shutdown，使用同一独立工作区重新启动成功。

### ModelScope 问答

本地真实 Web API 冒烟使用 9 次 HTTP 请求，供应商报告合计 7,498 Token。已归档[冒烟记录](../results/web-demo-live/web-smoke.json)及[结构化 Trace](../results/web-demo-live/agent.trace.jsonl)。随后在 Edge 经 Streamlit 完成常规问答并打开实际引文和 Trace，追加 4 次请求与 3,802 Token。本阶段累计 13/30 次请求、11,300 Token，未收到限流或额度错误。此次启动使用 15 次的累计上限。

| 场景 | 结果 | 请求 | Token | 端到端 | Trace |
| --- | --- | ---: | ---: | ---: | --- |
| 常规知识问答 | answered，核验通过，可读 `m_subsidy-v2` 引文 | 4 | 3,490 | 6.33 s | `0f66ad2b7787473bb36c1adf1700f506` |
| 主动澄清 | needs_clarification | 1 | 443 | 0.81 s | `84896e0af5f34026a18f348e05207abb` |
| 澄清恢复 | answered，核验通过，可读 `m_subsidy-v2` 引文 | 4 | 3,565 | 6.76 s | `3880b2f57964481bb84154f40d413780` |
| 浏览器常规问答 | answered，核验通过，查看了引用与 Trace | 4 | 3,802 | 9.35 s | `f8f146259e80437dba3a3044285ccb13` |

### 浏览器截图

实际运行的 Microsoft Edge 工作台页面。截图只包含合成资料。知识问答和 Trace 来自真实 ModelScope 轮次，评测页显示已有 Pilot 数据，治理页标识 Fake Governance Service。

| 页面 | 截图 |
| --- | --- |
| 知识问答与 Evidence | [01-knowledge-chat.png](../app/screenshots/01-knowledge-chat.png) |
| 知识管理 | [02-knowledge-management.png](../app/screenshots/02-knowledge-management.png) |
| 反馈与审批 | [03-feedback-approval.png](../app/screenshots/03-feedback-approval.png) |
| 评测中心 | [04-evaluation-center.png](../app/screenshots/04-evaluation-center.png) |
| Agent Trace | [05-agent-trace.png](../app/screenshots/05-agent-trace.png) |

## 修改文件

- `app/__init__.py`、`app/api.py`、`app/service.py`、`app/startup.py` 和 `app/launch.py` 管理 API、授权、应用生命周期、模型预算与启动。
- `app/governance.py` 和 `app/reports.py` 提供明确标记的反馈测试替身及发布报告读取。
- `app/ui.py`、`app/workbench.css` 和 `app/screenshots/` 提供四个页面及实运行截图。
- `scripts/web/start_demo.ps1` 提供 Windows 启动入口。
- `tests/app/test_web_demo.py` 验证真实检索资源、HTTP 授权及离线治理场景。
- `docs/phase3b_web.md` 记录运行和验收。
