"""Unit & HTTP integration tests for Agent Spend budget caps (#573, Phase 4).

Run:  python3 -m unittest tests.spend_caps_test -v   (from charts/workspace/)
"""

import http.client
from http.server import HTTPServer
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import spend_caps as sc  # noqa: E402
import token_pricing as tp  # noqa: E402


class SpendCapsPureTests(unittest.TestCase):
    def test_usd_to_micro_precision_and_validation(self):
        self.assertEqual(sc.usd_to_micro('0.01'), 10_000)
        self.assertEqual(sc.usd_to_micro(25), 25_000_000)
        self.assertEqual(sc.usd_to_micro(1.234567), 1_234_567)
        self.assertIsNone(sc.usd_to_micro(None))
        self.assertIsNone(sc.usd_to_micro(''))
        self.assertEqual(sc.micro_to_usd(1_500_000), 1.5)

        for bad in (0, -1, '-0.5', True, False, 'abc', 'nan', 'inf'):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    sc.usd_to_micro(bad)

    def test_validate_caps_config_rules_and_bounds(self):
        cfg = sc.validate_caps_config({
            'workspace': {'soft_usd': 10, 'hard_usd': 25, 'window_days': 7},
            'projects': {
                'alpha': {'softUsd': 2.5, 'hardUsd': 5, 'windowDays': 1},
                'empty': {},
            },
        })
        self.assertEqual(cfg['workspace']['soft_micro_usd'], 10_000_000)
        self.assertEqual(cfg['workspace']['hard_micro_usd'], 25_000_000)
        self.assertEqual(cfg['workspace']['window_days'], 7)
        self.assertIn('alpha', cfg['projects'])
        self.assertNotIn('empty', cfg['projects'])
        self.assertEqual(cfg['projects']['alpha']['soft_micro_usd'], 2_500_000)

        # soft_usd > hard_usd rejected
        with self.assertRaises(ValueError):
            sc.validate_caps_config({'workspace': {'soft_usd': 30, 'hard_usd': 20}})

        # window_days bounds
        for bad_win in (0, -1, 366, True, 'week'):
            with self.subTest(bad_win=bad_win):
                with self.assertRaises(ValueError):
                    sc.validate_caps_config({'workspace': {'hard_usd': 10, 'window_days': bad_win}})

    def test_evaluate_caps_fast_path_allow_warn_deny_and_scope_precedence(self):
        # No caps -> fast path never calls spend_reader
        reader = mock.MagicMock()
        dec = sc.evaluate_caps({'workspace': None, 'projects': {}}, reader, project_id='alpha')
        self.assertEqual(dec['outcome'], 'allow')
        self.assertEqual(dec['reason'], 'no_cap_configured')
        reader.assert_not_called()

        cfg = sc.validate_caps_config({
            'workspace': {'soft_usd': 10, 'hard_usd': 20, 'window_days': 30},
            'projects': {'alpha': {'soft_usd': 2, 'hard_usd': 5, 'window_days': 7}},
        })

        # Under both caps -> allow
        dec = sc.evaluate_caps(cfg, lambda w, p: (1_000_000, {'measured': 1}), project_id='alpha')
        self.assertEqual(dec['outcome'], 'allow')
        self.assertEqual(dec['reason'], 'within_cap')

        # Project soft cap exceeded -> warn scoped to project alpha
        def _soft_alpha(w, p):
            return (3_000_000, {'measured': 2}) if p == 'alpha' else (3_000_000, {'measured': 2})

        dec = sc.evaluate_caps(cfg, _soft_alpha, project_id='alpha')
        self.assertEqual(dec['outcome'], 'warn')
        self.assertEqual(dec['reason'], 'soft_cap_exceeded')
        self.assertEqual(dec['scope'], 'project')
        self.assertEqual(dec['scope_id'], 'alpha')
        self.assertIn('estimate', dec['message'].lower())

        # Project hard cap exceeded beats workspace allow -> deny scoped to project alpha
        def _hard_alpha(w, p):
            return (5_500_000, {'measured': 4}) if p == 'alpha' else (6_000_000, {'measured': 5})

        dec = sc.evaluate_caps(cfg, _hard_alpha, project_id='alpha')
        self.assertEqual(dec['outcome'], 'deny')
        self.assertEqual(dec['reason'], 'hard_cap_exceeded')
        self.assertEqual(dec['scope'], 'project')
        self.assertEqual(dec['scope_id'], 'alpha')

        # Other project 'beta' with workspace under cap -> allow
        dec_beta = sc.evaluate_caps(cfg, _hard_alpha, project_id='beta')
        self.assertEqual(dec_beta['outcome'], 'allow')

    def test_evaluate_caps_fails_closed_on_ledger_fault_when_hard_cap_configured(self):
        cfg = sc.validate_caps_config({'workspace': {'hard_usd': 10, 'window_days': 7}})

        def _boom(w, p):
            raise RuntimeError('corrupt ledger')

        dec = sc.evaluate_caps(cfg, _boom)
        self.assertEqual(dec['outcome'], 'deny')
        self.assertEqual(dec['reason'], 'spend_cap_evaluation_error')
        self.assertIn('failed closed', dec['message'].lower())

        # Soft-only cap degrades to allow on fault
        soft_only = sc.validate_caps_config({'workspace': {'soft_usd': 10, 'window_days': 7}})
        dec_soft = sc.evaluate_caps(soft_only, _boom)
        self.assertEqual(dec_soft['outcome'], 'allow')
        self.assertEqual(dec_soft['reason'], 'soft_cap_evaluation_error')

    def test_persistence_env_layering_and_receipts_rotation(self):
        tmp = tempfile.mkdtemp(prefix='kc-spend-caps-')
        self.addCleanup(shutil.rmtree, tmp, True)

        env = {sc.ENV_SPEND_CAPS_JSON: json.dumps({'workspace': {'hard_usd': 50, 'window_days': 30}})}
        cfg, src = sc.load_caps_config(caps_dir=tmp, env=env)
        self.assertEqual(src, 'values')
        self.assertEqual(cfg['workspace']['hard_usd'], 50.0)

        # Runtime PVC file overrides env defaults
        sc.save_caps_config({'workspace': {'soft_usd': 5, 'hard_usd': 15, 'window_days': 7}}, caps_dir=tmp)
        cfg2, src2 = sc.load_caps_config(caps_dir=tmp, env=env)
        self.assertEqual(src2, 'file')
        self.assertEqual(cfg2['workspace']['hard_usd'], 15.0)

        # Receipts append + newest-first list
        sc.append_receipt({'outcome': 'warn', 'reason': 'soft_cap_exceeded', 'spent_micro_usd': 6_000_000, 'spent_usd': 6.0},
                          action='hypervisor_turn', project_id='alpha', caps_dir=tmp, now=100.0)
        sc.append_receipt({'outcome': 'deny', 'reason': 'hard_cap_exceeded', 'spent_micro_usd': 16_000_000, 'spent_usd': 16.0},
                          action='create_task', project_id='alpha', caps_dir=tmp, now=200.0)
        rows = sc.list_receipts(limit=10, caps_dir=tmp)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['outcome'], 'deny')
        self.assertEqual(rows[1]['outcome'], 'warn')


class SpendCapsHttpEnforcementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='kc-spend-http-'))
        self.caps_dir = os.path.join(self.tmp, 'spend-caps')
        self.hv_dir = os.path.join(self.tmp, 'hypervisor')
        self.tasks_dir = os.path.join(self.tmp, 'tasks')
        self.proj_dir = os.path.join(self.tmp, 'projects')
        self.feed_dir = os.path.join(self.tmp, 'feed')
        for d in (self.caps_dir, self.hv_dir, self.tasks_dir, self.proj_dir, self.feed_dir):
            os.makedirs(d, exist_ok=True)

        # Register project alpha mapped to /tmp/proj-alpha and beta mapped to /tmp/proj-beta
        with open(os.path.join(self.proj_dir, 'alpha.json'), 'w', encoding='utf-8') as f:
            json.dump({
                'id': 'alpha', 'name': 'Alpha', 'status': 'active',
                'workdirs': [os.path.join(self.tmp, 'proj-alpha')],
            }, f)
        with open(os.path.join(self.proj_dir, 'beta.json'), 'w', encoding='utf-8') as f:
            json.dump({
                'id': 'beta', 'name': 'Beta', 'status': 'active',
                'workdirs': [os.path.join(self.tmp, 'proj-beta')],
            }, f)
        os.makedirs(os.path.join(self.tmp, 'proj-alpha'), exist_ok=True)
        os.makedirs(os.path.join(self.tmp, 'proj-beta'), exist_ok=True)

        # Seed a recent thread in project alpha with ~$6.00 of Claude Sonnet 4.6 spend:
        # 2,000,000 input tokens @ $3.00/MTok = $6.00 exactly.
        now = time.time()
        t_dir = os.path.join(self.hv_dir, 'hv-spend-1')
        os.makedirs(t_dir, exist_ok=True)
        with open(os.path.join(t_dir, 'thread.json'), 'w', encoding='utf-8') as f:
            json.dump({
                'id': 'hv-spend-1',
                'title': 'Heavy alpha session',
                'assistant': 'claude',
                'project_id': 'alpha',
                'workdir': os.path.join(self.tmp, 'proj-alpha'),
                'status': 'idle',
                'created_at': now - 3600,
                'updated_at': now - 60,
                'product': {
                    'tokens': {
                        'schema': 2,
                        'input': 2_000_000,
                        'cache_read': 0,
                        'cache_write': 0,
                        'output': 0,
                        'records': 1,
                        'by_model': {
                            'claude-sonnet-4-6': {
                                'input': 2_000_000, 'cache_read': 0,
                                'cache_write': 0, 'output': 0, 'records': 1,
                            },
                        },
                    },
                },
            }, f)

        import server
        self.server_mod = server
        self.httpd = HTTPServer(('127.0.0.1', 0), server.BrowserHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _req(self, method, path, body=None, *, auth=True):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        headers = {}
        if not auth:
            headers['X-Test-NoAuth'] = '1'
        raw = None
        if body is not None:
            raw = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        data = resp.read().decode('utf-8')
        conn.close()
        return resp.status, (json.loads(data) if data else None)

    def test_caps_api_and_hard_soft_enforcement_for_tasks_and_hypervisor(self):
        srv = self.server_mod
        import feed_manager
        import hypervisor_session as hv_mod

        def _auth(handler, *args, **kwargs):
            return handler.headers.get('X-Test-NoAuth') != '1'

        fake_session = mock.MagicMock()
        fake_session.id = 'hv-spend-1'
        fake_session.status.return_value = 'idle'
        fake_session.summary.return_value = {
            'id': 'hv-spend-1',
            'project_id': 'alpha',
            'workdir': os.path.join(self.tmp, 'proj-alpha'),
            'assistant': 'claude',
            'status': 'idle',
        }

        with mock.patch.dict(os.environ, {sc.ENV_SPEND_CAPS_DIR: self.caps_dir}), \
                mock.patch.object(srv.BrowserHandler, 'check_claude_auth', _auth), \
                mock.patch.object(srv, 'READONLY_MODE', False), \
                mock.patch.object(hv_mod, 'HYPERVISOR_DIR', self.hv_dir), \
                mock.patch.object(srv.HypervisorSession, 'HYPERVISOR_DIR', self.hv_dir, create=True), \
                mock.patch.object(srv.ClaudeTaskManager, 'TASKS_DIR', self.tasks_dir), \
                mock.patch.object(srv.ProjectsManager, 'PROJECTS_DIR', self.proj_dir), \
                mock.patch.object(feed_manager.FeedManager, 'FEED_DIR', self.feed_dir), \
                mock.patch.object(feed_manager.FeedManager, 'ITEMS_PATH', os.path.join(self.feed_dir, 'items.jsonl')), \
                mock.patch.object(feed_manager.FeedManager, 'STATE_PATH', os.path.join(self.feed_dir, 'state.json')), \
                mock.patch.object(srv.HypervisorSession, 'get', return_value=fake_session):

            # 1. Auth required
            st, _ = self._req('GET', '/api/spend/caps', auth=False)
            self.assertEqual(st, 401)

            # 2. Invalid cap rejected (soft > hard)
            st, err = self._req('PUT', '/api/spend/caps', {
                'workspace': {'soft_usd': 20, 'hard_usd': 10, 'window_days': 30},
            })
            self.assertEqual(st, 400, err)

            # 3. Configure soft cap ($4) and hard cap ($10) on project alpha -> $6 spend is in WARN zone
            st, saved = self._req('PUT', '/api/spend/caps', {
                'projects': {'alpha': {'soft_usd': 4.0, 'hard_usd': 10.0, 'window_days': 30}},
            })
            self.assertEqual(st, 200, saved)
            self.assertTrue(saved['ok'])
            self.assertEqual(saved['status']['projects']['alpha']['outcome'], 'warn')

            # GET /api/spend surfaces caps status
            st, spend_body = self._req('GET', '/api/spend')
            self.assertEqual(st, 200)
            self.assertEqual(spend_body['caps']['projects']['alpha']['outcome'], 'warn')

            # 4. Soft cap allows chat turn, returns spend_cap_warning, and posts coalesced Feed item
            st, msg_resp = self._req('POST', '/api/hypervisor/threads/hv-spend-1/messages',
                                     {'message': 'Keep going'})
            self.assertEqual(st, 200, msg_resp)
            self.assertTrue(msg_resp['ok'])
            self.assertEqual(msg_resp['spend_cap_warning']['outcome'], 'warn')
            self.assertEqual(fake_session.send.call_count, 1)

            # Second soft-cap turn coalesces Feed item instead of duplicating it
            st, _ = self._req('POST', '/api/hypervisor/threads/hv-spend-1/messages',
                              {'message': 'Another turn'})
            self.assertEqual(st, 200)
            feed_items = feed_manager.FeedManager.list(limit=20)
            warn_items = [it for it in feed_items if it.get('source') == 'spend-cap']
            self.assertEqual(len(warn_items), 1)

            # 5. Lower project alpha hard cap to $5 (< $6 spent) -> DENY!
            st, _ = self._req('PUT', '/api/spend/caps', {
                'projects': {'alpha': {'soft_usd': 3.0, 'hard_usd': 5.0, 'window_days': 30}},
            })
            self.assertEqual(st, 200)

            # 5a. Hypervisor send_message blocked with 429 and session.send NOT called again
            st, denied = self._req('POST', '/api/hypervisor/threads/hv-spend-1/messages',
                                   {'message': 'Should be blocked'})
            self.assertEqual(st, 429, denied)
            self.assertEqual(denied['code'], 'spend_cap_exceeded')
            self.assertEqual(denied['spend_cap']['scope'], 'project')
            self.assertEqual(denied['spend_cap']['scope_id'], 'alpha')
            self.assertEqual(fake_session.send.call_count, 2)

            # 5b. Hypervisor create_thread with message blocked with 429
            st, denied_new = self._req('POST', '/api/hypervisor/threads', {
                'message': 'Start something expensive',
                'project_id': 'alpha',
            })
            self.assertEqual(st, 429, denied_new)
            self.assertEqual(denied_new['code'], 'spend_cap_exceeded')

            # 5c. Build/task creation in project alpha (even via workdir alone!) blocked with 429
            st, denied_task = self._req('POST', '/api/claude/tasks', {
                'prompt': 'Build feature',
                'workdir': os.path.join(self.tmp, 'proj-alpha'),
            })
            self.assertEqual(st, 429, denied_task)
            self.assertEqual(denied_task['code'], 'spend_cap_exceeded')
            self.assertEqual(denied_task['scope'], 'project')
            self.assertEqual(denied_task['scope_id'], 'alpha')

            # 5d. Per-project isolation: beta is NOT blocked when only alpha is hard-capped
            fake_beta_session = mock.MagicMock()
            fake_beta_session.id = 'hv-beta-1'
            fake_beta_session.status.return_value = 'idle'
            fake_beta_session.summary.return_value = {
                'id': 'hv-beta-1',
                'project_id': 'beta',
                'workdir': os.path.join(self.tmp, 'proj-beta'),
                'assistant': 'claude',
                'status': 'idle',
            }
            with mock.patch.object(srv.HypervisorSession, 'get', return_value=fake_beta_session):
                st, beta_ok = self._req('POST', '/api/hypervisor/threads/hv-beta-1/messages',
                                        {'message': 'Beta turn should pass'})
                self.assertEqual(st, 200, beta_ok)
                self.assertTrue(beta_ok['ok'])
                self.assertNotIn('spend_cap_warning', beta_ok)
                self.assertEqual(fake_beta_session.send.call_count, 1)

            # 5e. Resume parked Build in hard-capped project alpha blocked with 429
            alpha_task_dir = os.path.join(self.tasks_dir, 'task-alpha-1')
            os.makedirs(alpha_task_dir, exist_ok=True)
            with open(os.path.join(alpha_task_dir, 'task.json'), 'w', encoding='utf-8') as f:
                json.dump({
                    'task_id': 'task-alpha-1',
                    'status': 'parked',
                    'session_id': 'sess-alpha-1',
                    'workdir': os.path.join(self.tmp, 'proj-alpha'),
                    'project_id': 'alpha',
                    'assistant': 'claude',
                    'prompt': 'Old build',
                }, f)
            with mock.patch.object(srv.ClaudeTaskManager, '_claude_supports_resume', return_value=True), \
                    mock.patch.object(srv.ClaudeTaskManager, 'resume_session_id', return_value='sess-alpha-1'):
                st, denied_resume = self._req('POST', '/api/claude/tasks/task-alpha-1/resume', {
                    'prompt': 'Continue build',
                })
            self.assertEqual(st, 429, denied_resume)
            self.assertEqual(denied_resume['code'], 'spend_cap_exceeded')

            # 5f. READONLY_MODE blocks PUT /api/spend/caps with 403
            with mock.patch.object(srv, 'READONLY_MODE', True):
                st, ro_err = self._req('PUT', '/api/spend/caps', {
                    'workspace': {'soft_usd': 10, 'hard_usd': 20, 'window_days': 30},
                })
                self.assertEqual(st, 403, ro_err)

            # 5g. Receipts endpoint records both warn and deny decisions
            st, rec_body = self._req('GET', '/api/spend/caps/receipts?limit=10')
            self.assertEqual(st, 200)
            outcomes = [r['outcome'] for r in rec_body['receipts']]
            self.assertIn('deny', outcomes)
            self.assertIn('warn', outcomes)


if __name__ == '__main__':
    unittest.main()
