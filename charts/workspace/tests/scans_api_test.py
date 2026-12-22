"""Security scan HTTP API — gates, validation and the promise not to block.

Boots a real ThreadingHTTPServer so the auth gate, the READONLY chokepoint and
route dispatch are all exercised together, following tests/boards_api_test.py.
The backend is a stub, so nothing here spawns a process or reaches a network,
and HOME + KC_SCANS_DIR point at temporary directories so no test touches the
workspace owner's real scanner settings or scan history.

The test this file exists for is `test_create_answers_without_waiting`: a scan
runs for minutes to hours, and an endpoint that waited on one would hold a
request handler thread until it finished.

Run:  python3 -m unittest tests.scans_api_test   (from charts/workspace/)
"""

import contextlib
import http.server
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import scan_backends  # noqa: E402
import scan_report  # noqa: E402
import scans  # noqa: E402
import server  # noqa: E402
import strix_connection  # noqa: E402

SCAN_ID_SHAPE = 'scn_abc123def456'


class StubBackend(scan_backends.ScanBackend):
    """No process, no files, no network — driven by the test."""

    name = 'stub'
    ready = {'ok': True, 'reason': '', 'detail': ''}
    start_delay = 0.0
    state = None
    alive = True
    resolve_error = None

    def preflight(self):
        return type(self).ready

    def resolve_target(self, port, **kw):
        type(self).resolve_kw = kw
        if type(self).resolve_error is not None:
            raise type(self).resolve_error
        return f'http://gateway.test:{port}'

    def start(self, spec):
        if type(self).start_delay:
            time.sleep(type(self).start_delay)
        return {'backend': self.name, 'job': 'j1',
                'scan_dir': spec['scan_dir']}

    def artifacts(self, handle):
        return type(self).state

    def is_alive(self, handle):
        return type(self).alive

    def stop(self, handle):
        type(self).alive = False

    def tail_log(self, handle, limit=4000):
        return ''


