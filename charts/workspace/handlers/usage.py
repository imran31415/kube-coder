"""Usage limits: the HTTP surface of `usage_limits.py` (#1164).

    GET /api/usage-limits[?refresh=1]

One entry per provider: how much of its limit is used, when it resets, and
KubeCoder's own spend beside it. What each provider says and how it is read
lives in `usage_limits.py`; this module checks the caller, hands the reader
the workspace's keys and answers.

## Who may call it

The answer names the workspace's accounts and plans, and reading it spends
the owner's provider sign-ins, so a real identity is required:
`check_claude_auth(allow_none_mode=False)`. The unauthenticated read-only
public demo gets made-up numbers instead (`usage_limits.demo_payload`), with
no credential file read and no provider asked.

## Never a 500 for a missing file

The CI runner has no /home/dev. A missing credential file is
`not_connected`, and a spend scan that fails leaves `own_spend` empty: the
provider numbers are still worth sending.
"""

import logging
import os
import threading

import handlers
import usage_limits
from handlers.routing import RouteTable
from observability_logging import event
from poll_cache import StampedCache

try:
    import spend_attribution as _spend_attribution
except ImportError:                     # pragma: no cover - optional module
    _spend_attribution = None

_READER = None
_READER_LOCK = threading.Lock()
#: KubeCoder's own spend changes slowly and its scan reads every Build and
#: chat record: kept as long as a provider answer.
_SPEND = StampedCache('KC_USAGE_TTL', 300)


def key_for(var):
    """A provider key from Settings, else the pod's environment, else None."""
    srv = handlers.server
    try:
        stored = srv.ProviderKeysManager.env_overlay().get(var)
    except Exception:                                   # noqa: BLE001
        stored = None
    key = (stored or os.environ.get(var) or '').strip()
    return key or None


def reader():
    """The one `UsageReader`: one cache for every page and client."""
    global _READER
    with _READER_LOCK:
        if _READER is None:
            _READER = usage_limits.UsageReader(usage_limits.default_sources(key_for))
        return _READER


def _spend():
    """{assistant: {usd, tokens, runs}} over the last SPEND_DAYS days."""
    def compute():
        if _spend_attribution is None:
            return {}
        try:
            return usage_limits.spend_by_assistant(_spend_attribution.collect_for_server(
                handlers.server, days=usage_limits.SPEND_DAYS, item_limit=1))
        except Exception:                               # noqa: BLE001
            event('workspace', 'usage.spend_failed', logging.WARNING, exc_info=True)
            return {}
    return _SPEND.get_or_compute(compute)


class UsageRoutes:
    """BrowserHandler methods backing `ROUTES`."""

    def handle_usage_limits(self, query):
        """Every provider's usage. `?refresh=1` re-reads the providers whose
        answer is at least a minute old; the rest come from the cache."""
        if handlers.server._public_mode_active():
            self.send_json(usage_limits.demo_payload())
            return
        if not self.check_claude_auth(allow_none_mode=False):
            self.send_json({'error': 'Unauthorized'}, 401)
            return
        refresh = (query.get('refresh') or [''])[0] == '1'
        rd = reader()
        entries = rd.read(refresh=refresh)
        usage_limits.add_own_spend(entries, _spend())
        self.send_json(usage_limits.payload(entries, rd.next_refresh_in()))


ROUTES = RouteTable()
ROUTES.add('GET', '/api/usage-limits', 'handle_usage_limits', query=True)
