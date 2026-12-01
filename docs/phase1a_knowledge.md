# Phase 1A 知识治理

## 已完成功能

- 接入 UTF-8 Markdown、TXT 和 JSON。解析显式元数据，校验 Phase 0 知识记录，统一换行和 Unicode NFC，清理行尾空白，按标题和段落切块并保留 Markdown 围栏块。
- 生成稳定的文档、版本和分块 ID。按内容 SHA-256 共享文本和分块存储。内容相同的独立记录保留各自的来源、权限和版本。
- 使用 SQLite 保存不可变快照，按 ID、知识空间和主题读取记录，查询当前有效版本、指定时点有效版本、完整版本链及待确认记录。
- 针对服务端身份签发绑定快照的候选集合。按授权集合读取分块，并返回符合 Phase 0 契约的证据资格。
- 原子发布新版本、结束旧规则的有效期、调整已发布规则的区间及撤销版本。旧快照和完整版本链保留审计与回退所需的信息。

## 数据库设计

| 表 | 主键及用途 |
| --- | --- |
| `snapshots` | 自增顺序使用 SQLite 整数主键 `revision`，对外使用唯一的 `snapshot_id`。初始化时创建空快照。 |
| `knowledge_revisions` | `(knowledge_id, revision)` 唯一。每次发布只追加实际变更的版本修订。按快照读取各版本在该快照之前的最新修订。`revision` 另有索引。 |
| `contents` | SHA-256 内容哈希为主键，存放文本。 |
| `chunks` | `(content_hash, ordinal)` 为主键，保存写入时生成的分块和顺序。 |
| `operations` | `operation_id` 为主键，保存规范化载荷哈希、新快照和提交的版本 ID。原载荷重放返回首个结果，载荷变更抛出 `WriteConflict`。 |
| `file_imports` | `knowledge_id` 为主键，保存文件首次接入的语义指纹，用于识别跨操作的文件重导。 |

发布使用 `BEGIN IMMEDIATE` 串行化写入，启用 SQLite 外键约束。版本校验、内容、分块、快照和操作回执在同一事务内完成。事务失败时全部回滚，可重试原操作。纯重导或相同记录重写保留当前快照。调用者可传入 `expected_snapshot_id` 做比较并交换，操作重放在比较之前处理。公开的快照 ID 在单个数据库的生命周期内保持稳定。重建数据库会生成新的快照 ID。

## 公开接口

| 接口 | 用途 |
| --- | --- |
| `parse_document(path, recorded_at=...)` | 单文件解析，返回 `KnowledgeRecord`，文件错误使用带错误码和已知字段名的 `DocumentError`。 |
| `DocumentIngestionService.ingest(request, expected_snapshot_id=...)` | 实现 `KnowledgeIngestionService`，检查操作者后原子发布 `IngestionRequest`。额外的可选快照参数用于并发控制。 |
| `DocumentIngestionService.ingest_files(paths, operation_id=..., actor=..., recorded_at=...)` | 接入本地文件，返回 `FileIngestionReport`。报告中的 `quarantined` 包含文件路径、错误码和可定位的字段名。已通过解析及 ACL 检查的文件作为一个批次发布。 |
| `SQLiteKnowledgeRepository.get`、`list_records`、`apply` | 实现 `KnowledgeRepository`，提供可信环境下的快照读取和原子发布。 |
| `latest_snapshot_id`、`list_snapshots`、`query_records`、`list_effective`、`list_pending`、`version_history` | 供可信管理流程选择快照、查询指定空间和主题、查看时态和版本链。 |
| `KnowledgePermissionPolicy.authorize(request, request_id=..., snapshot_id=...)` | 实现 `PermissionPolicy`，签发 `AuthorizedRetrievalRequest`。项目越权抛出 `AccessDenied`，记录角色不匹配时排除该条。 |
| `SQLiteKnowledgeRepository.list_chunks(knowledge_id, snapshot_id=...)` | 供可信索引构建器获取指定版本的稳定分块。撤销版本的分块视为不可用。 |
| `SQLiteKnowledgeRepository.authorized_chunks(grant)` | 返回 `(KnowledgeRecord, KnowledgeChunk, EvidenceEligibility)` 元组序列，用于受控读取。 |
| `classify_evidence(record, as_of=..., include_history=..., include_pending=...)` | 供检索后端复用证据资格判断。调用前须核对授权集合及快照。 |

最小 Markdown 示例可保存为 `refund.md`。TXT 包含同样的 Front Matter。JSON 可以将这些字段置于顶层并加入 `content`，也可以使用 `{"metadata": {...}, "content": "..."}`。

```markdown
---
scope: project
project_id: merchant_growth
topic: refund
title: 退款规则
version: v1
status: active
source_type: handbook
source_uri: https://example.test/merchant/refund
authority_level: 2
allowed_roles: [member]
effective_from: 2026-01-01T00:00:00+08:00
---
# 适用条件
按照商家项目规则处理退款。
```

