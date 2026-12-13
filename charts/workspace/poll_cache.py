"""Keep polled dashboard endpoints off their slow paths.

- ``CpuSampler``: CPU % as the /proc/stat change since the previous call,
  instead of a fresh 500 ms sleep on every GET /metrics.
- ``StampedCache``: a one-entry TTL cache with an optional fingerprint (a
  change to the inputs misses the cache at once) and an invalidation
  generation (an answer computed while someone invalidated is not stored).
  Used for the /metrics product section and for `gh auth status` behind
  GET /api/github/status. Concurrent misses share one compute(), and
  `get_stale_while_revalidate` answers at once from an expired value while one
  background thread refreshes it.
- ``ParsedFileCache``: per-file parsed JSON keyed on (mtime, size, inode), so
  the product scans stop re-parsing thousands of unchanged files every poll.

Values are deep-copied on the way in and out, so a caller that mutates the
dict it got back (``status.update(...)``) cannot corrupt the cached copy.
"""

import copy
import json
import os
import sys
import threading
import time


def env_seconds(name, default):
    """A non-negative float from the environment; `default` when unset/bad."""
    try:
        return max(0.0, float(os.environ.get(name, default)))
    except ValueError:
        return float(default)


def read_proc_cpu_times():
    """(idle, total) jiffies from the aggregate `cpu` line of /proc/stat."""
    with open('/proc/stat', 'r') as f:
        line = f.readline()
        parts = line.split()
        # cpu user nice system idle iowait irq softirq steal guest guest_nice
        if parts[0] == 'cpu':
            times = [int(x) for x in parts[1:]]
            idle = times[3] + times[4]  # idle + iowait
            total = sum(times)
            return idle, total
    return 0, 0


