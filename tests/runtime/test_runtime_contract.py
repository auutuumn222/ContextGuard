import pytest
from pydantic import ValidationError

from contextguard.contracts import ActionDecision, AgentAction, SessionState, ToolResult, UserContext


def test_json_action_is_only_a_proposal():
    proposal = ActionDecision.model_validate_json('{"action":"search_knowledge","arguments":{"query":"规则"}}')
    assert proposal.action is AgentAction.SEARCH_KNOWLEDGE
    assert proposal.arguments == {"query": "规则"}
    with pytest.raises(ValidationError):
        ActionDecision.model_validate_json('{"action":"search_knowledge","session_id":"s"}')


def test_session_binding_and_scope():
    user = UserContext(user_id="u", session_id="s", role="member", allowed_projects={"p"})
    fields = {"identity": user, "session_id": "s", "knowledge_snapshot_id": "snap"}
    assert SessionState(**fields, confirmed_project_ids={"p"}).confirmed_project_ids == {"p"}
    with pytest.raises(ValidationError, match="scope"):
        SessionState(**fields, confirmed_project_ids={"other"})
    with pytest.raises(ValidationError, match="session ID"):
        SessionState(**(fields | {"session_id": "other"}))


def test_failed_tool_redacts_outputs():
    with pytest.raises(ValidationError, match="partial output"):
        ToolResult(tool_name="search", success=False, duration_ms=10, error="access_denied",
                   evidence_ids=("restricted",))
    with pytest.raises(ValidationError, match="required"):
        ToolResult(tool_name="search", success=False, duration_ms=10)
