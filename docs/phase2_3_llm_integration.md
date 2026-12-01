# Phase 2.3 ModelScope 真实 LLM 接入与兼容性联测

**20 次真实请求均返回 HTTP 200，全部带有 Token Usage。** ContextGuard V1 建议使用 **非流式、关闭思考、Runtime `action_mode="json"`**。纯文本 JSON 可作为替代。ModelScope 原生工具调用完成了 ID 往返，当前 Runtime 的通用 `required` 请求仍有单动作兼容性缺口。

## 配置与边界

| 项目 | 验证结果 |
| --- | --- |
| 供应商与端点 | ModelScope 魔搭社区，`https://api-inference.modelscope.cn/v1` |
| 模型 | `Qwen/Qwen3.5-35B-A3B`。20 次响应的模型标识均与配置一致。 |
| `.env` | 文件中的 Base URL、Model ID 和认证变量均通过检查，真实请求鉴权成功。`git check-ignore` 确认忽略，`git ls-files -- .env` 无输出。 |
| 加载方式 | 探针读取本地键值，交给 `LLMSettings.from_env`。格式错误只报告行号，缺项只报告变量名。绕开可能在警告中回显原始行的 dotenv 或 uv 解析。 |
| 预算 | 共 20 个实际 HTTP 请求，重试 0 次。探针复用现有 Provider，关闭传输重试，超时设为 60 秒。请求固定为该 HTTPS 端点及模型，并禁用重定向。 |

以 Git HEAD `1348dbb72aae86758308ce18a724e1e5e0729f9c` 的工作树为基线。输入为独立 Smoke 问题及合成资料。未运行完整开发集、固定测试集或更新回归集。Phase 2.4 未启动。

## 文本、JSON、工具与思考模式

- **普通中文生成。** 同题默认设置下，大部分生成预算用于思考，`finish_reason=length`，最终文本被截断。关闭思考后从 `message.content` 取得完整一句话，`finish_reason=stop`。响应样例：“检索增强生成（RAG）是一种通过先检索外部知识库中的相关信息，再将其作为上下文输入大语言模型以辅助生成更准确、实时且可溯源回答的技术架构。”
- **JSON mode。** ModelScope 接受 `response_format={"type":"json_object"}`。返回的 JSON 对象中 `intent=current_rule_query`、`project_id=merchant_growth`、`action=search_knowledge` 通过 Pydantic 校验。
- **纯文本 JSON。** 省略 `response_format` 后，模型一次自行输出 Markdown JSON 围栏，一次按指示输出围栏。两次都通过 Schema 校验。兼容解析器只剥离单个完整外层 JSON 围栏，围栏外文字、非法字段和错误动作仍会被拒绝。
- **原生 Tool Calling。** `tools` 受支持。通用 `tool_choice="required"` 的两次请求各返回两条工具调用，其中一次走现有 Runtime 原生适配器，触发单动作校验失败。用指定函数 `search_knowledge` 加 `parallel_tool_calls=false` 的组合时，收到一条合法调用，其 JSON 参数通过现有工具 Schema。以该 ID 回传模拟检索结果后，模型成功回答合成资料中的 7 月 20 日截止日期。该结果验证了供应商协议的往返能力。该组合两个参数各自的效果未单独测量。
- **思考模式。** 响应包含 `content`、`reasoning_content`、`tool_calls`、`finish_reason` 和 `usage`。工具调用轮可能没有最终文本。默认思考下若干请求返回非空 `reasoning_content`，部分请求还返回数值型 `reasoning_tokens`。实际验证的关闭方式是在请求顶层发送 `"chat_template_kwargs":{"enable_thinking":false}`。关闭后的九次请求中，`reasoning_content` 字段仍存在但均为空。探针只保存该字段的存在和非空状态，模型的隐藏推理未写入日志或报告。

## 独立模块 Smoke

| 模块 | 默认设置 | 关闭思考 |
| --- | --- | --- |
| Runtime Action Decision `json` | `search_knowledge` 提议和参数校验通过 | 通过，802.3 ms，242 tokens |
| Runtime Action Decision `text` | 提议和参数校验通过 | 通过，780.9 ms，240 tokens |
| Runtime Action Decision `native` | `required` 返回两个工具调用，现有适配器拒绝 | 单函数原生 wire 探针完成续答。现有 Runtime 多动作选择仍待联测。 |
| Evidence 结构化语义冲突判断 | 700-token 预算耗尽，最终文本为空，Provider 返回 `invalid_response` | 得到 `conflict`，两段引用均能在原合成资料中匹配。805.6 ms，234 tokens。 |
| Answer Verification | 700-token 预算耗尽，核验返回 `insufficient_evidence` | 返回 `verified`，模型给出的引用通过校验。880.8 ms，370 tokens。 |
| Direct LLM Baseline | 512-token 预算耗尽，最终文本为空 | 用同一生成上限完成，1,057.4 ms，81 tokens。 |

