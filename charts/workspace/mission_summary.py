"""How many agents wait on a person, without assembling the whole queue.

The Factory page lists the workspace overview beside its sources and badges
it with the number of agents waiting on you. The overview's own queue
(`mission_control.missioncontrol_queue`) is the wrong source for that badge
on the source view: it reconciles every task, lists every chat thread and
runs one `tmux capture-pane` per waiting task, and the page asked for it on
nearly every task event.

This answers the same count from what is already on disk. The background
`TaskReconciler` keeps each task.json's `status` and `waiting_reason`
current, so this reads them and nothing else: no tmux, no chat listing.
Chats are never `waiting` in the queue, so they are not read either.

One difference from the queue: a capture there can turn an `idle` reason
into `question` for that response only (`_apply_detected_prompt`), so for
up to one reconciler pass the queue may count one more than this does.
"""

import os

import poll_cache
from task_manager import ClaudeTaskManager

WAITING_STATUS = 'waiting-for-input'


def _row(meta):
    """`(waiting, needs_you)` for one task.json; the reason decides the second,
    as in the queue's pulse. A missing reason counts as needing you: unknown
    must never read as "nothing for you here"."""
    if not isinstance(meta, dict) or meta.get('status') != WAITING_STATUS:
        return (False, False)
    return (True, meta.get('waiting_reason') != 'idle')


#: task.json files parsed once per version, reduced to `_row`.
_FILES = poll_cache.ParsedFileCache(_row)

#: One answer shared by every tab asking within the TTL.
_CACHE = poll_cache.StampedCache('KC_MISSION_SUMMARY_TTL', 3)


def _tasks_dir():
    return ClaudeTaskManager.TASKS_DIR


def compute(tasks_dir=None):
    """The counts, read from `tasks_dir` now. A missing directory is no
    tasks, not an error: the CI runner has no /home/dev."""
    tasks_dir = tasks_dir or _tasks_dir()
    try:
        entries = os.listdir(tasks_dir)
    except OSError:
        entries = []
    paths = [os.path.join(tasks_dir, e, 'task.json') for e in entries]
    rows = [r for r in map(_FILES.get, paths) if r is not None]
    _FILES.retain(paths)
    return {
        'waiting': sum(1 for waiting, _ in rows if waiting),
        'needs_you': sum(1 for waiting, needs in rows if waiting and needs),
    }


def summary():
    """The cached counts. Keyed on the tasks directory, so a different one
    (a test, a reconfigured server) never gets another's answer."""
    tasks_dir = _tasks_dir()
    return _CACHE.get_or_compute(lambda: compute(tasks_dir), fingerprint=tasks_dir)
