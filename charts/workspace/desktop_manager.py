"""DesktopManager: the Desktop tab's launcher grid, moved out of server.py.

Cut out unchanged. server.py re-exports it, so `server.DesktopManager` and
`handlers.server.DesktopManager` are this same class.
"""
import json
import os
import re
import secrets


class DesktopManager:
    """Backs the /api/desktop endpoints — the customizable launcher grid on
    the Desktop tab. Single JSON file at /home/dev/.kube-coder/desktop.json
    holds the full ordered icon list. One file (not one file per icon)
    keeps reordering trivial and avoids transient inconsistency on a
    cold pod read.

    Schema:
        {
          "version": 1,
          "items": [
            {
              "id":     "<8-hex>",
              "label":  "Refactor auth",
              "icon":   "📝",             # any single grapheme cluster
              "hotkey": "cmd+shift+1",     # optional
              "action": {
                "type":      "task",
                "prompt":    "...",
                "workdir":   "/home/dev/kube-coder",
                "assistant": "claude"      # or "opencode-openrouter" / "kc-harness"
              }
            }
          ]
        }

    Action types:
      task  — server creates a Claude/OpenCode task via ClaudeTaskManager
      url   — client opens in a new tab; server is just bookkeeping
      shell — server runs a one-shot bash command, returns stdout/stderr

    All shell commands run as the workspace user with the workspace's own
    environment + cwd — no privilege escalation, no setuid. The owner of
    the workspace also owns the desktop config so anyone who can edit a
    `shell` action can already run arbitrary commands via the terminal.
    """

    CONFIG_PATH = '/home/dev/.kube-coder/desktop.json'
    CONFIG_DIR = '/home/dev/.kube-coder'
    SHELL_TIMEOUT_DEFAULT = 30   # seconds
    SHELL_TIMEOUT_MAX = 300
    _ID_RE = re.compile(r'^[a-z0-9]{4,16}$')
    _ALLOWED_ACTION_TYPES = ('task', 'url', 'shell')

    @staticmethod
    def _ensure_dir():
        os.makedirs(DesktopManager.CONFIG_DIR, mode=0o755, exist_ok=True)

    # Seed icons rendered the first time a workspace opens the Desktop
    # tab. Each user can delete or edit any of these; the seed only fires
    # when desktop.json doesn't exist (first-ever load on the PVC).
    _SEED_ITEMS = [
        {
            'id': 'seedclaud',
            'label': 'New build',
            'icon': 'icon:chat',
            'hotkey': 'cmd+shift+c',
            'action': {
                'type': 'task',
                'prompt': '',
                'workdir': '/home/dev',
                'assistant': 'claude',
            },
        },
        {
            'id': 'seedbuild',
            'label': 'Builds',
            'icon': 'icon:tasks',
            'action': {
                'type': 'url',
                'url': '/tasks',
                'target': 'self',
            },
        },
        {
            'id': 'seedmem01',
            'label': 'Memory',
            'icon': 'icon:memory',
            'action': {
                'type': 'url',
                'url': '/memory',
                'target': 'self',
            },
        },
        {
            'id': 'seeddocs1',
            'label': 'Docs',
            'icon': 'icon:docs',
            'action': {
                'type': 'url',
                'url': '/docs',
                'target': 'self',
            },
        },
        {
            'id': 'seedfiles',
            'label': 'Files',
            'icon': 'icon:files',
            'action': {
                'type': 'url',
                'url': '/files',
                'target': 'self',
            },
        },
        {
            'id': 'seedapps1',
            'label': 'Apps',
            'icon': 'icon:apps',
            'action': {
                'type': 'url',
                'url': '/apps',
                'target': 'self',
            },
        },
        {
            'id': 'seedsett1',
            'label': 'Settings',
            'icon': 'icon:settings',
            'action': {
                'type': 'url',
                'url': '/settings',
                'target': 'self',
            },
        },
    ]

    @staticmethod
    def _load_all():
        # No _ensure_dir() here: creating the directory is a WRITE, and this is
        # the read path every /api/desktop route goes through. os.makedirs
        # raises when the config dir is absent and uncreatable — no /home/dev
        # at all, or a read-only mount — and the OSError escaped straight out
        # of the request handler, killing the worker thread so the client saw a
        # dropped connection rather than a response (#748). The seeding write
        # below is already wrapped, and _save_all calls _ensure_dir itself, so
        # the directory still gets created on the path that actually needs it.
        # Mirrors AppsManager._load_pins, which reads without ensuring.
        if not os.path.exists(DesktopManager.CONFIG_PATH):
            # First-ever load on this PVC — seed defaults so the Desktop
            # tab isn't an empty page on a fresh workspace. The user can
            # delete/edit/reorder them like any other icon.
            seeded = {'version': 1, 'items': list(DesktopManager._SEED_ITEMS)}
            try:
                DesktopManager._save_all(seeded)
            except OSError:
                pass  # If we can't write, just return the in-memory copy.
            return seeded
        try:
            with open(DesktopManager.CONFIG_PATH) as f:
                data = json.load(f)
            if not isinstance(data, dict) or 'items' not in data:
                return {'version': 1, 'items': []}
            if not isinstance(data['items'], list):
                data['items'] = []
            return data
        except (OSError, json.JSONDecodeError):
            return {'version': 1, 'items': []}

    @staticmethod
    def _save_all(data):
        DesktopManager._ensure_dir()
        # Atomic write — tmp + rename — so a crashed write can't leave the
        # config file empty / half-written and brick the Desktop route.
        tmp = DesktopManager.CONFIG_PATH + f'.tmp.{os.getpid()}'
        with open(tmp, 'w') as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, DesktopManager.CONFIG_PATH)

    @staticmethod
    def _new_id():
        return secrets.token_hex(4)

    @staticmethod
    def _validate(item):
        """Validate an item submitted by the client. Returns the cleaned
        dict or raises ValueError. Server is the trust boundary; the SPA
        validates too but a curl client can post anything."""
        if not isinstance(item, dict):
            raise ValueError('item must be an object')
        label = str(item.get('label', '')).strip()
        if not label or len(label) > 80:
            raise ValueError('label must be 1-80 chars')
        icon = str(item.get('icon', '')).strip()
        # Accept either a short emoji/text (≤8 chars) or the named-icon
        # prefix form "icon:NAME" (up to 32 chars) which the SPA renders
        # via its built-in Icon component for the clean line-icon look.
        if not icon or len(icon) > 32:
            raise ValueError('icon must be 1-32 chars (emoji or "icon:NAME")')
        hotkey = item.get('hotkey')
        if hotkey is not None:
            hotkey = str(hotkey).strip().lower()
            if hotkey and not re.match(r'^[a-z0-9+\- ]{1,40}$', hotkey):
                raise ValueError('hotkey must be a short modifier expression e.g. "cmd+shift+1"')
            if not hotkey:
                hotkey = None
        action = item.get('action')
        if not isinstance(action, dict):
            raise ValueError('action must be an object')
        action_type = action.get('type')
        if action_type not in DesktopManager._ALLOWED_ACTION_TYPES:
            raise ValueError(f'action.type must be one of {DesktopManager._ALLOWED_ACTION_TYPES}')
        cleaned_action = {'type': action_type}
        if action_type == 'task':
            # Empty prompt is intentional — boots the assistant CLI into
            # interactive REPL mode (NewTaskForm sends '' too for the
            # "open a Claude session" flow). Just cap the upper bound.
            prompt = str(action.get('prompt', ''))
            if len(prompt) > 8000:
                raise ValueError('action.prompt must be <= 8000 chars')
            cleaned_action['prompt'] = prompt
            workdir = str(action.get('workdir', '')).strip() or '/home/dev'
            cleaned_action['workdir'] = workdir
            assistant = action.get('assistant')
            if assistant:
                cleaned_action['assistant'] = str(assistant).strip()
        elif action_type == 'url':
            url = str(action.get('url', '')).strip()
            if not url or not re.match(r'^(https?://|/)[\S]+$', url):
                raise ValueError('action.url must be http(s) or an absolute path')
            cleaned_action['url'] = url
            target = str(action.get('target', 'blank')).strip()
            if target not in ('blank', 'self'):
                raise ValueError('action.target must be "blank" or "self"')
            cleaned_action['target'] = target
        elif action_type == 'shell':
            command = str(action.get('command', '')).strip()
            if not command or len(command) > 4000:
                raise ValueError('action.command must be 1-4000 chars')
            cleaned_action['command'] = command
            try:
                timeout = int(action.get('timeout') or DesktopManager.SHELL_TIMEOUT_DEFAULT)
            except (TypeError, ValueError):
                raise ValueError('action.timeout must be an integer (seconds)')
            if timeout < 1 or timeout > DesktopManager.SHELL_TIMEOUT_MAX:
                raise ValueError(f'action.timeout must be 1-{DesktopManager.SHELL_TIMEOUT_MAX}s')
            cleaned_action['timeout'] = timeout
        cleaned = {
            'label': label,
            'icon': icon,
            'action': cleaned_action,
        }
        if hotkey:
            cleaned['hotkey'] = hotkey
        return cleaned

    @staticmethod
    def list_items():
        return DesktopManager._load_all().get('items', [])

    @staticmethod
    def create(item):
        cleaned = DesktopManager._validate(item)
        cleaned['id'] = DesktopManager._new_id()
        data = DesktopManager._load_all()
        data['items'].append(cleaned)
        DesktopManager._save_all(data)
        return cleaned

    @staticmethod
    def update(item_id, item):
        if not DesktopManager._ID_RE.match(item_id or ''):
            raise ValueError('invalid id')
        cleaned = DesktopManager._validate(item)
        cleaned['id'] = item_id
        data = DesktopManager._load_all()
        for i, existing in enumerate(data['items']):
            if existing.get('id') == item_id:
                data['items'][i] = cleaned
                DesktopManager._save_all(data)
                return cleaned
        raise ValueError('item not found')

    @staticmethod
    def delete(item_id):
        if not DesktopManager._ID_RE.match(item_id or ''):
            raise ValueError('invalid id')
        data = DesktopManager._load_all()
        before = len(data['items'])
        data['items'] = [it for it in data['items'] if it.get('id') != item_id]
        if len(data['items']) == before:
            raise ValueError('item not found')
        DesktopManager._save_all(data)

    @staticmethod
    def reorder(ordered_ids):
        if not isinstance(ordered_ids, list):
            raise ValueError('order must be an array of ids')
        data = DesktopManager._load_all()
        by_id = {it.get('id'): it for it in data['items']}
        new_items = []
        seen = set()
        for item_id in ordered_ids:
            if item_id in by_id and item_id not in seen:
                new_items.append(by_id[item_id])
                seen.add(item_id)
        # Append any items not mentioned (defensive — client should send all).
        for it in data['items']:
            if it.get('id') not in seen:
                new_items.append(it)
        data['items'] = new_items
        DesktopManager._save_all(data)
        return data['items']

    @staticmethod
    def get(item_id):
        for it in DesktopManager.list_items():
            if it.get('id') == item_id:
                return it
        return None
