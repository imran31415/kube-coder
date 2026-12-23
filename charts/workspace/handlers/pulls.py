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

import re
import threading

import github_pulls
import handlers
import pull_list
from handlers.routing import RouteTable
from publish_git import PublishError

_STATUS = {'not_found': 404, 'invalid': 400}

_READER = None
_READER_LOCK = threading.Lock()


def reader():
    """The one `PullReader`, sharing the publisher's GitHub login."""
    global _READER
    with _READER_LOCK:
        if _READER is None:
            _READER = github_pulls.PullReader(handlers.server.build_publisher().github)
        return _READER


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

    def handle_pull_get(self, query, owner, name, number):
        """One pull request with its checks. `?fresh=1` skips the cache; the
        Retry button sends it."""
        if not self._pulls_guard():
            return
        number = int(number)
        if number < 1:
            self._send_pull_error('invalid')
            return
        fresh = (query.get('fresh') or [''])[0] == '1'
        try:
            pull = reader().get(f'{owner}/{name}', number, fresh=fresh)
        except PublishError as e:
            self._send_pull_error(e.code)
            return
        self.send_json(pull)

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
        srv = handlers.server
        # A Factory pull request is also in the Build store; the Factory
        # origin is the more useful link, so it is merged in last.
        origins = {
            **pull_list.build_origins(srv.build_publisher().root,
                                      srv.ClaudeTaskManager.read_meta),
            **pull_list.factory_origins(srv.BoardsManager.list_boards,
                                        srv.BoardReviewManager.list_records),
        }
        repos = pull_list.project_repos(srv.ProjectsManager.list_projects())
        fresh = (query.get('fresh') or [''])[0] == '1'
        self.send_json(pull_list.build_list(reader(), origins, repos, scope, fresh))


ROUTES = RouteTable()

#: GitHub's own rule for an owner or repository name. `.` and `..` cannot be
#: repositories, and refusing them here keeps them out of every later path.
_NAME = r'(?!\.{1,2}/)([A-Za-z0-9_.-]{1,100})'

ROUTES.add('GET', '/api/pulls', 'handle_pull_list', query=True)
ROUTES.add('GET', re.compile(rf'^/api/pulls/{_NAME}/{_NAME}/(\d{{1,9}})$'),
           'handle_pull_get', query=True)
