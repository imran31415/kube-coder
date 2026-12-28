"""How much of each provider's limit is used, and when it resets (#1164).

KubeCoder tracks its OWN token spend (`token_usage`, `spend_attribution`).
This module asks the other side: the provider's view of the account the
agents run on. One adapter per provider, each answering the same shape:

    {provider, label, state, plan, checked_at, windows[], balances[],
     own_spend, source, as_of, message, locked, in_use, console_url}

`state` is one of:

* ``ok`` - the provider answered and the numbers are its own.
* ``not_connected`` - no sign-in or key for it in this workspace.
* ``unsupported`` - connected, but the provider has no usage API for this
  kind of account. `own_spend` (KubeCoder's estimate) is all there is.
* ``stale`` - a sign-in exists but cannot be used without refreshing it,
  which this module never does (see below), or the last numbers are from
  before a window reset.
* ``error`` - the provider did not answer, or refused.
* ``pending`` - another request is reading this provider right now and
  there is no earlier answer to show; the next read has one.

## Sources, probed 2026-12-28

* **Claude subscription**: ``GET https://api.anthropic.com/api/oauth/usage``
  with the Claude Code OAuth access token and ``anthropic-beta:
  oauth-2025-04-20`` (the endpoint Claude Code's ``/usage`` reads).
  Undocumented: only the windows in `CLAUDE_WINDOWS` and `extra_usage` are
  read, every other key is ignored, and a missing or renamed field means
  "not available", never an error.
* **Codex / ChatGPT plan**: the Codex CLI records ``rate_limits`` in the
  ``token_count`` events of its session rollouts
  (``$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl``). No network: the
  numbers are as of the last Codex run.
* **OpenRouter**: ``GET /api/v1/key`` and ``GET /api/v1/credits``.
* **DeepSeek**: ``GET /user/balance``.
* **Anthropic API key, Gemini**: no usage API. KubeCoder's own estimate.

## Rules every adapter keeps

* **Never refresh an OAuth token.** A refresh from the server would rotate
  the refresh token under the running CLI and can sign it out. An expired
  access token is ``stale``, with no request made.
* **Secrets stay here.** No token or key reaches a response, a log line or
  an event. Failure messages are fixed text, never the provider's body (some
  echo the key back).
* **Short and isolated.** Every request has a 5 s timeout; adapters run side
  by side, and one that fails or hangs never fails the others.
* **Cached.** Each answer is kept 5 minutes (`KC_USAGE_TTL`). ``refresh``
  re-reads a provider at most once a minute (`KC_USAGE_REFRESH_MIN`), so a
  page left open never hammers a rate-limited, partly undocumented endpoint.

Standard library only. Nothing here imports server; the handler passes in
the key lookup and the spend reader.
"""

import concurrent.futures
import glob
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from observability_logging import event
from poll_cache import env_seconds

PROVIDERS = ('claude', 'anthropic_api', 'codex', 'openrouter', 'deepseek', 'gemini')

LABELS = {
    'claude': 'Claude subscription',
    'anthropic_api': 'Anthropic API key',
    'codex': 'Codex (ChatGPT plan)',
    'openrouter': 'OpenRouter',
    'deepseek': 'DeepSeek',
    'gemini': 'Gemini API key',
}

#: Which assistants spend each provider's limit. Drives `own_spend` and
#: `in_use` (an assistant of a recent Build or chat).
#: Claude runs (and LibreFang's, through Claude Code) belong to exactly one
#: card: the API key's when ANTHROPIC_API_KEY is set, since Claude Code then
#: bills the key, else the subscription's. See `_owners`.
CLAUDE_RUNS = ('claude', 'librefang')
ASSISTANTS = {
    'claude': CLAUDE_RUNS,
    'anthropic_api': CLAUDE_RUNS,
    'codex': ('codex',),
    'openrouter': ('opencode-openrouter', 'ante'),
    'deepseek': ('opencode-deepseek', 'deepseek-harness'),
    'gemini': ('antigravity',),
}

