"""Tests for auto-closing the source issue on Approve & Merge PR (#1083).

Covers:
1. Approve & Merge on a GitHub board closes the issue with
   `state='closed', state_reason='completed'`, strictly AFTER the merge.
2. A failed merge leaves the source issue open (never calls `set_status`).
3. Approving an item that has no PR (or without `merge_pr=True`) does not close it.
4. A board whose connector has no `set_status` action still merges cleanly,
   and the result/outcome reports that the source issue was not closed.
5. A replayed approval (`approval_id` replay) does not close the issue twice.
6. If merge succeeds and `set_status` fails, the record becomes `partial` with
   `pr.merged=True` preserved and the close error surfaced.
7. Board `review.close_on_merge`, `review.close_params` (Jira / Zendesk), and
   per-run `close_on_merge` override validation & behavior.

Run:  python3 -m unittest tests.boards_close_on_merge_test -v   (from charts/workspace/)
"""

import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

try:
    import fcntl  # noqa: F401
except ImportError:  # pragma: no cover - platform shim
    import types
    _shim = types.ModuleType('fcntl')
    _shim.flock = lambda *a, **k: None
    _shim.lockf = lambda *a, **k: None
    _shim.LOCK_EX = _shim.LOCK_UN = _shim.LOCK_SH = _shim.LOCK_NB = 0
    _shim._kube_coder_shim = True
    sys.modules['fcntl'] = _shim

import safe_http  # noqa: E402
import server  # noqa: E402
from boards import factory, outcome, schema, templates  # noqa: E402
from tests import board_fixtures as fx  # noqa: E402

BM = server.BoardsManager
BCM = server.BoardCredentialsManager
RM = server.BoardRunsManager
BRM = server.BoardReviewManager
CTM = server.ClaudeTaskManager


def J(obj, status=200, headers=None):
    return (status, headers or {}, json.dumps(obj).encode('utf-8'))


def _gh_issue_raw(number=17, item_id=5001):
    return {
        'id': item_id,
        'number': number,
        'title': f'Fix bug #{number}',
        'body': 'Details',
        'state': 'open',
        'state_reason': None,
        'labels': [{'id': 1, 'name': 'factory'}],
        'assignee': None,
        'user': {'id': 9, 'login': 'imran'},
        'repository_url': 'https://github.com/acme/calc',
        'html_url': f'https://github.com/acme/calc/issues/{number}',
        'created_at': '2026-12-01T00:00:00Z',
        'updated_at': '2026-12-01T00:00:00Z',
    }


def _gh_normalized_item(number=17, item_id='5001'):
    return {
        'id': str(item_id),
        'key': str(number),
        'ref': {'owner': 'acme', 'repo': 'calc', 'number': number},
        'title': f'Fix bug #{number}',
        'body': 'Details',
        'status': {'normalized': 'OPEN', 'raw': 'open'},
        'tags': ['factory'],
        'url': f'https://github.com/acme/calc/issues/{number}',
        'updated_at': '2026-12-01T00:00:00Z',
    }


