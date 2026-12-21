"""Request and response bodies. Unknown request fields are rejected."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from aiohttp import web
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.core.errors import ValidationFailed
from app.core.telemetry import OTHER, SERIES
from app.db.models import Role


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


Password = Annotated[str, Field(min_length=10, max_length=128)]


class RegisterBody(RequestBody):
    email: Annotated[str, Field(max_length=254)]
    password: Password


class LoginBody(RequestBody):
    # No minimum: a short password is simply a wrong one.
    email: Annotated[str, Field(max_length=254)]
    password: Annotated[str, Field(max_length=128)]


class PreferencesBody(RequestBody):
    save_history: bool


class DeleteAccountBody(RequestBody):
    password: Annotated[str, Field(max_length=128)]


class UpdateUserBody(RequestBody):
    role: Role | None = None
    is_active: bool | None = None


class PhoneRouteBody(RequestBody):
    user_id: uuid.UUID


MetricsWindow = Literal["1h", "6h", "24h", "7d", "14d"]


class MetricsQuery(RequestBody):
    window: MetricsWindow = "1h"


class MetricSeriesQuery(MetricsQuery):
    name: Annotated[str, Field(max_length=32)]
    # One value, or several joined by commas (`b=failed,timeout`), added up together.
    a: Annotated[str, Field(max_length=96)] = ""
    b: Annotated[str, Field(max_length=96)] = ""

    @model_validator(mode="after")
    def _declared(self) -> Self:
        series = SERIES.get(self.name)
        if series is None:
            raise ValueError("unknown series")
        for value, allowed in ((self.a, series.a), (self.b, series.b)):
            if not value:
                continue
            values = value.split(",")
            if len(set(values)) != len(values):
                raise ValueError("a dimension value is repeated")
            if any(v not in (*allowed, OTHER) for v in values):
                raise ValueError("unknown dimension value for this series")
        return self


class PageQuery(RequestBody):
    limit: Annotated[int, Field(ge=1, le=100)] = 20
    offset: Annotated[int, Field(ge=0, le=100_000)] = 0


class ConversationQuery(PageQuery):
    # PostgreSQL text cannot hold a NUL, so no conversation can contain one.
    q: Annotated[str, Field(max_length=100, pattern=r"^[^\x00]*$")] = ""
    # The browser sends moments, because only it knows the user's time zone.
    since: Annotated[AwareDatetime | None, Field(alias="from")] = None
    until: Annotated[AwareDatetime | None, Field(alias="to")] = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.since and self.until and self.since >= self.until:
            raise ValueError("'from' must be before 'to'")
        return self


class ResponseBody(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class UserOut(ResponseBody):
    id: uuid.UUID
    email: str
    role: Role
    save_history: bool
    created_at: datetime


class AdminUserOut(UserOut):
    is_active: bool


class MessageOut(ResponseBody):
    speaker: str
    text: str
    lang: str | None
    # Present only for a line that was translated during the call.
    translation: str | None = None
    translation_lang: str | None = None


class ConversationOut(ResponseBody):
    id: uuid.UUID
    channel: str
    started_at: datetime
    ended_at: datetime
    turns: int
    summary: dict[str, Any] | None


class ConversationDetailOut(ConversationOut):
    messages: list[MessageOut]


class PhoneCallOut(ResponseBody):
    id: uuid.UUID
    caller_masked: str
    started_at: datetime
    ended_at: datetime
    end_reason: str


class PhoneRouteOut(ResponseBody):
    number: str
    user_id: uuid.UUID


def _describe(exc: ValidationError) -> str:
    first = exc.errors(include_input=False, include_url=False, include_context=False)[0]
    where = ".".join(str(part) for part in first["loc"])
    return f"{where}: {first['msg']}" if where else first["msg"]


async def read_body[T: RequestBody](request: web.Request, model: type[T]) -> T:
    if request.content_type != "application/json":
        raise ValidationFailed("Send JSON.", code="invalid_content_type", status=415)
    try:
        return model.model_validate_json(await request.read())
    except ValidationError as exc:
        raise ValidationFailed(_describe(exc)) from None


def read_page(request: web.Request) -> PageQuery:
    return read_query(request, PageQuery)


def read_query[T: RequestBody](request: web.Request, model: type[T]) -> T:
    try:
        return model.model_validate(dict(request.query))
    except ValidationError as exc:
        raise ValidationFailed(_describe(exc)) from None


def read_id(request: web.Request, name: str = "id") -> uuid.UUID:
    try:
        return uuid.UUID(request.match_info[name])
    except ValueError:
        raise ValidationFailed("Invalid identifier.") from None


def respond(body: ResponseBody, status: int = 200) -> web.Response:
    return web.json_response(text=body.model_dump_json(), status=status)


def respond_page(model: type[ResponseBody], page: Any, query: PageQuery) -> web.Response:
    return web.json_response(
        {
            "items": [model.model_validate(i).model_dump(mode="json") for i in page.items],
            "total": page.total,
            "limit": query.limit,
            "offset": query.offset,
        }
    )