#: Where the user can see the provider's own numbers. Fixed strings.
CONSOLE_URLS = {
    'claude': 'https://claude.ai/settings/usage',
    'anthropic_api': 'https://console.anthropic.com/settings/usage',
    'codex': 'https://chatgpt.com/codex/settings/usage',
    'openrouter': 'https://openrouter.ai/settings/credits',
    'deepseek': 'https://platform.deepseek.com/usage',
    'gemini': 'https://aistudio.google.com/usage',
}

#: The Claude windows this module understands: key -> (name, scope, minutes).
CLAUDE_WINDOWS = (
    ('five_hour', '5-hour', 'all models', 300),
    ('seven_day', 'Weekly', 'all models', 10080),
    ('seven_day_opus', 'Weekly', 'Opus', 10080),
    ('seven_day_sonnet', 'Weekly', 'Sonnet', 10080),
)
#: Windows shown even when the provider sends null: an idle 5-hour window
#: says "no active session" rather than vanishing.
_ALWAYS_SHOWN = frozenset(('five_hour', 'seven_day'))

CLAUDE_USAGE_URL = 'https://api.anthropic.com/api/oauth/usage'
CLAUDE_BETA = 'oauth-2025-04-20'
OPENROUTER_KEY_URL = 'https://openrouter.ai/api/v1/key'
OPENROUTER_CREDITS_URL = 'https://openrouter.ai/api/v1/credits'
DEEPSEEK_BALANCE_URL = 'https://api.deepseek.com/user/balance'

TIMEOUT = 5.0
#: Spend shown beside the provider's numbers covers this many days.
SPEND_DAYS = 7
#: Rollout files read, newest first, looking for a `rate_limits` record.
CODEX_FILES = 5
#: Bytes read from the end of a rollout file. The last `token_count` record
#: is near the end; a whole multi-megabyte session is never read.
CODEX_TAIL = 512 * 1024
_UA = 'KubeCoder-usage/1'

MESSAGES = {
    'claude_not_connected': 'Sign in to Claude from Settings to see its limits.',
    'claude_stale': 'Open a Claude session to refresh the sign-in.',
    'claude_rejected': 'Anthropic did not accept the sign-in. Open a Claude session to sign in again.',
    'anthropic_api_unsupported': "Anthropic doesn't report remaining quota for API keys.",
    'codex_not_connected': 'Sign in to Codex (codex login) to see its limits.',
    'codex_no_limits': 'The last Codex run did not record its limits. They appear after the next run.',
    'codex_api_key': 'Codex is signed in with an API key, which has no plan limits.',
    'codex_reset': 'Every window has reset since the last Codex run. Run Codex to update.',
    'openrouter_rejected': 'OpenRouter did not accept the key. Check it in Settings.',
    'deepseek_rejected': 'DeepSeek did not accept the key. Check it in Settings.',
    'deepseek_unavailable': 'DeepSeek says the balance is too low to run agents.',
    'gemini_unsupported': "Google doesn't report usage for Gemini API keys.",
    'not_connected': 'No key for this provider in this workspace.',
    'busy': 'The provider is busy. Trying again in a few minutes.',
    'unreachable': 'Could not reach the provider.',
    'unreadable': 'The provider answered in a form KubeCoder does not understand.',
    'pending': 'Still asking the provider. Refresh in a moment.',
}


class ProviderError(Exception):
    """A provider read that failed. `code` picks a fixed message; nothing
    the provider sent is kept."""

    def __init__(self, code, status=None, retry_after=None):
        super().__init__(code)
        self.code = code
        self.status = status
        self.retry_after = retry_after


# -- small helpers -------------------------------------------------------------

def _iso(ts):
    """Epoch seconds -> ISO 8601 in UTC, or None."""
    if not isinstance(ts, (int, float)) or isinstance(ts, bool) or ts <= 0:
        return None
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace('+00:00', 'Z')
    except (OverflowError, OSError, ValueError):
        return None


