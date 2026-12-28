# Usage

**Workspace → Usage** shows how much of each provider's limit is used and when it resets. On the phone it is in the drawer, right after **Metrics**.

Agents in this workspace run on your own accounts: a Claude subscription, ChatGPT for Codex, and OpenRouter, DeepSeek or Gemini keys. When one of them runs out, Builds and chats on it stop with "rate limited" or "out of credits". This page lets you see that coming, without opening each provider's site.

## A card per account

Each connected account gets a card:

- **A bar per window**, with the percent used and when it resets, for example `30% used` and `resets in 2h 14m`. Hover over the reset time for the exact date and time.
- **The plan**, when the provider says which one it is (`Max 5x`, `Plus`, `Pay as you go`).
- **A balance line** for credit-based providers, for example `Credits left $7.42 of $20.00`.
- **KubeCoder spend**: what the Builds and chats that KubeCoder ran on this account used in the last 7 days. This is KubeCoder's own estimate. It is not the provider's bill, and it does not count anything you ran outside KubeCoder.
- **Where the numbers came from**, at the bottom: `from Anthropic`, `from the last Codex run at 14:02`, or `KubeCoder estimate`.

The fullest account comes first. A window at **80% or more** turns the card the warning colour. At **100%**, or when the provider says the account is locked, the card turns the danger colour and says **Agents on this account will stop until** the time the window resets.

Accounts that are not connected are listed together under **Not connected**, collapsed.

Claude runs count on one card only. With an Anthropic API key in **Settings → Provider keys**, Claude Code bills the key, so KubeCoder spend for Claude is shown on the **Anthropic API key** card. Without one, it is on the **Claude subscription** card.

## What each provider reports

| Account | Where the numbers come from | What you see |
| --- | --- | --- |
| **Claude subscription** (Claude, and LibreFang through Claude Code) | Anthropic's usage report for your Claude sign-in, the same one Claude Code's `/usage` shows | The 5-hour session window, the weekly window, the per-model weekly windows (Opus, Sonnet) when Anthropic sends them, and extra usage this month when it is turned on |
| **Anthropic API key** | Anthropic does not report remaining quota for API keys | KubeCoder's own spend |
| **Codex (ChatGPT plan)** | The limits Codex recorded during its last run, on this workspace | The 5-hour and weekly windows, as of that run. After a window resets, it shows **Reset since the last run** until Codex runs again |
| **OpenRouter** | OpenRouter's key and credits reports | Credits left, and the key's own limit when it has one |
| **DeepSeek** | DeepSeek's balance report | The balance in each currency |
| **Gemini API key** | Google does not report usage for API keys | KubeCoder's own spend, and a link to Google AI Studio |

A 5-hour window that shows **No active session** has not started: it starts with your next message to Claude.

## When a card cannot show numbers

| Card says | What it means | What to do |
| --- | --- | --- |
| **Needs sign-in** | The Claude sign-in has expired, or Anthropic did not accept it | Open a Claude session (a chat or a Build). Claude Code renews the sign-in by itself, and the card catches up on its next refresh |
| **Not available** | The provider did not answer, was busy, or refused the key | Check the key in **Settings → Provider keys**, or wait a few minutes |
| **No usage API** | The provider does not report usage for this kind of account | Use the console link on the card |
| **Checking…** | KubeCoder is asking the provider right now, for the first time | Nothing: the next refresh shows the numbers |

KubeCoder never renews a sign-in itself. Renewing it from the dashboard would replace the sign-in that Claude Code or Codex is using, and could sign them out.

## How fresh the numbers are

Each provider's answer is kept for 5 minutes. The page asks again every 5 minutes while it is open, and not at all while the tab is hidden. **Refresh** (pull down on the phone) asks the providers again, at most once a minute for each, so a page left open never hits a provider's own rate limits.

Codex numbers are as old as the last Codex run, whatever the refresh: the card says when that run was.

## Privacy

Your sign-ins and keys never leave the server. The page receives only the numbers, the plan name and a short message. KubeCoder sends no usage data anywhere except to the provider it is asking.

## Related

- Spend caps (`PUT /api/spend/caps`) stop Builds when KubeCoder's own estimate passes a limit you set. This page shows the provider's limits and does not change your caps.
- The endpoint behind this page is `GET /api/usage-limits`, described under **Usage limits** in **Tasks → HTTP API**.
