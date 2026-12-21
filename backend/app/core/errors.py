"""One error contract for HTTP and WebSocket clients: a stable code and safe text."""


class AppError(Exception):
    """An expected failure. `message` is shown to users, so it holds no internals."""

    status = 400
    code = "bad_request"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.code
        self.status = status or self.status
        self.headers = headers or {}


class ValidationFailed(AppError):
    status, code = 422, "validation_failed"


class Unauthorized(AppError):
    status, code = 401, "unauthorized"


class Forbidden(AppError):
    status, code = 403, "forbidden"


class NotFound(AppError):
    status, code = 404, "not_found"


class Conflict(AppError):
    status, code = 409, "conflict"


class RateLimited(AppError):
    status, code = 429, "rate_limited"

    def __init__(self, retry_after: int) -> None:
        super().__init__(
            "Too many attempts. Try again later.", headers={"Retry-After": str(retry_after)}
        )


class ProviderError(RuntimeError):
    """A speech, language or telephony provider failed. For logs, never for users."""

    def __init__(
        self, provider: str, reason: str, *, retryable: bool = True, timeout: bool = False
    ) -> None:
        super().__init__(f"{provider}: {reason}")
        self.provider = provider
        self.reason = reason
        self.retryable = retryable
        # Set from the exception's type where it is caught, never guessed from `reason`.
        self.timeout = timeout
