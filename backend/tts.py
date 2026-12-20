"""Text -> speech, streamed to the speaker, cached on disk.

Cost is per character, so every clip is cached by (text, voice, model, rate).
A repeat costs nothing and returns instantly — which is what makes rehearsal
and a live demo affordable.
"""
import asyncio
import base64
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import requests

import gnani
from app.core.errors import ProviderError
from app.core.resilience import backoff
from gnani import BASE, HDR, RETRY_STATUS

log = logging.getLogger("app.tts")

# sounddevice initialises PortAudio the moment it is imported, and raises if the
# machine has no audio server. Import it lazily so the server can boot headless
# and report mic: false instead of dying at import time.

CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "tts")
EMBEDDING_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "embedding.json")
VOICE = "Shivani"
MODEL = "timbre-v3.0"
MODEL_CLONE = "vachana-vc-v1"
RATE = 16000

# Seconds to connect, and the longest silence between two pieces of a reply.
TIMEOUT = (5, 30)
CACHE_MAX_BYTES = 200 * 1024 * 1024     # the oldest clips go first

MODE_DEFAULT = "default"
MODE_CLONED = "cloned"
DEFAULT_LANG = "hi-IN"


def reply_language(lang: str | None) -> str:
    """The language Timbre should speak: the caller's, or Hindi by default.

    Prisma reports region-tagged codes (`hi-IN`); a bare code is completed with
    `-IN` because every language this app meets is Indian or English-in-India.
    """
    text = (lang or "").strip()
    if not text:
        return DEFAULT_LANG
    return text if "-" in text else f"{text}-IN"


def effective_mode(mode: str, lang: str | None) -> str:
    """Cloned only when a clone exists *and* the reply is Hindi.

    `vachana-vc-v1` takes an embedding, not a language, so a cloned reply is
    Hindi-shaped by construction. Timbre v3.0's default voices each speak all
    ten languages, so a non-Hindi reply uses the default voice instead of
    speaking Bengali with a Hindi clone (D-012 amendment).
    """
    if mode != MODE_CLONED or not has_clone():
        return MODE_DEFAULT
    return MODE_CLONED if reply_language(lang).lower().startswith("hi") else MODE_DEFAULT