class ApiTestCase(unittest.TestCase):
    """One server per class, with every live store redirected."""

    AUTH_OK = True
    READONLY = False
    ENABLED = True

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._env_save = {k: os.environ.get(k)
                         for k in ('KC_STRIX_HOME', 'KC_SCANS_DIR')}
        os.environ['KC_STRIX_HOME'] = cls._tmp.name
        os.environ['KC_SCANS_DIR'] = os.path.join(cls._tmp.name, 'scans')

        cls._auth_save = server.BrowserHandler.check_claude_auth
        server.BrowserHandler.check_claude_auth = \
            lambda self, allow_none_mode=True: cls.AUTH_OK
        cls._ro_save = server.READONLY_MODE
        server.READONLY_MODE = cls.READONLY
        cls._enabled_save = server.SCANS_ENABLED
        server.SCANS_ENABLED = cls.ENABLED

        cls.httpd = http.server.ThreadingHTTPServer(
            ('127.0.0.1', 0), server.BrowserHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        server.BrowserHandler.check_claude_auth = cls._auth_save
        server.READONLY_MODE = cls._ro_save
        server.SCANS_ENABLED = cls._enabled_save
        for key, value in cls._env_save.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        cls._tmp.cleanup()

    def setUp(self):
        StubBackend.ready = {'ok': True, 'reason': '', 'detail': ''}
        StubBackend.start_delay = 0.0
        StubBackend.state = None
        StubBackend.alive = True
        StubBackend.resolve_error = None
        # Each test starts from an empty workspace: nothing connected and no
        # scan history. Otherwise a test that connects leaves the next one
        # connected — so the not-connected gate can never be exercised — and
        # a listing assertion sees whatever earlier tests left behind.
        strix_connection.clear_connection()
        shutil.rmtree(scans.ScansManager.scans_dir(), ignore_errors=True)
        # Saving a connection kicks off the first-use install. That is a real
        # `pip install` of a large dependency tree, so the suite replaces it —
        # a unit test must never depend on a package index being reachable.
        self.addCleanup(setattr, strix_connection, 'ensure_installed',
                        strix_connection.ensure_installed)
        strix_connection.ensure_installed = lambda runner=None: {
            'state': 'ready', 'version': 'test', 'error': ''}
        # Pollers are not wanted here: these tests assert on one HTTP reply,
        # not on a scan progressing.
        original = scans.ScansManager._spawn_poller
        scans.ScansManager._spawn_poller = classmethod(lambda cls, _id: None)
        self.addCleanup(setattr, scans.ScansManager, '_spawn_poller', original)
        scans.ScansManager.configure(
            backend_factory=StubBackend,
            publish=lambda *a, **kw: None,
            emit_feed=lambda *a, **kw: None,
            targets_provider=lambda: [
                {'port': 3000, 'name': 'shop', 'addr': '0.0.0.0',
                 'reachable': True, 'reason': ''}],
        )

    # -- requests ----------------------------------------------------------

    def request(self, path, method='GET', body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f'http://127.0.0.1:{self.port}{path}', data=data, method=method)
        if data is not None:
            req.add_header('Content-Type', 'application/json')
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, self._decode(r.read())
        except urllib.error.HTTPError as e:
            return e.code, self._decode(e.read())

    @staticmethod
    def _decode(raw):
        try:
            return json.loads(raw.decode())
        except (ValueError, UnicodeDecodeError):
            return raw

    def connect(self, model='prov/model', key='sk-test-key-abcdefghij'):
        status, body = self.request('/api/scans/connection', 'POST',
                                    {'model': model, 'api_key': key})
        self.assertEqual(status, 200, body)
        return body

    def start_scan(self, **body):
        body.setdefault('port', 3000)
        body.setdefault('mode', 'quick')
        return self.request('/api/scans', 'POST', body)


class GateTests(ApiTestCase):

    def test_an_unknown_scan_is_a_404_not_a_500(self):
        status, _ = self.request(f'/api/scans/{SCAN_ID_SHAPE}')
        self.assertEqual(status, 404)

    def test_a_malformed_id_does_not_reach_a_handler_at_all(self):
        status, _ = self.request('/api/scans/../../etc/passwd')
        self.assertIn(status, (400, 404))

    def test_the_targets_list_is_served(self):
        status, body = self.request('/api/scans/targets')
        self.assertEqual(status, 200)
        self.assertEqual(body['targets'][0]['port'], 3000)

    def test_an_empty_workspace_lists_no_scans(self):
        status, body = self.request('/api/scans')
        self.assertEqual(status, 200)
        self.assertEqual(body['scans'], [])

    def test_a_malformed_body_is_a_400(self):
        req = urllib.request.Request(
            f'http://127.0.0.1:{self.port}/api/scans', data=b'{not json',
            method='POST')
        req.add_header('Content-Type', 'application/json')
        try:
            urllib.request.urlopen(req, timeout=10)
            self.fail('expected an error')
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 400)


class UnauthenticatedTests(ApiTestCase):

    AUTH_OK = False

    def test_every_route_refuses_an_unauthenticated_caller(self):
        for method, path in (('GET', '/api/scans'),
                             ('GET', '/api/scans/targets'),
                             ('GET', '/api/scans/connection'),
                             ('GET', f'/api/scans/{SCAN_ID_SHAPE}'),
                             ('GET', f'/api/scans/{SCAN_ID_SHAPE}/download'),
                             ('GET', f'/api/scans/{SCAN_ID_SHAPE}/report'),
                             ('POST', '/api/scans'),
                             ('POST', '/api/scans/connection'),
                             ('POST', '/api/scans/connection/test'),
                             ('POST', f'/api/scans/{SCAN_ID_SHAPE}/stop'),
                             ('DELETE', '/api/scans/connection'),
                             ('DELETE', f'/api/scans/{SCAN_ID_SHAPE}')):
            status, _ = self.request(path, method,
                                     {} if method == 'POST' else None)
            self.assertEqual(status, 401, f'{method} {path}')


class DisabledTests(ApiTestCase):

    ENABLED = False

    def test_a_workspace_without_scanning_says_so_rather_than_erroring(self):
        status, body = self.request('/api/scans')
        self.assertEqual(status, 503)
        self.assertEqual(body['code'], 'disabled')
        self.assertIn('switched off', body['error'])

    def test_starting_a_scan_is_refused_too(self):
        status, body = self.start_scan()
        self.assertEqual(status, 503)
        self.assertEqual(body['code'], 'disabled')


