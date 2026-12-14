# Security scanning

Check an app you are running in this workspace for security holes, before
anyone else finds them.

Scanning uses [Strix](https://github.com/usestrix/strix), an open-source AI
penetration tester. It is not a code reader: it runs your app, sends it real
attack traffic, and only reports a problem once it has managed to prove it.
That means a finding arrives with the steps to reproduce it, so you can see the
problem yourself rather than take a tool's word for it.

## What happens when you press Scan

```
  1. We find your app       ┌──────────┐        ┌───────────┐
     and pick it      ───►  │ scanner  │ ─────► │ your app  │
                            │          │ ◄───── │           │
  2. It tries to break in   └──────────┘        └───────────┘
     the way an intruder would: bad logins, injected input,
     unexpected requests — and watches how the app responds

  3. It proves what it finds, and writes down how

  4. You get a list, worst first, each with a reproduction
```

The Security page lists the apps running in this workspace by name, a
website first, and opens on the best one. If you run more than one, press
**Change** to pick another. If nothing is running yet, the page waits and
shows your app as soon as you start it. You never have to know which port
it uses.

Findings appear while the scan is still running, so you can start reading
before it finishes.

## Before you can scan

**A model.** Scanning is done by an AI model that you choose and pay for.
Open **Security** in the dashboard and connect one: a model name in the
scanner's format (`provider/model-name`), and an API key from that provider.
A model running on this machine works too — give its address in the optional
server field; it does not need a key.

Your key is stored in this workspace only, in the scanner's own settings file,
and is never shown again. It is kept separate from the key your assistant uses,
so a long scan cannot use up the budget the assistant depends on.

**Or a ChatGPT subscription instead of a key.** Enter a model name beginning
`chatgpt/` and the key field is replaced by a **Sign in with ChatGPT** button.
Because the sign-in has to finish in *your* browser rather than in the
workspace, it hands you a link: open it, sign in as usual, and the page you
land on will fail to load — that is expected. Copy the whole address from the
address bar and paste it back. Nothing keeps a copy of what you paste.

**A workspace that supports it.** The scanner runs its tools inside a
container, so the workspace has to be deployed with `strix.enabled: true` and
`build.mode: buildkit`. If it was not, the Security page says so rather than
failing at the first scan. See `charts/workspace/values.yaml`.

The scanner itself installs the first time you connect a model. That takes a
few minutes and happens once; the Security page shows it, then checks your
model as soon as it is ready. A model name the scanner would not accept — a
typo, a missing `provider/` in front — is refused before any scan starts, and
the page takes you to **Model settings** to fix it.

## Choosing how deep to go

| Depth | Roughly | Good for |
|---|---|---|
| Quick | 5 minutes | A fast pass before a demo or a deploy |
| Standard | 30–60 minutes | Routine checking |
| Deep | 1–4 hours | A thorough review, at a matching cost |

A scan starts as a quick check that stops at $5. The line under **Start
scan** always says the depth, the time and the limit; change them under
**More options**.

**Keep a spending limit.** You can remove it, but with no limit a deep scan
runs until it finishes and spends accordingly. The scan stops cleanly when it
reaches the limit you set. Live spend is shown while it runs.

## Reading the result

Findings are sorted worst first. Each one opens to show what it is, why it
matters, how to reproduce it, and how to fix it — in the scanner's own words.
Anything it reported that this page has no specific place for is still shown,
so nothing is quietly dropped.

**Dismiss** a finding that does not apply to you. That is recorded separately
from the scanner's own report, which is never edited.

A scan that finishes without finding anything says so, and says what it
checked. It never says only "0 problems" — a scan that could not reach your
app produces exactly the same empty list as a clean one, and the difference
matters.

## Things worth knowing

**Your app is found for you, however it was started.** The scanner runs in
a container beside your workspace, and many dev servers (Vite, Flask, Django,
Rails) listen only on `127.0.0.1` by default, which a container cannot reach.
You do not need to restart them on `0.0.0.0`: while a scan runs, the
workspace opens a small relay that passes the scanner's traffic through to
your app. The relay listens only on the address the scanner's container uses
to reach the workspace, forwards only to your app on that same port, and
closes when the scan ends. If the workspace server restarts mid-scan, the
relay is opened again, or the scan ends as cut short.

**Scanning a Django app needs one line, and the Security page tells you
which.** Django only answers the names in its `ALLOWED_HOSTS` setting, and by
default those are only local names like `localhost`. The scanner reaches your
app as `172.17.0.1`, so Django refuses every request (`400 Bad Request`) and
the scan has nothing to test. You do not have to remember this: before a scan
starts, the workspace asks your app for its front page twice, once addressed
the way the scanner will address it and once addressed to `localhost`. If
only the scanner is turned away, **Start scan** does not start anything (so
nothing is spent) and shows the exact line to add, with the real address and,
when it can find it, the settings file to add it to, plus a **Copy** button.
The same check catches any other app that only answers visits addressed to
`localhost`. If the check is wrong about your app, **Scan anyway** starts the
scan regardless; if it cannot tell (a slow first page, an app that answers
both requests the same way), the scan simply starts as usual.

To fix it by hand, add that address in your project's `settings.py`, keeping
any names already in the list:

```python
ALLOWED_HOSTS = ['localhost', '127.0.0.1', '172.17.0.1']
```

Save, and the dev server restarts by itself. To check it worked, run this in
the workspace terminal (`8000` is Django's usual port; use yours if it
differs):

```bash
curl -s -o /dev/null -w "%{http_code}\n" -H "Host: 172.17.0.1:8000" http://127.0.0.1:8000/
```

`400` means Django still refuses the scanner; any other code means it is let
in. On almost every workspace the address is `172.17.0.1`. If yours differs,
a scan's page shows it under **Details**: use only the address, without the
`http://` or the `:port`. You can remove the line again once you have
finished scanning.

**Only scan what you own.** A scan sends genuine attack traffic. Targets are
limited to apps running inside your own workspace for exactly this reason.

**Your model provider sees the traffic.** Whatever the scanner sends to and
receives from your app passes through the model you chose, in order for it to
decide what to try next.

**Findings are sensitive.** They describe working attacks against your app.
They stay in this workspace, readable only by you.

**A scan can be watched and stopped from your phone.** The mobile app has the
same Security screen, and sends you a notification when a scan finds something.
A clean scan is recorded without notifying you.

## What is not covered yet

- **Scanning a folder of source code.** Only running apps can be scanned today.
- **Fixing a finding for you.** Handing a finding to an agent to fix is
  planned, not built.
