"""How provider outcomes are classified: by exception type and by the deadline,
never by the wording of an error's name."""

import asyncio
import unittest
from unittest.mock import Mock, patch

import requests

import stt
from app.core import telemetry
from app.core.config import LLMConfig
from app.core.errors import ProviderError
from app.core.resilience import CircuitBreaker
from app.core.telemetry import TelemetryStore
from app.integrations import chat
from app.integrations.chat import ChatClient, Completion, OpenAICompatible


class Recorded(unittest.TestCase):
    def setUp(self):
        self.store = TelemetryStore()
        patcher = patch.object(telemetry, "STORE", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def outcomes(self):
        return {k: v.count for k, v in self.store.summary("provider_requests", 60).items()}


class Provider:
    """Answers or fails, after moving a fake clock forward by `takes` seconds."""

    def __init__(self, clock, answer, takes=0.0):
        self.clock, self.answer, self.takes = clock, answer, takes

    def complete(self, messages, max_tokens, timeout_s):
        self.clock.now += self.takes
        if isinstance(self.answer, Exception):
            raise self.answer
        return Completion(self.answer)


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


class LanguageModelOutcomeTest(Recorded):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.breaker = CircuitBreaker("test", threshold=5, cooldown_s=60)
        for patcher in (
            patch.object(chat.time, "monotonic", self.clock),
            patch.object(chat.time, "sleep", lambda s: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, answer, takes=0.0, timeout_s=6.0):
        provider = Provider(self.clock, answer, takes)
        return ChatClient(self.breaker).ask(provider, [], 10, timeout_s, purpose="suggest")

    def test_the_flag_decides_not_the_name(self):
        # A name that mentions a timeout, from an error that was not one.
        self.ask(ProviderError("llm", "GatewayTimeoutPage", retryable=False))
        self.ask(ProviderError("llm", "slow", retryable=False, timeout=True))
        self.assertEqual(
            self.outcomes(), {("llm.suggest", "failed"): 1, ("llm.suggest", "timeout"): 1}
        )

    def test_an_answer_after_the_deadline_is_a_timeout_not_a_success(self):
        with self.assertLogs("app.integrations.chat", "WARNING") as logs:
            self.assertIsNone(self.ask("too late", takes=6.5))
        self.assertEqual(self.outcomes(), {("llm.suggest", "timeout"): 1})
        latency = self.store.summary("llm_latency", 60)
        self.assertEqual(set(latency), {("suggest", "timeout")})
        self.assertEqual(logs.records[0].getMessage(), "llm.late")
        self.assertEqual(self.breaker._failures, 1)  # slow counts against the provider

    def test_an_answer_in_time_is_a_success(self):
        self.assertEqual(self.ask("fine", takes=5.9), "fine")
        self.assertEqual(self.outcomes(), {("llm.suggest", "ok"): 1})


class HttpErrorTest(unittest.TestCase):
    def complete(self, error):
        with patch.object(requests, "post", side_effect=error):
            OpenAICompatible(LLMConfig(api_key="k")).complete([], 5, 1.0)

    def test_requests_timeouts_are_marked_by_type(self):
        for error, timed_out in (
            (requests.ReadTimeout(), True),
            (requests.ConnectTimeout(), True),
            (requests.ConnectionError(), False),
            (requests.TooManyRedirects(), False),
        ):
            with self.assertRaises(ProviderError) as caught:
                self.complete(error)
            self.assertEqual(caught.exception.timeout, timed_out, type(error).__name__)
            self.assertEqual(caught.exception.reason, type(error).__name__)

    def test_a_status_error_is_not_a_timeout(self):
        response = Mock(status_code=504)
        with (
            patch.object(requests, "post", return_value=response),
            self.assertRaises(ProviderError) as caught,
        ):
            OpenAICompatible(LLMConfig(api_key="k")).complete([], 5, 1.0)
        self.assertFalse(caught.exception.timeout)


class SlowHandshake(TimeoutError):
    """A timeout whose name is not "TimeoutError"."""


class NamedLikeATimeoutError(OSError):
    """Not a timeout, whatever its name says."""


class SpeechOutcomeTest(Recorded, unittest.IsolatedAsyncioTestCase):
    async def outcome_of(self, error):
        async def fail(*_):
            raise error

        with (
            patch.object(stt, "_open_prisma", fail),
            patch.object(stt, "MAX_RETRIES", 0),
            self.assertLogs("app.stt", "ERROR"),
        ):
            mic = stt.BrowserMic(lambda *_: None)
            await mic.start()
            self.addAsyncCleanup(mic.stop)
            self.assertFalse(await mic.wait_ready(5))
        outcomes = self.outcomes()
        outcomes.pop(("stt", "gave_up"))
        return outcomes

    async def test_a_timeout_is_known_by_its_type(self):
        self.assertEqual(await self.outcome_of(SlowHandshake()), {("stt", "timeout"): 1})
        self.store = TelemetryStore()
        with patch.object(telemetry, "STORE", self.store):
            got = await self.outcome_of(NamedLikeATimeoutError())
        self.assertEqual(got, {("stt", "failed"): 1})

    async def test_a_hung_connection_is_a_timeout(self):
        async def hang(*_):
            await asyncio.Event().wait()

        with patch.object(stt, "CONNECT_TIMEOUT_S", 0.02):
            self.assertEqual(await self.outcome_of_hang(hang), {("stt", "timeout"): 1})

    async def outcome_of_hang(self, hang):
        with (
            patch.object(stt, "_open_prisma", hang),
            patch.object(stt, "MAX_RETRIES", 0),
            self.assertLogs("app.stt", "ERROR"),
        ):
            mic = stt.BrowserMic(lambda *_: None)
            await mic.start()
            self.addAsyncCleanup(mic.stop)
            self.assertFalse(await mic.wait_ready(5))
        outcomes = self.outcomes()
        outcomes.pop(("stt", "gave_up"))
        return outcomes
