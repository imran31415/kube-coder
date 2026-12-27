"""The two things the Pull requests page changes on GitHub: run the failed
checks again, and merge.

Both act on what the page last showed. Running again needs the failed checks'
workflow runs, which their links name. Merging is guarded by the head commit
the user was looking at, so a pull request that moved in the meantime is
refused instead of merged unseen.
"""

import logging
import re

from observability_logging import event
from publish_git import PublishError

MERGE_METHODS = ('squash', 'merge', 'rebase')

#: A GitHub Actions check links to `<repository>/actions/runs/<run>/job/<job>`.
#: Any other check (an outside service) has no run GitHub can start again.
_RUN = re.compile(r'(\d+)(?:/|$)')


def failed_runs(pull):
    """The workflow runs behind the failed checks, each once, in order.

    A check's link is written by whoever reports the check, so only a link
    into this pull request's own repository names a run."""
    prefix = f"https://github.com/{pull['repo']}/actions/runs/".lower()
    runs = []
    for check in pull['checks']['items']:
        url = check['url'] or ''        # None when the link was not a web address
        if check['state'] != 'failed' or not url.lower().startswith(prefix):
            continue
        found = _RUN.match(url, len(prefix))
        if found and found[1] not in runs:
            runs.append(found[1])
    return runs


def rerun_failed(github, pull):
    """Start the failed jobs of every failed run again →
    `{'started', 'total'}`.

    Every run is tried, so one GitHub refuses does not leave the ones after
    it unstarted. With none started, the first refusal is raised: nothing
    changed, and the caller says why."""
    runs = failed_runs(pull)
    if not runs:
        raise PublishError('rerun_unavailable', 'No failed check here can be run again.', 409)
    started, refused = 0, []
    for run in runs:
        try:
            github.request(f"repos/{pull['repo']}/actions/runs/{run}/rerun-failed-jobs",
                           {}, method='POST')
            started += 1
        except PublishError as e:
            refused.append(e)
            event('workspace', 'pulls.rerun_refused', logging.WARNING, repo=pull['repo'],
                  number=pull['number'], run=run, code=e.code)
    event('workspace', 'pulls.rerun', logging.INFO, repo=pull['repo'],
          number=pull['number'], runs=len(runs), started=started)
    if not started:
        raise refused[0]
    return {'started': started, 'total': len(runs)}


def merge(github, repo, number, head_sha, method):
    """Merge, only if the head commit is still `head_sha`. A draft is
    refused (`draft`), never marked ready on the way: the author said "not
    yet", and a button on a list is no answer to that."""
    if method not in MERGE_METHODS or not isinstance(head_sha, str) or not head_sha:
        raise PublishError('invalid', 'A merge needs a method and a head commit.', 400)
    result = github.merge_pr(repo, number, head_sha=head_sha, method=method,
                             undraft=False)
    if not result.get('merged'):
        raise PublishError('merge_conflict', result.get('message') or 'not merged', 409)
    event('workspace', 'pulls.merged', logging.INFO, repo=repo, number=number,
          method=method, already=bool(result.get('already_merged')))