def _parse_iso(v):
    """ISO 8601 string -> epoch seconds, or None."""
    if not isinstance(v, str) or not v:
        return None
    try:
        dt = datetime.fromisoformat(v.replace('Z', '+00:00'))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _num(v):
    """A finite number from a number or numeric string, else None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
    elif isinstance(v, str):
        try:
            f = float(v.strip())
        except ValueError:
            return None
    else:
        return None
    return f if f == f and f not in (float('inf'), float('-inf')) else None


def _pct(v):
    """A percentage rounded to one place, clamped at 0 (it may exceed 100)."""
    f = _num(v)
    return None if f is None else round(max(0.0, f), 1)


def _money(v):
    f = _num(v)
    return None if f is None else round(f, 4)


def _currency(v):
    return v.strip().upper()[:8] if isinstance(v, str) and v.strip() else 'USD'


def window_name(minutes):
    """'5-hour', 'Weekly', '30-day', ... for a window length in minutes."""
    if not isinstance(minutes, (int, float)) or isinstance(minutes, bool) or minutes <= 0:
        return 'Window'
    minutes = int(minutes)
    if minutes == 10080:
        return 'Weekly'
    if minutes % 1440 == 0:
        return f'{minutes // 1440}-day'
    if minutes % 60 == 0:
        return f'{minutes // 60}-hour'
    return f'{minutes}-minute'


def entry(provider, state, **kw):
    """One provider's answer in the shared shape."""
    out = {
        'provider': provider,
        'label': LABELS.get(provider, provider),
        'state': state,
        'plan': None,
        'checked_at': None,
        'windows': [],
        'balances': [],
        'own_spend': None,
        'source': None,
        'as_of': None,
        'message': '',
        'locked': False,
        'in_use': False,
        'console_url': CONSOLE_URLS.get(provider),
    }
    out.update(kw)
    return out


def _window(name, scope, used, resets_at, minutes=None, locked=False, note=''):
    return {'name': name, 'scope': scope, 'used_percent': used,
            'resets_at': resets_at, 'window_minutes': minutes,
            'locked': bool(locked), 'note': note}


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect. urllib would carry the Authorization header
    to whatever host the Location names (https -> http included), handing it
    the token or key, and then parse that host's body as the provider's
    answer. Returning None makes every 3xx an HTTPError instead."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


#: Built once. Everything else (proxies from the environment, TLS) is
#: urllib's default.
_OPENER = urllib.request.build_opener(_RefuseRedirects)


def _http_get(url, headers, timeout=TIMEOUT):
    """GET -> (status, parsed JSON or None, retry_after). Never raises for
    an HTTP status; raises ProviderError('unreachable') when no answer came.
    A redirect is answered as its own 3xx status, which every adapter reads
    as unreachable. The body of a non-2xx answer is never read: some
    providers echo the key."""
    req = urllib.request.Request(url, headers={'Accept': 'application/json',
                                               'User-Agent': _UA, **headers})
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read(1024 * 1024)
            status = resp.status
    except urllib.error.HTTPError as e:
        retry = _num(e.headers.get('Retry-After')) if e.headers else None
        e.close()
        return e.code, None, retry
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ProviderError('unreachable') from e
    try:
        return status, json.loads(raw.decode('utf-8')), None
    except (UnicodeDecodeError, ValueError):
        return status, None, None


def _check(status, body, rejected_code, retry_after=None):
    """Raise the ProviderError a non-200 (or unparseable) answer means."""
    if status in (401, 403):
        raise ProviderError(rejected_code, status)
    if status == 429:
        raise ProviderError('busy', status, retry_after)
    if status != 200:
        raise ProviderError('unreachable', status)
    if not isinstance(body, dict):
        raise ProviderError('unreadable', status)


def _read_json(path):
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# -- Claude subscription ---------------------------------------------------------

def _claude_plan(oauth):
    sub = oauth.get('subscriptionType')
    if not isinstance(sub, str) or not sub.strip():
        return None
    plan = sub.strip().replace('_', ' ').title()
    tier = oauth.get('rateLimitTier')
    if isinstance(tier, str):
        for mult in ('20x', '5x'):
            if tier.endswith('_' + mult):
                plan = f'{plan} {mult}'
                break
    return plan[:40]


