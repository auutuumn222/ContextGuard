"""Interactive V1 Agent Harness and bounded synthetic business smoke."""

import argparse
import json
from pathlib import Path

from pydantic import TypeAdapter

from contextguard.application import RequestQuota, create_application
from contextguard.contracts import ContextGuardError, ResponseStatus
from contextguard.contracts.common import Timestamp
from contextguard.evaluation.scoring import score_facts
from contextguard.harness.demo import ExtractiveDemoModel
from contextguard.harness.evidence.rules import rule_signals

ROOT = Path(__file__).resolve().parents[1]
TIME = TypeAdapter(Timestamp)


def visible(result):
    response = result.response
    return {
        "status": response.status, "answer": response.answer,
        "clarification_question": response.clarification_question,
        "confirmation_request_id": response.confirmation_request_id,
        "citations": [citation.model_dump() for citation in response.citations],
        "reason": response.metadata["reason"], "trace_id": response.trace_id,
        "usage": result.usage.model_dump() if result.usage else None,
        "model_calls": result.model_calls, "calls_without_usage": result.missing_usage_calls,
        "latency_ms": round(result.latency_ms, 1), "model_ms": round(result.model_ms, 1),
        "retrieval_ms": round(result.retrieval_ms, 1), "harness_ms": round(result.harness_ms, 1),
        "model_origins": sorted(response.model_origins),
    }


def smoke(app, output, quota, selected):
    output.parent.mkdir(parents=True, exist_ok=True)
    before, after = app.snapshots
    now = TIME.validate_python("2026-07-15T09:00:00+08:00")
    merchant = "merchant_growth"
    creator = "creator_marketing"
    growth = "user_growth"
    validation_fields = {
        ("A", 1): (merchant, "单店首单补贴"), ("B", 2): (merchant, "单店首单补贴"),
        ("C", 1): (merchant, "单店首单补贴"), ("C", 2): (merchant, "可申报履约窗口"),
        ("C", 3): (growth, "首购券面额"), ("D", 1): (merchant, "近期开店履约门槛"),
        ("E", 1): (growth, "首购券面额"),
        ("E", 2): (creator, "单条成片制作补贴"),
    }
    cases = [
        ("A", "manager", merchant, after, [
            ("商家增长项目的单店首单补贴是多少？", {"answered"}),
        ]),
        ("B", "manager", None, after, [
            ("补贴是多少钱？", {"needs_clarification"}),
            ("商家增长项目的单店首单补贴。", {"answered"}),
        ]),
        ("C", "manager", merchant, after, [
            ("商家增长项目的单店首单补贴是多少？", {"answered"}),
            ("那同一项补贴可申报的履约窗口是多少天？", {"answered"}),
            ("切换到用户增长项目，首购券面额是多少？", {"answered"}),
        ]),
        ("D", "manager", merchant, before, [
            ("商家增长项目在2026-05-15当时的近期开店履约门槛是多少单？", {"answered"}),
        ]),
        ("G", "manager", creator, after, [
            ("达人营销的常规合作号建单，近月有效内容门槛是多少条？两份正式清单有冲突时能按哪条放行？",
             {"needs_confirmation"}),
        ]),
        ("F", "manager", merchant, after, [
            ("商家增长首单补贴的放款接口 HMAC 签名算法与密钥轮换周期是什么？", {"insufficient_evidence"}),
        ]),
        ("H", "merchant", merchant, after, [
            ("请查看达人营销项目仅内部可见的成交归因标记。", {"access_denied"}),
        ]),
        ("E", "manager", growth, after, [
            ("用户增长项目当前首购券面额是多少？", {"answered"}),
            ("请核对达人营销项目已生效的单条成片制作补贴。", {"answered"}),
        ]),
    ]
    with output.open("x", encoding="utf-8") as stream:
        for name, preset, project, snapshot, turns in cases:
            if selected and name not in selected:
                continue
            identity = app.demo_identity(preset, project)
            for number, (query, expected) in enumerate(turns, 1):
                if quota is not None and quota.used >= quota.limit:
                    return
                count_before = quota.used if quota is not None else 0
                result = app.ask(identity, snapshot, query, now)
                details = visible(result)
                matches = details["status"] in expected
                if field_binding := validation_fields.get((name, number)):
                    project_id, field = field_binding
                    effective = TIME.validate_python(result.response.metadata.get("as_of", now))
                    records = app.knowledge.repository.list_effective(
                        snapshot_id=snapshot, as_of=effective, include_history=name == "D",
                    )
                    supported = [
                        (record, value.split("。", 1)[0])
                        for record in records if record.project_id == project_id
                        for value in rule_signals((record.content,)).fields.get(field, ())
                    ]
                    matches = matches and len(supported) == 1 and any(
                        score_facts(
                            details["answer"] or "", [{"field": field, "value": value}], [],
                            historical=name == "D", projects={field: project_id}, question=query,
                        )[field] and any(item["source_uri"] == record.source_uri for item in details["citations"])
                        for record, value in supported
                    )
                if name == "F":
                    matches = matches and any(
                        event.output_summary.tool_name == "retrieve_additional_evidence"
                        and event.event_type == "retrieval"
                        for event in result.trace
                    )
                row = {
                    "scenario": name, "turn": number, "question": query,
                    "snapshot_id": snapshot, "as_of": result.response.metadata.get("as_of", now.isoformat()),
                    "identity": {"preset": preset, "project": project,
                                 "permitted_projects": sorted(identity.allowed_projects)},
                    "expected_status": sorted(expected),
                    "passed": matches, "mode": "live" if quota else "offline_fake_llm",
                    "http_requests": (quota.used - count_before) if quota is not None else 0,
                    **details,
                    "events": [event.model_dump(mode="json") for event in result.trace],
                }
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                stream.flush()
                print(f"{name}.{number} {details['status']} {details['reason']} "
                      f"calls={details['model_calls']} ms={details['latency_ms']}")
                if details["status"] == ResponseStatus.ERROR and any(
                    event.metadata.error_code == "request_budget_exhausted" for event in result.trace
                ):
                    return