class ReadOnlyTests(ApiTestCase):

    READONLY = True

    def test_reads_still_work_on_a_read_only_workspace(self):
        self.assertEqual(self.request('/api/scans')[0], 200)

    def test_no_scan_can_be_started_or_stopped(self):
        """A scan sends real attack traffic and spends real money; the
        read-only demo must not be able to do either."""
        self.assertEqual(self.start_scan()[0], 403)
        self.assertEqual(
            self.request(f'/api/scans/{SCAN_ID_SHAPE}/stop', 'POST', {})[0],
            403)
        self.assertEqual(
            self.request(f'/api/scans/{SCAN_ID_SHAPE}', 'DELETE')[0], 403)

    def test_the_saved_model_settings_cannot_be_changed(self):
        status, _ = self.request('/api/scans/connection', 'POST',
                                 {'model': 'prov/model'})
        self.assertEqual(status, 403)


class ConnectionTests(ApiTestCase):

    def test_an_unconnected_workspace_reports_it_plainly(self):
        status, body = self.request('/api/scans/connection')
        self.assertEqual(status, 200)
        self.assertFalse(body['configured'])
        self.assertIn('install', body)
        self.assertIn('backend', body)

    def test_saving_then_reading_never_returns_the_key(self):
        self.connect(key='sk-super-secret-value')
        status, body = self.request('/api/scans/connection')
        self.assertEqual(status, 200)
        self.assertNotIn('sk-super-secret-value', json.dumps(body))
        self.assertTrue(body['has_key'])
        self.assertEqual(body['model'], 'prov/model')

    def test_the_model_can_be_changed_without_resending_the_key(self):
        self.connect()
        status, body = self.request('/api/scans/connection', 'POST',
                                    {'model': 'other/model'})
        self.assertEqual(status, 200)
        self.assertEqual(body['model'], 'other/model')
        self.assertTrue(body['has_key'])

    def test_an_invalid_model_is_refused(self):
        status, body = self.request('/api/scans/connection', 'POST',
                                    {'model': 'bad\nmodel'})
        self.assertEqual(status, 400)
        self.assertIn('not valid', body['error'])

    def test_clearing_forgets_the_connection(self):
        self.connect()
        status, body = self.request('/api/scans/connection', 'DELETE')
        self.assertEqual(status, 200)
        self.assertFalse(body['configured'])
        self.assertFalse(body['has_key'])