```python
from contextguard.contracts import RetrievalRequest, UserContext
from contextguard.knowledge import (
    DocumentIngestionService,
    KnowledgePermissionPolicy,
    SQLiteKnowledgeRepository,
)

repo = SQLiteKnowledgeRepository("knowledge.sqlite")
service = DocumentIngestionService(repo)

# 示例模拟服务端认证得到的两个身份。
writer = UserContext(
    user_id="publisher-1", role="admin",
    allowed_projects={"merchant_growth"}, session_id="ops-1",
)
reader = UserContext(
    user_id="reader-1", role="member",
    allowed_projects={"merchant_growth"}, session_id="query-1",
)
result = service.ingest_files(
    ["refund.md"], operation_id="import-refund-v1", actor=writer,
    recorded_at="2026-01-02T00:00:00Z",
)
assert result.result is not None and not result.quarantined

request = RetrievalRequest(
    query="如何处理退款？", project_ids={"merchant_growth"}, user_context=reader,
    as_of="2026-01-03T00:00:00Z", top_k=5,
)
grant = KnowledgePermissionPolicy(repo).authorize(
    request, request_id="refund-query", snapshot_id=result.result.snapshot_id,
)
for record, chunk, eligibility in repo.authorized_chunks(grant):
    print(record.source_uri, chunk.chunk_id, eligibility, chunk.content)
```

正式规则的区间调整和撤销使用同一个原子发布入口。下面的区间调整示例接续前例。撤销时将变更字段换成 `status="revoked"`，并保留原有效期。创建新版本时使用新 `knowledge_id`、新 `version`、`supersedes=previous.knowledge_id` 和明确的生效时点，成功发布后仓储会自动收窄直接前驱的有效期。

```python
from contextguard.contracts import IngestionRequest, KnowledgeRecord

base = result.result.snapshot_id
previous = repo.get(result.result.knowledge_ids[0], snapshot_id=base)
adjusted = KnowledgeRecord.model_validate({
    **previous.model_dump(),
    "effective_to": "2026-04-01T00:00:00Z",
    "updated_at": "2026-01-04T00:00:00Z",
})
updated = service.ingest(
    IngestionRequest(
        operation_id="set-refund-end", records=(adjusted,), user_context=writer,
    ),
    expected_snapshot_id=base,
)
```

## 知识治理规则

- 文件接入必填 `scope`、`topic`、`version`、`source_type`、`source_uri`、`authority_level`、`effective_from`、`allowed_roles`。`project` 作用域还需 `project_id`。显式空 ACL 表示拒绝所有角色。标题缺省时使用主题，状态缺省时进入 `pending`。审计时间缺省时使用参数 `recorded_at`。所有时间使用显式偏移。
- `document_id` 缺省时从 `source_uri` 派生。若来源地址随版本变更，文件可显式提供稳定的 `document_id`。文件版本 ID 根据文档 ID、作用域、项目和版本标签派生。分块 ID 根据版本 ID、分块顺序和分块内容派生。重导会忽略接入审计时间的差异，保留首次记录。相同文件版本的来源、ACL、区间、状态、正文等有变更时，接入会报告 `WriteConflict`。已入库版本的治理变更使用结构化发布接口。
- 未知或无法断定的文件元数据进入隔离报告。缺失权限、项目归属或生效时间的文档正文留在原始文件，修复后可重新接入。权限失败和发布冲突以异常报告，成功批次的发布具有事务原子性。
- `global` 使用 `scope=global` 和空 `project_id`。项目空间为 `merchant_growth`、`creator_marketing`、`user_growth`。每个请求项目都必须已登记且属于身份的授权项目。空请求项目集合只查询 ACL 允许的全局知识。
- 默认登记 `member` 和 `admin`，默认由 `admin` 发布。项目发布还需对应项目授权。全局和项目发布角色可分别由服务端通过 `KnowledgeAccessRules` 配置。两种空间读取都要求角色与记录 ACL 精确匹配。管理员读取也走记录 ACL。
- 批次发布校验前驱存在、文档及空间一致、单前驱单后继、版本标签唯一以及链中不存在环。待确认版本可保持为提案或由结构化发布推进状态。正式版本按链顺序使用互斥的半开区间 `[effective_from, effective_to)`。每个版本的正文、来源、项目、ACL、版本标签和前驱等固定，治理变更通过新快照记录。
- 对已经到切换时点的替代，自动将直接前驱标为 `superseded`。预先发布未来接替版本时，直接前驱仍是 `active`，其截止时间最多为新版本生效时点。这样可持续服务到切换时点，之后由区间自动排除。管理流程可在前驱区间结束后将其标为 `superseded`。
- 当前模式仅将时点内的 `active` 判为 `current_rule`。历史模式以时点内的 `active` 或 `superseded` 为 `historical_rule`，以已经结束的正式版本为 `historical_background`。未来版本排除。显式开启 pending 时，时点内的 `pending` 仅具有 `pending_background` 资格。
- `revoked` 在包含撤销修订的快照内对所有 `as_of` 排除，包括历史问题。可信审计读取还能查看该版本的原始记录及版本链。撤销前已固定的快照保留撤销前的状态，便于评测复现和受控审计。
- 同时有效的独立规则全部保留，其来源、主题、适用期、项目、ACL 及正文供上层判断。`authority_level` 是来源权威性信号，证据资格或冲突决策分别使用上述确定性条件及上层流程。

