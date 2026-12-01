# Phase 1B 检索与基线

## 检索架构

```mermaid
flowchart LR
    R[KnowledgeRepository 固定快照] --> P[项目与角色授权]
    R --> C[SnapshotCorpus 确定性分块]
    C --> D[Qdrant 本地余弦索引]
    C --> S[候选范围内的中文 BM25]
    P --> G[AuthorizedRetrievalRequest]
    G --> T[时效与证据资格筛选]
    T --> D
    T --> S
    D --> F[RRF 与证据排序]
    S --> F
    F --> E[RetrievalResult 与运行记录]
```

- `RepositoryPermissionPolicy` 通过 `KnowledgeRepository` 读取固定的不可变快照。显式请求任一无权项目会拒绝整次请求。项目和全局记录均按角色精确匹配。低层检索只接受服务端签发的候选版本 ID。空项目请求允许符合角色的全局记录。空授权候选不访问索引。应用层使用可信服务端构造的 `UserContext`。
- `SnapshotCorpus` 默认按 200 个字符分块、重叠 32 个字符，去除分块首尾空白。chunk ID 由知识版本 ID 和切分起点确定，Evidence ID 由 chunk ID 确定。撤销内容不会进入索引。证据文本和来源 URI 来自同一快照中的可信记录。
- Dense 使用 Qdrant local cosine。每个索引目录由一个打开的 Qdrant 客户端独占，集合绑定一个快照。查询向 Qdrant 传入知识 ID 白名单，返回项再次核对 ID、内容指纹和 point ID。清单还校验快照、Embedding 配置与来源、集合点数和服务语料指纹。相同分数按 chunk ID 排序。
- `DenseIndex.build(corpus)` 建立或重建索引，`update(new_corpus, previous_snapshot_id=…)` 用新快照同步新增、修改和删除。管理侧可用 `apply_changes(snapshot_id=…, previous_snapshot_id=…, upserts=…, delete_chunk_ids=…)` 指定分块差异。变更先将清单标为构建中，写入完成后才公布快照。写入中断时，检索拒绝使用目录，可从可信语料重建。需要并行读取多份快照时，为每份快照分配独立目录和相应 BM25 索引。
- Metadata-aware 检索先筛权限，再按 `[effective_from, effective_to)` 和状态筛选。默认只用时点内生效的 `active`。历史模式将该时点适用的正式版本标为 `historical_rule`，已结束的版本可作 `historical_background`。开启待确认开关后，时点内有效的 `pending` 可作 `pending_background`。未来记录和撤销记录排除。正式规则与辅助背景分别检索和融合，优先返回正式规则。同组按检索得分排序，得分相同时按来源权威级别降序和 chunk ID 升序排列。检索保留不同规则版本及来源之间可能存在的冲突。

## Embedding 模型与配置

默认使用 CPU 上的 `BAAI/bge-small-zh-v1.5`，revision 为 `7999e1d3359715c523056ef9478215996d62a620`，向量维度 512。`BGEEmbeddingProvider` 实现公共 `embed(texts)`，通过本阶段的 `SearchEmbeddingProvider` 补充 `embed_query(query)`、模型名、维度、配置指纹和来源。默认批量大小为 32，序列上限为 512 token。查询编码使用 BGE 中文检索前缀。文档和查询向量均做 L2 归一化。

- 首次非空编码时加载模型。默认缓存 2048 条向量，按最终编码文本在进程内使用 LRU，`cache_entries=0` 可关闭。`cache_info()` 可查看命中次数、未命中次数和当前条目数。
- 支持 `CONTEXTGUARD_EMBEDDING_MODEL_NAME`、`DIMENSION`、`REVISION`、`BATCH_SIZE`、`MAX_SEQUENCE_LENGTH`、`QUERY_PREFIX`、`CACHE_ENTRIES`、`LOCAL_FILES_ONLY`，各字段使用相同的 `CONTEXTGUARD_EMBEDDING_` 前缀。正式评测应固定自定义模型的 revision。`LOCAL_FILES_ONLY=true` 使用本地模型缓存。
- 模型依赖缺失、无法下载、模型加载失败或维度不符时抛出 `EmbeddingLoadError`。编码失败以 `BackendError` 返回固定类别。离线测试显式注入 `origin=fake` 的 Provider。

[BAAI BGE 模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5)

## BM25 与 RRF

BM25 将文本做 Unicode NFKC 和 casefold 归一化，使用 jieba 精确模式、关闭 HMM，再补充连续汉字的重叠二元组。英文、数字和中文词项均可检索。查询词去重，索引保存术语频次。BM25 默认 `k1=1.5`、`b=0.75`，使用 `log(1 + (N - df + 0.5) / (df + 0.5))`，其中 `N`、`df` 和平均文档长度均在本次已核准且满足证据资格的分块范围内计算。排除零匹配条目，按得分和 chunk ID 稳定排序。