def parse_claude_usage(body):
    """The windows and the extra-usage line from /api/oauth/usage. Only the
    keys in CLAUDE_WINDOWS and `extra_usage` are read."""
    windows = []
    for key, name, scope, minutes in CLAUDE_WINDOWS:
        w = body.get(key)
        if not isinstance(w, dict):
            if key in _ALWAYS_SHOWN:
                windows.append(_window(name, scope, None, None, minutes,
                                       note='No active session' if key == 'five_hour' else 'Not reported'))
            continue
        used = _pct(w.get('utilization_precise'))
        if used is None:
            used = _pct(w.get('utilization'))
        resets = _parse_iso(w.get('resets_at'))
        windows.append(_window(name, scope, used, _iso(resets), minutes,
                               locked=bool(w.get('locked_reason')),
                               note='' if used is not None else 'Not reported'))
    balances = []
    extra = body.get('extra_usage')
    if isinstance(extra, dict) and extra.get('is_enabled') is True:
        places = extra.get('decimal_places')
        places = int(places) if isinstance(places, int) and 0 <= places <= 4 else 2
        used = _num(extra.get('used_credits'))
        limit = _num(extra.get('monthly_limit'))
        if used is not None or limit is not None:
            balances.append({
                'label': 'Extra usage this month',
                'kind': 'used',
                'amount': None if used is None else round(used / 10 ** places, 2),
                'limit': None if limit is None else round(limit / 10 ** places, 2),
                'currency': _currency(extra.get('currency')),
            })
    return windows, balances


def read_claude(creds_path, http_get=_http_get, now=None):
    now = time.time() if now is None else now
    data = _read_json(creds_path)
    oauth = data.get('claudeAiOauth') if data else None
    if not isinstance(oauth, dict) or not isinstance(oauth.get('accessToken'), str) \
            or not oauth['accessToken']:
        return entry('claude', 'not_connected', message=MESSAGES['claude_not_connected'])
    plan = _claude_plan(oauth)
    expires = _num(oauth.get('expiresAt'))
    if expires is not None and expires / 1000.0 <= now:
        # Never refreshed here: Claude Code owns the refresh token.
        return entry('claude', 'stale', plan=plan, message=MESSAGES['claude_stale'])
    status, body, retry = http_get(CLAUDE_USAGE_URL, {
        'Authorization': 'Bearer ' + oauth['accessToken'],
        'anthropic-beta': CLAUDE_BETA,
    })
    if status in (401, 403):
        return entry('claude', 'stale', plan=plan, message=MESSAGES['claude_rejected'])
    _check(status, body, 'claude_rejected', retry)
    windows, balances = parse_claude_usage(body)
    locked = any(w['locked'] for w in windows)
    if not any(w['used_percent'] is not None for w in windows) and not balances:
        raise ProviderError('unreadable', status)
    return entry('claude', 'ok', plan=plan, windows=windows, balances=balances,
                 source='provider', locked=locked)


# -- Anthropic API key, Gemini: no usage API ---------------------------------

def read_keyed_unsupported(provider, key):
    if not key:
        return entry(provider, 'not_connected', message=MESSAGES['not_connected'])
    return entry(provider, 'unsupported', source='kubecoder',
                 message=MESSAGES[f'{provider}_unsupported'])


# -- Codex -----------------------------------------------------------------------

def _newest_rollouts(codex_home, limit=CODEX_FILES):
    """The newest rollout files, newest first. Walks the dated folders from
    the newest down, so a long history is not listed in full."""
    root = os.path.join(codex_home, 'sessions')
    found = []

    def dated(path):
        try:
            names = os.listdir(path)
        except OSError:
            return []
        return sorted((n for n in names if n.isdigit()), reverse=True)

    flat = glob.glob(os.path.join(root, 'rollout-*.jsonl'))
    found.extend(flat)
    for y in dated(root):
        for m in dated(os.path.join(root, y)):
            for d in dated(os.path.join(root, y, m)):
                found.extend(glob.glob(os.path.join(root, y, m, d, 'rollout-*.jsonl')))
                if len(found) >= limit:
                    break
            if len(found) >= limit:
                break
        if len(found) >= limit:
            break

    def mtime(p):
        try:
            return os.stat(p).st_mtime
        except OSError:
            return 0.0
    return sorted(found, key=mtime, reverse=True)[:limit]


def _tail_lines(path, nbytes=CODEX_TAIL):
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - nbytes))
            raw = f.read()
    except OSError:
        return []
    lines = raw.decode('utf-8', errors='replace').splitlines()
    if size > nbytes and lines:
        lines = lines[1:]           # the first one is cut
    return lines


