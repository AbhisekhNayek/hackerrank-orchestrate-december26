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
