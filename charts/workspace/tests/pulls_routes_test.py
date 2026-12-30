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
        ('GET', '/api/pulls/'),
        ('GET', '/api/pulls/octo'),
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
        ('GET', PULL + '/checks'),
        ('GET', PULL + '/checks/99'),
        ('GET', PULL + '/checks/not-a-job/log'),
        ('GET', PULL + '/checks/99/log/more'),
        ('GET', PULL + '/files/a.py'),
        ('GET', PULL + '/comments/1'),
        ('GET', PULL + '/fix/preview'),
    )
    oauth_samples = (('GET', PULL), ('GET', '/api/pulls'), ('GET', PULL + '/checks/99/log'),
                     ('GET', PULL + '/files'), ('GET', PULL + '/comments'),
                     ('GET', PULL + '/fix'), ('POST', PULL + '/rerun'),
                     ('POST', PULL + '/merge'), ('POST', PULL + '/fix/build'))
    wrong_verb_samples = (('POST', PULL), ('DELETE', PULL), ('POST', '/api/pulls'),
                          ('POST', PULL + '/files'), ('POST', PULL + '/comments'),
                          ('POST', PULL + '/checks/99/log'), ('POST', PULL + '/fix'),
                          ('GET', PULL + '/rerun'), ('GET', PULL + '/merge'),
                          ('DELETE', PULL + '/merge'), ('GET', PULL + '/fix/build'))
    query_handlers = {'handle_pull_get', 'handle_pull_list', 'handle_pull_check_log',
                      'handle_pull_files', 'handle_pull_comments', 'handle_pull_fix'}

    def test_the_detail_reads_resolve_under_their_pull_request(self):
        self.assertEqual(self.resolve('GET', PULL + '/checks/99/log'), 'handle_pull_check_log')
        self.assertEqual(args_for(self.table, 'GET', PULL + '/checks/99/log'),
                         ('octo', 'widgets', '42', '99'))
        for tail, name in (('/files', 'handle_pull_files'), ('/comments', 'handle_pull_comments'),
                           ('/fix', 'handle_pull_fix')):
            self.assertEqual(self.resolve('GET', PULL + tail), name)
            self.assertEqual(args_for(self.table, 'GET', PULL + tail), ('octo', 'widgets', '42'))

    def test_the_list_resolves_ahead_of_the_single_read(self):
        self.assertEqual(self.resolve('GET', '/api/pulls'), 'handle_pull_list')
        self.assertEqual(args_for(self.table, 'GET', '/api/pulls')[1:], ())

    def test_the_read_resolves_with_owner_name_and_number(self):
        self.assertEqual(self.resolve('GET', PULL), 'handle_pull_get')
        self.assertEqual(args_for(self.table, 'GET', PULL),
                         ('octo', 'widgets', '42'))

    def test_names_github_allows_are_accepted(self):
        for path in ('/api/pulls/my-org/my.repo_v2/1',
                     '/api/pulls/A1/.github/7'):
            self.assertEqual(self.resolve('GET', path), 'handle_pull_get', path)


class PullEndpointTests(DomainEndpointTests, EndpointTestCase):

    oauth_reachable = (('GET', PULL), ('GET', '/api/pulls'), ('GET', PULL + '/files'),
                       ('GET', PULL + '/comments'), ('GET', PULL + '/checks/99/log'))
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