def _codex_snapshot(line):
    """(rate_limits dict, event epoch seconds) from one rollout line, or None."""
    if '"rate_limits"' not in line:
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    payload = obj.get('payload') if isinstance(obj.get('payload'), dict) else obj
    if isinstance(payload.get('msg'), dict):
        payload = payload['msg']
    if payload.get('type') not in (None, 'token_count'):
        return None
    rl = payload.get('rate_limits')
    if not isinstance(rl, dict):
        return None
    return rl, _parse_iso(obj.get('timestamp'))


def parse_codex_limits(rl, at):
    """Windows and plan from one `rate_limits` record taken at `at`."""
    windows = []
    for key in ('primary', 'secondary'):
        w = rl.get(key)
        if not isinstance(w, dict):
            w = rl.get(key + '_limit')
        if not isinstance(w, dict):
            continue
        used = _pct(w.get('used_percent'))
        if used is None:
            continue
        minutes = _num(w.get('window_minutes'))
        resets = _num(w.get('resets_at'))
        if resets is None and at is not None:
            rel = _num(w.get('resets_in_seconds'))
            resets = at + rel if rel is not None else None
        windows.append(_window(window_name(minutes), 'all models', used, _iso(resets),
                               int(minutes) if minutes else None))
    plan = rl.get('plan_type')
    plan = plan.strip().title()[:40] if isinstance(plan, str) and plan.strip() else None
    return windows, plan


def read_codex(codex_home, now=None):
    now = time.time() if now is None else now
    auth = _read_json(os.path.join(codex_home, 'auth.json'))
    files = _newest_rollouts(codex_home)
    if auth is None and not files:
        return entry('codex', 'not_connected', message=MESSAGES['codex_not_connected'])
    if auth is not None and not auth.get('tokens') and auth.get('OPENAI_API_KEY'):
        return entry('codex', 'unsupported', plan='API key', source='kubecoder',
                     message=MESSAGES['codex_api_key'])
    for path in files:
        for line in reversed(_tail_lines(path)):
            snap = _codex_snapshot(line)
            if snap is None:
                continue
            rl, at = snap
            if at is None:
                try:
                    at = os.stat(path).st_mtime
                except OSError:
                    at = None
            windows, plan = parse_codex_limits(rl, at)
            if not windows:
                continue
            for w in windows:
                r = _parse_iso(w['resets_at'])
                if r is not None and r <= now:
                    # The window rolled over since that run: its figure is
                    # no longer true, and the new one is not known yet.
                    w.update(used_percent=None, note='Reset since the last run')
            state = 'ok'
            message = ''
            if all(w['used_percent'] is None for w in windows):
                state, message = 'stale', MESSAGES['codex_reset']
            return entry('codex', state, plan=plan or 'ChatGPT', windows=windows,
                         source='last_run', as_of=_iso(at), message=message,
                         locked=any((w['used_percent'] or 0) >= 100 for w in windows))
    return entry('codex', 'unsupported', plan='ChatGPT', source='kubecoder',
                 message=MESSAGES['codex_no_limits'])


# -- OpenRouter ------------------------------------------------------------------

