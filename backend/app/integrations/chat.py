"""Chat completions behind one small interface, so the model can be replaced.

Blocking by design: callers run it in a worker thread and bound the wait.
"""

import logging
import time
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import requests

from app.core import metrics, telemetry
from app.core.config import LLMConfig
from app.core.errors import ProviderError
from app.core.resilience import CircuitBreaker, backoff

log = logging.getLogger(__name__)

Messages = list[dict[str, str]]
# Why `ask_outcome` has or lacks an answer. "breaker_open": not even attempted.
Outcome = Literal["ok", "failed", "timeout", "breaker_open"]

ATTEMPTS = 2
MIN_ATTEMPT_S = 1.0  # less time than this left is not worth another request
RETRYABLE = {408, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class ChatProvider(Protocol):
    def complete(self, messages: Messages, max_tokens: int, timeout_s: float) -> Completion:
        """One completion, or `ProviderError`."""
        ...


class OpenAICompatible:
    """Any `/chat/completions` endpoint. The defaults suit OpenCode Go."""

    def __init__(self, config: LLMConfig) -> None:
        self._config = config

    def complete(self, messages: Messages, max_tokens: int, timeout_s: float) -> Completion:
        config = self._config
        try:
            response = requests.post(
                f"{config.base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {config.api_key}",
                    "x-opencode-session": config.session,
                    "Content-Type": "application/json",
                },
                json={
                    "model": config.model,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": 0,
                    "thinking": {"type": "disabled"},
                },
                timeout=timeout_s,
            )
        except requests.RequestException as exc:
            timed_out = isinstance(exc, requests.Timeout)
            raise ProviderError("llm", type(exc).__name__, timeout=timed_out) from None
        status = response.status_code
        if status != 200:
            raise ProviderError("llm", f"HTTP {status}", retryable=status in RETRYABLE)
        return _parse(response)


def _parse(response: requests.Response) -> Completion:
    try:
        body: Any = response.json()
        text = body["choices"][0]["message"]["content"]
        usage = body.get("usage")
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise ProviderError("llm", "unexpected response", retryable=False) from None
    if not isinstance(text, str):
        raise ProviderError("llm", "empty response", retryable=False)

    def tokens(name: str) -> int:
        count = usage.get(name) if isinstance(usage, dict) else None
        return count if isinstance(count, int) and count > 0 else 0

    return Completion(text, tokens("prompt_tokens"), tokens("completion_tokens"))


def _ms(started: float) -> float:
    return (time.monotonic() - started) * 1000


class ChatClient:
    """Adds a total deadline, one retry, a circuit breaker and metrics."""

    def __init__(self, breaker: CircuitBreaker) -> None:
        self._breaker = breaker

    def ask(
        self,
        provider: ChatProvider,
        messages: Messages,
        max_tokens: int,
        timeout_s: float,
        purpose: str = "",
    ) -> str | None:
        """The answer, or None. Suggestions are optional, so failures never raise.

        `purpose` ("suggest", "summary", "translate") only labels the measurements.
        """
        return self.ask_outcome(provider, messages, max_tokens, timeout_s, purpose)[0]

    def ask_outcome(
        self,
        provider: ChatProvider,
        messages: Messages,
        max_tokens: int,
        timeout_s: float,
        purpose: str = "",
    ) -> tuple[str | None, Outcome]:
        """`ask`, also saying why there is no answer. Never raises."""
        provider_name = f"llm.{purpose}"
        if not self._breaker.allow():
            metrics.llm_requests.labels("skipped").inc()
            telemetry.record("provider_requests", a=provider_name, b="skipped")
            return None, "breaker_open"
        started = time.monotonic()
        deadline = started + timeout_s
        for attempt in range(ATTEMPTS):
            try:
                answer = provider.complete(messages, max_tokens, deadline - time.monotonic())
            except ProviderError as exc:
                delay = backoff(attempt)
                left = deadline - time.monotonic() - delay
                if exc.retryable and attempt + 1 < ATTEMPTS and left >= MIN_ATTEMPT_S:
                    time.sleep(delay)
                    continue
                self._breaker.failure()
                metrics.llm_requests.labels("failed").inc()
                outcome: Outcome = "timeout" if exc.timeout else "failed"
                telemetry.record("llm_latency", _ms(started), purpose, outcome)
                telemetry.record("provider_requests", a=provider_name, b=outcome)
                log.warning("llm.failed", extra={"reason": exc.reason, "attempts": attempt + 1})
                return None, outcome
            if time.monotonic() > deadline:
                # `requests` limits each socket wait, not the whole request, so an
                # answer can arrive after the deadline. Its caller has given up by
                # then: it is a timeout, not a success.
                self._breaker.failure()
                metrics.llm_requests.labels("failed").inc()
                telemetry.record("llm_latency", _ms(started), purpose, "timeout")
                telemetry.record("provider_requests", a=provider_name, b="timeout")
                log.warning("llm.late", extra={"attempts": attempt + 1})
                return None, "timeout"
            self._breaker.success()
            metrics.llm_requests.labels("ok").inc()
            metrics.llm_seconds.observe(time.monotonic() - started)
            metrics.llm_tokens.labels("input").inc(answer.input_tokens)
            metrics.llm_tokens.labels("output").inc(answer.output_tokens)
            telemetry.record("llm_latency", _ms(started), purpose, "ok")
            telemetry.record("provider_requests", a=provider_name, b="ok")
            telemetry.record("llm_tokens", answer.input_tokens, purpose, "input")
            telemetry.record("llm_tokens", answer.output_tokens, purpose, "output")
            return answer.text, "ok"
        return None, "failed"
