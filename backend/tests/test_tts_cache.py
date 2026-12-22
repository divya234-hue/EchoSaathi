"""The speech cache: bounded work per store, the size limit, concurrency, failures."""

import contextlib
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import tts


def on_disk(folder):
    return sum(p.stat().st_size for p in Path(folder).glob("*.pcm"))


class CacheCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        tts._reset_clip_index(self.folder)
        self.addCleanup(tts._reset_clip_index, self.folder)

    def clip(self, name, size=100, age=None):
        path = Path(self.folder) / name
        path.write_bytes(b"0" * size)
        if age is not None:
            os.utime(path, (age, age))
        return path

    def store(self, name, size=100):
        tts._store(os.path.join(self.folder, name), b"0" * size)

    def index(self):
        return tts._clip_index(self.folder)

    def names(self):
        return {p.name for p in Path(self.folder).iterdir()}


class CountingScans:
    """Counts full scans and folder listings while it is active."""

    def __init__(self, delay=0.0):
        self.scans = 0
        self.listings = 0
        self.delay = delay
        self._lock = threading.Lock()
        original_scan = tts._ClipIndex._scan
        original_scandir = os.scandir
        original_glob = Path.glob

        def scan(index):
            with self._lock:
                self.scans += 1
            if self.delay:
                time.sleep(self.delay)
            return original_scan(index)

        def scandir(*a, **k):
            with self._lock:
                self.listings += 1
            return original_scandir(*a, **k)

        def glob(*a, **k):
            with self._lock:
                self.listings += 1
            return original_glob(*a, **k)

        self.patches = [
            patch.object(tts._ClipIndex, "_scan", scan),
            patch.object(tts.os, "scandir", scandir),
            patch.object(Path, "glob", glob),
        ]

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()


class BoundedWorkTest(CacheCase):
    def test_one_scan_serves_every_later_store(self):
        for n in range(2000):
            self.clip(f"old{n}.pcm", size=10, age=n)
        with patch.object(tts, "CACHE_MAX_BYTES", 10**9), CountingScans() as seen:
            for n in range(300):
                self.store(f"new{n}.pcm", size=10)
        self.assertEqual(seen.scans, 1)
        self.assertEqual(seen.listings, 1)       # the one scan; no glob or stat per store
        self.assertEqual(self.index().total, 2300 * 10)

    def test_work_per_store_does_not_grow_with_the_cache(self):
        listings = []
        for existing in (10, 3000):
            tts._reset_clip_index(self.folder)
            for p in Path(self.folder).glob("*.pcm"):
                p.unlink()
            for n in range(existing):
                self.clip(f"old{n}.pcm", size=1, age=n)
            self.store("first.pcm", size=1)      # builds the index
            with patch.object(tts, "CACHE_MAX_BYTES", 10**9), CountingScans() as seen:
                for n in range(200):
                    self.store(f"new{n}.pcm", size=1)
            listings.append((seen.scans, seen.listings))
        self.assertEqual(listings, [(0, 0), (0, 0)])

    def test_each_store_deletes_only_what_it_evicts(self):
        for n in range(500):
            self.clip(f"old{n}.pcm", size=100, age=n)
        deleted = []
        unlink = os.unlink

        def counted(path):
            deleted.append(os.path.basename(path))
            unlink(path)

        with patch.object(tts, "CACHE_MAX_BYTES", 500 * 100), \
                patch.object(tts.os, "unlink", counted):
            for n in range(20):
                self.store(f"new{n}.pcm")
        self.assertEqual(deleted, [f"old{n}.pcm" for n in range(20)])