def read_openrouter(key, http_get=_http_get):
    if not key:
        return entry('openrouter', 'not_connected', message=MESSAGES['not_connected'])
    auth = {'Authorization': 'Bearer ' + key}
    status, body, retry = http_get(OPENROUTER_KEY_URL, auth)
    _check(status, body, 'openrouter_rejected', retry)
    data = body.get('data') if isinstance(body.get('data'), dict) else body
    windows, balances = [], []
    limit = _money(data.get('limit'))
    usage = _money(data.get('usage'))
    remaining = _money(data.get('limit_remaining'))
    reset = data.get('limit_reset')
    reset = reset.strip()[:20] if isinstance(reset, str) and reset.strip() else None
    if limit is not None and limit > 0:
        if remaining is None and usage is not None:
            remaining = round(limit - usage, 4)
        used_pct = None
        if remaining is not None:
            used_pct = _pct((limit - remaining) / limit * 100)
        windows.append(_window('Key limit', f'resets {reset}' if reset else 'this key',
                               used_pct, None, locked=remaining is not None and remaining <= 0))
        balances.append({'label': 'Key limit left', 'kind': 'remaining', 'amount': remaining,
                         'limit': limit, 'currency': 'USD'})
    # Account credits. Some keys may not read them; the key's own numbers
    # are still worth showing then.
    try:
        c_status, c_body, _ = http_get(OPENROUTER_CREDITS_URL, auth)
    except ProviderError:
        c_status, c_body = None, None
    if c_status == 200 and isinstance(c_body, dict):
        cdata = c_body.get('data') if isinstance(c_body.get('data'), dict) else c_body
        total = _money(cdata.get('total_credits'))
        spent = _money(cdata.get('total_usage'))
        if total is not None and spent is not None:
            balances.insert(0, {'label': 'Credits left', 'kind': 'remaining',
                                'amount': round(total - spent, 4), 'limit': total,
                                'currency': 'USD'})
    plan = 'Free tier' if data.get('is_free_tier') is True else 'Pay as you go'
    if not windows and not balances and usage is not None:
        balances.append({'label': 'Used by this key', 'kind': 'used', 'amount': usage,
                         'limit': None, 'currency': 'USD'})
    locked = any(w['locked'] for w in windows) or any(
        b['kind'] == 'remaining' and b['amount'] is not None and b['amount'] <= 0
        for b in balances)
    return entry('openrouter', 'ok', plan=plan, windows=windows, balances=balances,
                 source='provider', locked=locked)


# -- DeepSeek --------------------------------------------------------------------

def read_deepseek(key, http_get=_http_get):
    if not key:
        return entry('deepseek', 'not_connected', message=MESSAGES['not_connected'])
    status, body, retry = http_get(DEEPSEEK_BALANCE_URL, {'Authorization': 'Bearer ' + key})
    _check(status, body, 'deepseek_rejected', retry)
    balances = []
    infos = body.get('balance_infos')
    for info in infos if isinstance(infos, list) else []:
        if not isinstance(info, dict):
            continue
        amount = _money(info.get('total_balance'))
        if amount is None:
            continue
        balances.append({'label': 'Balance', 'kind': 'remaining', 'amount': amount,
                         'limit': None, 'currency': _currency(info.get('currency'))})
    if not balances and not isinstance(body.get('is_available'), bool):
        raise ProviderError('unreadable', status)
    available = body.get('is_available')
    locked = available is False
    return entry('deepseek', 'ok', windows=[], balances=balances[:4], source='provider',
                 locked=locked, message=MESSAGES['deepseek_unavailable'] if locked else '')


# -- the reader: cache, throttle, side-by-side reads ------------------------------

def _error_entry(provider, err):
    code = err.code if isinstance(err, ProviderError) else 'unreachable'
    message = MESSAGES.get(code) or MESSAGES['unreachable']
    return entry(provider, 'error', message=message)