class CreateTests(ApiTestCase):

    def test_a_scan_cannot_start_before_a_model_is_connected(self):
        status, body = self.start_scan()
        self.assertEqual(status, 409)
        self.assertEqual(body['code'], 'not_connected')

    def refuse_bare_names(self, verdict):
        """The scanner installed, and its bare-name rule answering
        `verdict` — the one part of the gate that would start a process."""
        self.addCleanup(setattr, strix_connection, 'is_installed',
                        strix_connection.is_installed)
        strix_connection.is_installed = lambda: True
        calls = []

        def known(_probe, python, model):
            calls.append(model)
            return verdict, ''
        self.addCleanup(setattr, strix_connection._Probe, 'known_bare_model',
                        strix_connection._Probe.known_bare_model)
        strix_connection._Probe.known_bare_model = known
        return calls

    def test_a_model_name_the_scanner_would_refuse_never_starts_a_scan(self):
        """#886: the Model field held a saved login's Account SID. The scan
        must be refused while it is free — not become a failed scan, a
        notification, and a "Try again" that fails the same way."""
        calls = self.refuse_bare_names(False)
        self.connect(model='FAKE-saved-login-not-a-model')
        with contextlib.redirect_stderr(io.StringIO()):
            status, body = self.start_scan()
        self.assertEqual(status, 409, body)
        self.assertEqual(body['code'], 'model_invalid')
        self.assertEqual(body['error'], strix_connection.UNKNOWN_MODEL_MESSAGE)
        self.assertEqual(calls, ['FAKE-saved-login-not-a-model'])
        self.assertEqual(self.request('/api/scans')[1]['scans'], [])

    def test_a_bare_name_the_scanner_knows_starts_normally(self):
        self.refuse_bare_names(True)
        self.connect(model='known-bare-model')
        status, body = self.start_scan()
        self.assertEqual(status, 202, body)

    def test_a_model_on_the_users_own_server_scans_without_a_key(self):
        status, body = self.request('/api/scans/connection', 'POST', {
            'model': 'ollama/some-model',
            'api_base': 'http://localhost:11434'})
        self.assertEqual(status, 200, body)
        self.assertTrue(body['configured'])
        status, body = self.start_scan()
        self.assertEqual(status, 202, body)

    def test_a_connected_workspace_starts_a_scan_and_gets_an_id(self):
        self.connect()
        status, body = self.start_scan()
        self.assertEqual(status, 202, body)
        self.assertTrue(scans.valid_scan_id(body['scan_id']))
        self.assertEqual(body['status'], 'running')
        self.assertEqual(body['target']['url'], 'http://gateway.test:3000')

    def test_an_app_turning_the_scanner_away_is_refused_with_the_fix(self):
        """#1019: the page needs the code, the sentence without the line,
        and the line alone for its Copy button; the phone reads `error`."""
        self.connect()
        StubBackend.resolve_error = scan_backends.HostRefused(
            'Your app is turning the scanner away:',
            "ALLOWED_HOSTS = ['localhost', '127.0.0.1', '172.17.0.1']",
            framework='django')
        with contextlib.redirect_stderr(io.StringIO()):
            status, body = self.start_scan()
        self.assertEqual(status, 409, body)
        self.assertEqual(body['code'], 'host_refused')
        self.assertEqual(body['fix'],
                         "ALLOWED_HOSTS = ['localhost', '127.0.0.1', '172.17.0.1']")
        self.assertEqual(body['summary'], 'Your app is turning the scanner away:')
        self.assertEqual(body['framework'], 'django')
        self.assertIn(body['fix'], body['error'])
        self.assertEqual(self.request('/api/scans')[1]['scans'], [],
                         'no scan record, nothing spent')
        self.assertTrue(StubBackend.resolve_kw['check_host'])

    def test_scan_anyway_skips_the_host_check(self):
        self.connect()
        status, body = self.start_scan(scan_anyway=True)
        self.assertEqual(status, 202, body)
        self.assertFalse(StubBackend.resolve_kw['check_host'])

    def test_a_scan_carries_the_app_name_into_its_record(self):
        """The scan is titled by the app, not by the address it was reached on.

        The name comes off the targets list, which the workspace works out
        from the process holding the port, so the whole page — title, list
        row, the sentence in a finished scan's summary — reads "shop" rather
        than a port number or an internal container address nobody chose.
        """
        self.connect()
        status, body = self.start_scan()
        self.assertEqual(status, 202, body)
        status, view = self.request(f'/api/scans/{body["scan_id"]}')
        self.assertEqual(status, 200, view)
        self.assertEqual(view['target']['name'], 'shop')
        self.assertIn('shop', view['summary'])

    def test_create_answers_without_waiting_for_the_scan(self):
        """The promise this endpoint makes. A scan runs for minutes to hours;
        holding the request open would pin a handler thread for all of it."""
        self.connect()
        StubBackend.start_delay = 0.0
        began = time.time()
        status, _ = self.start_scan()
        elapsed = time.time() - began
        self.assertEqual(status, 202)
        self.assertLess(elapsed, 1.0)

    def test_a_port_with_nothing_on_it_is_refused(self):
        """The user reads a sentence with no port in it (#1008); the server
        log keeps the port for whoever debugs it."""
        self.connect()
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            status, body = self.start_scan(port=9999)
        self.assertEqual(status, 400)
        self.assertEqual(body['error'], scans.APP_GONE)
        refused = [json.loads(ln) for ln in log.getvalue().splitlines()
                   if '"scan_create_refused"' in ln]
        self.assertEqual(refused[0]['port'], 9999)
        self.assertEqual(refused[0]['reason'], scans.APP_GONE)

    def test_an_unknown_scan_depth_is_refused(self):
        self.connect()
        status, body = self.start_scan(mode='exhaustive')
        self.assertEqual(status, 400)
        self.assertIn('quick', body['error'])

    def test_a_nonsense_budget_is_refused_before_anything_is_spent(self):
        self.connect()
        status, body = self.start_scan(budget_usd='lots')
        self.assertEqual(status, 400)
        self.assertIn('Budget', body['error'])

    def test_an_unavailable_backend_explains_itself(self):
        self.connect()
        StubBackend.ready = {'ok': False, 'reason': 'no_container_runtime',
                             'detail': 'Needs build.mode buildkit.'}
        status, body = self.start_scan()
        self.assertEqual(status, 502)
        self.assertIn('buildkit', body['error'])

    def test_a_started_scan_is_then_readable_and_listed(self):
        self.connect()
        _, created = self.start_scan()
        scan_id = created['scan_id']

        status, detail = self.request(f'/api/scans/{scan_id}')
        self.assertEqual(status, 200)
        self.assertEqual(detail['status'], 'running')
        self.assertIn('summary', detail)
        # The backend's private bookkeeping never leaves the server.
        self.assertNotIn('handle', detail)

        status, listing = self.request('/api/scans')
        self.assertEqual(status, 200)
        self.assertEqual([r['id'] for r in listing['scans']], [scan_id])
        self.assertNotIn('findings', listing['scans'][0])

    def test_a_finished_scan_carries_its_report_to_the_page(self):
        """The whole point: the scanner's write-up reaches the client. It
        already arrived inside the run record and was dropped, so a finished
        scan with nothing proven rendered a blank page."""
        self.connect()
        _, created = self.start_scan()
        scan_id = created['scan_id']
        StubBackend.state = {
            'run': {'status': 'completed', 'llm_usage': {'cost': 2.76}},
            'findings': [],
            'report': {'text': '# Executive Summary\n\nChecked the login page.',
                       'location': '/home/dev/.claude-scans/x/report.md'},
            'coverage': {'complete': False,
                         'caveats': ['The run stopped before the whole app '
                                     'was reached.']},
        }
        StubBackend.alive = False
        scans.ScansManager._absorb(scan_id, StubBackend.state, alive=False,
                                   backend=StubBackend(), handle={})

        status, detail = self.request(f'/api/scans/{scan_id}')
        self.assertEqual(status, 200)
        self.assertEqual(detail['status'], 'done')
        self.assertIn('Checked the login page.', detail['report']['text'])
        self.assertEqual(detail['report']['location'],
                         '/home/dev/.claude-scans/x/report.md')
        self.assertEqual(detail['caveats'], StubBackend.state['coverage']['caveats'])
        # And the sentence above it no longer reads as an all-clear.
        self.assertIn('not an all-clear', detail['summary'])

    def test_a_list_row_carries_the_coverage_verdict_but_not_the_report(self):
        """The verdict is two fields and decides what the row says; the
        report is pages long and would be sent once per scan on the page."""
        self.connect()
        _, created = self.start_scan()
        scan_id = created['scan_id']
        StubBackend.state = {
            'run': {'status': 'completed'},
            'findings': [],
            'report': {'text': 'long write-up', 'location': '/x/report.md'},
            'coverage': {'complete': False, 'caveats': ['cut short']},
        }
        StubBackend.alive = False
        scans.ScansManager._absorb(scan_id, StubBackend.state, alive=False,
                                   backend=StubBackend(), handle={})

        status, listing = self.request('/api/scans')
        self.assertEqual(status, 200)
        row = listing['scans'][0]
        self.assertNotIn('report', row)
        self.assertFalse(row['coverage']['complete'])


