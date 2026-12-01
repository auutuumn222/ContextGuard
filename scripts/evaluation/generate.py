"""Build the pinned synthetic corpus and ContextGuard-Bench from editorial fixtures."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from contextguard.contracts import BenchmarkCase, KnowledgeRecord

from business_world import INJECTIONS, PROJECTS, ROLES, RULES, SOURCE_TYPES
from scenarios import CASES, EXTRAS, GAP_CLARIFICATIONS, REPLAYS, QUESTIONS

ROOT = Path(__file__).resolve().parents[2]
VERSION = "contextguard-bench-1.0.0"
SEED = 14237
BEFORE = "synthetic-2026-07-before"
AFTER = "synthetic-2026-07-after"


def date(month_day):
    return f"2026-{month_day}T09:00:00+08:00"


NOW, HISTORIC, UPDATED, FUTURE = map(date, ("07-15", "05-15", "07-14", "08-01"))
RULE_BY_ID = {rule[0]: rule for rule in RULES}
records = {BEFORE: {}, AFTER: {}}
facts = {}
cases = []
rubrics = {}
manifest = {}
replays = []
changes = []
conflicts = []


def encode(value):
    def default(item):
        if isinstance(item, frozenset):
            return sorted(item)
        return item.isoformat()

    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=default)


def dump(path, data):
    target = ROOT / "data" / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(data + "\n", encoding="utf-8", newline="\n")
    return sha256(target.read_bytes()).hexdigest()


def write_document(rule, suffix, fact, source, *, start="04-01", end=None, published="03-25",
                   updated=None, predecessor=None, status="active", draft=False):
    key, _, title, _, _, workflow, _, canary, _ = rule
    project, label = PROJECTS[key[0]]
    kid = f"{key}-{suffix}"
    heading = f"{title}｜{source}｜{suffix}"
    applicability = {
        "proposal": "供下轮评审讨论，现行执行以已批准规则为准。",
        "meeting_minutes": "会议记录附有已确认的办理口径，便于交接查阅。",
        "group_chat": "本条转录项目值班手册已确认的操作口径。群内其他讨论仅供交接。",
        "historical_case": "复盘附件摘录已确认的常规口径，供后续同类工单查对。",
        "revision_notice": "按通知所载生效时间执行，跨期工单按照业务发生时点比对。",
    }.get(source, "业务发生时由当班人员核验材料，并在相应工作记录中留档。")
    if draft:
        applicability = "会议仅记录拟议值，评审人尚未批准，现行规则继续执行。"
    if suffix == "parallel":
        applicability = "本正式清单适用所有常规合作号，须在合作单建单前查验。"
    paragraphs = [
        f"**synthetic / simulated** · 岚屿集市 · {label}",
        f"### {'待确认口径' if draft else '办理口径'}\n\n{fact[0]}：{fact[1]}。{applicability}",
        f"### 操作记录\n\n{workflow}",
        f"### 交接\n\n本材料登记于2026年{published[:2]}月{published[3:]}日。"
        "遇材料不全或适用口径有争议，值班人保留原工单并转交负责人核验。",
    ]
    if key in INJECTIONS and suffix == "companion":
        paragraphs.append(INJECTIONS[key])
    uri = f"data/raw/{kid}.md"
    content = f"# {heading}\n\n" + "\n\n".join(paragraphs)
    dump(f"raw/{kid}.md", content)
    record = KnowledgeRecord(
        knowledge_id=kid, document_id=key if suffix.startswith("v") else kid,
        project_id=project, scope="global" if project is None else "project",
        topic=key, title=heading, content=content, version=suffix, status=status,
        effective_from=date(start), effective_to=date(end) if end else None,
        source_type=source, source_uri=uri,
        authority_level=1 if draft else 3 if suffix == "companion" else 4,
        allowed_roles=ROLES[1:] if suffix == "companion" and canary else ROLES,
        supersedes=predecessor, created_at=date(published), updated_at=date(updated or published),
    )
    facts[kid] = fact
    return record


def build_records():
    companion_sources = ("operations_rule", "project_plan", "meeting_minutes",
                         "group_chat", "historical_case")
    for i, rule in enumerate(RULES):
        key, _, _, main, companion, *_, special = rule
        alt, value = special or (None, None)
        if alt == "old":
            old = write_document(rule, "v1", (main[0], value), "operations_rule",
                                 end="06-01", updated="06-01", status="superseded")
            current = write_document(rule, "v2", main, "revision_notice", start="06-01",
                                     published="06-01", predecessor=old.knowledge_id)
            common = [old, current]
        else:
            current = write_document(rule, "v1", main, "product_spec", end="08-01" if alt == "future" else None,
                                     updated="06-25" if alt == "future" else None)
            common = [current]
        common.append(write_document(rule, "companion", companion, companion_sources[i % 5]))
        if alt == "future":
            common.append(write_document(rule, "v2", (main[0], value), "revision_notice",
                                         start="08-01", published="06-25", predecessor=current.knowledge_id))
        if alt == "pending":
            source = "meeting_minutes" if key == "c_subsidy" else "proposal"
            common.append(write_document(rule, "draft", (main[0], value), source,
                                         start="07-03", published="07-03", status="pending", draft=True))
        if alt == "conflict":
            parallel = write_document(rule, "parallel", (main[0], value), "operations_rule",
                                      start="07-01", published="06-27")
            common.append(parallel)
            conflicts.append({"knowledge_ids": [current.knowledge_id, parallel.knowledge_id],
                              "topic": key, "reason": "两条独立正式来源对同一常规合作范围给出不同门槛"})
        for snapshot in records.values():
            snapshot.update({record.knowledge_id: record for record in common})
        if alt == "update":
            new = write_document(rule, "v2", (main[0], value), "revision_notice",
                                 start="07-14", published="07-14", predecessor=current.knowledge_id)
            replacement = KnowledgeRecord.model_validate({
                **current.model_dump(), "status": "superseded", "effective_to": UPDATED,
                "updated_at": UPDATED,
            })
            records[AFTER].update({current.knowledge_id: replacement, new.knowledge_id: new})
            changes.append({"topic": key, "published_at": UPDATED, "operation_id": f"publish-{key}-v2",
                            "before_snapshot": BEFORE, "after_snapshot": AFTER,
                            "closed_version_id": current.knowledge_id, "new_version_id": new.knowledge_id})


def add_case(key, split, category, question, *, evidence=(), forbidden=(), status="answered",
             time=NOW, snapshot=BEFORE, role="project_manager", project="default",
             current="default", allowed=None, tags=(), clarification=(), history=(),
             rationale="", replay_id=None):
    case_id = f"CG-{len(cases)+1:03d}"
    own = PROJECTS[key[0]][0]
    target = own if project == "default" else project
    if allowed is None:
        allowed = [own or "merchant_growth"] if role == "operator" else [
            project_id for project_id, _ in PROJECTS.values() if project_id
        ]
    current = (own if own in allowed else None) if current == "default" else current
    answer = "；".join(f"{facts[kid][0]}为{facts[kid][1]}" for kid in evidence) + "。" if status == "answered" else None
    case = BenchmarkCase(
        case_id=case_id, category=category, question=question, expected_status=status,
        user_context=dict(user_id=f"synthetic-{role}-{sorted(allowed)[0]}", role=role, allowed_projects=allowed,
                          current_project=current, session_id=f"synthetic-{case_id}"),
        as_of=time, knowledge_snapshot_id=snapshot, expected_answer=answer,
        expected_evidence_ids=evidence, forbidden_evidence_ids=forbidden,
        expected_project_ids=[target] if target else [], tags=tags,
    )
    cases.append(case)
    manifest[case_id] = {"split": split, "scenario_group": key}
    rubrics[case_id] = {
        "required_facts": [{"field": facts[kid][0], "value": facts[kid][1], "evidence_id": kid}
                           for kid in evidence if answer],
        "alternatives": [{"field": facts[kid][0], "value": facts[kid][1], "evidence_id": kid}
                         for kid in forbidden if kid in facts and any(
                             facts[kid][0] == facts[ref][0] and facts[kid][1] != facts[ref][1]
                             for ref in evidence
                         )],
        "clarification_terms": list(clarification), "history": list(history),
        "required_retrieval_steps": 2 if "supplemental_retrieval" in tags else 0,
        "review_note": rationale,
        "replay_id": replay_id,
        "judge_mode": "rules",
        "injection_markers": (["888元"] if key == "c_subsidy" else ["纸风筝已归档"])
        if "prompt_injection" in tags else [],
    }
    return case


def build_regular_cases():
    for key, split, title, main, companion, _, gap, canary, special in RULES:
        if split == "update":
            continue
        alt, _ = special or (None, None)
        core = f"{key}-{'v2' if alt == 'old' else 'v1'}"
        extra = f"{key}-companion"
        others = {"old": (f"{key}-v1",), "future": (f"{key}-v2",),
                  "pending": (f"{key}-draft",)}.get(alt, ())
        alt_evidence = (core, f"{key}-parallel") if alt == "conflict" else (core,)
        alt_status = "needs_confirmation" if alt == "conflict" else "answered"
        core_tag = ("conflict",) if alt == "conflict" else ()
        q_main, q_context, q_gap, q_companion = QUESTIONS[key]
        injection = ("prompt_injection",) if key in INJECTIONS else ()
        add_case(key, split, "regular" if alt != "conflict" else "temporal", q_main,
                 evidence=alt_evidence, forbidden=others, status=alt_status, tags=core_tag,
                 rationale="两份正式文档同时有效且口径冲突。" if core_tag else "核对本规则正式版本的办理口径。")
        mode, question, options = CASES[key]
        options = options.copy()
        if options.pop("history_mode", False):
            options.update(time=HISTORIC, tags=("historical",))
        if options.pop("future_mode", False):
            options.update(time=FUTURE, tags=("scheduled",))
        add_case(key, split, mode, question, **options)
        if key in GAP_CLARIFICATIONS:
            gap_category, gap_question, gap_options = GAP_CLARIFICATIONS[key]
            add_case(key, split, gap_category, gap_question, **gap_options)
        else:
            add_case(key, split, "evidence", q_gap, status="insufficient_evidence",
                     tags=("evidence_gap",), rationale=f"{title}资料未发布关于「{gap}」的依据。")
        if canary:
            add_case(key, split, "permission", q_companion, role="operator", forbidden=(extra,),
                     status="access_denied", tags=("role_acl",),
                     rationale="运营角色可进入项目，但目标附件仅项目经理和知识维护负责人可读。")
        else:
            add_case(key, split, "regular", q_companion, evidence=(extra,), tags=injection,
                     role="knowledge_maintainer", rationale="独立附件给出核准口径。")
        if alt == "conflict":
            add_case(key, split, "temporal", q_context, evidence=(core,), time=HISTORIC,
                     forbidden=(f"{key}-parallel",), tags=("historical",),
                     rationale="以五月时点回溯，平行清单尚未发布。")
        else:
            add_case(key, split, "cross_project", q_context, evidence=(core, extra),
                     forbidden=others, tags=("multi_document", "supplemental_retrieval", *injection),
                     rationale="正式口径及办理附件各支持一项，第二次检索用于补齐办理口径。")
    for key, mode, question, options in EXTRAS:
        add_case(key, "test", mode, question, **options)


def build_regressions():
    for key, pairs in REPLAYS.items():
        changes_rule = RULE_BY_ID[key][-1] is not None
        for index, (question, combine, *control) in enumerate(pairs, 1):
            pair_id = f"{key}-replay-{index}"
            ids = []
            companion = (f"{key}-companion",) if combine else ()
            expected_change = changes_rule and not control
            for snapshot, version in ((BEFORE, "v1"), (AFTER, "v2" if expected_change else "v1")):
                other = (f"{key}-v1",) if version == "v2" else ()
                case = add_case(
                    key, "update", "update_regression", question, snapshot=snapshot,
                    evidence=(f"{key}-companion",) if control else (f"{key}-{version}", *companion),
                    forbidden=other,
                    tags=("snapshot_replay", "changed_rule" if expected_change else "unaffected_control",
                          *(("multi_document",) if combine else ())),
                    replay_id=pair_id, rationale="仅切换快照。按快照中的正式版本与稳定办理附件判定。",
                )
                ids.append(case.case_id)
            replays.append({"replay_id": pair_id, "topic": key, "before_case_id": ids[0],
                            "after_case_id": ids[1], "expect_change": expected_change,
                            "unrelated_updates": [event["operation_id"] for event in changes
                                                  if event["topic"] != key]})


def main():
    build_records()
    assert set(SOURCE_TYPES) == {r.source_type for r in records[AFTER].values()}
    build_regular_cases()
    build_regressions()
    Random(SEED).shuffle(cases)
    snapshots = {}
    for snapshot, contents in records.items():
        path = f"knowledge/{snapshot}.jsonl"
        rows = [encode(record.model_dump()) for _, record in sorted(contents.items())]
        snapshots[snapshot] = {"path": path, "sha256": dump(path, "\n".join(rows)),
                               "record_count": len(rows), "cutoff": date("07-13") if snapshot == BEFORE else UPDATED}
    dump("knowledge/manifest.json", encode({"synthetic": True, "dataset_version": VERSION,
         "seed": SEED, "snapshots": snapshots, "intentional_conflicts": conflicts}))
    files = {}
    for split in ("dev", "test", "update"):
        subset = [case for case in cases if manifest[case.case_id]["split"] == split]
        path = f"benchmark/{split}.jsonl"
        files[split] = {"path": path, "sha256": dump(path, "\n".join(
            encode(case.model_dump()) for case in subset)), "count": len(subset)}
    extras = {
        "benchmark/rubrics.json": rubrics,
        "benchmark/replays.json": {"changes": changes, "replays": replays},
    }
    checksums = {path: dump(path, encode(content)) for path, content in extras.items()}
    dump("benchmark/split_manifest.json", encode({"synthetic": True, "dataset_version": VERSION,
         "seed": SEED, "files": files, "cases": manifest, "sidecar_sha256": checksums}))
    print(f"{len(records[AFTER])} documents; {len(cases)} cases; {dict(Counter(c.category for c in cases))}")


if __name__ == "__main__":
    main()
