# ContextGuard V1.0 集成验收

2026-12-01 在 Windows 本机用 Microsoft Edge、Streamlit、FastAPI、真实 CPU BGE 和 ModelScope 完成验收。实际问答从 120 元切换到 150 元，又在受控回退后恢复为 120 元。本文记录两次门禁和一次历史查询拒答。固定 60 题、完整开发集及正式 20 题更新回归留待 Phase 5。

## 系统与运行边界

| 调用路径 | 运行行为 |
| --- | --- |
| 浏览器 → Streamlit → FastAPI | 后端签发本机预设身份，校验会话所有者、角色与项目。Streamlit 通过 HTTP 读取数据、证据和实际任务状态。 |
| FastAPI → ServingApplication → AgentApplication | 受理每轮时读取正式指针，固定 SQLite 语料、Qdrant、BM25、Retriever 和 Evidence Engine。Runtime 通过共享会话仓储恢复身份、项目及有效对话历史，快照变化后重新取证。旧引用仍按原轮次和原快照授权。 |
| Agent → Evidence Engine → ModelScope → Trace | Qwen/Qwen3.5-35B-A3B 非流式、关闭思考、JSON 动作及兼容回退。CPU 编码器为 BAAI/bge-small-zh-v1.5。同一持久预算逐次计量问答和候选回归发出的模型请求。 |
| Web → SQLiteGovernance → SnapshotArtifacts | 反馈关联原问题、答复、证据及来源。负责人校验支持材料后审批。候选单独建库建索引，门禁通过后比较交换活动指针，治理事务同时写审计。回退重新校验目标。 |
| Runtime → 确认事项 → 负责人收件箱 | 服务从已授权的本轮证据和结果构建持久事项。保存问题、会话、Trace、项目、原因及状态。同一用户和项目重复遇到同一未解决冲突时关联已有事项。只有存在相应证据且满足策略时才登记。 |

每个演示工作区只有一个 FastAPI 进程持有写锁。每份快照一个索引目录，重叠读者共享进程内的 Qdrant 客户端。活跃读者可在原快照下结束，最后一个租约关闭客户端。模型回归与聊天串行使用模型。SQLite 指针事务只指向已验证的工件；工件文件与治理 SQLite 之间没有跨存储分布式事务。候选失败保留其审计和旧指针，重启时重新打开并验证正式绑定。治理记录跨进程重启持久化，交互聊天会话在进程内保存。

## 浏览器实测

初始和回退快照为 `synthetic-2026-07-before`（57 条、459 块）。已发布快照为 `release-fed1772834e64f43aa378f89642ba72e`（58 条、467 块）。对照取自合成文件 `m_subsidy-v1.md`、`m_subsidy-v2.md` 和 `u_coupon-v1.md`。

| 浏览器操作 | 实际结果 | Trace 或治理记录 |
| --- | --- | --- |
| 当前补贴、查看 Evidence 与 Trace | 120 元，旧版引文 | `24b7d64841604ff88a0a98758c5aec19` |
| 提交纠错并附修订通知，审批前重问 | 仍为 120 元，旧版引文 | 反馈 `75227db8804a48fbb943b7b166c26a6e`，Trace `f9a653b5d376454abd8332ba3a7672fb` |
| 首次审批、候选构建及回归 | 11 项确定性检查通过。真实问答 4/5，新版补贴题两次核验均要求修复，最后返回证据不足。正式指针保持初始值。 | 候选 `release-4a8763220be94a9cb38ec5b0a64f51e0`，报告 `8c4707694fea4daba92a8fa63e14f24f` |
| 网页重新提交、审批及独立全量复核 | 同一份材料，原五道题、原评分和门禁，11 项检查与 5/5 真实问答通过。重审候选建索引 5.64 秒，门禁 29.17 秒。第一次门禁 31.91 秒。 | 报告 `314fa7a1e90145619065437dfa9bcdd7`，发布审计 `89302ce7d46440c39bfbe64b0927971b` |
| 发布后回到原会话 | 同一会话发布前为 120 元，发布后为 150 元。两条引用均指向新版。 | 发布前 `54f0f22184ae429e80de2c44e0222161`，发布后 `a0607c9fddda4a658e03246b66b80e2e` |
| 新建会话 | 150 元，同样的新版分块 | `0a8d59b533af43989cabf9135b225d92` |
| 发布后查询 2026-07-13 | 原会话首次返回证据不足；单独会话在相同正式快照查到 120 元并引用旧版。两次门禁的历史题也通过。 | 拒答 `cb4d884e153344cfb46190a5fccbcbaa`，成功 `c1d7dbaf64604e34ac911666ff24e85a` |
| 用户增长项目首购券 | 20 元，引用用户增长项目原记录 | `51469b801fe649d8a58d28171cfadc24` |
| 负责人执行回退，重新问答 | 120 元，初始快照及旧版引文 | 回退审计 `7ad90c0ebfb845d1b75e930cdb22ed6d`，Trace `bf6a343bd348441fbef815d83d053a8d` |
| 达人营销有效内容门槛冲突 | 返回 needs_confirmation，负责人页面显示未解决事项和关联证据 | 确认 `19a38f8b21454a368d0183e03e813849`，反馈 `c82bc5d5060d41e4b90b252f0b7e4f59`，Trace `7e034c2a04c84b29ab20583bf4575fd4` |
| 模糊问题后补充项目 | 网页要求澄清，补充商家增长和具体规则后，同会话查到 120 元及旧版引文 | `eff7552f10e543a7ad281afb0ea88666`，`08da641d7b2247f4b7807fb90113a7e1` |

**实际引用分块**

