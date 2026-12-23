"""Tests for the pull request read side (`github_pulls.py`).

Three layers, as in the module: the pure shaping (what label a pull request
gets, whether it can merge), the one GitHub request, and the cache that keeps
the last good answer for when GitHub is down.

The sample node is cut from a real answer for a merged pull request with one
failed check, so the field names are GitHub's and not this file's guess.

Run with:
    cd charts/workspace && python3 -m unittest tests.github_pulls_test
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import github_pulls as gp  # noqa: E402
from publish_git import PublishError  # noqa: E402
from publish_github import GitHub  # noqa: E402


def run(name, conclusion='SUCCESS', status='COMPLETED', db_id=1):
    return {'__typename': 'CheckRun', 'databaseId': db_id, 'name': name,
            'status': status, 'conclusion': conclusion,
            'detailsUrl': f'https://github.com/o/r/actions/runs/9/job/{db_id}'}


def node(**over):
    """An open, clean pull request with two passed checks."""
    base = {
        'number': 7, 'title': 'Fix login', 'url': 'https://github.com/o/r/pull/7',
        'state': 'OPEN', 'isDraft': False, 'merged': False,
        'mergeable': 'MERGEABLE', 'mergeStateStatus': 'CLEAN',
        'reviewDecision': None, 'headRefOid': 'abc123', 'headRefName': 'kc/fix',
        'baseRefName': 'main', 'updatedAt': '2026-12-22T12:00:00Z',
        'author': {'login': 'someone'},
        'commits': {'nodes': [{'commit': {'statusCheckRollup': {'contexts': {
            'totalCount': 2, 'nodes': [run('lint', db_id=1), run('build', db_id=2)],
        }}}}]},
    }
    base.update(over)
    return base


def with_checks(*nodes, total=None, **over):
    contexts = {'totalCount': len(nodes) if total is None else total,
                'nodes': list(nodes)}
    return node(commits={'nodes': [{'commit': {
        'statusCheckRollup': {'contexts': contexts}}}]}, **over)


class CheckStateTests(unittest.TestCase):

    def test_check_runs_fold_into_four_states(self):
        for status, conclusion, want in (
                ('COMPLETED', 'SUCCESS', 'passed'),
                ('COMPLETED', 'NEUTRAL', 'skipped'),
                ('COMPLETED', 'SKIPPED', 'skipped'),
                ('COMPLETED', 'FAILURE', 'failed'),
                ('COMPLETED', 'TIMED_OUT', 'failed'),
                ('COMPLETED', 'CANCELLED', 'failed'),
                ('COMPLETED', 'ACTION_REQUIRED', 'failed'),
                ('COMPLETED', 'STARTUP_FAILURE', 'failed'),
                ('IN_PROGRESS', None, 'running'),
                ('QUEUED', None, 'running'),
                ('WAITING', None, 'running')):
            self.assertEqual(gp.check_state(run('x', conclusion, status)), want,
                             (status, conclusion))

    def test_an_unknown_conclusion_reads_as_failed_not_passed(self):
        # A value GitHub adds later must never show up green.
        self.assertEqual(gp.check_state(run('x', 'SOMETHING_NEW')), 'failed')

    def test_commit_statuses_fold_the_same_way(self):
        for state, want in (('SUCCESS', 'passed'), ('PENDING', 'running'),
                            ('EXPECTED', 'running'), ('FAILURE', 'failed'),
                            ('ERROR', 'failed')):
            self.assertEqual(gp.check_state(
                {'__typename': 'StatusContext', 'state': state}), want, state)

    def test_counts_put_failed_checks_first(self):
        checks = gp.count_checks([
            gp.normalize_check(run('b-pass')),
            gp.normalize_check(run('a-fail', 'FAILURE')),
            gp.normalize_check(run('c-run', None, 'IN_PROGRESS'))])
        self.assertEqual([c['name'] for c in checks['items']],
                         ['a-fail', 'c-run', 'b-pass'])
        self.assertEqual((checks['passed'], checks['failed'], checks['running'],
                          checks['total'], checks['truncated']), (1, 1, 1, 3, False))

    def test_more_checks_than_one_page_is_said_out_loud(self):
        checks = gp.count_checks([gp.normalize_check(run('a'))], total=140)
        self.assertEqual((checks['total'], checks['truncated']), (140, True))


class MergeViewTests(unittest.TestCase):

    def test_merge_state_decides_not_the_checks(self):
        for merge_state, can, reason in (
                ('CLEAN', True, 'ready'),
                ('HAS_HOOKS', True, 'ready'),
                # A failed check that is not required: GitHub still merges.
                ('UNSTABLE', True, 'unstable'),
                ('BLOCKED', False, 'blocked'),
                ('BEHIND', False, 'behind'),
                ('DIRTY', False, 'conflicts'),
                ('UNKNOWN', None, 'checking')):
            view = gp.merge_view('open', False, 'MERGEABLE', merge_state)
            self.assertEqual((view['can_merge'], view['reason']), (can, reason),
                             merge_state)

    def test_conflicts_win_over_a_lagging_merge_state(self):
        view = gp.merge_view('open', False, 'CONFLICTING', 'UNKNOWN')
        self.assertEqual((view['can_merge'], view['reason']), (False, 'conflicts'))

    def test_a_draft_cannot_merge_whatever_else_is_true(self):
        view = gp.merge_view('open', True, 'MERGEABLE', 'CLEAN')
        self.assertEqual((view['can_merge'], view['reason']), (False, 'draft'))

    def test_a_finished_pull_request_has_nothing_to_do(self):
        for state in ('merged', 'closed'):
            self.assertEqual(gp.merge_view(state, False, 'UNKNOWN', 'UNKNOWN'),
                             {'can_merge': False, 'reason': state, 'text': ''})

    def test_no_text_contains_a_dash(self):
        # The UI shows these lines as they are; the rule is plain sentences.
        texts = [t for _, _, t in gp._MERGE_STATES.values()]
        texts += [m for m, _ in gp.USER_ERRORS.values()]
        texts += list(gp.LABEL_TEXT.values()) + list(gp._REVIEW_NOTE.values())
        for text in texts:
            self.assertNotIn('--', text)
            self.assertNotIn('—', text)


class LabelTests(unittest.TestCase):

    def label(self, n):
        return gp.normalize_pull('o/r', n)['label']

    def test_each_rule(self):
        cases = (
            ('merged', node(merged=True, state='MERGED')),
            ('closed', node(state='CLOSED')),
            ('draft', node(isDraft=True, mergeStateStatus='DRAFT')),
            ('conflicts', node(mergeable='CONFLICTING', mergeStateStatus='DIRTY')),
            ('checks_failing', with_checks(run('a'), run('b', 'FAILURE'),
                                           mergeStateStatus='UNSTABLE')),
            ('running', with_checks(run('a'), run('b', None, 'IN_PROGRESS'),
                                    mergeStateStatus='BLOCKED')),
            ('review_needed', node(reviewDecision='REVIEW_REQUIRED',
                                   mergeStateStatus='BLOCKED')),
            ('review_needed', node(reviewDecision='CHANGES_REQUESTED',
                                   mergeStateStatus='BLOCKED')),
            ('blocked', node(mergeStateStatus='BEHIND')),
            ('ready', node()),
            ('ready', node(reviewDecision='APPROVED')),
            ('no_checks', with_checks()),
        )
        for want, n in cases:
            self.assertEqual(self.label(n), want)

    def test_order_when_several_rules_match(self):
        # Merged beats everything: a merged pull request with a red check is
        # done, not failing.
        self.assertEqual(self.label(with_checks(
            run('a', 'FAILURE'), merged=True, state='MERGED')), 'merged')
        # Conflicts beat failing checks: fixing checks first is wasted work.
        self.assertEqual(self.label(with_checks(
            run('a', 'FAILURE'), mergeable='CONFLICTING')), 'conflicts')
        # A failure beats "still running": the answer is already known.
        self.assertEqual(self.label(with_checks(
            run('a', 'FAILURE'), run('b', None, 'QUEUED'))), 'checks_failing')
        # Ready is never shown while GitHub refuses the merge.
        self.assertEqual(self.label(node(mergeStateStatus='BLOCKED')), 'blocked')

    def test_every_label_has_text(self):
        for want, n in (('Checks failing', with_checks(run('a', 'FAILURE'))),
                        ('Ready', node())):
            self.assertEqual(gp.normalize_pull('o/r', n)['label_text'], want)


class NormalizeTests(unittest.TestCase):

    def test_the_shape_clients_render(self):
        pull = gp.normalize_pull('o/r', with_checks(
            run('lint', db_id=11), run('tests', 'FAILURE', db_id=12),
            {'__typename': 'StatusContext', 'context': 'deploy/preview',
             'state': 'PENDING', 'targetUrl': 'https://example.test/preview'},
            mergeStateStatus='UNSTABLE'))
        self.assertEqual(pull['repo'], 'o/r')
        self.assertEqual(pull['number'], 7)
        self.assertEqual(pull['state'], 'open')
        self.assertEqual(pull['branch'], 'kc/fix')
        self.assertEqual(pull['head_sha'], 'abc123')
        self.assertEqual(pull['summary'], '1 passed, 1 failed, 1 running')
        self.assertEqual(pull['checks']['items'][0],
                         {'id': '12', 'name': 'tests', 'state': 'failed',
                          'url': 'https://github.com/o/r/actions/runs/9/job/12'})
        # A commit status has no job behind it, so no id to fetch a log with.
        status = [c for c in pull['checks']['items'] if c['name'] == 'deploy/preview'][0]
        self.assertEqual((status['id'], status['state']), ('', 'running'))
        self.assertEqual(pull['merge']['can_merge'], True)
        self.assertIs(pull['stale'], False)
        self.assertIsNone(pull['error'])

    def test_the_note_is_the_one_thing_in_the_way(self):
        def note(n):
            return gp.normalize_pull('o/r', n)['note']
        self.assertEqual(note(node()), '')
        self.assertEqual(note(node(mergeStateStatus='BEHIND')),
                         'Update the branch before merging.')
        # A review that is owed says more than GitHub's generic "blocked".
        self.assertEqual(note(node(reviewDecision='REVIEW_REQUIRED',
                                   mergeStateStatus='BLOCKED')),
                         'Waiting for a review.')
        self.assertEqual(note(node(reviewDecision='CHANGES_REQUESTED',
                                   mergeStateStatus='BLOCKED')),
                         'A reviewer asked for changes.')
        # A draft or a conflict is the author's to fix first, so it is what
        # the note says even while a review is also owed.
        self.assertEqual(note(node(isDraft=True, reviewDecision='REVIEW_REQUIRED')),
                         'Mark it ready for review before merging.')
        self.assertEqual(note(node(mergeable='CONFLICTING', mergeStateStatus='DIRTY',
                                   reviewDecision='REVIEW_REQUIRED')),
                         'Fix the conflicts before merging.')
        self.assertEqual(note(node(merged=True, state='MERGED',
                                   reviewDecision='REVIEW_REQUIRED')), '')

    def test_summary_is_empty_when_there_is_nothing_to_count(self):
        self.assertEqual(gp.normalize_pull('o/r', with_checks())['summary'], '')
        self.assertEqual(gp.normalize_pull(
            'o/r', node(merged=True, state='MERGED'))['summary'], '')

    def test_a_pull_request_with_no_rollup_or_author_still_normalizes(self):
        # A commit nobody ran anything on has `statusCheckRollup: null`, and a
        # deleted account leaves `author: null`.
        pull = gp.normalize_pull('o/r', node(
            author=None, commits={'nodes': [{'commit': {'statusCheckRollup': None}}]}))
        self.assertEqual((pull['author'], pull['checks']['total'], pull['label']),
                         ('', 0, 'no_checks'))
        self.assertEqual(gp.normalize_pull('o/r', node(commits=None))['checks']['total'], 0)


class FetchTests(unittest.TestCase):

    def setUp(self):
        self.github = mock.Mock()

    def answer(self, pull_node, errors=()):
        self.github.graphql.return_value = (
            {'repository': {'pullRequest': pull_node}}, list(errors))

    def test_one_request_with_the_right_variables(self):
        self.answer(node())
        pull = gp.fetch_pull(self.github, 'o/r', 7)
        self.assertEqual(pull['label'], 'ready')
        (query, variables), _ = self.github.graphql.call_args
        self.assertEqual(variables, {'owner': 'o', 'name': 'r', 'number': 7})
        self.assertIn('statusCheckRollup', query)
        self.assertEqual(self.github.graphql.call_count, 1)

    def test_a_missing_pull_request_is_not_found(self):
        self.answer(None, [{'type': 'NOT_FOUND', 'message': 'Could not resolve'}])
        with self.assertRaises(PublishError) as ctx:
            gp.fetch_pull(self.github, 'o/r', 999)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ('not_found', 404))

    def test_a_missing_repository_is_not_found_too(self):
        self.github.graphql.return_value = ({'repository': None}, [])
        with self.assertRaises(PublishError) as ctx:
            gp.fetch_pull(self.github, 'o/gone', 1)
        self.assertEqual(ctx.exception.code, 'not_found')

    def test_a_refused_pull_request_is_permission_denied(self):
        self.answer(None, [{'type': 'FORBIDDEN',
                            'message': 'Resource not accessible by integration'}])
        with self.assertRaises(PublishError) as ctx:
            gp.fetch_pull(self.github, 'o/r', 7)
        self.assertEqual(ctx.exception.code, 'permission_denied')

    def test_refused_checks_still_show_the_pull_request(self):
        # What a token without the Checks permission gets back: the pull
        # request, an empty rollup and an error naming the refused field.
        self.answer(node(commits={'nodes': [{'commit': {'statusCheckRollup': None}}]}),
                    [{'type': 'FORBIDDEN', 'path': ['repository', 'pullRequest',
                                                   'commits', 'nodes', 0]}])
        pull = gp.fetch_pull(self.github, 'o/r', 7)
        self.assertEqual(pull['title'], 'Fix login')
        self.assertEqual(pull['error'], {
            'code': 'checks_denied',
            'message': 'GitHub did not allow reading checks.', 'action': 'open'})

    def test_an_unknown_error_code_reads_as_an_outage(self):
        self.assertEqual(gp.user_error('never_heard_of_it')['code'],
                         'github_unavailable')


class ReaderTests(unittest.TestCase):

    def setUp(self):
        self.calls = []
        self.fail_with = None

        def fetch(github, repo, number):
            self.calls.append((repo, number))
            if self.fail_with:
                raise PublishError(self.fail_with, 'x', 502)
            return {'repo': repo, 'number': number, 'label': 'ready',
                    'stale': False, 'error': None}

        self.reader = gp.PullReader(github=object(), fetch=fetch)

    def test_two_reads_inside_the_ttl_cost_one_request(self):
        first = self.reader.get('o/r', 7)
        second = self.reader.get('o/r', 7)
        self.assertEqual(first, second)
        self.assertEqual(len(self.calls), 1)

    def test_the_cache_is_per_pull_request_and_ignores_case(self):
        self.reader.get('o/r', 7)
        self.reader.get('o/r', 8)
        self.reader.get('O/R', 7)
        self.assertEqual(self.calls, [('o/r', 7), ('o/r', 8)])

    def test_fresh_skips_the_cache(self):
        self.reader.get('o/r', 7)
        self.reader.get('o/r', 7, fresh=True)
        self.assertEqual(len(self.calls), 2)

    def test_a_failure_after_a_good_read_answers_stale_with_the_reason(self):
        self.reader.get('o/r', 7)
        self.fail_with = 'github_unavailable'
        with mock.patch.object(gp, 'event') as event:
            pull = self.reader.get('o/r', 7, fresh=True)
        self.assertIs(pull['stale'], True)
        self.assertEqual(pull['label'], 'ready')
        self.assertEqual(pull['error'], {'code': 'github_unavailable',
                                         'message': 'Could not reach GitHub.',
                                         'action': 'retry'})
        # One log line an operator can search for, with what they need.
        (service, name, _level), fields = event.call_args
        self.assertEqual((service, name), ('workspace', 'pulls.read_failed'))
        self.assertEqual(fields, {'repo': 'o/r', 'number': 7,
                                  'code': 'github_unavailable'})

    def test_a_failure_with_nothing_to_fall_back_on_raises(self):
        self.fail_with = 'auth_required'
        with mock.patch.object(gp, 'event'), self.assertRaises(PublishError) as ctx:
            self.reader.get('o/r', 7)
        self.assertEqual(ctx.exception.code, 'auth_required')

    def test_a_deleted_pull_request_is_never_served_stale(self):
        self.reader.get('o/r', 7)
        self.fail_with = 'not_found'
        with mock.patch.object(gp, 'event'), self.assertRaises(PublishError):
            self.reader.get('o/r', 7, fresh=True)

    def test_recovery_clears_the_stale_mark(self):
        self.reader.get('o/r', 7)
        self.fail_with = 'rate_limited'
        with mock.patch.object(gp, 'event'):
            self.assertIs(self.reader.get('o/r', 7, fresh=True)['stale'], True)
        self.fail_with = None
        pull = self.reader.get('o/r', 7, fresh=True)
        self.assertEqual((pull['stale'], pull['error']), (False, None))

    def test_the_cache_is_bounded(self):
        with mock.patch.object(gp.PullReader, 'MAX_ENTRIES', 3):
            for number in range(1, 6):
                self.reader.get('o/r', number)
        self.assertEqual(sorted(k[1] for k in self.reader._entries), [3, 4, 5])


class GraphqlTransportTests(unittest.TestCase):

    def setUp(self):
        self.github = GitHub()

    def test_data_and_errors_come_back_together(self):
        with mock.patch.object(self.github, 'request', return_value={
                'data': {'a': 1}, 'errors': [{'type': 'FORBIDDEN'}]}) as request:
            data, errors = self.github.graphql('query{a}', {'n': 1})
        self.assertEqual((data, errors), ({'a': 1}, [{'type': 'FORBIDDEN'}]))
        request.assert_called_once_with(
            'graphql', {'query': 'query{a}', 'variables': {'n': 1}})

    def test_null_data_with_errors_is_left_for_the_caller(self):
        with mock.patch.object(self.github, 'request', return_value={
                'data': None, 'errors': [{'type': 'NOT_FOUND'}]}):
            self.assertEqual(self.github.graphql('q', {}),
                             ({}, [{'type': 'NOT_FOUND'}]))

    def test_an_unreadable_answer_is_an_outage(self):
        for answer in ([], 'nope', {'data': None}):
            with mock.patch.object(self.github, 'request', return_value=answer):
                with self.assertRaises(PublishError) as ctx:
                    self.github.graphql('q', {})
            self.assertEqual(ctx.exception.code, 'github_unavailable')


if __name__ == '__main__':
    unittest.main()
