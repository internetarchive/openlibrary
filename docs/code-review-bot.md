# How the code review bot works

`@openlibrary-bot` reviews pull requests on this repository with Claude. It leaves one review per
pass, with inline comments on the problems it finds, and posts the `code-review` check that a PR
needs to merge. This page explains when it runs, what it checks, and what to do with its feedback.

The bot is a first reader, not a maintainer. Its approval is not a sign-off or a security audit,
and a person still reviews and merges every PR.

## When it reviews

```mermaid
flowchart TD
    subgraph starts["What starts a review"]
        direction LR
        open["PR opened (not as a draft) or marked ready for review"]
        push["New commits pushed"]
        ask["Someone comments @openlibrary-bot"]
    end
    open --> known{"Is the author a known contributor?"}
    known -- "yes, automatically" --> request["The review team is requested"]
    known -- "no, first-time contributor" --> manual["A maintainer requests the review by hand"]
    manual --> request
    push --> before{"Already reviewed by the bot?"}
    before -- "no" --> waitmaint["Waits for a maintainer to request the first review"]
    before -- "yes" --> quiet["Waits until 10 minutes pass with no new pushes"]
    quiet --> request
    ask --> allowed{"Is it a maintainer or the PR's author?"}
    allowed -- "yes" --> review
    allowed -- "no" --> nothing["No review; the bot replies once to say who can ask"]
    request --> review["Review runs"]
    review --> current{"Has the bot already reviewed this exact commit?"}
    current -- "no" --> posted["Review posted and the code-review check updated"]
    current -- "yes" --> matches{"Does the check match that review?"}
    matches -- "yes" --> same["Nothing new: no review runs, and the bot says so if you asked"]
    matches -- "no" --> repost["The check is re-posted from that review, without running the model"]
```

A review starts in one of these ways:

- **When a PR is opened or marked ready for review.** Opening a draft starts nothing. The review team
  (`openlibrary-agentic-code-reviewer`) is requested automatically if the author is a known
  contributor: an owner, member, collaborator or past contributor of this repository. A
  first-time contributor's PR waits for a maintainer to request the team, so drive-by PRs don't
  spend the bot's budget.
