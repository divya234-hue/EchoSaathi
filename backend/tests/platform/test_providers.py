"""Language model and voice clients when the provider misbehaves."""

import asyncio
import base64
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

import gnani
import tts
from app.core.config import LLMConfig
from app.core.errors import ProviderError
from app.core.resilience import CircuitBreaker, backoff
from app.integrations.chat import ChatClient, Completion, OpenAICompatible


class ScriptedProvider:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    def complete(self, messages, max_tokens, timeout_s):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Completion(answer)


class ChatClientTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.breaker = CircuitBreaker("test", threshold=2, cooldown_s=30, clock=lambda: self.now)
        patcher = patch("app.integrations.chat.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, provider, timeout_s=6.0):
        return ChatClient(self.breaker).ask(provider, [], 10, timeout_s)

    def test_a_transient_failure_is_retried_once(self):
        provider = ScriptedProvider(ProviderError("llm", "HTTP 503"), "fine")
        self.assertEqual((self.ask(provider), provider.calls), ("fine", 2))

    def test_a_refused_key_is_not_retried(self):
        provider = ScriptedProvider(ProviderError("llm", "HTTP 401", retryable=False))
        self.assertEqual((self.ask(provider), provider.calls), (None, 1))

    def test_there_is_no_retry_without_time_for_one(self):
        provider = ScriptedProvider(ProviderError("llm", "Timeout"))
        self.assertEqual((self.ask(provider, timeout_s=0.5), provider.calls), (None, 1))

    def test_a_provider_that_keeps_failing_is_left_alone_for_a_while(self):
        down = ProviderError("llm", "down", retryable=False)
        for _ in range(2):
            self.ask(ScriptedProvider(down))
        skipped = ScriptedProvider("fine")
        self.assertEqual((self.ask(skipped), skipped.calls), (None, 0))
        self.now = 31
        self.assertEqual(self.ask(skipped), "fine")
        self.assertFalse(self.breaker.is_open)


class OpenAICompatibleTest(unittest.TestCase):
    def complete(self, status=200, body=None, error=None):
        response = Mock(status_code=status)
        response.json.side_effect = None if body is not None else ValueError("not JSON")
        response.json.return_value = body
        with patch.object(requests, "post", return_value=response, side_effect=error):
            return OpenAICompatible(LLMConfig(api_key="k")).complete([], 5, 1.0)

    def test_usage_is_read(self):
        answer = self.complete(
            body={
                "choices": [{"message": {"content": "hi"}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 2},
            }
        )
        self.assertEqual(answer, Completion("hi", 7, 2))

    def test_unusable_answers_are_errors_without_details(self):
        for body in (None, [], {}, {"choices": []}, {"choices": [{"message": {"content": None}}]}):
            with self.assertRaises(ProviderError):
                self.complete(body=body)

    def test_only_transient_statuses_may_be_retried(self):
        for status, retryable in ((503, True), (429, True), (401, False), (400, False)):
            with self.assertRaises(ProviderError) as caught:
                self.complete(status)
            self.assertEqual(caught.exception.retryable, retryable)

    def test_a_network_error_never_quotes_the_request(self):
        with self.assertRaises(ProviderError) as caught:
            self.complete(error=requests.ConnectionError("Bearer sk-secret"))
        self.assertNotIn("secret", str(caught.exception))


class BackoffTest(unittest.TestCase):
    def test_delays_grow_and_are_capped(self):
        for attempt, highest in ((0, 1), (2, 4), (20, 8)):
            for _ in range(50):
                self.assertTrue(highest / 2 <= backoff(attempt, base=1, cap=8) <= highest)


class GnaniRetryTest(unittest.TestCase):
    def test_connection_errors_and_500s_are_retried(self):
        answers = [requests.ConnectionError(), Mock(status_code=500), Mock(status_code=200)]
        with patch.object(gnani.time, "sleep"):
            self.assertEqual(gnani._request(Mock(side_effect=answers)).status_code, 200)

    def test_the_last_error_is_raised(self):
        call = Mock(side_effect=requests.ConnectionError())
        with patch.object(gnani.time, "sleep"), self.assertRaises(requests.ConnectionError):
            gnani._request(call)
        self.assertEqual(call.call_count, 3)


def sse(*chunks):
    lines = [json.dumps({"audio": base64.b64encode(c).decode()}) for c in chunks]
    return [f"data: {line}".encode() for line in [*lines, '{"is_final": true}']]


class VoiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        for patcher in (
            patch.object(tts, "CACHE_DIR", folder.name),
            patch.object(tts, "backoff", lambda *_: 0),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def speak(self, response, emit=None):
        heard = []

        async def keep(chunk):
            heard.append(chunk)

        post = Mock()
        post.return_value.__enter__ = Mock(return_value=response)
        post.return_value.__exit__ = Mock(return_value=False)
        with patch.object(tts._SESSION, "post", post):
            try:
                await tts.stream_pcm("hello", emit or keep)
            finally:
                self.calls = post.call_count
        return heard

    async def test_a_sample_is_never_split_between_chunks(self):
        response = Mock(status_code=200, iter_lines=lambda: sse(b"\1\2\3", b"\4\5", b"\6"))
        heard = await self.speak(response)
        self.assertEqual(b"".join(heard), b"\1\2\3\4\5\6")
        self.assertTrue(all(len(chunk) % 2 == 0 for chunk in heard))
        self.assertEqual([p.suffix for p in self.cache.iterdir()], [".pcm"])

    async def test_a_refused_request_is_not_repeated(self):
        with self.assertRaises(ProviderError):
            await self.speak(Mock(status_code=401, text="key sk-secret"))
        self.assertEqual(self.calls, 1)

    async def test_undecodable_audio_is_a_failure_and_not_cached(self):
        lines = [b'data: {"audio": "%%%"}', b'data: {"is_final": true}']
        with self.assertRaises(RuntimeError):
            await self.speak(Mock(status_code=200, iter_lines=lambda: lines))
        self.assertEqual(list(self.cache.iterdir()), [])

    async def test_the_provider_stream_stops_when_the_listener_leaves(self):
        stopped = threading.Event()

        def endless():
            try:
                while True:
                    yield sse(b"\0\0" * 512)[0]
            finally:
                stopped.set()

        async def leave(_chunk):
            raise ConnectionResetError

        with self.assertRaises(ConnectionResetError):
            await self.speak(Mock(status_code=200, iter_lines=endless), leave)
        self.assertTrue(await asyncio.to_thread(stopped.wait, 5))

    async def test_the_oldest_clips_make_room(self):
        for n in range(4):
            clip = self.cache / f"{n}.pcm"
            clip.write_bytes(b"0" * 100)
            os.utime(clip, (n, n))
        with patch.object(tts, "CACHE_MAX_BYTES", 250):
            tts._store(str(self.cache / "new.pcm"), b"0" * 100)
        self.assertEqual({p.name for p in self.cache.iterdir()}, {"3.pcm", "new.pcm"})
