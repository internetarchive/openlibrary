// If you change how the code review bot behaves here, update docs/code-review-bot.md to match.
// The `post` job: re-fetches the reviewed diff, runs gate.cjs again, and posts one batched review.
// It publishes nothing the gate rejects, whatever `analyze` uploaded.
'use strict';

const gate = require('./gate.cjs');
const { renderSummaryComment, historyEntry } = require('./summary_comment.cjs');
const {
    filterDiff,
    headIsCurrent,
    supersededMarker,
    supersededCommit,
    rereviewedMarker,
    rereviewedShas,
    reviewMarker,
    heldBackReview,
    heldBackCleared,
    heldBackBlocking,
    botReviews,
    diffAnchors,
    threadKind,
    SUGGESTION_MARKER,
    isSuggestionThread
} = require('./shared.cjs');

// The review's verdict. Only APPROVE or REQUEST_CHANGES clears a pending review request; COMMENT
// leaves it pending. Findings request changes. A clean review approves only when none of the bot's
// own threads is still open, so it never approves while the status is red; an unknown (null)
// count gives COMMENT. GitHub rejects (422) a verdict on your own PR, so the bot's PRs get COMMENT.
const selectReviewEvent = ({ selfAuthored, findingCount, unresolvedOwnThreads }) => {
    if (selfAuthored) return 'COMMENT';
    if (findingCount > 0) return 'REQUEST_CHANGES';
    if (unresolvedOwnThreads !== 0) return 'COMMENT';
    return 'APPROVE';
};

// A COMMENT on the bot's own PR doesn't clear the team's review request, so `post` removes it.
const shouldDismissTeamRequest = ({ selfAuthored, event }) => {
    return selfAuthored && event === 'COMMENT';
};

// A re-review with no new findings isn't posted when it wouldn't change the bot's verdict: the bot's
// latest review stays the one review, and lists each later commit it also covers. The summary comment
// shows the result. Merging needs only the `code-review` status, so another review would only notify
// everyone again. A COMMENT never changes a verdict, so it matches any review.
const STATE_FOR_EVENT = { APPROVE: 'APPROVED', REQUEST_CHANGES: 'CHANGES_REQUESTED' };
const LATER_PREFIX = '*No new issues in later pushes:';
// How an earlier review is listed in the summary comment's history when the comment is first posted.
const REVIEW_STATE_LABEL = { APPROVED: 'Approved', CHANGES_REQUESTED: 'Changes requested', COMMENTED: 'Commented', DISMISSED: 'Dismissed' };
// The review to add this commit to: the bot's latest review, if its verdict is the one this pass would give.
const standingReview = ({ reviews, botLogin, event }) => {
    const ours = (reviews || []).filter(
        r =>
            r &&
            r.user &&
            r.user.login === botLogin &&
            r.state !== 'PENDING' &&
            /<!-- ol-pr-review-bot f=/.test(String(r.body || '')) &&
            !supersededCommit(r.body)
    );
    const last = ours.length ? ours[ours.length - 1] : null;
    if (!last) return null;
    return event === 'COMMENT' || STATE_FOR_EVENT[event] === last.state ? last : null;
};
// The bot's latest review that gave or lost a verdict, skipping COMMENTs, which never change one.
const latestVerdict = ({ reviews, botLogin }) => {
    const ours = (reviews || []).filter(
        r =>
            r &&
            r.user &&
            r.user.login === botLogin &&
            ['APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'].includes(r.state) &&
            /<!-- ol-pr-review-bot f=/.test(String(r.body || '')) &&
            !supersededCommit(r.body)
    );
    return ours.length ? ours[ours.length - 1] : null;
};
// Whether a review body has nothing visible: only hidden markers and whitespace.
const onlyMarkers = body => {
    let rest = String(body || '').trim();
    while (rest.startsWith('<!--')) {
        const end = rest.indexOf('-->');
        if (end < 0) return false;
        rest = rest.slice(end + 3).trim();
    }
    return rest === '';
};
// The review's body with `sha` added at time `at`: the visible list under its first line, and the marker at the end.
// A bare approval (only markers) gets only the marker, so it stays bare.
const rereviewedBody = (body, sha, at = new Date().toISOString()) => {
    const text = String(body || '');
    if (rereviewedShas(text).includes(sha)) return null;
    if (onlyMarkers(text)) return `${text}\n${rereviewedMarker(sha, at)}`;
    const shas = [...rereviewedShas(text), sha];
    const lines = text.split('\n');
    // Drop the old list wherever it is: marking the review addressed moves it down a line.
    const old = lines.findIndex(l => l.startsWith(LATER_PREFIX));
    if (old > 0) lines.splice(lines[old - 1] === '' ? old - 1 : old, lines[old - 1] === '' ? 2 : 1);
    const [first, ...rest] = lines;
    const line = `${LATER_PREFIX} ${shas.map(s => `\`${s.slice(0, 7)}\``).join(', ')}.*`;
    return `${[first, '', line, ...rest].join('\n')}\n${rereviewedMarker(sha, at)}`;
};

// On a re-review, the threads the model listed as fixed (review.resolved) that are still open and
// were started by the bot. An id the model invents, or a human's thread, is never touched.
const threadsToResolve = ({ threads, resolvedIds, botLogin }) => {
    const want = new Set(resolvedIds || []);
    const out = [];
    for (const t of threads || []) {
        if (!t || t.isResolved || !want.has(t.id)) continue;
        const c = t.comments && t.comments.nodes && t.comments.nodes[0];
        if (!c || !c.author || c.author.login !== botLogin) continue;
        out.push(t.id);
    }
    return out;
};

// Once every finding a review raised is fixed or dismissed, `post` edits that review to say so, as
// cubic does, so scrolling back through a PR shows no stale problems. Only the visible opening line
// changes: it is struck through under a new first line. The hidden markers that range, status and
// the weekly report read stay as they are, and this marker keeps a review from being edited twice.
const ADDRESSED_MARKER = '<!-- ol-pr-review-bot addressed -->';
const addressedBody = (body, { held = false } = {}) => {
    const text = String(body || '');
    if (text.includes(ADDRESSED_MARKER)) return null;
    const [first, ...rest] = text.split('\n');
    if (!first.trim() || first.startsWith('<!--')) return null;
    const note = held
        ? '✅ **Every finding in this review was fixed or dismissed.** The held-back part still needs a maintainer.'
        : '✅ **Every finding in this review was fixed or dismissed.**';
    return [note, '', `~~${first}~~`, ...rest, ADDRESSED_MARKER].join('\n');
};
// The bot's earlier reviews to mark: each blocking finding has a thread (so the marker's f= count
// matches its threads), every one of those threads is resolved or being closed by this run, and this
// run closed at least one of them, so reviews from before this change aren't edited in bulk.
// `threads` carry the id of the review their first comment belongs to.
const reviewsToMark = ({ reviews, threads, closing, botLogin, exclude }) => {
    const closingSet = new Set(closing || []);
    const out = [];
    for (const r of reviews || []) {
        if (!r || !r.user || r.user.login !== botLogin || r.id === exclude || r.state === 'PENDING') continue;
        const m = /<!-- ol-pr-review-bot f=(\d+)/.exec(String(r.body || ''));
        if (!m || !Number(m[1]) || String(r.body).includes(ADDRESSED_MARKER)) continue;
        const own = (threads || []).filter(t => t && t.reviewId === r.id);
        if (own.length < Number(m[1])) continue;
        if (!own.every(t => t.isResolved || closingSet.has(t.id))) continue;
        if (!own.some(t => closingSet.has(t.id))) continue;
        out.push(r);
    }
    return out;
};

// The commit to credit in the "Addressed in" note: the newest commit in this run's range that touched
// the thread's file (the fix is usually there), else the reviewed head. rangeShas is newest-first.
const fixedInSha = ({ rangeShas, pathShas, headSha }) => {
    const inRange = new Set(rangeShas || []);
    for (const sha of pathShas || []) if (inRange.has(sha)) return sha;
    return headSha;
};

// The collapsed "Prompt for AI agents" block under a finding, for a reader to paste into a coding
// agent. Only the gate's clean fields: no PR text, which could carry instructions for that agent.
const agentPrompt = (f, inThread) => {
    const where = f.path ? ` At \`${f.path}\`${f.line ? `, line \`${f.line}\`` : ''}:` : '';
    const reply = inThread ? 'reply in its thread with the reason and resolve the thread' : 'say why in a comment on the PR';
    const text = `Check if this issue is valid — if so, understand the root cause and fix it. If it isn't valid or won't be fixed in this PR, ${reply}.${where}\n\n<comment>${f.title}\n\n${f.body}</comment>`;
    // A fence longer than any run of backticks inside, so the text can't close it.
    const fence = '`'.repeat(Math.max(3, ...(text.match(/`+/g) || []).map(run => run.length + 1)));
    return `\n\n<details>\n<summary>Prompt for AI agents</summary>\n\n${fence}text\n${text}\n${fence}\n\n</details>`;
};

