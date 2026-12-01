"""Run real ContextGuard baselines on the development split or an independent smoke case."""

from contextlib import ExitStack, closing
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from importlib.metadata import version
from math import isfinite
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from time import perf_counter, sleep

import argparse

from contextguard.application import v1_settings
from contextguard.contracts import BackendError, ModelError
from contextguard.evaluation import FakeProvenanceError
from contextguard.evaluation.integration.knowledge import BenchmarkKnowledge
from contextguard.evaluation.integration.phase2c_cases import CONFLICT_ID, PILOT_IDS, conflict_case, select_cases
from contextguard.evaluation.integration.phase2c_journal import Budget, Journal, digest, exclusive_run, now
from contextguard.evaluation.integration.phase2c_report import (
    checkpoint, completed, group_attempts, reports, write_json,
)
from contextguard.evaluation.integration.phase2c_runner import ExperimentMethod, ExperimentRunner
from contextguard.evaluation.scoring import EVALUATOR_VERSION
from contextguard.models import LLMSettings
from contextguard.observability import JSONLTraceRecorder
from contextguard.retrieval import BGEEmbeddingProvider, EmbeddingSettings
from contextguard.retrieval.baselines import BaselineConfig, BaselineStrategy
from contextguard.retrieval.ranking import RRFConfig

ROOT = Path(__file__).resolve().parents[2]
OUTPUT_ROOT = ROOT / "results/baselines"