Runtime Smoke 调用现有 `StructuredRuntimePlanner` 和工具参数 Schema。Evidence Smoke 调用语义冲突模型接口及 `verify_answer`。Direct Smoke 调用正式来源检查开启的 `BaselineRunner`。各模块分别验证，没有启动完整 Agent。

## 请求用量与耗时

延迟从传输调用开始计到完整 HTTP 响应读完，包含非流式生成时间。跨请求中位数混合了不同探针，供本轮诊断。相同问题的第 1 和第 13 次可直接对照。

| 请求范围 | 次数 | Prompt | Completion | Total | 延迟中位数 | 最长延迟 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 默认设置 | 11 | 1,866 | 5,794 | 7,660 | 6,787.8 ms | 15,643.5 ms |
| 显式关闭思考 | 9 | 1,456 | 422 | 1,878 | 913.4 ms | 2,528.1 ms |
| 合计 | 20 | 3,322 | 6,216 | 9,538 | 2,504.6 ms | 15,643.5 ms |

同一中文问题在默认设置下用时 15,643.5 ms，报告总用量 1,047，其中 1,018 为思考 tokens，回答截断。关闭思考后用时 1,041.2 ms，报告总用量 61，回答完整。工具调用请求第 19 次和续答第 20 次分别为 364 与 225 tokens、913.4 与 2,528.1 ms。供应商在部分截断响应中报告的 completion usage 比指定上限多 2 tokens，账务应以实际 Usage 为准，预算需要预留余量。[本地逐请求记录](../results/phase23-modelscope.jsonl)

## 兼容性变更与回归

- 现有 Provider 新增可选环境配置 `CONTEXTGUARD_LLM_CHAT_TEMPLATE_ENABLE_THINKING=false`。未配置时沿用原请求。选项在通用发送路径生效，文本和原生适配器共享。Baseline CLI 将该设置写入实验配置，以便续跑检查。
- Runtime 的规划及生成答案、Evidence 的结构化判断共用 `parse_model_json`。解析完整外层 Markdown 围栏后继续使用已有 Schema。
- `scripts/llm_compatibility.py` 提供安全配置读取、固定 API 端点与模型、20 次请求上限和脱敏观测。离线测试验证了缺项与错误行检查、请求边界、思考配置、围栏解析，以及隐藏推理与认证标头不会进入探针记录。
- 模型、Runtime、Evidence 和 Baseline 最终回归为 **93 passed，0 skipped，73.81 秒**。中间一次复跑中，Runtime 的会话截止时间测试把错误归为 tool_timeout。单测复跑和最终整组回归均通过，超时分类的时序边界留待观察。Timeout、HTTP 401、429、503、空响应、非法 JSON 及有限重试由本地 Mock 验证。未向真实 API 制造异常或限流。

```powershell
$env:HF_HUB_OFFLINE='1'
.\.venv\Scripts\python.exe -m pytest tests/test_models.py tests/test_llm_compatibility.py tests/runtime tests/evidence tests/experiment_integration -q -rs
```

## Phase 2.4 接入注意事项与剩余问题

1. 在加载给应用进程的环境配置中设置 `CONTEXTGUARD_LLM_CHAT_TEMPLATE_ENABLE_THINKING=false`，Runtime 使用显式 `action_mode="json"`，Evidence 保持 `json_object`。Runtime 的 `text` 模式可在 JSON mode 不可用时提供备用路径，保留同样的动作与权限校验。
2. 原生适配器的 `required` 模式会遇到多个调用。若后续采用 native，验证多工具选择的单调用约束，并覆盖空调用、多调用及调用 ID 绑定。当前单函数测试的成功范围是指定工具和一次工具结果续答。
3. 计量使用供应商报告的 Token Usage，缺失时显式标记。监控 `finish_reason=length`、缺失最终文本和无效 Schema。Baseline 仍应在应用层考虑响应截断信号。
4. 完整 Agent、长上下文、多轮会话、真实端到端耗时和正式评测留给后续阶段。本轮的耗时数据来自少量单模块探针。

需要复跑时，用新的结果路径执行以下两阶段命令。同一结果文件共享 20 次请求预算。当前联测已经用完该预算。

```powershell
.\.venv\Scripts\python.exe scripts/llm_compatibility.py --output results/phase23-modelscope-new.jsonl
.\.venv\Scripts\python.exe scripts/llm_compatibility.py --output results/phase23-modelscope-new.jsonl --resume-non-thinking
```