RRF 使用 `sum(1 / (k + rank))`，排名从 1 开始，缺失路线贡献为零。默认 `k=60`，Dense 和 Sparse 各取 30 条候选，深度按正式规则组与辅助背景组分别应用。重合 chunk 只出现一次，保留两路排名、原始得分和融合分。两路候选合并后按证据资格和上节的排序规则截断最终 Top-K。只使用 Dense 或 Sparse 时走相同授权和证据资格流程。

[RRF 原论文](https://cormack.uwaterloo.ca/cormacksigir09-rrf.pdf)

## 三种 Baseline

| 策略 | 检索上下文 | 生成与引用 |
| --- | --- | --- |
| Direct LLM | 仅问题 | 基础回答要求，允许说明信息不足。 |
| Vanilla RAG | Dense，从角色可读的全局记录及所有授权项目取 Top-K。历史、待确认和未来正式版本均可被召回，撤销内容在共同安全边界内排除。 | 提供片段正文，按模型输出的片段编号绑定来源。 |
| Metadata-aware RAG | Hybrid，默认当前项目加全局，可显式提供项目范围。按时效、状态与证据资格筛选版本。 | 向模型提供片段状态、项目和版本，要求区分背景与正式规则，并在适用规则冲突时分别引用。 |

所有策略复用一个 `LLMProvider`、基础提示、温度和生成长度配置。RAG 共享引用格式和 Top-K。两种 RAG 都拒绝包含未授权项目的显式请求，角色缺权记录从候选中排除。两种 RAG 在候选为空时把空片段列表交给同一模型。结构化引文只映射本次提供给模型的编号。原始回答保留模型输出，便于评测错误的编号引用和引用质量。

## 公开接口与示例

`MetadataAwareRetriever.retrieve(grant) -> RetrievalResult` 实现公共 Retriever。`retrieve_with_run(grant)` 同时返回排名与耗时。`BaselineRunner.run(request, strategy=…, formal=…) -> BaselineRun` 提供统一调用。可从 `contextguard.retrieval.baselines` 导入实现，仓库根目录的 `baselines` 也导出同一接口。

```python
from contextguard.contracts import QueryRequest, RetrievalRequest
from contextguard.models import LLMSettings, OpenAICompatibleLLMProvider
from contextguard.retrieval import (
    BGEEmbeddingProvider, BM25Index, DenseIndex, MetadataAwareRetriever,
    RepositoryPermissionPolicy, SnapshotCorpus,
)
from contextguard.retrieval.baselines import BaselineRunner, BaselineStrategy

# repository 实现 KnowledgeRepository。identity 由服务端认证构造。
# snapshot_id、index_dir 及带时区的 as_of 由调用方固定。
question = "差旅结束后多久应提交报销申请？"
projects = frozenset([identity.current_project]) if identity.current_project else frozenset()
corpus = SnapshotCorpus(repository, snapshot_id)
policy = RepositoryPermissionPolicy(repository)

with DenseIndex(index_dir, BGEEmbeddingProvider()) as dense:
    # 首次建索引时执行 build，重开已发布目录时可用 info 校验。
    dense.build(corpus)
    retriever = MetadataAwareRetriever(corpus, dense=dense, sparse=BM25Index(corpus))
    proposal = RetrievalRequest(
        query=question, project_ids=projects, user_context=identity,
        as_of=as_of, top_k=5,
    )
    grant = policy.authorize(proposal, request_id="example", snapshot_id=snapshot_id)
    evidence, retrieval_run = retriever.retrieve_with_run(grant)

    request = QueryRequest(
        query_id="example", query=question, user_context=identity, as_of=as_of,
    )
    with OpenAICompatibleLLMProvider(LLMSettings.from_env()) as llm:
        runner = BaselineRunner(llm, policy=policy, corpus=corpus, dense=dense, metadata=retriever)
        runs = [runner.run(request, strategy=method, formal=True) for method in BaselineStrategy]
```

运行结果可供评测器在受控内存中读取。`RetrievalRun` 提供原始查询、快照、策略、Dense 和 Sparse 索引版本、检索耗时、RRF 配置与安全排除计数。`candidates` 记录各路进入最终排序的候选 Evidence ID、分数和名次，`result_rank` 标记最终入选项。未查询索引的空结果将索引版本留空。排除计数只来自已授权候选。`BaselineRun` 还提供回答、引文、LLM 耗时、Token Usage、模型来源及安全错误码。`formal=True` 在执行前检查 Provider 来源，执行后检查实际 LLM 来源。生产 Trace 由集成层按公共契约投影，原始查询、回答正文和引用源内容保留在受控调用或评测结果中。

## 验证结果

2026-12-01，Windows，Python 3.12.7。使用锁文件安装 `retrieval` 和 `embedding` extras。测试和实际模型冒烟分别运行。

```powershell
uv sync --locked --extra retrieval --extra embedding
uv run --locked --extra retrieval --extra embedding pytest tests/retrieval tests/baselines tests/test_contracts.py tests/test_models.py tests/test_trace.py tests/test_phase_ownership.py -q
uv run --locked --extra retrieval --extra embedding python scripts/retrieval/smoke.py --output <独立输出文件>
```

**离线测试**通过 47 项。从 Fake Repository 获取测试快照，使用 Fake Embedding 与录制请求的 Fake LLM，Dense 测试使用真实 Qdrant local。覆盖 Dense 基本检索和重开、更新与删除、构建失败后的拒绝与恢复、中文 BM25 的授权范围内统计、RRF 去重和 Top-K、空查询与空候选、权限及历史边界、正式证据优先、来源权威排序和基线统一调用。最初的持久化断言发现 Qdrant 重开前后的分数有约 `7e-8` 浮点差异。最终测试核对分块 ID、名次和索引版本，分数采用 `1e-6` 容差。

**真实 Embedding 冒烟**使用已缓存的真实 BGE revision 和固定虚构材料。快照 `smoke-fictional-v1`，`as_of=2026-12-01T08:00:00+08:00`，Top-K 为 2，查询为「出差回单位多久必须申请报销？」。Qdrant 重开后通过版本和语料检查。三种策略均将 `travel` 排第一，角色受限记录未出现在候选或结果中。首个 Dense 查询包含真实查询编码，Hybrid 复用了查询向量缓存。表中耗时是一次冒烟观测。

| 策略 | Top-K 知识记录 | 首位分数 | 耗时 |
| --- | --- | --- | --- |
| Dense | `travel`、`global` | cosine 0.70918178 | 16.66 ms |
| Sparse | `travel` | BM25 3.29583982 | 0.21 ms |
| Hybrid | `travel`、`global` | Dense rank 1、Sparse rank 1、RRF 0.03278689 | 1.59 ms |

索引版本依次为 `f7799d70d26375a9254d5529bdb872e6faabd573364fde0329b8208434f6c587`、`b8ac005453c733614a87f8a9081e1e89f0edc0a64df01f8d4a214a1d4cb2fd1d`、`cb15b3ab94633714a7847a38c98213eb6b42a9a0d1e23a125aa7003de8249191`。冒烟脚本可保存分路排名与安全失败摘要。本次未运行真实 LLM 或正式基准评测。

## 待集成工作

- 对接 Phase 1A 的不可变 SQLite 快照发布和权限策略。用同一知识快照构建两路索引，校验后激活快照和目录的绑定。跨进程 Qdrant 本地目录需要独占，多个历史快照需要独立目录。
- Phase 1C 固定检索配置、时点及模型 revision，用真实 LLM 比较三个基线。将 `BaselineRun` 接入评测，同时保留 Direct LLM 无引文的正常回答，及 Vanilla RAG 引文仅指向实际提供的片段这一语义。若要让正式评测统一校验 Embedding 来源，集成时可扩充评测入口的来源汇总，保留现有 `FormalEvaluationInput` 对 Fake LLM 的检查，并增加 Fake Embedding 拒绝与旧结果兼容测试。
- Phase 2 负责意图到项目及历史/待确认开关的可信解析、歧义澄清、显式冲突判定和 Trace 写入。授权供给、资格筛选和未解决的多来源规则可复用本阶段实现。
- 使用正式语料校准分块大小、BM25、各路候选深度及来源排序。Qdrant local 使用精确搜索，BM25 按候选现场计算统计值。当前只验证了小型语料的功能，生产容量和延迟待测。

## 修改文件

| 路径 | 内容 |
| --- | --- |
| `src/contextguard/retrieval/__init__.py` | 检索导出 |
| `src/contextguard/retrieval/corpus.py` | 固定快照语料、确定性分块及内容指纹 |
| `src/contextguard/retrieval/embedding.py` | Embedding 配置、CPU BGE、归一化及缓存 |
| `src/contextguard/retrieval/dense.py` | 本地 Qdrant、清单及快照更新 |
| `src/contextguard/retrieval/sparse.py` | 中文分词及候选范围内的 BM25 |
| `src/contextguard/retrieval/ranking.py` | 排名和 RRF |
| `src/contextguard/retrieval/policy.py` | 仓储授权与证据资格 |
| `src/contextguard/retrieval/service.py` | Retriever 实现与运行记录 |
| `src/contextguard/retrieval/baselines.py`、`baselines/__init__.py` | 三种基线的调用接口 |
| `tests/retrieval/test_retrieval.py`、`tests/baselines/test_baselines.py` | 独立 Fake Repository 和测试 |
| `scripts/retrieval/smoke.py` | 可复现的真实模型冒烟 |
| `docs/phase1b_retrieval.md` | 阶段设计、接口、测试记录与集成事项 |
