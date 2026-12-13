from collections import deque
from collections.abc import Iterable

from pydantic import ValidationError

from providers.base import Generation, MediaPart, Prompt, Reply


class MockProvider:
    """Supplies queued structured responses without importing or calling the SDK."""

    def __init__(self, responses: Iterable[str]):
        self.responses = deque(responses)
        self.calls = 0

    def generate(self, prompt: Prompt[Reply], inputs: dict[str, object], *,
                 media: tuple[MediaPart, ...] = ()) -> Generation[Reply]:
        self.calls += 1
        if not self.responses:
            return Generation("fallback", reason="mock_exhausted")
        try:
            return Generation("mock", prompt.schema.model_validate_json(self.responses.popleft()))
        except ValidationError:
            return Generation("fallback", reason="invalid_response")
