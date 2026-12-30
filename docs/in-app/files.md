# Files

> **What the Files tab does.** Browses and uploads to `/home/dev`,
> your pod's persistent volume. Everything you save here survives pod
> restarts; everything outside it (notably `/tmp`) is gone on restart.

## Where data lives

| Path | Survives restart? | Notes |
| --- | --- | --- |
| `/home/dev/**` | ✅ | PVC, default 50Gi. All real work belongs here. |
| `/home/dev/.credentials/**` | ✅ | SSH keys, git config, gh tokens (symlinked to `/home/ubuntu/.ssh`, `/home/ubuntu/.gitconfig`, `/home/ubuntu/.config/gh` — those exact paths, not `~`). |
| `/home/dev/.claude-tasks/**` | ✅ | Task state — meta.json, output.log, transcripts. |
| `/home/dev/.claude-memory/memory.db` | ✅ | Persistent memory SQLite. |
| `/home/dev/.local/bin/*` | ✅ | Tools you install yourself. On `PATH` in **login** shells (terminal, SSH, agent tasks); scripts and `bash -c` read no rc file, so call tools there by absolute path. |
| `/home/ubuntu/**` (`.local/bin`, `.bashrc`, …) | ❌ | Ephemeral, rebuilt from skel each restart. Use `/home/dev/...` absolute paths instead. |
| `~`, `$HOME` | ⚠️ | **Not a fixed path.** `/home/ubuntu` for SSH and normally for terminals and agent tasks (both inherit tmux's global environment, so either is possible), `/home/dev` for the hooks and Hypervisor CLIs the dashboard spawns. Never put `$HOME` in an `rm -rf` — it may already be the persistent volume (issue #793). |
| `/tmp/**` | ❌ | Ephemeral, lost on restart. |
| `apt-get install ...` packages | ❌ | Re-installed on next restart unless persisted. |

## Browsing

Click into a directory to drill down; click a breadcrumb to jump back.
Files are listed with size and mtime; click a file for a quick
preview (text only — binaries show a download link).

- **Every location has a link.** The address bar follows you as you
  browse (`/files?path=projects/app`), so you can bookmark or share a
  folder, reload without losing your place, and use Back/Forward.
- **Paths in chat are clickable.** When an agent mentions a
  `/home/dev/...` path, click it to open that folder — or the file's
  folder with the file selected. If the file doesn't exist yet, Files
  opens the nearest folder that does and offers to create the missing
  folders.
- **File names in chat are clickable too.** In the chat, a bare name
  (`NOTE-v1.md`) links to the file the chat's own steps read, wrote or
  showed. When the chat never touched a file of that name, the link
  searches the workspace for it (`/files?find=NOTE-v1.md`): one match
  opens it, several give you a list to pick from (the 20 newest). The
  search never looks inside hidden (dot) folders, and never matches a
  hidden folder by name, so a file under `.config/` is not found; it
  also skips dependency folders like `node_modules`. A
  relative path (`jobs/x.md`) is read from the chat's folder. `~/...`
  means `/home/dev` here, because chat agents run there. A markdown
  link to a workspace file (`[resume](resume.pdf)`) opens Files too;
  web links are unchanged.
- **File cards in chat** have **Open in Files** next to **Download**.
  For a file the card can't preview (a `.docx`, say), Open in Files is
  the main action.
- **Filter or jump.** Type in the box above the list to filter the
  current folder; paste a full `/home/dev/...` path and press Enter to
  go straight there.
- **Hidden (dot) names** like `.credentials` don't appear in listings.
  Files tells you how many are hidden; to open one, paste its path into
  the box or follow a link to it.

## Uploading

Drop files onto the upload zone or click **Upload**. Limits:

- **200 MiB per request.**
- Destination defaults to the current directory.
- File names checked: slashes and `.`/`..` are rejected; a leading dot
  is kept, so you can upload `.env`.

Uploads go straight to disk — no intermediate copy in `/tmp`.

## Making directories

**+ New folder** prompts for a name; it's created under the current
breadcrumb. Same sanitisation rules as upload.

## What's NOT here (yet)

- Inline editing — use VS Code (port 8080) or the terminal.
- Rename / move / delete — coming in a later phase; for now use the
  terminal.
- Symlink display — links are followed transparently. If you need to
  inspect, use `ls -la` from the terminal.

> :::scenario
> **Pattern: drop a credential, use it from Claude.**
> Drop a `.env` into your project directory. From a Claude task, ask
> *"read .env and set up the API client using those values"*. Claude
> reads it like any other file — no special handling needed, but
> remember it lives on the PVC and is readable by anything in the
> pod.
> :::

## Path traversal

The backend validates every path under `/home/dev` using `realpath`,
so a crafted `..` in the upload header can't write outside your home
directory. If you get a `403`, you tried to write somewhere unsafe —
not a bug.
