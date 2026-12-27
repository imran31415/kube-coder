"""GitHub publishing transport. Credentials are read anew for each stage."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from publish_git import PublishError, git, text

_RUN = subprocess.run
_REPO = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
_FACTORY_START = '<!-- kc-factory:start -->'
_FACTORY_END = '<!-- kc-factory:end -->'


def merge_pr_body(existing_body, new_body):
    """Merge an updated PR body while preserving human-authored text (#1070).

    When `new_body` is marker-bounded (`<!-- kc-factory:start -->` ...
    `<!-- kc-factory:end -->`), only the marked section in `existing_body` is
    replaced; any text a person added before or after the markers stays intact.
    If the existing PR description has text without markers (e.g. edited by
    hand), that text is never overwritten — the marked Factory block is
    appended below it instead.
    """
    existing = existing_body or ''
    incoming = (new_body or '').strip()
    if not incoming:
        return existing
    if _FACTORY_START in existing and _FACTORY_END in existing:
        start = existing.index(_FACTORY_START)
        end = existing.index(_FACTORY_END, start)
        return existing[:start] + incoming + existing[end + len(_FACTORY_END):]
    if not existing.strip():
        return incoming
    if _FACTORY_START in incoming and _FACTORY_END in incoming:
        return f'{existing.rstrip()}\n\n{incoming}'
    return existing


def repository(url):
    m = re.fullmatch(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^\s?#]+?)(?:\.git)?/?', url)
    if not m or not _REPO.fullmatch(m[1]) or '..' in m[1].split('/'):
        raise PublishError('destination_required', 'Choose a GitHub remote without embedded credentials.')
    return m[1]


def resolve_workspace_github_auth(
    mode_file='/home/dev/.credentials/.github-auth-mode',
    token_file='/home/dev/.credentials/.github-token',
    home='/home/dev',
):
    """Resolve the workspace's active GitHub auth mode and token (#1069).

    Shared by PR publishing (`GitHub.credentials`) and GitHub Issues boards
    (`BoardsManager._credential_for('@workspace-github')`) so issues and PRs
    always authenticate as the same account.

    Returns `(mode, token, error)` where `error` is None when a non-empty
    token was resolved.
    """
    try:
        mode = Path(mode_file).read_text().strip()
    except OSError:
        mode = 'app'
    mode = 'personal' if mode == 'personal' else 'app'
    if mode == 'app':
        try:
            token = Path(token_file).read_text().strip()
        except OSError:
            token = ''
        if not token:
            return (
                mode,
                '',
                'The workspace GitHub App token is unavailable — connect GitHub '
                'in Settings → GitHub & SSH first (or switch to Personal login).',
            )
        return mode, token, None

    env = {
        k: v for k, v in os.environ.items()
        if k not in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_HOST')
    }
    env['HOME'] = home
    try:
        r = _RUN(
            ['gh', 'auth', 'token', '--hostname', 'github.com'],
            env=env, capture_output=True, text=True, timeout=10,
        )
        token = r.stdout.strip() if r.returncode == 0 else ''
    except (OSError, subprocess.TimeoutExpired):
        token = ''
    if not token:
        return (
            mode,
            '',
            'GitHub is not connected — sign in with your personal GitHub '
            'account in Settings → GitHub & SSH first.',
        )
    return mode, token, None


def _retry_after(headers):
    """Seconds GitHub asked us to wait before the next request, or None.

    `Retry-After` (secondary rate limits) wins; otherwise the primary limit's
    `X-RateLimit-Reset` epoch when the remaining count is zero."""
    value = str(headers.get('Retry-After') or '').strip()
    if value.isdigit():
        return int(value)
    reset = str(headers.get('X-RateLimit-Reset') or '').strip()
    if headers.get('X-RateLimit-Remaining') == '0' and reset.isdigit():
        return max(0, int(reset) - int(time.time()))
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Hands a redirect back to the caller instead of following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _refused(e):
    """The `PublishError` for a 401, 403 or 429 answer: out of quota, or not
    allowed."""
    limited = e.code == 429 or e.headers.get('Retry-After') or e.headers.get('X-RateLimit-Remaining') == '0'
    err = PublishError('rate_limited' if limited else 'permission_denied',
                       'GitHub rate limit reached; retry later.' if limited else
                       'GitHub access was refused. Check the selected account and repository permissions.', 403)
    if limited:
        err.retry_after = _retry_after(e.headers)
    return err


class GitHub:
    def __init__(self, mode_file='/home/dev/.credentials/.github-auth-mode',
                 token_file='/home/dev/.credentials/.github-token', home='/home/dev'):
        self.mode_file, self.token_file, self.home = mode_file, token_file, home

    def credentials(self):
        mode, token, _err = resolve_workspace_github_auth(
            mode_file=self.mode_file, token_file=self.token_file, home=self.home,
        )
        if not token:
            raise PublishError('auth_required', 'Connect GitHub in Settings before publishing.', 403)
        return mode, token

    def request(self, path, body=None, method=None):
        _, token = self.credentials()
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request('https://api.github.com/' + path, data=data,
                                     method=method,
                                     headers={'Authorization': 'Bearer ' + token,
                                              'Accept': 'application/vnd.github+json',
                                              'Content-Type': 'application/json',
                                              'User-Agent': 'kube-coder-publishing'})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
            # Some writes (starting a run again) answer with no body at all.
            return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 429):
                raise _refused(e) from e
            if e.code in (405, 409):
                msg = ''
                try:
                    payload = json.loads(e.read().decode('utf-8', errors='replace'))
                    if isinstance(payload, dict):
                        msg = str(payload.get('message') or '')
                except (OSError, ValueError):
                    msg = ''
                raise PublishError('merge_conflict',
                                   msg or 'GitHub refused to merge this PR (conflict, checks pending, or head moved).',
                                   409) from e
            raise PublishError('github_validation' if e.code == 422 else 'github_unavailable',
                               'GitHub could not complete the request. Retry will check for an existing PR.', 503) from e
        except (OSError, ValueError) as e:
            raise PublishError('github_unavailable', 'GitHub is unreachable; retry will check what succeeded.', 503) from e

    def request_text(self, path, limit):
        """Download a text file the API hands out through a redirect, such as
        a job log. Returns `(text, cut)`; `cut` is True when the file is
        longer than `limit` bytes and only its start was read.

        The API answers with a short-lived link on another host. That link is
        fetched WITHOUT the token: left to itself, urllib would forward the
        Authorization header to a host that has no business seeing it.
        A missing file is `log_unavailable`."""
        _, token = self.credentials()
        agent = {'User-Agent': 'kube-coder-publishing'}
        req = urllib.request.Request('https://api.github.com/' + path, headers={
            **agent, 'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json'})
        try:
            try:
                with urllib.request.build_opener(_NoRedirect).open(req, timeout=30) as r:
                    raw = r.read(limit + 1)
            except urllib.error.HTTPError as e:
                link = e.headers.get('Location') or ''
                if e.code not in (301, 302, 303, 307, 308) or not link.startswith('https://'):
                    raise
                with urllib.request.urlopen(urllib.request.Request(link, headers=agent), timeout=30) as r:
                    raw = r.read(limit + 1)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 429):
                raise _refused(e) from e
            if e.code in (404, 410):
                raise PublishError('log_unavailable', 'GitHub has no log for this check.', 404) from e
            raise PublishError('github_unavailable', 'GitHub could not send the file.', 503) from e
        except (OSError, ValueError) as e:
            raise PublishError('github_unavailable', 'GitHub is unreachable.', 503) from e
        return raw[:limit].decode('utf-8', errors='replace'), len(raw) > limit

    def graphql(self, query, variables):
        """Run one GraphQL query. Returns `(data, errors)`.

        GraphQL answers HTTP 200 even when it refuses part of a query, so the
        caller gets the error list too and decides what a missing field means.
        """
        res = self.request('graphql', {'query': query, 'variables': variables})
        if not isinstance(res, dict):
            raise PublishError('github_unavailable', 'GitHub sent an unreadable answer.', 503)
        data, errors = res.get('data'), res.get('errors') or []
        if data is None and not errors:
            raise PublishError('github_unavailable', 'GitHub sent an empty answer.', 503)
        return data or {}, errors

    def identity(self):
        mode, _ = self.credentials()
        if mode == 'personal':
            return 'personal:' + str(self.request('user')['id'])
        # Installation tokens do not support GET /user. The managed App identity
        # is configured independently of its hourly rotating token.
        app, installation = os.environ.get('GITHUB_APP_ID'), os.environ.get('GITHUB_APP_INSTALLATION_ID')
        if not app or not installation:
            raise PublishError('auth_required', 'The GitHub App installation identity is unavailable.', 403)
        return 'app:' + app + ':' + installation

    def git_env(self):
        _, token = self.credentials()
        auth = base64.b64encode(('x-access-token:' + token).encode()).decode()
        return {'HOME': self.home, 'GIT_CONFIG_COUNT': '3',
                'GIT_CONFIG_KEY_0': 'http.https://github.com/.extraheader', 'GIT_CONFIG_VALUE_0': '',
                'GIT_CONFIG_KEY_1': 'http.https://github.com/.extraheader',
                'GIT_CONFIG_VALUE_1': 'AUTHORIZATION: basic ' + auth,
                'GIT_CONFIG_KEY_2': 'credential.helper', 'GIT_CONFIG_VALUE_2': ''}

    def resolve(self, meta, selection=None):
        wt = meta['worktree']
        path, branch = wt['path'], wt['branch']
        remotes = {}
        for name in text(path, 'remote').splitlines():
            try:
                remotes[name] = repository(text(path, 'remote', 'get-url', '--push', name))
            except PublishError:
                continue
        if not remotes:
            raise PublishError('destination_required', 'Add a GitHub remote to this project first.')
        selection = selection or {}
        selected = selection.get('remote') or text(path, 'config', f'branch.{branch}.pushRemote', check=False) or text(path, 'config', 'remote.pushDefault', check=False)
        if not selected:
            selected = next(iter(remotes)) if len(remotes) == 1 else ('fork' if 'fork' in remotes else '')
        if selected not in remotes:
            raise PublishError('destination_required', 'Select a push remote: ' + ', '.join(remotes))
        head = self.request('repos/' + remotes[selected])
        base_name = selection.get('base_repo') or ((head.get('parent') or {}).get('full_name')) or head['full_name']
        allowed = set(remotes.values()) | {head['full_name'], (head.get('parent') or {}).get('full_name')}
        if base_name not in allowed:
            raise PublishError('destination_required', 'The base must be a configured repository or fork parent.', 400)
        base = self.request('repos/' + base_name)
        if head.get('archived') or base.get('archived'):
            raise PublishError('permission_denied', 'Archived repositories cannot be published.', 403)
        if head.get('permissions', {}).get('push') is False:
            raise PublishError('permission_denied', 'Choose a configured fork or account with push access.', 403)
        ref = selection.get('base_branch') or wt.get('base_ref') or base['default_branch']
        for prefix in ('refs/remotes/', 'refs/heads/'):
            if ref.startswith(prefix):
                ref = ref[len(prefix):]
        for name in remotes:
            if ref.startswith(name + '/'):
                ref = ref[len(name) + 1:]
                break
        if ref == 'HEAD' or re.fullmatch(r'[0-9a-f]{40,64}', ref):
            ref = base['default_branch']
        if git(path, 'check-ref-format', 'refs/heads/' + ref, check=False).returncode:
            raise PublishError('destination_required', 'Choose a valid base branch.', 400)
        if base['full_name'].lower() == head['full_name'].lower() and ref == branch:
            raise PublishError('destination_required', 'The PR base cannot be the Build branch.')
        base_info = self.request('repos/' + base['full_name'] + '/branches/' + urllib.parse.quote(ref, safe=''))
        sha = base_info['commit']['sha']
        git(path, 'fetch', '--no-tags', 'https://github.com/' + base['full_name'] + '.git',
            'refs/heads/' + ref, env=self.git_env(), timeout=120)
        return {'head_repo': head['full_name'], 'head_repo_id': head['id'],
                'head_branch': branch, 'base_repo': base['full_name'], 'base_repo_id': base['id'],
                'base_branch': ref, 'base_sha': sha, 'remote': selected,
                'push_url': 'https://github.com/' + head['full_name'] + '.git',
                'identity': self.identity()}

    def find(self, destination):
        d = destination
        query = urllib.parse.urlencode({'state': 'all', 'head': d['head_repo'].split('/')[0] + ':' + d['head_branch'],
                                        'base': d['base_branch'], 'per_page': 100, 'sort': 'created', 'direction': 'desc'})
        rows = self.request('repos/' + d['base_repo'] + '/pulls?' + query)
        for row in rows:
            if ((row.get('head', {}).get('repo') or {}).get('id') == d['head_repo_id']
                    and row['head']['ref'] == d['head_branch'] and row['base']['ref'] == d['base_branch']):
                return row
        return None

    def publish(self, destination, operation):
        d = destination
        row = self.find(d)
        existed = row is not None
        if row and row['state'] != 'open':
            raise PublishError('pr_closed', 'This branch already has a closed or merged PR. Start a new Build branch for new work.')
        if row is None:
            body = {'head': d['head_repo'].split('/')[0] + ':' + d['head_branch'],
                    'head_repo': d['head_repo'].split('/')[1], 'base': d['base_branch'],
                    'title': operation['title'], 'body': operation['body'], 'draft': operation['draft']}
            try:
                row = self.request('repos/' + d['base_repo'] + '/pulls', body)
            except PublishError:
                row = self.find(d)
                if row is None:
                    raise
        row = self.request('repos/' + d['base_repo'] + '/pulls/' + str(row['number']))
        if existed:
            patch = {}
            new_title = (operation.get('title') or '').strip()
            if new_title and new_title != (row.get('title') or ''):
                patch['title'] = new_title
            if operation.get('body') is not None:
                merged_body = merge_pr_body(row.get('body') or '', operation.get('body') or '')
                if merged_body != (row.get('body') or ''):
                    patch['body'] = merged_body
            if patch:
                row = self.request(
                    'repos/' + d['base_repo'] + '/pulls/' + str(row['number']),
                    patch, method='PATCH',
                )
        if (row['head']['sha'] != operation['commit_sha'] or
                (row['head'].get('repo') or {}).get('id') != d['head_repo_id'] or
                row['head']['ref'] != d['head_branch'] or row['base']['ref'] != d['base_branch'] or
                (row['base'].get('repo') or {}).get('id') != d['base_repo_id']):
            raise PublishError('remote_diverged', 'The PR head changed; review the remote branch.')
        return {'number': row['number'], 'url': row['html_url'], 'state': row['state'],
                'draft': row['draft'], 'head_sha': row['head']['sha'], 'repo': d['base_repo']}

    def pr_status(self, repo, number):
        """Read current PR state & head SHA for review/merge guards (#1031)."""
        if not _REPO.fullmatch(str(repo or '')):
            raise PublishError('invalid', 'Invalid GitHub repository.', 400)
        row = self.request(f'repos/{repo}/pulls/{int(number)}')
        return {
            'number': row['number'],
            'url': row.get('html_url') or '',
            'repo': repo,
            'state': row.get('state') or 'open',
            'draft': bool(row.get('draft')),
            'merged': bool(row.get('merged')),
            'head_sha': (row.get('head') or {}).get('sha') or '',
            'node_id': row.get('node_id') or '',
            'mergeable': row.get('mergeable'),
            'mergeable_state': row.get('mergeable_state') or '',
        }

    def mark_ready(self, repo, number, node_id=''):
        """Transition a draft PR to ready-for-review via GitHub GraphQL (#1031)."""
        if not node_id:
            node_id = self.pr_status(repo, number).get('node_id') or ''
        if not node_id:
            raise PublishError('github_unavailable', 'Could not resolve PR node_id to mark ready.', 503)
        res = self.request('graphql', {
            'query': 'mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } } }',
            'variables': {'id': node_id},
        })
        if isinstance(res, dict) and res.get('errors'):
            raise PublishError('merge_conflict', str(res['errors'][0].get('message') or 'Could not mark draft PR ready.'), 409)
        return res

    def merge_pr(self, repo, number, *, head_sha, method='squash',
                 commit_title=None, undraft=True):
        """Merge a PR guarded by exact `head_sha` (#1031)."""
        if method not in ('squash', 'merge', 'rebase'):
            raise PublishError('invalid', 'merge_method must be squash, merge, or rebase.', 400)
        if not head_sha:
            raise PublishError('invalid', 'head_sha is required to merge safely.', 400)
        info = self.pr_status(repo, number)
        if info['merged']:
            return {'merged': True, 'sha': info['head_sha'], 'already_merged': True, 'message': 'already merged'}
        if info['state'] != 'open':
            raise PublishError('pr_closed', f'PR #{number} is {info["state"]} and cannot be merged.', 409)
        if info['head_sha'] != head_sha:
            raise PublishError('stale', 'The PR head commit changed since it was reviewed.', 409)
        if info['draft'] and undraft:
            self.mark_ready(repo, number, node_id=info.get('node_id') or '')
        elif info['draft']:
            # The caller asked to leave a draft alone; GitHub would refuse
            # the merge anyway, so say why before asking.
            raise PublishError('draft', f'PR #{number} is a draft.', 409)
        body = {'sha': head_sha, 'merge_method': method}
        if commit_title:
            body['commit_title'] = str(commit_title)[:256]
        res = self.request(f'repos/{repo}/pulls/{int(number)}/merge', body, method='PUT')
        return {
            'merged': bool(res.get('merged')),
            'sha': res.get('sha') or head_sha,
            'already_merged': False,
            'message': res.get('message') or '',
        }
