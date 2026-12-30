"""The Pull requests page: which pull requests to show, and in what groups.

`github_pulls` knows how to read GitHub. This module knows which pull requests
this workspace cares about:

  * `ours`: the ones a Build or a Factory item opened. They are found in what
    KubeCoder already stores, so each one links back to where it came from.
  * `all`: every open pull request of those repositories and of the
    repositories the projects point at.

One GitHub request per repository, run side by side. A repository that fails
does not empty the page: the others still show, and the answer carries one
short `error` to put above them.
"""

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import build_publish
import github_pulls
from observability_logging import event
from publish_git import PublishError

SCOPES = ('ours', 'all')

#: How many repositories one list reads. Each is a GitHub request.
MAX_REPOS = 8

#: `owner/name`, where neither part is `.` or `..`.
_REPO = re.compile(r'^(?!\.{1,2}/)[A-Za-z0-9_.-]+/(?!\.{1,2}$)[A-Za-z0-9_.-]+$')
_TITLE_LENGTH = 120


def _key(repo, number):
    return repo.lower(), int(number)


def _usable(pr):
    """True for a stored pull request record that names a repository and a
    number. Older records, and ones saved mid-failure, may not."""
    return (isinstance(pr, dict) and isinstance(pr.get('number'), int)
            and isinstance(pr.get('repo'), str) and bool(_REPO.fullmatch(pr['repo'])))


def _finished(pr):
    """True when the stored record already says merged or closed. Such a
    pull request is not read for the list: it would only take a place that
    an open one needs. (A stored `open` may be out of date; the reader
    learns that from GitHub.)"""
    return pr.get('merged') is True or str(pr.get('state') or '').lower() in ('closed', 'merged')


def _origin(kind, pr, **fields):
    origin = {'kind': kind, 'repo': pr['repo'], 'number': pr['number'], **fields}
    if _finished(pr):
        origin['closed'] = True
    return origin


def build_origins(publish_root, read_meta):
    """Pull requests opened from a Build → `{(repo, number): origin}`.

    `task_id` is empty when the Build has since been deleted: the pull request
    is still ours, there is just nothing left to link to."""
    out = {}
    for path in Path(publish_root).glob('*/state.json'):
        try:
            pr = build_publish.read(path).get('pr')
        except PublishError:
            continue        # that Build's own panel reports its unreadable state
        if not _usable(pr):
            continue
        task_id = path.parent.name
        meta = read_meta(task_id)
        title = (meta or {}).get('name') or (meta or {}).get('prompt') or ''
        out[_key(pr['repo'], pr['number'])] = _origin(
            'build', pr, task_id=task_id if meta else '', title=str(title)[:_TITLE_LENGTH])
    return out


def factory_origins(boards, records):
    """Pull requests opened for a Factory item → `{(repo, number): origin}`."""
    out = {}
    for board in boards():
        for record in records(board['id']):
            pr = record.get('pr')
            if not _usable(pr):
                continue
            out[_key(pr['repo'], pr['number'])] = _origin(
                'factory', pr, board_id=board['id'], item_id=str(record.get('item_id') or ''),
                title=str(record.get('item_title') or '')[:_TITLE_LENGTH])
    return out


def project_repos(projects):
    """The `owner/name` of every project that has one, in the given order."""
    return [p['repo'] for p in projects
            if isinstance(p.get('repo'), str) and _REPO.fullmatch(p['repo'])]


def _distinct(repos):
    """First spelling of each repository, at most `MAX_REPOS` of them."""
    seen = {}
    for repo in repos:
        seen.setdefault(repo.lower(), repo)
    return list(seen.values())[:MAX_REPOS]


def _read_repo(read, repo):
    """`(answer, None)`, or `(None, code)` when the repository cannot be read
    and there is no earlier answer to show instead."""
    try:
        return read(repo), None
    except PublishError as e:
        return None, e.code
    except Exception:                                    # noqa: BLE001
        # One repository must never take the whole page down with it.
        event('workspace', 'pulls.list_failed', logging.ERROR, repo=repo, exc_info=True)
        return None, 'github_unavailable'


def _list_error(code, repo):
    """`{code, message, action}` worded for a list: a refusal names the
    repository, because there is no single pull request to point at."""
    err = github_pulls.user_error(code)
    if err['code'] == 'permission_denied':
        return {**err, 'message': f'GitHub did not allow reading {repo}.', 'action': ''}
    return err


def build_list(reader, origins, extra_repos, scope, fresh=False):
    """The list page's answer for `scope` (one of `SCOPES`).

    `origins` is `{(repo, number): origin}` for the pull requests KubeCoder
    opened; `extra_repos` are further repositories to include under `all`."""
    # Only the ones that may still be open are read; `opened` keeps every
    # repository KubeCoder opened a pull request in, for the error rule below.
    numbers, opened = {}, {origin['repo'].lower() for origin in origins.values()}
    for origin in origins.values():
        if not origin.get('closed'):
            numbers.setdefault(origin['repo'].lower(), []).append(origin['number'])
    if scope == 'ours':
        repos = _distinct(origin['repo'] for origin in origins.values()
                          if origin['repo'].lower() in numbers)

        def read(repo):
            return reader.pulls(repo, numbers[repo.lower()], fresh)
    else:
        repos = _distinct([*(origin['repo'] for origin in origins.values()), *extra_repos])

        def read(repo):
            return reader.open_pulls(repo, fresh)

    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(pool.map(lambda repo: _read_repo(read, repo), repos))

    pulls, more, stale, error = [], {}, False, None
    for repo, (answer, code) in zip(repos, answers):
        if answer is None:
            # A project's remote may be on another git host, or be a
            # repository this login cannot see. GitHub answers both the same
            # way and neither is an error to show. A repository KubeCoder
            # opened a pull request in is on GitHub, so there it is one.
            if code != 'permission_denied' or repo.lower() in opened:
                error = error or _list_error(code, repo)
            continue
        more[repo] = answer['more']
        stale = stale or bool(answer.get('stale'))
        error = error or answer.get('error')
        for pull in answer['pulls']:
            if pull['state'] == 'open':
                pulls.append({**pull, 'origin': origins.get(_key(pull['repo'], pull['number']))})
    return {'scope': scope, 'groups': github_pulls.group_pulls(pulls),
            'total': len(pulls), 'more': sum(more.values()), 'more_by_repo': more,
            'repos': list(more),
            'stale': stale, 'error': error}
