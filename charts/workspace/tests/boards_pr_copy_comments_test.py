"""Tests for #1070:
- PR-delivery preamble tells agents not to write "not pushed" / "not merged".
- Approve & Merge PR appends an authoritative `Merged in #<n>` link to posted
  issue comments (and `PR: #<n>` when approving without merging).
- Re-publishing to an existing open PR (e.g. after Send back) updates the PR
  title, summary, and verification block while preserving any human-edited text
  outside the Factory markers (or hand-written descriptions without markers).

Run: python3 -m unittest tests.boards_pr_copy_comments_test
"""

import copy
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
except ImportError:  # pragma: no cover
    import types
    _shim = types.ModuleType('fcntl')
    _shim.flock = lambda *a, **k: None
    _shim.lockf = lambda *a, **k: None
    _shim.LOCK_EX = _shim.LOCK_UN = _shim.LOCK_SH = _shim.LOCK_NB = 0
    sys.modules['fcntl'] = _shim

import publish_github  # noqa: E402
import server  # noqa: E402
from boards import engine, factory, factory_ops, review  # noqa: E402
from tests import board_fixtures as fx  # noqa: E402


class PrCopyAndMergeTests(unittest.TestCase):
    def test_pr_delivery_preamble_forbids_stale_push_status(self):
        self.assertIn('not pushed', factory.PR_DELIVERY_PREAMBLE.lower())
        self.assertIn('pull request', factory.PR_DELIVERY_PREAMBLE.lower())

    def test_build_pr_copy_wraps_body_in_factory_markers_and_honors_commit_subject(self):
        row = {
            'id': '5003',
            'key': '3',
            'title': 'Add a power(a, b) function',
            'url': 'https://github.com/acme/calc/issues/3',
            'reason': 'Renamed power to raise_to and updated tests.',
        }
        ver = {
            'state': 'passed',
            'attempt': 2,
            'results': [{'name': 'pytest', 'kind': 'test', 'status': 'passed'}],
        }
        title, body = factory.build_pr_copy(
            row, board_cfg={'template_id': 'github'}, verification=ver,
            commit_subject='Rename power to raise_to',
        )
        self.assertEqual(title, '[3] Rename power to raise_to')
        self.assertTrue(body.startswith(factory.FACTORY_BODY_START))
        self.assertTrue(body.endswith(factory.FACTORY_BODY_END))
        self.assertIn('Renamed power to raise_to', body)
        self.assertIn('attempt 2', body)
        self.assertIn('Refs #3', body)

    def test_publish_updates_existing_pr_title_summary_and_checks_after_send_back(self):
        gh = publish_github.GitHub()
        dest = {
            'head_repo': 'me/calc', 'head_repo_id': 1, 'head_branch': 'kc/issue-3',
            'base_repo': 'me/calc', 'base_branch': 'main', 'base_repo_id': 1,
        }
        old_body = (
            f'{factory.FACTORY_BODY_START}\n'
            '## Summary\nAdded power(a, b).\n'
            '## Factory Verification\n- State: `passed` (attempt 1)\n'
            f'{factory.FACTORY_BODY_END}'
        )
        existing_row = {
            'number': 12,
            'html_url': 'https://github.com/me/calc/pull/12',
            'state': 'open',
            'draft': False,
            'title': '[3] Add a power(a, b) function',
            'body': old_body,
            'head': {'sha': 'newsha2', 'repo': {'id': 1}, 'ref': 'kc/issue-3'},
            'base': {'ref': 'main', 'repo': {'id': 1}},
        }
        new_body = (
            f'{factory.FACTORY_BODY_START}\n'
            '## Summary\nRenamed power to raise_to.\n'
            '## Factory Verification\n- State: `passed` (attempt 2)\n'
            f'{factory.FACTORY_BODY_END}'
        )
        patches = []

        def fake_request(path, body=None, method=None):
            if method == 'PATCH':
                patches.append((path, body))
                return {**existing_row, **body}
            if '/pulls?' in path:
                return [existing_row]
            return existing_row

        with mock.patch.object(gh, 'request', side_effect=fake_request):
            pr = gh.publish(dest, {
                'title': '[3] Rename power to raise_to',
                'body': new_body,
                'draft': False,
                'commit_sha': 'newsha2',
            })

        self.assertEqual(pr['number'], 12)
        self.assertEqual(len(patches), 1)
        self.assertEqual(patches[0][0], 'repos/me/calc/pulls/12')
        self.assertEqual(patches[0][1]['title'], '[3] Rename power to raise_to')
        self.assertIn('Renamed power to raise_to', patches[0][1]['body'])
        self.assertIn('attempt 2', patches[0][1]['body'])
        self.assertNotIn('Added power(a, b)', patches[0][1]['body'])

    def test_human_edited_pr_description_is_not_overwritten(self):
        gh = publish_github.GitHub()
        dest = {
            'head_repo': 'me/calc', 'head_repo_id': 1, 'head_branch': 'kc/issue-3',
            'base_repo': 'me/calc', 'base_branch': 'main', 'base_repo_id': 1,
        }
        # Case 1: Human added notes above and below the Factory markers.
        body_with_notes = (
            'Human review note: verify float exponents.\n\n'
            f'{factory.FACTORY_BODY_START}\nOld summary\n{factory.FACTORY_BODY_END}\n\n'
            'Deploy checklist: run smoke tests.'
        )
        new_factory = f'{factory.FACTORY_BODY_START}\nNew summary for raise_to\n{factory.FACTORY_BODY_END}'
        merged = publish_github.merge_pr_body(body_with_notes, new_factory)
        self.assertIn('Human review note: verify float exponents.', merged)
        self.assertIn('Deploy checklist: run smoke tests.', merged)
        self.assertIn('New summary for raise_to', merged)
        self.assertNotIn('Old summary', merged)

        # Case 2: Human replaced the description completely (no markers left).
        handwritten = 'Custom human-authored PR description.\nDo not overwrite me.'
        existing_row = {
            'number': 12,
            'html_url': 'https://github.com/me/calc/pull/12',
            'state': 'open',
            'draft': False,
            'title': '[3] Rename power to raise_to',
            'body': handwritten,
            'head': {'sha': 'newsha2', 'repo': {'id': 1}, 'ref': 'kc/issue-3'},
            'base': {'ref': 'main', 'repo': {'id': 1}},
        }
        patches = []

        def fake_request(path, body=None, method=None):
            if method == 'PATCH':
                patches.append(body)
                return {**existing_row, **body}
            if '/pulls?' in path:
                return [existing_row]
            return existing_row

        with mock.patch.object(gh, 'request', side_effect=fake_request):
            gh.publish(dest, {
                'title': '[3] Rename power to raise_to',
                'body': new_factory,
                'draft': False,
                'commit_sha': 'newsha2',
            })
        self.assertEqual(len(patches), 1)
        self.assertTrue(patches[0]['body'].startswith(handwritten))
        self.assertIn('New summary for raise_to', patches[0]['body'])


class ApproveMergeCommentAnnotationTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='kctest-approve-1070-')
        self._p_dir = mock.patch.object(
            server.BoardsManager, 'boards_dir',
            classmethod(lambda cls: self.tmpdir),
        )
        self._p_dir.start()

    def tearDown(self):
        self._p_dir.stop()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_approve_and_merge_pr_appends_merged_pr_link_to_posted_comment(self):
        cfg = copy.deepcopy(fx.GITHUB)
        cfg['id'] = 'gh-1070'
        item = {
            'id': '5003', 'key': '3', 'title': 'Add raise_to', 'body': 'details',
            'status': {'normalized': 'OPEN', 'raw': 'open'},
            'ref': {'owner': 'acme', 'repo': 'calc', 'number': 3},
            'url': 'https://github.com/acme/calc/issues/3',
        }
        chash = engine.content_hash(item)
        book = server.BoardReviewManager._book(cfg['id'])
        rec = review.new_record(cfg['id'], item, content_hash=chash, run_id='run-1', task_id='t-1')
        rec['actions'] = [{
            'id': 'act-1', 'action': 'comment',
            'params': {'body': 'Implemented raise_to(a, b) with unit tests.'},
            'state': 'pending',
        }]
        rec['pr'] = factory.normalize_pr_info({
            'number': 42,
            'url': 'https://github.com/acme/calc/pull/42',
            'repo': 'acme/calc',
            'state': 'open',
            'head_sha': 'sha42',
        })
        book.put(rec)

        posted_bodies = []

        def fake_run_action(_cfg, _item, action, params, limiter=None):
            if action == 'comment':
                posted_bodies.append(params['body'])
            return {'ok': True}, None

        fake_pub = mock.Mock()
        fake_pub.github.merge_pr.return_value = {'merged': True, 'sha': 'mergesha42'}

        with mock.patch.object(server.BoardsManager, 'fetch', return_value=({'items': [item], 'complete': True}, None)), \
             mock.patch.object(server.BoardsManager, 'run_action', side_effect=fake_run_action), \
             mock.patch.object(server.BoardsManager, 'limiter_for', return_value=None), \
             mock.patch.object(server, 'build_publisher', return_value=fake_pub):
            res, err = factory_ops.approve_staged(
                server, cfg, '5003',
                content_hash=chash, approval_id='approval-1070-1',
                merge_pr=True, pr_head_sha='sha42',
            )

        self.assertIsNone(err)
        self.assertTrue(res['result']['ok'])
        self.assertEqual(len(posted_bodies), 1)
        self.assertIn('Merged in #42 (https://github.com/acme/calc/pull/42)', posted_bodies[0])
        self.assertNotIn('not pushed', posted_bodies[0].lower())


if __name__ == '__main__':
    unittest.main()