class PullDetailEndpointTests(EndpointTestCase):
    """The three reads inside one pull request, with the reader faked. Each is
    cached per pull request and kind, and does its read with `pull_detail`."""

    READS = (('/checks/99/log', 'log:99', 'fetch_check_log', '99'),
             ('/files', 'files', 'fetch_files', '42'),
             ('/comments', 'comments', 'fetch_conversation', '42'))

    def read(self, path, reader):
        with mock.patch.object(pulls, 'reader', return_value=reader):
            status, body = self.get(path, headers=SIGNED_IN)
        return status, json.loads(body)

    def test_each_read_is_cached_per_pull_request_and_does_its_own_fetch(self):
        for tail, kind, fetch_name, target in self.READS:
            reader = mock.Mock()
            reader.read.return_value = {'ok': kind}
            status, body = self.read(PULL + tail, reader)
            self.assertEqual((status, body), (200, {'ok': kind}), tail)
            (key, fetch, fresh), where = reader.read.call_args
            self.assertEqual((key, fresh), (('octo/widgets', 42, kind), False), tail)
            self.assertEqual(where, {'repo': 'octo/widgets', 'number': 42, 'kind': kind})
            with mock.patch.object(pulls.pull_detail, fetch_name, return_value={}) as real:
                fetch('the-github-client')
            real.assert_called_once_with('the-github-client', 'octo/widgets', target)

    def test_the_conversation_carries_plain_text_and_html(self):
        # The documented bearer-token shape of GET .../comments, through the
        # real route and the real `pull_detail.fetch_conversation`.
        github = mock.Mock()
        github.graphql.return_value = ({'repository': {'pullRequest': {
            'bodyHTML': '<p>Fixes <b>it</b></p>', 'bodyText': 'Fixes it',
            'comments': {'totalCount': 1, 'nodes': [
                {'author': {'login': 'ann'}, 'bodyHTML': '<p>ok</p>', 'bodyText': 'ok',
                 'createdAt': '2026-12-03T10:00:00Z', 'url': 'https://github.com/o/r/pull/1'}]},
            'reviews': {'totalCount': 0, 'nodes': []}}}}, [])
        reader = mock.Mock()
        reader.read.side_effect = lambda key, fetch, fresh, **where: fetch(github)
        status, body = self.read(PULL + '/comments', reader)
        self.assertEqual(status, 200)
        self.assertEqual((body['description'], body['description_html']),
                         ('Fixes it', '<p>Fixes <b>it</b></p>'))
        self.assertEqual([(c['author'], c['text'], c['html']) for c in body['comments']],
                         [('ann', 'ok', '<p>ok</p>')])

    def test_fresh_skips_the_cache(self):
        reader = mock.Mock()
        reader.read.return_value = {}
        self.read(PULL + '/files?fresh=1', reader)
        self.assertIs(reader.read.call_args.args[2], True)

    def test_signed_out_is_401_and_never_reaches_github(self):
        for tail, *_ in self.READS:
            reader = mock.Mock()
            with mock.patch.object(pulls, 'reader', return_value=reader):
                status, _ = self.get(PULL + tail)
            self.assertEqual(status, 401, tail)
            reader.read.assert_not_called()

    def test_a_check_without_a_log_is_one_short_line(self):
        for code, line in (('log_unavailable', 'No log for this check.'),
                           ('log_too_long', 'This log is too long to show here.')):
            reader = mock.Mock()
            reader.read.side_effect = PublishError(code, 'internal wording', 404)
            status, body = self.read(PULL + '/checks/99/log', reader)
            self.assertEqual((status, body), (404, {'error': line, 'code': code, 'action': 'open'}))

    def test_github_trouble_is_502_with_the_usual_line(self):
        reader = mock.Mock()
        reader.read.side_effect = PublishError('github_unavailable', 'x', 503)
        status, body = self.read(PULL + '/comments', reader)
        self.assertEqual((status, body['error'], body['action']),
                         (502, 'Could not reach GitHub.', 'retry'))

    def test_pull_request_zero_is_refused_before_github_is_asked(self):
        reader = mock.Mock()
        status, body = self.read('/api/pulls/octo/widgets/0/files', reader)
        self.assertEqual((status, body['code']), (400, 'invalid'))
        reader.read.assert_not_called()


