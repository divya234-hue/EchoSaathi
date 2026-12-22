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
from collections import OrderedDict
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
        _clip_index(folder).commit(tmp, path, len(pcm))
    except OSError as exc:
        log.warning("tts.cache_write_failed", extra={"error": type(exc).__name__})


# The cache keeps an index of its clips instead of listing the folder on every
# store: listing thousands of clips per reply slowed every call (Phase 7B).
CACHE_RESCAN_S = 600.0       # how often the index is checked against the disk
_DELETE_ATTEMPTS = 8         # failed deletions one store tolerates before stopping


class _ClipIndex:
    """The clips in one cache folder, oldest first, and their total size.

    The folder is scanned once, on the first store; after that a store costs a
    dictionary update plus deleting whatever it evicts. Every CACHE_RESCAN_S one
    store also rescans the folder, outside the lock, to notice clips that others
    added or removed. Only `*.pcm` counts; the oldest clips (by write time) go first.
    """

    def __init__(self, folder):
        self.folder = folder
        self._lock = threading.Lock()
        self._clips = OrderedDict()  # name -> bytes, in eviction order (oldest first)
        self._total = 0              # includes clips whose deletion failed
        self._loaded = False
        self._scanned_at = 0.0
        self._rescanning = False
        self._changed = {}           # during a rescan: name -> bytes, or None if removed

    @property
    def total(self):
        with self._lock:
            return self._total

    def names(self):
        with self._lock:
            return list(self._clips)

    def _scan(self):
        """[(name, bytes)] of the folder's clips, oldest first. Raises OSError."""
        clips = []
        with os.scandir(self.folder) as entries:
            for entry in entries:
                if not entry.name.endswith(".pcm"):
                    continue
                try:
                    info = entry.stat()
                except FileNotFoundError:
                    continue         # removed while we looked
                clips.append((info.st_mtime, info.st_size, entry.name))
        clips.sort()
        return [(name, size) for _, size, name in clips]

    def _replace(self, clips):
        self._clips = OrderedDict(clips)
        self._total = sum(self._clips.values())
        self._loaded = True
        self._scanned_at = time.monotonic()

    def _put(self, name, size):
        old = self._clips.pop(name, None)    # the same text stored again
        if old is not None:
            self._total -= old
        self._clips[name] = size
        self._total += size
        if self._rescanning:
            self._changed.pop(name, None)
            self._changed[name] = size

    def _evict(self):
        """Delete the oldest clips until the total fits. Caller holds the lock."""
        kept = []
        failures = 0
        while self._total > CACHE_MAX_BYTES and self._clips and failures < _DELETE_ATTEMPTS:
            name, size = self._clips.popitem(last=False)   # constant time
            try:
                os.unlink(os.path.join(self.folder, name))
            except FileNotFoundError:
                pass                 # already gone: the space is free
            except OSError as exc:
                # Still on disk (on Windows, a clip being read cannot be deleted),
                # so it still counts and is retried by a later store.
                failures += 1
                kept.append((name, size))
                log.warning("tts.cache_evict_failed", extra={"error": type(exc).__name__})
                continue
            self._total -= size
            if self._rescanning:
                self._changed.pop(name, None)
                self._changed[name] = None
        if kept:
            for name, size in reversed(kept):     # back at the oldest end, in order
                self._clips[name] = size
                self._clips.move_to_end(name, last=False)
        if self._total > CACHE_MAX_BYTES:
            log.warning("tts.cache_over_limit",
                        extra={"bytes": self._total, "limit": CACHE_MAX_BYTES})

    def commit(self, tmp, path, size):
        """Rename a written clip into place, record it, then evict.

        Raises OSError only when the rename fails. The rename happens under the
        lock, so evicting an older copy of the same clip can never delete the new
        file: the eviction runs either before the rename or after the clip has
        become the newest entry.
        """
        with self._lock:
            os.replace(tmp, path)
            if not self._loaded:
                # One scan; stores arriving meanwhile wait for it instead of scanning.
                # The new clip is already on disk, so the scan includes it.
                try:
                    self._replace(self._scan())
                except OSError as exc:
                    # The clip is kept; the next store scans the folder again.
                    log.warning("tts.cache_scan_failed", extra={"error": type(exc).__name__})
                    return
            self._put(os.path.basename(path), size)
            self._evict()
            rescan = (not self._rescanning
                      and time.monotonic() - self._scanned_at >= CACHE_RESCAN_S)
            if rescan:
                self._rescanning = True
                self._changed = {}
        if rescan:
            self._rescan()

    def _rescan(self):
        try:
            clips = self._scan()
        except OSError as exc:
            log.warning("tts.cache_scan_failed", extra={"error": type(exc).__name__})
            with self._lock:
                self._rescanning = False
                self._changed = {}
                self._scanned_at = time.monotonic()   # try again after the interval
            return
        with self._lock:
            merged = dict(clips)
            # Stores and evictions that happened while we were scanning win over
            # what the scan saw, so a clip stored meanwhile is never dropped.
            for name, size in self._changed.items():
                merged.pop(name, None)
                if size is not None:
                    merged[name] = size
            self._rescanning = False
            self._changed = {}
            self._replace(merged.items())
            self._evict()


_indexes = {}
_indexes_lock = threading.Lock()


def _index_key(folder):
    return os.path.normcase(os.path.abspath(folder))


def _clip_index(folder):
    key = _index_key(folder)
    with _indexes_lock:
        index = _indexes.get(key)
        if index is None:
            index = _indexes[key] = _ClipIndex(key)
        return index


def _reset_clip_index(folder=None):
    """Forget the index of `folder` (every folder when None), as a restart would.

    For tests: the next store rebuilds it from the disk. Resetting one folder never
    touches another, so tests that each use their own folder stay independent.
    """
    with _indexes_lock:
        if folder is None:
            _indexes.clear()
        else:
            _indexes.pop(_index_key(folder), None)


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
