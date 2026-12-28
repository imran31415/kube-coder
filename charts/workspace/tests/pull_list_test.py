"""Tests for the Pull requests page's list (`pull_list.py`).

Which pull requests count as ours (read from what KubeCoder stores, on a real
temp folder), and how the per-repository reads become one answer, including
when one repository fails and the others do not.

Run with:
    cd charts/workspace && python3 -m unittest tests.pull_list_test
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import pull_list  # noqa: E402
from publish_git import PublishError  # noqa: E402


def pull(repo, number, label='ready', state='open', updated='2026-12-22T12:00:00Z'):
    return {'repo': repo, 'number': number, 'label': label, 'state': state,
            'updated_at': updated}


class BuildOriginTests(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='kc-pulls-')
        self.addCleanup(shutil.rmtree, self.root, True)

    def save(self, task_id, pr, text=None):
        os.makedirs(os.path.join(self.root, task_id))
        with open(os.path.join(self.root, task_id, 'state.json'), 'w', encoding='utf-8') as f:
            f.write(text if text is not None else json.dumps(
                {'version': 1, 'preparation': None, 'operation': None, 'pr': pr,
                 'requests': {}}))

    def origins(self, metas):
        return pull_list.build_origins(self.root, metas.get)

    def test_a_published_build_is_found_with_its_name(self):
        self.save('t1', {'number': 7, 'repo': 'Acme/App', 'url': 'u', 'state': 'open'})
        got = self.origins({'t1': {'name': 'Fix login', 'prompt': 'long prompt'}})
        self.assertEqual(got, {('acme/app', 7): {
            'kind': 'build', 'repo': 'Acme/App', 'number': 7, 'task_id': 't1',
            'title': 'Fix login'}})

    def test_a_pull_request_stored_as_closed_or_merged_is_marked(self):
        self.save('t1', {'number': 7, 'repo': 'acme/app', 'state': 'closed'})
        self.save('t2', {'number': 8, 'repo': 'acme/app', 'state': 'open', 'merged': True})
        self.save('t3', {'number': 9, 'repo': 'acme/app', 'state': 'open'})
        got = self.origins({})
        self.assertEqual([got[('acme/app', n)].get('closed') for n in (7, 8, 9)],
                         [True, True, None])

    def test_the_prompt_stands_in_for_a_missing_name_and_is_cut_short(self):
        self.save('t1', {'number': 7, 'repo': 'acme/app'})
        got = self.origins({'t1': {'prompt': 'x' * 500}})
        self.assertEqual(len(got[('acme/app', 7)]['title']), 120)

    def test_a_deleted_build_keeps_its_pull_request_but_has_nothing_to_link_to(self):
        self.save('gone', {'number': 7, 'repo': 'acme/app'})
        self.assertEqual(self.origins({})[('acme/app', 7)]['task_id'], '')

    def test_builds_without_a_usable_pull_request_are_left_out(self):
        self.save('none', None)
        self.save('no-repo', {'number': 7, 'url': 'https://github.com/acme/app/pull/7'})
        self.save('no-number', {'number': None, 'repo': 'acme/app'})
        self.save('odd-repo', {'number': 7, 'repo': '../etc'})
        self.save('unreadable', None, text='{not json')
        self.assertEqual(self.origins({}), {})

    def test_a_missing_folder_is_no_pull_requests(self):
        self.assertEqual(pull_list.build_origins(os.path.join(self.root, 'nope'), {}.get), {})


class FactoryOriginTests(unittest.TestCase):

    def test_a_card_with_a_pull_request_links_back_to_its_item(self):
        records = {'gh': [
            {'item_id': '101', 'item_title': 'Fix auth timeout',
             'pr': {'number': 42, 'repo': 'acme/app'}},
            {'item_id': '102', 'item_title': 'No PR yet', 'pr': None},
            {'item_id': '103', 'item_title': 'Half saved', 'pr': {'number': None, 'repo': 'acme/app'}},
        ], 'jira': [{'item_id': 'SUP-1', 'item_title': 'A ticket'}]}
        got = pull_list.factory_origins(lambda: [{'id': 'gh'}, {'id': 'jira'}], records.get)
        self.assertEqual(got, {('acme/app', 42): {
            'kind': 'factory', 'repo': 'acme/app', 'number': 42, 'board_id': 'gh',
            'item_id': '101', 'title': 'Fix auth timeout'}})


class ProjectRepoTests(unittest.TestCase):

    def test_only_projects_with_an_owner_and_name_count(self):
        self.assertEqual(pull_list.project_repos([
            {'repo': 'acme/app'}, {'repo': ''}, {}, {'repo': None},
            {'repo': 'not a repo'}, {'repo': 'acme/..'}, {'repo': './app'},
            {'repo': 'acme/site'}]), ['acme/app', 'acme/site'])


class FakeReader:
    """Answers per repository; a `PublishError` code in place of an answer
    raises it, the way the real reader does with nothing to fall back on."""

    def __init__(self, named=None, opened=None):
        self.named, self.opened, self.calls = named or {}, opened or {}, []

    def _answer(self, table, repo):
        value = table.get(repo, {'pulls': [], 'more': 0})
        if isinstance(value, str):
            raise PublishError(value, 'x', 502)
        if isinstance(value, Exception):
            raise value
        return value

    def pulls(self, repo, numbers, fresh=False):
        self.calls.append(('pulls', repo, sorted(numbers), fresh))
        return self._answer(self.named, repo)

    def open_pulls(self, repo, fresh=False):
        self.calls.append(('open', repo, fresh))
        return self._answer(self.opened, repo)


def origin(repo, number, **over):
    return {'kind': 'build', 'repo': repo, 'number': number, 'task_id': 't1',
            'title': 'A Build', **over}


class BuildListTests(unittest.TestCase):

    def setUp(self):
        self.origins = {('acme/app', 7): origin('acme/app', 7),
                        ('acme/app', 9): origin('acme/app', 9),
                        ('acme/site', 3): origin('acme/site', 3)}

    def numbers(self, answer):
        return [(p['repo'], p['number']) for g in answer['groups'] for p in g['pulls']]

    def test_ours_asks_each_repository_for_its_known_numbers_only(self):
        reader = FakeReader(named={
            'acme/app': {'pulls': [pull('acme/app', 7), pull('acme/app', 9, 'checks_failing')], 'more': 0},
            'acme/site': {'pulls': [pull('acme/site', 3, 'running')], 'more': 0}})
        got = pull_list.build_list(reader, self.origins, ['acme/other'], 'ours')
        self.assertEqual(sorted(reader.calls), [('pulls', 'acme/app', [7, 9], False),
                                                ('pulls', 'acme/site', [3], False)])
        self.assertEqual([g['id'] for g in got['groups']], ['needs_you', 'running', 'ready'])
        self.assertEqual((got['scope'], got['total'], got['more'], got['stale'], got['error']),
                         ('ours', 3, 0, False, None))
        self.assertEqual(got['repos'], ['acme/app', 'acme/site'])

    def test_ours_does_not_ask_about_one_stored_as_finished(self):
        self.origins[('acme/app', 9)] = origin('acme/app', 9, closed=True)
        self.origins[('acme/done', 1)] = origin('acme/done', 1, closed=True)
        reader = FakeReader(named={
            'acme/app': {'pulls': [pull('acme/app', 7)], 'more': 0},
            'acme/site': {'pulls': [], 'more': 0}})
        pull_list.build_list(reader, self.origins, [], 'ours')
        self.assertEqual(sorted(reader.calls), [('pulls', 'acme/app', [7], False),
                                                ('pulls', 'acme/site', [3], False)])

    def test_every_row_says_where_it_came_from(self):
        reader = FakeReader(named={'acme/app': {'pulls': [pull('acme/app', 7)], 'more': 0}})
        got = pull_list.build_list(reader, self.origins, [], 'ours')
        self.assertEqual(got['groups'][0]['pulls'][0]['origin'], origin('acme/app', 7))

    def test_a_merged_or_closed_pull_request_is_not_listed(self):
        reader = FakeReader(named={'acme/app': {'pulls': [
            pull('acme/app', 7, 'merged', state='merged'),
            pull('acme/app', 9, 'closed', state='closed')], 'more': 0}})
        got = pull_list.build_list(reader, self.origins, [], 'ours')
        self.assertEqual((got['groups'], got['total']), ([], 0))

    def test_all_adds_project_repositories_and_marks_only_ours(self):
        reader = FakeReader(opened={
            'acme/app': {'pulls': [pull('acme/app', 7), pull('acme/app', 50)], 'more': 4},
            'acme/other': {'pulls': [pull('acme/other', 1)], 'more': 0}})
        got = pull_list.build_list(reader, self.origins, ['ACME/APP', 'acme/other'], 'all')
        # The same repository spelled differently is read once.
        self.assertEqual(got['repos'], ['acme/app', 'acme/site', 'acme/other'])
        self.assertEqual(got['more'], 4)
        self.assertEqual(got['more_by_repo'], {'acme/app': 4, 'acme/site': 0, 'acme/other': 0})
        by_number = {(p['repo'], p['number']): p['origin'] for p in got['groups'][0]['pulls']}
        self.assertEqual(by_number[('acme/app', 7)]['kind'], 'build')
        self.assertIsNone(by_number[('acme/app', 50)])
        self.assertIsNone(by_number[('acme/other', 1)])

    def test_one_failing_repository_does_not_empty_the_page(self):
        reader = FakeReader(named={
            'acme/app': 'github_unavailable',
            'acme/site': {'pulls': [pull('acme/site', 3)], 'more': 0}})
        got = pull_list.build_list(reader, self.origins, [], 'ours')
        self.assertEqual(self.numbers(got), [('acme/site', 3)])
        self.assertEqual(got['repos'], ['acme/site'])
        self.assertEqual(got['error'], {'code': 'github_unavailable',
                                        'message': 'Could not reach GitHub.', 'action': 'retry'})

    def test_a_refused_repository_is_named_as_a_repository_not_a_pull_request(self):
        reader = FakeReader(named={'acme/app': 'permission_denied'})
        got = pull_list.build_list(reader, self.origins, [], 'ours')
        self.assertEqual(got['error'], {
            'code': 'permission_denied',
            'message': 'GitHub did not allow reading acme/app.', 'action': ''})

    def test_a_project_repository_github_does_not_show_is_skipped_without_an_error(self):
        # GitHub answers a repository on another git host, and one this login
        # cannot see, as a refusal.
        reader = FakeReader(opened={'acme/app': {'pulls': [pull('acme/app', 7)], 'more': 0},
                                    'gitlab/thing': 'permission_denied'})
        got = pull_list.build_list(reader, self.origins, ['gitlab/thing'], 'all')
        self.assertIsNone(got['error'])
        self.assertEqual(self.numbers(got), [('acme/app', 7)])

    def test_an_outage_on_a_project_repository_is_still_said(self):
        reader = FakeReader(opened={'acme/app': {'pulls': [pull('acme/app', 7)], 'more': 0},
                                    'acme/other': 'github_unavailable'})
        got = pull_list.build_list(reader, self.origins, ['acme/other'], 'all')
        self.assertEqual(got['error']['code'], 'github_unavailable')
        self.assertEqual(self.numbers(got), [('acme/app', 7)])

    def test_an_old_answer_is_shown_marked_stale_with_the_reason(self):
        stale_error = {'code': 'github_unavailable', 'message': 'Could not reach GitHub.',
                       'action': 'retry'}
        reader = FakeReader(named={'acme/app': {
            'pulls': [pull('acme/app', 7)], 'more': 0, 'stale': True, 'error': stale_error}})
        got = pull_list.build_list(reader, self.origins, [], 'ours')
        self.assertEqual((got['stale'], got['error']), (True, stale_error))
        self.assertEqual(self.numbers(got), [('acme/app', 7)])

    def test_an_unexpected_failure_in_one_repository_is_logged_and_contained(self):
        reader = FakeReader(named={'acme/app': KeyError('odd answer'),
                                   'acme/site': {'pulls': [pull('acme/site', 3)], 'more': 0}})
        with mock.patch.object(pull_list, 'event') as event:
            got = pull_list.build_list(reader, self.origins, [], 'ours')
        self.assertEqual(self.numbers(got), [('acme/site', 3)])
        self.assertEqual(got['error']['code'], 'github_unavailable')
        self.assertEqual(event.call_args.args[:2], ('workspace', 'pulls.list_failed'))
        self.assertEqual(event.call_args.kwargs['repo'], 'acme/app')

    def test_fresh_reaches_every_read(self):
        reader = FakeReader()
        pull_list.build_list(reader, self.origins, [], 'ours', fresh=True)
        self.assertTrue(all(call[-1] is True for call in reader.calls))

    def test_no_pull_requests_at_all_asks_github_nothing(self):
        reader = FakeReader()
        got = pull_list.build_list(reader, {}, [], 'ours')
        self.assertEqual((got['groups'], got['repos'], reader.calls), ([], [], []))

    def test_at_most_eight_repositories_are_read(self):
        reader = FakeReader()
        got = pull_list.build_list(reader, {}, [f'acme/r{i}' for i in range(20)], 'all')
        self.assertEqual(len(got['repos']), pull_list.MAX_REPOS)
        self.assertEqual(len(reader.calls), pull_list.MAX_REPOS)


if __name__ == '__main__':
    unittest.main()