| 来源 | Evidence ID |
| --- | --- |
| m_subsidy-v1 | `ev-c335a3b3f3b1b106cabb5a38239db3a5721d832b22d0c75bb93a7f3ccc88d03e` |
| m_subsidy-v2 | `ev-e3d5fa86807e1171859e1eb9303d1e176cd52d9dd68fab1402c93edf17db372c`、`ev-b3020753b4e5e2971e4c7ac16608c44f4a761c8df5402805dc496a38782d1511` |
| u_coupon-v1 | `ev-9c364f9fe327754f173aac987404d73edc469c1edded897366bf44b6abf97ab3` |

## 权限、失败保护与恢复

受限模拟用户直接调用真实 API 两次。其他项目知识、他人反馈、审批、发布和回退均返回 403，他人会话 Evidence 和 Trace 均返回 404。固定数据目录没有参与写入。重复反馈、状态冲突、候选不可见、竞争发布、索引损坏、在途旧读者、发布后重启和回退后重启有离线工程测试覆盖。故障注入覆盖模型超时和 HTTP 429。历史 Phase 3A 首轮因脚本选错对照附件而失败，本次首轮因候选回答未通过核验而失败，两份原始记录均保留。

## 测试、模型用量与耗时

集成前全仓 205 项通过、0 失败、0 跳过，104.48 秒。集成后先通过 207 项，再加入超时和 429 的门禁故障注入用例。最终完整套件 **209 项通过、0 失败、0 跳过，119.13 秒**。前后均使用锁定的 retrieval、embedding、web extras 执行。Windows 一键入口对同一已回退工作区连续启动两次，健康检查均读到初始快照和 86 次的原账本。两次发送控制台 Ctrl+C，启动器均以 0 退出，Uvicorn 记录 lifespan 关闭完成，两个端口均已释放，下次可正常重开 Qdrant。

问答及两次候选回归累计 **86/100 次**，供应商报告输入 69,096、输出 7,377、合计 **76,473 tokens**，86 次均有用量。逐次 HTTP 账本与模型事件数量一致，观察到 0 次传输失败、0 次 HTTP 重试。两次无效动作提议和答案修复包含在上述成本中。模型调用耗时合计 120.30 秒，22 轮从首个到末个 Trace 事件的时间累计 124.63 秒，中位数 5.76 秒。网页初次问答 5.76 秒，原会话发布后问答 7.72 秒，回退后问答 5.23 秒。这些耗时排除了人工操作、浏览器等待和冷启动。

## 本机运行与截图

```powershell
.\scripts\web\start_demo.ps1 -Workspace web-demo-phase4-v1 -MaxRequests 100
```

打开 `http://127.0.0.1:8501`，后端健康检查为 `http://127.0.0.1:8765/health`。上述工作区保留回退后的正式状态及历史审计；新名称创建独立业务副本。当前仓库的 Phase 4 模型预算跨工作区共享，余 14 次。参见[中文演示指南](demo_guide.md)。

截图为实际 Edge 页面。表内路径均相对 `results/phase4-browser/`，运行目录仅保存在本机。

| 内容 | 文件 |
| --- | --- |
| 问答、旧版证据、Agent Trace | `live/01-chat-before.png`、`live/02-evidence.png`、`live/03-trace.png` |
| 提交记录、我的反馈、审批、候选、失败门禁 | `live/04-feedback-submitted.png`、`live/05-own-feedback.png`、`live/06-review.png`、`live/07-candidate.png`、`live/08-regression.png` |
| 成功门禁、原会话发布后回答 | `live-review2/08-regression.png`、`live-review2/09-published-answer.png` |
| 历史规则、无关项目、版本管理、评测中心 | `live-finish/10-historical.png`、`live-finish/11-unrelated.png`、`live-review-pages/02-knowledge.png`、`live-review-pages/01-evaluation.png` |
| 重启后从持久记录查看已通过门禁、回退和本人反馈 | `live-review-pages/03-reviewed-gate.png`、`live-review-pages/05-my-feedback.png` |
| 回退审计、回退后的新问答 | `live-finish/14-rollback-audit.png`、`live-finish/19-rollback-verified.png` |
| 冲突答复及持久事项、主动澄清及恢复 | `live-finish/16-conflict.png`、`live-finish/17-confirmation-inbox.png`、`live-finish/18-clarification.png`、`live-finish/clarification_reply.png` |

各子目录的 `browser-events.jsonl` 保存浏览器检查点。`results/web-demo-phase4-v1/` 下的 `agent.trace.jsonl`、`regression-turns.jsonl` 和治理数据库可按表中 ID 对照。回退之后页面曾短暂恢复上次聊天；只有已取得新 Trace 的 `19-rollback-verified.png` 被用作回退问答验收凭证。

## 发布范围

V1 面向本机演示，使用服务端预定义模拟身份。网页提供已登记并校验的合成修订通知，当前引导的可发布示例是商家首单补贴。重复补检、历史问答拒答、引文支持判断、调用成本和延迟进入 [Phase 5](phase5_backlog.md)。Phase 2.4 的单题 Pilot 质量门槛未通过，正式 Benchmark 待评测。

集成基线为 `v0.9.0-alpha`（`d481b3c730e3bbf1e194b279069d4e76582c8ad6`）。本地正式发行提交可通过 `git rev-parse 'v1.0.0^{commit}'` 查询。Git HTTPS 的远程引用查询遭遇 TLS 连接重置。另经 GitHub 只读接口核实，origin 对应私有仓库，仓库只读封存标志为 false，远端 main 和历史标签均解析到上述基线。V1 保存在本地，未推送。