// ` · `path:line`` after a finding's title in the summary, when it has a path.
const location = f => (f.path ? ` · \`${f.path}${f.line ? `:${f.line}` : ''}\`` : '');

// One collapsed "Prompt for AI agents" block in the summary covering every published finding, in
// the shape Cubic uses, so a reader can hand them all to a coding agent at once. Gate fields only.
const combinedAgentPrompt = findings => {
    if (!findings.length) return '';
    const byFile = new Map();
    for (const f of findings) {
        const key = f.path || '';
        if (!byFile.has(key)) byFile.set(key, []);
        byFile.get(key).push(f);
    }
    const item = f => `<item${f.line ? ` location="${f.line}"` : ''}>${f.title}: ${String(f.body).replace(/\s*\n\s*/g, ' ')}</item>`;
    const files = [...byFile].map(([path, fs]) => (path ? `<file name="${path}">\n${fs.map(item).join('\n')}\n</file>` : fs.map(item).join('\n')));
    const text = `Check if each issue is valid — if so, understand the root cause and fix it. If one isn't valid or won't be fixed in this PR, say why in its thread, or in a comment on the PR if it has none.\n\n${files.join('\n\n')}`;
    // A fence longer than any run of backticks inside, so the text can't close it.
    const fence = '`'.repeat(Math.max(3, ...(text.match(/`+/g) || []).map(run => run.length + 1)));
    return `\n\n<details>\n<summary>Prompt for AI agents (${findings.length} open item${findings.length === 1 ? '' : 's'})</summary>\n\n${fence}text\n${text}\n${fence}\n\n</details>`;
};

// The line a re-review's summary opens with: what happened to the bot's earlier threads.
const threadStateLine = ({ addressed, dismissed, open }) => {
    const parts = [];
    if (addressed) parts.push(`${addressed} addressed`);
    if (dismissed) parts.push(`${dismissed} dismissed`);
    if (open) parts.push(`${open} still open`);
    if (!parts.length) return '';
    return `${open ? '' : '✅ '}Earlier findings: ${parts.join(', ')}.`;
};

// The ticket compliance section, as PR-Agent's ticket_markdown_logic (pr_agent/algo/utils.py)
// renders it. Each issue's level is computed from the model's lists, not chosen by the model.
// Only this repo's issues are shown. It does not affect the verdict or the status.
const MARKS = { 'Fully compliant': '✅', 'PR Code Verified': '✅', 'Partially compliant': '🔶', 'Not compliant': '❌' };
const renderTicketCompliance = (entries, owner, repo) => {
    const prefix = `https://github.com/${owner}/${repo}/issues/`.toLowerCase();
    const bullets = list => list.map(s => `- ${String(s).replace(/\s*\n\s*/g, ' ')}`).join('\n');
    const levels = [],
        heads = [];
    let out = '';
    for (const t of entries || []) {
        if (!String(t.ticket_url).toLowerCase().startsWith(prefix)) continue;
        const met = t.fully_compliant_requirements,
            notMet = t.not_compliant_requirements,
            human = t.requires_further_human_verification;
        if (!met.length && !notMet.length && !human.length) continue;
        const level = met.length
            ? notMet.length
                ? 'Partially compliant'
                : human.length
                  ? 'PR Code Verified'
                  : 'Fully compliant'
            : notMet.length
              ? 'Not compliant'
              : 'PR Code Verified';
        levels.push(level);
        const n = t.ticket_url.split('/').pop();
        heads.push(`#${n} ${MARKS[level]}`);
        out += `\n\n**[#${n}](${t.ticket_url}) - ${level}**`;
        if (met.length) out += `\n\nCompliant requirements:\n\n${bullets(met)}`;
        if (notMet.length) out += `\n\nNon-compliant requirements:\n\n${bullets(notMet)}`;
        if (human.length) out += `\n\nRequires further human verification:\n\n${bullets(human)}`;
    }
    if (!levels.length) return '';
    // Overall, as in PR-Agent: any mix of Fully compliant and PR Code Verified passes.
    let mark = '✅';
    if (levels.includes('Not compliant')) mark = levels.every(l => l === 'Not compliant') ? '❌' : '🔶';
    else if (levels.includes('Partially compliant')) mark = '🔶';
    // Collapsed: one line names each issue and its level, the requirements are folded underneath.
    return `\n\n<details>\n<summary>🎫 Linked issues ${mark}: ${heads.join(' · ')}</summary>${out}\n\n</details>`;
};

async function refetchDiff({ github, context, core, require, process }) {
    const sha = /^[0-9a-f]{40}$/;
    const { BASE_SHA: base, HEAD_SHA: head, FILES: files } = process.env;
    let paths = null;
    try {
        paths = files ? JSON.parse(files) : null;
    } catch (e) {
        paths = undefined;
    }
    const pathsOk = paths === null || (Array.isArray(paths) && paths.every(p => typeof p === 'string'));
    if (!sha.test(base) || !sha.test(head) || !pathsOk) {
        core.setFailed('Unexpected review range.');
        return;
    }
    const { data: diff } = await github.rest.repos.compareCommitsWithBasehead({
        owner: context.repo.owner,
        repo: context.repo.repo,
        basehead: `${base}...${head}`,
        headers: { accept: 'application/vnd.github.v3.diff' }
    });
    // A re-review covers only the files analyze listed, before the model ran. The gate checks
    // review.diff; anchors are checked against the whole PR's diff.
    require('node:fs').writeFileSync('review.diff', paths ? filterDiff(diff, paths) : diff);
    require('node:fs').writeFileSync('pr.diff', diff);
}

async function validateAndPost({ github, context, core, require, process, sleep = ms => new Promise(r => setTimeout(r, ms)) }) {
    const fs = require('node:fs');
    const owner = context.repo.owner,
        repo = context.repo.repo;
    const prNumber = Number(process.env.PR);
    const headSha = process.env.HEAD_SHA;
    const inlineKeyIssues = process.env.INLINE_KEY_ISSUES !== 'false';

    // Nothing below runs unless the gate passes.
    let review = null;
    try {
        review = JSON.parse(fs.readFileSync('review.json', 'utf8'));
    } catch (e) {
        review = null;
    }
    const verdict = gate.check(review, fs.readFileSync('review.diff', 'utf8'));
    if (!verdict.publish) {
        // Return without failing: the status job decides pass or fail from analyze's outputs. Log no
        // reason, count or text, because the log is public.
        core.info('Nothing public to post for this commit; the code-review status job decides the gate.');
        return;
    }
    // analyze already took out anything held back, so the gate must hold back nothing more. If it
    // would (this diff differs from analyze's), post nothing: `status` doesn't know about it.
    if (verdict.heldBack) {
        core.setFailed('The review did not pass the gate again; not posting.');
        return;
    }
    // Everything below renders from the allowlisted copy only.
    review = verdict.clean;
    // From analyze's gate: whether part of the review was held back, and whether that part blocks. It
    // doesn't once a maintainer has cleared a held-back part on this PR (see heldBackCleared below).
    const heldBack = process.env.HELD_BACK === 'true';
    let heldBackBlocks = heldBack && process.env.WITHHELD_BLOCKING === 'true';

    // Where comments can go: the whole PR's diff, so a re-review can still put a finding on a file
    // changed before the last review. GitHub rejects an anchor outside the PR's diff.
    const anchors = diffAnchors(fs.readFileSync(fs.existsSync('pr.diff') ? 'pr.diff' : 'review.diff', 'utf8'));
    const anchorable = anchors.lines;

    // Every finding that blocks gets a thread, so the author can reply to it and a later review can
    // resolve it (see threadKind): a line comment, or a comment on the whole file when there's no line
    // to use. Low severity findings are suggestions: a line comment that never blocks when there's a
    // change to apply, otherwise an item in the summary. A finding about no file the PR changes is a
    // note in the summary that doesn't block (analyze counts it the same way).
    const inline = [],
        inlineFindings = [],
        fileLevel = [],
        orphaned = [],
        notes = [],
        suggestions = [],
        suggestionComments = [],
        suggestionFindings = [];
    const heading = (f, label = (f.severity || 'note').toUpperCase()) => `**${label} · ${gate.dimensions[f.dimension]} — ${f.title}**\n\n${f.body}`;
    // A one-click suggestion; an empty one deletes the range. Dropped if it changes nothing.
    const suggestionBlock = f => {
        // oxlint-disable-next-line eqeqeq -- loose on purpose: null or undefined
        if (f.suggestion == null) return '';
        const start = Number(f.start_line || f.line);
        const range = Array.from({ length: Number(f.line) - start + 1 }, (_, i) => anchorable.get(f.path).get(start + i));
        // A trailing newline would add a blank line when applied.
        const text = f.suggestion.replace(/\n$/, '');
        if (text === range.join('\n')) {
            core.warning(`Dropped suggestion on ${f.path}:${start}-${f.line} (no change).`);
            return '';
        }
        // Longer than any backtick run inside, so the suggestion can't close the fence.
        const fence = '`'.repeat(Math.max(2, ...(text.match(/`+/g) || []).map(r => r.length)) + 1);
        return text === '' ? `\n\n${fence}suggestion\n${fence}` : `\n\n${fence}suggestion\n${text}\n${fence}`;
    };
    const lineComment = (f, body) => {
        const start = f.start_line || f.line;
        const c = { path: f.path, line: Number(f.line), side: 'RIGHT', body };
        if (Number(start) !== Number(f.line)) {
            c.start_line = Number(start);
            c.start_side = 'RIGHT';
        }
        return c;
    };
    for (const f of review.findings || []) {
        if (f.severity === 'low') {
            const block = inlineKeyIssues && threadKind(f, anchors) === 'line' ? suggestionBlock(f) : '';
            if (block) {
                suggestionComments.push(lineComment(f, `${SUGGESTION_MARKER}\n${heading(f, "Suggestion (won't block)")}\n\nApply it or ignore it.${block}`));
                suggestionFindings.push(f);
            } else suggestions.push(f);
            continue;
        }
        // .pr_agent.toml inline_key_issues = false keeps every finding in the review summary.
        if (!inlineKeyIssues) {
            orphaned.push(f);
            continue;
        }
        const kind = threadKind(f, anchors);
        if (!kind) {
            notes.push(f);
            continue;
        }
        if (kind === 'file') {
            // No line of it in the diff: a comment on the whole file, or, if GitHub won't take that,
            // on the first line of the file's first hunk.
            const onFile = { ...f, start_line: undefined, line: undefined };
            fileLevel.push({
                finding: onFile,
                path: f.path,
                body: heading(onFile) + agentPrompt(onFile, true),
                fallback: anchors.firstHunk.get(f.path) || null
            });
            continue;
        }
        inline.push(lineComment(f, heading(f) + suggestionBlock(f) + agentPrompt(f, true)));
        inlineFindings.push(f);
    }

    // Blocking findings only: threads, and summary findings when inline comments are off or GitHub
    // rejected the threads. Suggestions and notes don't count.
    const blockingCount = () => inline.length + fileLevel.length + orphaned.length;
    const findingCount = blockingCount();
    const baseSha = process.env.BASE_SHA;
    // Set once the earlier threads are handled, for the summary comment.
    let stateLine = '';
    // Set when the PR moved on during the review; the summary opens with it.
    let supersededLine = '';
    // An earlier review whose held-back part still blocks: it keeps this review's verdict at
    // REQUEST_CHANGES, so the footer and the summary comment say why (#14495 got "No issues found"
    // with changes requested).
    let earlierHold = null;
    // No earlier review by the bot on this PR. Then the review carries what the summary comment would
    // say and no summary comment is posted, so one pass doesn't post the same result twice.
    let firstReview = false;
    const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
    // The line a review, and the summary comment, open with.
    const statusLine = () => {
        const short = headSha.slice(0, 7);
        const blocking = blockingCount();
        const suggested = suggestions.length + suggestionFindings.length;
        // A held-back part that blocks requests changes with nothing published to fix, so the status
        // line says why rather than "No blocking findings" over a request for changes.
        const held = !blocking && !superseded && (heldBackBlocks || earlierHold);
        if (held && !suggested && !notes.length) return `**Held for a maintainer** on \`${short}\`.`;
        if (!blocking && !suggested && !notes.length) return heldBack ? `**No published findings** on \`${short}\`.` : `**No issues found** on \`${short}\`.`;
        const counts = [
            blocking ? `**${plural(blocking, 'finding')}**` : held ? '**Held for a maintainer**' : '**No blocking findings**',
            suggested && plural(suggested, 'suggestion'),
            notes.length && plural(notes.length, 'note')
        ];
        return `${counts.filter(Boolean).join(' · ')} on \`${short}\``;
    };
    // Fixed text only: no count, and nothing about what was held back or why.
    // Staff can read the held-back part only if `analyze` kept an encrypted copy (held_back.cjs).
    const howToRead = process.env.HELD_BACK_KEPT === 'true' ? `\n> Staff can read it with \`scripts/show_held_back_findings.mjs ${prNumber}\`.` : '';
    const heldBackNote = () =>
        (heldBackBlocks
            ? '> [!IMPORTANT]\n> Part of this review was held back because it may be security-sensitive. A maintainer needs to look at this PR before it can merge.'
            : '> [!NOTE]\n> Part of this review was held back because it may be security-sensitive. None of it blocks this PR.') + howToRead;
    // The next step, the same in the review's footer and the summary comment's. Open threads from
    // earlier reviews count as feedback too.
    const hasFeedback = () => Boolean(blockingCount() || suggestions.length || suggestionFindings.length || notes.length || unresolvedOwnThreads);
    const nextStep = (where = '') =>
        hasFeedback()
            ? `Please address the feedback${where} before a maintainer reviews this PR`
            : heldBackBlocks || earlierHold
              ? 'Waiting for a maintainer to check the held-back review'
              : 'A maintainer will review this PR next';
    // A function, so a rejected post can render it again with every finding in the summary.
    const renderSummary = () => {
        // Only what this pass found: a status line, the findings that have no inline thread, one agent
        // prompt for them, and a one-line footer. The state of earlier findings, the linked issues and
        // the model's summary go in the summary comment, which is edited instead of repeated. A PR's first
        // review has no summary comment yet, so it carries the model's summary and the linked issues.
        let summary = [supersededLine, statusLine()].filter(Boolean).join('\n\n');
        if (heldBack) summary += `\n\n${heldBackNote()}`;
        if (firstReview && review.summary && review.summary.trim()) summary += `\n\n${review.summary.trim()}`;

        if (orphaned.length) {
            summary += `\n\n### ${inlineKeyIssues ? 'Findings without an in-diff anchor' : 'Findings'}\n\n${orphaned
                .map(
                    f =>
                        `- **${(f.severity || 'note').toUpperCase()} · ${gate.dimensions[f.dimension]} — ${f.title}**${location(f)}\n  ${String(f.body).replace(/\n/g, '\n  ')}`
                )
                .join('\n\n')}`;
        }
        if (suggestions.length) {
            summary += `\n\n### Suggestions (won't block)\n\n${suggestions.map(f => `- **${f.title}**${location(f)}\n  ${String(f.body).replace(/\n/g, ' ')}`).join('\n\n')}`;
        }
        if (notes.length) {
            summary += `\n\n### Notes (won't block)\n\nAbout code outside this PR's changes, so there's no thread to reply in. Reply in a comment on the PR if one doesn't apply.\n\n${notes
                .map(f => `- **${gate.dimensions[f.dimension]} — ${f.title}**${location(f)}\n  ${String(f.body).replace(/\n/g, '\n  ')}`)
                .join('\n\n')}`;
        }
        // After a rejected post the threads have moved into `orphaned`, so count them once.
        summary += combinedAgentPrompt([
            ...(inline.length ? inlineFindings : []),
            ...fileLevel.map(x => x.finding),
            ...orphaned,
            ...suggestions,
            ...suggestionFindings,
            ...notes
        ]);
        if (firstReview) summary += renderTicketCompliance(review.ticket_compliance, owner, repo);

        // One small line instead of callouts. Comments and re-requests are in the doc: most authors
        // just push, and a push gets its own review. "Not a security audit" is in the doc too.
        // The first part is the next step, which also says this isn't an approval. Suggestions count
        // as feedback: we want it taken seriously, and the author can judge what applies.
        const minutes = process.env.PUSH_REVIEW_MINUTES;
        const footer = [nextStep(' above'), '[How this bot works](https://github.com/internetarchive/openlibrary/blob/master/docs/code-review-bot.md)'];
        if (hasFeedback() && /^\d+$/.test(minutes || '')) footer.push(`Reviews new pushes after ${minutes} minutes`);
        summary += `\n\n<sub>${footer.join(' · ')}</sub>\n\n${reviewMarker(findingCount, heldBackBlocks)}`;
        if (supersededLine) summary += `\n${supersededMarker(headSha)}`;
        return summary;
    };
    // If the head moved during the review, the review is still real feedback on the commit it read, so
    // post it there, but only as a COMMENT: it must not approve or block a PR whose newest commit it
    // never saw. It also leaves the bot's earlier threads alone; the new head's review re-checks them,
    // and covers everything this review did (see supersededCommit, and range.cjs).
    const { data: livePr } = await github.rest.pulls.get({ owner, repo, pull_number: prNumber });
    const superseded = !headIsCurrent(headSha, livePr.head.sha);
    if (superseded) {
        // After a force-push the reviewed commit may no longer be in the PR, and a review can't be
        // posted on it. Then post nothing, as before: the new head gets its own review regardless.
        let inHistory = false;
        try {
            const { data: cmp } = await github.rest.repos.compareCommitsWithBasehead({ owner, repo, basehead: `${headSha}...${livePr.head.sha}` });
            inHistory = cmp.status === 'ahead';
        } catch (e) {
            core.info(`Could not compare ${headSha.slice(0, 8)} with the new head (${e.message}).`);
        }
        if (!inHistory) {
            core.info(
                `Head moved ${headSha.slice(0, 8)}->${String(livePr.head.sha).slice(0, 8)} and the reviewed commit is no longer in the PR (force-push); not posting. The new head gets its own review.`
            );
            return;
        }
        const reviewed = headSha.slice(0, 7),
            live = String(livePr.head.sha).slice(0, 7);
        core.info(`Head moved ${headSha.slice(0, 8)}->${String(livePr.head.sha).slice(0, 8)} during the review; posting it on ${reviewed} as a comment.`);
        supersededLine = `*This review is of \`${reviewed}\`. \`${live}\` was pushed while it ran, so this review neither approves nor blocks. \`${live}\` needs its own review: its \`code-review\` check says whether one will start or has to be requested.*`;
    }

    const selfAuthored = (livePr.user && livePr.user.login) === 'openlibrary-bot';

    // Before posting, because it decides the verdict: pick the bot's threads the model judged fixed or
    // dismissed for the resolve job, noting why on the thread's first comment, and count the bot's threads still
    // open. A GraphQL error must not fail the post; it leaves the count null, which means no APPROVE.
    let unresolvedOwnThreads = null;
    const toResolveIds = [];
    const noteEdits = [];
    // The bot's threads with the review each came from, for marking earlier reviews addressed.
    let ownThreads = null;
    if (!superseded) {
        try {
            let allThreads = [],
                tCursor = null;
            for (;;) {
                const page = await github.graphql(
                    `query($owner:String!,$repo:String!,$pr:Int!,$cursor:String){
             repository(owner:$owner,name:$repo){
               pullRequest(number:$pr){
                 reviewThreads(first:100, after:$cursor){
                   nodes { id isResolved isOutdated path line comments(first:1){ nodes { id author { login } body pullRequestReview { databaseId } } } }
                   pageInfo { hasNextPage endCursor }
                 }
               }
             }
           }`,
                    { owner, repo, pr: prNumber, cursor: tCursor }
                );
                const rt = page.repository.pullRequest.reviewThreads;
                allThreads = allThreads.concat(rt.nodes);
                if (!rt.pageInfo.hasNextPage) break;
                tCursor = rt.pageInfo.endCursor;
            }
            // Suggestion threads never block, so they don't decide whether a review was addressed.
            ownThreads = allThreads
                .filter(t => {
                    const c = t && t.comments && t.comments.nodes && t.comments.nodes[0];
                    return c && c.author && c.author.login === 'openlibrary-bot' && !isSuggestionThread(t);
                })
                .map(t => {
                    const r = t.comments.nodes[0].pullRequestReview;
                    return { id: t.id, isResolved: t.isResolved, reviewId: r ? r.databaseId : null };
                });
            const toResolve = threadsToResolve({ threads: allThreads, resolvedIds: review.resolved, botLogin: 'openlibrary-bot' });
            // A thread listed as both counts as fixed.
            const toDismiss = threadsToResolve({ threads: allThreads, resolvedIds: review.dismissed, botLogin: 'openlibrary-bot' }).filter(
                id => !toResolve.includes(id)
            );
            // Commits in the reviewed range, newest first, for the "Addressed in" note.
            let rangeShas = [];
            if (toResolve.length) {
                try {
                    const { data: cmp } = await github.rest.repos.compareCommitsWithBasehead({ owner, repo, basehead: `${baseSha}...${headSha}` });
                    rangeShas = (cmp.commits || []).map(c => c.sha).reverse();
                } catch (e) {
                    core.warning(`Could not list the reviewed commits: ${e.message}`);
                }
            }
            const byId = new Map(allThreads.filter(Boolean).map(t => [t.id, t]));
            let addressed = 0,
                dismissed = 0;
            for (const id of [...toResolve, ...toDismiss]) {
                const fixed = toResolve.includes(id);
                let note = 'Dismissed: a reply below shows this does not apply.';
                if (fixed) {
                    let sha = headSha;
                    try {
                        const path = byId.get(id).path;
                        if (path && rangeShas.length) {
                            const { data: touching } = await github.rest.repos.listCommits({ owner, repo, sha: headSha, path, per_page: 30 });
                            sha = fixedInSha({ rangeShas, pathShas: (touching || []).map(c => c.sha), headSha });
                        }
                    } catch (e) {
                        core.warning(`Could not find the commit that fixed thread ${id}: ${e.message}`);
                    }
                    note = `✅ Addressed in [\`${sha.slice(0, 7)}\`](https://github.com/${owner}/${repo}/commit/${sha})`;
                }
                // Noted on the bot's comment rather than as a reply, once the review is posted.
                const first = byId.get(id).comments.nodes[0];
                noteEdits.push({ threadId: id, commentId: first.id, body: `${first.body}\n\n${note}` });
                toResolveIds.push(id);
                if (fixed) addressed++;
                else dismissed++;
            }
            // The `resolve` job resolves these after this job ends. This job's tokens can't (#14533).
            if (toResolveIds.length) core.info(`Handing ${addressed} fixed and ${dismissed} dismissed review thread(s) to the resolve job.`);
            // Counted the way the status job counts, limited to the bot's threads, as if the resolve
            // job succeeds. If it fails, the status job still sees the thread open and stays red.
            unresolvedOwnThreads = allThreads.filter(t => {
                if (!t || t.isResolved || t.isOutdated || toResolveIds.includes(t.id) || isSuggestionThread(t)) return false;
                const c = t.comments && t.comments.nodes && t.comments.nodes[0];
                return !!(c && c.author && c.author.login === 'openlibrary-bot');
            }).length;
            stateLine = threadStateLine({ addressed, dismissed, open: unresolvedOwnThreads });
        } catch (e) {
            core.warning(`Thread enumeration failed; resolving no threads and not auto-approving: ${e.message}`);
        }
    }

    // A human's open thread doesn't stop APPROVE, though it keeps the status red. The status, not
    // the verdict, is what merging requires.
    // Never approve while a blocking part is held back, from this review or an earlier one a
    // maintainer hasn't dismissed: count it as one more finding.
    // The PR's reviews so far, for the earlier hold and for the quiet path below.
    let earlier = null;
    if (!superseded) {
        earlier = await github.paginate(github.rest.pulls.listReviews, { owner, repo, pull_number: prNumber, per_page: 100 });
        // A maintainer already cleared a held-back part on this PR (see heldBackCleared).
        if (heldBackCleared(botReviews(earlier))) heldBackBlocks = false;
        firstReview = botReviews(earlier).length === 0;
    }
    let blocked = heldBackBlocks;
    if (!superseded && !blocked) {
        earlierHold = heldBackReview(botReviews(earlier));
        blocked = earlierHold !== null;
    }
    let event = superseded ? 'COMMENT' : selectReviewEvent({ selfAuthored, findingCount: findingCount + (blocked ? 1 : 0), unresolvedOwnThreads });
    let summary = renderSummary();

    // For the next step, which writes it with a token that can comment (see summary_comment.cjs). The
    // summary comment describes the PR's head, so a superseded review leaves it to the head's review.
    const writeSummaryComment = reviewUrl => {
        if (firstReview) return;
        // Fixed text and a link only, like heldBackNote: nothing about what was held back.
        let held = heldBack ? heldBackNote() : '';
        if (!held && earlierHold) {
            const which = earlierHold.commit_id ? ` of \`${String(earlierHold.commit_id).slice(0, 7)}\`` : '';
            const link = String(earlierHold.html_url || '').startsWith('https://github.com/')
                ? `[earlier review${which}](${earlierHold.html_url})`
                : `earlier review${which}`;
            held = `> [!IMPORTANT]\n> Part of an ${link} was held back as possibly security-sensitive, so changes are still requested. A maintainer needs to look at it, then dismiss that review.`;
        }
        const next = nextStep();
        const minutes = process.env.PUSH_REVIEW_MINUTES;
        const footer = [
            next,
            '[How this bot works](https://github.com/internetarchive/openlibrary/blob/master/docs/code-review-bot.md)',
            /^\d+$/.test(minutes || '') ? `Updated after each review; new pushes are reviewed after ${minutes} minutes` : 'Updated after each review'
        ];
        const body = renderSummaryComment({
            headSha,
            status: statusLine(),
            reviewUrl,
            stateLine,
            // The range comes from analyze's job outputs, set before the model ran.
            incremental: process.env.INCREMENTAL === 'true',
            modelSummary: review.summary,
            heldBackNote: held,
            ticketCompliance: renderTicketCompliance(review.ticket_compliance, owner, repo),
            footer: footer.join(' · ')
        });
        const entry = historyEntry({ sha: headSha, at: new Date().toISOString(), status: statusLine(), reviewUrl });
        // The comment is first posted on the second review, so its history starts with the reviews before it.
        const seed = botReviews(earlier || [])
            .filter(r => r.commit_id && r.submitted_at && String(r.html_url || '').startsWith('https://github.com/'))
            .reverse()
            .map(r => historyEntry({ sha: r.commit_id, at: r.submitted_at, status: REVIEW_STATE_LABEL[r.state] || 'Reviewed', reviewUrl: r.html_url }));
        fs.writeFileSync('summary-comment.json', JSON.stringify({ body, entry, seed }));
        core.setOutput('summary_comment', 'true');
    };

    // Once the review is up, or the commit added to the standing review: note why on each thread the
    // model judged fixed or dismissed, hand them to the resolve job, and mark earlier reviews whose
    // findings are now all closed. Never fails the job.
    const finishThreads = async postedId => {
        // A failed edit still hands the thread on.
        for (const { threadId, commentId, body } of noteEdits) {
            try {
                await github.graphql(
                    `mutation($id:ID!,$body:String!){ updatePullRequestReviewComment(input:{pullRequestReviewCommentId:$id, body:$body}){ pullRequestReviewComment { id } } }`,
                    { id: commentId, body }
                );
            } catch (e) {
                core.warning(`Could not edit the comment on review thread ${threadId}: ${e.message}`);
            }
        }
        core.setOutput('resolve_thread_ids', JSON.stringify(toResolveIds));

        // As if the resolve job succeeds (as unresolvedOwnThreads does). Only the review's text is
        // edited: its verdict can't be, and the bot never dismisses a review, since a dismissal is how
        // a maintainer lifts a held-back part.
        if (!ownThreads || !toResolveIds.length) return;
        try {
            const reviews = await github.paginate(github.rest.pulls.listReviews, { owner, repo, pull_number: prNumber, per_page: 100 });
            for (const r of reviewsToMark({ reviews, threads: ownThreads, closing: toResolveIds, botLogin: 'openlibrary-bot', exclude: postedId })) {
                const body = addressedBody(r.body, { held: r.state !== 'DISMISSED' && heldBackBlocking(r.body) });
                if (!body) continue;
                try {
                    await github.rest.pulls.updateReview({ owner, repo, pull_number: prNumber, review_id: r.id, body });
                    core.info(`Marked review ${r.id} as addressed.`);
                } catch (e) {
                    core.warning(`Could not mark review ${r.id} as addressed: ${e.message}`);
                }
            }
        } catch (e) {
            core.warning(`Could not list reviews to mark as addressed: ${e.message}`);
        }
    };

    // See standingReview. Findings of any kind, and a held-back part (whose review a maintainer
    // dismisses to lift it), always get a review.
    const nothingNew = !heldBack && !blockingCount() && !suggestions.length && !suggestionComments.length && !notes.length;
    // A superseded review is no verdict, and the new head's review covers what it saw, so with nothing
    // to show it isn't posted at all.
    if (superseded && nothingNew) {
        core.setOutput('resolve_thread_ids', '[]');
        core.info(`Nothing new on ${headSha.slice(0, 8)}, which the PR moved past during the review; not posting.`);
        return;
    }
    const quiet = !superseded && nothingNew;
    // An approval stands until the bot's verdict changes, so a later pass that would approve again
    // comments instead: one with suggestions or notes is posted as a COMMENT, a clean one adds to the
    // bot's latest review.
    const standingVerdict = superseded ? null : latestVerdict({ reviews: earlier, botLogin: 'openlibrary-bot' });
    const approvedAlready = event === 'APPROVE' && standingVerdict !== null && standingVerdict.state === 'APPROVED';
    if (approvedAlready) event = 'COMMENT';
    // An approval with nothing to show is posted bare: GitHub shows "approved these changes" and the
    // summary comment has the rest. The body keeps only the hidden marker that range and status read.
    // The first review has no summary comment to point to, so it keeps its text.
    if (nothingNew && event === 'APPROVE' && !firstReview) summary = reviewMarker(findingCount, heldBackBlocks);
    // A verdict would have cleared the request; a COMMENT or an edit doesn't. GitHub's re-request
    // button requests the bot user, other requests the team.
    const clearReviewRequests = async () => {
        for (const who of [{ team_reviewers: ['openlibrary-agentic-code-reviewer'] }, { reviewers: ['openlibrary-bot'] }]) {
            try {
                await github.rest.pulls.removeRequestedReviewers({ owner, repo, pull_number: prNumber, reviewers: [], ...who });
            } catch (e) {
                core.warning(`Could not dismiss the review request: ${e.message}`);
            }
        }
    };
    const target = quiet && standingReview({ reviews: earlier, botLogin: 'openlibrary-bot', event });
    const targetBody = target && rereviewedBody(target.body, headSha);
    if (targetBody) {
        let added = false;
        try {
            await github.rest.pulls.updateReview({ owner, repo, pull_number: prNumber, review_id: target.id, body: targetBody });
            added = true;
        } catch (e) {
            core.warning(`Could not add ${headSha.slice(0, 8)} to review ${target.id} (${e.message}); posting a review instead.`);
        }
        if (added) {
            core.info(`No new findings; added ${headSha.slice(0, 8)} to review ${target.id} instead of posting another review.`);
            await finishThreads(null);
            await clearReviewRequests();
            writeSummaryComment(null);
            return;
        }
    }

    // One batched review. POST /pulls/{n}/comments returns 422 `pull_request_review_thread.base`
    // in practice (cli/cli#13358), while the same anchors in a batched review work. On a 422,
    // first move the inline comments into the summary (GitHub rejects a line it can't find in the
    // PR's diff), then fall back from a verdict to COMMENT, rather than fail and lose the review.
    const createReview = () =>
        github.rest.pulls.createReview({
            owner,
            repo,
            pull_number: prNumber,
            commit_id: headSha,
            event,
            body: summary,
            comments: [...inline, ...suggestionComments]
        });
    // createReview takes no file-level comments (422, "subjectType ... not defined"). With any, the
    // review is created pending, each file-level thread is added with GraphQL, and the review is
    // submitted with the verdict. Each failed thread falls back to the first line of the file's first
    // hunk, then to the summary, where it still blocks. GitHub allows one pending review per user per
    // PR, so a pending review left by an earlier failed run is deleted first, and so is this one if
    // anything fails before it is submitted.
    const addThread = async (reviewNodeId, input) => {
        const res = await github.graphql(`mutation($input:AddPullRequestReviewThreadInput!){ addPullRequestReviewThread(input:$input){ thread { id } } }`, {
            input: { pullRequestReviewId: reviewNodeId, ...input }
        });
        // On a file outside the PR's diff GitHub returns a null thread and no error.
        return (res && res.addPullRequestReviewThread && res.addPullRequestReviewThread.thread) || null;
    };
    const deletePending = id => github.rest.pulls.deletePendingReview({ owner, repo, pull_number: prNumber, review_id: id });
    const createWithFileThreads = async () => {
        const existing = await github.paginate(github.rest.pulls.listReviews, { owner, repo, pull_number: prNumber, per_page: 100 });
        for (const r of existing.filter(rev => rev.user && rev.user.login === 'openlibrary-bot' && rev.state === 'PENDING')) {
            core.warning(`Deleting pending review ${r.id} left by an earlier run.`);
            // A failed delete must not stop the review. If the pending review is still there, the
            // createReview below gets a 422, and the retry loop posts the review in one call.
            try {
                await deletePending(r.id);
            } catch (e) {
                core.warning(`Could not delete pending review ${r.id} (${e.message}).`);
            }
        }
        const { data: pending } = await github.rest.pulls.createReview({
            owner,
            repo,
            pull_number: prNumber,
            commit_id: headSha,
            body: summary,
            comments: [...inline, ...suggestionComments]
        });
        try {
            const failed = [];
            for (const x of fileLevel) {
                let thread = null;
                try {
                    thread = await addThread(pending.node_id, { path: x.path, subjectType: 'FILE', body: x.body });
                } catch (e) {
                    core.warning(`Could not add a file-level thread on ${x.path} (${e.message}).`);
                }
                if (!thread && x.fallback) {
                    try {
                        thread = await addThread(pending.node_id, { path: x.path, line: x.fallback.line, side: x.fallback.side, body: x.body });
                    } catch (e) {
                        core.warning(`Could not add a thread on ${x.path}:${x.fallback.line} either (${e.message}).`);
                    }
                }
                if (!thread) failed.push(x);
            }
            if (failed.length) {
                core.warning(`${failed.length} file-level finding(s) got no thread; they go in the summary.`);
                for (const x of failed) {
                    fileLevel.splice(fileLevel.indexOf(x), 1);
                    orphaned.push(x.finding);
                }
                summary = renderSummary();
            }
            return await github.rest.pulls.submitReview({ owner, repo, pull_number: prNumber, review_id: pending.id, event, body: summary });
        } catch (e) {
            try {
                await deletePending(pending.id);
            } catch (deleteError) {
                core.warning(`Could not delete pending review ${pending.id} (${deleteError.message}).`);
            }
            throw e;
        }
    };
    const postReview = () => (fileLevel.length ? createWithFileThreads() : createReview());
    // A 5xx can come back after GitHub created the review (#14292 got a 500 and no review), so
    // before posting again, look for it: a bot review on this commit, posted since we started,
    // that opens with this summary's first line.
    const startedAt = Date.now();
    const alreadyPosted = async () => {
        const reviews = await github.paginate(github.rest.pulls.listReviews, { owner, repo, pull_number: prNumber, per_page: 100 });
        const first = summary.split('\n')[0];
        return reviews.find(
            r =>
                r.user &&
                r.user.login === 'openlibrary-bot' &&
                r.commit_id === headSha &&
                Date.parse(r.submitted_at) >= startedAt - 60 * 1000 &&
                String(r.body || '').startsWith(first)
        );
    };
    const MAX_SERVER_RETRIES = 2;
    let serverErrors = 0;
    let posted;
    for (;;) {
        try {
            ({ data: posted } = await postReview());
            break;
        } catch (e) {
            if (e && e.status >= 500 && serverErrors < MAX_SERVER_RETRIES) {
                serverErrors++;
                await sleep(10 * 1000 * serverErrors);
                // GitHub may be failing reads too. Treat a failed check as "not found" so the retry
                // still runs: a rare duplicate review beats losing the review.
                let found;
                try {
                    found = await alreadyPosted();
                } catch (checkError) {
                    core.warning(`Could not check whether the review was posted (${checkError.message}); trying again anyway.`);
                }
                if (found) {
                    core.info(`GitHub returned ${e.status}, but review ${found.id} was posted; using it.`);
                    posted = found;
                    break;
                }
                core.warning(`GitHub returned ${e.status} posting the review; trying again (${serverErrors} of ${MAX_SERVER_RETRIES}).`);
                continue;
            }
            if (!e || e.status !== 422) throw e;
            // GitHub has answered 422 and still created the review (#14699 got the approval and then a
            // COMMENT copy of it), so look for it before posting again.
            let found;
            try {
                found = await alreadyPosted();
            } catch (checkError) {
                core.warning(`Could not check whether the review was posted (${checkError.message}); trying again anyway.`);
            }
            if (found) {
                core.info(`GitHub returned 422, but review ${found.id} was posted; using it.`);
                posted = found;
                event = { APPROVED: 'APPROVE', CHANGES_REQUESTED: 'REQUEST_CHANGES' }[found.state] || 'COMMENT';
                break;
            }
            if (suggestionComments.length) {
                // They never block, so move them to the summary before the blocking findings.
                core.warning(`The review was rejected (422: ${e.message}); posting it again with the suggestion comments in the summary.`);
                suggestions.push(...suggestionFindings);
                suggestionComments.length = 0;
                suggestionFindings.length = 0;
                summary = renderSummary();
            } else if (inline.length || fileLevel.length) {
                core.warning(`The review was rejected (422: ${e.message}); posting it again with the inline comments in the summary.`);
                orphaned.push(...(inline.length ? inlineFindings : []), ...fileLevel.map(x => x.finding));
                inline.length = 0;
                fileLevel.length = 0;
                summary = renderSummary();
            } else if (event !== 'COMMENT') {
                core.warning(`Verdict ${event} was rejected (422); posting as COMMENT instead.`);
                event = 'COMMENT';
            } else {
                throw e;
            }
        }
    }

    // This API has returned 2xx without changing anything (pr_autoresponder.md, Step 4), so check.
    const after = await github.paginate(github.rest.pulls.listReviews, {
        owner,
        repo,
        pull_number: prNumber,
        per_page: 100
    });
    if (!after.some(r => r.id === posted.id)) {
        core.setFailed(`createReview returned ${posted.id} but it is not present on the PR.`);
        return;
    }
    core.info(
        `Posted ${event} review ${posted.id}: ${inline.length} inline, ${suggestionComments.length} inline suggestions, ${fileLevel.length} file-level, ${orphaned.length} in summary, ${notes.length} notes.`
    );
    // Only once the review is up, so a failed post leaves the threads and their comments as they were.
    await finishThreads(posted.id);
    if (approvedAlready) await clearReviewRequests();

    if (!superseded) writeSummaryComment(`https://github.com/${owner}/${repo}/pull/${prNumber}#pullrequestreview-${posted.id}`);

    // See shouldDismissTeamRequest. Never fails the job. A superseded review leaves the request for the new head.
    if (!superseded && shouldDismissTeamRequest({ selfAuthored, event })) {
        try {
            await github.rest.pulls.removeRequestedReviewers({
                owner,
                repo,
                pull_number: prNumber,
                reviewers: [],
                team_reviewers: ['openlibrary-agentic-code-reviewer']
            });
            core.info('Dismissed the pending team review request (bot-authored PR, COMMENT posted).');
        } catch (e) {
            core.warning(`Could not dismiss the team review request: ${e.message}`);
        }
    }
}

module.exports = {
    refetchDiff,
    validateAndPost,
    selectReviewEvent,
    shouldDismissTeamRequest,
    standingReview,
    latestVerdict,
    rereviewedBody,
    onlyMarkers,
    threadsToResolve,
    fixedInSha,
    renderTicketCompliance,
    agentPrompt,
    threadStateLine,
    addressedBody,
    reviewsToMark,
    ADDRESSED_MARKER
};
