"""Onboarding regression tests. No real credentials or network required."""
import contextlib
import copy
import http.client
import http.server
import json
import os
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from provision_store import Conflict
from provisioning import Provisioning
from signup_access import Access, Policy
from signup_allowlist import Allowlist, Blocklist, Waitlist
from signup import handler, identity, signup_html
from signup_errors import SignupError


class MemoryStore:
    def __init__(self):
        self.records, self.secrets = {}, {}
        self.lock = threading.RLock()

    def get(self, name):
        with self.lock:
            return copy.deepcopy(self.records.get(name))

    def save(self, name, value):
        with self.lock:
            current = self.records.get(name)
            if (current or {}).get('_version') != value.get('_version'):
                raise Conflict()
            result = dict(copy.deepcopy(value), _version=str(int((current or {}).get('_version', '0')) + 1))
            self.records[name] = result
            return copy.deepcopy(result)

    def credentials(self, owner, factory):
        with self.lock:
            if owner not in self.secrets:
                self.secrets[owner] = factory()
            return self.secrets[owner]

    def operations(self):
        return [(name, self.get(name)) for name in list(self.records) if name.startswith('owner-')]

    @contextlib.contextmanager
    def leader(self):
        with self.lock:
            yield True


def fixture():
    store, dex, backend = MemoryStore(), Mock(), Mock()
    backend.lookup.return_value = {'id': 123, 'login': 'octocat', 'type': 'User'}
    backend.valid_slug.return_value = True
    backend.occupied.return_value = False
    backend.publish.return_value = 'a' * 40
    backend.pending.return_value = None
    backend.absent.return_value = True
    backend.job_failed.return_value = False
    return Provisioning(store, dex, backend, 'example.test', Allowlist(store, {'123'}))


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.service = fixture()

    def test_signup_refuses_placeholder_or_legacy_ui(self):
        for html in (b'SPA not built', b'<head></head><body>old console</body>'):
            with self.assertRaisesRegex(ValueError, 'make controller-web'):
                signup_html(html)

    def test_signup_mode_is_injected_into_built_html_once(self):
        result = signup_html(b'<head></head><script>kc-signup</script>')
        self.assertEqual(result.count(b'<meta name="kc-signup"'), 1)

    def test_unapproved_identity_has_no_side_effects(self):
        with self.assertRaises(SignupError) as caught:
            self.service.create('999', 'other')
        self.assertEqual(caught.exception.code, 'not_eligible')
        self.assertEqual(self.service.store.records, {})
        self.service.backend.lookup.assert_not_called()

    def test_verified_id_must_match_github_lookup(self):
        self.service.backend.lookup.return_value['id'] = 999
        with self.assertRaises(SignupError):
            self.service.create('123', 'octocat')
        self.assertFalse(self.service.store.records)

    def test_two_replicas_double_submission_create_one_operation(self):
        other = Provisioning(self.service.store, self.service.dex, self.service.backend, 'example.test', Allowlist(self.service.store, {'123'}))
        results = []
        threads = [threading.Thread(target=lambda s=s: results.append(s.create('123', 'octocat'))) for s in (self.service, other)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(len({r['operationId'] for r in results}), 1)

    def test_resume_after_every_stage_reuses_credentials(self):
        self.service.create('123', 'octocat')
        # Simulate process restart after each individual stage by capping
        # SETUPS_PER_TICK to 1 for the work stages, then letting readiness run.
        with patch('provisioning.SETUPS_PER_TICK', 1):
            for stage in ('configuration', 'deployment', 'readiness', 'ready'):
                self.service.tick()
                self.assertEqual(self.service.get('123')['stage'], stage)
                self.service = Provisioning(self.service.store, self.service.dex, self.service.backend, 'example.test', Allowlist(self.service.store, {'123'}))
        self.service.dex.ensure.assert_called_once()
        self.service.backend.deploy.assert_called_once()
        self.assertEqual(self.service.public(self.service.get('123'))['url'], 'https://octocat.example.test/')

    def test_dex_failure_is_safe_and_retryable(self):
        self.service.dex.ensure.side_effect = SignupError('dex_unavailable')
        self.service.create('123', 'octocat')
        self.service.tick()
        record = self.service.get('123')
        self.assertEqual(record['stage'], 'failed')
        self.assertTrue(record['error']['retryable'])
        self.service.backend.publish.assert_not_called()
        record['updatedAt'] -= 20
        self.service.store.save('owner-123', record)
        secret = self.service.store.secrets['123'].copy()
        self.service.dex.ensure.side_effect = None
        self.service.retry('123')
        self.service.tick()
        self.assertEqual(self.service.store.secrets['123'], secret)

    def test_existing_username_cannot_be_claimed(self):
        self.service.backend.occupied.return_value = True
        with self.assertRaises(SignupError) as caught:
            self.service.create('123', 'octocat')
        self.assertEqual(caught.exception.code, 'owner_conflict')

    def test_migration_is_admin_only(self):
        with self.assertRaises(SignupError):
            self.service.create('123', 'octocat', migrate=True)
        self.service.backend.validate_migration.assert_not_called()
        record = self.service.create('123', 'octocat', admin=True, migrate=True)
        self.assertTrue(record['migrate'])
        self.service.backend.validate_migration.assert_called_once_with('octocat')

    def test_interrupted_migration_keeps_preserving_existing_configuration(self):
        self.service.store.save('slug-octocat', {'owner': '123', 'migrate': True})
        record = self.service.create('123', 'octocat')
        self.assertTrue(record['migrate'])

    def test_username_change_keeps_assigned_slug(self):
        original = self.service.create('123', 'octocat')
        self.assertEqual(self.service.create('123', 'renamed')['slug'], original['slug'])

    def test_lost_job_response_retries_same_attempt(self):
        self.service.create('123', 'octocat')
        self.service.backend.deploy.side_effect = SignupError('deploy_failed')
        self.service.tick()
        record = self.service.get('123')
        record['updatedAt'] -= 20
        self.service.store.save('owner-123', record)
        self.assertEqual(self.service.retry('123')['attempt'], 1)

    def test_missing_job_retry_returns_to_deployment(self):
        self.service.create('123', 'octocat')
        self.service.tick()   # identity -> configuration -> deployment -> readiness
        self.service.backend.pending.side_effect = SignupError('deploy_failed')
        self.service.tick()
        record = self.service.get('123')
        record['updatedAt'] -= 20
        self.service.store.save('owner-123', record)
        self.service.backend.job.return_value = None
        retried = self.service.retry('123')
        self.assertEqual(retried['stage'], 'deployment')
        self.assertEqual(retried['attempt'], 1)
        self.service.tick()
        self.assertEqual(self.service.backend.deploy.call_count, 2)

    def test_failed_job_retry_uses_new_attempt_and_cooldown(self):
        self.service.create('123', 'octocat')
        self.service.tick()   # identity -> configuration -> deployment -> readiness
        self.service.backend.pending.side_effect = SignupError('deploy_failed')
        self.service.tick()
        with self.assertRaises(SignupError) as caught:
            self.service.retry('123')
        self.assertEqual(caught.exception.code, 'busy')
        record = self.service.get('123')
        record['updatedAt'] -= 20
        self.service.store.save('owner-123', record)
        self.service.backend.job_failed.return_value = True
        retried = self.service.retry('123')
        self.assertEqual((retried['stage'], retried['attempt']), ('deployment', 2))

    def test_removed_eligibility_cannot_retry_but_can_observe(self):
        self.service.create('123', 'octocat')
        self.service.allowlist = Allowlist(self.service.store, ())
        with self.assertRaises(SignupError): self.service.retry('123')
        self.assertIsNotNone(self.service.public(self.service.get('123')))

    def test_cleanup_requires_two_absence_observations_and_never_treats_error_as_absence(self):
        self.service.create('123', 'octocat')
        for _ in range(4): self.service.tick()
        def age():
            record = self.service.get('123')
            record['updatedAt'] -= 61
            self.service.store.save('owner-123', record)
        age()
        self.service.backend.deleted.side_effect = SignupError('state_unavailable')
        with self.assertRaises(SignupError): self.service.tick()
        self.service.dex.delete.assert_not_called()
        self.service.backend.deleted.side_effect = None
        self.service.backend.deleted.return_value = True
        self.service.tick()
        self.service.dex.delete.assert_not_called()
        age()
        record = self.service.get('123')
        record['missingSince'] -= 61
        self.service.store.save('owner-123', record)
        self.service.tick()
        self.assertEqual(self.service.get('123')['stage'], 'deleted')
        self.service.dex.delete.assert_called_once_with('workspace-123')

    def test_worker_replays_external_effect_after_state_save_loss(self):
        self.service.create('123', 'octocat')
        with patch.object(self.service.store, 'save', side_effect=SignupError('state_unavailable')):
            with self.assertRaises(SignupError): self.service.tick()
        self.service.tick()
        self.assertEqual(self.service.dex.ensure.call_count, 2)
        self.assertEqual(self.service.dex.ensure.call_args_list[0], self.service.dex.ensure.call_args_list[1])
        self.assertEqual(self.service.get('123')['stage'], 'readiness')

    def test_cleanup_never_deletes_live_workspace_identity(self):
        self.service.create('123', 'octocat')
        for _ in range(4): self.service.tick()
        self.service.backend.absent.return_value = False
        with self.assertRaises(SignupError): self.service.cleanup('octocat')
        self.service.dex.delete.assert_not_called()

    def test_cleanup_idempotent_and_retains_ownership(self):
        self.service.create('123', 'octocat')
        for _ in range(4): self.service.tick()
        self.service.cleanup('octocat'); self.service.cleanup('octocat')
        self.assertEqual(self.service.get('123')['stage'], 'deleted')
        self.assertEqual(self.service.store.get('slug-octocat')['owner'], '123')

    def test_missing_claims_and_multiple_ids_denied(self):
        for value in ('', '123,999', 'octocat', '0', '-1'):
            with self.assertRaises(SignupError):
                identity({'X-Forwarded-Groups': value, 'X-Forwarded-Preferred-Username': 'octocat'})

    def test_incomplete_readiness_times_out_without_open_link(self):
        self.service.create('123', 'octocat')
        self.service.tick()   # reaches readiness and stamps readinessSince
        record = self.service.get('123')
        record['readinessSince'] -= 1300
        self.service.store.save('owner-123', record)
        self.service.backend.pending.return_value = 'workspace'
        self.service.tick()
        result = self.service.public(self.service.get('123'))
        self.assertEqual(result['error']['code'], 'readiness_timeout')
        self.assertIsNone(result['url'])


class SignupHTTPTest(unittest.TestCase):
    def setUp(self):
        self.service = fixture()
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0),
            handler(self.service, 'https://signup.example.test', 's' * 32, b'<html>signup</html>'))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.headers = {'X-Forwarded-Groups': '123', 'X-Forwarded-Preferred-Username': 'octocat', 'Cookie': 'session=test'}

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=20)
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response.status, json.loads(data)

    def test_admin_routes_are_not_dispatched_even_with_identity(self):
        for path in ('/api/workspaces', '/api/provision/create', '/oauth/api/workspaces', '/api/admin/token'):
            self.assertEqual(self.request('GET', path, headers=self.headers)[0], 404)

    def test_session_and_csrf_required(self):
        self.assertEqual(self.request('GET', '/api/signup/me')[0], 401)
        self.assertEqual(self.request('POST', '/api/signup/workspace', '{}', self.headers)[0], 403)

    def test_csrf_is_bound_to_session_and_origin(self):
        _, me = self.request('GET', '/api/signup/me', headers=self.headers)
        headers = dict(self.headers, Origin='https://signup.example.test', **{'X-CSRF-Token': me['csrfToken']})
        for override in ({'Origin': 'https://attacker.test'}, {'Cookie': 'session=other'}, {'X-Forwarded-Groups': '456'}):
            with self.subTest(override=override):
                self.assertEqual(self.request('POST', '/api/signup/workspace', '{}', headers | override)[0], 403)
        self.assertFalse(self.service.store.records)

    def test_malformed_oversized_and_forged_payloads_have_no_effects(self):
        _, me = self.request('GET', '/api/signup/me', headers=self.headers)
        headers = dict(self.headers, Origin='https://signup.example.test', **{'X-CSRF-Token': me['csrfToken']})
        for body in ('{', '[]', 'null', '"string"', '{"migrate":true}', '{"user":"other"}', ' ' * 1025):
            with self.subTest(body=body[:20]):
                self.assertEqual(self.request('POST', '/api/signup/workspace', body, headers)[0], 400)
        self.assertFalse(self.service.store.records)

    def test_unauthorized_and_unapproved_requests_never_create(self):
        other = self.headers | {'X-Forwarded-Groups': '999'}
        _, me = self.request('GET', '/api/signup/me', headers=other)
        self.assertFalse(me['eligible'])
        headers = other | {'Origin': 'https://signup.example.test', 'X-CSRF-Token': me['csrfToken']}
        self.assertEqual(self.request('POST', '/api/signup/workspace', '{}', headers)[0], 403)
        self.assertFalse(self.service.store.records)

    def test_own_create_status_flow_and_untrusted_body_rejected(self):
        status, me = self.request('GET', '/api/signup/me', headers=self.headers)
        self.assertEqual(status, 200)
        headers = dict(self.headers, Origin='https://signup.example.test', **{'X-CSRF-Token': me['csrfToken']})
        self.assertEqual(self.request('POST', '/api/signup/workspace', '{"owner":"999"}', headers)[0], 400)
        self.assertEqual(self.request('POST', '/api/signup/workspace', '{}', headers)[0], 202)
        for _ in range(4): self.service.tick()
        _, status = self.request('GET', '/api/signup/status', headers=self.headers)
        self.assertEqual(status['operation']['stage'], 'ready')
        other = dict(self.headers, **{'X-Forwarded-Groups': '999'})
        self.assertIsNone(self.request('GET', '/api/signup/status', headers=other)[1]['operation'])

    def test_me_reports_access_the_estimate_and_support(self):
        _, me = self.request('GET', '/api/signup/me', headers=self.headers)
        self.assertEqual((me['eligible'], me['access'], me['typicalSeconds'], me['supportUrl']),
                         (True, {'state': 'allowed'}, None, ''))
        _, other = self.request('GET', '/api/signup/me', headers=self.headers | {'X-Forwarded-Groups': '999'})
        self.assertEqual((other['eligible'], other['access']), (False, {'state': 'closed'}))