class PullListEndpointTests(EndpointTestCase):
    """`GET /api/pulls` over a real server, with the stores it reads faked at
    the edge: the publisher's folder, the boards, the projects, the reader."""

    def listing(self, path='/api/pulls', projects=(), headers=SIGNED_IN):
        self.reader = mock.Mock()
        self.reader.pulls.return_value = {'pulls': [], 'more': 0}
        self.reader.open_pulls.return_value = {'pulls': [
            {'repo': 'acme/app', 'number': 5, 'label': 'ready', 'state': 'open',
             'updated_at': '2026-12-22T12:00:00Z'}], 'more': 0}
        publisher = mock.Mock(root='/nonexistent-publish-root')
        with mock.patch.object(pulls, 'reader', return_value=self.reader), \
                mock.patch.object(server, 'build_publisher', return_value=publisher), \
                mock.patch.object(server.BoardsManager, 'list_boards', return_value=[]), \
                mock.patch.object(server.ProjectsManager, 'list_projects',
                                  return_value=list(projects)):
            status, body = self.get(path, headers=headers)
        return status, json.loads(body)

    def test_signed_out_is_401_and_never_reaches_github(self):
        status, _ = self.listing(headers={})
        self.assertEqual(status, 401)
        self.reader.pulls.assert_not_called()
        self.reader.open_pulls.assert_not_called()

    def test_the_default_scope_is_ours_and_an_empty_workspace_is_an_empty_list(self):
        status, body = self.listing(projects=[{'repo': 'acme/app'}])
        self.assertEqual(status, 200)
        self.assertEqual(body, {'scope': 'ours', 'groups': [], 'total': 0, 'more': 0,
                                'more_by_repo': {}, 'repos': [], 'stale': False, 'error': None})
        self.reader.open_pulls.assert_not_called()

    def test_all_reads_the_open_pull_requests_of_the_project_repositories(self):
        status, body = self.listing('/api/pulls?scope=all&fresh=1',
                                    projects=[{'repo': 'acme/app'}, {'repo': ''}])
        self.assertEqual((status, body['scope'], body['total']), (200, 'all', 1))
        self.assertEqual(body['groups'][0]['title'], 'Ready')
        self.assertIsNone(body['groups'][0]['pulls'][0]['origin'])
        self.reader.open_pulls.assert_called_once_with('acme/app', True)

    def test_an_unknown_scope_is_refused(self):
        status, body = self.listing('/api/pulls?scope=everything')
        self.assertEqual((status, body['code']), (400, 'invalid'))


class PullFixEndpointTests(EndpointTestCase):
    """`GET .../fix` over a real server: the plan is read, never sent."""

    FAILING = {'repo': 'octo/widgets', 'number': 42, 'title': 'Add dark mode',
               'url': 'https://github.com/octo/widgets/pull/42', 'state': 'open',
               'checks': {'items': [{'id': '99', 'name': 'unit tests',
                                     'state': 'failed', 'url': ''}]}}

    def plan(self, origins, headers=SIGNED_IN):
        self.reader = mock.Mock()
        self.reader.get.return_value = self.FAILING
        self.reader.read.return_value = {'step': 'make test', 'excerpt': 'FAIL: test_x'}
        with mock.patch.object(pulls, 'reader', return_value=self.reader), \
                mock.patch.object(pulls, '_origins', return_value=origins), \
                mock.patch.object(server.ClaudeTaskManager, 'read_meta',
                                  return_value={'workdir': '/'}), \
                mock.patch.object(server.ClaudeTaskManager, 'task_status',
                                  return_value='running'):
            status, body = self.get(PULL + '/fix', headers=headers)
        return status, json.loads(body)

    def test_signed_out_is_401_and_never_reaches_github(self):
        status, _ = self.plan({}, headers={})
        self.assertEqual(status, 401)
        self.reader.get.assert_not_called()

    def test_a_pull_request_opened_here_gets_a_target_and_a_message(self):
        origin = {'kind': 'build', 'repo': 'octo/widgets', 'number': 42, 'task_id': 't1',
                  'title': ''}
        status, body = self.plan({('octo/widgets', 42): origin})
        self.assertEqual((status, body['target'], body['reason']),
                         (200, {'kind': 'build', 'task_id': 't1'}, ''))
        self.assertIn('FAIL: test_x', body['message'])
        # The log comes from the same cache entry the log view fills.
        self.assertEqual(self.reader.read.call_args.args[0], ('octo/widgets', 42, 'log:99'))

    def test_one_opened_elsewhere_gets_a_reason_instead(self):
        status, body = self.plan({})
        self.assertEqual((status, body), (200, {
            'target': None, 'message': '',
            'reason': 'Only a pull request opened here can be fixed here.'}))
        self.reader.read.assert_not_called()

    def test_github_trouble_is_502_with_the_usual_line(self):
        self.reader = mock.Mock()
        self.reader.get.side_effect = PublishError('github_unavailable', 'x', 503)
        with mock.patch.object(pulls, 'reader', return_value=self.reader), \
                mock.patch.object(pulls, '_origins', return_value={}):
            status, body = self.get(PULL + '/fix', headers=SIGNED_IN)
        self.assertEqual((status, json.loads(body)['error']), (502, 'Could not reach GitHub.'))


