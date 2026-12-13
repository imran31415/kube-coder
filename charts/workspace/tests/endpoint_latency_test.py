"""Cold-path latency fixes for three polled dashboard endpoints.

- GET /api/worktrees   → worktrees.dir_size_bytes(stale_ok=True) never runs
  `du` inline; sizes are measured by one background thread.
- GET /metrics         → MetricsCollector.get_cpu_usage takes the /proc/stat
  delta since the previous call instead of sleeping 500 ms per request, and
  the product section is reused for a few seconds.
- GET /api/github/status → `gh auth status` is cached, and the cache is
  dropped whenever auth mode or credentials change.

Nothing here touches live state: sizes are measured in a tempdir, /proc/stat
reads are stubbed, and the GitHub credential paths are redirected.

Run with:    python3 -m unittest tests.endpoint_latency_test
(from charts/workspace/)
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import server  # noqa: E402
import worktrees as wt  # noqa: E402

MC = server.MetricsCollector
PMC = server.ProductMetricsCollector
GH = server.GitHubManager


def _proc(returncode=0, stdout='', stderr=''):
    return mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)


def _reset_size_cache():
    wt._wait_size_refresh(5)
    with wt._SIZE_CACHE_LOCK:
        wt._SIZE_CACHE.clear()
        wt._SIZE_REFRESH_QUEUE.clear()
        wt._SIZE_REFRESH_PENDING.clear()


# ───────────────────────── /api/worktrees ─────────────────────────

class WorktreeSizeStaleWhileRevalidateTests(unittest.TestCase):
    def setUp(self):
        _reset_size_cache()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(_reset_size_cache)
        self.dirs = []
        for i in range(3):
            d = os.path.join(self.tmp, f'wt{i}')
            os.makedirs(d)
            with open(os.path.join(d, 'blob'), 'wb') as f:
                f.write(b'x' * 100)
            self.dirs.append(d)
        self.release = threading.Event()
        self.du_calls = []

        def fake_du(argv, **kw):
            self.du_calls.append(argv[-1])
            self.release.wait(5)
            return _proc(stdout=f'7\t{argv[-1]}\n')
        patcher = mock.patch.object(wt, '_RUN', side_effect=fake_du)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Never leave the worker parked on the event if an assertion fails.
        self.addCleanup(self.release.set)

    def test_cold_path_returns_none_without_waiting_for_du(self):
        # du is blocked: a blocking call would hang here until release.
        for d in self.dirs:
            self.assertIsNone(wt.dir_size_bytes(d, stale_ok=True))
        self.release.set()
        self.assertTrue(wt._wait_size_refresh(5))
        self.assertEqual(sorted(self.du_calls), sorted(self.dirs))
        for d in self.dirs:
            self.assertEqual(wt.dir_size_bytes(d, stale_ok=True), 7 * 1024)

    def test_repeat_misses_queue_one_measurement_per_path(self):
        for _ in range(5):
            wt.dir_size_bytes(self.dirs[0], stale_ok=True)
        self.release.set()
        wt._wait_size_refresh(5)
        self.assertEqual(self.du_calls, [self.dirs[0]])

    def test_expired_entry_is_served_stale_and_refreshed_in_background(self):
        real = os.path.realpath(self.dirs[0])
        with wt._SIZE_CACHE_LOCK:
            wt._SIZE_CACHE[real] = (server.time.monotonic() - 3600, 123)
        self.assertEqual(wt.dir_size_bytes(self.dirs[0], stale_ok=True), 123)
        self.release.set()
        wt._wait_size_refresh(5)
        self.assertEqual(wt.dir_size_bytes(self.dirs[0], stale_ok=True), 7 * 1024)
        self.assertEqual(self.du_calls, [self.dirs[0]])

    def test_default_call_still_measures_inline(self):
        # suggest_cleanup and other callers keep the blocking contract.
        self.release.set()
        self.assertEqual(wt.dir_size_bytes(self.dirs[1]), 7 * 1024)
        self.assertEqual(self.du_calls, [os.path.realpath(self.dirs[1])])

    def test_du_timeout_falls_back_to_scandir_in_background(self):
        with mock.patch.object(wt, '_RUN',
                               side_effect=subprocess.TimeoutExpired('du', 5)):
            self.assertIsNone(wt.dir_size_bytes(self.dirs[2], stale_ok=True))
            wt._wait_size_refresh(5)
            self.assertEqual(wt.dir_size_bytes(self.dirs[2], stale_ok=True), 100)

    def test_missing_dir_is_none_and_not_queued(self):
        self.assertIsNone(wt.dir_size_bytes(os.path.join(self.tmp, 'gone'),
                                            stale_ok=True))
        self.assertEqual(wt._SIZE_REFRESH_QUEUE, [])

    def test_ttl_zero_disables_cache_and_measures_inline(self):
        self.release.set()
        with mock.patch.dict(os.environ, {'KC_WT_SIZE_TTL': '0'}):
            self.assertEqual(wt.dir_size_bytes(self.dirs[0], stale_ok=True), 7 * 1024)

    def test_list_view_never_blocks_on_du(self):
        rows = [{'path': d, 'repo_key': 'r', 'slug': f's{i}', 'branch': 'b'}
                for i, d in enumerate(self.dirs[:2])]
        leftovers = [{'path': self.dirs[2], 'repo_key': 'r', 'slug': 'l',
                      'has_git': True, 'modified_at': 0}]
        WM = server.WorktreeManager
        with mock.patch.object(WM, 'available', return_value=True), \
             mock.patch.object(WM, 'root', return_value=self.tmp), \
             mock.patch.object(WM, 'live_sessions', return_value=set()), \
             mock.patch.object(WM, 'liveness', return_value=lambda _o: False), \
             mock.patch.object(WM, 'occupancy', return_value=lambda _p: ''), \
             mock.patch.object(server.worktrees, 'list_all', return_value=rows), \
             mock.patch.object(server.worktrees, 'list_leftovers',
                               return_value=leftovers), \
             mock.patch.object(server.WorktreeSweeper, 'last_report',
                               return_value={}), \
             mock.patch.object(server.WorktreeSweeper, 'status', return_value={}):
            cold = WM.list_view()            # du is blocked: must not wait
            self.assertEqual([r['size_bytes'] for r in cold['worktrees']],
                             [None, None])
            self.assertIsNone(cold['leftovers'][0]['size_bytes'])
            self.assertEqual(cold['total_bytes'], 0)
            self.release.set()
            wt._wait_size_refresh(5)
            warm = WM.list_view()
        self.assertEqual([r['size_bytes'] for r in warm['worktrees']],
                         [7 * 1024, 7 * 1024])
        self.assertEqual(warm['leftovers'][0]['size_bytes'], 7 * 1024)
        self.assertEqual(warm['total_bytes'], 3 * 7 * 1024)
        # Same keys either way: readers see no shape change.
        self.assertEqual(set(cold), set(warm))
        self.assertEqual(set(cold['worktrees'][0]), set(warm['worktrees'][0]))


# ───────────────────────── /metrics ─────────────────────────

class CpuDeltaTests(unittest.TestCase):
    def setUp(self):
        self.cpu = MC._cpu
        self.cpu.reset()
        self.addCleanup(self.cpu.reset)
        self.clock = [1000.0]
        self.samples = []
        p1 = mock.patch.object(server.poll_cache, 'read_proc_cpu_times',
                               side_effect=lambda: self.samples.pop(0))
        p2 = mock.patch.object(server.time, 'monotonic',
                               side_effect=lambda: self.clock[0])
        self.sleep = mock.Mock(side_effect=lambda s: self._advance(s))
        p3 = mock.patch.object(server.time, 'sleep', self.sleep)
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)

    def _advance(self, s):
        self.clock[0] += s

    def test_first_call_takes_one_short_sample(self):
        # (idle, total): 30 of 40 jiffies busy over the 0.1 s sample → 75 %.
        self.samples[:] = [(100, 1000), (110, 1040)]
        out = MC.get_cpu_usage()
        self.assertEqual(out['usage_percent'], 75.0)
        self.sleep.assert_called_once_with(self.cpu.first_sample)
        self.assertLessEqual(self.cpu.first_sample, 0.1)
        self.assertGreaterEqual(out['cores'], 1)
        self.assertEqual(set(out), {'usage_percent', 'cores'})

    def test_later_calls_use_delta_since_previous_without_sleeping(self):
        self.samples[:] = [(100, 1000), (110, 1040)]
        MC.get_cpu_usage()
        self.sleep.reset_mock()
        self.clock[0] += 5
        # Since the previous reading: 100 of 400 busy → 25 %.
        self.samples[:] = [(410, 1440)]
        self.assertEqual(MC.get_cpu_usage()['usage_percent'], 25.0)
        self.clock[0] += 5
        # And again from that one: 0 of 100 busy → 0 %.
        self.samples[:] = [(510, 1540)]
        self.assertEqual(MC.get_cpu_usage()['usage_percent'], 0.0)
        self.sleep.assert_not_called()

    def test_polls_inside_the_min_window_reuse_the_last_figure(self):
        self.samples[:] = [(100, 1000), (110, 1040)]
        MC.get_cpu_usage()
        base = self.cpu.base
        self.clock[0] += 0.05
        self.samples[:] = [(110, 1042)]       # 2 busy jiffies: pure noise
        self.assertEqual(MC.get_cpu_usage()['usage_percent'], 75.0)
        self.assertEqual(self.cpu.base, base)  # baseline not advanced

    def test_zero_jiffy_delta_keeps_last_figure(self):
        self.samples[:] = [(100, 1000), (110, 1040)]
        MC.get_cpu_usage()
        self.clock[0] += 1
        self.samples[:] = [(110, 1040)]
        self.assertEqual(MC.get_cpu_usage()['usage_percent'], 75.0)

    def test_stale_baseline_is_resampled_not_averaged(self):
        self.samples[:] = [(100, 1000), (110, 1040)]
        MC.get_cpu_usage()
        self.sleep.reset_mock()
        self.clock[0] += self.cpu.max_window + 1
        # A delta from the old reading would be ~0 %; a fresh one is 50 %.
        self.samples[:] = [(9000, 90000), (9010, 90020)]
        self.assertEqual(MC.get_cpu_usage()['usage_percent'], 50.0)
        self.sleep.assert_called_once_with(self.cpu.first_sample)

    def test_read_error_returns_safe_default(self):
        with mock.patch.object(server.poll_cache, 'read_proc_cpu_times', side_effect=OSError('x')):
            out = MC.get_cpu_usage()
        self.assertEqual(out['usage_percent'], 0.0)
        self.assertIn('error', out)


class ProductMetricsCacheTests(unittest.TestCase):
    def setUp(self):
        self.cache = PMC._poll_cache
        self.cache.invalidate()
        self.addCleanup(self.cache.invalidate)
        self.calls = 0

        def fresh(task_metas=None):
            self.calls += 1
            return {'chats': {'total': self.calls}, 'tokens': {}, 'skills': {},
                    'memory': {}}
        cheap = {'usage_percent': 0.0, 'cores': 1}
        for target, kw in ((PMC, {'get_product_metrics': mock.Mock(side_effect=fresh)}),
                           (MC, {'get_cpu_usage': mock.Mock(return_value=cheap),
                                 'get_upload_usage': mock.Mock(return_value={})})):
            p = mock.patch.multiple(target, **kw)
            p.start()
            self.addCleanup(p.stop)

    def test_reused_within_ttl_and_isolated_from_caller_mutation(self):
        a = MC.get_all_metrics()
        a['product']['chats']['total'] = 999
        b = MC.get_all_metrics()
        self.assertEqual(self.calls, 1)
        self.assertEqual(b['product']['chats']['total'], 1)

    def test_expires_after_ttl_served_stale_while_one_refresh_runs(self):
        MC.get_all_metrics()
        ts, fp, val = self.cache._entry
        self.cache._entry = (ts - 60, fp, val)
        m = MC.get_all_metrics()
        # The expired value goes out at once; the refresh runs behind it.
        self.assertEqual(m['product']['chats']['total'], 1)
        self.assertEqual(m['product_state'], 'stale')
        _wait_idle(self.cache)
        m = MC.get_all_metrics()
        self.assertEqual(m['product']['chats']['total'], 2)
        self.assertEqual(m['product_state'], 'fresh')
        self.assertEqual(self.calls, 2)

    def test_ttl_zero_disables(self):
        with mock.patch.dict(os.environ, {'KC_PRODUCT_METRICS_TTL': '0'}):
            MC.get_all_metrics()
            MC.get_all_metrics()
        self.assertEqual(self.calls, 2)

    def test_prometheus_style_call_with_metas_is_never_cached(self):
        PMC.get_product_metrics(task_metas=[])
        self.assertIsNone(self.cache._entry)


class MetricsNeverWaitOnProductTests(unittest.TestCase):
    """GET /metrics returns cpu/mem/disk even while the product scan is slow:
    the header must fill in whatever the product section is doing."""

    def setUp(self):
        self.cache = PMC._poll_cache
        self.cache.invalidate()
        self.addCleanup(self.cache.invalidate)
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.calls = 0

        def slow(task_metas=None):
            self.calls += 1
            self.release.wait(10)
            return {'chats': {'total': self.calls}, 'tokens': {}, 'skills': {},
                    'memory': {}}
        cheap = {'usage_percent': 12.5, 'cores': 2}
        for target, kw in ((PMC, {'get_product_metrics': mock.Mock(side_effect=slow)}),
                           (MC, {'get_cpu_usage': mock.Mock(return_value=cheap),
                                 'get_upload_usage': mock.Mock(return_value={})})):
            p = mock.patch.multiple(target, **kw)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'KC_PRODUCT_METRICS_WAIT': '0.05'})
        p.start()
        self.addCleanup(p.stop)

    def test_cold_and_slow_product_returns_system_numbers_as_pending(self):
        t0 = time.monotonic()
        m = MC.get_all_metrics()
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual(m['cpu']['usage_percent'], 12.5)
        self.assertIn('percent', m['memory'])
        self.assertIn('percent', m['disk'])
        self.assertIsNone(m['product'])
        self.assertEqual(m['product_state'], 'pending')
        # Polls during the scan neither wait nor start a second scan.
        for _ in range(5):
            self.assertEqual(MC.get_all_metrics()['product_state'], 'pending')
        self.assertEqual(self.calls, 1)
        self.release.set()
        _wait_idle(self.cache)
        m = MC.get_all_metrics()
        self.assertEqual(m['product_state'], 'fresh')
        self.assertEqual(m['product']['chats']['total'], 1)

    def test_concurrent_cold_polls_share_one_scan(self):
        out = []
        threads = [threading.Thread(target=lambda: out.append(MC.get_all_metrics()))
                   for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(len(out), 20)
        self.assertTrue(all(m['cpu']['usage_percent'] == 12.5 for m in out))
        self.assertEqual(self.calls, 1)


def _wait_idle(cache, timeout=5):
    """Block until the cache's in-flight compute (if any) has finished."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with cache._lock:
            flight = cache._flight
        if flight is None:
            return
        flight.done.wait(0.05)
    raise AssertionError('cache refresh still running')


class StampedCacheSingleFlightTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {'KC_TEST_TTL': '60'})
        p.start()
        self.addCleanup(p.stop)
        self.cache = server.poll_cache.StampedCache('KC_TEST_TTL', 60)
        self.started = threading.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.calls = 0

    def blocking(self, value='v'):
        def compute():
            self.calls += 1
            self.started.set()
            self.release.wait(10)
            return {'value': value, 'n': self.calls}
        return compute

    def _spawn(self, fn, n):
        out, threads = [], []
        for _ in range(n):
            t = threading.Thread(target=lambda: out.append(fn()))
            t.start()
            threads.append(t)
        return out, threads

    def test_concurrent_misses_compute_exactly_once(self):
        out, threads = self._spawn(
            lambda: self.cache.get_or_compute(self.blocking()), 10)
        self.assertTrue(self.started.wait(5))
        time.sleep(0.1)          # let the other nine reach the wait
        self.release.set()
        for t in threads:
            t.join(5)
        self.assertEqual(self.calls, 1)
        self.assertEqual(out, [{'value': 'v', 'n': 1}] * 10)
        # Every caller got its own copy.
        out[0]['value'] = 'mutated'
        self.assertEqual(out[1]['value'], 'v')
        self.assertEqual(self.cache.get_or_compute(self.blocking())['value'], 'v')
        self.assertEqual(self.calls, 1)

    def test_a_different_fingerprint_does_not_join(self):
        self.release.set()
        a = self.cache.get_or_compute(lambda: 'a', fingerprint=1)
        b = self.cache.get_or_compute(lambda: 'b', fingerprint=2)
        self.assertEqual((a, b), ('a', 'b'))

    def test_waiters_see_the_leaders_exception(self):
        def boom():
            self.started.set()
            self.release.wait(10)
            raise RuntimeError('boom')
        errors = []

        def call():
            try:
                self.cache.get_or_compute(boom)
            except RuntimeError as e:
                errors.append(str(e))
        threads = [threading.Thread(target=call) for _ in range(3)]
        for t in threads:
            t.start()
        self.assertTrue(self.started.wait(5))
        time.sleep(0.1)
        self.release.set()
        for t in threads:
            t.join(5)
        self.assertEqual(errors, ['boom'] * 3)
        self.assertIsNone(self.cache._entry)
        self.assertIsNone(self.cache._flight)

    def test_invalidate_during_compute_is_not_overwritten(self):
        out, threads = self._spawn(
            lambda: self.cache.get_or_compute(self.blocking('old')), 1)
        self.assertTrue(self.started.wait(5))
        self.cache.invalidate()
        # A caller after the invalidation starts its own compute rather than
        # joining the one that began before it.
        fresh = self.cache.get_or_compute(lambda: {'value': 'new'})
        self.assertEqual(fresh, {'value': 'new'})
        self.release.set()
        for t in threads:
            t.join(5)
        self.assertEqual(out, [{'value': 'old', 'n': 1}])
        # The old compute finished last but did not replace the new value.
        self.assertEqual(self.cache._entry[2], {'value': 'new'})

    def test_explicit_fresh_check_does_not_join_an_older_compute(self):
        self._spawn(lambda: self.cache.get_or_compute(self.blocking('old')), 1)
        self.assertTrue(self.started.wait(5))
        got = self.cache.get_or_compute(lambda: 'checked-now', use_cache=False)
        self.assertEqual(got, 'checked-now')

    def test_stale_value_served_while_one_background_refresh_runs(self):
        self.cache.get_or_compute(lambda: {'value': 'old'})
        ts, fp, val = self.cache._entry
        self.cache._entry = (ts - 120, fp, val)
        for _ in range(5):
            value, state = self.cache.get_stale_while_revalidate(self.blocking('new'))
            self.assertEqual((value, state), ({'value': 'old'}, 'stale'))
        self.assertTrue(self.started.wait(5))
        self.assertEqual(self.calls, 1)      # one refresh, not five
        self.release.set()
        _wait_idle(self.cache)
        value, state = self.cache.get_stale_while_revalidate(self.blocking('x'))
        self.assertEqual(state, 'fresh')
        self.assertEqual(value['value'], 'new')
        self.assertEqual(self.calls, 1)

    def test_invalidate_during_background_refresh_is_not_overwritten(self):
        self.cache.get_or_compute(lambda: {'value': 'old'})
        ts, fp, val = self.cache._entry
        self.cache._entry = (ts - 120, fp, val)
        _, state = self.cache.get_stale_while_revalidate(self.blocking('refresh'))
        self.assertEqual(state, 'stale')
        self.assertTrue(self.started.wait(5))
        self.cache.invalidate()
        self.release.set()
        _wait_idle(self.cache)
        self.assertIsNone(self.cache._entry)
        # And with nothing cached there is no stale value to hand out.
        value, state = self.cache.get_stale_while_revalidate(
            lambda: {'value': 'after'}, wait=5)
        self.assertEqual((value, state), ({'value': 'after'}, 'fresh'))

    def test_pending_when_cold_and_slow(self):
        value, state = self.cache.get_stale_while_revalidate(
            self.blocking(), wait=0.05)
        self.assertEqual((value, state), (None, 'pending'))
        self.release.set()
        _wait_idle(self.cache)
        value, state = self.cache.get_stale_while_revalidate(self.blocking())
        self.assertEqual(state, 'fresh')
        self.assertEqual(self.calls, 1)

    def test_ttl_zero_is_a_plain_blocking_compute(self):
        with mock.patch.dict(os.environ, {'KC_TEST_TTL': '0'}):
            for i in range(2):
                value, state = self.cache.get_stale_while_revalidate(
                    lambda: {'i': i})
                self.assertEqual((value, state), ({'i': i}, 'fresh'))
        self.assertIsNone(self.cache._entry)


class ParsedFileCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.parses = 0

        def derive(doc):
            self.parses += 1
            return doc.get('n')
        self.cache = server.poll_cache.ParsedFileCache(derive)
        self.path = os.path.join(self.tmp, 'a.json')

    def _write(self, text):
        tmp = self.path + '.tmp'
        with open(tmp, 'w') as f:
            f.write(text)
        os.replace(tmp, self.path)

    def test_unchanged_file_is_parsed_once(self):
        self._write('{"n": 1}')
        self.assertEqual([self.cache.get(self.path) for _ in range(3)], [1, 1, 1])
        self.assertEqual(self.parses, 1)

    def test_a_rewrite_is_reparsed(self):
        self._write('{"n": 1}')
        self.cache.get(self.path)
        self._write('{"n": 2}')
        self.assertEqual(self.cache.get(self.path), 2)

    def test_missing_and_corrupt_files_are_none(self):
        self.assertIsNone(self.cache.get(self.path))
        self._write('{ torn')
        self.assertIsNone(self.cache.get(self.path))
        self._write('{"n": 3}')
        self.assertEqual(self.cache.get(self.path), 3)

    def test_retain_forgets_deleted_paths(self):
        self._write('{"n": 1}')
        self.cache.get(self.path)
        self.cache.retain([])
        self.assertEqual(self.cache._entries, {})


