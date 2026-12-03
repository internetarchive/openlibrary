// If you change how the code review bot behaves here, update docs/code-review-bot.md to match.
// The bot's one summary comment on a PR, edited in place on every review: the latest result, the state
// of its earlier findings, the linked issues and a history of its passes. Reviews carry only the
// findings, so a push that changes nothing doesn't repeat any of this.
//
// `post` renders the comment from the gate's clean copy and writes it to summary-comment.json;
// `upsertSummaryComment` runs in a later step with a token that can write issue comments, keeps the
// history from the existing comment and creates or edits it. Neither runs a model.
'use strict';

const SUMMARY_MARKER = '<!-- ol-pr-review-bot summary -->';
const HISTORY_START = '<!-- ol-pr-review-bot history -->';
const HISTORY_END = '<!-- ol-pr-review-bot /history -->';
const HISTORY_SLOT = '<!-- ol-pr-review-bot history-slot -->';
const MAX_HISTORY = 30;
// What `post` writes: only these shapes are kept from a comment someone may have edited.
const HISTORY_LINE = /^- `[0-9a-f]{7}` · [^\n<]{1,300}$/;

// One line for the history: the commit, when, the status line, and a link to the review if one was posted.
const historyEntry = ({ sha, at, status, reviewUrl }) => {
    const when = String(at)
        .replace(/:\d\d(\.\d+)?Z$/, ' UTC')
        .replace('T', ' ');
    const text = String(status).replace(/\s*\n\s*/g, ' ');
    return `- \`${sha.slice(0, 7)}\` · ${when} · ${text}${reviewUrl ? ` · [review](${reviewUrl})` : ''}`;
};

// The history lines `post` wrote into an earlier version of the comment, newest first.
const parseHistory = body => {
    const text = String(body || '');
    const start = text.indexOf(HISTORY_START),
        end = text.indexOf(HISTORY_END);
    if (start < 0 || end < start) return [];
    return text
        .slice(start + HISTORY_START.length, end)
        .split('\n')
        .map(l => l.trim())
        .filter(l => HISTORY_LINE.test(l));
};

// The comment without its history, which upsertSummaryComment fills in at HISTORY_SLOT.
const renderSummaryComment = ({ headSha, status, reviewUrl, stateLine, incremental, modelSummary, heldBackNote, ticketCompliance, footer }) => {
    const parts = [
        SUMMARY_MARKER,
        `### Code review of \`${headSha.slice(0, 7)}\``,
        `${status}${reviewUrl ? ` [See the review.](${reviewUrl})` : ''}`,
        stateLine,
        incremental ? '*Re-reviewed only the files changed since my last review, skipping merges of the base branch.*' : '',
        modelSummary && modelSummary.trim(),
        heldBackNote
    ].filter(Boolean);
    return `${parts.join('\n\n')}${ticketCompliance || ''}\n\n${HISTORY_SLOT}\n\n<sub>${footer}</sub>`;
};

// The rendered comment with `entry` added to the top of the history kept from `previous`.
const withHistory = (rendered, entry, previous) => {
    const lines = [entry, ...parseHistory(previous).filter(l => l !== entry)].slice(0, MAX_HISTORY);
    const block = `<details>\n<summary>Review history (${lines.length})</summary>\n\n${HISTORY_START}\n${lines.join('\n')}\n${HISTORY_END}\n\n</details>`;
    return rendered.replace(HISTORY_SLOT, block);
};

// The bot's summary comment on the PR, if it has one.
const findSummaryComment = (comments, botLogin) =>
    (comments || []).find(c => c && c.user && c.user.login === botLogin && String(c.body || '').startsWith(SUMMARY_MARKER)) || null;

async function upsertSummaryComment({ github, context, core, require, process }) {
    const fs = require('node:fs');
    let input;
    try {
        input = JSON.parse(fs.readFileSync('summary-comment.json', 'utf8'));
    } catch (e) {
        core.info('No summary comment to write.');
        return;
    }
    const prNumber = Number(process.env.PR);
    if (!prNumber || !input || typeof input.body !== 'string' || !input.body.startsWith(SUMMARY_MARKER) || !HISTORY_LINE.test(String(input.entry))) {
        core.setFailed('Unexpected summary comment.');
        return;
    }
    const { owner, repo } = context.repo;
    const comments = await github.paginate(github.rest.issues.listComments, { owner, repo, issue_number: prNumber, per_page: 100 });
    const existing = findSummaryComment(comments, 'openlibrary-bot');
    const body = withHistory(input.body, input.entry, existing && existing.body);
    if (existing) {
        await github.rest.issues.updateComment({ owner, repo, comment_id: existing.id, body });
        core.info(`Updated summary comment ${existing.id}.`);
    } else {
        const { data } = await github.rest.issues.createComment({ owner, repo, issue_number: prNumber, body });
        core.info(`Posted summary comment ${data.id}.`);
    }
}

module.exports = {
    SUMMARY_MARKER,
    historyEntry,
    parseHistory,
    renderSummaryComment,
    withHistory,
    findSummaryComment,
    upsertSummaryComment
};
