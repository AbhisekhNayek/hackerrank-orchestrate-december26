from pydantic import BaseModel, Field

from providers.base import Prompt
from schemas import SmokeReply

CONNECTIVITY = Prompt(
    version="connectivity-v1",
    text='Respond with this exact JSON object: {"status":"ok"}.',
    schema_version="connectivity-v1",
    schema=SmokeReply,
)


class MediaSmokeReply(BaseModel):
    visible_objects: list[str] = Field(min_length=1, max_length=3)


MEDIA_CONNECTIVITY = Prompt(
    version="media-connectivity-v1",
    text="Inspect the attached image bytes. List one to three plainly visible objects. Use short noun phrases.",
    schema_version="media-connectivity-v1",
    schema=MediaSmokeReply,
)
