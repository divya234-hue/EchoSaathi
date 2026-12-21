"""Messages the page may send. `web/src/types.ts` is the other half of this file."""

import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

MAX_REPLY_CHARS = 500
SUBPROTOCOL = "echosaathi.v1"
TICKET_PREFIX = "ticket."

# Why the server closed a connection. The page decides from these whether to reconnect.
CLOSE_CODES = {
    "signed_out": 4401,
    "expired": 4408,
    "replaced": 4409,
    "slow_client": 1013,
    "policy": 1008,
    "shutdown": 1001,
}


class ClientMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Reply(ClientMessage):
    type: Literal["reply"]
    text: Annotated[str, Field(max_length=MAX_REPLY_CHARS)]
    # Lets a resent reply be recognised instead of spoken twice.
    id: Annotated[str, Field(max_length=64)] | None = None


class EndCall(ClientMessage):
    type: Literal["end_call"]
    lang: Annotated[str, Field(max_length=16)] | None = None


class NewCall(ClientMessage):
    type: Literal["new_call"]


class StartCapture(ClientMessage):
    type: Literal["start_capture"]


class SetVoice(ClientMessage):
    type: Literal["set_voice"]
    mode: Literal["default", "cloned"] = "default"


class SetPhoneLine(ClientMessage):
    type: Literal["set_phone_line"]
    enabled: bool = False


class SetClonedVoice(ClientMessage):
    type: Literal["set_cloned_voice"]
    enabled: bool = False


class SetTranslation(ClientMessage):
    """Translate this page's transcripts into `target`. Optional: older pages never send it."""

    type: Literal["set_translation"]
    enabled: bool = False
    # A language code such as "en" or "hi-IN"; the server checks it is configured.
    target: Annotated[str, Field(max_length=16)] | None = None


_MODELS: dict[str, type[ClientMessage]] = {
    "reply": Reply,
    "end_call": EndCall,
    "new_call": NewCall,
    "start_capture": StartCapture,
    "set_voice": SetVoice,
    "set_phone_line": SetPhoneLine,
    "set_cloned_voice": SetClonedVoice,
    "set_translation": SetTranslation,
}


class MalformedMessage(ValueError):
    """Not a JSON object, so not this protocol at all."""


class InvalidMessage(ValueError):
    """A known message type with the wrong contents."""


def parse(raw: str) -> ClientMessage | None:
    """One message, or None for a type this version does not know."""
    try:
        data: Any = json.loads(raw)
    except (json.JSONDecodeError, RecursionError):
        raise MalformedMessage("not JSON") from None
    if not isinstance(data, dict):
        raise MalformedMessage("not an object")
    kind = data.get("type")
    model = _MODELS.get(kind) if isinstance(kind, str) else None
    if model is None:
        return None
    try:
        return model.model_validate(data)
    except ValidationError:
        raise InvalidMessage(str(kind)) from None
