# Pull requests

**Workspace → Pull requests** shows your open pull requests and whether their checks passed, so you do not have to open GitHub to find out.

## The list

Pull requests are grouped by what they need:

| Group | What is in it |
| --- | --- |
| **Needs you** | Checks failing, checks that could not all be read, conflicts, waiting for a review, or blocked by a rule on GitHub. |
| **Running** | Checks are still running. |
| **Ready** | Nothing is in the way of merging. |
| **Drafts** | Not marked ready for review yet. |

Each row gives the title, the number and the check counts, for example `#42 · 5 passed, 1 failed`. A group with nothing in it is not shown.

Two buttons choose what is listed:

- **Opened here** lists the pull requests a Build or the Factory opened in this workspace.
- **All open** lists every open pull request in those repositories and in the repositories your projects point at. The ones opened here are marked **Build** or **Factory**. Each repository shows its 20 most recently updated; the page says how many more GitHub has.

When there is more than one repository, the **Repository** choice beside them shows one at a time.

The list refreshes by itself every 30 seconds while the page is open.

## One pull request

Click a row to open it. You see its title, its branches, one label, and how many checks passed. The checks open by themselves when one failed or is still running; otherwise click the line to see them. Failed checks come first. Passed ones, and the end of a long list, are folded behind **Show more**. A check's name opens that check on GitHub. **Open on GitHub** opens the pull request itself.

- **Show log** beside a failed check shows why it failed: the lines where the tests name what went wrong, not the whole log. The same button is on the Build panel and the Factory card.
- **Description** shows what the pull request says it does, with the same headings, tables and pictures as on GitHub, then the comments and reviews.
- **Changes** lists the changed files. Click a file to see its diff.

A pull request opened from a Build or a Factory item has a link back to it at the bottom.

## Fix with agent

When a check has failed, **Fix with agent** hands the failure to the agent that wrote the pull request.

1. Press **Fix with agent**. You see the message the agent will get: what failed and the lines of the log that say why.
2. Edit the message if you want to. Nothing is sent until you press **Send**.
3. One line says where it went, with a link to follow it.

Where it goes depends on where the pull request came from:

| Opened from | The message goes to | The fix reaches the pull request |
| --- | --- | --- |
| The Factory | The Factory agent, as a send-back on its card. | By itself, when the agent finishes. |
| A Build that is still open | That Build. | When you publish from that Build. |
| A Build that has ended | A new Build on the same branch. | When you publish from the new Build. |

A pull request that was not opened here cannot be fixed here, and the page says so.

## Run checks again and merge

Two more buttons sit beside **Fix with agent**. Each one is only there when it can do something.

- **Run failed checks again** starts the failed checks again on GitHub. Use it when a check failed for a reason that has nothing to do with the change, such as a network hiccup.
- **Merge** asks how to merge, then merges. **Squash and merge** is chosen for you and suits most cases. If something is in the way, such as a failing check, the dialog says so first and the button reads **Merge anyway**.

A pull request GitHub will not merge, for example one with conflicts, has no **Merge** button. If the pull request changed while you were looking at it, the merge is refused and the page shows what it looks like now.

## On the phone

**Workspace → Pull requests** in the phone app shows the same list. Tap a row to see its checks. **Fix with agent**, **Run failed checks again** and **Merge** are on the dashboard only.

## When something is wrong

| The page says | What to do |
| --- | --- |
| GitHub is not connected. | Press **Connect GitHub** and sign in. |
| Could not reach GitHub. | Press **Retry**. If rows are still on screen they are the last good answer, marked **Not updated**. |
| Some are missing. | One repository could not be read. The others are listed. When GitHub refused it, the line names the repository: connect a GitHub login that can see it. Otherwise press **Retry**. |
| GitHub is busy. Trying again soon. | Nothing. GitHub limits how often it can be asked, and the page tries again by itself. |
| This pull request no longer exists. | It was deleted on GitHub. |
| GitHub did not allow reading this pull request. | This GitHub login cannot see its repository. **Open on GitHub**, or connect a login that can. |
| Checks unknown | Not every check could be read, so the page does not call it ready. **Open on GitHub** shows them all. |
| No log for this check. | GitHub keeps no log for it, or the log expired. **Open on GitHub** shows what GitHub has. When GitHub never started the check (for example, the account is locked) the page shows GitHub's own reason in place of the log. |
| The Factory is still working on it. | Wait for its card to be ready for review, then press **Fix with agent** again. |
| It is busy right now. Try again in a moment. | The agent is in the middle of something. Press **Retry**; your message is kept. |
| It changed since you looked. Check it again. | Someone pushed to the pull request. Look at the new checks, then merge again. |
| GitHub did not merge it. | A rule on GitHub is in the way. **Open on GitHub** shows which one. |
| GitHub did not allow that. | This GitHub login may not run checks or merge here. Do it on GitHub, or connect a login that may. |
| These checks cannot be run again from here. | They come from a service outside GitHub Actions. Start them again there. |

Only **Run failed checks again** and **Merge** change anything on GitHub. **Fix with agent** talks to your agent.