def _load_embedding(path=EMBEDDING_PATH):
    """The cloned-voice embedding, or None when the file is absent or broken."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("speaker_embedding")
    except (OSError, ValueError):
        return None


EMBEDDING = _load_embedding()


def has_clone():
    return EMBEDDING is not None


def _key(text, voice, model, rate, mode=MODE_DEFAULT, lang=DEFAULT_LANG):
    h = hashlib.sha1(  # noqa: S324  (a cache key)
        f"{text}|{voice}|{model}|{rate}|{mode}|{reply_language(lang)}".encode()
    ).hexdigest()[:16]
    return os.path.join(CACHE_DIR, f"{h}.pcm")


_SESSION = requests.Session()      # reuse the TLS connection between replies


def parse_sse_lines(lines):
    """Timbre's SSE lines -> raw s16le chunks.

    A good stream closes with `{"is_final": true}`. One that stops without it is
    a dropped connection, not a short sentence, and one that carries no audio at
    all is a silent failure. Both are raised: a reply the caller never heard must
    not be cached, and must not be reported as spoken either.
    """
    final = False
    audio = False
    for raw in lines:
        if not raw or not raw.startswith(b"data:"):
            continue
        body = raw[5:].strip()
        if not body:
            continue
        try:
            d = json.loads(body)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if chunk := d.get("audio"):
            try:
                pcm = base64.b64decode(chunk, validate=True)
            except (TypeError, ValueError):
                raise RuntimeError("TTS sent undecodable audio") from None
            audio = True
            yield pcm
        if d.get("is_final"):
            final = True
            break
    if not final:
        raise RuntimeError("TTS stream ended without is_final (truncated)")
    if not audio:
        raise RuntimeError("TTS produced no audio")


def _sse_stream(text, voice, model, rate, lang=DEFAULT_LANG):
    """Yield raw s16le chunks as the server produces them."""
    payload = {
        "text": text,
        "voice": voice,
        "model": model,
        "language": reply_language(lang),
        "speed": 1.0,
        "audio_config": {
            "sample_rate": rate,
            "num_channels": 1,
            "sample_width": 2,
            "encoding": "linear_pcm",
            "container": "raw",
        },
    }
    with _SESSION.post(f"{BASE}/api/v1/tts/sse", headers=HDR, json=payload,
                       stream=True, timeout=TIMEOUT) as r:
        if r.status_code != 200:
            raise ProviderError("tts", f"HTTP {r.status_code}",
                                retryable=r.status_code in RETRY_STATUS)
        yield from parse_sse_lines(r.iter_lines())


def _store(path, pcm):
    """Keep a complete clip. Best effort: the reply was already heard."""
    folder = os.path.dirname(path)
    try:
        os.makedirs(folder, exist_ok=True)
        # Renamed into place, so another call never reads half a clip.
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(pcm)
        os.replace(tmp, path)
        _prune(folder)
    except OSError as exc:
        log.warning("tts.cache_write_failed", extra={"error": type(exc).__name__})


def _prune(folder):
    clips = []
    for clip in Path(folder).glob("*.pcm"):
        try:
            info = clip.stat()
        except OSError:
            continue                     # another call removed it
        clips.append((info.st_mtime, info.st_size, clip))
    excess = sum(size for _, size, _ in clips) - CACHE_MAX_BYTES
    for _, size, clip in sorted(clips):
        if excess <= 0:
            return
        clip.unlink(missing_ok=True)
        excess -= size


def _play_and_cache(text, voice, model, rate, mode=MODE_DEFAULT,
                    lang=DEFAULT_LANG):
    """Blocking: stream to the speaker and accumulate to the cache. -> ms."""
    import sounddevice as sd

    path = _key(text, voice, model, rate, mode, lang)
    t0 = time.time()
    first = None
    pcm = bytearray()

    with sd.RawOutputStream(samplerate=rate, channels=1, dtype="int16") as out:
        for chunk in _sse_stream(text, voice, model, rate, lang):
            if first is None:
                first = (time.time() - t0) * 1000
            pcm.extend(chunk)
            out.write(chunk)
        out.write(b"\x00" * 32)          # drain

    _store(path, bytes(pcm))
    return int(first or 0), path


def _wav_pcm(path):
    import wave

    with wave.open(path) as w:
        return w.readframes(w.getnframes())


def _clone_and_cache(text, rate=RATE, lang=DEFAULT_LANG):
    """Blocking: clone endpoint (non-streaming) -> pcm cache. -> pcm."""
    path = _key(text, MODE_CLONED, MODEL_CLONE, rate, MODE_CLONED, lang)
    with tempfile.TemporaryDirectory() as folder:
        pcm = _wav_pcm(gnani.tts_cloned(
            text, EMBEDDING, out=os.path.join(folder, "clip.wav"), rate=rate))
    _store(path, pcm)
    return pcm


def _play_and_cache_cloned(text, lang=DEFAULT_LANG):
    """Blocking: cloned pcm -> speaker. -> ms to first audio."""
    import sounddevice as sd

    t0 = time.time()
    pcm = _clone_and_cache(text, RATE, lang)
    ttfa = int((time.time() - t0) * 1000)
    sd.play(np.frombuffer(pcm, dtype=np.int16), RATE)
    sd.wait()
    return ttfa


def _play_cached(path, rate):
    import sounddevice as sd

    pcm = np.fromfile(path, dtype=np.int16)
    sd.play(pcm, rate)
    sd.wait()


async def speak(text, voice=VOICE, model=MODEL, rate=RATE,
                mode=MODE_DEFAULT, lang=DEFAULT_LANG):
    """Say `text` out loud. Returns (ttfa_ms, cached).

    `mode` is "cloned" only when an embedding was loaded; asking for the cloned
    voice without one falls back to the default voice instead of failing.
    `lang` is the language of the words, normally the caller's (`Call.reply_lang`).
    """
    effective = effective_mode(mode, lang)

    if effective == MODE_CLONED:
        path = _key(text, MODE_CLONED, MODEL_CLONE, rate, MODE_CLONED, lang)
        if os.path.exists(path):
            await asyncio.to_thread(_play_cached, path, rate)
            return 0, True
        ttfa = await asyncio.to_thread(_play_and_cache_cloned, text, lang)
        return ttfa, False

    path = _key(text, voice, model, rate, MODE_DEFAULT, lang)
    if os.path.exists(path):
        await asyncio.to_thread(_play_cached, path, rate)
        return 0, True
    ttfa, _ = await asyncio.to_thread(_play_and_cache, text, voice, model, rate,
                                      MODE_DEFAULT, lang)
    return ttfa, False


def _chunks(pcm, size=32 * 1024):
    for i in range(0, len(pcm), size):
        yield pcm[i:i + size]


def cached_path(text, lang=DEFAULT_LANG, rate=RATE):
    """The file `stream_pcm` would keep this text in, on the default voice.

    The carrier leg speaks with the default voice (`mode=MODE_DEFAULT`), so its
    cache key is this one. A cloned reply uses a different key.
    """
    return _key(text, VOICE, MODEL, rate, MODE_DEFAULT, lang)


def is_cached(text, lang=DEFAULT_LANG, rate=RATE):
    return os.path.exists(cached_path(text, lang, rate))


async def warm(text, lang=DEFAULT_LANG, rate=RATE):
    """Synthesise `text` into the cache without playing it. -> the path.

    Used for the acknowledgement the carrier leg speaks while the real reply is
    still being generated: one synthesis buys an instant first word on every
    later call, so the work is done off the critical path.
    """
    path = cached_path(text, lang, rate)
    if os.path.exists(path):
        return path

    async def discard(_chunk):
        pass

    await stream_pcm(text, discard, rate=rate, lang=lang)
    return path


async def stream_pcm(text, emit, voice=VOICE, model=MODEL, rate=RATE,
                     mode=MODE_DEFAULT, lang=DEFAULT_LANG):
    """Say `text` into an async sink instead of the speaker. -> (ttfa_ms, cached).

    Talk mode (`?mode=talk`) plays the reply on the phone, so the same Timbre
    stream goes out over the page's websocket as it arrives instead of into a
    `RawOutputStream`. Cached clips replay from disk and report 0 ms, exactly
    like `speak`. `emit` is awaited on the event loop with raw s16le chunks.
    """
    effective = effective_mode(mode, lang)

    if effective == MODE_CLONED:
        path = _key(text, MODE_CLONED, MODEL_CLONE, rate, MODE_CLONED, lang)
        if os.path.exists(path):
            for chunk in _chunks(await asyncio.to_thread(Path(path).read_bytes)):
                await emit(chunk)
            return 0, True
        t0 = time.time()
        pcm = await asyncio.to_thread(_clone_and_cache, text, rate, lang)
        ttfa = int((time.time() - t0) * 1000)
        for chunk in _chunks(pcm):
            await emit(chunk)
        return ttfa, False

    path = _key(text, voice, model, rate, MODE_DEFAULT, lang)
    if os.path.exists(path):
        for chunk in _chunks(await asyncio.to_thread(Path(path).read_bytes)):
            await emit(chunk)
        return 0, True
    return await _stream_sse_to(text, emit, voice, model, rate, path, lang)


_DONE = object()


def _produce(args, path, put, cancelled):
    """Worker thread: hand over whole samples as they arrive, then cache them."""
    pcm = bytearray()
    sent = 0
    stream = _sse_stream(*args)
    try:
        for chunk in stream:
            if cancelled.is_set():
                return
            pcm.extend(chunk)
            whole = len(pcm) - len(pcm) % 2      # never split a 16-bit sample
            if whole > sent:
                put(bytes(pcm[sent:whole]))
                sent = whole
        # Only a complete stream is cached: a truncated clip would replay as a
        # half sentence and report 0 ms.
        if sent:
            _store(path, bytes(pcm[:sent]))
        put(_DONE)
    except Exception as exc:
        put(exc)
    finally:
        if hasattr(stream, "close"):
            stream.close()                       # frees the provider connection


async def _stream_sse_to(text, emit, voice, model, rate, path,
                         lang=DEFAULT_LANG):
    """Bridge the blocking SSE loop to the event loop without buffering it all.

    Retried once when a stream dies before any audio reached the caller: Timbre
    intermittently answers with a stream that carries no audio or stops early,
    and a reply the caller never hears is worse than a second attempt. Once
    audio has left, a retry would repeat the sentence, so the error is raised.
    """
    loop = asyncio.get_running_loop()
    started = time.monotonic()
    ttfa = None

    for attempt in range(2):
        queue: asyncio.Queue = asyncio.Queue()
        cancelled = threading.Event()

        def put(item, queue=queue):
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                pass                             # the server has shut down

        # Not awaited: if the listener leaves, the thread stops at its next chunk.
        loop.run_in_executor(None, _produce, (text, voice, model, rate, lang),
                             path, put, cancelled)
        try:
            while (item := await queue.get()) is not _DONE:
                if isinstance(item, Exception):
                    raise item
                if ttfa is None:
                    ttfa = int((time.monotonic() - started) * 1000)
                await emit(item)
            return ttfa or 0, False
        except Exception as exc:
            if attempt or ttfa is not None or not getattr(exc, "retryable", True):
                raise
            log.warning("tts.retrying", extra={"error": type(exc).__name__})
        finally:
            cancelled.set()
        await asyncio.sleep(backoff(attempt))
    raise AssertionError("unreachable")


def cache_stats():
    if not os.path.isdir(CACHE_DIR):
        return 0, 0
    files = os.listdir(CACHE_DIR)
    total = sum(os.path.getsize(os.path.join(CACHE_DIR, f)) for f in files)
    return len(files), total