class PullFixBuildEndpointTests(EndpointTestCase):
    """`POST .../fix/build` over a real server: only the message comes from
    the page, and Continue's lock is the one taken."""

    ORIGIN = {('octo/widgets', 42): {'kind': 'build', 'repo': 'octo/widgets', 'number': 42,
                                     'task_id': 't1', 'title': ''}}

    def start(self, body, headers=SIGNED_IN, held=()):
        self.reader = mock.Mock()
        self.reader.get.return_value = PullFixEndpointTests.FAILING
        data = json.dumps(body).encode()
        with mock.patch.object(pulls, 'reader', return_value=self.reader), \
                mock.patch.object(pulls, '_origins', return_value=self.ORIGIN), \
                mock.patch.object(pulls.pull_fix, 'find_target',
                                  return_value=({'kind': 'new_build'}, '')), \
                mock.patch.object(server.ClaudeTaskManager, 'read_meta',
                                  return_value={'workdir': '/', 'worktree': {}}), \
                mock.patch.object(server.ClaudeTaskManager, 'create_task',
                                  return_value={'task_id': 't2'}) as self.create, \
                mock.patch.object(pulls.pull_fix, '_keep_base'), \
                mock.patch.object(server.ClaudeTaskManager, '_continuing', set(held)):
            status, answer = self.request(PULL + '/fix/build', 'POST', data, dict(
                headers, **{'Content-Type': 'application/json'}))
        return status, json.loads(answer)

    def test_signed_out_starts_nothing(self):
        status, _ = self.start({'message': 'Fix it'}, headers={})
        self.assertEqual(status, 401)
        self.create.assert_not_called()

    def test_it_starts_the_build_with_the_message(self):
        status, body = self.start({'message': 'Fix it', 'workdir': '/etc', 'model': 'x'})
        self.assertEqual((status, body), (201, {'task_id': 't2'}))
        # Only the message is taken from the page.
        self.assertEqual(self.create.call_args.args, ('Fix it',))
        self.assertEqual(self.create.call_args.kwargs['workdir'], '/')
        self.assertIsNone(self.create.call_args.kwargs['model'])

    def test_while_a_continue_of_the_same_build_is_starting_it_is_busy(self):
        status, body = self.start({'message': 'Fix it'}, held={'t1'})
        self.assertEqual((status, body['code']), (409, 'busy'))
        self.create.assert_not_called()

    def test_a_missing_or_empty_message_is_refused(self):
        for body in ({}, {'message': '  '}, {'message': 7}, ['Fix it'],
                     {'message': 'x' * (pulls.pull_fix.MAX_MESSAGE + 1)}):
            status, answer = self.start(body)
            self.assertEqual((status, answer['code']), (400, 'invalid'), str(body)[:40])
        self.create.assert_not_called()


