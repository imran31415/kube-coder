"""Pull requests: the HTTP surface.

Thin on purpose. What a pull request looks like, how it is labelled and what
each failure says all live in `github_pulls.py`; this module checks the
request, calls the reader and shapes the reply.

The path is `/api/pulls`, not `/api/github/...`: the response shape says
nothing GitHub-specific, so another git host can sit behind the same routes.

## Why these routes refuse the unauthenticated demo mode

They read with the workspace owner's GitHub login, which can see private
repositories. The read-only public demo has no identity at all, so
`check_claude_auth(allow_none_mode=False)` on everything here.

## Status codes

A failure on GitHub's side is never sent as 401: the dashboard reads a 401 as
"your KubeCoder session expired" and bounces the page to sign-in. GitHub
trouble is 502, a missing pull request 404, a malformed request 400.
"""

import logging
import re
import threading

import approval_auth
import github_pulls
import handlers
import pull_actions
import pull_detail
import pull_fix
import pull_list
from handlers.routing import RouteTable
from observability_logging import event
from publish_git import PublishError

_STATUS = {'not_found': 404, 'invalid': 400, 'log_unavailable': 404, 'log_too_long': 404,
           'rerun_unavailable': 409, 'rerun_refused': 409, 'pr_closed': 409, 'draft': 409, 'stale': 409, 'merge_conflict': 409,
           'human_required': 403, 'not_workspace_repo': 403}

#: What a refusal from GitHub means when the request was a write, per write.
#: The read wording ("did not allow reading this pull request") would be
#: wrong there, and a refused re-run is not a refused merge.
_DENIED = {'permission_denied': 'action_denied', 'checks_denied': 'action_denied'}
_WRITE_CODES = {
    'rerun': {**_DENIED, 'github_validation': 'rerun_refused', 'not_found': 'rerun_refused',
              'merge_conflict': 'rerun_refused'},
    'merge': {**_DENIED, 'github_validation': 'merge_conflict'},
}

_READER = None
_READER_LOCK = threading.Lock()


def reader():
    """The one `PullReader`, sharing the publisher's GitHub login."""
    global _READER
    with _READER_LOCK:
        if _READER is None:
            _READER = github_pulls.PullReader(handlers.server.build_publisher().github)
        return _READER


def _origins():
    """Every pull request KubeCoder opened → where it opened it.

    A Factory pull request is also in the Build store; the Factory origin is
    the more useful one, so it is merged in last."""
    srv = handlers.server
    return {
        **pull_list.build_origins(srv.build_publisher().root,
                                  srv.ClaudeTaskManager.read_meta),
        **pull_list.factory_origins(srv.BoardsManager.list_boards,
                                    srv.BoardReviewManager.list_records),
    }


def _may_change(repo, number):
    """True when a write to pull request `number` of `repo` is allowed: the
    repository is one a project points at, or KubeCoder opened this pull
    request. The GitHub login can write to far more than the workspace's own
    repositories, and a signed-in page must not reach those through here."""
    # Origins first: a pull request KubeCoder opened is allowed without
    # reading the project store, which may not even exist (a fresh runner).
    if (repo.lower(), int(number)) in _origins():
        return True
    repos = pull_list.project_repos(handlers.server.ProjectsManager.list_projects())
    return repo.lower() in {r.lower() for r in repos}


def _fresh(query):
    """True when the request asks to skip the cache (`?fresh=1`)."""
    return (query.get('fresh') or [''])[0] == '1'