def file_fingerprint(paths):
    """(mtime_ns, size, inode) per path, None for a missing one."""
    out = []
    for path in paths:
        try:
            st = os.stat(path)
            out.append((st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError:
            out.append(None)
    return tuple(out)


class CpuSampler:
    """CPU % from the delta between successive `read()` results.

    `read()` returns (idle, total) jiffies. The baseline only advances once at
    least `min_window` seconds have passed, so two polls a few ms apart cannot
    produce a noisy 2-jiffy figure; the second one gets the last value. With
    no baseline, or one older than `max_window` (the delta would be a stale
    long-run average), it takes one `first_sample`-second sample instead.
    """

    def __init__(self, read, *, min_window=0.5, first_sample=0.1,
                 max_window=60.0):
        self.read = read
        self.min_window = min_window
        self.first_sample = first_sample
        self.max_window = max_window
        self._lock = threading.Lock()
        self.base = None    # (idle, total, monotonic ts)
        self.last = None    # last percentage, unrounded

    def reset(self):
        with self._lock:
            self.base = self.last = None

    @staticmethod
    def percent_between(base, cur):
        total_delta = cur[1] - base[1]
        if total_delta <= 0:
            return None
        return ((total_delta - (cur[0] - base[0])) / total_delta) * 100

    def percent(self):
        with self._lock:
            if self.base is None or time.monotonic() - self.base[2] > self.max_window:
                idle, total = self.read()
                self.base, self.last = (idle, total, time.monotonic()), None
                time.sleep(self.first_sample)
            idle, total = self.read()
            now = time.monotonic()
            if self.last is None or now - self.base[2] >= self.min_window:
                pct = self.percent_between(self.base, (idle, total))
                if pct is not None:
                    self.last, self.base = pct, (idle, total, now)
            return self.last if self.last is not None else 0.0


class _Flight:
    """One in-progress compute() that concurrent callers share."""

    __slots__ = ('gen', 'fingerprint', 'done', 'value', 'error')

    def __init__(self, gen, fingerprint):
        self.gen = gen
        self.fingerprint = fingerprint
        self.done = threading.Event()
        self.value = None   # a private deep copy; hand out copies of it
        self.error = None


class StampedCache:
    """One cached value, reused for `ttl_env` seconds (0 disables).

    Single-flight: on a miss, the first caller runs compute() and every caller
    that arrives while it runs (same generation, same fingerprint) waits for
    and shares that one result, instead of starting its own copy. Before this,
    a compute slower than the TTL with a few dashboard tabs polling stacked up
    dozens of identical scans that slowed each other down until the server fell
    over.

    `get_stale_while_revalidate` goes further for callers that must never
    block on compute(): an expired value is returned at once while a single
    background thread refreshes it.
    """

    def __init__(self, ttl_env, ttl_default):
        self.ttl_env = ttl_env
        self.ttl_default = ttl_default
        self._lock = threading.Lock()
        self._entry = None   # (monotonic ts, fingerprint, value)
        self._gen = 0
        self._flight = None  # the _Flight callers may join, if any

    def ttl(self):
        return env_seconds(self.ttl_env, self.ttl_default)

    def invalidate(self):
        """Drop the value. A compute() already running when this lands still
        answers the callers waiting on it but is never stored, and later
        callers start a new one rather than joining it."""
        with self._lock:
            self._entry = None
            self._gen += 1

    # ── internals ────────────────────────────────────────────────────────
    def _join_or_lead(self, fingerprint, join=True):
        """Under self._lock: (flight, leader). Joins a running compute for
        this generation and fingerprint when `join`, else starts a new one
        that this caller leads and later callers may join."""
        f = self._flight
        if join and f is not None and f.gen == self._gen \
                and f.fingerprint == fingerprint and not f.done.is_set():
            return f, False
        f = _Flight(self._gen, fingerprint)
        self._flight = f
        return f, True

    def _run(self, flight, compute, ttl):
        """Run compute() for `flight`; store the result unless an
        invalidation landed meanwhile. Returns the caller's own value."""
        started = time.monotonic()
        try:
            value = compute()
            flight.value = copy.deepcopy(value)
            if ttl:
                with self._lock:
                    if self._gen == flight.gen:
                        self._entry = (started, flight.fingerprint, flight.value)
            return value
        except BaseException as e:
            flight.error = e
            raise
        finally:
            with self._lock:
                if self._flight is flight:
                    self._flight = None
            flight.done.set()

    def _run_in_background(self, flight, compute, ttl):
        def target():
            try:
                self._run(flight, compute, ttl)
            except Exception as e:  # the waiters see flight.error
                print(f'[poll_cache] {self.ttl_env} refresh failed: {e}',
                      file=sys.stderr)
        threading.Thread(target=target, daemon=True,
                         name=f'poll-cache-{self.ttl_env}').start()

    @staticmethod
    def _shared(flight):
        if flight.error is not None:
            raise flight.error
        return copy.deepcopy(flight.value)

    # ── API ──────────────────────────────────────────────────────────────
    def get_or_compute(self, compute, fingerprint=None, use_cache=True):
        """A fresh cached value when allowed, else `compute()` — whose result
        refreshes the cache unless an invalidation landed while it ran.

        Concurrent misses share one compute(). `use_cache=False` (an explicit
        "check now") never reuses a value or joins a compute that started
        before it was asked, but later callers may join it."""
        ttl = self.ttl()
        with self._lock:
            hit = self._entry
            if use_cache and ttl and hit and hit[1] == fingerprint \
                    and time.monotonic() - hit[0] < ttl:
                value = hit[2]
                flight = None
            else:
                flight, leader = self._join_or_lead(fingerprint, join=use_cache)
        if flight is None:
            return copy.deepcopy(value)
        if leader:
            return self._run(flight, compute, ttl)
        flight.done.wait()
        return self._shared(flight)

    def get_stale_while_revalidate(self, compute, wait=0.0, fingerprint=None):
        """(value, state) without ever blocking longer than `wait` seconds.

        - 'fresh': a value inside the TTL, or one computed within `wait`.
        - 'stale': the expired value, returned at once while one background
          thread refreshes it (at most one refresh runs at a time).
        - 'pending': nothing cached and the compute did not finish within
          `wait`; it carries on in the background, value is None.

        With the TTL at 0 (caching disabled) this is a plain blocking
        get_or_compute()."""
        ttl = self.ttl()
        if not ttl:
            return self.get_or_compute(compute, fingerprint), 'fresh'
        with self._lock:
            hit = self._entry
            if hit and hit[1] == fingerprint \
                    and time.monotonic() - hit[0] < ttl:
                return copy.deepcopy(hit[2]), 'fresh'
            stale = hit[2] if hit and hit[1] == fingerprint else None
            flight, leader = self._join_or_lead(fingerprint)
        if leader:
            self._run_in_background(flight, compute, ttl)
        if stale is not None:
            return copy.deepcopy(stale), 'stale'
        if flight.done.wait(wait) and flight.error is None:
            return copy.deepcopy(flight.value), 'fresh'
        return None, 'pending'


class ParsedFileCache:
    """JSON files parsed once per version: keyed on the path and re-read only
    when its (mtime_ns, size, inode) changes, so a scan of thousands of
    unchanged task.json / thread.json files is a stat each instead of a
    json.load each.

    `derive(parsed)` reduces the JSON to what the scan needs, so the cache
    holds small summaries rather than whole documents. What `get` returns is
    shared between callers: treat it as read-only."""

    def __init__(self, derive=None):
        self.derive = derive or (lambda parsed: parsed)
        self._lock = threading.Lock()
        self._entries = {}   # path -> (fingerprint, derived)

    def get(self, path):
        """derive(json) for `path`, or None when it is missing/unreadable."""
        try:
            st = os.stat(path)
        except OSError:
            with self._lock:
                self._entries.pop(path, None)
            return None
        fp = (st.st_mtime_ns, st.st_size, st.st_ino)
        with self._lock:
            hit = self._entries.get(path)
        if hit is not None and hit[0] == fp:
            return hit[1]
        try:
            with open(path) as f:
                derived = self.derive(json.load(f))
        except (OSError, ValueError):
            derived = None   # a torn write gets a new fingerprint when fixed
        with self._lock:
            self._entries[path] = (fp, derived)
        return derived

    def retain(self, paths):
        """Forget every path not in `paths` (deleted tasks/threads)."""
        keep = set(paths)
        with self._lock:
            for path in [p for p in self._entries if p not in keep]:
                del self._entries[path]

    def clear(self):
        with self._lock:
            self._entries.clear()