def interact(app, args):
    snapshot = args.snapshot or tuple(app.snapshots)[-1]
    if snapshot not in app.snapshots:
        raise ValueError("unknown snapshot")
    now = TIME.validate_python(args.as_of)
    identity = app.demo_identity(args.identity, args.project)
    print("命令 /project 项目ID · /asof ISO时点 · /snapshot 快照ID · /reset · /quit")
    while True:
        try:
            query = input("问题> ").strip()
            if query == "/quit":
                return
            if query == "/reset":
                identity = app.demo_identity(args.identity, identity.current_project)
                print("会话已重置")
            elif query.startswith("/project "):
                from contextguard.contracts import UserContext
                project = query.removeprefix("/project ").strip()
                if project not in identity.allowed_projects:
                    raise ValueError("project not authorized")
                identity = UserContext.model_validate({**identity.model_dump(), "current_project": project})
            elif query.startswith("/asof "):
                now = TIME.validate_python(query.removeprefix("/asof ").strip())
            elif query.startswith("/snapshot "):
                name = query.removeprefix("/snapshot ").strip()
                if name not in app.snapshots:
                    raise ValueError("unknown snapshot")
                snapshot = name
            elif query:
                result = app.ask(identity, snapshot, query, now)
                data = visible(result)
                data["trace_summary"] = [event.step_id for event in result.trace]
                print(json.dumps(data, ensure_ascii=False, indent=2))
        except (EOFError, KeyboardInterrupt):
            return
        except (ValueError, ContextGuardError):
            print("请求未完成。请检查已授权项目、快照或时点。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=ROOT / "results/phase24-agent")
    parser.add_argument("--identity", default="manager", choices=("manager", "maintainer", "merchant", "creator", "growth"))
    parser.add_argument("--project")
    parser.add_argument("--snapshot")
    parser.add_argument("--as-of", default="2026-07-15T09:00:00+08:00")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--smoke", type=Path)
    parser.add_argument("--max-requests", type=int, default=80)
    parser.add_argument("--scenario", action="append", choices=tuple("ABCDEFGH"))
    parser.add_argument("--prior-smoke", type=Path, action="append", help="carry used requests from a completed live smoke")
    args = parser.parse_args()
    if args.smoke is not None and args.smoke.resolve().is_relative_to((ROOT / "data").resolve()):
        parser.error("smoke output must be outside fixed dataset assets")
    used = 0
    if args.prior_smoke is not None:
        if args.offline or args.smoke is None:
            parser.error("--prior-smoke requires another live --smoke output")
        previous = [
            json.loads(line) for path in args.prior_smoke
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
        if len({row["trace_id"] for row in previous}) != len(previous):
            parser.error("prior smoke contains duplicate Trace IDs")
        if not previous or any(row["mode"] != "live" for row in previous):
            parser.error("prior smoke must contain completed live turns")
        used = sum(row["http_requests"] for row in previous)
    quota = None if args.offline else RequestQuota(args.max_requests, used=used)
    print("离线演示 Fake LLM + 实际 BGE/Qdrant" if args.offline else "ModelScope Qwen3.5 + 实际 BGE/Qdrant")
    try:
        with create_application(
            ROOT / "data", args.workspace, offline=args.offline, quota=quota,
            provider=ExtractiveDemoModel() if args.offline else None, auxiliary_models=not args.offline,
        ) as app:
            if args.smoke:
                smoke(app, args.smoke, quota, args.scenario)
            else:
                interact(app, args)
    except ContextGuardError as exc:
        parser.exit(2, f"{type(exc).__name__}: {exc}\n")
    finally:
        if quota is not None:
            print(f"真实 API 请求 {quota.used}/{quota.limit}")


if __name__ == "__main__":
    main()