class LifecycleTests(ApiTestCase):

    def running_scan(self):
        self.connect()
        _, created = self.start_scan()
        return created['scan_id']

    def test_stopping_settles_the_scan(self):
        scan_id = self.running_scan()
        status, body = self.request(f'/api/scans/{scan_id}/stop', 'POST', {})
        self.assertEqual(status, 200)
        self.assertEqual(body['status'], 'stopped')
        # What the page reads to say "You stopped this scan", in the detail
        # and in the list row alike.
        _, detail = self.request(f'/api/scans/{scan_id}')
        self.assertEqual(detail['end_reason'], 'user_stopped')
        self.assertIn('You stopped', detail['summary'])
        _, listing = self.request('/api/scans')
        self.assertEqual(listing['scans'][0]['end_reason'], 'user_stopped')

    def test_stopping_an_unknown_scan_is_a_404(self):
        status, _ = self.request(f'/api/scans/{SCAN_ID_SHAPE}/stop', 'POST', {})
        self.assertEqual(status, 404)

    def test_a_finding_can_be_dismissed_and_reopened(self):
        scan_id = self.running_scan()
        StubBackend.state = {'run': {'status': 'running'},
                             'findings': [{'id': 'v1', 'severity': 'high'}]}
        scans.ScansManager._absorb(scan_id, StubBackend.state, alive=True,
                                   backend=StubBackend(), handle={})

        status, body = self.request(
            f'/api/scans/{scan_id}/findings/v1/disposition', 'POST',
            {'disposition': 'dismissed'})
        self.assertEqual(status, 200)
        self.assertEqual(body['dispositions'], {'v1': 'dismissed'})

        status, body = self.request(
            f'/api/scans/{scan_id}/findings/v1/disposition', 'POST',
            {'disposition': 'open'})
        self.assertEqual(status, 200)
        self.assertEqual(body['dispositions'], {})

    def test_dismissing_a_finding_that_is_not_there_is_refused(self):
        scan_id = self.running_scan()
        status, _ = self.request(
            f'/api/scans/{scan_id}/findings/nope/disposition', 'POST',
            {'disposition': 'dismissed'})
        self.assertEqual(status, 400)

    def test_deleting_removes_the_scan(self):
        scan_id = self.running_scan()
        status, body = self.request(f'/api/scans/{scan_id}', 'DELETE')
        self.assertEqual(status, 200)
        self.assertTrue(body['removed'])
        self.assertEqual(self.request(f'/api/scans/{scan_id}')[0], 404)


