"""Read only explicitly released synthetic report artifacts."""

from collections import Counter
import json
from pathlib import Path
import re

from contextguard.contracts import BackendError, RecordNotFound
from contextguard.evaluation import Dataset


_REPORT_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}")
_METHODS = {"direct_llm", "vanilla_rag", "metadata_aware_rag", "contextguard_agent"}
_METRICS = {
    "answer_accuracy", "temporal_accuracy", "citation_validity", "citation_support",
    "expected_action_accuracy", "unauthorized_retrieval_rate", "unauthorized_disclosure_rate",
    "regression_pass_rate", "mean_latency_ms", "p95_latency_ms", "token_usage",
}
_SCOPES = {"pilot_dev", "smoke", "dev", "test", "update"}
_FAKE_ID = "framework-smoke"


class Reports:
    def __init__(self, root: Path, *, releases=("phase24-pilot",)):
        self.data = (root / "data").resolve()
        self.artifacts = (root / "results/baselines").resolve()
        if any(not _REPORT_ID.fullmatch(key) or key == _FAKE_ID for key in releases):
            raise ValueError("invalid released report ID")
        self.releases = tuple(dict.fromkeys(releases))

    @staticmethod
    def _file(root, *parts):
        path = root.joinpath(*parts)
        # Compare resolved names as well as containment to exclude symlinks and junction aliases.
        if not path.resolve().is_relative_to(root) or path.resolve() != path:
            raise RecordNotFound()
        return path

    def _json(self, root, *parts):
        return json.loads(self._file(root, *parts).read_text(encoding="utf-8"))

    def _rows(self, root, report_id, filename):
        path = self._file(root, report_id, filename)
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def catalog(self):
        ids = ((self.data, ("benchmark", "framework_smoke", "summary.json"), _FAKE_ID),
               *((self.artifacts, (key, "summary.json"), key) for key in self.releases))
        available = []
        for root, parts, key in ids:
            try:
                if self._file(root, *parts).is_file():
                    available.append(key)
            except RecordNotFound:
                continue
        return available

    def dataset(self):
        dataset = Dataset(self.data)
        splits = {split: dataset.load(split) for split in dataset.manifest["files"]}
        categories = Counter(case.category for cases in splits.values() for case in cases)
        documents = {record.source_uri for sid in dataset.snapshots.snapshot_ids
                     for record in dataset.snapshots.load(sid).values()}
        return {
            "version": dataset.manifest["dataset_version"],
            "documents": len(documents),
            "splits": {key: len(cases) for key, cases in splits.items()},
            "categories": dict(categories),
        }

    @staticmethod
    def _group(group):
        return {
            "cases": group.get("case_count"),
            "metrics": {key: {name: metric.get(name) for name in ("value", "n")}
                        for key, metric in group.get("metrics", {}).items() if key in _METRICS},
        }

    def get(self, report_id):
        if report_id not in self.catalog():
            raise RecordNotFound()
        try:
            if report_id == _FAKE_ID:
                summary = self._json(self.data, "benchmark", "framework_smoke", "summary.json")
                return {"id": report_id, "kind": "fake", "methods": {
                    "Fake Runner": {"update": self._group(summary["overall"])}
                }, "failures": []}
            summary = self._json(self.artifacts, report_id, "summary.json")
            if "configuration" in summary:
                return self._evaluation_report(report_id, summary)
            return self._released(report_id, summary)
        except (KeyError, OSError, ValueError, TypeError) as exc:
            raise BackendError() from exc

    def _evaluation_report(self, report_id, summary):
        config = summary["configuration"]
        split, mode, method = config["split"], config["mode"], config["method"]
        dataset = Dataset(self.data)
        split_meta = dataset.manifest["files"][split]
        if (config["dataset_version"] != dataset.manifest["dataset_version"]
                or config["split_sha256"] != split_meta["sha256"]):
            raise BackendError()
        rows = self._rows(self.artifacts, report_id, "cases.jsonl")
        fake = "fake" in config["model_origins"] or any(self._fake(row) for row in rows)
        if mode == "formal" and fake:
            raise BackendError()
        if fake and mode == "framework_smoke":
            kind, method = "fake", "Fake Runner"
        elif mode in {"formal", "non_formal"} and "live" in config["model_origins"] and method in _METHODS:
            if split in {"test", "update"}:
                ids = {key for key, info in dataset.manifest["cases"].items() if info["split"] == split}
                if (mode != "formal" or set(config["case_ids"]) != ids
                        or len(rows) != len(ids) or {row["case_id"] for row in rows} != ids):
                    raise BackendError()
            kind = {"dev": "development", "test": "formal", "update": "regression"}[split]
        else:
            raise BackendError()
        failures = []
        for row in rows:
            if not row["failures"]:
                continue
            result, observation = row["result"], row.get("observation") or {}
            response = observation.get("response") or {}
            failures.append({
                "method": method, "case": row["case_id"], "question": None, "answer": None,
                "status": response.get("status") or result.get("error_reason"),
                "expected": row.get("expected_status"), "errors": row["failures"],
                "citations": len(response.get("citations") or []), "latency_ms": result["latency_ms"],
                "usage": result.get("token_usage"), "projects": None, "role": None,
                "knowledge_ids": [], "snapshot": row["snapshot_id"],
            })
        return {"id": report_id, "kind": kind, "evaluator": config.get("evaluator_version"),
                "methods": {method: {split: self._group(summary["overall"])}}, "failures": failures}

    @staticmethod
    def _fake(row):
        observation = row.get("observation") or {}
        response = observation.get("response") or {}
        return "fake" in (observation.get("model_origins") or []) or "fake" in (response.get("model_origins") or [])

    def _released(self, report_id, summary):
        if summary.get("run_id") != report_id:
            raise BackendError()
        predictions = self._rows(self.artifacts, report_id, "predictions.jsonl")
        if summary.get("mode") != "live_development":
            raise BackendError()
        if any(self._fake(row) for row in predictions):
            raise BackendError()
        stage = summary.get("stage")
        if stage not in {"pilot", "full"}:
            raise BackendError()
        kind = "pilot" if stage == "pilot" else "development"
        methods = {
            method: {scope: self._group(group) for scope, group in groups.items() if scope in _SCOPES}
            for method, groups in summary["methods"].items() if method in _METHODS
        }
        rows = {(row["method"], row["case_id"], row.get("attempt_id")): row for row in predictions
                if row.get("split") in {"pilot_dev", "dev", "smoke"}}
        failures = []
        for failure in self._rows(self.artifacts, report_id, "failure_cases.jsonl"):
            key = (failure["method"], failure["case_id"], failure.get("attempt_id"))
            row = rows.get(key)
            if row is None or key[0] not in _METHODS:
                continue
            observation = row.get("observation") or {}
            response = observation.get("response") or {}
            answer = response.get("answer")
            # Artifact reports are aggregate for all identities. Case-level output is filtered in the service.
            failures.append({
                "method": key[0], "case": key[1], "question": row.get("question"),
                "answer": answer, "status": response.get("status") or row.get("error"),
                "expected": row.get("expected_status"), "errors": failure.get("failures", []),
                "citations": len(response.get("citations") or []), "latency_ms": row.get("latency_ms"),
                "usage": observation.get("token_usage"), "projects": observation.get("resolved_project_ids"),
                "role": row.get("user_role"),
                "knowledge_ids": sorted(set((observation.get("evidence_map") or {}).values())),
                "snapshot": row.get("snapshot_id"),
            })
        return {
            "id": report_id, "kind": kind, "evaluator": summary.get("evaluator_version"),
            "methods": methods, "failures": failures,
            "total_tokens": summary.get("cost_and_usage", {}).get("reported_total_tokens"),
        }