class UsageReader:
    """Reads every provider side by side, caching each answer.

    `sources` maps a provider to a zero-argument callable returning its
    entry (it may raise ProviderError). Built by `default_sources`; tests
    pass their own."""

    def __init__(self, sources, *, ttl=None, refresh_min=None, clock=time.monotonic,
                 wall=time.time, timeout=TIMEOUT * 3):
        self.sources = sources
        self.ttl = env_seconds('KC_USAGE_TTL', 300) if ttl is None else ttl
        self.refresh_min = (env_seconds('KC_USAGE_REFRESH_MIN', 60)
                            if refresh_min is None else refresh_min)
        self.clock = clock
        self.wall = wall
        #: How long `read` waits for all providers together. A request times
        #: out after 5 s, but a hung DNS lookup does not, and OpenRouter makes
        #: two requests: past this, a provider still reading is answered from
        #: its last entry, or as an error.
        self.timeout = timeout
        self._cache = {}        # provider -> (expires, fetched, entry)
        self._lock = threading.Lock()
        self._locks = {p: threading.Lock() for p in sources}
        # At most one read per provider runs at a time (the per-provider
        # lock, never waited on), so at most len(sources) workers can be held
        # by hung providers. Twice that always leaves one free per provider.
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=2 * max(1, len(sources)), thread_name_prefix='usage-limits')

    def _due(self, provider, refresh):
        with self._lock:
            hit = self._cache.get(provider)
        if hit is None:
            return True
        expires, fetched, _ = hit
        now = self.clock()
        if refresh and now - fetched >= self.refresh_min:
            return True
        return now >= expires

    def _cached(self, provider):
        with self._lock:
            hit = self._cache.get(provider)
        return hit[2] if hit else None

    def _busy(self, provider, timed_out=False):
        """The answer while a read of `provider` is still running: its last
        entry when there is one, else `error` (the read ran out the deadline)
        or `pending` (another request's read is under way)."""
        cached = self._cached(provider)
        if cached is not None:
            return cached
        if timed_out:
            got = _error_entry(provider, ProviderError('unreachable'))
        else:
            got = entry(provider, 'pending', message=MESSAGES['pending'])
        got['checked_at'] = _iso(self.wall())
        return got

    def _read_one(self, provider, refresh):
        if not self._due(provider, refresh):
            return self._cached(provider)
        # Never wait for another request's read of the same provider: that
        # would hold a pool worker for as long as the provider hangs, and a
        # few overlapping requests would use up the pool and starve the
        # providers that only read a local file.
        lock = self._locks[provider]
        if not lock.acquire(blocking=False):
            return self._busy(provider)
        try:
            if not self._due(provider, refresh):
                return self._cached(provider)
            ttl = self.ttl
            try:
                got = self.sources[provider]()
            except ProviderError as e:
                got = _error_entry(provider, e)
                event('workspace', 'usage.read_failed', logging.WARNING,
                      provider=provider, code=e.code, status=e.status)
                # An error is asked again sooner than a good answer, but not
                # before the throttle, and later when the provider said so.
                ttl = max(self.refresh_min, min(e.retry_after or 0, 900))
            except Exception:                           # noqa: BLE001
                got = _error_entry(provider, None)
                event('workspace', 'usage.read_crashed', logging.ERROR,
                      provider=provider, exc_info=True)
                ttl = self.refresh_min
            got['checked_at'] = _iso(self.wall())
            now = self.clock()
            with self._lock:
                self._cache[provider] = (now + ttl, now, got)
            return got
        finally:
            lock.release()

    def read(self, refresh=False):
        """Every provider's entry, in PROVIDERS order, within one deadline
        for all of them: a slow provider never adds its wait to another's."""
        futures = {p: self._pool.submit(self._read_one, p, refresh) for p in self.sources}
        concurrent.futures.wait(futures.values(), timeout=self.timeout)
        out = []
        for p, fut in futures.items():
            if fut.done():
                out.append(dict(fut.result()))
            else:
                # Still running: its result lands in the cache for the next
                # read. Until then, the last entry, or an error.
                out.append(dict(self._busy(p, timed_out=True)))
        return out

    def next_refresh_in(self):
        """Seconds until a refresh would re-read at least one provider."""
        now = self.clock()
        with self._lock:
            ages = [now - fetched for _, fetched, _ in self._cache.values()]
        if len(ages) < len(self.sources):
            return 0
        return max(0, int(round(self.refresh_min - max(ages))))


def default_sources(key_for, *, claude_creds=None, codex_home=None, http_get=_http_get):
    """The real adapters. `key_for(var)` returns a provider key or None."""
    claude_creds = claude_creds or os.environ.get(
        'KC_USAGE_CLAUDE_CREDS', '/home/dev/.claude/.credentials.json')
    codex_home = codex_home or os.environ.get('CODEX_HOME') or '/home/dev/.codex'
    return {
        'claude': lambda: read_claude(claude_creds, http_get),
        'anthropic_api': lambda: read_keyed_unsupported('anthropic_api', key_for('ANTHROPIC_API_KEY')),
        'codex': lambda: read_codex(codex_home),
        'openrouter': lambda: read_openrouter(key_for('OPENROUTER_API_KEY'), http_get),
        'deepseek': lambda: read_deepseek(key_for('DEEPSEEK_API_KEY'), http_get),
        'gemini': lambda: read_keyed_unsupported('gemini', key_for('GEMINI_API_KEY')),
    }


