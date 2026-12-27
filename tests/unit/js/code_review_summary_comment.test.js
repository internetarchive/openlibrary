// Tests for the bot's one summary comment per PR (summary_comment.cjs): rendering, the history kept
// across edits, and the step that creates or edits the comment.
import { test } from 'vitest';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import yaml from 'js-yaml';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..');
const load = createRequire(import.meta.url);
const sc = load(join(ROOT, '.github', 'scripts', 'code_review', 'summary_comment.cjs'));
const SHA = c => c.repeat(40);

const rendered = (extra = {}) =>
    sc.renderSummaryComment({
        headSha: SHA('a'),
        status: '**No issues found** on `aaaaaaa`.',
        reviewUrl: null,
        stateLine: '',
        incremental: false,
        modelSummary: '',
        heldBackNote: '',
        ticketCompliance: '',
        footer: 'A maintainer will review this PR next',
        ...extra
    });

test('renderSummaryComment: opens with the marker and status, and leaves a slot for the history', () => {
    const body = rendered({ reviewUrl: 'https://github.com/o/r/pull/1#pullrequestreview-9', stateLine: 'Earlier findings: 1 still open.', incremental: true });
    assert.ok(
        body.startsWith(
            `${sc.SUMMARY_MARKER}\n\n### Code review of \`aaaaaaa\`\n\n**No issues found** on \`aaaaaaa\`. [See the review.](https://github.com/o/r/pull/1#pullrequestreview-9)`
        )
    );
    assert.match(body, /\n\nEarlier findings: 1 still open\.\n\n\*Re-reviewed only the files changed/);
    assert.match(body, /<!-- ol-pr-review-bot history-slot -->\n\n<sub>A maintainer will review this PR next<\/sub>$/);
    assert.doesNotMatch(rendered(), /Re-reviewed only|See the review/);
});

test('historyEntry: the short commit, the time in UTC, the status, and the review link if any', () => {
    assert.equal(
        sc.historyEntry({ sha: SHA('a'), at: '2026-12-02T22:46:06.123Z', status: '**1 finding** on `aaaaaaa`', reviewUrl: 'https://x/1' }),
        '- `aaaaaaa` · 2026-12-02 22:46 UTC · **1 finding** on `aaaaaaa` · [review](https://x/1)'
    );
    assert.equal(sc.historyEntry({ sha: SHA('b'), at: '2026-12-02T22:46:06Z', status: 'ok' }), '- `bbbbbbb` · 2026-12-02 22:46 UTC · ok');
});

test('withHistory: newest first, no duplicates, at most 30, and only lines in the shape post writes', () => {
    const e = c => sc.historyEntry({ sha: SHA(c), at: '2026-12-02T22:46:06Z', status: 'ok' });
    const first = sc.withHistory(rendered(), e('a'), null);
    assert.match(first, /<summary>Review history \(1\)<\/summary>/);
    const second = sc.withHistory(rendered(), e('b'), first);
    assert.deepEqual(sc.parseHistory(second), [e('b'), e('a')]);
    assert.deepEqual(sc.parseHistory(sc.withHistory(rendered(), e('b'), second)), [e('b'), e('a')]);
    // A line someone edited in that isn't one of post's is dropped.
    const tampered = second.replace(e('a'), `${e('a')}\n- <img src=x> injected\nplain text`);
    assert.deepEqual(sc.parseHistory(tampered), [e('b'), e('a')]);
    // A block quoted earlier in the comment, as model text could, is ignored in favour of the real one.
    const forged = `<!-- ol-pr-review-bot history -->\n${e('f')}\n<!-- ol-pr-review-bot /history -->`;
    assert.deepEqual(sc.parseHistory(sc.withHistory(rendered({ modelSummary: forged }), e('b'), first)), [e('b'), e('a')]);
    let body = null;
    for (let i = 0; i < 40; i++)
        body = sc.withHistory(rendered(), sc.historyEntry({ sha: SHA('c'), at: `2026-12-02T22:${String(i).padStart(2, '0')}:00Z`, status: 'ok' }), body);
    assert.equal(sc.parseHistory(body).length, 30);
    assert.doesNotMatch(body, /history-slot/);
});

