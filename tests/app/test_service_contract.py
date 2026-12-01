from inspect import signature

from contextguard.contracts import WebApplicationService


def test_protected_web_ports_receive_trusted_actor():
    protected = ("submit_question", "reply_to_clarification", "get_evidence", "get_trace",
                 "list_knowledge", "get_version_history", "submit_feedback", "list_pending_changes",
                 "get_regression_result", "get_evaluation_report")
    for name in protected:
        assert "actor" in signature(getattr(WebApplicationService, name)).parameters
