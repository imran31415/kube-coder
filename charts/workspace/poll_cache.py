"""Keep polled dashboard endpoints off their slow paths.

- ``CpuSampler``: CPU % as the /proc/stat change since the previous call,
  instead of a fresh 500 ms sleep on every GET /metrics.
- ``StampedCache``: a one-entry TTL cache with an optional fingerprint (a
  change to the inputs misses the cache at once) and an invalidation
  generation (an answer computed while someone invalidated is not stored).
  Used for the /metrics product section and for `gh auth status` behind
  GET /api/github/status.

Values are deep-copied on the way in and out, so a caller that mutates the
dict it got back (``status.update(...)``) cannot corrupt the cached copy.
"""

import copy
import os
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


class StampedCache:
    """One cached value, reused for `ttl_env` seconds (0 disables)."""

    def __init__(self, ttl_env, ttl_default):
        self.ttl_env = ttl_env
        self.ttl_default = ttl_default
        self._lock = threading.Lock()
        self._entry = None   # (monotonic ts, fingerprint, value)
        self._gen = 0

    def ttl(self):
        return env_seconds(self.ttl_env, self.ttl_default)

    def invalidate(self):
        with self._lock:
            self._entry = None
            self._gen += 1

    def get_or_compute(self, compute, fingerprint=None, use_cache=True):
        """A fresh cached value when allowed, else `compute()` — whose result
        refreshes the cache unless an invalidation landed while it ran."""
        ttl = self.ttl()
        with self._lock:
            hit, gen = self._entry, self._gen
        now = time.monotonic()
        if use_cache and ttl and hit and hit[1] == fingerprint \
                and now - hit[0] < ttl:
            return copy.deepcopy(hit[2])
        value = compute()
        if ttl:
            with self._lock:
                if self._gen == gen:
                    self._entry = (now, fingerprint, copy.deepcopy(value))
        return value
