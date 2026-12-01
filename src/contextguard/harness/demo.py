"""Explicitly fake local demo model for exercising real retrieval and verification."""

import json
import re

from contextguard.contracts import LLMResponse, ModelOrigin
from contextguard.harness.evidence.rules import terms


class ExtractiveDemoModel:
    origin = ModelOrigin.FAKE

    def complete(self, request):
        body = json.loads(request.messages[1].content)
        if "tools" in body:
            tools = [tool["name"] if isinstance(tool, dict) else tool for tool in body["tools"]]
            assessment = body.get("assessment") or {}
            action = assessment.get("recommended_action")
            if ("retrieve_additional_evidence" in body["tool_history"] and
                    "finish" in tools and action == "retrieve_additional_evidence"):
                action = "finish"
            if action not in tools:
                action = "finish" if "finish" in tools else tools[0]
            arguments = {}
            if action == "retrieve_additional_evidence":
                arguments["query"] = f"政策 核准 办理口径 {body['question']}"
            output = {"action": action, "arguments": arguments}
        elif "current_user_query" in body:
            query_terms = terms(body["current_user_query"])
            candidates = []
            for bucket in ("active_evidence", "historical_evidence"):
                for record in body[bucket]:
                    for excerpt in record["excerpts"]:
                        if not excerpt["can_support_conclusion"]:
                            continue
                        for sentence in re.split(r"[。！？；\n]+", excerpt["content"]):
                            score = len(query_terms & terms(sentence))
                            if score and re.match(r"^[^：:]{2,48}[：:]\s*\S", sentence):
                                candidates.append((score, sentence, excerpt["evidence_id"], record["source_uri"]))
            if candidates:
                _, sentence, key, uri = max(candidates)
                output = {
                    "status": "answered", "answer": f"{sentence} [{key}]。",
                    "citations": [{"evidence_id": key, "source_uri": uri}],
                }
            else:
                output = {"status": "insufficient_evidence", "answer": None, "citations": []}
        elif "claims" in body:
            output = {"claims": [{"index": claim["index"], "verdict": "uncertain"}
                                 for claim in body["claims"]]}
        else:
            output = {"verdict": "uncertain"}
        return LLMResponse(
            content=json.dumps(output, ensure_ascii=False), model="offline-extractive", origin=self.origin,
        )