class ModeProbeTests(ApiTestCase):

    def test_the_capability_flag_is_published_to_the_clients(self):
        """The SPA hides the whole surface on this, so it has to be present
        on a workspace that does not have scanning as well as one that does."""
        status, body = self.request('/api/mode')
        self.assertEqual(status, 200)
        self.assertIn('scansEnabled', body)
        self.assertTrue(body['scansEnabled'])


#: Made up for this file; signed by nothing.
PLANTED_TOKEN = ('eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwbGFudGVkLXRlc3QifQ'
                 '.cGxhbnRlZC1zaWduYXR1cmU')


class EndedScanCase(ApiTestCase):
    """A scan that ended with two findings, one of them quoting a token."""

    FINDINGS = [
        {'id': 'v1', 'severity': 'low', 'title': 'Stack traces shown'},
        {'id': 'v2', 'severity': 'critical',
         'title': 'Login accepts injected SQL',
         'evidence': f'Authorization: Bearer {PLANTED_TOKEN}'},
    ]

    def ended_scan(self, findings=None, status='completed'):
        self.connect()
        _, created = self.start_scan()
        scan_id = created['scan_id']
        state = {'run': {'status': status, 'llm_usage': {'requests': 5}},
                 'findings': self.FINDINGS if findings is None else findings}
        scans.ScansManager._absorb(scan_id, state, alive=False,
                                   backend=StubBackend(), handle={})
        return scan_id

    def raw(self, path):
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}')
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()


class EvidenceOnThePageTests(EndedScanCase):
    """What the scan page is sent about each finding's evidence."""

    def test_every_finding_arrives_with_its_evidence_id(self):
        scan_id = self.ended_scan()
        _, detail = self.request(f'/api/scans/{scan_id}')
        self.assertEqual(detail['evidence_ids'],
                         {'v1': 'EV-0001', 'v2': 'EV-0002'})

    def test_a_secret_in_a_finding_never_reaches_the_page(self):
        scan_id = self.ended_scan()
        status, _, body = self.raw(f'/api/scans/{scan_id}')
        self.assertEqual(status, 200)
        self.assertNotIn(PLANTED_TOKEN.encode(), body)
        self.assertIn(b'Bearer [redacted]', body)


