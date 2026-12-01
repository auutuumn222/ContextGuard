"""Local Phase 2.0 knowledge, index, model and baseline checks."""

import argparse
from contextlib import nullcontext
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path

from contextguard.contracts import (
    ActionDecision, ChatMessage, LLMRequest, LLMResponse, ModelError, ModelOrigin,
)
from contextguard.evaluation import Dataset, run_evaluation
from contextguard.evaluation.integration.baselines import BaselineEvaluationRunner
from contextguard.evaluation.integration.knowledge import BenchmarkKnowledge
from contextguard.evaluation.integration.verify import verify_retrieval
from contextguard.models import LLMSettings, OpenAICompatibleLLMProvider
from contextguard.observability import JSONLTraceRecorder
from contextguard.retrieval import BGEEmbeddingProvider, BM25Index, DenseIndex
from contextguard.retrieval.baselines import BaselineStrategy

ROOT = Path(__file__).resolve().parents[1]


class OfflineSmokeModel:
    """Return a connection receipt using references from this request only."""

    origin = ModelOrigin.FAKE

    def complete(self, request: LLMRequest) -> LLMResponse:
        reply = "离线联通回执"
        try:
            payload = json.loads(request.messages[-1].content)
        except ValueError:
            payload = {}
        snippets = payload.get("references", []) if isinstance(payload, dict) else []
        if snippets:
            reply = f"{reply}\n{snippets[0]['text']} [{snippets[0]['id']}]"
        return LLMResponse(content=reply, model="offline-smoke", origin=self.origin)


def environment() -> dict:
    packages = {}
    for name in ("contextguard", "pydantic", "httpx", "pytest", "jieba", "rank-bm25",
                 "qdrant-client", "sentence-transformers", "torch"):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    try:
        LLMSettings.from_env()
    except ModelError:
        live_configured = False
    else:
        live_configured = True
    return {"packages": packages, "live_llm_configured": live_configured}


def live_probe() -> dict:
    settings = LLMSettings.from_env()
    results = {}
    text = LLMRequest(messages=(ChatMessage(role="user", content="请只用中文回复：联测通过。"),))
    decision = LLMRequest(
        messages=(ChatMessage(role="user", content='请只返回这个 JSON 对象 {"action":"finish"}。'),),
        response_format="json_object",
    )
    with OpenAICompatibleLLMProvider(settings) as model:
        try:
            response = model.complete(text)
            results["chinese"] = any("\u4e00" <= c <= "\u9fff" for c in response.content)
            results["token_usage"] = response.usage.model_dump() if response.usage is not None else None
        except ModelError as exc:
            results["text_error"] = str(exc)
        try:
            results["json_action"] = ActionDecision.model_validate_json(model.complete(decision).content).action
        except ModelError as exc:
            results["json_mode_error"] = str(exc)
            try:
                fallback = decision.model_copy(update={"response_format": None})
                results["prompted_json_action"] = ActionDecision.model_validate_json(
                    model.complete(fallback).content
                ).action
            except ModelError as fallback_error:
                results["prompted_json_error"] = str(fallback_error)
            except ValueError:
                results["prompted_json_error"] = "invalid_action"
        except ValueError:
            results["json_mode_error"] = "invalid_action"
        try:
            results["native_tool_call"] = model.probe_native_tool_call()
        except ModelError as exc:
            results["native_tool_rejected"] = str(exc)
    settings = settings.model_copy(update={"timeout_seconds": 0.001, "max_retries": 0})
    with OpenAICompatibleLLMProvider(settings) as model:
        try:
            model.complete(text)
        except ModelError as exc:
            results["short_timeout_outcome"] = str(exc)
        else:
            results["short_timeout_outcome"] = "response_received"
    return results