class CloseOnMergePureTests(unittest.TestCase):
    def test_schema_validates_review_close_fields(self):
        gh = copy.deepcopy(templates.GITHUB_ISSUES)
        gh['id'] = 'gh-review-valid'
        gh['review'] = {
            'close_on_merge': True,
            'close_params': {'state': 'closed', 'state_reason': 'completed'},
        }
        _, errs = schema.validate_connector(gh)
        self.assertEqual(errs, [])

        bad_bool = copy.deepcopy(gh)
        bad_bool['review'] = {'close_on_merge': 'yes'}
        _, errs = schema.validate_connector(bad_bool)
        self.assertTrue(any('close_on_merge' in e for e in errs))

        bad_empty = copy.deepcopy(gh)
        bad_empty['review'] = {'close_params': {}}
        _, errs = schema.validate_connector(bad_empty)
        self.assertTrue(any('close_params' in e for e in errs))

        bad_key = copy.deepcopy(gh)
        bad_key['review'] = {'close_params': {'unknown_param': 'done'}}
        _, errs = schema.validate_connector(bad_key)
        self.assertTrue(any('unknown_param' in e for e in errs))

        no_set_status = copy.deepcopy(gh)
        del no_set_status['actions']['set_status']
        no_set_status['review'] = {'close_params': {'state': 'closed'}}
        _, errs = schema.validate_connector(no_set_status)
        self.assertTrue(any('set_status' in e for e in errs))

    def test_validate_factory_config_close_on_merge(self):
        cfg, errs = factory.validate_factory_config(
            {'deliver': 'pr', 'close_on_merge': False},
            has_workdir=True, isolate=True)
        self.assertEqual(errs, [])
        self.assertIs(cfg['close_on_merge'], False)

        _, errs = factory.validate_factory_config(
            {'deliver': 'pr', 'close_on_merge': 'no'},
            has_workdir=True, isolate=True)
        self.assertTrue(any('close_on_merge' in e for e in errs))

    def test_resolve_close_on_merge_vendors_and_precedence(self):
        gh = copy.deepcopy(templates.GITHUB_ISSUES)
        ok, params, reason, _ = factory.resolve_close_on_merge(gh)
        self.assertTrue(ok)
        self.assertEqual(params, {'state': 'closed', 'state_reason': 'completed'})
        self.assertEqual(reason, '')

        # Board opt-out
        gh_off = copy.deepcopy(gh)
        gh_off['review'] = {'close_on_merge': False}
        ok, _, reason, _ = factory.resolve_close_on_merge(gh_off)
        self.assertFalse(ok)
        self.assertEqual(reason, 'disabled')

        # Run explicit True overrides board False
        ok, params, _, _ = factory.resolve_close_on_merge(
            gh_off, run_cfg={'close_on_merge': True})
        self.assertTrue(ok)
        self.assertEqual(params, {'state': 'closed', 'state_reason': 'completed'})

        # Run explicit False overrides default True
        ok, _, reason, _ = factory.resolve_close_on_merge(
            gh, run_cfg={'close_on_merge': False})
        self.assertFalse(ok)
        self.assertEqual(reason, 'disabled')

        # Already-staged set_status skips duplicate call
        ok, _, reason, _ = factory.resolve_close_on_merge(
            gh, staged_actions=[{'action': 'set_status', 'ok': True}])
        self.assertFalse(ok)
        self.assertEqual(reason, 'already_staged')

        # Zendesk defaults to solved
        zd = copy.deepcopy(templates.ZENDESK)
        ok, params, _, _ = factory.resolve_close_on_merge(zd)
        self.assertTrue(ok)
        self.assertEqual(params, {'status': 'solved'})

        # Jira requires explicit review.close_params
        jira = copy.deepcopy(templates.JIRA_CLOUD)
        ok, _, reason, msg = factory.resolve_close_on_merge(jira)
        self.assertFalse(ok)
        self.assertEqual(reason, 'unconfigured')
        self.assertIn('close_params', msg)

        jira['review'] = {'close_params': {'status': 'Done'}}
        ok, params, _, _ = factory.resolve_close_on_merge(jira)
        self.assertTrue(ok)
        self.assertEqual(params, {'status': 'Done'})


class CloseOnMergeBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='kc-close-merge-'))
        self._saved_home, BM.HOME_ROOT = BM.HOME_ROOT, self.tmp
        self._saved_cred, BCM.HOME_ROOT = BCM.HOME_ROOT, self.tmp
        self._saved_tasks, CTM.TASKS_DIR = CTM.TASKS_DIR, os.path.join(self.tmp, 'tasks')
        self._tok = fx.workspace_token_patch()
        self._tok.start()
        self.addCleanup(self._tok.stop)
        # Saving a board resolves its base_url (api.github.com, a Jira host):
        # keep that lookup off the network (#1147).
        dns = fx.public_dns_patch()
        dns.start()
        self.addCleanup(dns.stop)
        BCM.set('GH_TOK', 'tok-123', fmt='token')

    def tearDown(self):
        BM.HOME_ROOT = self._saved_home
        BCM.HOME_ROOT = self._saved_cred
        CTM.TASKS_DIR = self._saved_tasks
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_gh_board(self, board_id='gh-board', *, include_set_status=True, review=None):
        cfg, err = templates.fill(
            'github-issues', {'OWNER': 'acme', 'REPO': 'calc'},
            board_id=board_id, display_name='acme/calc')
        self.assertIsNone(err)
        cfg['credential_ref'] = '@board-creds/GH_TOK'
        if not include_set_status:
            del cfg['actions']['set_status']
        if review is not None:
            cfg['review'] = review
        saved, errs = BM.create_or_update(cfg)
        self.assertIsNone(errs, errs)
        return saved

    def _stage_with_pr(self, cfg, item, *, pr_number=42, head_sha='sha-42',
                       with_pr=True, run_id=''):
        BRM.stage(cfg, item, 'comment', {'body': 'Fixed!'},
                  run_id=run_id, task_id='task-1', preview='Fixed!')
        BRM.report(cfg, item, 'needs_review', reason='Ready',
                   run_id=run_id, task_id='task-1')
        if with_pr:
            server.boards.factory_ops.attach_pr(
                server, cfg['id'], item['id'],
                {
                    'number': pr_number,
                    'url': f'https://github.com/acme/calc/pull/{pr_number}',
                    'repo': 'acme/calc',
                    'state': 'open',
                    'draft': False,
                    'head_sha': head_sha,
                    'merged': False,
                },
                run_id=run_id,
            )
        return BRM.get(cfg['id'], item['id'])

    def test_1_github_approve_and_merge_closes_issue_after_merge(self):
        cfg = self._make_gh_board('gh-close-ok')
        item = _gh_normalized_item(17, '5001')
        rec = self._stage_with_pr(cfg, item)

        call_order = []
        fake_pub = mock.MagicMock()

        def _fake_merge(repo, number, head_sha=None, method='squash'):
            call_order.append(('merge_pr', repo, number, head_sha, method))
            return {'merged': True, 'sha': 'merge-sha-1', 'message': 'Merged'}

        def _fake_run_action(c, it, action_name, params, limiter=None):
            call_order.append(('run_action', action_name, dict(params)))
            return {'ok': True, 'action': action_name}, None

        fake_pub.github.merge_pr.side_effect = _fake_merge

        with mock.patch.object(safe_http, 'fetch', return_value=J([_gh_issue_raw(17, 5001)])), \
                mock.patch.object(BM, 'run_action', side_effect=_fake_run_action), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            res, err = BRM.approve(
                cfg, '5001', content_hash=rec['content_hash'],
                approval_id='appr-gh-close-1', merge_pr=True,
                pr_head_sha='sha-42', merge_method='squash')

        self.assertIsNone(err)
        self.assertFalse(res['replayed'])
        self.assertTrue(res['result']['ok'])
        self.assertTrue(res['result']['pr_merge']['merged'])
        self.assertTrue(res['result']['item_close']['attempted'])
        self.assertTrue(res['result']['item_close']['closed'])

        # Strict ordering: merge_pr -> staged comment -> set_status(closed, completed)
        self.assertEqual([c[0] for c in call_order], ['merge_pr', 'run_action', 'run_action'])
        self.assertEqual(call_order[1][1], 'comment')
        self.assertEqual(call_order[2], (
            'run_action', 'set_status',
            {'state': 'closed', 'state_reason': 'completed'},
        ))

        after = BRM.get(cfg['id'], '5001')
        self.assertEqual(after['state'], 'approved')
        self.assertIn('PR #42 merged and 17 closed', outcome.result_line({}, after))

    def test_2_failed_merge_leaves_issue_open(self):
        cfg = self._make_gh_board('gh-merge-fail')
        item = _gh_normalized_item(18, '5002')
        rec = self._stage_with_pr(cfg, item)

        fake_pub = mock.MagicMock()
        fake_pub.github.merge_pr.side_effect = RuntimeError('merge conflict')

        with mock.patch.object(safe_http, 'fetch', return_value=J([_gh_issue_raw(18, 5002)])), \
                mock.patch.object(BM, 'run_action') as run_act, \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            res, err = BRM.approve(
                cfg, '5002', content_hash=rec['content_hash'],
                approval_id='appr-merge-fail-1', merge_pr=True,
                pr_head_sha='sha-42')

        self.assertIsNone(err)
        self.assertFalse(res['result']['ok'])
        self.assertEqual(res['result']['status'], 'partial')
        self.assertNotIn('item_close', res['result'])
        run_act.assert_not_called()

    def test_3_approving_item_without_pr_does_not_close_it(self):
        cfg = self._make_gh_board('gh-no-pr')
        item = _gh_normalized_item(19, '5003')
        rec = self._stage_with_pr(cfg, item, with_pr=False)

        called_actions = []

        def _fake_run_action(c, it, action_name, params, limiter=None):
            called_actions.append(action_name)
            return {'ok': True}, None

        with mock.patch.object(safe_http, 'fetch', return_value=J([_gh_issue_raw(19, 5003)])), \
                mock.patch.object(BM, 'run_action', side_effect=_fake_run_action):
            res, err = BRM.approve(
                cfg, '5003', content_hash=rec['content_hash'],
                approval_id='appr-no-pr-1', merge_pr=False)

        self.assertIsNone(err)
        self.assertTrue(res['result']['ok'])
        self.assertEqual(called_actions, ['comment'])
        self.assertNotIn('item_close', res['result'])

    def test_4_connector_without_set_status_still_merges_and_reports_not_closed(self):
        cfg = self._make_gh_board('gh-no-set-status', include_set_status=False)
        item = _gh_normalized_item(20, '5004')
        rec = self._stage_with_pr(cfg, item)

        fake_pub = mock.MagicMock()
        fake_pub.github.merge_pr.return_value = {
            'merged': True, 'sha': 'merge-sha-4', 'message': 'Merged',
        }
        called_actions = []

        def _fake_run_action(c, it, action_name, params, limiter=None):
            called_actions.append(action_name)
            return {'ok': True}, None

        with mock.patch.object(safe_http, 'fetch', return_value=J([_gh_issue_raw(20, 5004)])), \
                mock.patch.object(BM, 'run_action', side_effect=_fake_run_action), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            res, err = BRM.approve(
                cfg, '5004', content_hash=rec['content_hash'],
                approval_id='appr-no-set-status-1', merge_pr=True,
                pr_head_sha='sha-42')

        self.assertIsNone(err)
        self.assertTrue(res['result']['ok'])
        self.assertTrue(res['result']['pr_merge']['merged'])
        self.assertEqual(called_actions, ['comment'])
        ic = res['result']['item_close']
        self.assertFalse(ic['attempted'])
        self.assertFalse(ic['closed'])
        self.assertEqual(ic['skipped_reason'], 'no_set_status')
        self.assertIn('not closed', ic['message'].lower())

        after = BRM.get(cfg['id'], '5004')
        self.assertEqual(after['state'], 'approved')
        self.assertIn('not closed', outcome.result_line({}, after).lower())

    def test_5_replayed_approval_does_not_close_issue_twice(self):
        cfg = self._make_gh_board('gh-replay')
        item = _gh_normalized_item(21, '5005')
        rec = self._stage_with_pr(cfg, item)

        fake_pub = mock.MagicMock()
        fake_pub.github.merge_pr.return_value = {
            'merged': True, 'sha': 'merge-sha-5', 'message': 'Merged',
        }
        set_status_calls = []

        def _fake_run_action(c, it, action_name, params, limiter=None):
            if action_name == 'set_status':
                set_status_calls.append(dict(params))
            return {'ok': True}, None

        with mock.patch.object(safe_http, 'fetch', return_value=J([_gh_issue_raw(21, 5005)])), \
                mock.patch.object(BM, 'run_action', side_effect=_fake_run_action), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            first, err1 = BRM.approve(
                cfg, '5005', content_hash=rec['content_hash'],
                approval_id='appr-replay-1', merge_pr=True,
                pr_head_sha='sha-42')
            second, err2 = BRM.approve(
                cfg, '5005', content_hash=rec['content_hash'],
                approval_id='appr-replay-1', merge_pr=True,
                pr_head_sha='sha-42')

        self.assertIsNone(err1)
        self.assertIsNone(err2)
        self.assertFalse(first['replayed'])
        self.assertTrue(second['replayed'])
        self.assertEqual(len(set_status_calls), 1)
        self.assertEqual(fake_pub.github.merge_pr.call_count, 1)
        self.assertTrue(second['result']['item_close']['closed'])

    def test_close_failure_marks_partial_and_preserves_pr_merged(self):
        cfg = self._make_gh_board('gh-close-fail')
        item = _gh_normalized_item(22, '5006')
        rec = self._stage_with_pr(cfg, item)

        fake_pub = mock.MagicMock()
        fake_pub.github.merge_pr.return_value = {
            'merged': True, 'sha': 'merge-sha-6', 'message': 'Merged',
        }

        def _fake_run_action(c, it, action_name, params, limiter=None):
            if action_name == 'set_status':
                return None, 'HTTP 403: insufficient scope'
            return {'ok': True}, None

        with mock.patch.object(safe_http, 'fetch', return_value=J([_gh_issue_raw(22, 5006)])), \
                mock.patch.object(BM, 'run_action', side_effect=_fake_run_action), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            res, err = BRM.approve(
                cfg, '5006', content_hash=rec['content_hash'],
                approval_id='appr-close-fail-1', merge_pr=True,
                pr_head_sha='sha-42')

        self.assertIsNone(err)
        self.assertFalse(res['result']['ok'])
        self.assertEqual(res['result']['status'], 'partial')
        self.assertTrue(res['result']['pr_merge']['merged'])
        self.assertTrue(res['result']['item_close']['attempted'])
        self.assertFalse(res['result']['item_close']['closed'])
        self.assertIn('403', res['result']['item_close']['error'])

        after = BRM.get(cfg['id'], '5006')
        self.assertEqual(after['state'], 'partial')
        self.assertTrue(after['pr']['merged'])

    def test_board_review_close_on_merge_false_opts_out(self):
        cfg = self._make_gh_board('gh-opt-out', review={'close_on_merge': False})
        item = _gh_normalized_item(23, '5007')
        rec = self._stage_with_pr(cfg, item)

        fake_pub = mock.MagicMock()
        fake_pub.github.merge_pr.return_value = {
            'merged': True, 'sha': 'merge-sha-7', 'message': 'Merged',
        }
        called_actions = []

        def _fake_run_action(c, it, action_name, params, limiter=None):
            called_actions.append(action_name)
            return {'ok': True}, None

        with mock.patch.object(safe_http, 'fetch', return_value=J([_gh_issue_raw(23, 5007)])), \
                mock.patch.object(BM, 'run_action', side_effect=_fake_run_action), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            res, err = BRM.approve(
                cfg, '5007', content_hash=rec['content_hash'],
                approval_id='appr-opt-out-1', merge_pr=True,
                pr_head_sha='sha-42')

        self.assertIsNone(err)
        self.assertTrue(res['result']['ok'])
        self.assertEqual(called_actions, ['comment'])
        self.assertEqual(res['result']['item_close']['skipped_reason'], 'disabled')

    def test_jira_uses_configured_review_close_params(self):
        BCM.set('JIRA_TOK', 'jira-tok', fmt='token')
        jira_cfg = copy.deepcopy(templates.JIRA_CLOUD)
        jira_cfg['id'] = 'jira-close'
        jira_cfg['credential_ref'] = '@board-creds/JIRA_TOK'
        jira_cfg['review'] = {'close_params': {'status': 'Done'}}
        saved, errs = BM.create_or_update(jira_cfg)
        self.assertIsNone(errs, errs)

        raw_issue = {
            'id': '9001', 'key': 'ENG-1',
            'fields': {
                'summary': 'Fix Jira ticket', 'description': 'body',
                'status': {'name': 'Open'}, 'priority': {'name': 'High'},
                'labels': ['factory'], 'updated': '2026-12-01T00:00:00Z',
            },
        }
        with mock.patch.object(safe_http, 'fetch',
                               return_value=J({'issues': [raw_issue], 'isLast': True})):
            listing, fetch_err = BM.fetch(saved)
        self.assertIsNone(fetch_err)
        item = listing['items'][0]
        rec = self._stage_with_pr(saved, item)

        fake_pub = mock.MagicMock()
        fake_pub.github.merge_pr.return_value = {
            'merged': True, 'sha': 'merge-sha-j', 'message': 'Merged',
        }
        calls = []

        def _fake_run_action(c, it, action_name, params, limiter=None):
            calls.append((action_name, dict(params)))
            return {'ok': True}, None

        with mock.patch.object(safe_http, 'fetch',
                               return_value=J({'issues': [raw_issue], 'isLast': True})), \
                mock.patch.object(BM, 'run_action', side_effect=_fake_run_action), \
                mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            res, err = BRM.approve(
                saved, '9001', content_hash=rec['content_hash'],
                approval_id='appr-jira-close-1', merge_pr=True,
                pr_head_sha='sha-42')

        self.assertIsNone(err)
        self.assertTrue(res['result']['ok'])
        self.assertTrue(res['result']['item_close']['closed'])
        self.assertIn(('set_status', {'status': 'Done'}), calls)


