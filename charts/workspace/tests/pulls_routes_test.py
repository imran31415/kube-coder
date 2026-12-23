"""Tests for the pull request routes (`handlers/pulls.py`).

The table, then the endpoint over a real server: who may call it, what a good
answer looks like, and that every failure reaches the caller as one short
line with a status the dashboard will not mistake for an expired session.

Run with:
    cd charts/workspace && python3 -m unittest tests.pulls_routes_test
"""

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import server  # noqa: E402,F401  (binds the handlers package)
from handlers import pulls  # noqa: E402
from publish_git import PublishError  # noqa: E402
from tests.http_harness import (  # noqa: E402
    DomainEndpointTests, DomainRouteTests, EndpointTestCase, args_for)

SIGNED_IN = {'X-Auth-Request-User': 'someone'}
PULL = '/api/pulls/octo/widgets/42'


class PullRouteTableTests(DomainRouteTests, unittest.TestCase):

    table = pulls.ROUTES
    foreign_paths = (
        ('GET', '/api/pulls'),
        ('GET', '/api/pulls/octo/widgets'),
        ('GET', '/api/pulls/octo/widgets/'),
        ('GET', '/api/pulls/octo/widgets/42/'),
        ('GET', '/api/pulls/octo/widgets/42/extra'),
        ('GET', '/api/pulls/octo/widgets/not-a-number'),
        ('GET', '/api/pulls/octo/widgets/-1'),
        ('GET', '/api/pulls/octo/wid gets/42'),
        ('GET', '/api/pulls/../widgets/42'),
        ('GET', '/api/pulls/octo/../42'),
        ('GET', '/api/pullsx/octo/widgets/42'),
    )
    oauth_samples = (('GET', PULL),)
    wrong_verb_samples = (('POST', PULL), ('DELETE', PULL))
    query_handlers = {'handle_pull_get'}

    def test_the_read_resolves_with_owner_name_and_number(self):
        self.assertEqual(self.resolve('GET', PULL), 'handle_pull_get')
        self.assertEqual(args_for(self.table, 'GET', PULL),
                         ('octo', 'widgets', '42'))

    def test_names_github_allows_are_accepted(self):
        for path in ('/api/pulls/my-org/my.repo_v2/1',
                     '/api/pulls/A1/.github/7'):
            self.assertEqual(self.resolve('GET', path), 'handle_pull_get', path)


class PullEndpointTests(DomainEndpointTests, EndpointTestCase):

    oauth_reachable = (('GET', PULL),)
    unmatched_shapes = (
        ('GET', '/api/pulls/octo/widgets'),
        ('GET', '/api/pulls/octo/widgets/42/extra'),
        ('POST', PULL),
    )

    def read(self, path=PULL, reader=None):
        """`(status, json)` for a signed-in GET, with the GitHub reader faked."""
        with mock.patch.object(pulls, 'reader', return_value=reader or mock.Mock()):
            status, body = self.get(path, headers=SIGNED_IN)
        return status, json.loads(body)

    def test_signed_out_is_401_and_never_reaches_github(self):
        reader = mock.Mock()
        with mock.patch.object(pulls, 'reader', return_value=reader):
            status, _ = self.get(PULL)
        self.assertEqual(status, 401)
        reader.get.assert_not_called()

    def test_a_good_read_passes_the_pull_request_through(self):
        reader = mock.Mock()
        reader.get.return_value = {'number': 42, 'label': 'ready', 'stale': False}
        status, body = self.read(reader=reader)
        self.assertEqual((status, body['label']), (200, 'ready'))
        reader.get.assert_called_once_with('octo/widgets', 42, fresh=False)

    def test_fresh_reaches_the_reader(self):
        reader = mock.Mock()
        reader.get.return_value = {}
        self.read(PULL + '?fresh=1', reader)
        reader.get.assert_called_once_with('octo/widgets', 42, fresh=True)

    def test_each_failure_is_one_short_line_with_a_safe_status(self):
        for code, status, line, action in (
                ('not_found', 404, 'This pull request no longer exists.', ''),
                ('auth_required', 502, 'GitHub is not connected.', 'connect'),
                ('permission_denied', 502,
                 'GitHub did not allow reading this pull request.', 'open'),
                ('rate_limited', 502, 'GitHub is busy. Trying again soon.', ''),
                ('github_unavailable', 502, 'Could not reach GitHub.', 'retry'),
                # A code this module has never heard of reads as an outage.
                ('remote_diverged', 502, 'Could not reach GitHub.', 'retry')):
            reader = mock.Mock()
            reader.get.side_effect = PublishError(code, 'internal wording', 403)
            got_status, body = self.read(reader=reader)
            self.assertEqual(got_status, status, code)
            self.assertEqual((body['error'], body['action']), (line, action), code)
            # The publisher's own wording never leaks to the pull request UI.
            self.assertNotIn('internal wording', json.dumps(body))

    def test_github_trouble_is_never_a_401(self):
        # The dashboard reads a 401 as "session expired" and redirects to
        # sign-in, which would throw the user out for a GitHub problem.
        reader = mock.Mock()
        reader.get.side_effect = PublishError('auth_required', 'x', 401)
        self.assertNotEqual(self.read(reader=reader)[0], 401)

    def test_pull_request_zero_is_refused_before_github_is_asked(self):
        reader = mock.Mock()
        status, body = self.read('/api/pulls/octo/widgets/0', reader)
        self.assertEqual((status, body['code']), (400, 'invalid'))
        reader.get.assert_not_called()


class ReaderWiringTests(unittest.TestCase):

    def test_the_reader_shares_the_publishers_github_login(self):
        publisher = mock.Mock()
        with mock.patch.object(pulls, '_READER', None), \
                mock.patch.object(server, 'build_publisher', return_value=publisher):
            first = pulls.reader()
            self.assertIs(first._github, publisher.github)
            self.assertIs(pulls.reader(), first)


if __name__ == '__main__':
    unittest.main()