- **After new commits, once the pushes stop.** If the bot has reviewed the PR before, it reviews
  the new commits once 10 minutes pass with no further push (`push_review_delay_minutes` in
  [`.pr_agent.toml`](../.pr_agent.toml)). See [What happens when you push](#what-happens-when-you-push).
- **When someone asks.** Request a review from the `openlibrary-agentic-code-reviewer` team, use
  the re-request button next to `openlibrary-bot`, or comment `@openlibrary-bot` on the PR. The bot
  adds 👀 to your comment when the review starts. A maintainer can also comment
  `@openlibrary-bot full review` to review the whole PR again, even a commit already reviewed. See
  [What a re-review covers](#what-a-re-review-covers).

**Drafts** are reviewed when you ask, by any of the ways above. On their own, pushes to a draft are
reviewed only if it has the [`Bot: Fast Review` label](#labels) and the bot has reviewed it before.
When a draft is marked ready for review, the team is requested unless the bot already reviewed its
latest commit.

It never reviews a closed PR. If you ask for a review and there's nothing to review (a closed PR, or
a commit it already reviewed), the bot replies to say so.

A PR stacked on another PR's branch, rather than master, is reviewed the same way. For those,
GitHub would run the other branch's copy of the bot, which may not be merged yet, so a review
request instead starts the Code Review Action workflow on master, which runs master's copy.

### What happens when you push

- **Another push within the 10 minutes** cancels the wait and starts it over, so the review starts
  10 minutes after your *last* push. A burst of commits gets one review.
- **A push while a review is running** doesn't stop that review or waste it. When it finishes, if
  it found anything, the bot posts it on the commit it read, marked as superseded, as a comment that
  neither approves nor blocks. If it found nothing, nothing is posted. That commit's check changes
  to "Superseded by `<commit>`". Your new commit waits its own 10 quiet minutes, then gets its own
  review. That review also covers the changes the superseded
  one saw, so nothing it found is lost.
- **A force-push while a review is running** is the exception: the commit that review read is no
  longer part of the PR, so the review is dropped. The new head still gets its own review, of the
  whole PR.
- **Asking for a review during the wait** starts it right away instead.
- **Updating the branch from master** (the "Update branch" button, or merging master in) waits
  like any push. Then the bot re-reviews only files where you fixed a merge conflict by hand. If
  there were none, it doesn't run the model and the check gets the previous verdict.
- **pre-commit.ci's autofix commit** waits like any push of yours, then gets reviewed. It often
  lands while the review of your commit is running, which supersedes that review.
- **The `Bot: Fast Review` label** skips the wait; see [Labels](#labels).
- **No re-review** for pushes made by other bots, or PRs labelled `Bot: No Automation`. Ask for a review
  if you want one.

```mermaid
sequenceDiagram
    participant You
    participant Bot as Review bot
    You->>Bot: Push commit A
    Note over Bot: Waits until 10 minutes pass with no new pushes
    Bot->>Bot: Starts reviewing A
    You->>Bot: Push commit B while A is being reviewed
    Bot-->>You: Any findings in the review of A are posted on A as a comment. A's check says Superseded by B
    Note over Bot: Waits until 10 minutes pass with no new pushes after B
    Bot->>You: A review of B, covering the changes in A and B
```

### Who can ask for a review

```mermaid
flowchart TD
    who{"Who is asking?"}
    who -- "A maintainer" --> anyway["Any of the three ways works, and @openlibrary-bot full review reviews the whole PR again"]
    who -- "The PR's author" --> author["Re-request openlibrary-bot, or comment @openlibrary-bot on your PR"]
    who -- "Anyone else" --> other["The bot replies once to say who can ask; ask a maintainer"]
```

Commenting works for the PR's author and for these maintainers: `mekarpeles`, `cdrini`,
`hornc`, `scottbarnes`, `seabelis`, `RayBB` and `lokesh`. The PR's author can also use the
re-request button next to `openlibrary-bot` in the Reviewers sidebar, once the bot has reviewed
the PR. Requesting the review team needs triage or write access to the repository. If anyone else comments
`@openlibrary-bot`, the bot replies once on that PR to say who can ask.

### What a re-review covers

A re-review looks only at the files changed since the bot's last review, so it doesn't repeat
itself. Commits that only merge the base branch in are skipped. If nothing but base-branch merges
arrived, no new review runs and the check keeps the previous verdict. Files the PR leaves exactly
as they are on master are skipped too, so master's changes stay out of the review even when they
reached the branch some other way than a merge, such as copied in by hand. After a force-push that
rewrites the history it reviewed, the bot reviews the whole PR again.

On each re-review the bot also re-checks its own open comments, as described in
[Responding to a finding](#responding-to-a-finding).

**A full re-review.** The bot doesn't review a commit twice, and merging master in doesn't start a
review either. So after a change to the bot itself, an open PR keeps its old review until its
author pushes. To review the whole PR again now, a maintainer can comment
`@openlibrary-bot full review`, or run the Code Review Action workflow by hand with **full_review**
checked. Each full review is a complete run of the bot, so only the maintainers listed above can
start one. From the PR's author, the same comment starts an ordinary review.

### Stacked PRs

A PR can target another PR's branch instead of master, so it can be reviewed while the first one
is still open. The bot reviews such a PR against the branch it targets, so the review covers only
that PR's own changes, and merging the other branch into it counts as a base-branch merge.

When the PR it's stacked on merges, GitHub retargets this one to master, but its branch still has
the other PR's original commits. If that PR was squash-merged, those commits now differ from what's
on master, and the PR's diff mixes in the other PR's changes in any file both PRs touched. That
affects the Files tab and the bot alike. **Rebase onto master after the PR below yours merges.**
The next review is then a full review of your changes against master.

### If a review gets stuck or fails

If GitHub returns a server error (5xx) while the bot posts its review, the bot retries up to twice,
10 and 20 seconds apart. It first checks whether GitHub posted the review anyway, so it doesn't post
it twice. The job fails only if every attempt fails.

If the model's `review.json` doesn't match the expected format, the bot runs the model once more to
fix it. If it still doesn't match, the review is withheld.

Ask again: comment `@openlibrary-bot`, or re-request the review.

- If the bot hasn't posted a review for the PR's latest commit (the review failed, or the check
  says "No clean review for this commit."), asking again runs a full review.
- If it has, asking again doesn't review the same commit twice. It re-posts the `code-review`
  check from that review if the check is stuck or out of date, without running the model.
- To get a fresh review of a commit the bot already reviewed, push a new commit.

A maintainer can also open the failed run in the Actions tab and use **Re-run failed jobs**.

## What it checks

Every review covers five areas:

| Area | What it looks for |
|---|---|
| Correctness | Bugs, unhandled edge cases, callers that rely on the old behaviour, blocking calls on the async path, submodule pointers changed by accident |
| Security | Anything touching auth, sessions, redirects, user input in SQL, shell, files or templates |
| Accessibility | Templates, JS and CSS against WCAG 2.1 AA: alt text, labels, keyboard access, contrast |
| Test coverage | A missing test that would catch a real bug, and tests that check little and would break on harmless changes |
| Styleguide | Material problems only: unrelated edits, error-prone patterns, speculative abstractions, single-use trivial helpers (these block merging: inline them), code that repeats something the codebase or framework already has (these block merging: use the existing one), new tests that catch no nameable bug (these block merging: delete them), code comments that restate the code or narrate its history |

For database code, FastAPI, CSS and web components, it also checks the PR against the rules in
[`docs/core/database.md`](core/database.md), [`docs/core/fastapi-pages.md`](core/fastapi-pages.md),
[`docs/frontend/css.md`](frontend/css.md) and [`docs/frontend/web-components.md`](frontend/web-components.md).
It reads master's copy of each doc, so to change what the bot checks in those areas, update the doc.

It checks that the PR's title and description still match what the diff does, since maintainers read
the description and the title becomes the squash commit's message. When they don't, it leaves a note
that doesn't block merging. Edit the PR to fix it.

It also checks the PR against the issues it links to and lists which of their requirements the
PR meets, doesn't meet, or needs a person to verify.

**Security concerns about existing code are never posted publicly.** Code already on `master`
may be live on openlibrary.org, so the bot holds back any concern about it, and anything else in
the review that reads as security-related. A concern about code the PR itself adds isn't live yet,
so the bot posts it like any other finding, on the line that adds it; a security finding always
blocks. If it isn't sure which kind a concern is, it holds it back.

When part of a review is held back, the rest is still posted, with a note saying some of it was
held back. If the held-back part blocks, the bot requests changes and the `code-review` check fails
with "Feedback withheld for maintainer review." The `security-review` check is pending, which
starts a security review of the held-back part. The PR also gets the `Needs: Held-back Review` label,
so maintainers can find these PRs with a label search. Both stay through later reviews, until a
maintainer has looked at the PR, dismissed that review, and commented `@openlibrary-bot review` to
refresh the check (`scripts/show_held_back_findings.mjs <PR number> --dismiss "<why>"` does both).
Until then, the bot keeps requesting changes, even when a later review finds
nothing new. Such a review isn't posted (see "Re-reviews with nothing new" under [What you'll see](#what-youll-see)),
and the summary comment says that changes are still requested because of the held-back review, with a
link to it. After a maintainer has cleared a held-back part, a later one on the same PR is still noted
and kept for staff, but doesn't block.
The held-back text is never posted or logged. The bot keeps it only encrypted, as an artifact of the
review run that staff can read with `scripts/show_held_back_findings.mjs <PR number>`; the note on the
review says so. See [Reading held-back findings](code-review-held-back-findings.md).

The full instructions the bot follows are in
[`.github/workflows/code_review.md`](../.github/workflows/code_review.md).

## What you'll see

**The summary comment.** From its second review on a PR, the bot keeps one comment on the PR and
edits it after every review, so its overview isn't repeated each time you push. The first review
carries the overview itself, so one review doesn't post the same result twice. The comment shows:

- The result of the latest review, with a link to that review.
- What happened to the bot's earlier findings, for example "Earlier findings: 2 addressed, 1 still
  open."
- On a re-review, that it covered only the files changed since the last one.
- Anything the bot wants to say about the PR as a whole.
- A note while part of a review is held back (see the security note above).
- **🎫 Linked issues**, collapsed, when the PR links to issues: which of their requirements the PR
  meets.
- **Review history**, collapsed: each commit the bot reviewed, when, and what it found. Reviews
  from before the comment was posted are listed by their verdict.
- A last line with the next step: address the feedback before a maintainer reviews the PR, that a
  maintainer will review it next, or, while an earlier held-back review is open, that it's waiting
  for a maintainer to check it.

GitHub notifies you when the comment is first posted, not when it's edited.

**The review.** It carries what that review found. A re-review that finds nothing new isn't
posted, and a later approval with nothing to say has no text at all; see below. A review opens with one
status line, such as "**2 findings** · 1 suggestion on `abc1234`". When the only thing keeping the
PR from approval is a part held back for a maintainer, it opens with "**Held for a maintainer**"
instead. A PR's first review then has the bot's overview of the PR and the linked issues, which
later go in the summary comment. Then:

- **Inline comments** for findings that should be fixed before merging, each headed with its
  severity and area, for example **MEDIUM · Correctness — …**. Where the fix is small, the comment
  includes a suggestion you can apply in one click. A re-review can comment on any line the PR
  changes, not only the files changed since its last review. A finding about a whole file, or one
  with no line in the diff to sit on, is a comment on the file instead. Every finding that blocks
  has one of these threads, so you can always reply to it there.
- **Suggestions (won't block)** in the summary, for low-severity findings, findings the bot isn't
  sure about, and every test-coverage finding. When the bot has a change for one, such as deleting
  a comment that restates the code, it also comments on the lines with the change, headed
  **Suggestion (won't block)**, so you can apply it in one click. These comments never block
  merging, and you don't need to resolve them.
- **Notes (won't block)** in the summary, for findings about code outside the PR's changes, which
  have no thread. Reply in a comment on the PR if one doesn't apply.
- **Prompt for AI agents**, collapsed blocks you can paste into a coding agent: one under each
  inline comment, and one in the summary covering everything the review found.
- **A last line with the next step**, as in the summary comment. Treat suggestions as feedback
  too, and use your judgement on each.

**The verdict.** The review is one of:

- **Request changes** when there is at least one finding that blocks.
- **Approve** when there are none and none of the bot's earlier comments are still open. If a
  re-review found nothing at all, the approval has no text: the timeline shows "approved these
  changes", and the summary comment has the result.
- **Comment** otherwise. It's also a comment when the bot has already approved and a re-review has
  only suggestions or notes, since the approval still stands. It's always a comment on PRs the bot
  wrote itself and on a superseded review (one of a commit the PR moved past during the review).

**Re-reviews with nothing new.** When a re-review finds
nothing new (no findings, suggestions or notes), and posting it wouldn't change the bot's verdict,
the bot doesn't post another review. It edits its latest review to list the new commit under "No new
issues in later pushes", updates the summary comment, and the `code-review` check is decided as
usual. Merging needs the check, not a review, so another review would only send everyone another
notification. For example:

- After an approval, a clean re-review adds to the bot's latest review.
- While the bot requests changes, because a finding is still open or an earlier review held part of
  itself back, a re-review that finds nothing new adds to the review that requested them.
- Once the last finding is fixed, the bot approves, with no text, since that changes its verdict.

A re-review that holds part of itself back is always posted, since a maintainer lifts the hold by
dismissing that review. The first review of a PR is always posted too.

**The `code-review` check.** This check is required to merge. It shows:

| Check | Message | Meaning |
|---|---|---|
| ⏳ pending | Review in progress. | The bot is reviewing this commit. |
| ⏳ pending | `<time>` UTC: review starts if there are no more pushes. To start it now, re-request review from openlibrary-bot. | A re-review starts 10 minutes after the last push. Re-requesting the review starts it right away. |
| ⏳ pending | `<time>` UTC: review starts now (Bot: Fast Review label). | The PR, or an issue it links to, has the `Bot: Fast Review` label, so the re-review starts without waiting. |
| ⏳ pending | Not reviewed at this commit. If no review starts, re-request review from openlibrary-bot. | A reviewed PR was marked ready for review with a commit that has no check yet. A review is normally being requested at the same time. |
| ⏳ pending | New commits since the last review. Re-request review from openlibrary-bot to review them. | This push doesn't start a re-review (for example, the PR is labelled `Bot: No Automation`). |
| ⏳ pending | Not reviewed yet. A maintainer can request review from openlibrary-agentic-code-reviewer. | No review has been requested yet. |
| ⏳ pending | Superseded by `<commit>`: the PR changed during the review. | New commits arrived mid-review. The review was posted on this commit; the newest commit's check says when it will be reviewed. |
| ❌ failure | N findings to address. | The review found problems that block. |
| ❌ failure | N unresolved review threads. | No blocking findings, but some review threads are still open. |
| ❌ failure | Feedback withheld for maintainer review. | Part of the review was held back. See the security note above. |
| ❌ failure | No clean review for this commit. | The review failed to post. Ask for a new review. |
| ❌ failure | Review findings count unavailable. | The review ran but its result couldn't be read. Ask for a new review. |
| ❌ failure | Review threads unavailable. | GitHub didn't return the PR's review threads, so they couldn't be counted. Ask for a new review. |
| ✅ success | Review passed; all feedback resolved. | Clean review, and no open threads. |

The check passes only when the latest commit has a clean review with no blocking findings, **and**
no review thread on the PR is unresolved, including threads people opened. A thread on lines that
a later push changed (GitHub marks it "outdated") doesn't count, and neither does one of the bot's
**Suggestion (won't block)** comments. After each new push, the check
waits for that commit's review.

**The `security-review` check.** The bot sets it with `code-review` on each commit it reviews:
pending while part of a review is held back (see the security note above), which starts a security
review, and success on a PR that never had a held-back part. Once a held review is dismissed, the bot
leaves it to the security review. It isn't required to merge.

## Responding to a finding

```mermaid
flowchart TD
    finding["Inline comment from the bot"] --> choice{"What do you do?"}
    choice -- "Fix it and push" --> recheck["Next re-review checks the code"]
    recheck -- "fixed" --> addressed["Bot notes ✅ Addressed in &lt;commit&gt; and resolves the thread"]
    recheck -- "not fixed" --> open["Thread stays open"]
    choice -- "Disagree" --> reply["Reply in the thread with your reasoning"]
    reply --> weigh["The re-review after your next push reads the reply"]
    weigh -- "convinced" --> dismissed["Bot notes Dismissed and resolves the thread"]
    weigh -- "not convinced" --> open
    choice -- "Resolve it yourself" --> resolved["Thread resolved by you"]
```

- **Fix it.** Push the fix. On the next re-review the bot checks the code. If it's fixed, the bot
  adds **✅ Addressed in `<commit>`** to its comment and resolves the thread. Threads are resolved
  by `github-actions`.
- **Disagree.** Reply in the thread and say why. On its next re-review the bot reads replies from
  the PR's author and the repository's members. If a reply shows the finding is wrong or out of
  scope, the bot notes **Dismissed** and resolves the thread. A reply that only asks it to dismiss
  isn't enough.

  The bot doesn't answer in the thread, and a reply alone doesn't start a re-review. Asking
  again doesn't help either, because the bot doesn't review the same commit twice. So the bot
  reads your reply only after your next push. If you have nothing more to push, resolve the
  thread yourself or ask a maintainer to.
- **Resolve it yourself.** The PR's author and anyone with write access can resolve a thread. Use
  your judgment; the bot can be wrong.

When the bot closes the last open finding of one of its earlier reviews, it edits that review to
open with **✅ Every finding in this review was fixed or dismissed.** and strikes through its old
status line. That way an old review never shows a problem that's already gone. Only the text
changes: the review's verdict stays as it was, and the bot never dismisses its own reviews. A
review with a finding that had no thread is left as it is, since the bot can't tell whether that
finding was fixed.

A few more things worth knowing:

- **Suggestions (won't block)** are in the review summary, not threads. Nothing to resolve: use
  them or don't.
- **Changing the lines under a comment** makes GitHub mark its thread "outdated". An outdated
  thread doesn't hold up the `code-review` check, but the bot still re-checks it and resolves it
  once the problem is fixed.
- **A finding the bot still sees** stays open; it doesn't post the same finding again. Before
  uploading a review, the bot drops any finding within 3 lines of one of its own open threads in
  the same file, even if it's worded differently. Threads that are resolved or outdated don't count.

If the bot gets something wrong in a way worth fixing, open an issue with the `Theme: Bots` label.

## Settings

The bot reads [`.pr_agent.toml`](../.pr_agent.toml) from the base branch, so a PR's changes to it
take effect after it merges. The file uses [PR-Agent](https://docs.pr-agent.ai/)'s format and key
names, though Open Library doesn't run PR-Agent itself.

| Setting | What it does |
|---|---|
| `handle_push_trigger` | Re-review after new commits (on) |
| `push_review_delay_minutes` | How long to wait with no new pushes before that re-review. The `Bot: Fast Review` label skips it (10) |
| `push_trigger_ignore_bot_commits`, `push_trigger_ignore_merge_commits` | Skip pushes by bots, and pushes that only merge the base branch |
| `require_*_review` | Turn each review area on or off; security can't be turned off |
| `require_ticket_analysis_review` | Check the PR against its linked issues |
| `inline_key_issues` | Post findings as inline comments, or put them all in the summary |
| `num_max_findings` | Cap the findings per review |

## Labels

A maintainer can add these labels to a PR to change what the bot does with it.

| Label | What it does |
|---|---|
| `Bot: Fast Review` | Skips the wait after a push, so each push is reviewed right away instead of after 10 quiet minutes. Put it on the PR, or on an issue the PR links to, to cover every PR for that issue. It's also the only way pushes to a draft are reviewed without asking. |
| `Bot: No Automation` | The bot doesn't re-review pushes to the PR. A review can still be requested by hand. |

How `Bot: Fast Review` is applied:

- **Linked issues count.** The bot looks for the issue number in the PR description, then the branch
  name, then the title, for up to 5 issues. "Part of #123" and "Closes #123" both count.
- **Only re-reviews.** It skips the wait on a PR that already has a first review. The first review
  is still a maintainer's call.
- **Read at push time.** Adding the label while a wait is already running doesn't end that wait;
  re-request review from openlibrary-bot to start the review now.

## How it's built

The review runs in GitHub Actions, in separate jobs so that the job that reads the PR can't
write anything:

```mermaid
flowchart LR
    analyze["analyze: Claude reads the PR as plain files and writes review.json. No write access."] --> post["post: checks review.json, posts the review and updates the summary comment. No model."]
    post --> resolve["resolve: resolves the threads post lists. No model."]
    resolve --> status["status: posts the code-review check. No model."]
    pending["pending: marks the check as in progress"] --> status
```

- **`analyze`** never runs the PR's code. It extracts the PR as plain files, and Claude can only
  read them and write `review.json`. It has no shell, no web access and no write access to the
  repository, so instructions hidden in a PR can change what the review says, but not what the
  workflow does.
  Before uploading `review.json`, it removes what it holds back, and uploads that part only
  encrypted, for staff.
- **`post`** re-checks `review.json` before posting: it posts nothing from a malformed review,
  and nothing security-related except a concern on lines the PR adds. It then updates the summary
  comment from the same checked copy.
- **`resolve`** resolves the threads `post` lists, with a token that exists only while that job
  runs.
- **`status`** decides the `code-review` check from the posted review and the PR's live threads.

A weekly report on how the bot is doing runs on Sundays. It opens an issue only when something
needs attention, and always writes its numbers to the workflow run's summary.

| File | Purpose |
|---|---|
| [`.github/workflows/code_review_action.yml`](../.github/workflows/code_review_action.yml) | The review workflow |
| [`.github/workflows/code_review.md`](../.github/workflows/code_review.md) | The bot's instructions |
| [`.github/workflows/code_review_awaiting.yml`](../.github/workflows/code_review_awaiting.yml) | Marks new commits pending, and starts re-reviews after pushes |
| [`.github/workflows/auto_assign_reviewer.yml`](../.github/workflows/auto_assign_reviewer.yml) | Requests the review on new PRs |
| [`.github/workflows/code_review_report.yml`](../.github/workflows/code_review_report.yml) | The weekly report |
| [`.github/scripts/code_review/`](../.github/scripts/code_review/) | The scripts the workflows run |
| [`.pr_agent.toml`](../.pr_agent.toml) | Settings |
| [`scripts/show_held_back_findings.mjs`](../scripts/show_held_back_findings.mjs) | Shows staff what a review held back |
