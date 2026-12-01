"""Injectable deterministic completions for offline unit tests."""

from collections import deque
from collections.abc import Iterable

from pydantic import ValidationError

from contextguard.contracts import LLMRequest, LLMResponse, ModelError, ModelErrorCode, ModelOrigin


class FakeLLMProvider:
    origin = ModelOrigin.FAKE

    def __init__(self, replies: Iterable[str]) -> None:
        self._replies = deque(replies)

    def complete(self, request: LLMRequest) -> LLMResponse:
        try:
            content = self._replies.popleft()
        except IndexError:
            raise ModelError(ModelErrorCode.FAKE_EXHAUSTED) from None
        try:
            return LLMResponse(content=content, model="fake", origin=self.origin)
        except ValidationError:
            pass
        raise ModelError(ModelErrorCode.INVALID_RESPONSE)
