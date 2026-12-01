"""Run an adapter over a fixed split or compare complete reports."""
import argparse
import importlib
import json
from pathlib import Path

from contextguard.evaluation import Dataset, compare, run_evaluation

from fake_runner import FakeRunner

ROOT = Path(__file__).resolve().parents[2]


def factory(spec):
    module, sep, name = spec.partition(":")
    if not sep or not module or not name:
        raise ValueError("factory must be given as module:attribute")
    return getattr(importlib.import_module(module), name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    mode = run.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fake", action="store_true")
    mode.add_argument("--adapter", help="trusted module:factory accepting (snapshot_store, model)")
    run.add_argument("--split", choices=("dev", "test", "update"), required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--method")
    run.add_argument("--model")
    run.add_argument("--data", type=Path, default=ROOT / "data")
    run.add_argument("--timeout", type=float, default=30)
    run.add_argument("--judge", help="trusted module:factory accepting a judge model label")
    run.add_argument("--judge-model")
    run.add_argument("--reviews", type=Path)
    diff = commands.add_parser("compare")
    diff.add_argument("runs", nargs="+", type=Path)
    diff.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.command == "compare":
        payload = compare(args.runs)
        if args.output:
            with args.output.open("x", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
        else:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if not args.fake and (not args.method or not args.model):
        parser.error("--adapter requires --method and --model")
    if bool(args.judge) != bool(args.judge_model):
        parser.error("--judge and --judge-model must be used together")
    data = Dataset(args.data)
    model = args.model or "synthetic-fixture"
    runner = FakeRunner(data.snapshots, model) if args.fake else factory(args.adapter)(data.snapshots, model)
    judge = factory(args.judge)(args.judge_model) if args.judge else None
    reviews = json.loads(args.reviews.read_text(encoding="utf-8")) if args.reviews else None
    summary = run_evaluation(data, runner, split=args.split, output=args.output,
                             method=args.method or "Fake Runner", model=model, formal=not args.fake,
                             timeout_seconds=args.timeout, judge=judge, judge_model=args.judge_model,
                             reviews=reviews)
    config = summary["configuration"]
    print(f'{config["mode"]}: {summary["overall"]["case_count"]} cases ({config["split"]}) -> {args.output}')
    failures = summary["overall"]["failure_counts"]
    print(f"failure_counts: {json.dumps(failures, sort_keys=True)}")


if __name__ == "__main__":
    main()