# -- KubeCoder's own spend --------------------------------------------------------

def spend_by_assistant(attribution):
    """`spend_attribution.build_attribution`'s by_assistant -> {assistant:
    {usd, tokens, runs}}."""
    out = {}
    for row in (attribution or {}).get('by_assistant') or []:
        if not isinstance(row, dict) or not isinstance(row.get('assistant'), str):
            continue
        cost = row.get('cost') if isinstance(row.get('cost'), dict) else {}
        tokens = row.get('tokens') if isinstance(row.get('tokens'), dict) else {}
        out[row['assistant']] = {
            'usd': _num(cost.get('estimated_usd')),
            'tokens': int(_num(tokens.get('total')) or 0),
            'runs': int(_num(row.get('threads')) or 0) + int(_num(row.get('builds')) or 0),
        }
    return out


def _owners(entries):
    """provider -> the assistants whose runs count on its card. Claude runs
    go to one card only, so the same spend is never shown twice."""
    owners = dict(ASSISTANTS)
    key_connected = any(e['provider'] == 'anthropic_api' and e['state'] != 'not_connected'
                        for e in entries)
    owners['claude' if key_connected else 'anthropic_api'] = ()
    return owners


def add_own_spend(entries, by_assistant, days=SPEND_DAYS):
    """Attach `own_spend` and `in_use` to each entry, in place. A provider
    that is not connected is never in use and gets no spend line."""
    owners = _owners(entries)
    for e in entries:
        e['in_use'] = False
        if e['state'] == 'not_connected':
            continue
        rows = [by_assistant[a] for a in owners.get(e['provider'], ()) if a in by_assistant]
        e['in_use'] = any(r['runs'] > 0 for r in rows)
        tokens = sum(r['tokens'] for r in rows)
        priced = [r['usd'] for r in rows if r['usd'] is not None]
        if not rows or (not tokens and not any(priced)):
            continue
        e['own_spend'] = {
            'usd': round(sum(priced), 2) if priced else None,
            'tokens': tokens,
            'days': days,
        }
    return entries


def payload(entries, next_refresh_in=0):
    return {
        'providers': entries,
        'checked_at': _iso(time.time()),
        'refresh_in': next_refresh_in,
        'spend_days': SPEND_DAYS,
    }


# -- read-only public demo ---------------------------------------------------------

def demo_payload(now=None):
    """Made-up numbers for the public demo. Nothing is read."""
    now = time.time() if now is None else now
    at = _iso(now)
    return payload([
        entry('claude', 'ok', plan='Max 5x', checked_at=at, source='provider', in_use=True,
              windows=[_window('5-hour', 'all models', 30.0, _iso(now + 2 * 3600 + 14 * 60), 300),
                       _window('Weekly', 'all models', 62.0, _iso(now + 3 * 86400 + 5 * 3600), 10080),
                       _window('Weekly', 'Opus', 12.0, _iso(now + 3 * 86400 + 5 * 3600), 10080)],
              own_spend={'usd': 48.12, 'tokens': 18_400_000, 'days': SPEND_DAYS}),
        entry('codex', 'ok', plan='Plus', checked_at=at, source='last_run', in_use=True,
              as_of=_iso(now - 40 * 60),
              windows=[_window('5-hour', 'all models', 85.0, _iso(now + 52 * 60), 300),
                       _window('Weekly', 'all models', 41.0, _iso(now + 5 * 86400), 10080)]),
        entry('openrouter', 'ok', plan='Pay as you go', checked_at=at, source='provider',
              balances=[{'label': 'Credits left', 'kind': 'remaining', 'amount': 7.42,
                         'limit': 20.0, 'currency': 'USD'}],
              own_spend={'usd': 3.10, 'tokens': 1_200_000, 'days': SPEND_DAYS}),
        entry('gemini', 'unsupported', checked_at=at, source='kubecoder',
              message=MESSAGES['gemini_unsupported']),
        entry('deepseek', 'not_connected', checked_at=at, message=MESSAGES['not_connected']),
        entry('anthropic_api', 'not_connected', checked_at=at, message=MESSAGES['not_connected']),
    ])