const run = async ({ input, comments = [] }) => {
    const dir = mkdtempSync(join(tmpdir(), 'cr-summary-'));
    try {
        if (input !== undefined) writeFileSync(join(dir, 'summary-comment.json'), typeof input === 'string' ? input : JSON.stringify(input));
        const calls = { create: [], update: [] };
        const github = {
            rest: {
                issues: {
                    listComments: async () => ({ data: comments }),
                    createComment: async p => {
                        calls.create.push(p);
                        return { data: { id: 77 } };
                    },
                    updateComment: async p => {
                        calls.update.push(p);
                        return { data: {} };
                    }
                }
            },
            paginate: async (method, params) => (await method(params)).data
        };
        const recorded = { failed: null };
        const core = { info: () => {}, setFailed: m => (recorded.failed = m) };
        const fs = load('node:fs');
        const require = id => (id === 'node:fs' ? { ...fs, readFileSync: (p, ...a) => readFileSync(p.startsWith('/') ? p : join(dir, p), ...a) } : load(id));
        await sc.upsertSummaryComment({ github, context: { repo: { owner: 'o', repo: 'r' } }, core, require, process: { env: { PR: '5' } } });
        return { calls, failed: recorded.failed };
    } finally {
        rmSync(dir, { recursive: true, force: true });
    }
};
const entry = c => sc.historyEntry({ sha: SHA(c), at: '2026-12-02T22:46:06Z', status: 'ok' });

test('upsertSummaryComment: creates the comment the first time, with the history filled in', async () => {
    const { calls, failed } = await run({ input: { body: rendered(), entry: entry('a') } });
    assert.equal(failed, null);
    assert.equal(calls.update.length, 0);
    assert.equal(calls.create.length, 1);
    assert.equal(calls.create[0].issue_number, 5);
    assert.deepEqual(sc.parseHistory(calls.create[0].body), [entry('a')]);
});

test('upsertSummaryComment: a new comment starts its history from the seed, keeping only lines in the shape post writes', async () => {
    const { calls } = await run({ input: { body: rendered(), entry: entry('b'), seed: [entry('a'), '- <img src=x>', 7] } });
    assert.deepEqual(sc.parseHistory(calls.create[0].body), [entry('b'), entry('a')]);
});

test("upsertSummaryComment: edits the bot's existing comment, keeping its history", async () => {
    const existing = { id: 41, user: { login: 'openlibrary-bot' }, body: sc.withHistory(rendered(), entry('a'), null) };
    const { calls } = await run({ input: { body: rendered(), entry: entry('b'), seed: [entry('c')] }, comments: [existing] });
    assert.equal(calls.create.length, 0);
    assert.equal(calls.update[0].comment_id, 41);
    assert.deepEqual(sc.parseHistory(calls.update[0].body), [entry('b'), entry('a')]);
});

test("upsertSummaryComment: edits only the bot's comment that starts with the marker", async () => {
    const comments = [
        { id: 1, user: { login: 'someone' }, body: `${sc.SUMMARY_MARKER}\nfake` },
        { id: 3, user: { login: 'openlibrary-bot' }, body: `quote: ${sc.SUMMARY_MARKER}` },
        { id: 2, user: { login: 'openlibrary-bot' }, body: `${sc.SUMMARY_MARKER}\nx` }
    ];
    const { calls } = await run({ input: { body: rendered(), entry: entry('a') }, comments });
    assert.deepEqual(
        calls.update.map(u => u.comment_id),
        [2]
    );
    const { calls: none } = await run({ input: { body: rendered(), entry: entry('a') }, comments: comments.slice(0, 2) });
    assert.equal(none.create.length, 1, "someone else's comment with the marker is not the bot's");
});

test('upsertSummaryComment: nothing to write without the file, and fails on anything post would not write', async () => {
    assert.deepEqual((await run({})).calls, { create: [], update: [] });
    for (const input of ['not json', { body: 'no marker', entry: entry('a') }, { body: rendered(), entry: '- <b>x</b>' }]) {
        const { calls, failed } = await run({ input });
        if (input === 'not json') assert.equal(failed, null);
        else assert.match(failed, /Unexpected summary comment/);
        assert.deepEqual(calls, { create: [], update: [] });
    }
});

test('the workflow writes the summary comment in `post`, with the PR PAT, after the review step', () => {
    const workflow = yaml.load(readFileSync(join(ROOT, '.github', 'workflows', 'code_review_action.yml'), 'utf8'));
    const steps = workflow.jobs.post.steps;
    const i = steps.findIndex(s => s.name === 'Update the summary comment');
    assert.ok(i > steps.findIndex(s => s.id === 'post'), 'after the post step');
    assert.equal(steps[i].if, "steps.post.outputs.summary_comment == 'true'");
    assert.equal(steps[i].with['github-token'], '${{ secrets.OL_BOT_PR_PAT }}');
    assert.match(steps[i].with.script, /upsertSummaryComment/);
    assert.ok(!(steps[i].uses || '').includes('claude-code-action'));
});