class LimitTest(CacheCase):
    def test_the_disk_never_stays_over_the_limit(self):
        with patch.object(tts, "CACHE_MAX_BYTES", 1000):
            for n in range(50):
                self.store(f"{n}.pcm", size=70 + n % 7)
                self.assertLessEqual(on_disk(self.folder), 1000)
                self.assertEqual(self.index().total, on_disk(self.folder))

    def test_the_oldest_clips_go_first(self):
        for n in range(4):
            self.clip(f"{n}.pcm", age=n)
        with patch.object(tts, "CACHE_MAX_BYTES", 250):
            self.store("new.pcm")
        self.assertEqual(self.names(), {"3.pcm", "new.pcm"})

    def test_the_same_clip_stored_twice_counts_once(self):
        with patch.object(tts, "CACHE_MAX_BYTES", 250):
            self.store("a.pcm")
            self.store("b.pcm")
            self.store("a.pcm")
            self.store("a.pcm")
        self.assertEqual(self.names(), {"a.pcm", "b.pcm"})
        self.assertEqual(self.index().total, 200)
        self.assertEqual(self.index().names(), ["b.pcm", "a.pcm"])   # a is now newest

    def test_a_clip_larger_than_the_limit_is_not_kept(self):
        self.clip("old.pcm", age=1)
        with patch.object(tts, "CACHE_MAX_BYTES", 250):
            self.store("huge.pcm", size=300)
        self.assertEqual(self.names(), set())
        self.assertEqual(self.index().total, 0)

    def test_only_clips_count(self):
        (Path(self.folder) / "notes.txt").write_bytes(b"x" * 1000)
        (Path(self.folder) / "half.tmp").write_bytes(b"x" * 1000)
        with patch.object(tts, "CACHE_MAX_BYTES", 250):
            self.store("a.pcm")
            self.store("b.pcm")
        self.assertEqual(self.names(), {"notes.txt", "half.tmp", "a.pcm", "b.pcm"})

    def test_the_limit_is_two_hundred_megabytes(self):
        self.assertEqual(tts.CACHE_MAX_BYTES, 200 * 1024 * 1024)

    def test_a_clip_appears_whole_or_not_at_all(self):
        replaced = []
        real_replace = os.replace

        def replace(src, dst):
            replaced.append((Path(src).suffix, Path(src).read_bytes()))
            real_replace(src, dst)

        with patch.object(tts.os, "replace", replace):
            self.store("a.pcm", size=64)
        self.assertEqual(replaced, [(".tmp", b"0" * 64)])
        self.assertEqual(self.names(), {"a.pcm"})


class RestartTest(CacheCase):
    def test_the_index_is_rebuilt_from_the_disk_after_a_restart(self):
        with patch.object(tts, "CACHE_MAX_BYTES", 10**6):
            for n in range(5):
                self.store(f"{n}.pcm")
        for n in range(5):
            os.utime(Path(self.folder) / f"{n}.pcm", (100 + n, 100 + n))
        tts._reset_clip_index()                  # a new process knows nothing
        with patch.object(tts, "CACHE_MAX_BYTES", 450), CountingScans() as seen:
            self.store("after.pcm")
        self.assertEqual(seen.scans, 1)
        self.assertEqual(self.names(), {"2.pcm", "3.pcm", "4.pcm", "after.pcm"})
        self.assertEqual(self.index().names(), ["2.pcm", "3.pcm", "4.pcm", "after.pcm"])
        self.assertEqual(self.index().total, on_disk(self.folder))

    def test_clips_from_an_earlier_run_count_towards_the_limit(self):
        for n in range(10):
            self.clip(f"earlier{n}.pcm", age=n)
        with patch.object(tts, "CACHE_MAX_BYTES", 500):
            self.store("now.pcm")
        self.assertEqual(on_disk(self.folder), 500)
        self.assertIn("now.pcm", self.names())