def auto_fixture(seats=1, waitlist=True, min_age_days=0):
    """A service with automatic approval on. Logins are 'u<id>'."""
    service = fixture()
    store = service.store
    service.access = Access(store, Allowlist(store, set()), Blocklist(store), Waitlist(store), service.backend,
                            Policy(auto_approve=True, seats=seats, waitlist=waitlist, min_age_days=min_age_days))
    service.backend.lookup.side_effect = lambda login: {
        'id': int(login[1:]), 'login': login, 'type': 'User', 'created_at': '2015-01-01T00:00:00Z'}
    return service


def fail(service, owner):
    """Make the owner's setup fail with a retryable error, long enough ago to retry."""
    record = service.get(owner)
    record.update(stage='failed', failedStage='identity', updatedAt=time.time() - 60,
                  error={'code': 'dex_unavailable', 'retryable': True})
    service.store.save('owner-' + owner, record)


class AccessWorkflowTest(unittest.TestCase):
    """Automatic approval through the workflow: create, retry, the worker."""

    def test_a_freed_seat_admits_the_first_in_line_who_then_leaves_the_waitlist(self):
        service = auto_fixture(seats=1)
        service.create('1', 'u1')
        self.assertEqual(service.access.join('5', 'u5'), {'state': 'waitlisted', 'position': 1})
        record = service.get('1')
        record['stage'] = 'deleted'
        service.store.save('owner-1', record)
        with patch('provisioning.event') as logged:
            self.assertEqual(service.create('5', 'u5')['stage'], 'identity')
        self.assertFalse(service.access.waitlist.contains('5', fresh=True))
        admitted = [c for c in logged.call_args_list if c.args[1] == 'signup_admitted']
        self.assertEqual(admitted[0].kwargs, {'github_id': '5', 'via': 'seat', 'seats_used': 1, 'seats_limit': 1})

    def test_a_failed_waitlist_cleanup_never_fails_the_create(self):
        service = auto_fixture(seats=2)
        service.access.waitlist.add('5', 'u5', 'self')   # in line, within the free seats
        service.access.waitlist.remove = Mock(side_effect=SignupError('busy'))
        with patch('provisioning.event') as logged:
            self.assertEqual(service.create('5', 'u5')['stage'], 'identity')
        self.assertIn('signup_waitlist_cleanup_failed', [c.args[1] for c in logged.call_args_list])

    def test_sequential_creates_fill_the_cap_exactly(self):
        service = auto_fixture(seats=2, waitlist=False)
        service.create('5', 'u5'), service.create('6', 'u6')
        with self.assertRaises(SignupError) as raised:
            service.create('7', 'u7')
        self.assertEqual(raised.exception.code, 'signup_full')
        self.assertNotIn('owner-7', service.store.records)
        self.assertNotIn('slug-u7', service.store.records)

    def test_retry_keeps_the_seat_while_the_record_lives(self):
        service = auto_fixture(seats=1, waitlist=False)
        service.create('5', 'u5')
        fail(service, '5')
        self.assertEqual(service.retry('5', login='u5')['stage'], 'identity')

    def test_a_deleted_workspace_needs_a_new_seat_to_come_back(self):
        service = auto_fixture(seats=1, waitlist=False)
        service.create('5', 'u5')
        record = service.get('5')
        record['stage'] = 'deleted'
        service.store.save('owner-5', record)
        service.create('6', 'u6')   # took the freed seat
        with self.assertRaises(SignupError) as raised:
            service.retry('5', login='u5')
        self.assertEqual(raised.exception.code, 'signup_full')
        self.assertEqual(service.get('5')['stage'], 'deleted')

    def test_recreating_a_deleted_workspace_takes_the_seat_like_a_create(self):
        # Found on a real cluster: someone whose workspace was deleted waits in
        # line, gets a seat and recreates through retry. Without the same
        # bookkeeping as create, their waitlist entry stayed, and a later
        # deletion put them back at their OLD place, ahead of later joiners.
        service = auto_fixture(seats=1)
        service.create('5', 'u5')
        record = service.get('5')
        record['stage'] = 'deleted'
        service.store.save('owner-5', record)
        service.create('6', 'u6')                     # the seat is taken
        service.access.join('5', 'u5')                # 5 waits for it...
        service.access.join('7', 'u7')                # ...and so does 7, later
        record = service.get('6')
        record['stage'] = 'deleted'
        service.store.save('owner-6', record)         # the seat frees up
        with patch('provisioning.event') as logged:
            self.assertEqual(service.retry('5', login='u5')['stage'], 'identity')
        admitted = [c.kwargs for c in logged.call_args_list if c.args[1] == 'signup_admitted']
        self.assertEqual(admitted, [{'github_id': '5', 'via': 'seat', 'seats_used': 1, 'seats_limit': 1}])
        self.assertFalse(service.access.waitlist.contains('5', fresh=True))
        record = service.get('5')
        record['stage'] = 'deleted'
        service.store.save('owner-5', record)         # deleted again: 7 is first now
        self.assertEqual(service.access.decide('7', 'u7', fresh=True)['state'], 'allowed')
        self.assertEqual(service.access.decide('5', 'u5', fresh=True)['state'], 'joinable')

    def test_a_block_stops_create_and_retry_but_keeps_the_workspace(self):
        service = auto_fixture(seats=5)
        service.create('5', 'u5')
        before = service.get('5')
        service.access.blocklist.add('5', 'u5', 'alice')
        for call in (lambda: service.create('5', 'u5'), lambda: service.retry('5', login='u5')):
            with self.assertRaises(SignupError) as raised:
                call()
            self.assertEqual(raised.exception.code, 'signup_blocked')
        self.assertEqual(service.get('5'), before)

    def test_retry_without_a_record_follows_the_same_rules(self):
        service = fixture()
        self.assertIsNone(service.retry('123', login='octocat'))
        with self.assertRaises(SignupError) as raised:
            service.retry('999', login='other')
        self.assertEqual(raised.exception.code, 'not_eligible')


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.service = fixture()
        self.service.backend.deleted.return_value = False

    def add_ready(self, count):
        for index in range(count):
            self.service.store.save(f'owner-9{index:02d}', {
                'owner': f'9{index:02d}', 'slug': f'r{index}', 'stage': 'ready', 'operationId': f'op{index}',
                'startedAt': 1.0, 'readyAt': 2.0, 'updatedAt': time.time() - 1000 - index})

    def test_a_crowd_of_ready_workspaces_never_starves_a_new_signup(self):
        self.add_ready(30)
        self.service.create('123', 'octocat')
        for _ in range(4):
            self.service.tick()
        self.assertEqual(self.service.get('123')['stage'], 'ready')
        # ... and all 30 were re-checked along the way, ten per tick.
        self.assertEqual(sorted({c.args[0] for c in self.service.backend.deleted.call_args_list}),
                         sorted(f'r{i}' for i in range(30)))

    def test_a_signup_spike_moves_together_instead_of_one_at_a_time(self):
        service = auto_fixture(seats=100)
        service.backend.deleted.return_value = False
        for owner in range(1, 26):
            service.create(str(owner), f'u{owner}')
        ticks = 0
        while any(r['stage'] != 'ready' for _, r in service.store.operations()) and ticks < 30:
            service.tick()
            ticks += 1
        # 25 setups x 4 steps at 10 a tick: 10 ticks (one a tick took 100).
        self.assertLessEqual(ticks, 12)
        self.assertTrue(all(r['stage'] == 'ready' for _, r in service.store.operations()))

    def test_one_failing_setup_does_not_hold_up_the_others(self):
        self.service.create('123', 'octocat')
        other = auto_fixture(seats=5)
        self.service.access = other.access
        self.service.backend.lookup.side_effect = other.backend.lookup.side_effect
        self.service.create('5', 'u5')
        real_advance = self.service.advance

        def advance(name, record):
            if record['owner'] == '123':
                raise RuntimeError('boom')
            real_advance(name, record)

        with patch.object(self.service, 'advance', side_effect=advance),                 patch('provisioning.event') as logged, self.assertRaises(RuntimeError):
            self.service.tick()
        self.assertEqual(self.service.get('5')['stage'], 'readiness')
        failed = [c.kwargs for c in logged.call_args_list if c.args[1] == 'signup_step_failed']
        self.assertEqual([f['exception_type'] for f in failed], ['RuntimeError'])

    def test_past_the_budget_only_the_oldest_setup_and_one_recheck_run(self):
        self.add_ready(3)
        for owner, login in (('123', 'octocat'),):
            self.service.create(owner, login)
        with patch('provisioning.TICK_BUDGET_SECONDS', -1):
            self.service.tick()
        self.assertEqual(self.service.get('123')['stage'], 'configuration')
        self.assertEqual(self.service.backend.deleted.call_count, 1)

    def test_the_recheck_runs_even_when_advancing_fails(self):
        self.add_ready(1)
        self.service.create('123', 'octocat')
        with patch.object(self.service, 'advance', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                self.service.tick()
        self.service.backend.deleted.assert_called_once_with('r0')

    def test_ready_records_their_time_and_the_wait_names_what_is_missing(self):
        self.service.create('123', 'octocat')
        self.service.tick()   # identity -> configuration -> deployment -> readiness
        self.service.backend.pending.return_value = 'certificate'
        self.service.tick()
        self.assertEqual(self.service.get('123')['waitingFor'], 'certificate')
        record = self.service.get('123')
        record['readinessSince'] -= 1300
        self.service.store.save('owner-123', record)
        with patch('signup_errors.event') as logged:
            self.service.tick()
        self.assertEqual(self.service.get('123')['error']['code'], 'readiness_timeout')
        self.assertEqual(logged.call_args.kwargs['waiting_for'], 'certificate')
        self.service.backend.pending.return_value = None
        fail(self.service, '123')
        record = self.service.get('123')
        record.update(stage='readiness', startedAt=time.time(), readinessSince=time.time())
        self.service.store.save('owner-123', record)
        self.service.tick()
        done = self.service.get('123')
        self.assertEqual(done['stage'], 'ready')
        self.assertNotIn('waitingFor', done)
        self.assertGreaterEqual(done['readyAt'], done['startedAt'])

    def test_burst_finishes_in_signup_order_not_round_robin(self):
        # Issue #1053 Part 1: in a burst of 100, the first signup becomes ready
        # within a few passes (2) instead of 31, and signups finish in arrival order.
        service = auto_fixture(seats=200)
        service.backend.deleted.return_value = False
        clock = [1_000_000.0]
        with patch('time.time', lambda: clock[0]):
            for i in range(100):
                clock[0] += 0.01
                service.create(str(1000 + i), f'u{1000 + i}')
            first_ready_pass = None
            for passes in range(1, 50):
                clock[0] += 3.0
                service.tick()
                ready = [r for _, r in service.store.operations() if r['stage'] == 'ready']
                if ready and first_ready_pass is None:
                    first_ready_pass = passes
                if len(ready) == 100:
                    break
        self.assertLessEqual(first_ready_pass, 3)
        ready_order = sorted(
            (r for _, r in service.store.operations() if r['stage'] == 'ready'),
            key=lambda r: (r['readyAt'], int(r['owner'])),
        )
        self.assertEqual(len(ready_order), 100)
        # First 10 signups finish before the last 10 signups.
        self.assertLess(max(r['readyAt'] for r in ready_order[:10]),
                        min(r['readyAt'] for r in ready_order[-10:]))

    def test_burst_queue_wait_does_not_trigger_readiness_timeout(self):
        # Issue #1053 Part 2: a burst of 300 where each workspace is pending on
        # its first check and passes take 15 s must produce 0 readiness_timeout
        # failures because the readiness clock starts when entering readiness.
        service = auto_fixture(seats=400)
        service.backend.deleted.return_value = False
        clock = [1_000_000.0]
        seen = set()

        def pending(record):
            if record['owner'] in seen:
                return None
            seen.add(record['owner'])
            return 'workspace'

        service.backend.pending.side_effect = pending
        with patch('time.time', lambda: clock[0]):
            for i in range(300):
                clock[0] += 0.001
                service.create(str(1000 + i), f'u{1000 + i}')
            for _ in range(500):
                service.tick()
                clock[0] += 15.0
                done = sum(1 for _, r in service.store.operations() if r['stage'] in ('ready', 'failed'))
                if done == 300:
                    break
        failed = [r for _, r in service.store.operations() if r['stage'] == 'failed']
        self.assertEqual(failed, [])
        self.assertEqual(sum(1 for _, r in service.store.operations() if r['stage'] == 'ready'), 300)

    def test_inflight_readiness_without_readiness_since_falls_back_to_started_at(self):
        # Records created before this deploy lack readinessSince and still time out
        # cleanly against startedAt without crashing.
        self.service.store.save('owner-123', {
            'owner': '123', 'login': 'octocat', 'slug': 'octocat', 'operationId': 'op1',
            'stage': 'readiness', 'attempt': 1, 'startedAt': time.time() - 1300,
            'updatedAt': time.time() - 10, 'error': None, 'migrate': False,
        })
        self.service.backend.pending.return_value = 'workspace'
        self.service.tick()
        self.assertEqual(self.service.get('123')['error']['code'], 'readiness_timeout')

    def test_readiness_lane_does_not_steal_work_slots_from_new_signups(self):
        # Even with 15 workspaces waiting in readiness, a brand-new signup still
        # advances through all work stages on the very next tick.
        service = auto_fixture(seats=50)
        service.backend.deleted.return_value = False
        service.backend.pending.return_value = 'workspace'
        now = time.time()
        for i in range(15):
            service.store.save(f'owner-5{i:02d}', {
                'owner': f'5{i:02d}', 'login': f'w{i}', 'slug': f'w{i}', 'operationId': f'op{i}',
                'stage': 'readiness', 'attempt': 1, 'startedAt': now - 100,
                'readinessSince': now - 50, 'updatedAt': now - 10 - i, 'error': None, 'migrate': False,
            })
        service.create('999', 'u999')
        service.tick()
        self.assertEqual(service.get('999')['stage'], 'readiness')

    def test_typical_setup_time(self):
        self.assertIsNone(self.service.typical_seconds())
        for index, seconds in enumerate((100, 200, 600, 50_000)):
            self.service.store.save(f'owner-8{index}', {
                'owner': f'8{index}', 'stage': 'ready', 'startedAt': 1000.0, 'readyAt': 1000.0 + seconds,
                'updatedAt': time.time(), 'migrate': seconds == 50_000})
        self.service._typical_expires = 0
        self.assertEqual(self.service.typical_seconds(), 200)   # migration excluded
        self.service._typical_expires = 0
        self.service.store.operations = Mock(side_effect=SignupError('state_unavailable'))
        self.assertIsNone(self.service.typical_seconds())       # never fails the page


class WaitlistHTTPTest(unittest.TestCase):
    def setUp(self):
        self.service = auto_fixture(seats=1)
        self.service.create('1', 'u1')
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler(
            self.service, 'https://signup.example.test', 's' * 32, b'<html>signup</html>', 'https://help.test'))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.headers = {'X-Forwarded-Groups': '5', 'X-Forwarded-Preferred-Username': 'u5', 'Cookie': 'session=test'}

    request = SignupHTTPTest.request

    def write_headers(self):
        _, me = self.request('GET', '/api/signup/me', headers=self.headers)
        return dict(self.headers, Origin='https://signup.example.test', **{'X-CSRF-Token': me['csrfToken']})

    def test_join_over_http_is_idempotent_and_shows_on_me(self):
        _, me = self.request('GET', '/api/signup/me', headers=self.headers)
        self.assertEqual((me['access'], me['supportUrl']), ({'state': 'joinable'}, 'https://help.test'))
        headers = self.write_headers()
        for _ in range(2):
            self.assertEqual(self.request('POST', '/api/signup/waitlist', '{}', headers),
                             (200, {'access': {'state': 'waitlisted', 'position': 1}}))
        _, me = self.request('GET', '/api/signup/me', headers=self.headers)
        self.assertEqual((me['eligible'], me['access']), (False, {'state': 'waitlisted', 'position': 1}))

    def test_join_needs_the_same_proof_as_create(self):
        headers = self.write_headers()
        for override, body, status in (({'Origin': 'https://attacker.test'}, '{}', 403),
                                       ({'X-CSRF-Token': 'forged'}, '{}', 403),
                                       ({}, '{"login":"other"}', 400), ({}, ' ' * 1025, 400)):
            with self.subTest(override=override, body=body[:10]):
                self.assertEqual(self.request('POST', '/api/signup/waitlist', body, headers | override)[0], status)
        self.assertIsNone(self.service.store.get('signup-waitlist'))

    def test_creating_while_in_line_shows_the_state_not_a_crash(self):
        headers = self.write_headers()
        self.request('POST', '/api/signup/waitlist', '{}', headers)
        status, payload = self.request('POST', '/api/signup/workspace', '{}', headers)
        self.assertEqual((status, payload['code']), (409, 'signup_waitlisted'))


if __name__ == '__main__':
    unittest.main()