class PullRoutes:
    """BrowserHandler methods backing `ROUTES`."""

    def _pulls_guard(self):
        """Shared entry check. False means the reply has already been sent."""
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return False
        return True

    def _send_pull_error(self, code):
        err = github_pulls.user_error(code)
        self.send_json({'error': err['message'], 'code': err['code'],
                        'action': err['action']}, _STATUS.get(err['code'], 502))

    def _answer_pull(self, number, read):
        """Check the request, run one read of pull request `number`, and send
        its answer or its failure."""
        if not self._pulls_guard():
            return
        if int(number) < 1:
            self._send_pull_error('invalid')
            return
        try:
            self.send_json(read())
        except PublishError as e:
            self._send_pull_error(e.code)

    def _answer_pull_detail(self, query, owner, name, number, kind, fetch):
        """One of `pull_detail`'s reads, cached per pull request and kind.
        `fetch(github, repo)` does the read."""
        repo, number = f'{owner}/{name}', int(number)
        self._answer_pull(number, lambda: reader().read(
            (repo.lower(), number, kind), lambda github: fetch(github, repo),
            _fresh(query), repo=repo, number=number, kind=kind))

    def handle_pull_get(self, query, owner, name, number):
        """One pull request with its checks. `?fresh=1` skips the cache; the
        Retry button sends it."""
        self._answer_pull(number, lambda: reader().get(
            f'{owner}/{name}', int(number), fresh=_fresh(query)))

    def handle_pull_check_log(self, query, owner, name, number, job):
        """Why one check failed: the telling part of its job log."""
        self._answer_pull_detail(
            query, owner, name, number, f'log:{job}',
            lambda github, repo: pull_detail.fetch_check_log(github, repo, job))

    def handle_pull_files(self, query, owner, name, number):
        """The changed files, each with its diff."""
        self._answer_pull_detail(
            query, owner, name, number, 'files',
            lambda github, repo: pull_detail.fetch_files(github, repo, number))

    def handle_pull_comments(self, query, owner, name, number):
        """The description, then comments and reviews, oldest first."""
        self._answer_pull_detail(
            query, owner, name, number, 'comments',
            lambda github, repo: pull_detail.fetch_conversation(github, repo, number))

    def handle_pull_list(self, query):
        """The Pull requests page. `?scope=ours` (the default) lists what a
        Build or a Factory item opened; `?scope=all` every open pull request
        of the workspace's repositories."""
        if not self._pulls_guard():
            return
        scope = (query.get('scope') or [pull_list.SCOPES[0]])[0]
        if scope not in pull_list.SCOPES:
            self._send_pull_error('invalid')
            return
        repos = pull_list.project_repos(handlers.server.ProjectsManager.list_projects())
        self.send_json(pull_list.build_list(reader(), _origins(), repos, scope, _fresh(query)))

    def handle_pull_fix(self, query, owner, name, number):
        """Fix with agent: where a fix for the failing checks can go and the
        message to send. It only reads; the page sends the message through
        the target's own route, or `/fix/build` for a new Build."""
        repo, number = f'{owner}/{name}', int(number)

        def read_log(job):
            return reader().read(
                (repo.lower(), number, f'log:{job}'),
                lambda github: pull_detail.fetch_check_log(github, repo, job),
                repo=repo, number=number, kind=f'log:{job}')

        self._answer_pull(number, lambda: pull_fix.plan(
            reader().get(repo, number), _origins().get((repo.lower(), number)),
            handlers.server, read_log))

    def handle_pull_fix_build(self, owner, name, number):
        """Fix with agent, when the fix needs a new Build: start it. Body:
        `{message}`, the text the user saw and maybe edited. Everything
        else (folder, agent, model, publish base) comes from the Build that
        opened the pull request, never from the request."""
        if not self._pulls_guard():
            return
        repo, number = f'{owner}/{name}', int(number)
        try:
            body = self.read_json_body()
        except ValueError:          # too large, or not JSON
            body = None
        message = body.get('message') if isinstance(body, dict) else None
        if (not isinstance(message, str) or not message.strip()
                or len(message) > pull_fix.MAX_MESSAGE or number < 1):
            self._send_pull_error('invalid')
            return
        try:
            pull = reader().get(repo, number)
        except PublishError as e:
            self._send_pull_error(e.code)
            return
        try:
            status, answer = pull_fix.start_build(
                pull, _origins().get((repo.lower(), number)), handlers.server, message)
        except Exception:                                # noqa: BLE001
            event('workspace', 'pulls.fix_failed', logging.ERROR, repo=repo,
                  number=number, exc_info=True)
            status, answer = pull_fix.task_continue.error_response('launch_failed')
        self.send_json(answer, status)

    def _change_pull(self, owner, name, number, kind, act):
        """Run one write (`kind`, a key of `_WRITE_CODES`) on a pull request,
        then answer with the pull request as GitHub now has it, so the page
        shows the result without waiting for its next refresh.
        `act(github, repo, number)` does the write; a dict it returns is
        added to the answer. A write that raises changed nothing."""
        repo, number = f'{owner}/{name}', int(number)

        def run():
            if not _may_change(repo, number):
                event('workspace', 'pulls.change_refused', logging.WARNING, repo=repo,
                      number=number, code='not_workspace_repo')
                raise PublishError('not_workspace_repo', 'not a workspace repository', 403)
            try:
                extra = act(handlers.server.build_publisher().github, repo, number) or {}
            except PublishError as e:
                code = _WRITE_CODES[kind].get(e.code, e.code)
                event('workspace', 'pulls.change_failed', logging.WARNING, repo=repo,
                      number=number, code=code, detail=str(e))
                raise PublishError(code, str(e)) from e
            # What was read before the write is no longer true.
            reader().expire(repo)
            try:
                return {'pull': reader().get(repo, number), **extra}
            except PublishError:
                # The write went through; only the read after it failed. The
                # page keeps what it has and refreshes by itself.
                return {'pull': None, **extra}

        self._answer_pull(number, run)

    def handle_pull_rerun(self, owner, name, number):
        """Run the failed checks again. The answer adds `started` and `total`:
        some runs may start while GitHub refuses others."""
        self._change_pull(owner, name, number, 'rerun', lambda github, repo, n: pull_actions.rerun_failed(
            github, reader().get(repo, n, fresh=True)))

    def handle_pull_merge(self, owner, name, number):
        """Merge. Body: `{head_sha, method}`; `head_sha` is the commit the
        page was showing, and a pull request that has moved on is refused."""
        def act(github, repo, n):
            body = self._merge_request()
            pull_actions.merge(github, repo, n, body.get('head_sha'),
                               body.get('method') or 'squash')

        self._change_pull(owner, name, number, 'merge', act)

    def _merge_request(self):
        """The merge request's body, once the caller is allowed to merge."""
        try:
            body = self.read_json_body()
        except ValueError as e:         # too large, or not JSON
            raise PublishError('invalid', 'unreadable merge request', 400) from e
        # A workspace that asks for a signed-in person before a Factory merge
        # asks for one here too.
        if approval_auth.enabled():
            try:
                approval_auth.require_human(self)
            except approval_auth.HandoffError as e:
                raise PublishError('human_required', str(e), 403) from e
        if not isinstance(body, dict):
            raise PublishError('invalid', 'merge request is not an object', 400)
        return body


