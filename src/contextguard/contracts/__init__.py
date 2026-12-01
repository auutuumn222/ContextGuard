"""Public contracts shared by ContextGuard modules."""

from .agent import (
    AgentResponse, AgentState, AgentStatus, Citation, ConversationTurn, EvidenceConflict,
    QueryRequest, ResponseStatus, ToolCall,
)
from .common import AccessDenied, BackendError, ContextGuardError, RecordNotFound, WriteConflict
from .evaluation import BenchmarkCase, EvaluationResult, FormalEvaluationInput
from .interfaces import (
    AgentRunner, EmbeddingProvider, Evaluator, FeedbackService, KnowledgeIngestionService,
    KnowledgeRepository, LLMProvider, PermissionPolicy, Retriever, TraceRecorder,
)
from .knowledge import (
    FeedbackRecord, FeedbackStatus, IngestionRequest, IngestionResult, KnowledgeRecord,
    KnowledgeScope, KnowledgeStatus, UserContext,
)
from .model_io import (
    ChatMessage, LLMRequest, LLMResponse, ModelError, ModelErrorCode, ModelOrigin, TokenUsage,
)
from .retrieval import (
    AuthorizedRetrievalRequest, Evidence, EvidenceEligibility, ExcludedSummary,
    RetrievalMetadata, RetrievalRequest, RetrievalResult,
)
from .trace import TraceErrorCode, TraceEvent, TraceEventType, TraceMetadata, TraceSummary

__all__ = [
    "AccessDenied", "AgentResponse", "AgentRunner", "AgentState", "AgentStatus",
    "AuthorizedRetrievalRequest", "BackendError", "BenchmarkCase", "ChatMessage", "Citation",
    "ContextGuardError", "ConversationTurn", "EmbeddingProvider", "EvaluationResult",
    "Evaluator", "Evidence", "EvidenceConflict", "EvidenceEligibility", "ExcludedSummary",
    "FeedbackRecord", "FeedbackService", "FeedbackStatus", "FormalEvaluationInput",
    "IngestionRequest", "IngestionResult", "KnowledgeIngestionService", "KnowledgeRecord",
    "KnowledgeRepository", "KnowledgeScope", "KnowledgeStatus", "LLMProvider", "LLMRequest",
    "LLMResponse", "ModelError", "ModelErrorCode", "ModelOrigin", "PermissionPolicy",
    "QueryRequest", "RecordNotFound", "ResponseStatus", "RetrievalMetadata", "RetrievalRequest",
    "RetrievalResult", "Retriever", "TokenUsage", "ToolCall", "TraceErrorCode", "TraceEvent", "TraceEventType",
    "TraceMetadata", "TraceRecorder", "TraceSummary", "UserContext", "WriteConflict",
]
