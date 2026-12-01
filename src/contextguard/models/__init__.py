"""Model adapters with explicit construction and no import-time network access."""

from .fake import FakeLLMProvider
from .openai_compatible import OpenAICompatibleLLMProvider
from .settings import LLMSettings

__all__ = ["FakeLLMProvider", "LLMSettings", "OpenAICompatibleLLMProvider"]