class PullWriteEndpointTests(EndpointTestCase):
    """Running checks again and merging, over a real server with GitHub
    faked at the publisher."""

    FRESH = {'number': 42, 'repo': 'octo/widgets', 'state': 'open', 'checks': {'items': [
        {'id': '1', 'name': 'unit tests', 'state': 'failed',
         'url': 'https://github.com/octo/widgets/actions/runs/100/job/1'}]}}

    #: What the workspace knows about: by default octo/widgets#42 is a pull
    #: request a Build opened. Tests of the repository guard change these.
    ORIGINS = {('octo/widgets', 42): {'kind': 'build', 'repo': 'octo/widgets', 'number': 42}}
    PROJECTS = []

    def list_projects(self):
        return list(self.PROJECTS)

    def send(self, tail, body=None, headers=SIGNED_IN, github=None, readonly=False):
        self.github = github or mock.Mock()
        self.github.merge_pr.return_value = {'merged': True}
        self.reader = mock.Mock()
        self.reader.get.return_value = self.FRESH
        data = json.dumps(body).encode() if body is not None else b''
        with mock.patch.object(pulls, 'reader', return_value=self.reader), \
                mock.patch.object(server, 'build_publisher',
                                  return_value=mock.Mock(github=self.github)), \
                mock.patch.object(server, 'READONLY_MODE', readonly), \
                mock.patch.object(pulls, '_origins', return_value=self.ORIGINS), \
                mock.patch.object(server.ProjectsManager, 'list_projects',
                                  side_effect=self.list_projects):
            status, answer = self.request(PULL + tail, 'POST', data, dict(
                headers, **{'Content-Type': 'application/json'}))
        return status, json.loads(answer)

    def test_signed_out_or_read_only_changes_nothing(self):
        for kwargs, expected in (({'headers': {}}, 401), ({'readonly': True}, 403)):
            for tail, body in (('/rerun', None), ('/merge', {'head_sha': 'abc', 'method': 'squash'})):
                status, _ = self.send(tail, body, **kwargs)
                self.assertEqual(status, expected, (tail, kwargs))
                self.github.request.assert_not_called()
                self.github.merge_pr.assert_not_called()

    def test_a_repository_outside_the_workspace_is_never_written_to(self):
        # The login may write to it, but no project points at it and
        # KubeCoder did not open this pull request.
        self.ORIGINS = {('octo/widgets', 41): {'kind': 'build'},
                        ('octo/other', 42): {'kind': 'build'}}
        self.PROJECTS = [{'repo': 'octo/other'}, {'repo': None}]
        for tail, body in (('/rerun', None), ('/merge', {'head_sha': 'abc', 'method': 'squash'})):
            status, answer = self.send(tail, body)
            self.assertEqual((status, answer['code']), (403, 'not_workspace_repo'), tail)
            self.assertEqual(answer['error'],
                             'Only pull requests of this workspace can be changed here.')
            self.github.request.assert_not_called()
            self.github.merge_pr.assert_not_called()
            self.reader.get.assert_not_called()

    def test_a_project_repository_or_a_pull_request_opened_here_may_be_written_to(self):
        for origins, projects in (({}, [{'repo': 'Octo/Widgets'}]),
                                  ({('octo/widgets', 42): {'kind': 'factory'}}, [])):
            self.ORIGINS, self.PROJECTS = origins, projects
            status, _ = self.send('/merge', {'head_sha': 'abc', 'method': 'squash'})
            self.assertEqual(status, 200, (origins, projects))
            self.github.merge_pr.assert_called_once()

    def test_a_pull_request_opened_here_never_needs_the_project_store(self):
        # CI regression (#1156): the runner cannot create the project store
        # under /home/dev, and reading it first turned a merge of a pull
        # request KubeCoder opened into a 500.
        self.list_projects = mock.Mock(side_effect=PermissionError('no /home/dev here'))
        for tail, body in (('/rerun', None), ('/merge', {'head_sha': 'abc', 'method': 'squash'})):
            status, _ = self.send(tail, body)
            self.assertEqual(status, 200, tail)
        self.list_projects.assert_not_called()

    def test_rerun_starts_the_failed_run_and_answers_with_the_fresh_pull_request(self):
        status, body = self.send('/rerun')
        self.assertEqual((status, body), (200, {'pull': self.FRESH, 'started': 1, 'total': 1}))
        self.github.request.assert_called_once_with(
            'repos/octo/widgets/actions/runs/100/rerun-failed-jobs', {}, method='POST')
        # Read before (which runs failed), then forget what was cached for
        # the repository and read what GitHub now says.
        self.assertEqual(self.reader.mock_calls, [
            mock.call.get('octo/widgets', 42, fresh=True),
            mock.call.expire('octo/widgets'),
            mock.call.get('octo/widgets', 42)])

    def test_a_partial_rerun_says_how_many_started_and_expires_the_cache(self):
        self.FRESH = {**self.FRESH, 'checks': {'items': [
            {'id': '1', 'name': 'a', 'state': 'failed',
             'url': 'https://github.com/octo/widgets/actions/runs/100/job/1'},
            {'id': '2', 'name': 'b', 'state': 'failed',
             'url': 'https://github.com/octo/widgets/actions/runs/200/job/2'}]}}
        github = mock.Mock()
        github.request.side_effect = [PublishError('github_validation', 'x', 422), None]
        status, body = self.send('/rerun', github=github)
        self.assertEqual((status, body['started'], body['total']), (200, 1, 2))
        self.assertIn(mock.call.expire('octo/widgets'), self.reader.mock_calls)

    def test_a_rerun_github_refused_is_never_called_a_merge(self):
        for code, status, line in (
                ('github_validation', 409, 'GitHub did not start them again.'),
                ('permission_denied', 502, 'GitHub did not allow that.')):
            github = mock.Mock()
            github.request.side_effect = PublishError(code, 'GitHub wording', 422)
            got, answer = self.send('/rerun', github=github)
            self.assertEqual((got, answer['error']), (status, line), code)
            self.assertNotEqual(answer['code'], 'merge_conflict')
            self.assertNotIn(mock.call.expire('octo/widgets'), self.reader.mock_calls)

    def test_merge_passes_the_commit_and_the_method(self):
        status, body = self.send('/merge', {'head_sha': 'abc123', 'method': 'rebase'})
        self.assertEqual((status, body), (200, {'pull': self.FRESH}))
        self.github.merge_pr.assert_called_once_with(
            'octo/widgets', 42, head_sha='abc123', method='rebase', undraft=False)

    def test_merge_without_a_commit_or_with_a_bad_body_is_refused(self):
        for body in ({}, {'method': 'squash'}, {'head_sha': 'abc', 'method': 'yolo'}, ['abc']):
            status, answer = self.send('/merge', body)
            self.assertEqual((status, answer['code']), (400, 'invalid'), body)
            self.github.merge_pr.assert_not_called()

    def test_each_refusal_is_one_short_line_about_the_write(self):
        for code, status, line in (
                ('permission_denied', 502, 'GitHub did not allow that.'),
                ('stale', 409, 'It changed since you looked. Check it again.'),
                ('pr_closed', 409, 'This pull request is already closed.'),
                ('draft', 409, 'It is a draft. Mark it ready for review first.'),
                ('merge_conflict', 409, 'GitHub did not merge it.'),
                ('github_validation', 409, 'GitHub did not merge it.'),
                ('github_unavailable', 502, 'Could not reach GitHub.')):
            github = mock.Mock()
            github.merge_pr.side_effect = PublishError(code, 'GitHub wording', 409)
            # `send` sets a good answer; the failure has to win.
            with mock.patch.object(github, 'merge_pr',
                                   side_effect=PublishError(code, 'GitHub wording', 409)):
                got, answer = self.send('/merge', {'head_sha': 'abc', 'method': 'squash'}, github=github)
            self.assertEqual((got, answer['error']), (status, line), code)
            self.assertNotIn('GitHub wording', json.dumps(answer))

    def test_checks_from_an_outside_service_cannot_be_run_again(self):
        self.FRESH = {**self.FRESH, 'checks': {'items': [
            {'id': '', 'name': 'ci', 'state': 'failed', 'url': 'https://ci.example.com/1'}]}}
        status, body = self.send('/rerun')
        self.assertEqual((status, body['error'], body['action']),
                         (409, 'These checks cannot be run again from here.', 'open'))

    def test_a_failed_read_after_a_good_write_still_answers_success(self):
        github = mock.Mock()
        self.reader = mock.Mock()
        self.reader.get.side_effect = PublishError('github_unavailable', 'x', 503)
        with mock.patch.object(pulls, 'reader', return_value=self.reader), \
                mock.patch.object(server, 'build_publisher', return_value=mock.Mock(github=github)), \
                mock.patch.object(server, 'READONLY_MODE', False), \
                mock.patch.object(pulls, '_origins', return_value=self.ORIGINS):
            github.merge_pr.return_value = {'merged': True}
            status, answer = self.request(
                PULL + '/merge', 'POST', json.dumps({'head_sha': 'abc', 'method': 'squash'}).encode(),
                dict(SIGNED_IN, **{'Content-Type': 'application/json'}))
        self.assertEqual((status, json.loads(answer)), (200, {'pull': None}))

    def test_a_workspace_that_wants_a_person_refuses_a_merge_without_one(self):
        with mock.patch.object(pulls.approval_auth, 'enabled', return_value=True), \
                mock.patch.object(pulls.approval_auth, 'require_human',
                                  side_effect=pulls.approval_auth.HandoffError(
                                      'human_required', 'internal wording', 403)):
            status, body = self.send('/merge', {'head_sha': 'abc', 'method': 'squash'})
        self.assertEqual((status, body['error']), (403, 'Sign in to the dashboard to merge.'))
        self.github.merge_pr.assert_not_called()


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