class DownloadTests(EndedScanCase):
    """The final report and the evidence, over HTTP."""

    def test_the_scan_page_names_what_to_fix_first_and_the_download(self):
        scan_id = self.ended_scan()
        _, detail = self.request(f'/api/scans/{scan_id}')
        self.assertEqual(detail['fix_first'], ['v2', 'v1'])
        self.assertEqual(detail['download']['name'], 'shop-scan.zip')
        self.assertTrue(detail['download']['report_location']
                        .endswith('report.md'))

    def test_a_running_scan_offers_no_download(self):
        self.connect()
        _, created = self.start_scan()
        _, detail = self.request(f'/api/scans/{created["scan_id"]}')
        self.assertNotIn('download', detail)

    def test_the_download_is_one_zip_sent_as_an_attachment(self):
        scan_id = self.ended_scan()
        status, headers, body = self.raw(f'/api/scans/{scan_id}/download')
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'application/zip')
        self.assertEqual(headers['Content-Disposition'],
                         'attachment; filename="shop-scan.zip"')
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertIn('no-store', headers['Cache-Control'])
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            names = archive.namelist()
            report = archive.read('report.md').decode()
            everything = b''.join(archive.read(n) for n in names)
        self.assertEqual(names, ['report.md', 'evidence.json',
                                 'manifest.json'])
        self.assertIn('[EV-0002](#ev-0002)', report)
        self.assertNotIn(PLANTED_TOKEN.encode(), everything)

    def test_a_stopped_scan_with_findings_can_be_downloaded(self):
        self.connect()
        _, created = self.start_scan()
        scan_id = created['scan_id']
        StubBackend.state = {'run': {'status': 'running'},
                             'findings': self.FINDINGS}
        self.request(f'/api/scans/{scan_id}/stop', 'POST', {})
        status, _, body = self.raw(f'/api/scans/{scan_id}/download')
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b'PK'))

    def test_a_running_scan_is_refused_in_one_short_sentence(self):
        self.connect()
        _, created = self.start_scan()
        status, body = self.request(
            f'/api/scans/{created["scan_id"]}/download')
        self.assertEqual(status, 409)
        self.assertEqual(body['code'], 'running')
        self.assertEqual(body['error'], 'This scan is still running. '
                                        'Download it when it ends.')

    def test_an_unknown_scan_is_a_404_with_a_plain_sentence(self):
        status, body = self.request(f'/api/scans/{SCAN_ID_SHAPE}/download')
        self.assertEqual(status, 404)
        self.assertEqual(body['error'], 'This scan no longer exists.')

    def test_a_scan_that_checked_nothing_has_nothing_to_download(self):
        self.connect()
        _, created = self.start_scan()
        scan_id = created['scan_id']
        scans.ScansManager._absorb(scan_id, None, alive=False,
                                   backend=StubBackend(), handle={})
        status, body = self.request(f'/api/scans/{scan_id}/download')
        self.assertEqual(status, 409)
        self.assertEqual(body['code'], 'nothing_to_download')

    def test_a_build_failure_is_a_short_error_not_a_traceback(self):
        scan_id = self.ended_scan()
        original = scan_report.render_markdown
        self.addCleanup(setattr, scan_report, 'render_markdown', original)

        def boom(*a, **kw):
            raise ValueError('secret internal detail')
        scan_report.render_markdown = boom
        with contextlib.redirect_stderr(io.StringIO()):
            status, body = self.request(f'/api/scans/{scan_id}/download')
        self.assertEqual(status, 500)
        self.assertEqual(body, {'error': 'Could not build the download. '
                                         'Try again.',
                                'code': 'bundle_failed'})

    def test_the_report_is_also_served_as_text_for_sharing(self):
        scan_id = self.ended_scan()
        status, body = self.request(f'/api/scans/{scan_id}/report')
        self.assertEqual(status, 200)
        self.assertEqual(body['name'], 'shop-security-report.md')
        self.assertTrue(body['text'].startswith('# shop security report'))
        self.assertNotIn(PLANTED_TOKEN, body['text'])

    def test_dismissing_a_finding_shows_in_the_next_download(self):
        scan_id = self.ended_scan()
        self.request(f'/api/scans/{scan_id}/findings/v1/disposition', 'POST',
                     {'disposition': 'dismissed'})
        _, body = self.request(f'/api/scans/{scan_id}/report')
        self.assertIn('## Dismissed findings', body['text'])


class PublicDemoTests(ApiTestCase):
    """The read-only public demo runs with no identity. It may look at the
    scan page; it may not take a download away."""

    def setUp(self):
        super().setUp()
        previous = server.BrowserHandler.check_claude_auth
        self.addCleanup(setattr, server.BrowserHandler, 'check_claude_auth',
                        previous)
        # What `check_claude_auth` does when AUTH_MODE is `none`: yes, unless
        # the route asked for a real identity.
        server.BrowserHandler.check_claude_auth = \
            lambda self, allow_none_mode=True: allow_none_mode

    def test_the_scan_list_still_answers(self):
        self.assertEqual(self.request('/api/scans')[0], 200)

    def test_the_download_and_the_report_are_refused(self):
        for path in (f'/api/scans/{SCAN_ID_SHAPE}/download',
                     f'/api/scans/{SCAN_ID_SHAPE}/report'):
            self.assertEqual(self.request(path)[0], 401, path)


if __name__ == '__main__':
    unittest.main()