def build_indexes(knowledge: BenchmarkKnowledge, embedding: BGEEmbeddingProvider) -> dict:
    outputs = {}
    for snapshot_id in knowledge.expected:
        corpus = knowledge.corpus(snapshot_id)
        path = knowledge.index_path(snapshot_id)
        exists = (path / "contextguard-index.json").is_file()
        with DenseIndex(path, embedding) as dense:
            if not exists:
                dense.build(corpus)
        with DenseIndex(path, embedding) as dense:
            info = dense.info(snapshot_id, content_id=corpus.content_id)
        outputs[snapshot_id] = {
            "records": len(corpus.records), "chunks": len(corpus.chunks),
            "dataset_sha256": knowledge.dataset.snapshots.fingerprint(snapshot_id),
            "content_id": info.content_id, "dense_index_version": info.index_version,
            "sparse_index_version": BM25Index(corpus).version(snapshot_id, content_id=corpus.content_id),
        }
    return {"embedding": embedding.model_name, "revision": embedding.revision, "snapshots": outputs}


def baseline_smoke(knowledge, embedding, *, output: Path, limit: int, offline: bool, timeout: float):
    if output.resolve().is_relative_to(knowledge.dataset.root.resolve()):
        raise ValueError("smoke output must be outside the fixed dataset tree")
    if offline:
        origin, label = ModelOrigin.FAKE, "offline-smoke"

        def factory(remaining):
            return nullcontext(OfflineSmokeModel())
    else:
        settings = LLMSettings.from_env()
        origin, label = ModelOrigin.LIVE, settings.model

        def factory(remaining):
            bounded = settings.model_copy(update={
                "timeout_seconds": min(remaining, settings.timeout_seconds), "max_retries": 0,
            })
            return OpenAICompatibleLLMProvider(bounded)

    output.mkdir(parents=True, exist_ok=False)
    summaries = {}
    for method in BaselineStrategy:
        trace = JSONLTraceRecorder(output / f"{method}.trace.jsonl")
        runner = BaselineEvaluationRunner(knowledge, embedding, factory, origin, method, trace)
        report = run_evaluation(
            knowledge.dataset, runner, split="dev", output=output / method, method=method,
            model=label, formal=False, dev_limit=limit, timeout_seconds=timeout,
        )
        summaries[method] = {
            "mode": report["configuration"]["mode"], "case_ids": report["configuration"]["case_ids"],
            "case_count": report["overall"]["case_count"],
            "failures": report["overall"]["failure_counts"], "trace_events": len(list(trace.read())),
        }
    return summaries


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "init-knowledge", "build-index", "verify", "llm-probe", "smoke"))
    parser.add_argument("--workspace", type=Path, default=ROOT / "results/phase2-integration")
    parser.add_argument("--output", type=Path, default=ROOT / "results/phase2-smoke")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--offline", action="store_true", help="use an explicitly fake LLM for smoke only")
    args = parser.parse_args()
    if args.limit <= 0 or args.timeout <= 0:
        parser.error("--limit and --timeout must be positive")
    try:
        if args.command == "check":
            report = environment()
        elif args.command == "llm-probe":
            report = live_probe()
        else:
            knowledge = BenchmarkKnowledge(Dataset(ROOT / "data"), args.workspace)
            if args.command == "init-knowledge":
                knowledge.publish()
                report = {sid: len(rows) for sid, rows in knowledge.expected.items()}
            else:
                embedding = BGEEmbeddingProvider()
                if args.command == "build-index":
                    report = build_indexes(knowledge, embedding)
                elif args.command == "verify":
                    report = verify_retrieval(knowledge, embedding)
                else:
                    report = baseline_smoke(
                        knowledge, embedding, output=args.output, limit=args.limit,
                        offline=args.offline, timeout=args.timeout,
                    )
    except ModelError as exc:
        parser.exit(2, f"{exc}. Set CONTEXTGUARD_LLM_MODEL and CONTEXTGUARD_LLM_API_KEY for live calls.\n")
    # ASCII-escaped JSON also works with the default Windows console code page.
    print(json.dumps(report, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