## 实际测试

使用项目已有的 `.phase0-tools/bin/uv.exe` 和本地 `.uv-cache`。测试使用 Windows、Python 3.12.7、pytest 9.2.0。每个知识测试通过 pytest 的 `tmp_path` 创建临时文件和独立 SQLite 库。

| 实际命令 | 结果 |
| --- | --- |
| `uv sync --locked --offline` | 成功，解析 106 个包并检查 18 个已安装包。 |
| `uv run --locked pytest tests/knowledge -p no:cacheprovider` | 23 项通过，1.66 秒。 |
| `uv run --locked pytest tests/knowledge tests/test_contracts.py tests/test_models.py tests/test_trace.py tests/test_phase_ownership.py -p no:cacheprovider` | 54 项通过，2.07 秒。 |

同步和测试均通过 `UV_CACHE_DIR` 指向项目的 `.uv-cache`。两次测试均设置 `UV_OFFLINE=1` 和 `PYTHONDONTWRITEBYTECODE=1`。覆盖三种格式和异常文件、幂等性和哈希去重、项目及角色隔离、当前和历史资格、pending、未来生效、版本切换、撤销、冲突保留、非法版本链、并发重放等。事务测试使用 SQLite 触发器在写入操作回执时注入失败，验证快照、修订、正文及分块回滚，再用原操作成功重试。

## 已知限制与集成注意事项

- Front Matter 支持常用平面语法，包括标量、`allowed_roles` 的内联列表和块列表。通用 YAML 的嵌套、锚点、多行标量等语法需要由集成阶段评估。隔离报告由接入调用方保存和处理，数据库存储正式及待确认的有效结构化记录。
- 原型版本按可见快照读取元数据和记录以校验版本链。项目和主题的管理查询在可见记录上筛选。大规模导入、索引构建效率及快照保留策略需要基于真实数据评估。
- Phase 1B 使用仓储的可信快照清单和 `list_chunks` 构建索引，在关键词和向量排名前按快照、核准版本 ID 和证据资格过滤。授权签发先排除撤销版本，因此在该签发路径上 `ExcludedSummary.revoked` 可为零。分块 ID 包含版本 ID，内容去重后仍可区分引文归属。
- Phase 1C 应将基准样例绑定至同一个持久化数据库中的显式快照和统一业务时点。需要复现撤销前时点时，应固定相应的旧快照。在线服务则由服务端选择当前可信快照。
- 服务端在认证之后构造 `UserContext`，再由服务端组装 `RetrievalRequest` 和 `IngestionRequest`。快照选择、授权对象和仓储管理方法均留在可信进程内。传给 LLM 的内容应来自经过签发与资格判定的候选和分块，上层按资格决定引用用途。
- 后续反馈流程应以预期快照为并发前置条件，使用唯一操作 ID 原子应用变更。回退时从旧快照取回规则内容，再以新版本发布，留下新快照及版本链。审批、发布前回归和反馈 UI 由后续阶段接入。

## Phase 2 公共契约建议

| 动机 | 拟议变更及兼容影响 | 测试计划 |
| --- | --- | --- |
| 检索索引需要稳定的快照及分块入口 | 为 `KnowledgeRepository` 增设可选的快照索引子协议，定义分块、稳定序号和已授权分块结构。保持现有三个方法，旧实现可继续作为基础仓储使用。 | 同一快照重复构建索引，核对分块 ID、候选 ACL 及跨快照拒绝。 |
| 反馈发布和重复提交需要共享并发语义 | 将可选 `expected_snapshot_id` 及操作回执的重放规则标准化为发布子协议。现有调用可省略此参数，反馈实现显式使用。 | 覆盖并发发布、原回执重放、陈旧快照拒绝，以及事务失败后的重试。 |
| 角色配置及历史撤销影响证据汇总 | 定义可信服务的项目和角色注册来源，明确不同快照中的撤销可见性及 `ExcludedSummary.revoked` 在策略预过滤情况下的计数约定。保持现有身份与汇总字段。 | 验证未登记项目、未知角色、撤销前后快照及计数的权限边界。 |

## 本阶段修改的文件

- `src/contextguard/knowledge/__init__.py`
- `src/contextguard/knowledge/ingestion.py`
- `src/contextguard/knowledge/policy.py`
- `src/contextguard/knowledge/repository.py`
- `src/contextguard/knowledge/text.py`
- `src/contextguard/knowledge/versions.py`
- `tests/knowledge/test_ingestion.py`
- `tests/knowledge/test_repository.py`
- `docs/phase1a_knowledge.md`
