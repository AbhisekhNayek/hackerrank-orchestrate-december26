from dataclasses import dataclass
from typing import Generic, Literal, Protocol, TypeVar

from pydantic import BaseModel

Reply = TypeVar("Reply", bound=BaseModel)
Origin = Literal["gemini", "cache", "mock", "fallback"]


@dataclass(frozen=True)
class Prompt(Generic[Reply]):
    version: str
    text: str
    schema_version: str
    schema: type[Reply]
    max_output_tokens: int = 256


@dataclass(frozen=True)
class MediaPart:
    label: str
    mime_type: str
    data: bytes


@dataclass(frozen=True)
class Generation(Generic[Reply]):
    origin: Origin
    value: Reply | None = None
    reason: str | None = None


class Provider(Protocol):
    def generate(self, prompt: Prompt[Reply], inputs: dict[str, object], *,
                 media: tuple[MediaPart, ...] = ()) -> Generation[Reply]: ...


class BoundedProvider:
    """Give one feature a portion of a provider's shared request budget."""

    def __init__(self, provider: Provider, limit: int, *, max_question_bytes: int | None = None):
        self.provider = provider
        self.remaining = limit
        self.max_question_bytes = max_question_bytes

    def generate(self, prompt: Prompt[Reply], inputs: dict[str, object], *,
                 media: tuple[MediaPart, ...] = ()) -> Generation[Reply]:
        if self.remaining <= 0:
            return Generation("fallback", reason="call_limit")
        if self.max_question_bytes and len(str(inputs.get("question", "")).encode("utf-8")) > self.max_question_bytes:
            return Generation("fallback", reason="intent_input_too_long")
        self.remaining -= 1
        return self.provider.generate(prompt, inputs, media=media)
