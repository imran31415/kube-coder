"""Tests for the pull request page's two writes (`pull_actions.py`).

Which runs are started again, and that a merge only goes through for the
commit the user was looking at.

Run with:
    cd charts/workspace && python3 -m unittest tests.pull_actions_test
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import pull_actions  # noqa: E402
from publish_git import PublishError  # noqa: E402

RUNS = 'https://github.com/acme/app/actions/runs/'


def check(state, url):
    return {'id': '1', 'name': 'job', 'state': state, 'url': url}


def pull(*checks):
    return {'repo': 'acme/app', 'number': 7, 'checks': {'items': list(checks)}}


class RerunTests(unittest.TestCase):

    def test_each_failed_run_is_started_again_once(self):
        github = mock.Mock()
        started = pull_actions.rerun_failed(github, pull(
            check('failed', RUNS + '100/job/1'), check('failed', RUNS + '100/job/2'),
            check('failed', RUNS + '200/job/3'), check('passed', RUNS + '300/job/4'),
            check('running', RUNS + '400/job/5')))
        self.assertEqual(started, {'started': 2, 'total': 2})
        self.assertEqual(github.request.call_args_list, [
            mock.call('repos/acme/app/actions/runs/100/rerun-failed-jobs', {}, method='POST'),
            mock.call('repos/acme/app/actions/runs/200/rerun-failed-jobs', {}, method='POST')])

    def test_a_check_from_an_outside_service_cannot_be_started_again(self):
        github = mock.Mock()
        for p in (pull(check('failed', 'https://ci.example.com/build/9')),
                  pull(check('failed', '')),
                  pull(check('failed', None)),      # a link that was not a web address
                  pull(check('failed', 'https://github.com/other/repo/actions/runs/100/job/1')),
                  pull(check('failed', 'https://evil.test/acme/app/actions/runs/100/job/1')),
                  pull(check('passed', RUNS + '100/job/1')),
                  pull()):
            with self.assertRaises(PublishError) as raised:
                pull_actions.rerun_failed(github, p)
            self.assertEqual(raised.exception.code, 'rerun_unavailable')
        github.request.assert_not_called()

    def test_one_refused_run_does_not_stop_the_others_and_is_counted(self):
        github = mock.Mock()
        github.request.side_effect = [None, PublishError('github_validation', 'x', 422), None]
        got = pull_actions.rerun_failed(github, pull(
            check('failed', RUNS + '100/job/1'), check('failed', RUNS + '200/job/2'),
            check('failed', RUNS + '300/job/3')))
        self.assertEqual(got, {'started': 2, 'total': 3})
        self.assertEqual(github.request.call_count, 3)

    def test_a_refusal_from_github_reaches_the_caller(self):
        github = mock.Mock()
        github.request.side_effect = PublishError('permission_denied', 'x', 403)
        with self.assertRaises(PublishError) as raised:
            pull_actions.rerun_failed(github, pull(check('failed', RUNS + '100/job/1')))
        self.assertEqual(raised.exception.code, 'permission_denied')


class MergeTests(unittest.TestCase):

    def test_it_merges_the_commit_the_user_was_looking_at(self):
        github = mock.Mock()
        github.merge_pr.return_value = {'merged': True, 'already_merged': False}
        pull_actions.merge(github, 'acme/app', 7, 'abc123', 'rebase')
        github.merge_pr.assert_called_once_with('acme/app', 7, head_sha='abc123', method='rebase',
                                                undraft=False)

    def test_a_draft_is_refused_and_never_marked_ready(self):
        # The real client, with GitHub faked: a draft is someone saying "not
        # yet". Merging from the list must not flip it to ready on the way.
        from publish_github import GitHub
        gh, calls = GitHub(), []

        def fake_request(path, body=None, method=None):
            calls.append((method or 'GET', path))
            if path == 'repos/acme/app/pulls/7':
                return {'number': 7, 'html_url': 'https://github.com/acme/app/pull/7',
                        'state': 'open', 'draft': True, 'merged': False,
                        'head': {'sha': 'abc123'}, 'node_id': 'PR_7'}
            raise AssertionError(f'unexpected request: {method} {path}')

        with mock.patch.object(gh, 'request', side_effect=fake_request):
            with self.assertRaises(PublishError) as raised:
                pull_actions.merge(gh, 'acme/app', 7, 'abc123', 'squash')
        self.assertEqual((raised.exception.code, raised.exception.status), ('draft', 409))
        self.assertEqual(calls, [('GET', 'repos/acme/app/pulls/7')])

    def test_an_unknown_method_or_a_missing_commit_never_reaches_github(self):
        github = mock.Mock()
        for head_sha, method in (('abc123', 'fast-forward'), ('', 'squash'),
                                 (None, 'squash'), (123, 'squash')):
            with self.assertRaises(PublishError) as raised:
                pull_actions.merge(github, 'acme/app', 7, head_sha, method)
            self.assertEqual(raised.exception.code, 'invalid')
        github.merge_pr.assert_not_called()

    def test_github_saying_not_merged_is_a_failure(self):
        github = mock.Mock()
        github.merge_pr.return_value = {'merged': False, 'message': 'Required check missing'}
        with self.assertRaises(PublishError) as raised:
            pull_actions.merge(github, 'acme/app', 7, 'abc123', 'squash')
        self.assertEqual(raised.exception.code, 'merge_conflict')

    def test_a_pull_request_that_moved_on_is_refused(self):
        github = mock.Mock()
        github.merge_pr.side_effect = PublishError('stale', 'head changed', 409)
        with self.assertRaises(PublishError) as raised:
            pull_actions.merge(github, 'acme/app', 7, 'abc123', 'squash')
        self.assertEqual(raised.exception.code, 'stale')


if __name__ == '__main__':
    unittest.main()