class ConcurrencyTest(CacheCase):
    def test_concurrent_stores_share_one_scan_and_respect_the_limit(self):
        for n in range(100):
            self.clip(f"old{n}.pcm", age=n)
        barrier = threading.Barrier(8)
        errors = []

        def worker(w):
            try:
                barrier.wait()
                for n in range(50):
                    self.store(f"w{w}-{n}.pcm")
            except Exception as exc:     # pragma: no cover - reported below
                errors.append(exc)

        with patch.object(tts, "CACHE_MAX_BYTES", 5000), CountingScans(delay=0.2) as seen:
            threads = [threading.Thread(target=worker, args=(w,)) for w in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(errors, [])
        self.assertEqual(seen.scans, 1)
        self.assertLessEqual(on_disk(self.folder), 5000)
        self.assertEqual(self.index().total, on_disk(self.folder))
        self.assertEqual(set(self.index().names()), {p.name for p in Path(self.folder).glob("*.pcm")})

    def test_evicting_a_clip_never_deletes_a_new_copy_of_it(self):
        # K is the oldest clip. Thread B stores x.pcm, which evicts K, and is held
        # inside that eviction. Thread A then stores a fresh K. A's new file must
        # survive: the old copy goes, the new one stays and is indexed.
        index = self.index()
        with patch.object(tts, "CACHE_MAX_BYTES", 250):
            self.store("k.pcm")
            self.store("m.pcm")
        evicting = threading.Event()
        release = threading.Event()
        a_progressed = threading.Event()         # A renamed K, or is waiting for the lock
        real_unlink, real_replace = os.unlink, os.replace

        def held_unlink(path):
            if os.path.basename(path) == "k.pcm" and not release.is_set():
                evicting.set()
                release.wait(5)
            real_unlink(path)

        def watched_replace(src, dst):
            real_replace(src, dst)
            if os.path.basename(dst) == "k.pcm":
                a_progressed.set()                # the new K is on disk

        class TracingLock:
            """A lock that says when a second thread has to wait for it."""

            def __init__(self):
                self._lock = threading.Lock()

            def __enter__(self):
                if not self._lock.acquire(blocking=False):
                    a_progressed.set()
                    self._lock.acquire()
                return self

            def __exit__(self, *exc):
                self._lock.release()

        index._lock = TracingLock()
        fresh = b"1" * 100
        with patch.object(tts, "CACHE_MAX_BYTES", 250), \
                patch.object(tts.os, "unlink", held_unlink), \
                patch.object(tts.os, "replace", watched_replace):
            b = threading.Thread(target=self.store, args=("x.pcm",))
            b.start()
            self.assertTrue(evicting.wait(5))     # B holds the index, about to delete K
            a = threading.Thread(target=tts._store,
                                 args=(os.path.join(self.folder, "k.pcm"), fresh))
            a.start()
            self.assertTrue(a_progressed.wait(5))
            release.set()
            b.join(5)
            a.join(5)
            self.assertFalse(a.is_alive() or b.is_alive())
        self.assertEqual((Path(self.folder) / "k.pcm").read_bytes(), fresh)
        self.assertEqual(index.names(), ["x.pcm", "k.pcm"])   # m was evicted for the new K
        self.assertEqual(index.total, on_disk(self.folder))

    def test_resetting_one_folder_leaves_another_alone(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        self.addCleanup(tts._reset_clip_index, other.name)
        self.store("mine.pcm")
        tts._store(os.path.join(other.name, "theirs.pcm"), b"0" * 100)
        before = tts._clip_index(other.name)
        stop = threading.Event()

        def churn():
            while not stop.is_set():
                tts._reset_clip_index(self.folder)

        t = threading.Thread(target=churn)
        t.start()
        try:
            for n in range(100):
                tts._store(os.path.join(other.name, f"t{n}.pcm"), b"0" * 10)
        finally:
            stop.set()
            t.join()
        self.assertIs(tts._clip_index(other.name), before)
        self.assertEqual(before.total, 100 + 100 * 10)


class RescanTest(CacheCase):
    def test_a_rescan_notices_clips_added_by_someone_else(self):
        with patch.object(tts, "CACHE_MAX_BYTES", 450):
            self.store("a.pcm")
            for n in range(5):
                self.clip(f"x{n}.pcm", age=n)        # written by another process
            with patch.object(tts, "CACHE_RESCAN_S", 0.0), CountingScans() as seen:
                self.store("b.pcm")
        self.assertEqual(seen.scans, 1)
        self.assertLessEqual(on_disk(self.folder), 450)
        self.assertEqual(self.index().total, on_disk(self.folder))
        self.assertIn("b.pcm", self.names())

    def test_a_rescan_forgets_clips_removed_by_someone_else(self):
        with patch.object(tts, "CACHE_MAX_BYTES", 10**6):
            self.store("a.pcm")
            self.store("b.pcm")
            (Path(self.folder) / "a.pcm").unlink()
            with patch.object(tts, "CACHE_RESCAN_S", 0.0):
                self.store("c.pcm")
        self.assertEqual(self.index().names(), ["b.pcm", "c.pcm"])
        self.assertEqual(self.index().total, 200)

    def test_a_clip_stored_during_a_rescan_is_never_lost(self):
        self.store("a.pcm")
        index = self.index()
        scanning = threading.Event()
        release = threading.Event()
        original_scan = tts._ClipIndex._scan

        def slow_scan(idx):
            clips = original_scan(idx)       # taken before "during.pcm" exists
            scanning.set()
            release.wait(5)
            return clips

        with patch.object(tts, "CACHE_MAX_BYTES", 10**6), \
                patch.object(tts._ClipIndex, "_scan", slow_scan):
            with patch.object(tts, "CACHE_RESCAN_S", 0.0):
                rescanner = threading.Thread(target=self.store, args=("b.pcm",))
                rescanner.start()
                self.assertTrue(scanning.wait(5))
            self.store("during.pcm")             # while the scan is in flight
            release.set()
            rescanner.join()
        self.assertIn("during.pcm", index.names())
        self.assertEqual(index.total, on_disk(self.folder))

    def test_a_clip_evicted_during_a_rescan_stays_evicted(self):
        for n in range(3):
            self.clip(f"old{n}.pcm", age=n)
        self.store("a.pcm")
        index = self.index()
        scanning = threading.Event()
        release = threading.Event()
        original_scan = tts._ClipIndex._scan

        def slow_scan(idx):
            clips = original_scan(idx)       # still lists old0
            scanning.set()
            release.wait(5)
            return clips

        with patch.object(tts._ClipIndex, "_scan", slow_scan):
            with patch.object(tts, "CACHE_RESCAN_S", 0.0):
                rescanner = threading.Thread(target=self.store, args=("b.pcm",))
                rescanner.start()
                self.assertTrue(scanning.wait(5))
            with patch.object(tts, "CACHE_MAX_BYTES", 500):
                self.store("c.pcm")              # evicts old0 while the scan runs
                release.set()
                rescanner.join()
        self.assertNotIn("old0.pcm", index.names())
        self.assertNotIn("old0.pcm", self.names())
        self.assertEqual(index.total, on_disk(self.folder))

    def test_only_one_rescan_runs_at_a_time(self):
        self.store("a.pcm")                       # the initial scan, not counted below
        original_scan = tts._ClipIndex._scan
        guard = threading.Lock()
        active = {"now": 0, "max": 0, "rescans": 0}
        scanning = threading.Event()
        release = threading.Event()

        def held_scan(idx):
            with guard:
                active["now"] += 1
                active["rescans"] += 1
                active["max"] = max(active["max"], active["now"])
            scanning.set()
            release.wait(5)                       # stays active until every store is done
            try:
                return original_scan(idx)
            finally:
                with guard:
                    active["now"] -= 1

        with patch.object(tts, "CACHE_MAX_BYTES", 10**6), \
                patch.object(tts, "CACHE_RESCAN_S", 0.0), \
                patch.object(tts._ClipIndex, "_scan", held_scan):
            first = threading.Thread(target=self.store, args=("t0.pcm",))
            first.start()
            self.assertTrue(scanning.wait(5))     # a rescan is now in flight
            others = [threading.Thread(target=self.store, args=(f"t{n}.pcm",))
                      for n in range(1, 8)]
            for t in others:
                t.start()
            for t in others:
                t.join(5)                         # they finish while the rescan is held
                self.assertFalse(t.is_alive())
            release.set()
            first.join(5)
            self.assertFalse(first.is_alive())
        self.assertEqual(active["max"], 1)
        self.assertEqual(active["rescans"], 1)    # the other seven skipped, not queued
        self.assertEqual(self.index().total, on_disk(self.folder))
        self.assertEqual(len(self.index().names()), 9)

    def test_no_rescan_before_the_interval(self):
        self.store("a.pcm")
        with CountingScans() as seen:
            for n in range(50):
                self.store(f"{n}.pcm")
        self.assertEqual(seen.scans, 0)


def vanishing(name):
    """os.scandir in which `name` is deleted after the listing, before its stat.

    On Windows the entry's stat comes from the listing itself, so the deletion is
    simulated the way POSIX would report it: the file is removed and stat raises.
    """
    real_scandir = os.scandir

    class Entry:
        def __init__(self, entry):
            self._entry = entry
            self.name = entry.name
            self.path = entry.path

        def stat(self):
            if self.name == name:
                os.remove(self.path)
                raise FileNotFoundError(self.path)
            return self._entry.stat()

    @contextlib.contextmanager
    def scandir(path):
        with real_scandir(path) as entries:
            yield [Entry(e) for e in entries]    # the whole listing first, then the stats

    return scandir


class VanishingClipTest(CacheCase):
    def test_a_clip_removed_during_the_first_scan_is_skipped(self):
        self.clip("old.pcm", age=1)
        self.clip("gone.pcm", age=2)
        with patch.object(tts.os, "scandir", vanishing("gone.pcm")):
            self.store("new.pcm")
        self.assertEqual(self.index().names(), ["old.pcm", "new.pcm"])
        self.assertEqual(self.index().total, on_disk(self.folder))
        self.assertNotIn("gone.pcm", self.names())

    def test_a_clip_removed_during_a_rescan_is_skipped(self):
        self.store("a.pcm")
        self.clip("gone.pcm", age=1)              # added by someone else, then removed
        with patch.object(tts, "CACHE_RESCAN_S", 0.0), \
                patch.object(tts.os, "scandir", vanishing("gone.pcm")):
            self.store("b.pcm")
        self.assertEqual(self.index().names(), ["a.pcm", "b.pcm"])
        self.assertEqual(self.index().total, on_disk(self.folder))
        self.assertNotIn("gone.pcm", self.names())


class FailureTest(CacheCase):
    def test_a_clip_already_gone_frees_its_space(self):
        self.clip("old.pcm", age=1)
        self.store("a.pcm")
        (Path(self.folder) / "old.pcm").unlink()     # removed behind our back
        with patch.object(tts, "CACHE_MAX_BYTES", 200):
            self.store("b.pcm")
        self.assertEqual(self.index().names(), ["a.pcm", "b.pcm"])
        self.assertEqual(self.index().total, 200)

    def test_a_clip_that_cannot_be_deleted_still_counts_and_is_retried(self):
        for n in range(3):
            self.clip(f"old{n}.pcm", age=n)
        unlink = os.unlink
        locked = {"old0.pcm"}

        def unlink_unless_locked(path):
            if os.path.basename(path) in locked:
                raise PermissionError("in use")
            unlink(path)

        with patch.object(tts, "CACHE_MAX_BYTES", 300), \
                patch.object(tts.os, "unlink", unlink_unless_locked), \
                self.assertLogs("app.tts", "WARNING") as logs:
            self.store("a.pcm")
        # old0 is still on disk, so old1 went instead and old0 stays first in line.
        self.assertEqual(self.names(), {"old0.pcm", "old2.pcm", "a.pcm"})
        self.assertEqual(self.index().names(), ["old0.pcm", "old2.pcm", "a.pcm"])
        self.assertEqual(self.index().total, on_disk(self.folder))
        self.assertTrue(any("tts.cache_evict_failed" in line for line in logs.output))
        self.assertFalse(any("in use" in line for line in logs.output))   # only the type

        with patch.object(tts, "CACHE_MAX_BYTES", 300):
            self.store("b.pcm")                   # unlocked now: old0 is retried first
        self.assertEqual(self.names(), {"old2.pcm", "a.pcm", "b.pcm"})

    def test_undeletable_clips_keep_the_cache_reported_over_the_limit(self):
        for n in range(4):
            self.clip(f"old{n}.pcm", age=n)

        def refuse(_path):
            raise PermissionError("in use")

        with patch.object(tts, "CACHE_MAX_BYTES", 200), \
                patch.object(tts.os, "unlink", refuse), \
                self.assertLogs("app.tts", "WARNING") as logs:
            self.store("a.pcm")
        self.assertEqual(self.index().total, 500)
        self.assertEqual(on_disk(self.folder), 500)
        self.assertTrue(any("tts.cache_over_limit" in line for line in logs.output))
        self.assertEqual(self.index().names()[:4], [f"old{n}.pcm" for n in range(4)])

    def test_one_store_gives_up_after_a_few_failed_deletions(self):
        for n in range(30):
            self.clip(f"old{n}.pcm", age=n)
        attempts = []

        def refuse(path):
            attempts.append(path)
            raise PermissionError("in use")

        with patch.object(tts, "CACHE_MAX_BYTES", 100), \
                patch.object(tts.os, "unlink", refuse), self.assertLogs("app.tts", "WARNING"):
            self.store("a.pcm")
        self.assertEqual(len(attempts), tts._DELETE_ATTEMPTS)
        self.assertEqual(len(self.index().names()), 31)     # nothing forgotten

    def test_a_failed_scan_keeps_the_clip_and_is_retried(self):
        original_scan = tts._ClipIndex._scan
        calls = []

        def failing_once(idx):
            calls.append(1)
            if len(calls) == 1:
                raise PermissionError("denied")
            return original_scan(idx)

        with patch.object(tts._ClipIndex, "_scan", failing_once), \
                self.assertLogs("app.tts", "WARNING") as logs:
            self.store("a.pcm")
            self.store("b.pcm")
        self.assertTrue(any("tts.cache_scan_failed" in line for line in logs.output))
        self.assertEqual(self.names(), {"a.pcm", "b.pcm"})
        self.assertEqual(self.index().names(), ["a.pcm", "b.pcm"])
        self.assertEqual(len(calls), 2)

    def test_a_failed_rescan_keeps_the_index(self):
        self.store("a.pcm")

        def broken(_idx):
            raise PermissionError("denied")

        with patch.object(tts, "CACHE_RESCAN_S", 0.0), \
                patch.object(tts._ClipIndex, "_scan", broken), \
                self.assertLogs("app.tts", "WARNING"):
            self.store("b.pcm")
        self.assertEqual(self.index().names(), ["a.pcm", "b.pcm"])
        self.assertEqual(self.index().total, 200)

    def test_a_failed_write_records_nothing(self):
        with patch.object(tts.os, "replace", side_effect=PermissionError("denied")), \
                self.assertLogs("app.tts", "WARNING") as logs:
            self.store("a.pcm")
        self.assertTrue(any("tts.cache_write_failed" in line for line in logs.output))
        self.assertEqual(self.index().names(), [])
        self.assertNotIn("a.pcm", self.names())


if __name__ == "__main__":
    unittest.main()
