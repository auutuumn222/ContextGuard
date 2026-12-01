# Phase 0 验收记录

日期为 2026-12-01。项目位于 `.`，使用 Windows x64、CPython 3.12.7 和 uv 0.13.10。虚拟环境位于项目下的 `.venv`。

## 完成内容

- 在新目录初始化 Git 和 Python src 布局，建立用户要求的代码包、仓库目录及后续阶段文件归属。
- 实现共享 Pydantic 契约与十个 Protocol，覆盖版本、时态、ACL、证据资格、Agent、反馈、评测和 Trace。
- 提供显式环境配置、OpenAI-compatible 模型适配器和可注入的离线 Fake。正式评测输入拒绝包含 Fake 来源的运行。
- 实现结构化 JSONL 追踪及读取，记录可观察事件、耗时、状态、证据 ID、Token 和错误码。
- 提交跨平台依赖锁文件。默认安装包含 Phase 0 运行和验证组件。检索、Embedding 和 Web 依赖已锁定为可选组。

## 实际命令与结果

本机 PATH 缺少 uv。通过以下命令将其安装到 Git 忽略的项目目录，并用 `python -m uv` 执行。由于 Windows 沙箱的进程启动器返回环境刷新错误，后续命令通过自动审核批准的执行路径运行。

```powershell
git init -b main
python -m pip install --target .phase0-tools --disable-pip-version-check --retries 0 --timeout 15 uv
$env:PYTHONPATH = Join-Path $PWD '.phase0-tools'
$env:UV_CACHE_DIR = Join-Path $PWD '.uv-cache'
python -m uv lock --python (Get-Command python).Source
python -m uv sync --locked --python (Get-Command python).Source
python -m uv run --locked --offline python -c "import sys, contextguard; from importlib.metadata import version; print(sys.version); print(contextguard.__file__); print({p:version(p) for p in ('contextguard', 'pydantic', 'httpx', 'pytest')})"
python -m uv run --locked --offline pytest -q
python -m uv lock --check --offline
git check-ignore .env .venv/Scripts/python.exe results/run.jsonl data/runtime.sqlite model_cache/model.bin
git remote -v
```

| 检查 | 实际结果 |
| --- | --- |
| 依赖与环境 | uv 锁定 106 个包，默认虚拟环境安装 18 个包。离线锁文件校验通过。 |
| 包导入 | 从 `src\contextguard\__init__.py` 导入成功。验证使用 Pydantic 2.14.4、HTTPX 0.29.0、Pytest 9.2.0。 |
| 契约 | 数据模型经 JSON 往返。检查显式时区、时态和版本校验、项目边界、状态载荷和 Fake 来源拒绝。 |
| 模型 | Fake 完全离线。兼容适配器通过 MockTransport 验证 HTTP 请求格式、超时、有限重试和安全错误。 |
| JSONL | 测试在独立的 pytest 临时目录创建、追加并读回真实 JSONL，验证线程写入与损坏行报错。 |
| 并行归属 | Phase 1A、1B、1C 共 17 个路径，每个路径存在，阶段之间无同名和父子包含关系。 |
| pytest | `31 passed`。 |
| Git | 忽略规则验证通过，远程列表为空。 |

## 验证范围

真实供应商 API 尚未联测。启用时需填入 `CONTEXTGUARD_LLM_MODEL` 和 `CONTEXTGUARD_LLM_API_KEY`，其他变量有默认值。可选依赖组已解析，未在本阶段安装运行。SQLite 知识仓储、BM25 和 Qdrant 检索、BGE 编码、Agent 编排、反馈流程、正式评测和 Web Demo 由后续阶段实现。

Phase 1A、1B 和 1C 可以按 `AGENTS.md` 从此基础并行开发。