def positive(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def money(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("must be a decimal amount") from None
    if not amount.is_finite() or amount < 0:
        raise argparse.ArgumentTypeError("must be finite and nonnegative")
    return amount


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--method", action="append", choices=list(ExperimentMethod), help="repeat for multiple methods")
    parser.add_argument("--split", choices=("dev", "smoke"), default="dev")
    parser.add_argument("--stage", choices=("pilot", "full"), default="pilot")
    parser.add_argument("--snapshot")
    parser.add_argument("--model", help="overrides CONTEXTGUARD_LLM_MODEL")
    parser.add_argument("--limit", type=positive, help="cap full development cases in dataset order")
    parser.add_argument("--pilot-case", action="append", help="select explicit development IDs for a small pilot")
    parser.add_argument("--concurrency", type=positive, default=1)
    parser.add_argument("--max-requests", type=positive)
    parser.add_argument("--max-tokens", type=positive)
    parser.add_argument("--max-cost-usd", type=money)
    parser.add_argument("--input-usd-per-million", type=money)
    parser.add_argument("--output-usd-per-million", type=money)
    parser.add_argument("--prompt-overhead", type=positive, default=256)
    parser.add_argument("--retries", type=int, choices=range(6), default=1)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--temperature", type=float, default=0)
    parser.add_argument("--max-completion-tokens", type=positive, default=512)
    parser.add_argument("--top-k", type=positive, default=5)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", args.run_id):
        parser.error("run ID must contain 1-100 letters, digits, dots, underscores or hyphens")
    if not (isfinite(args.timeout) and args.timeout > 0):
        parser.error("timeout must be finite and positive")
    if not (0 <= args.temperature <= 2):
        parser.error("temperature must be between zero and two")
    prices = args.input_usd_per_million, args.output_usd_per_million
    if (prices[0] is None) != (prices[1] is None) or (args.max_cost_usd is not None and prices[0] is None):
        parser.error("cost accounting needs both per-million USD rates")
    if args.split == "smoke" and args.stage == "full":
        parser.error("full stage requires the dev split")
    if args.limit is not None and args.stage != "full":
        parser.error("--limit applies to the full development stage")
    if args.pilot_case and (args.split != "dev" or args.stage != "pilot"):
        parser.error("--pilot-case is only for a development pilot")
    return args


def fingerprint_code() -> dict:
    paths = [ROOT / "scripts/experiments/run_baselines.py"]
    paths.append(ROOT / "src/contextguard/application.py")
    for area in ("evaluation", "models", "retrieval", "contracts", "knowledge", "observability", "harness", "tools"):
        paths.extend((ROOT / "src/contextguard" / area).rglob("*.py"))
    return {path.relative_to(ROOT).as_posix(): sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}


def fixed_case_inputs(items) -> dict:
    result = {}
    for cid, item in items.items():
        case = item.case
        sets = {"expected_project_ids", "expected_evidence_ids", "forbidden_evidence_ids", "tags"}
        payload = case.model_dump(mode="json", exclude=sets | {"user_context"})
        payload.update({key: sorted(getattr(case, key)) for key in sets})
        payload["user_context"] = case.user_context.model_dump(mode="json", exclude={"allowed_projects"})
        payload["user_context"]["allowed_projects"] = sorted(case.user_context.allowed_projects)
        result[cid] = {"case": payload, "rubric": item.rubric}
    return result


def configuration(args, dataset, items, methods, settings, generation, embedding, budget) -> dict:
    files = fingerprint_code()
    git = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    snapshots = sorted({item.case.knowledge_snapshot_id for item in items.values()})
    endpoint = settings.base_url
    return {
        "schema_version": 1, "run_id": args.run_id, "split": args.split,
        "evaluator_version": EVALUATOR_VERSION,
        "methods": methods, "mode": "live_development", "git_head": git, "code_fingerprints": files,
        "dataset_version": dataset.snapshots.version,
        "dev_sha256": dataset.manifest["files"]["dev"]["sha256"] if args.split == "dev" else None,
        "sidecar_sha256": dataset.manifest["sidecar_sha256"],
        "case_inputs_sha256": digest(fixed_case_inputs(items)),
        "case_ids": list(items),
        "explicit_pilot_case_ids": args.pilot_case,
        "snapshot_sha256": {sid: dataset.snapshots.fingerprint(sid) for sid in snapshots},
        "model": {"adapter": "openai_compatible", "provider_host": endpoint.host,
                  "endpoint_sha256": digest(str(endpoint)), "requested_version": settings.model,
                  "transport_timeout_seconds": settings.timeout_seconds, "transport_max_retries": 0,
                  "chat_template_enable_thinking": settings.chat_template_enable_thinking},
        "prompt_version": files["src/contextguard/retrieval/baselines.py"],
        "generation": generation.model_dump(mode="json"),
        "retrieval": {"direct_llm": None, "vanilla_rag": "dense_acl_only",
                      "contextguard_agent": "authorized hybrid with governed runtime and JSON actions",
                      "metadata_aware_rag": {"strategy": "hybrid", "rrf": asdict(RRFConfig()),
                                             "history": "benchmark historical mode", "pending": False,
                                             "bm25": {"k1": 1.5, "b": 0.75}}},
        "embedding": None if embedding is None else {
            "settings": embedding.settings.model_dump(mode="json"), "revision": embedding.revision,
            "fingerprint": embedding.fingerprint,
        },
        "dependencies": {name: version(name) for name in
                         (("pydantic", "httpx", "qdrant-client", "jieba", "sentence-transformers", "torch")
                          if embedding else ("pydantic", "httpx"))},
        "prices_usd_per_million": {"input": stringify(budget.input_price), "output": stringify(budget.output_price)},
        "prompt_overhead": budget.prompt_overhead,
    }


def stringify(value):
    return str(value) if value is not None else None


def retry_case(runner, method, item, args) -> str | None:
    for attempt in range(args.retries + 1):
        outcome = runner.attempt(method, item, args.timeout)
        if outcome["error"] == "paused" or outcome["detail"] == "model_version_mismatch":
            return outcome["detail"]
        if not outcome["retryable"] or runner.journal.paused:
            break
        if attempt < args.retries:
            sleep(min(0.25 * (2 ** attempt), 2))
    if outcome.get("status_code") in {429, 402}:
        runner.journal.paused = "provider_rate_or_quota_limit"
    return runner.journal.paused


def execute(runner, methods, selection, args, journal) -> str | None:
    history = group_attempts(journal.attempts())
    pending = [(method, item) for item in selection for method in methods
               if not completed(checkpoint(history.get((method, item.case.case_id), [])))]
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for offset in range(0, len(pending), args.concurrency):
            batch = pending[offset:offset + args.concurrency]
            futures = [pool.submit(retry_case, runner, method, item, args) for method, item in batch]
            outcomes = [future.result() for future in futures]
            if reasons := [outcome for outcome in outcomes if outcome]:
                return reasons[0]
    return None


def run(args) -> int:
    output = args.output.resolve()
    allowed = OUTPUT_ROOT.resolve()
    if output == allowed or not output.is_relative_to(allowed):
        raise ValueError("output must be a run directory under results/baselines")
    methods = sorted({ExperimentMethod(method) for method in (args.method or ExperimentMethod)})
    env = dict(os.environ)
    if args.model:
        env["CONTEXTGUARD_LLM_MODEL"] = args.model
    unified_v1 = ExperimentMethod.AGENT in methods
    if unified_v1:
        settings = v1_settings(env)
        args.max_requests = min(args.max_requests or 80, 80)
    else:
        settings = LLMSettings.from_env(env)
    dataset, dev_or_smoke = select_cases(ROOT / "data", args.split, args.snapshot)
    if args.pilot_case:
        available = {item.case.case_id: item for item in dev_or_smoke}
        if not set(args.pilot_case) <= available.keys():
            raise ValueError("pilot cases must be present in dev")
        selected = tuple(dict.fromkeys(args.pilot_case))
        items = {cid: available[cid] for cid in selected}
        target = list(items.values())
        targets = {"pilot_dev": selected}
    elif args.split == "dev":
        smoke = conflict_case(dataset, args.snapshot or dev_or_smoke[0].case.knowledge_snapshot_id)
        items = {item.case.case_id: item for item in [*dev_or_smoke, smoke]}
        targets = {"pilot_dev": PILOT_IDS, "smoke": (CONFLICT_ID,)}
        target = [items[cid] for cid in (*PILOT_IDS, CONFLICT_ID)]
        if args.stage == "full":
            target = dev_or_smoke[:args.limit]
            targets["dev"] = tuple(item.case.case_id for item in target)
    else:
        target = dev_or_smoke
        items = {item.case.case_id: item for item in target}
        targets = {"smoke": (CONFLICT_ID,)}
    generation = BaselineConfig(top_k=args.top_k, temperature=args.temperature,
                                max_completion_tokens=args.max_completion_tokens)
    embedding = (
        BGEEmbeddingProvider(EmbeddingSettings() if unified_v1 else None)
        if set(methods) != {BaselineStrategy.DIRECT} else None
    )
    if embedding and embedding.revision is None:
        raise ValueError("custom embedding settings require a pinned revision")
    budget = Budget(args.max_requests, args.max_tokens, args.max_cost_usd,
                    args.input_usd_per_million, args.output_usd_per_million, args.prompt_overhead)
    config = configuration(args, dataset, items, methods, settings, generation, embedding, budget)
    if args.resume:
        if not (output / "checkpoint.sqlite").is_file():
            raise ValueError("resume needs an existing experiment checkpoint")
    else:
        if args.stage == "full":
            raise ValueError("full development requires --resume on a successful pilot")
        output.mkdir(parents=True, exist_ok=False)
    with exclusive_run(output), closing(sqlite3.connect(output / "checkpoint.sqlite", check_same_thread=False)) as db:
        journal = Journal(db, budget)
        if args.resume and journal.get("configuration") != config:
            raise ValueError("resume configuration mismatch (run ID, assets, methods, model, or code)")
        journal.put("configuration", config)
        write_json(output, "run_config.json", config)
        return run_stage(args, output, settings, generation, methods, dataset, items,
                         config, journal, embedding, targets, target)


def run_stage(args, output, settings, generation, methods, dataset, items, config, journal,
              embedding, targets, target) -> int:
    invocation = {
        "stage": args.stage, "limit": args.limit, "started_at": now(), "concurrency": args.concurrency,
        "targets": targets,
        "max_requests": args.max_requests, "max_tokens": args.max_tokens,
        "max_cost_usd": stringify(args.max_cost_usd), "timeout_seconds": args.timeout, "retries": args.retries,
    }
    began = perf_counter()
    history = journal.get("invocations") or []
    journal.put("invocations", [*history, invocation])
    reason = journal.get("invalidated")
    runner = ExperimentRunner(settings, generation, JSONLTraceRecorder(output / "trace.jsonl"), journal)
    if not reason and args.stage == "full":
        previous = reports(output, journal, config, items, targets, dataset, invocation, "checking_pilot")
        if not all(all(values.values()) for values in previous["pilot_checks"].values()):
            reason = "pilot_gate_failed"
    try:
        if not reason:
            with ExitStack() as stack:
                if embedding:
                    knowledge = BenchmarkKnowledge(dataset, output / "knowledge",
                                                   cases=(item.case for item in items.values()))
                    runner.prepare(stack, methods, knowledge, embedding, config["snapshot_sha256"])
                invocation["indexes"] = runner.index_info
                reason = execute(runner, methods, target, args, journal)
    except FakeProvenanceError:
        reason = "fake_provenance_rejected"
        journal.put("invalidated", reason)
    except BackendError:
        reason = "retrieval_setup_failure"
    except KeyboardInterrupt:
        reason = "interrupted"
    finally:
        invocation.update(finished_at=now(), elapsed_seconds=perf_counter() - began, stop_reason=reason)
        journal.put("invocations", [*history, invocation])
        summary = reports(output, journal, config, items, targets, dataset, invocation, reason)

    selected_scope = "smoke" if args.split == "smoke" else "pilot_dev" if args.stage == "pilot" else "dev"
    incomplete = any(
        (section := summary["methods"][method][selected_scope])["unscored"] or section["execution_failures"]
        for method in methods
    )
    pilot_failed = args.split == "dev" and args.stage == "pilot" and not all(
        all(checks.values()) for checks in summary["pilot_checks"].values()
    )
    if reason or incomplete or pilot_failed:
        print(f"{args.run_id}: {reason or ('pilot_checks_failed' if pilot_failed else 'execution_incomplete')}")
        return 1
    print(f"{args.run_id}: {selected_scope} completed; see summary.json and execution_manifest.json.")
    return 0


if __name__ == "__main__":
    import sys

    try:
        sys.exit(run(arguments()))
    except ModelError as exc:
        sys.exit(f"{exc}. Configure CONTEXTGUARD_LLM_MODEL and CONTEXTGUARD_LLM_API_KEY.")
    except (ValueError, FileExistsError) as exc:
        sys.exit(str(exc))