class MergedOnGitHubTests(unittest.TestCase):
    """A PR merged on GitHub directly, then approved on the review card. The
    clients keep sending `merge_pr` so close-on-merge runs; that has to work
    for records saved before `repo` (or `head_sha`) was stored beside the PR,
    which the clients address through the PR URL alone."""

    # The same fixtures as CloseOnMergeBehaviorTests, without its tests.
    setUp = CloseOnMergeBehaviorTests.setUp
    tearDown = CloseOnMergeBehaviorTests.tearDown
    _make_gh_board = CloseOnMergeBehaviorTests._make_gh_board

    def _stage(self, cfg, item, pr):
        BRM.stage(cfg, item, 'comment', {'body': 'Fixed!'},
                  task_id='task-1', preview='Fixed!')
        BRM.report(cfg, item, 'needs_review', reason='Ready', task_id='task-1')
        server.boards.factory_ops.attach_pr(server, cfg['id'], item['id'], pr)
        return BRM.get(cfg['id'], item['id'])

    def _approve(self, cfg, number, item_id, rec, *, gh_state, approval_id):
        """Approve with merge_pr the way the clients send it, against a real
        `GitHub.merge_pr` whose GitHub says `gh_state`. Returns
        `(res, err, actions, github)`."""
        from publish_github import GitHub
        github = GitHub()
        status = {'number': 42, 'url': 'https://github.com/acme/calc/pull/42',
                  'repo': 'acme/calc', 'state': gh_state, 'draft': False,
                  'merged': gh_state == 'merged', 'head_sha': 'sha-on-github',
                  'node_id': 'n', 'mergeable': None, 'mergeable_state': ''}
        github.pr_status = mock.Mock(return_value=status)
        # Any real write (the merge PUT) would go through request(): none may.
        github.request = mock.Mock(side_effect=AssertionError('no write expected'))
        pub = mock.MagicMock()
        pub.github = github
        actions = []

        def _fake_run_action(c, it, action_name, params, limiter=None):
            actions.append(action_name)
            return {'ok': True}, None

        with mock.patch.object(safe_http, 'fetch',
                               return_value=J([_gh_issue_raw(number, int(item_id))])), \
                mock.patch.object(BM, 'run_action', side_effect=_fake_run_action), \
                mock.patch.object(server, 'build_publisher', return_value=pub):
            res, err = BRM.approve(
                cfg, item_id, content_hash=rec['content_hash'],
                approval_id=approval_id, merge_pr=True,
                pr_head_sha=(rec.get('pr') or {}).get('head_sha') or '')
        return res, err, actions, github

    OLD = {'number': 42, 'url': 'https://github.com/acme/calc/pull/42',
           'state': 'open', 'draft': False, 'merged': False}

    def assert_closed_on_merge(self, res, err, actions, cfg, item_id):
        self.assertIsNone(err, getattr(err, 'detail', err))
        self.assertTrue(res['result']['ok'], res)
        self.assertTrue(res['result']['pr_merge']['merged'])
        self.assertEqual(actions, ['comment', 'set_status'])
        self.assertTrue(res['result']['item_close']['closed'])
        after = BRM.get(cfg['id'], item_id)
        self.assertEqual(after['state'], 'approved')
        self.assertTrue(after['pr']['merged'])

    def test_new_record_merged_on_github_closes_the_issue(self):
        cfg = self._make_gh_board('gh-merged-new')
        item = _gh_normalized_item(30, '5030')
        rec = self._stage(cfg, item, {**self.OLD, 'repo': 'acme/calc', 'head_sha': 'sha-42'})
        res, err, actions, _ = self._approve(cfg, 30, '5030', rec, gh_state='merged',
                                             approval_id='appr-merged-new-1')
        self.assert_closed_on_merge(res, err, actions, cfg, '5030')

    def test_old_record_without_repo_or_head_sha_merged_on_github_closes_the_issue(self):
        cfg = self._make_gh_board('gh-merged-old')
        item = _gh_normalized_item(31, '5031')
        rec = self._stage(cfg, item, dict(self.OLD))
        self.assertFalse(rec['pr'].get('repo'))
        res, err, actions, github = self._approve(cfg, 31, '5031', rec, gh_state='merged',
                                                  approval_id='appr-merged-old-1')
        self.assert_closed_on_merge(res, err, actions, cfg, '5031')
        # The repo came from the PR URL, and GitHub was asked.
        github.pr_status.assert_called_with('acme/calc', 42)

    def test_record_with_repo_but_no_head_sha_merged_on_github_closes_the_issue(self):
        cfg = self._make_gh_board('gh-merged-nosha')
        item = _gh_normalized_item(32, '5032')
        rec = self._stage(cfg, item, {**self.OLD, 'repo': 'acme/calc'})
        res, err, actions, _ = self._approve(cfg, 32, '5032', rec, gh_state='merged',
                                             approval_id='appr-merged-nosha-1')
        self.assert_closed_on_merge(res, err, actions, cfg, '5032')

    def test_old_record_whose_pr_is_still_open_is_refused_before_anything_is_written(self):
        # Without a repo and head SHA on record there is nothing to guard a
        # merge with, so an open PR is still refused, as before, and nothing
        # is posted or consumed.
        for n, item_id, pr, code in (
                (33, '5033', dict(self.OLD), 'no_pr'),
                (34, '5034', {**self.OLD, 'repo': 'acme/calc'}, 'stale')):
            cfg = self._make_gh_board(f'gh-open-old-{n}')
            item = _gh_normalized_item(n, item_id)
            rec = self._stage(cfg, item, pr)
            for gh_state in ('open', 'closed'):
                res, err, actions, _ = self._approve(
                    cfg, n, item_id, rec, gh_state=gh_state,
                    approval_id=f'appr-open-old-{n}-{gh_state}')
                self.assertIsNone(res)
                self.assertEqual(err.code, code, (pr, gh_state))
                self.assertEqual(actions, [])
                after = BRM.get(cfg['id'], item_id)
                self.assertEqual(after['state'], rec['state'])
                self.assertFalse(after.get('approval_id'))


if __name__ == '__main__':
    unittest.main()