ROUTES = RouteTable()

#: GitHub's own rule for an owner or repository name. `.` and `..` cannot be
#: repositories, and refusing them here keeps them out of every later path.
_NAME = r'(?!\.{1,2}/)([A-Za-z0-9_.-]{1,100})'

ROUTES.add('GET', '/api/pulls', 'handle_pull_list', query=True)
_PULL = rf'^/api/pulls/{_NAME}/{_NAME}/(\d{{1,9}})'
ROUTES.add('GET', re.compile(_PULL + '$'), 'handle_pull_get', query=True)
ROUTES.add('GET', re.compile(_PULL + r'/checks/(\d{1,20})/log$'), 'handle_pull_check_log', query=True)
ROUTES.add('GET', re.compile(_PULL + '/files$'), 'handle_pull_files', query=True)
ROUTES.add('GET', re.compile(_PULL + '/comments$'), 'handle_pull_comments', query=True)
ROUTES.add('GET', re.compile(_PULL + '/fix$'), 'handle_pull_fix', query=True)
ROUTES.add('POST', re.compile(_PULL + '/fix/build$'), 'handle_pull_fix_build')
ROUTES.add('POST', re.compile(_PULL + '/rerun$'), 'handle_pull_rerun')
ROUTES.add('POST', re.compile(_PULL + '/merge$'), 'handle_pull_merge')
