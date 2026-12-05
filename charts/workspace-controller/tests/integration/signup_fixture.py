"""Loopback-only real HTTP/UI workflow with in-memory external dependencies.

Serves the real signup listener on :8089 and, sharing the same state, the real
admin console Handler on :8088 (for the signup-access page)."""
import http.server
import json
import os
import pathlib
import sys
import subprocess
import tempfile
import textwrap
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
os.environ['SIGNUP_ORIGIN'] = 'http://127.0.0.1:8089'
from signup_test import fixture
from signup_allowlist_test import github_lookup
from signup import handler, signup_html
from signup_access import Access, Policy
from signup_allowlist import Allowlist, Blocklist, Waitlist
from signup_errors import SignupError
import controller

OLD_ACCOUNT = '2015-01-01T00:00:00Z'
SEAT_HOLDER = '900'
# Signup rules per reset mode (#963). Every other mode keeps today's: the
# allowlist only.
POLICIES = {'waitlist': Policy(waitlist=True),
            'auto': Policy(auto_approve=True, min_age_days=30, seats=1, waitlist=True),
            'too_new': Policy(auto_approve=True, min_age_days=30, seats=5, waitlist=True),
            'blocked': Policy(auto_approve=True, seats=5, waitlist=True)}


def lookup_with_age(created_at):
    # The fake GitHub directory plus an account creation date.
    return lambda login: dict(github_lookup(login), created_at=created_at)


def seed_records(mode):
    # 'auto' starts full: one seat, held by someone else, plus three past
    # setups so the wait screen has a typical time to show.
    if mode != 'auto':
        return
    now = time.time()
    service.store.save('owner-' + SEAT_HOLDER, {'owner': SEAT_HOLDER, 'login': 'holder', 'slug': 'holder',
        'stage': 'ready', 'operationId': 'seat', 'attempt': 1, 'startedAt': now - 900,
        'readyAt': now - 540, 'updatedAt': now, 'error': None})
    for index, seconds in enumerate((300, 360, 420)):
        service.store.save(f'owner-80{index}', {'owner': f'80{index}', 'login': f'past{index}', 'slug': f'past{index}',
            'stage': 'deleted', 'operationId': f'past{index}', 'attempt': 1, 'startedAt': now - 7200,
            'readyAt': now - 7200 + seconds, 'updatedAt': now, 'error': None})


service = fixture()
service.backend.lookup.side_effect = lookup_with_age(OLD_ACCOUNT)
rendered = subprocess.run(['helm', 'template', 'test', str(ROOT), '-f', str(ROOT / 'tests/test-values.yaml'),
    '--show-only', 'templates/controller-web-configmap.yaml'], check=True, capture_output=True,
    text=True, encoding='utf-8').stdout
console_html = textwrap.dedent(rendered.split('  index.html: |\n', 1)[1]).encode()
html = signup_html(console_html)

# The admin console: same Handler as production, proxy-header admin identity.
# Only the fleet list (kubectl) is stubbed; the signup-access page never uses it.
dist = tempfile.mkdtemp(prefix='kc-console-fixture-')
pathlib.Path(dist, 'index.html').write_bytes(console_html)
controller.DIST_DIR, controller.SIGNUP_SERVICE, controller.SIGNUP_ENABLED = dist, service, True
controller.cached_list_workspaces = lambda force=False: []
controller.decorate_with_updates = lambda _: {'namespace': 'fixture', 'workspaces': [], 'latestVersion': None}
admin = http.server.ThreadingHTTPServer(('127.0.0.1', 8088), controller.Handler)
threading.Thread(target=admin.serve_forever, daemon=True).start()
class FixtureHandler(handler(service, 'http://127.0.0.1:8089', 'fixture-only-csrf-secret', html,
                             'https://help.example.test')):
    # Fixture controls exist only in this loopback test process, never the app.
    def do_POST(self):
        if self.path == '/__fixture/reset':
            mode = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['mode']
            with service.store.lock:
                fresh = fixture()
                service.store.records.clear()
                service.store.secrets.clear()
                service.backend, service.dex = fresh.backend, fresh.dex
                service.backend.deleted.return_value = False
                recent = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 86400))
                service.backend.lookup.side_effect = lookup_with_age(recent if mode == 'too_new' else OLD_ACCOUNT)
                # A new Access drops every cached list and seat count too.
                store = service.store
                service.access = Access(store, Allowlist(store, {'123'}), Blocklist(store), Waitlist(store),
                                        service.backend, POLICIES.get(mode, Policy()))
                service._typical_expires = 0
                if mode == 'blocked':
                    service.access.blocklist.add('456', 'Mona', 'fixture')
                seed_records(mode)
                if mode == 'dex_failure':
                    service.dex.ensure.side_effect = [SignupError('dex_unavailable'), None]
                elif mode == 'owner_conflict':
                    service.backend.occupied.return_value = True
            self.send_json({'ok': True})
        elif self.path == '/__fixture/delete':
            self.send_json(service.cleanup('octocat'))
        elif self.path == '/__fixture/free-seat':
            record = service.get(SEAT_HOLDER)
            record['stage'] = 'deleted'
            service.store.save('owner-' + SEAT_HOLDER, record)
            self.send_json({'ok': True})
        else:
            super().do_POST()

server = http.server.ThreadingHTTPServer(('127.0.0.1', 8089), FixtureHandler)

def work():
    while True:
        service.tick()
        time.sleep(0.5)

threading.Thread(target=work, daemon=True).start()
print('Signup fixture listening on 127.0.0.1:8089, admin console on 127.0.0.1:8088', flush=True)
server.serve_forever()