# ───────────────────────── /api/github/status ─────────────────────────

class GhStatusCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        creds = os.path.join(self.tmp, 'creds')
        os.makedirs(creds)
        self.gh_dir = os.path.join(self.tmp, 'gh')
        os.makedirs(self.gh_dir)
        for name, value in (('AUTH_MODE_FILE', os.path.join(creds, '.github-auth-mode')),
                            ('TOKEN_FILE', os.path.join(creds, '.github-token')),
                            ('GH_CONFIG_DIR', self.gh_dir),
                            ('SSH_DIR', os.path.join(self.tmp, 'ssh'))):
            p = mock.patch.object(GH, name, value)
            p.start()
            self.addCleanup(p.stop)
        GH._gh_cache.invalidate()
        self.addCleanup(GH._gh_cache.invalidate)
        self.gh_answer = {'installed': True, 'authenticated': False}
        self.gh = mock.Mock(side_effect=lambda: dict(self.gh_answer))
        for target, kw in ((GH, {'_run_gh_cli_status': self.gh}),
                           (GH, {'get_git_config': mock.Mock(return_value={})}),
                           (GH, {'_apply_auth_mode': mock.Mock()}),
                           (GH, {'_tmux': mock.Mock(return_value=_proc())})):
            p = mock.patch.multiple(target, **kw)
            p.start()
            self.addCleanup(p.stop)

    def _write(self, path, text):
        with open(path, 'w') as f:
            f.write(text)

    def test_full_status_reuses_gh_within_ttl(self):
        for _ in range(3):
            st = GH.get_full_status()
        self.assertEqual(self.gh.call_count, 1)
        self.assertEqual(st['gh_cli'], {'installed': True, 'authenticated': False})
        self.assertEqual(set(st), {'ssh', 'gh_cli', 'git_config', 'auth_mode',
                                   'app_available'})

    def test_ttl_expiry_and_ttl_zero(self):
        GH.get_full_status()
        ts, fp, val = GH._gh_cache._entry
        GH._gh_cache._entry = (ts - 3600, fp, val)
        GH.get_full_status()
        self.assertEqual(self.gh.call_count, 2)
        with mock.patch.dict(os.environ, {'KC_GH_STATUS_TTL': '0'}):
            GH.get_full_status()
            GH.get_full_status()
        self.assertEqual(self.gh.call_count, 4)

    def test_explicit_check_is_always_fresh_and_refreshes_the_cache(self):
        GH.get_full_status()
        self.gh_answer = {'installed': True, 'authenticated': True, 'username': 'me'}
        self.assertTrue(GH.get_gh_cli_status()['authenticated'])  # Check Status
        self.assertTrue(GH.get_full_status()['gh_cli']['authenticated'])
        self.assertEqual(self.gh.call_count, 2)

    def test_auth_mode_switch_invalidates(self):
        GH.get_full_status()
        self.gh_answer = {'installed': True, 'authenticated': True, 'username': 'me'}
        st = GH.set_auth_mode('personal')
        self.assertTrue(st['gh_cli']['authenticated'])
        self.assertEqual(st['auth_mode'], 'personal')

    def test_terminal_login_changes_hosts_yml_and_misses(self):
        GH.get_full_status()
        self.gh_answer = {'installed': True, 'authenticated': True, 'username': 'me'}
        self._write(os.path.join(self.gh_dir, 'hosts.yml'), 'github.com:\n  user: me\n')
        self.assertTrue(GH.get_full_status()['gh_cli']['authenticated'])

    def test_token_refresh_rewrites_token_file_and_misses(self):
        self._write(GH.TOKEN_FILE, 'ghs_old')
        GH.get_full_status()
        self._write(GH.TOKEN_FILE, 'ghs_new_token')
        GH.get_full_status()
        self.assertEqual(self.gh.call_count, 2)

    def test_mode_file_written_out_of_process_misses(self):
        GH.get_full_status()
        self._write(GH.AUTH_MODE_FILE, 'personal\n')
        GH.get_full_status()
        self.assertEqual(self.gh.call_count, 2)

    def test_connect_flow_success_never_reports_stale_not_connected(self):
        # Mode is already 'personal', so set_auth_mode is NOT called on success
        # and hosts.yml is untouched here: only the explicit invalidation in
        # cancel_web_login stands between the user and a stale answer.
        self._write(GH.AUTH_MODE_FILE, 'personal\n')
        self.assertFalse(GH.get_full_status()['gh_cli']['authenticated'])
        self.gh_answer = {'installed': True, 'authenticated': True, 'username': 'me'}
        with mock.patch.object(GH, 'web_login_running', return_value=True), \
             mock.patch.object(GH, '_capture_web_login_pane',
                               return_value='Logged in as me\n__KC_GH_EXIT__:0'), \
             mock.patch.object(GH, 'classify_web_login', return_value='success'):
            st = GH.poll_web_login()
        self.assertTrue(st['connected'])
        self.assertTrue(st['gh_cli']['authenticated'])

    def test_cancel_web_login_invalidates(self):
        GH.get_full_status()
        GH.cancel_web_login()
        self.assertIsNone(GH._gh_cache._entry)

    def test_invalidation_while_gh_runs_does_not_cache_the_old_answer(self):
        def racing():
            GH._gh_cache.invalidate()      # e.g. a mode switch lands mid-call
            return {'installed': True, 'authenticated': False}
        self.gh.side_effect = racing
        GH.get_full_status()
        self.assertIsNone(GH._gh_cache._entry)

    def test_cached_value_is_isolated_from_caller_mutation(self):
        GH.get_full_status()['gh_cli']['authenticated'] = 'mutated'
        self.assertFalse(GH.get_full_status()['gh_cli']['authenticated'])


if __name__ == '__main__':
    unittest.main()
