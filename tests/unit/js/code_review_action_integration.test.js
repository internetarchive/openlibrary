// End-to-end tests of the code review steps: each step's module function is called the way its
// github-script step calls it, against a mock GitHub that records the API calls. Workflow changes
// only run after merge (pull_request_target runs the base branch's copy), so these are the
// closest pre-merge check.
import { test, beforeEach, afterEach } from 'vitest';
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import yaml from 'js-yaml';

const here = dirname(fileURLToPath(import.meta.url));
const ROOT = join(here, '..', '..', '..');
const WF = join(ROOT, '.github', 'workflows', 'code_review_action.yml');
const workflow = yaml.load(readFileSync(WF, 'utf8'));
const SCRIPTS = join(ROOT, '.github', 'scripts', 'code_review');
const load = createRequire(import.meta.url);
const range = load(join(SCRIPTS, 'range.cjs'));
const analyzeGate = load(join(SCRIPTS, 'analyze_gate.cjs'));
const gate = load(join(SCRIPTS, 'gate.cjs'));
const post = load(join(SCRIPTS, 'post.cjs'));
const pending = load(join(SCRIPTS, 'pending.cjs'));
const { SECURITY_REVIEW_STATUS, SUGGESTION_MARKER } = load(join(SCRIPTS, 'shared.cjs'));
const status = load(join(SCRIPTS, 'status.cjs'));

// Run a step function with injected globals, as the workflow's github-script step does.
// `cwd` redirects the step's relative fs paths (review.json, review.diff) into the temp dir, since
// vitest workers can't process.chdir().
async function runScript(stepFn, { github, context, env, cwd }) {
    const recorded = { outputs: {}, failed: null, summary: '', warnings: [] };
    const core = {
        summary: {
            addRaw(text) {
                recorded.summary += text;
                return this;
            },
            write: async () => {}
        },
        setOutput: (k, v) => {
            recorded.outputs[k] = v;
        },
        setFailed: m => {
            recorded.failed = m;
        },
        info: () => {},
        warning: m => recorded.warnings.push(m),
        notice: () => {},
        debug: () => {}
    };
    const fakeProcess = { env: { ...env } };
    const realRequire = (await import('node:module')).createRequire(import.meta.url);
    const realFs = realRequire('fs');
    const { isAbsolute, join: pjoin } = realRequire('path');
    const resolve = p => (cwd && typeof p === 'string' && !isAbsolute(p) ? pjoin(cwd, p) : p);
    const wrappedFs = cwd
        ? new Proxy(realFs, {
              get(target, prop) {
                  if (prop === 'readFileSync') return (p, ...a) => target.readFileSync(resolve(p), ...a);
                  if (prop === 'writeFileSync') return (p, ...a) => target.writeFileSync(resolve(p), ...a);
                  if (prop === 'existsSync') return p => target.existsSync(resolve(p));
                  return target[prop];
              }
          })
        : realFs;
    // GITHUB_WORKSPACE is a temp dir here; the base checkout's scripts come from this repo.
    const wrappedRequire = id =>
        id === 'node:fs' ? wrappedFs : realRequire(env.GITHUB_WORKSPACE ? id.replace(env.GITHUB_WORKSPACE, join(here, '..', '..', '..')) : id);
    await stepFn({ github, context, core, require: wrappedRequire, process: fakeProcess });
    return { ...recorded, core };
}

// A minimal octokit mock. Each test overrides the handlers it needs; calls are recorded.
function mockGitHub(handlers = {}) {
    // createCommitStatus holds `code-review` only; securityReview holds SECURITY_REVIEW_STATUS.
    const calls = { createReview: [], createCommitStatus: [], securityReview: [], updateReview: [] };
    const h = {
        prGet: async () => ({ data: { number: 1, head: { sha: 'a'.repeat(40) }, base: { sha: 'b'.repeat(40) }, draft: false, state: 'open' } }),
        listReviews: async () => ({ data: [] }),
        listStatuses: async () => ({ data: [] }),
        reviewThreads: [],
        ...handlers
    };
    const github = {
        rest: {
            pulls: {
                get: async p => h.prGet(p),
                // Once a review is posted, it is listed too, as `post` checks after posting.
                listReviews: async p => {
                    const { data } = await h.listReviews(p);
                    return { data: calls.createReview.length ? [...data, { id: 999, user: { login: 'openlibrary-bot' }, commit_id: 'a'.repeat(40) }] : data };
                },
                createReview: async p => {
                    calls.createReview.push(p);
                    return { data: { id: 999 } };
                },
                updateReview: async p => {
                    calls.updateReview.push(p);
                    return { data: {} };
                },
                removeRequestedReviewers: async () => ({ data: {} })
            },
            repos: {
                listCommitStatusesForRef: async p => h.listStatuses(p),
                createCommitStatus: async p => {
                    (p.context === SECURITY_REVIEW_STATUS ? calls.securityReview : calls.createCommitStatus).push(p);
                    return { data: {} };
                },
                compareCommitsWithBasehead: async () => ({ data: { status: 'ahead', files: [{}] } })
            }
        },
        paginate: async (method, params) => (await method(params)).data,
        graphql: async () => ({
            repository: { pullRequest: { reviewThreads: { nodes: h.reviewThreads, pageInfo: { hasNextPage: false, endCursor: null } } } }
        })
    };
    return { github, calls };
}

const context = {
    repo: { owner: 'internetarchive', repo: 'openlibrary' },
    eventName: 'pull_request_target',
    payload: {},
    runId: 1,
    serverUrl: 'https://github.com'
};
const SHA = c => c.repeat(40);
const cleanReview = () => ({
    summary: 'A plain summary with nothing sensitive.',
    dimensions: {
        correctness: { status: 'none', note: 'ok' },
        security: { status: 'none', note: 'ok' },
        accessibility: { status: 'none', note: 'ok' },
        test_coverage: { status: 'none', note: 'ok' },
        styleguide: { status: 'none', note: 'ok' }
    },
    findings: []
});

let dir;
beforeEach(() => {
    dir = mkdtempSync(join(tmpdir(), 'cr14476-'));
});
afterEach(() => {
    rmSync(dir, { recursive: true, force: true });
});

// ===================== A push mid-run: the review posts on its own commit, as a COMMENT, and sets no verdict =====================
test('D1 post: head UNCHANGED -> createReview IS called', async () => {
    writeFileSync(join(dir, 'review.json'), JSON.stringify(cleanReview()));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    const env = { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), INCREMENTAL: 'false', GITHUB_WORKSPACE: dir };
    // post reads review.json/review.diff from cwd; run with cwd = dir.
    await runScript(post.validateAndPost, { github, context, env, cwd: dir });
    assert.equal(calls.createReview.length, 1, 'a review on the still-current head must post');
    assert.equal(calls.createReview[0].commit_id, head);
});
test('D1 post: head MOVED -> the review posts on the commit it read, as a COMMENT, saying so', async () => {
    const review = cleanReview();
    review.dimensions.correctness = { status: 'findings' };
    review.findings = [{ dimension: 'correctness', severity: 'medium', confidence: 8, title: 'Off by one', body: 'Use <=.', path: 'x', line: 1 }];
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
    const pinned = SHA('a'),
        live = SHA('c');
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: live } } }),
        // The posted review, so post's check that it landed passes.
        listReviews: async () => ({ data: [{ id: 999 }] })
    });
    const env = { PR: '1', HEAD_SHA: pinned, BASE_SHA: SHA('b'), INCREMENTAL: 'false', GITHUB_WORKSPACE: dir };
    const res = await runScript(post.validateAndPost, { github, context, env, cwd: dir });
    assert.equal(res.failed, null, 'it exits cleanly, not failed');
    assert.equal(calls.createReview.length, 1, 'the feedback is not thrown away');
    const r = calls.createReview[0];
    assert.equal(r.commit_id, pinned, 'pinned to the commit the model read, never the live head');
    assert.equal(r.event, 'COMMENT', 'a finding on an old commit must not request changes on the PR');
    assert.ok(r.body.startsWith(`*This review is of \`${pinned.slice(0, 7)}\`. \`${live.slice(0, 7)}\` was pushed while it ran`), r.body);
    assert.ok(r.body.endsWith(`<!-- ol-pr-review-bot superseded reviewed=${pinned} -->`), 'marked superseded, naming the commit it read');
    assert.equal(res.outputs.summary_comment, undefined, "the summary comment waits for the head's own review");
});
test('D1 post: head MOVED and nothing found -> nothing is posted; the new head gets its own review', async () => {
    writeFileSync(join(dir, 'review.json'), JSON.stringify(cleanReview()));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: SHA('c') } } }) });
    const env = { PR: '1', HEAD_SHA: SHA('a'), BASE_SHA: SHA('b'), INCREMENTAL: 'false', GITHUB_WORKSPACE: dir };
    const res = await runScript(post.validateAndPost, { github, context, env, cwd: dir });
    assert.equal(res.failed, null);
    assert.equal(calls.createReview.length, 0);
    assert.equal(res.outputs.resolve_thread_ids, '[]');
});
test('D1 post: head MOVED by a force-push -> nothing is posted, since the reviewed commit left the PR', async () => {
    writeFileSync(join(dir, 'review.json'), JSON.stringify(cleanReview()));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
    const pinned = SHA('a'),
        live = SHA('c');
    for (const compare of [
        async () => ({ data: { status: 'diverged' } }),
        async () => {
            throw new Error('No common ancestor');
        }
    ]) {
        const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: live } } }) });
        github.rest.repos.compareCommitsWithBasehead = compare;
        const env = { PR: '1', HEAD_SHA: pinned, BASE_SHA: SHA('b'), INCREMENTAL: 'false', GITHUB_WORKSPACE: dir };
        const res = await runScript(post.validateAndPost, { github, context, env, cwd: dir });
        assert.equal(res.failed, null, 'a clean exit, not a failed job');
        assert.equal(calls.createReview.length, 0);
    }
});
test('D1 status: head MOVED -> no verdict, only a pending "superseded" status on the reviewed SHA', async () => {
    const pinned = SHA('a'),
        live = SHA('c');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: live } } }) });
    const env = {
        PR: '1',
        HEAD_SHA: pinned,
        POST_RESULT: 'success',
        PUBLIC_FINDINGS_COUNT: '0',
        WITHHELD: 'false',
        WITHHELD_BLOCKING: 'false',
        REPOST: 'false',
        RUN_URL: 'u'
    };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus.length, 1);
    assert.equal(calls.createCommitStatus[0].sha, pinned);
    assert.equal(calls.createCommitStatus[0].state, 'pending', 'no pass/fail verdict when the reviewed SHA is no longer the head');
    assert.match(calls.createCommitStatus[0].description, /^Superseded by ccccccc/);
});
test('D1 status: head UNCHANGED + clean + a review actually posted -> success on the reviewed SHA', async () => {
    const head = SHA('a');
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        // A bot review actually exists on this exact head (post really posted it).
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, body: 'x\n<!-- ol-pr-review-bot f=0 -->' }] })
    });
    const env = {
        PR: '1',
        HEAD_SHA: head,
        POST_RESULT: 'success',
        PUBLIC_FINDINGS_COUNT: '0',
        WITHHELD: 'false',
        WITHHELD_BLOCKING: 'false',
        REPOST: 'false',
        RUN_URL: 'u'
    };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus.length, 1);
    assert.equal(calls.createCommitStatus[0].sha, head);
    assert.equal(calls.createCommitStatus[0].state, 'success');
});
test('D1 status FALSE-GREEN guard: POST_RESULT=success but NO review on this head (force-push revert) -> NOT success', async () => {
    // `post` succeeds without posting when the head moved. If the head then moves back to the
    // reviewed SHA, the status must still not pass unless a bot review exists on it.
    const head = SHA('a');
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({ data: [] }) // post did NOT post a review on this head this run
    });
    const env = {
        PR: '1',
        HEAD_SHA: head,
        POST_RESULT: 'success',
        PUBLIC_FINDINGS_COUNT: '0',
        WITHHELD: 'false',
        WITHHELD_BLOCKING: 'false',
        REPOST: 'false',
        RUN_URL: 'u'
    };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus.length, 1);
    assert.notEqual(calls.createCommitStatus[0].state, 'success', 'a head with no posted review must never read success');
});

test('status: an approval that lists this head as re-reviewed counts as its review -> success', async () => {
    const head = SHA('a');
    const body = `ok\n<!-- ol-pr-review-bot f=0 -->\n<!-- ol-pr-review-bot rereviewed=${head} at=2026-11-26T03:24:08Z -->`;
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: SHA('c'), body }] })
    });
    const env = {
        PR: '1',
        HEAD_SHA: head,
        POST_RESULT: 'success',
        PUBLIC_FINDINGS_COUNT: '0',
        WITHHELD: 'false',
        WITHHELD_BLOCKING: 'false',
        REPOST: 'false',
        RUN_URL: 'u'
    };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus[0].state, 'success');
});
test('range: an approval that lists this head as re-reviewed counts as its review -> skip', async () => {
    const head = SHA('a');
    const body = `ok\n<!-- ol-pr-review-bot f=0 -->\n<!-- ol-pr-review-bot rereviewed=${head} at=2026-11-26T03:24:08Z -->`;
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: SHA('c'), submitted_at: '2026-01-01', body }] }),
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'success' }] }),
        reviewThreads: []
    });
    const env = { PR: '1', GITHUB_WORKSPACE: dir };
    const ctx = { ...context, payload: { pull_request: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env });
    assert.equal(res.outputs.skip, 'true');
});

// A commit added to a review that requested changes found nothing new itself: once that review's
// threads are resolved, the commit's verdict is clean, whatever the review's own count.
const addedToChanges = head => `**2 findings**\n<!-- ol-pr-review-bot f=2 -->\n<!-- ol-pr-review-bot rereviewed=${head} at=2026-11-26T03:24:08Z -->`;
test('status: a repost for a commit added to a review with findings reads 0 findings -> success', async () => {
    const head = SHA('a');
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({
            data: [{ user: { login: 'openlibrary-bot' }, state: 'CHANGES_REQUESTED', commit_id: SHA('c'), body: addedToChanges(head) }]
        })
    });
    await runScript(status.postStatus, { github, context, env: { PR: '1', HEAD_SHA: head, REPOST: 'true', RUN_URL: 'u' } });
    assert.equal(calls.createCommitStatus[0].state, 'success');
});
test('range: a commit added to a review with findings, with a success status, is skipped', async () => {
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        listReviews: async () => ({
            data: [
                { user: { login: 'openlibrary-bot' }, state: 'CHANGES_REQUESTED', commit_id: SHA('c'), submitted_at: '2026-01-01', body: addedToChanges(head) }
            ]
        }),
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'success' }] }),
        reviewThreads: []
    });
    const res = await runScript(range.resolveRange, {
        github,
        context: { ...context, payload: { pull_request: { number: 1 } } },
        env: { PR: '1', GITHUB_WORKSPACE: dir }
    });
    assert.equal(res.outputs.skip, 'true');
});

// ===================== Already reviewed: skip or repost the status =====================
test('D2 range: already-reviewed head WITH a MATCHING code-review status -> skip', async () => {
    // Skip when the present status matches the verdict: a clean review and a present `success`.
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        listReviews: async () => ({
            data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, submitted_at: '2026-01-01', body: 'ok\n<!-- ol-pr-review-bot f=0 -->' }]
        }),
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'success' }] }),
        reviewThreads: []
    });
    const env = { PR: '1', GITHUB_WORKSPACE: dir };
    const ctx = { ...context, eventName: 'pull_request_target', payload: { pull_request: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env });
    assert.equal(res.outputs.skip, 'true', 'a reviewed head whose status matches the verdict is skipped');
});
// #14895: an agent that opened a PR as openlibrary-bot replied in the bot's thread after a push. The
// reply is a review by openlibrary-bot on the new head, which must not count as a review of it.
test('D2 range: a thread reply from the bot account on the head is not a review of it', async () => {
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        listReviews: async () => ({
            data: [
                { user: { login: 'openlibrary-bot' }, commit_id: SHA('c'), submitted_at: '2026-01-01', body: 'x\n<!-- ol-pr-review-bot f=1 -->' },
                { user: { login: 'openlibrary-bot' }, commit_id: head, submitted_at: '2026-01-02', body: '', state: 'COMMENTED' }
            ]
        }),
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'pending' }] }),
        reviewThreads: []
    });
    const compared = [];
    github.rest.repos.compareCommitsWithBasehead = async p => {
        compared.push(p.basehead);
        if (p.headers) return { data: 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n' };
        throw new Error('not an ancestor');
    };
    const env = { PR: '1', GITHUB_WORKSPACE: dir };
    const ctx = { ...context, eventName: 'pull_request_target', payload: { pull_request: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env });
    assert.equal(res.outputs.skip, 'false', 'the head is reviewed');
    assert.notEqual(res.outputs.repost, 'true');
    assert.equal(compared[0], `${SHA('c')}...${head}`, 'from the last real review');
});
// range.cjs and status.cjs read the same reviews (shared.cjs botReviews): a review from the bot's
// account with text but no marker, as an agent could post, is not the bot's review for either.
test('D2 range and status: a bot-account review with text but no marker is a review for neither', async () => {
    const head = SHA('a');
    const reviews = [{ user: { login: 'openlibrary-bot' }, commit_id: head, submitted_at: '2026-01-02', body: 'Fixed the docstring.', state: 'COMMENTED' }];
    const s = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }), listReviews: async () => ({ data: reviews }), reviewThreads: [] });
    await runScript(status.postStatus, { github: s.github, context, env: { PR: '1', HEAD_SHA: head, POST_RESULT: 'skipped', REPOST: 'true', RUN_URL: 'u' } });
    assert.equal(s.calls.createCommitStatus[0].state, 'failure');
    assert.match(s.calls.createCommitStatus[0].description, /No clean review for this commit/);

    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        listReviews: async () => ({ data: reviews }),
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'failure' }] }),
        reviewThreads: []
    });
    github.rest.repos.compareCommitsWithBasehead = async () => ({ data: 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n' });
    const res = await runScript(range.resolveRange, {
        github,
        context: { ...context, payload: { pull_request: { number: 1 } } },
        env: { PR: '1', GITHUB_WORKSPACE: dir }
    });
    assert.equal(res.outputs.skip, 'false', 'so the commit gets a real review');
    assert.notEqual(res.outputs.repost, 'true');
});
// A stale status on an already-reviewed head must be re-posted, not skipped.
test('D2 range STATE-AWARE: reviewed head + STALE failure status + now-clean verdict -> repost (NOT skip)', async () => {
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        // The existing review is clean: marker f=0 and no unresolved threads -> implied verdict success.
        listReviews: async () => ({
            data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, submitted_at: '2026-01-01', body: 'clean\n<!-- ol-pr-review-bot f=0 -->' }]
        }),
        // ...but the present status is a stale `failure` ("No clean review for this commit").
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'failure' }] }),
        reviewThreads: []
    });
    const env = { PR: '1', GITHUB_WORKSPACE: dir };
    const ctx = { ...context, payload: { pull_request: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env });
    assert.equal(res.outputs.skip, 'false', 'a head on a status that contradicts its review must NOT be skipped');
    assert.equal(res.outputs.repost, 'true', 'it routes to an idempotent status repost (no model re-run)');
    assert.equal(res.outputs.head_sha, head);
});
test('D2 range STATE-AWARE: reviewed head + status already MATCHING (failure for f=2) -> skip', async () => {
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        // The review has findings (marker f=2) -> implied verdict failure, and the present status is
        // already failure -> they match -> skip (no wasted repost).
        listReviews: async () => ({
            data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, submitted_at: '2026-01-01', body: 'has findings\n<!-- ol-pr-review-bot f=2 -->' }]
        }),
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'failure' }] }),
        reviewThreads: []
    });
    const env = { PR: '1', GITHUB_WORKSPACE: dir };
    const ctx = { ...context, payload: { pull_request: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env });
    assert.equal(res.outputs.skip, 'true', 'a reviewed head whose failure status matches its findings is skipped');
});
test('D2 range STATE-AWARE: reviewed head (clean f=0) but an UNRESOLVED thread + present success -> repost', async () => {
    // The marker says 0 findings, but a live unresolved+current thread means the implied verdict is
    // failure; a present `success` contradicts it and must be corrected, mirroring the status job.
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        listReviews: async () => ({
            data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, submitted_at: '2026-01-01', body: 'clean marker\n<!-- ol-pr-review-bot f=0 -->' }]
        }),
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'success' }] }),
        reviewThreads: [{ isResolved: false, isOutdated: false }]
    });
    const env = { PR: '1', GITHUB_WORKSPACE: dir };
    const ctx = { ...context, payload: { pull_request: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env });
    assert.equal(res.outputs.skip, 'false', 'an unresolved thread makes success stale -> not skipped');
    assert.equal(res.outputs.repost, 'true');
});
test('D2 range: already-reviewed head with NO code-review status -> repost (not skip)', async () => {
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        listReviews: async () => ({
            data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, submitted_at: '2026-01-01', body: 'x\n<!-- ol-pr-review-bot f=0 -->' }]
        }),
        listStatuses: async () => ({ data: [{ context: 'ci/other', state: 'success' }] }) // NO code-review
    });
    const env = { PR: '1', GITHUB_WORKSPACE: dir };
    const ctx = { ...context, payload: { pull_request: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env });
    assert.equal(res.outputs.skip, 'false', 'a stranded head must NOT be skipped');
    assert.equal(res.outputs.repost, 'true', 'it routes to a status repost');
    assert.equal(res.outputs.head_sha, head);
});
test('D2 status repost: reconstructs SUCCESS from an f=0 marker, no model', async () => {
    const head = SHA('a');
    const body = 'summary\n<!-- ol-pr-review-bot f=0 -->';
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, body }] }),
        reviewThreads: []
    });
    const env = { PR: '1', HEAD_SHA: head, POST_RESULT: 'skipped', REPOST: 'true', RUN_URL: 'u' };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus.length, 1);
    assert.equal(calls.createCommitStatus[0].state, 'success', 'a clean reviewed head reposts as success');
});
// A review posted after the PR moved on carries a superseded marker naming the commit it read. Even if
// GitHub recorded it on the head, it must never count as the head's review or verdict.
const supersededBody = (sha, f = 0) => `summary\n<!-- ol-pr-review-bot f=${f} -->\n<!-- ol-pr-review-bot superseded reviewed=${sha} -->`;
test('superseded status repost: a clean superseded review on the head never reposts SUCCESS', async () => {
    const head = SHA('a');
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, body: supersededBody(SHA('e')) }] }),
        reviewThreads: []
    });
    const env = { PR: '1', HEAD_SHA: head, POST_RESULT: 'skipped', REPOST: 'true', RUN_URL: 'u' };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus[0].state, 'failure', 'no verdict to carry: fail closed');
});
test('superseded range: a superseded review recorded on the head does not make the head count as reviewed', async () => {
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        listReviews: async () => ({
            data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, submitted_at: '2026-01-01', body: supersededBody(SHA('e')) }]
        }),
        // A matching status would make a real review of the head skip.
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'success' }] })
    });
    // The full diff for the review that follows; the compare from the superseded commit fails, so it's a full review.
    github.rest.repos.compareCommitsWithBasehead = async p => {
        if (p.headers) return { data: 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n' };
        throw new Error('not an ancestor');
    };
    const env = { PR: '1', GITHUB_WORKSPACE: dir };
    const ctx = { ...context, payload: { pull_request: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env });
    assert.equal(res.outputs.skip, 'false', 'the head still gets its own review');
    assert.notEqual(res.outputs.repost, 'true', 'and not a repost of the superseded verdict');
});
test('superseded range: the next review starts from the last review that was not superseded', async () => {
    // A real review of P, then a superseded review of A; the head is now B.
    const P = SHA('p'),
        A = SHA('e'),
        B = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: B }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        listReviews: async () => ({
            data: [
                { user: { login: 'openlibrary-bot' }, commit_id: P, submitted_at: '2026-01-01', body: 'x\n<!-- ol-pr-review-bot f=0 -->' },
                { user: { login: 'openlibrary-bot' }, commit_id: A, submitted_at: '2026-01-02', body: supersededBody(A, 1) }
            ]
        })
    });
    const compared = [];
    github.rest.repos.compareCommitsWithBasehead = async p => {
        if (p.headers) return { data: 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n' };
        compared.push(p.basehead);
        throw new Error('stop here: only the base matters');
    };
    const ctx = { ...context, payload: { pull_request: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env: { PR: '1', GITHUB_WORKSPACE: dir } });
    assert.equal(compared[0], `${P}...${B}`, "from P, so B's review covers everything the superseded review of A saw");
    assert.equal(res.outputs.skip, 'false');
});
test('superseded status: a superseded review on the head does not count as the posted review', async () => {
    // The head moved back to A after post marked A's review superseded.
    const head = SHA('a');
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, body: supersededBody(head) }] }),
        reviewThreads: []
    });
    const env = { PR: '1', HEAD_SHA: head, POST_RESULT: 'success', PUBLIC_FINDINGS_COUNT: '0', WITHHELD: 'false', RUN_URL: 'u' };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus[0].state, 'failure', 'no real review of this commit: not green');
});
test('D2 status repost: an f=2 marker reposts FAILURE', async () => {
    const head = SHA('a');
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, body: 'x\n<!-- ol-pr-review-bot f=2 -->' }] })
    });
    const env = { PR: '1', HEAD_SHA: head, POST_RESULT: 'skipped', REPOST: 'true', RUN_URL: 'u' };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus[0].state, 'failure');
});
test('D2 status repost: a LEGACY review with no marker FAILS CLOSED (red), never green', async () => {
    const head = SHA('a');
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, body: 'old review\n<!-- ol-pr-review-bot -->' }] })
    });
    const env = { PR: '1', HEAD_SHA: head, POST_RESULT: 'skipped', REPOST: 'true', RUN_URL: 'u' };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus[0].state, 'failure', 'an unreadable count must never fabricate a green');
});

// The resolver must skip exactly when the present status equals what the status job's repost path
// would post for the same inputs. For each input, run the real repost to get that state, then check
// the resolver skips if the present status matches and reposts if it doesn't.
const HEAD_SHA = SHA('a');
const reviewObjs = bodies => bodies.map(body => ({ user: { login: 'openlibrary-bot' }, commit_id: HEAD_SHA, submitted_at: '2026-01-01', body }));
for (const scenario of [
    { reviews: ['x\n<!-- ol-pr-review-bot f=0 -->'], threads: [] }, // clean -> success
    { reviews: ['x\n<!-- ol-pr-review-bot f=3 -->'], threads: [] }, // findings -> failure
    { reviews: ['x\n<!-- ol-pr-review-bot f=0 -->'], threads: [{ isResolved: false, isOutdated: false }] }, // open thread -> failure
    // The last bot review on the head has an empty body and an earlier one has the marker. Both
    // paths must pick the earlier one.
    { reviews: ['first\n<!-- ol-pr-review-bot f=0 -->', ''], threads: [] }, // trailing-empty -> still success
    { reviews: ['first\n<!-- ol-pr-review-bot f=1 -->', null], threads: [] } // trailing-null, earlier f=1 -> failure
]) {
    const label = `${JSON.stringify(scenario.reviews)} + ${scenario.threads.length} thread(s)`;
    test(`D2 drift pin: resolver matches status-job verdict for ${label}`, async () => {
        // (1) Authoritative state from the real status repost path.
        const s = mockGitHub({
            prGet: async () => ({ data: { head: { sha: HEAD_SHA } } }),
            listReviews: async () => ({ data: reviewObjs(scenario.reviews) }),
            reviewThreads: scenario.threads
        });
        await runScript(status.postStatus, {
            github: s.github,
            context,
            env: { PR: '1', HEAD_SHA, POST_RESULT: 'skipped', REPOST: 'true', RUN_URL: 'u' }
        });
        const authoritative = s.calls.createCommitStatus[0].state;

        const runResolver = async presentState => {
            const { github } = mockGitHub({
                prGet: async () => ({ data: { number: 1, head: { sha: HEAD_SHA }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
                listReviews: async () => ({ data: reviewObjs(scenario.reviews) }),
                listStatuses: async () => ({ data: [{ context: 'code-review', state: presentState }] }),
                reviewThreads: scenario.threads
            });
            const ctx = { ...context, payload: { pull_request: { number: 1 } } };
            return runScript(range.resolveRange, { github, context: ctx, env: { PR: '1', GITHUB_WORKSPACE: dir } });
        };

        // (2a) present status equals the authoritative verdict -> skip.
        const match = await runResolver(authoritative);
        assert.equal(match.outputs.skip, 'true', `present=${authoritative} matches the verdict -> skip`);
        // (2b) present status differs -> repost.
        const other = authoritative === 'success' ? 'failure' : 'success';
        const mismatch = await runResolver(other);
        assert.equal(mismatch.outputs.skip, 'false', `present=${other} contradicts the verdict -> not skip`);
        assert.equal(mismatch.outputs.repost, 'true');
    });
}
test('#14486 Finding 2: a transient reviewThreads GraphQL error routes to a repost, never fails the run', async () => {
    // A failed threads read must not throw: an unset `skip` would also skip the status job. It reposts
    // instead, and the status job recomputes.
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { number: 1, head: { sha: head }, base: { sha: SHA('b') }, draft: false, state: 'open' } }),
        listReviews: async () => ({
            data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, submitted_at: '2026-01-01', body: 'x\n<!-- ol-pr-review-bot f=0 -->' }]
        }),
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'success' }] })
    });
    github.graphql = async () => {
        throw new Error('API rate limit exceeded (secondary)');
    };
    const ctx = { ...context, payload: { pull_request: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env: { PR: '1', GITHUB_WORKSPACE: dir } });
    assert.equal(res.failed, null, 'a transient threads read must not fail the analyze job');
    assert.equal(res.outputs.skip, 'false', 'it falls back to NOT skipping');
    assert.equal(res.outputs.repost, 'true', 'and routes to the authoritative status repost');
});
test('status: a reviewThreads GraphQL error still posts code-review, as a failure', async () => {
    // The status job is the one that decides, so a failed threads read fails closed instead of throwing
    // before any status is posted.
    const head = SHA('a');
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, body: 'x\n<!-- ol-pr-review-bot f=0 -->' }] })
    });
    github.graphql = async () => {
        throw new Error('API rate limit exceeded (secondary)');
    };
    const env = {
        PR: '1',
        HEAD_SHA: head,
        POST_RESULT: 'success',
        PUBLIC_FINDINGS_COUNT: '0',
        WITHHELD: 'false',
        WITHHELD_BLOCKING: 'false',
        REPOST: 'false',
        RUN_URL: 'u'
    };
    const res = await runScript(status.postStatus, { github, context, env });
    assert.equal(res.failed, null);
    assert.equal(calls.createCommitStatus.length, 1);
    assert.equal(calls.createCommitStatus[0].sha, head);
    assert.equal(calls.createCommitStatus[0].state, 'failure', 'unknown threads never pass');
    assert.equal(calls.createCommitStatus[0].description, 'Review threads unavailable.');
    assert.match(res.summary, /\| Unresolved threads \| unknown \|/);
});

// ===================== A withheld review is not automatically red =====================
test('D3a analyze-gate: a backstop-tripping summary -> held back, NON-blocking, rest kept', async () => {
    const review = cleanReview();
    review.summary = 'This change guards against a SQL injection in the query builder.'; // trips the backstop
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    const { github } = mockGitHub();
    const env = { GITHUB_WORKSPACE: dir };
    const res = await runScript(analyzeGate.gateAnalysis, { github, context, env });
    assert.equal(res.outputs.withheld, 'false', 'the review is still posted');
    assert.equal(res.outputs.held_back, 'true', 'with its summary held back');
    assert.equal(res.outputs.withheld_blocking, 'false', 'with 0 findings it is NON-blocking');
    const written = JSON.parse(readFileSync(join(dir, 'review.json'), 'utf8'));
    assert.equal(written.summary, '', 'the summary is never kept');
    assert.ok(!JSON.stringify(written).includes('injection'));
});
test('D3a analyze-gate: a security finding in existing code -> held back AND blocking; the count leaves it out', async () => {
    const review = cleanReview();
    review.dimensions.security = { status: 'findings' };
    review.findings = [{ dimension: 'security', severity: 'high', confidence: 8, title: 'authz gap', body: 'missing owner check' }];
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    const { github } = mockGitHub();
    const env = { GITHUB_WORKSPACE: dir };
    const res = await runScript(analyzeGate.gateAnalysis, { github, context, env });
    assert.equal(res.outputs.withheld, 'false');
    assert.equal(res.outputs.held_back, 'true');
    assert.equal(res.outputs.withheld_blocking, 'true');
    assert.equal(res.outputs.public_findings_count, '0', 'the public count leaves it out (no count leak)');
    assert.ok(!readFileSync(join(dir, 'review.json'), 'utf8').includes('owner'));
});
test('analyze-gate: a security finding the PR introduces, on lines it adds, is published', async () => {
    const review = cleanReview();
    review.dimensions.security = { status: 'findings' };
    review.findings = [
        { dimension: 'security', scope: 'introduced', severity: 'high', confidence: 8, title: 'authz gap', body: 'Check the owner.', path: 'a.py', line: 1 }
    ];
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -0,0 +1 @@\n+edit(list)\n');
    const { github } = mockGitHub();
    const res = await runScript(analyzeGate.gateAnalysis, { github, context, env: { GITHUB_WORKSPACE: dir } });
    assert.equal(res.outputs.held_back, 'false');
    assert.equal(res.outputs.public_findings_count, '1');
    assert.equal(JSON.parse(readFileSync(join(dir, 'review.json'), 'utf8')).findings[0].title, 'authz gap');
});
test('analyze-gate: a malformed review is withheld in full and blocks', async () => {
    writeFileSync(join(dir, 'review.json'), JSON.stringify({ summary: 5 }));
    const { github } = mockGitHub();
    const res = await runScript(analyzeGate.gateAnalysis, { github, context, env: { GITHUB_WORKSPACE: dir } });
    assert.equal(res.outputs.withheld, 'true');
    assert.equal(res.outputs.held_back, 'false');
    assert.equal(res.outputs.withheld_blocking, 'true');
    assert.deepEqual(JSON.parse(readFileSync(join(dir, 'review.json'), 'utf8')), { withheld: true });
});
test('D3a status: withheld + non-blocking -> SUCCESS (the no-defect PR greens itself)', async () => {
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    const env = {
        PR: '1',
        HEAD_SHA: head,
        POST_RESULT: 'success',
        PUBLIC_FINDINGS_COUNT: '0',
        WITHHELD: 'true',
        WITHHELD_BLOCKING: 'false',
        REPOST: 'false',
        RUN_URL: 'u'
    };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus[0].state, 'success');
});
test('D3a status: withheld + blocking -> FAILURE with the non-leaky withheld phrase', async () => {
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    const env = {
        PR: '1',
        HEAD_SHA: head,
        POST_RESULT: 'success',
        PUBLIC_FINDINGS_COUNT: '0',
        WITHHELD: 'true',
        WITHHELD_BLOCKING: 'true',
        REPOST: 'false',
        RUN_URL: 'u'
    };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus[0].state, 'failure');
    assert.equal(calls.createCommitStatus[0].description, 'Feedback withheld for maintainer review.');
    assert.ok(!/\d/.test(calls.createCommitStatus[0].description), 'the description carries no count');
});
for (const [blocking, state] of [
    ['true', 'failure'],
    ['false', 'success'],
    ['', 'failure']
]) {
    test(`status: a posted review with a part held back (blocking=${blocking || 'missing'}) -> ${state}`, async () => {
        const head = SHA('a');
        const { github, calls } = mockGitHub({
            prGet: async () => ({ data: { head: { sha: head } } }),
            listReviews: async () => ({
                data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, body: `x\n<!-- ol-pr-review-bot f=0${blocking === 'true' ? ' h=1' : ''} -->` }]
            })
        });
        const env = {
            PR: '1',
            HEAD_SHA: head,
            POST_RESULT: 'success',
            PUBLIC_FINDINGS_COUNT: '0',
            WITHHELD: 'false',
            HELD_BACK: 'true',
            WITHHELD_BLOCKING: blocking,
            REPOST: 'false',
            RUN_URL: 'u'
        };
        await runScript(status.postStatus, { github, context, env });
        assert.equal(calls.createCommitStatus[0].state, state);
        if (blocking === 'true') assert.equal(calls.createCommitStatus[0].description, 'Feedback withheld for maintainer review.');
    });
}
test('D3a post: a withheld stub -> createReview NOT called, exits clean (no hard failure)', async () => {
    writeFileSync(join(dir, 'review.json'), JSON.stringify({ withheld: true }));
    writeFileSync(join(dir, 'review.diff'), '');
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    const env = { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), INCREMENTAL: 'false', GITHUB_WORKSPACE: dir };
    const res = await runScript(post.validateAndPost, { github, context, env, cwd: dir });
    assert.equal(calls.createReview.length, 0, 'nothing public is posted for a withheld review');
    assert.equal(res.failed, null, 'and the job does not hard-fail -- the status job decides');
});

// ===================== pending: early "review in progress" status =====================
const prCtx = { ...context, payload: { pull_request: { number: 1 } } };
const runPending = async handlers => {
    const { github, calls } = mockGitHub(handlers);
    await runScript(pending.markPending, { github, context: prCtx, env: { RUN_URL: 'u' } });
    return calls;
};

test('pending: head with no code-review status -> posts pending', async () => {
    const calls = await runPending({ prGet: async () => ({ data: { head: { sha: SHA('a') }, draft: false, state: 'open' } }) });
    assert.equal(calls.createCommitStatus.length, 1);
    assert.equal(calls.createCommitStatus[0].sha, SHA('a'));
    assert.equal(calls.createCommitStatus[0].state, 'pending');
});
test('pending: posts nothing on a head with a status, or a closed PR', async () => {
    for (const handlers of [
        { listStatuses: async () => ({ data: [{ context: 'code-review', state: 'success' }] }) },
        { prGet: async () => ({ data: { head: { sha: SHA('a') }, draft: false, state: 'closed' } }) }
    ]) {
        const calls = await runPending(handlers);
        assert.equal(calls.createCommitStatus.length, 0);
    }
});
test('pending: replaces an earlier pending status (e.g. awaiting review) with review in progress', async () => {
    const calls = await runPending({ listStatuses: async () => ({ data: [{ context: 'code-review', state: 'pending', description: 'Not reviewed yet.' }] }) });
    assert.equal(calls.createCommitStatus.length, 1);
    assert.equal(calls.createCommitStatus[0].description, 'Review in progress.');
});

// ===================== pending: 👀 on the @-mention that asked for the review =====================
test('pending: an @-mention review request gets an eyes reaction on that comment', async () => {
    const step = workflow.jobs.pending.steps.find(s => (s.name || '').includes('React to the review request'));
    assert.ok(step, 'react step exists');
    assert.equal(step.if, "github.event_name == 'issue_comment'", 'only comments get a reaction');
    assert.equal(step['continue-on-error'], true, 'a failed reaction never blocks the review');
    // Reacting to an issue comment needs Issues: write; OL_BOT_REVIEW_PAT has only Pull requests.
    assert.equal(step.with['github-token'], '${{ secrets.OL_BOT_PR_PAT }}');
    const reactions = [];
    const github = {
        rest: {
            reactions: {
                createForIssueComment: async p => {
                    reactions.push(p);
                    return { data: {} };
                }
            }
        }
    };
    const ctx = { ...context, eventName: 'issue_comment', payload: { comment: { id: 42 }, issue: { number: 1 } } };
    const res = await runScript(pending.reactToComment, { github, context: ctx, env: {} });
    assert.equal(res.failed, null);
    assert.deepEqual(reactions, [{ owner: 'internetarchive', repo: 'openlibrary', comment_id: 42, content: 'eyes' }]);
});
test('pending: a refused reaction only warns', async () => {
    const github = {
        rest: {
            reactions: {
                createForIssueComment: async () => {
                    throw new Error('Resource not accessible by personal access token');
                }
            }
        }
    };
    const ctx = { ...context, eventName: 'issue_comment', payload: { comment: { id: 42 }, issue: { number: 1 } } };
    const res = await runScript(pending.reactToComment, { github, context: ctx, env: {} });
    assert.equal(res.failed, null);
});
test('status: analyze died before posting a review -> the pending head gets failure', async () => {
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    const env = { PR: '1', HEAD_SHA: head, POST_RESULT: 'skipped', RUN_URL: 'u' };
    await runScript(status.postStatus, { github, context, env });
    assert.equal(calls.createCommitStatus.length, 1);
    assert.equal(calls.createCommitStatus[0].state, 'failure');
});

// ===================== run-page summary =====================
test('summary: a clean review lists the commit, range, counts and status', async () => {
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, body: 'x\n<!-- ol-pr-review-bot f=0 -->' }] })
    });
    const env = {
        PR: '7',
        HEAD_SHA: head,
        POST_RESULT: 'success',
        PUBLIC_FINDINGS_COUNT: '0',
        WITHHELD: 'false',
        INCREMENTAL: 'true',
        BASE_SHA: SHA('b'),
        RUN_URL: 'u'
    };
    const { summary } = await runScript(status.postStatus, { github, context, env });
    assert.match(summary, /## Code review: #7 @ aaaaaaa/);
    assert.match(summary, /\| Range \| incremental: files changed since the last review \|/);
    assert.match(summary, /\| Findings \| 0 \|/);
    assert.match(summary, /\| Status \| success: Review passed; all feedback resolved\. \|/);
});
test('summary: a withheld review shows no findings count', async () => {
    const head = SHA('a');
    const { github } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    const env = { PR: '7', HEAD_SHA: head, POST_RESULT: 'success', PUBLIC_FINDINGS_COUNT: '0', WITHHELD: 'true', WITHHELD_BLOCKING: 'true', RUN_URL: 'u' };
    const { summary } = await runScript(status.postStatus, { github, context, env });
    assert.match(summary, /\| Findings \| — \|/);
    assert.ok(!/\d+ findings?/.test(summary), 'no count of withheld findings');
});
test('summary: head moved during the review -> says the commit was superseded', async () => {
    const { github } = mockGitHub({ prGet: async () => ({ data: { head: { sha: SHA('c') } } }) });
    const env = { PR: '7', HEAD_SHA: SHA('a'), POST_RESULT: 'success', RUN_URL: 'u' };
    const { summary } = await runScript(status.postStatus, { github, context, env });
    assert.match(summary, /\| Status \| pending: superseded by ccccccc/);
});

// ===================== LOW findings are non-blocking suggestions =====================
test('analyze-gate: LOW findings do not count toward the public findings count', async () => {
    const review = cleanReview();
    review.dimensions.correctness = { status: 'findings' };
    review.findings = [
        { dimension: 'correctness', severity: 'medium', confidence: 8, title: 'a', body: 'b', path: 'x', line: 1 },
        { dimension: 'correctness', severity: 'low', confidence: 8, title: 'c', body: 'd', path: 'x', line: 1 }
    ];
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
    const { github } = mockGitHub();
    const res = await runScript(analyzeGate.gateAnalysis, { github, context, env: { GITHUB_WORKSPACE: dir } });
    assert.equal(res.outputs.public_findings_count, '1');
});
// Counted the way `post` sorts them: a finding blocks only if it gets a thread (#14471).
const countFor = async (findings, env = {}) => {
    const review = cleanReview();
    review.dimensions.correctness = { status: 'findings' };
    review.findings = findings.map(f => ({ dimension: 'correctness', severity: 'medium', confidence: 8, title: 't', body: 'b', ...f }));
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
    writeFileSync(join(dir, 'pr.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\ndiff --git a/y b/y\n--- a/y\n+++ b/y\n@@ -5 +5 @@\n+y\n');
    const { github } = mockGitHub();
    const res = await runScript(analyzeGate.gateAnalysis, { github, context, env: { GITHUB_WORKSPACE: dir, ...env } });
    return res.outputs.public_findings_count;
};
test('analyze-gate: a finding with a line or a file in the PR counts; one about no file in the PR is a note', async () => {
    assert.equal(await countFor([{ path: 'x', line: 1 }]), '1', 'a line comment');
    assert.equal(await countFor([{ path: 'y', line: 5 }]), '1', 'a line in pr.diff outside review.diff');
    assert.equal(await countFor([{ path: 'y' }]), '1', 'a file-level comment');
    assert.equal(await countFor([{ path: 'y', line: 99 }]), '1', 'a line outside the diff falls back to the file');
    assert.equal(await countFor([{ path: 'elsewhere.py', line: 1 }]), '0', 'a file outside the PR: a note');
    assert.equal(await countFor([{}]), '0', 'no path: a note');
    assert.equal(await countFor([{}], { INLINE_KEY_ISSUES: 'false' }), '1', 'inline comments off: every finding is in the summary and blocks');
});

// ===================== A finding an open thread already covers isn't posted again =====================
const botThread = (over = {}) => ({
    id: 'PRRT_1',
    isResolved: false,
    isOutdated: false,
    path: 'x',
    line: 1,
    startLine: null,
    comments: { nodes: [{ author: { login: 'openlibrary-bot' }, body: '**MEDIUM · Correctness — t**' }] },
    ...over
});
const gateWithThreads = async (findings, reviewThreads, env = { PR: '15002' }) => {
    const review = cleanReview();
    review.dimensions.correctness = { status: 'findings' };
    review.findings = findings.map(f => ({ dimension: 'correctness', severity: 'medium', confidence: 8, title: 'reworded', body: 'b', ...f }));
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,9 +1,9 @@\n+1\n+2\n+3\n+4\n+5\n+6\n+7\n+8\n+9\n');
    const { github } = mockGitHub({ reviewThreads });
    const res = await runScript(analyzeGate.gateAnalysis, { github, context, env: { GITHUB_WORKSPACE: dir, ...env } });
    const written = JSON.parse(readFileSync(join(dir, 'review.json'), 'utf8'));
    // `post` checks the uploaded file with the gate again and posts nothing if it fails.
    assert.ok(gate.check(written, readFileSync(join(dir, 'review.diff'), 'utf8')).publish, 'the uploaded review passes the gate again');
    return { res, kept: written.findings, written };
};
test('analyze-gate: a finding on the lines of an open bot thread is dropped and not counted', async () => {
    const { res, kept } = await gateWithThreads([{ path: 'x', line: 2 }], [botThread()]);
    assert.deepEqual(kept, []);
    assert.equal(res.outputs.public_findings_count, '0');
});
test('analyze-gate: a dimension keeps its other findings when one is dropped', async () => {
    const { kept, written } = await gateWithThreads(
        [
            { path: 'x', line: 1 },
            { path: 'x', line: 9, title: 'other' }
        ],
        [botThread()]
    );
    assert.deepEqual(
        kept.map(f => f.title),
        ['other']
    );
    assert.equal(written.dimensions.correctness.status, 'findings');
});
test('analyze-gate: a finding elsewhere in the file, or near a thread that does not count, is kept', async () => {
    const keptWith = async (finding, threads) => (await gateWithThreads([finding], threads)).kept.length;
    assert.equal(await keptWith({ path: 'x', line: 8 }, [botThread()]), 1, 'more than 3 lines away');
    assert.equal(await keptWith({ path: 'y', line: 1 }, [botThread()]), 1, 'another file');
    assert.equal(await keptWith({ path: 'x', line: 1 }, [botThread({ isResolved: true })]), 1, 'a resolved thread');
    assert.equal(await keptWith({ path: 'x', line: 1 }, [botThread({ isOutdated: true })]), 1, 'an outdated thread');
    const byPerson = botThread({ comments: { nodes: [{ author: { login: 'someone' }, body: 'hm' }] } });
    assert.equal(await keptWith({ path: 'x', line: 1 }, [byPerson]), 1, 'a thread someone else opened');
    const suggestion = botThread({ comments: { nodes: [{ author: { login: 'openlibrary-bot' }, body: `${SUGGESTION_MARKER}\nx` }] } });
    assert.equal(await keptWith({ path: 'x', line: 1 }, [suggestion]), 1, "a suggestion thread, which doesn't block");
});
test('analyze-gate: a file-level finding repeats only a file-level thread', async () => {
    assert.equal((await gateWithThreads([{ path: 'x' }], [botThread({ line: null })])).kept.length, 0);
    assert.equal((await gateWithThreads([{ path: 'x' }], [botThread()])).kept.length, 1);
    assert.equal((await gateWithThreads([{ path: 'x', line: 1 }], [botThread({ line: null })])).kept.length, 1);
});
test('analyze-gate: a multi-line thread covers findings inside its range', async () => {
    assert.equal((await gateWithThreads([{ path: 'x', line: 9 }], [botThread({ startLine: 5, line: 6 })])).kept.length, 0);
});
test('analyze-gate: if the threads cannot be read, every finding is kept', async () => {
    const review = cleanReview();
    review.dimensions.correctness = { status: 'findings' };
    review.findings = [{ dimension: 'correctness', severity: 'medium', confidence: 8, title: 't', body: 'b', path: 'x', line: 1 }];
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
    const { github } = mockGitHub();
    github.graphql = async () => {
        throw new Error('boom');
    };
    const res = await runScript(analyzeGate.gateAnalysis, { github, context, env: { GITHUB_WORKSPACE: dir, PR: '15002' } });
    assert.equal(res.failed, null);
    assert.equal(res.outputs.public_findings_count, '1');
    assert.equal(res.warnings.length, 1);
});
test('post: a LOW finding becomes a suggestion in the summary, not a blocking inline thread', async () => {
    const review = cleanReview();
    review.dimensions.test_coverage = { status: 'findings' };
    review.findings = [{ dimension: 'test_coverage', severity: 'low', confidence: 8, title: 'Untested label', body: 'Add a test.', path: 'x', line: 1 }];
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    const env = { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), INCREMENTAL: 'false', GITHUB_WORKSPACE: dir };
    await runScript(post.validateAndPost, { github, context, env, cwd: dir });
    const posted = calls.createReview[0];
    assert.equal((posted.comments || []).length, 0, 'no inline thread for a LOW finding');
    assert.match(posted.body, /### Suggestions \(won't block\)\n\n- \*\*Untested label\*\* · `x:1`\n {2}Add a test\./);
    assert.match(posted.body, /^\*\*No blocking findings\*\* · 1 suggestion on `/, 'a suggestion is not called a finding');
    assert.match(posted.body, /<!-- ol-pr-review-bot f=0 -->/);
    assert.notEqual(posted.event, 'REQUEST_CHANGES');
});

// ===================== Re-review after the author merges the base branch =====================
// Shaped like #14495: since the last review (P), the author merged master (M, bringing in master's
// commits X1 and X2) and then pushed one commit (A). The PR's diff touches a.py and b.py.
const P = SHA('1'),
    M = SHA('2'),
    A = SHA('3'),
    X1 = SHA('4'),
    X2 = SHA('5'),
    MB = SHA('6');
const commit = (sha, ...parents) => ({ sha, parents: parents.map(p => ({ sha: p })) });
const PR_DIFF =
    'diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n+a\n' + 'diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1,2 @@\n+b\n+b2\n';
function baseMergeGitHub({ sinceCommits, mergeFiles = ['master_only.py'], authorFiles = ['b.py'] }) {
    const calls = { getCommit: [], compare: [] };
    const github = {
        rest: {
            pulls: {
                get: async () => ({ data: { number: 1, draft: false, state: 'open', head: { sha: A }, base: { sha: SHA('b'), ref: 'master' } } }),
                listReviews: async () => ({
                    data: [{ user: { login: 'openlibrary-bot' }, commit_id: P, submitted_at: '2026-01-01', body: 'x\n<!-- ol-pr-review-bot f=0 -->' }]
                })
            },
            repos: {
                compareCommitsWithBasehead: async ({ basehead, headers }) => {
                    calls.compare.push(basehead);
                    if (headers) return { data: PR_DIFF };
                    // The merge against its base-side parent: the PR's own changes, plus any conflict fixes.
                    if (basehead === `${X2}...${M}`)
                        return { data: { files: ['a.py', 'b.py', ...mergeFiles.filter(f => f !== 'master_only.py')].map(filename => ({ filename })) } };
                    if (basehead === `${P}...${A}`)
                        return { data: { status: 'ahead', files: [{}], total_commits: sinceCommits.length, commits: sinceCommits } };
                    // master...head: the PR's own commits.
                    const own = [commit(SHA('0'), MB), commit(P, SHA('0')), commit(M, P, X2), commit(A, M)];
                    return { data: { status: 'diverged', merge_base_commit: { sha: MB }, total_commits: own.length, commits: own } };
                },
                getCommit: async ({ ref }) => {
                    calls.getCommit.push(ref);
                    // A merge's own files are its diff against the PR-side parent: master's changes.
                    return { data: { files: (ref === A ? authorFiles : mergeFiles).map(filename => ({ filename })) } };
                }
            }
        },
        paginate: async (method, params) => (await method(params)).data,
        graphql: async () => ({ repository: { pullRequest: { reviewThreads: { nodes: [], pageInfo: { hasNextPage: false, endCursor: null } } } } })
    };
    return { github, calls };
}

test("range: a base merge plus one author commit reviews the PR diff for that commit's files only", async () => {
    const { github, calls } = baseMergeGitHub({ sinceCommits: [commit(X1, MB), commit(X2, X1), commit(M, P, X2), commit(A, M)] });
    const res = await runScript(range.resolveRange, { github, context: prCtx, env: { GITHUB_WORKSPACE: dir }, cwd: dir });
    assert.equal(res.outputs.repost, 'false');
    assert.equal(res.outputs.incremental, 'true');
    assert.equal(res.outputs.base_sha, MB, 'the PR diff, from the merge base');
    assert.equal(res.outputs.files, JSON.stringify(['b.py']));
    assert.deepEqual(calls.getCommit, [A, M], "master's own commits are never read; the merge only for conflict fixes");
    assert.equal(readFileSync(join(dir, 'review.diff'), 'utf8'), 'diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1,2 @@\n+b\n+b2\n');
    assert.equal(readFileSync(join(dir, 'pr.diff'), 'utf8'), PR_DIFF, 'the whole PR diff, for anchors');
    const rangeJson = JSON.parse(readFileSync(join(dir, 'review-range.json'), 'utf8'));
    assert.equal(rangeJson.prior_review_sha, P);
    assert.deepEqual(rangeJson.files, ['b.py']);
});
test('range: only a base merge since the last review -> no model, carry the last verdict', async () => {
    const { github, calls } = baseMergeGitHub({ sinceCommits: [commit(X1, MB), commit(X2, X1), commit(M, P, X2)] });
    const res = await runScript(range.resolveRange, { github, context: prCtx, env: { GITHUB_WORKSPACE: dir }, cwd: dir });
    assert.equal(res.outputs.skip, 'false');
    assert.equal(res.outputs.repost, 'true');
    assert.equal(res.outputs.verdict_sha, P);
    assert.deepEqual(calls.getCommit, [M]);
});
test('range: a conflict fixed by hand in a base merge is re-reviewed', async () => {
    // The merge changed a.py relative to both parents: the author resolved a conflict there.
    const { github } = baseMergeGitHub({ sinceCommits: [commit(X1, MB), commit(X2, X1), commit(M, P, X2)], mergeFiles: ['master_only.py', 'a.py'] });
    const res = await runScript(range.resolveRange, { github, context: prCtx, env: { GITHUB_WORKSPACE: dir }, cwd: dir });
    assert.equal(res.outputs.repost, 'false', 'a resolved conflict is new code to review');
    assert.equal(res.outputs.files, JSON.stringify(['a.py']));
});
test('range: a commit listing 300 files (GitHub truncates there) falls back to a full review', async () => {
    const many = Array.from({ length: 300 }, (_, i) => `f${i}.py`);
    const { github } = baseMergeGitHub({ sinceCommits: [commit(M, P, X2), commit(A, M)], authorFiles: many });
    const res = await runScript(range.resolveRange, { github, context: prCtx, env: { GITHUB_WORKSPACE: dir }, cwd: dir });
    assert.equal(res.outputs.incremental, 'false');
    assert.equal(res.outputs.files || '', '');
});
test('status repost: carries the verdict of the review on VERDICT_SHA, an earlier commit', async () => {
    for (const [f, state] of [
        [0, 'success'],
        [2, 'failure']
    ]) {
        const { github, calls } = mockGitHub({
            prGet: async () => ({ data: { head: { sha: A } } }),
            listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: P, body: `x\n<!-- ol-pr-review-bot f=${f} -->` }] })
        });
        await runScript(status.postStatus, { github, context, env: { PR: '1', HEAD_SHA: A, REPOST: 'true', VERDICT_SHA: P, RUN_URL: 'u' } });
        assert.equal(calls.createCommitStatus[0].sha, A);
        assert.equal(calls.createCommitStatus[0].state, state);
    }
});
test('post refetchDiff: cuts the PR diff to the files analyze listed, and keeps the whole diff for anchors', async () => {
    const { github } = baseMergeGitHub({ sinceCommits: [] });
    const env = { BASE_SHA: MB, HEAD_SHA: A, FILES: JSON.stringify(['b.py']) };
    await runScript(post.refetchDiff, { github, context, env: { ...env, GITHUB_WORKSPACE: dir }, cwd: dir });
    assert.equal(readFileSync(join(dir, 'review.diff'), 'utf8'), 'diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1,2 @@\n+b\n+b2\n');
    assert.equal(readFileSync(join(dir, 'pr.diff'), 'utf8'), PR_DIFF);
    const bad = await runScript(post.refetchDiff, { github, context, env: { ...env, FILES: '{"x":1}', GITHUB_WORKSPACE: dir }, cwd: dir });
    assert.equal(bad.failed, 'Unexpected review range.');
});

// ===================== A comment anchor GitHub can't resolve =====================
test('post: a 422 on an anchor posts again with the inline comments in the summary', async () => {
    const review = cleanReview();
    review.dimensions.correctness = { status: 'findings' };
    review.findings = [{ dimension: 'correctness', severity: 'medium', confidence: 8, title: 'Off by one', body: 'Use <=.', path: 'x', line: 1 }];
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    github.rest.pulls.createReview = async p => {
        calls.createReview.push(p);
        if (p.comments.length) throw Object.assign(new Error('Unprocessable Entity: "Line could not be resolved"'), { status: 422 });
        return { data: { id: 999 } };
    };
    github.rest.pulls.listReviews = async () => ({ data: [{ id: 999 }] });
    const env = { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), INCREMENTAL: 'false', GITHUB_WORKSPACE: dir };
    const res = await runScript(post.validateAndPost, { github, context, env, cwd: dir });
    assert.equal(res.failed, null);
    assert.equal(calls.createReview.length, 2);
    const retry = calls.createReview[1];
    assert.equal(retry.event, 'REQUEST_CHANGES', 'the verdict is kept');
    assert.deepEqual(retry.comments, []);
    assert.match(retry.body, /### Findings without an in-diff anchor\n\n- \*\*MEDIUM · Correctness — Off by one\*\*/);
    assert.match(retry.body, /<!-- ol-pr-review-bot f=1 -->/);
    assert.equal(res.warnings.length, 1);
});

// ===================== Review text =====================
test('post: the one-line footer gives the next step, and asks for no comments', async () => {
    const head = SHA('a');
    const bodies = [],
        comments = [];
    const withFinding = cleanReview();
    withFinding.dimensions.correctness = { status: 'findings' };
    withFinding.findings = [{ dimension: 'correctness', severity: 'low', confidence: 8, title: 'Off by one', body: 'Use <=.', path: 'x', line: 1 }];
    for (const [minutes, review] of [
        ['10', withFinding],
        ['', withFinding],
        ['10', cleanReview()]
    ]) {
        writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
        writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
        // An earlier review, so each pass is a re-review and writes the summary comment.
        const earlier = { id: 1, user: { login: 'openlibrary-bot' }, state: 'COMMENTED', commit_id: SHA('c'), body: '<!-- ol-pr-review-bot f=0 -->' };
        const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }), listReviews: async () => ({ data: [earlier] }) });
        const env = { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), INCREMENTAL: 'false', PUSH_REVIEW_MINUTES: minutes, GITHUB_WORKSPACE: dir };
        await runScript(post.validateAndPost, { github, context, env, cwd: dir });
        bodies.push(calls.createReview[0].body);
        comments.push(JSON.parse(readFileSync(join(dir, 'summary-comment.json'), 'utf8')).body);
    }
    const link = String.raw`\[How this bot works\]\([^)]*docs/code-review-bot\.md\)`;
    const ask = 'Please address the feedback above before a maintainer reviews this PR';
    assert.match(bodies[0], new RegExp(`<sub>${ask} · ${link} · Reviews new pushes after 10 minutes</sub>`), 'a suggestion is feedback too');
    assert.match(bodies[1], new RegExp(`<sub>${ask} · ${link}</sub>`));
    // A clean approval is bare: only the hidden marker. The summary comment has the rest.
    assert.equal(bodies[2], '<!-- ol-pr-review-bot f=0 -->');
    assert.match(comments[2], /\n\nA plain summary with nothing sensitive\.\n\n/);
    assert.match(
        comments[2],
        new RegExp(`<sub>A maintainer will review this PR next · ${link} · Updated after each review; new pushes are reviewed after 10 minutes</sub>`)
    );
    assert.match(comments[0], /<sub>Please address the feedback before a maintainer reviews this PR · /);
    for (const b of [...bodies, ...comments]) assert.doesNotMatch(b, /on behalf of|@openlibrary-bot review|\[!TIP\]|Dimensions|optional/);
});

// ===================== Part of a review held back =====================
const heldBackPost = async (env, reviews = []) => {
    const review = cleanReview();
    review.dimensions.correctness = { status: 'findings' };
    review.findings = [{ dimension: 'correctness', severity: 'medium', confidence: 8, title: 'Off by one', body: 'Use <=.', path: 'x', line: 1 }];
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+ok\n');
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }), listReviews: async () => ({ data: reviews }) });
    const res = await runScript(post.validateAndPost, {
        github,
        context,
        env: { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), INCREMENTAL: 'false', GITHUB_WORKSPACE: dir, ...env },
        cwd: dir
    });
    return { res, calls };
};
test('post: a blocking held-back part -> the rest is posted, with a fixed note and h=1 in the marker', async () => {
    const { calls } = await heldBackPost({ HELD_BACK: 'true', WITHHELD_BLOCKING: 'true' });
    const body = calls.createReview[0].body;
    assert.match(
        body,
        /> \[!IMPORTANT\]\n> Part of this review was held back because it may be security-sensitive\. A maintainer needs to look at this PR before it can merge\./
    );
    assert.match(body, /<!-- ol-pr-review-bot f=1 h=1 -->/);
    assert.equal(calls.createReview[0].comments.length, 1, 'the published finding is still posted');
});
test('post: the held-back note gives the command to read it only when analyze kept an encrypted copy', async () => {
    const kept = (await heldBackPost({ HELD_BACK: 'true', WITHHELD_BLOCKING: 'true', HELD_BACK_KEPT: 'true' })).calls.createReview[0].body;
    assert.match(kept, /can merge\.\n> Staff can read it with `scripts\/show_held_back_findings\.mjs 1`\./);
    const notKept = (await heldBackPost({ HELD_BACK: 'true', WITHHELD_BLOCKING: 'true' })).calls.createReview[0].body;
    assert.doesNotMatch(notKept, /show_held_back_findings/);
});
// A maintainer cleared a held-back part by dismissing the review that held it back. A later one is
// still noted and kept for staff, but doesn't block: the bot can't tell if it's the same concern.
const clearedHold = state => ({
    id: 5,
    user: { login: 'openlibrary-bot' },
    commit_id: SHA('c'),
    state,
    body: '**No published findings** on `ccccccc`.\n\n<!-- ol-pr-review-bot f=0 h=1 -->'
});
test('post: after a maintainer cleared a held-back part, a new blocking one is noted but does not block', async () => {
    const { calls } = await heldBackPost({ HELD_BACK: 'true', WITHHELD_BLOCKING: 'true' }, [clearedHold('DISMISSED')]);
    const body = calls.createReview[0].body;
    assert.match(body, /> \[!NOTE\]\n> Part of this review was held back because it may be security-sensitive\. None of it blocks this PR\./);
    assert.match(body, /<!-- ol-pr-review-bot f=1 -->/, 'no h=1, so later reviews and the status do not count it');
    assert.doesNotMatch(body, /h=1/);
});
test('post: a held-back review nobody dismissed still blocks a new held-back part', async () => {
    const { calls } = await heldBackPost({ HELD_BACK: 'true', WITHHELD_BLOCKING: 'true' }, [clearedHold('CHANGES_REQUESTED')]);
    assert.match(calls.createReview[0].body, /<!-- ol-pr-review-bot f=1 h=1 -->/);
});
test('status: a blocking held-back part does not block once a maintainer cleared one on the PR', async () => {
    const head = SHA('a');
    const statusFor = async earlier => {
        const { github, calls } = mockGitHub({
            prGet: async () => ({ data: { head: { sha: head } } }),
            listReviews: async () => ({
                data: [...earlier, { user: { login: 'openlibrary-bot' }, commit_id: head, state: 'APPROVED', body: '<!-- ol-pr-review-bot f=0 -->' }]
            }),
            reviewThreads: []
        });
        const env = {
            PR: '1',
            HEAD_SHA: head,
            POST_RESULT: 'success',
            PUBLIC_FINDINGS_COUNT: '0',
            WITHHELD: 'false',
            HELD_BACK: 'true',
            WITHHELD_BLOCKING: 'true',
            REPOST: 'false',
            RUN_URL: 'u'
        };
        await runScript(status.postStatus, { github, context, env });
        return calls.createCommitStatus[0].state;
    };
    assert.equal(await statusFor([clearedHold('DISMISSED')]), 'success');
    assert.equal(await statusFor([]), 'failure');
});
test('post: a non-blocking held-back part -> a note that says so, and no h=1', async () => {
    const { calls } = await heldBackPost({ HELD_BACK: 'true', WITHHELD_BLOCKING: 'false' });
    const body = calls.createReview[0].body;
    assert.match(body, /None of it blocks this PR\./);
    assert.match(body, /<!-- ol-pr-review-bot f=1 -->/);
});
test('post: nothing held back -> no note', async () => {
    const { calls } = await heldBackPost({ HELD_BACK: 'false', WITHHELD_BLOCKING: 'false' });
    assert.ok(!/held back/.test(calls.createReview[0].body));
});
test('post: if its own gate would hold back more than analyze did, it posts nothing and fails', async () => {
    const review = cleanReview();
    review.summary = 'Guards against SQL injection.';
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), '');
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    const res = await runScript(post.validateAndPost, {
        github,
        context,
        env: { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), GITHUB_WORKSPACE: dir },
        cwd: dir
    });
    assert.equal(calls.createReview.length, 0);
    assert.ok(res.failed);
});
test('status: a repost reads a blocking held-back part from the marker', async () => {
    const head = SHA('a');
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => ({ data: [{ user: { login: 'openlibrary-bot' }, commit_id: head, body: 'x\n<!-- ol-pr-review-bot f=0 h=1 -->' }] })
    });
    await runScript(status.postStatus, { github, context, env: { PR: '1', HEAD_SHA: head, REPOST: 'true', RUN_URL: 'u' } });
    assert.equal(calls.createCommitStatus[0].state, 'failure');
    assert.equal(calls.createCommitStatus[0].description, 'Feedback withheld for maintainer review.');
});
test('status: a later clean review stays red while an earlier blocking held-back part is not dismissed', async () => {
    const head = SHA('a');
    for (const [state, want] of [
        ['CHANGES_REQUESTED', 'failure'],
        ['DISMISSED', 'success']
    ]) {
        const { github, calls } = mockGitHub({
            prGet: async () => ({ data: { head: { sha: head } } }),
            listReviews: async () => ({
                data: [
                    { user: { login: 'openlibrary-bot' }, commit_id: SHA('c'), state, body: 'x\n<!-- ol-pr-review-bot f=0 h=1 -->' },
                    { user: { login: 'openlibrary-bot' }, commit_id: head, state: 'APPROVED', body: 'y\n<!-- ol-pr-review-bot f=0 -->' }
                ]
            })
        });
        const env = {
            PR: '1',
            HEAD_SHA: head,
            POST_RESULT: 'success',
            PUBLIC_FINDINGS_COUNT: '0',
            WITHHELD: 'false',
            HELD_BACK: 'false',
            REPOST: 'false',
            RUN_URL: 'u'
        };
        await runScript(status.postStatus, { github, context, env });
        assert.equal(calls.createCommitStatus[0].state, want, state);
    }
});
test('post: never approves while a blocking part is held back', async () => {
    const review = cleanReview();
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), '');
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    const env = { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), GITHUB_WORKSPACE: dir, HELD_BACK: 'true', WITHHELD_BLOCKING: 'true' };
    await runScript(post.validateAndPost, { github, context, env, cwd: dir });
    assert.equal(calls.createReview[0].event, 'REQUEST_CHANGES');
});
// #14495: three later reviews said "No issues found" yet requested changes, with no reason given.
const earlierHoldPost = async state => {
    writeFileSync(join(dir, 'review.json'), JSON.stringify(cleanReview()));
    writeFileSync(join(dir, 'review.diff'), '');
    const head = SHA('a');
    const held = {
        id: 5,
        user: { login: 'openlibrary-bot' },
        commit_id: SHA('c'),
        state,
        html_url: 'https://github.com/internetarchive/openlibrary/pull/1#pullrequestreview-5',
        body: 'x\n<!-- ol-pr-review-bot f=0 h=1 -->'
    };
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }), listReviews: async () => ({ data: [held] }) });
    const env = { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), INCREMENTAL: 'false', GITHUB_WORKSPACE: dir, HELD_BACK: 'false', WITHHELD_BLOCKING: 'false' };
    await runScript(post.validateAndPost, { github, context, env, cwd: dir });
    return { ...calls.createReview[0], calls, comment: JSON.parse(readFileSync(join(dir, 'summary-comment.json'), 'utf8')).body };
};
test('post: a clean review held at REQUEST_CHANGES by an earlier held-back review posts nothing new and says why, with a link', async () => {
    const posted = await earlierHoldPost('CHANGES_REQUESTED');
    // The held-back review already requests changes, so the commit is added to it.
    assert.equal(posted.calls.createReview.length, 0);
    assert.equal(posted.calls.updateReview[0].review_id, 5);
    assert.match(
        posted.comment,
        /> \[!IMPORTANT\]\n> Part of an \[earlier review of `ccccccc`\]\(https:\/\/github\.com\/internetarchive\/openlibrary\/pull\/1#pullrequestreview-5\) was held back as possibly security-sensitive, so changes are still requested\. A maintainer needs to look at it, then dismiss that review\./
    );
    assert.match(posted.comment, /<sub>Waiting for a maintainer to check the held-back review · /);
    assert.doesNotMatch(posted.comment, /A maintainer will review this PR next/);
});
test('post: once a maintainer dismissed the held-back review, a clean review approves with no note', async () => {
    const posted = await earlierHoldPost('DISMISSED');
    assert.equal(posted.event, 'APPROVE');
    assert.equal(posted.body, '<!-- ol-pr-review-bot f=0 -->', 'a bare approval');
    assert.doesNotMatch(posted.comment, /held back|changes are still requested/);
    assert.match(posted.comment, /<sub>A maintainer will review this PR next · /);
});

// ===================== Anchors on the whole PR diff =====================
// A re-review's review.diff has only the files changed since the last review, but a finding can be
// about a line the PR changed earlier. GitHub accepts any line in the PR's diff.
const anchorPost = async ({ withPrDiff }) => {
    const review = cleanReview();
    review.dimensions.correctness = { status: 'findings' };
    review.findings = [{ dimension: 'correctness', severity: 'medium', confidence: 8, title: 'Caller breaks', body: 'Update it.', path: 'a.py', line: 1 }];
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), 'diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n+b\n');
    if (withPrDiff)
        writeFileSync(
            join(dir, 'pr.diff'),
            'diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n+a\ndiff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n+b\n'
        );
    const head = SHA('a');
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: head } } }) });
    const env = { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), INCREMENTAL: 'true', GITHUB_WORKSPACE: dir };
    await runScript(post.validateAndPost, { github, context, env, cwd: dir });
    return calls.createReview[0];
};
test('post: a re-review finding on a file outside review.diff but in the PR gets an inline comment', async () => {
    const posted = await anchorPost({ withPrDiff: true });
    assert.equal(posted.comments.length, 1);
    assert.equal(posted.comments[0].path, 'a.py');
    assert.doesNotMatch(posted.body, /Findings without an in-diff anchor/);
});
test('post: without pr.diff, anchors fall back to review.diff (a finding outside it is a note)', async () => {
    const posted = await anchorPost({ withPrDiff: false });
    assert.equal(posted.comments.length, 0);
    assert.match(posted.body, /### Notes \(won't block\)\n\n.*\n\n- \*\*Correctness — Caller breaks\*\* · `a\.py:1`/);
    assert.match(posted.body, /<!-- ol-pr-review-bot f=0 -->/, 'a note does not count');
});

// ===================== GitHub 5xx when posting =====================
// #14292: createReview returned a 500 and the PR was left with no review.
const serverErrorPost = async ({ failures, createdAnyway = false, checkFailures = 0 }) => {
    writeFileSync(join(dir, 'review.json'), JSON.stringify(cleanReview()));
    writeFileSync(join(dir, 'review.diff'), '');
    const head = SHA('a');
    let created = null;
    let errored = false;
    let checksLeft = checkFailures;
    const { github, calls } = mockGitHub({
        prGet: async () => ({ data: { head: { sha: head } } }),
        listReviews: async () => {
            // After a failed post, the "was it posted anyway?" check can fail too.
            if (errored && checksLeft-- > 0) throw Object.assign(new Error('Server Error'), { status: 502 });
            return listed();
        }
    });
    const listed = () => ({
        data: created
            ? [{ id: created.id, user: { login: 'openlibrary-bot' }, commit_id: head, submitted_at: new Date().toISOString(), body: created.body }]
            : []
    });
    let left = failures;
    const create = github.rest.pulls.createReview;
    github.rest.pulls.createReview = async p => {
        if (left-- > 0) {
            calls.createReview.push(p);
            errored = true;
            if (createdAnyway) created = { id: 555, body: p.body };
            throw Object.assign(new Error('Server Error'), { status: 500 });
        }
        const res = await create(p);
        created = { id: res.data.id, body: p.body };
        return res;
    };
    const sleeps = [];
    const res = await runScript(args => post.validateAndPost({ ...args, sleep: async ms => sleeps.push(ms) }), {
        github,
        context,
        env: { PR: '1', HEAD_SHA: head, BASE_SHA: SHA('b'), GITHUB_WORKSPACE: dir },
        cwd: dir
    }).catch(e => ({ thrown: e }));
    return { res, calls, sleeps };
};
test('post: a 5xx from createReview is retried, and the review still posts', async () => {
    const { res, calls, sleeps } = await serverErrorPost({ failures: 1 });
    assert.equal(res.thrown, undefined);
    assert.equal(res.failed, null);
    assert.equal(calls.createReview.length, 2);
    assert.deepEqual(sleeps, [10000]);
    assert.match(res.warnings.join('\n'), /GitHub returned 500 posting the review; trying again \(1 of 2\)/);
});
test('post: a 5xx after GitHub created the review does not post it twice', async () => {
    const { res, calls } = await serverErrorPost({ failures: 1, createdAnyway: true });
    assert.equal(res.thrown, undefined);
    assert.equal(res.failed, null, 'the review GitHub created counts as posted');
    assert.equal(calls.createReview.length, 1);
});
test('post: a failed "was it posted?" check does not stop the retry', async () => {
    const { res, calls, sleeps } = await serverErrorPost({ failures: 1, checkFailures: 1 });
    assert.equal(res.thrown, undefined);
    assert.equal(res.failed, null);
    assert.equal(calls.createReview.length, 2);
    assert.deepEqual(sleeps, [10000]);
    assert.match(res.warnings.join('\n'), /Could not check whether the review was posted \(Server Error\); trying again anyway/);
});
test('post: after two retries a 5xx still fails the job', async () => {
    const { res, calls, sleeps } = await serverErrorPost({ failures: 3 });
    assert.equal(res.thrown.status, 500);
    assert.equal(calls.createReview.length, 3);
    assert.deepEqual(sleeps, [10000, 20000]);
});

// ===================== Files that already match the base branch =====================
// #14495: master's changes committed into the branch by hand made them part of the PR's diff.
function baseTreeGitHub({ changed, tree, truncated = false, prior = false }) {
    const github = {
        rest: {
            pulls: {
                get: async () => ({ data: { number: 1, draft: false, state: 'open', head: { sha: A }, base: { sha: MB, ref: 'master' } } }),
                listReviews: async () => ({
                    data: prior
                        ? [{ user: { login: 'openlibrary-bot' }, commit_id: P, submitted_at: '2026-01-01', body: 'x\n<!-- ol-pr-review-bot f=0 -->' }]
                        : []
                })
            },
            repos: {
                compareCommitsWithBasehead: async ({ basehead, headers }) => {
                    if (headers) return { data: PR_DIFF };
                    // The prior review is not an ancestor, so a full review (keeps this test to the filter).
                    if (basehead === `${P}...${A}`) return { data: { status: 'diverged' } };
                    return { data: { files: changed } };
                }
            },
            git: { getTree: async ({ tree_sha }) => ({ data: { truncated, tree: tree_sha === 'master' ? tree : [] } }) }
        },
        paginate: async (method, params) => (await method(params)).data,
        graphql: async () => ({ repository: { pullRequest: { reviewThreads: { nodes: [], pageInfo: { hasNextPage: false, endCursor: null } } } } })
    };
    return github;
}
const blob = (path, sha) => ({ path, sha, type: 'blob' });
test('range: a file the PR leaves exactly as it is on master is not reviewed', async () => {
    const github = baseTreeGitHub({
        changed: [
            { filename: 'a.py', sha: 'same', status: 'modified' },
            { filename: 'b.py', sha: 'new', status: 'modified' }
        ],
        tree: [blob('a.py', 'same'), blob('b.py', 'old')]
    });
    const res = await runScript(range.resolveRange, { github, context: prCtx, env: { GITHUB_WORKSPACE: dir }, cwd: dir });
    assert.equal(res.outputs.repost, 'false');
    assert.equal(res.outputs.files, JSON.stringify(['b.py']));
    assert.equal(readFileSync(join(dir, 'review.diff'), 'utf8'), 'diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1,2 @@\n+b\n+b2\n');
});
test('range: a rename keeps both names, and a deletion master also made is left out', async () => {
    const github = baseTreeGitHub({
        changed: [
            { filename: 'b.py', previous_filename: 'old_b.py', sha: 'new', status: 'renamed' },
            { filename: 'gone.py', sha: 'x', status: 'removed' },
            { filename: 'kept_gone.py', sha: 'x', status: 'removed' }
        ],
        tree: [blob('kept_gone.py', 'x')]
    });
    const res = await runScript(range.resolveRange, { github, context: prCtx, env: { GITHUB_WORKSPACE: dir }, cwd: dir });
    assert.equal(res.outputs.files, JSON.stringify(['b.py', 'kept_gone.py', 'old_b.py']));
});
test('range: when every changed file already matches master, the last verdict is carried', async () => {
    const github = baseTreeGitHub({ changed: [{ filename: 'a.py', sha: 'same', status: 'modified' }], tree: [blob('a.py', 'same')], prior: true });
    const res = await runScript(range.resolveRange, { github, context: prCtx, env: { GITHUB_WORKSPACE: dir }, cwd: dir });
    assert.equal(res.outputs.repost, 'true');
    assert.equal(res.outputs.verdict_sha, P);
});
test('range: a truncated tree, or nothing matching, changes nothing', async () => {
    for (const opts of [
        { changed: [{ filename: 'a.py', sha: 'same', status: 'modified' }], tree: [blob('a.py', 'same')], truncated: true },
        { changed: [{ filename: 'a.py', sha: 'new', status: 'modified' }], tree: [blob('a.py', 'old')] }
    ]) {
        const res = await runScript(range.resolveRange, { github: baseTreeGitHub(opts), context: prCtx, env: { GITHUB_WORKSPACE: dir }, cwd: dir });
        assert.equal(res.outputs.files || '', '', 'a full review of the whole PR diff');
        assert.equal(readFileSync(join(dir, 'review.diff'), 'utf8'), PR_DIFF);
    }
});

// ===================== Every blocking finding gets a thread =====================
const shared = load(join(SCRIPTS, 'shared.cjs'));
const DIFF3 = [
    'diff --git a/mid.py b/mid.py\n--- a/mid.py\n+++ b/mid.py\n@@ -17,7 +17,7 @@\n C17\n C18\n C19\n-C20\n+C20b\n C21\n C22\n C23\n',
    'diff --git a/del.py b/del.py\n--- a/del.py\n+++ b/del.py\n@@ -9,7 +9,6 @@\n D9\n D10\n D11\n-D12\n D13\n D14\n D15\n',
    'diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-GONE\n',
    'diff --git a/img.png b/img.png\nBinary files a/img.png and b/img.png differ\n'
].join('');
test('diffAnchors: right-side lines per file, and the first hunk line as the fallback (never line 1)', () => {
    const a = shared.diffAnchors(DIFF3);
    assert.deepEqual([...a.lines.get('mid.py').keys()], [17, 18, 19, 20, 21, 22, 23]);
    assert.equal(a.lines.get('mid.py').get(20), 'C20b');
    assert.deepEqual(a.firstHunk.get('mid.py'), { line: 17, side: 'RIGHT' });
    assert.deepEqual(a.firstHunk.get('del.py'), { line: 9, side: 'RIGHT' }, 'deletions only: its context lines');
    assert.deepEqual(a.firstHunk.get('gone.py'), { line: 1, side: 'LEFT' }, 'a deleted file has only an old side');
    assert.equal(a.lines.get('gone.py').size, 0);
    assert.ok(a.lines.has('img.png') && !a.firstHunk.has('img.png'), 'a binary file can take a file-level thread, with no fallback');
});
test('threadKind: line, file, or none', () => {
    const a = shared.diffAnchors(DIFF3);
    assert.equal(shared.threadKind({ path: 'mid.py', line: 20 }, a), 'line');
    assert.equal(shared.threadKind({ path: 'mid.py', start_line: 18, line: 20 }, a), 'line');
    assert.equal(shared.threadKind({ path: 'mid.py', line: 1 }, a), 'file', 'a line outside the diff: the whole file');
    assert.equal(shared.threadKind({ path: 'mid.py', start_line: 1, line: 20 }, a), 'file', 'a range starting outside the diff');
    const twoHunks = shared.diffAnchors('diff --git a/t.py b/t.py\n--- a/t.py\n+++ b/t.py\n@@ -1 +1 @@\n+a\n@@ -5 +5 @@\n+e\n');
    assert.equal(shared.threadKind({ path: 't.py', start_line: 1, line: 5 }, twoHunks), 'file', 'a range across two hunks: the whole file');
    assert.equal(shared.threadKind({ path: 'gone.py' }, a), 'file');
    assert.equal(shared.threadKind({ path: 'other.py', line: 1 }, a), null);
    assert.equal(shared.threadKind({ line: 20 }, a), null);
});

// A mock for the pending-review flow: createReview without an event makes a pending review,
// addPullRequestReviewThread adds threads, submitReview submits it.
function threadGitHub({ fileThread = () => ({ id: 'PRRT_f' }), lineThread = () => ({ id: 'PRRT_l' }), submit, pendingLeft = false, deleteFails = false } = {}) {
    const calls = { createReview: [], threads: [], submit: [], deleted: [] };
    const listed = () => [
        ...(pendingLeft ? [{ id: 7, user: { login: 'openlibrary-bot' }, state: 'PENDING' }] : []),
        ...(calls.submit.length ? [{ id: 50, user: { login: 'openlibrary-bot' }, commit_id: SHA('a'), state: 'CHANGES_REQUESTED' }] : [])
    ];
    const github = {
        rest: {
            pulls: {
                get: async () => ({ data: { head: { sha: SHA('a') }, user: { login: 'contributor' } } }),
                listReviews: async () => ({ data: listed() }),
                createReview: async p => {
                    calls.createReview.push(p);
                    return { data: p.event ? { id: 49 } : { id: 50, node_id: 'PRR_50' } };
                },
                submitReview: async p => {
                    if (submit) await submit(p);
                    calls.submit.push(p);
                    return { data: { id: 50 } };
                },
                deletePendingReview: async p => {
                    if (deleteFails) throw Object.assign(new Error('Not Found'), { status: 404 });
                    calls.deleted.push(p.review_id);
                    return { data: {} };
                }
            },
            repos: { compareCommitsWithBasehead: async () => ({ data: { status: 'ahead', files: [{}] } }) }
        },
        paginate: async (method, params) => (await method(params)).data,
        graphql: async (query, vars) => {
            if (!/addPullRequestReviewThread/.test(query))
                return { repository: { pullRequest: { reviewThreads: { nodes: [], pageInfo: { hasNextPage: false } } } } };
            calls.threads.push(vars.input);
            const thread = vars.input.subjectType === 'FILE' ? fileThread(vars.input) : lineThread(vars.input);
            return { addPullRequestReviewThread: { thread } };
        }
    };
    return { github, calls };
}
const threadPost = async (findings, gh) => {
    const review = cleanReview();
    review.dimensions.correctness = { status: 'findings' };
    review.findings = findings.map(f => ({ dimension: 'correctness', severity: 'medium', confidence: 8, title: 'T', body: 'B', ...f }));
    writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
    writeFileSync(join(dir, 'review.diff'), DIFF3);
    writeFileSync(join(dir, 'pr.diff'), DIFF3);
    const env = { PR: '1', HEAD_SHA: SHA('a'), BASE_SHA: SHA('b'), INCREMENTAL: 'false', GITHUB_WORKSPACE: dir };
    return runScript(post.validateAndPost, { github: gh.github, context, env, cwd: dir });
};
test('post: a file-level finding goes on the whole file through a pending review, then submits with the verdict', async () => {
    const gh = threadGitHub();
    const res = await threadPost(
        [
            { title: 'Line', path: 'mid.py', line: 20 },
            { title: 'Whole file', path: 'mid.py' }
        ],
        gh
    );
    assert.equal(res.failed, null);
    assert.equal(gh.calls.createReview.length, 1);
    assert.equal(gh.calls.createReview[0].event, undefined, 'created pending');
    assert.equal(gh.calls.createReview[0].comments.length, 1, 'the line comment goes in with it');
    assert.deepEqual(
        gh.calls.threads.map(t => [t.pullRequestReviewId, t.path, t.subjectType]),
        [['PRR_50', 'mid.py', 'FILE']]
    );
    assert.match(gh.calls.threads[0].body, /^\*\*MEDIUM · Correctness — Whole file\*\*/);
    assert.doesNotMatch(gh.calls.threads[0].body, /line `/, "the agent prompt names no line it doesn't have");
    assert.equal(gh.calls.submit[0].event, 'REQUEST_CHANGES');
    assert.match(gh.calls.submit[0].body, /<!-- ol-pr-review-bot f=2 -->/, 'both threads count');
    assert.deepEqual(gh.calls.deleted, []);
});
test('post: a file-level thread GitHub returns null for falls back to the first hunk line, not line 1', async () => {
    const gh = threadGitHub({ fileThread: () => null });
    await threadPost([{ path: 'mid.py' }, { path: 'gone.py' }], gh);
    const lines = gh.calls.threads.filter(t => !t.subjectType).map(t => [t.path, t.line, t.side]);
    assert.deepEqual(lines, [
        ['mid.py', 17, 'RIGHT'],
        ['gone.py', 1, 'LEFT']
    ]);
    assert.match(gh.calls.submit[0].body, /<!-- ol-pr-review-bot f=2 -->/);
});
test('post: a finding that gets no thread at all goes in the summary and still blocks', async () => {
    const gh = threadGitHub({
        fileThread: () => null,
        lineThread: () => {
            throw new Error('Line could not be resolved');
        }
    });
    await threadPost([{ title: 'Stuck', path: 'mid.py' }], gh);
    const body = gh.calls.submit[0].body;
    assert.match(body, /### Findings without an in-diff anchor\n\n- \*\*MEDIUM · Correctness — Stuck\*\* · `mid\.py`/);
    assert.match(body, /<!-- ol-pr-review-bot f=1 -->/);
    assert.equal(gh.calls.submit[0].event, 'REQUEST_CHANGES');
});
test('post: a binary file whose file-level thread fails has no fallback line, so the finding goes in the summary', async () => {
    const gh = threadGitHub({ fileThread: () => null });
    await threadPost([{ title: 'Image', path: 'img.png' }], gh);
    assert.equal(gh.calls.threads.length, 1, 'no line fallback tried');
    assert.match(gh.calls.submit[0].body, /— Image\*\* · `img\.png`/);
});
test('post: a pending review left by an earlier run is deleted first (GitHub allows one per user per PR)', async () => {
    const gh = threadGitHub({ pendingLeft: true });
    await threadPost([{ path: 'mid.py' }], gh);
    assert.deepEqual(gh.calls.deleted, [7]);
    assert.equal(gh.calls.submit.length, 1);
});
test('post: a failed delete of a leftover pending review is a warning, and the review is still posted', async () => {
    const gh = threadGitHub({ pendingLeft: true, deleteFails: true });
    const res = await threadPost([{ path: 'mid.py' }], gh);
    assert.equal(res.failed, null);
    assert.ok(
        res.warnings.some(w => /Could not delete pending review 7/.test(w)),
        res.warnings.join('\n')
    );
    assert.equal(gh.calls.submit.length, 1);
});
test('post: if submitting fails, the pending review is deleted and the review is posted without file threads', async () => {
    let failures = 1;
    const gh = threadGitHub({
        submit: async () => {
            if (failures-- > 0) throw Object.assign(new Error('Unprocessable'), { status: 422 });
        }
    });
    await threadPost([{ title: 'Whole file', path: 'mid.py' }], gh);
    assert.deepEqual(gh.calls.deleted, [50]);
    const retry = gh.calls.createReview[1];
    assert.equal(retry.event, 'REQUEST_CHANGES', 'posted again in one call');
    assert.match(retry.body, /### Findings without an in-diff anchor\n\n- \*\*MEDIUM · Correctness — Whole file\*\*/);
    assert.match(retry.body, /<!-- ol-pr-review-bot f=1 -->/);
});
test('post: with no file-level findings, the review is posted in one call as before', async () => {
    const gh = threadGitHub();
    await threadPost([{ path: 'mid.py', line: 20 }], gh);
    assert.equal(gh.calls.createReview[0].event, 'REQUEST_CHANGES');
    assert.equal(gh.calls.threads.length, 0);
    assert.equal(gh.calls.submit.length, 0);
});

// ===================== A full re-review =====================
// After a change to the bot, a maintainer can ask for a review of a commit already reviewed.
const fullReviewRange = async (env, priorSha = SHA('a')) => {
    const head = SHA('a');
    const { github } = mockGitHub({
        prGet: async () => ({
            data: { number: 1, head: { sha: head }, base: { sha: SHA('b'), ref: 'master' }, draft: false, state: 'open', user: { login: 'author' } }
        }),
        listReviews: async () => ({
            data: [{ user: { login: 'openlibrary-bot' }, commit_id: priorSha, submitted_at: '2026-01-01', body: 'ok\n<!-- ol-pr-review-bot f=0 -->' }]
        }),
        listStatuses: async () => ({ data: [{ context: 'code-review', state: 'success' }] }),
        reviewThreads: []
    });
    // The whole PR's diff, as text when asked for a diff.
    github.rest.repos.compareCommitsWithBasehead = async p =>
        p.headers
            ? { data: 'diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+x\n' }
            : { data: { status: 'ahead', files: [], commits: [], total_commits: 0 } };
    const ctx = { ...context, eventName: 'issue_comment', payload: { issue: { number: 1 } } };
    const res = await runScript(range.resolveRange, { github, context: ctx, env: { GITHUB_WORKSPACE: dir, ...env }, cwd: dir });
    return { res, json: () => JSON.parse(readFileSync(join(dir, 'review-range.json'), 'utf8')) };
};
test('range: a full review runs on a commit already reviewed, over the whole PR', async () => {
    const { res, json } = await fullReviewRange({ FULL_REVIEW: 'true' });
    assert.equal(res.outputs.skip, 'false');
    assert.notEqual(res.outputs.repost, 'true', 'the model runs');
    assert.equal(res.outputs.incremental, 'false');
    assert.equal(res.outputs.files || '', '');
    assert.equal(json().full_review, true);
    assert.equal(json().prior_review_sha, null);
});
test('range: without it, the same commit is skipped as before', async () => {
    const { res } = await fullReviewRange({ FULL_REVIEW: 'false' });
    assert.equal(res.outputs.skip, 'true');
});
test('range: a full review on a newer commit is not incremental', async () => {
    const { res, json } = await fullReviewRange({ FULL_REVIEW: 'true' }, SHA('c'));
    assert.equal(res.outputs.incremental, 'false');
    assert.equal(json().full_review, true);
});

// ========================= security-review: starts a security review of a held-back part =========================
const heldReview = (state = 'CHANGES_REQUESTED') => ({
    user: { login: 'openlibrary-bot' },
    state,
    commit_id: SHA('a'),
    submitted_at: '2026-01-01',
    body: 'x\n<!-- ol-pr-review-bot f=0 h=1 -->'
});
const approvedReview = { user: { login: 'openlibrary-bot' }, state: 'APPROVED', commit_id: SHA('a'), body: 'y\n<!-- ol-pr-review-bot f=0 -->' };
const statusEnv = { PR: '1', HEAD_SHA: SHA('a'), POST_RESULT: 'success', PUBLIC_FINDINGS_COUNT: '0', WITHHELD: 'false', REPOST: 'false', RUN_URL: 'u' };
const runStatus = async (reviews, env = {}) => {
    const { github, calls } = mockGitHub({ prGet: async () => ({ data: { head: { sha: SHA('a') } } }), listReviews: async () => ({ data: reviews }) });
    await runScript(status.postStatus, { github, context, env: { ...statusEnv, ...env } });
    return { code: calls.createCommitStatus.map(s => s.state), security: calls.securityReview.map(s => [s.sha, s.state]) };
};

test('status: security-review is pending while a hold is open, and code-review still fails', async () => {
    assert.deepEqual(await runStatus([heldReview()], { HELD_BACK: 'true', WITHHELD_BLOCKING: 'true' }), {
        code: ['failure'],
        security: [[SHA('a'), 'pending']]
    });
    // An earlier review's hold, on a later clean pass.
    assert.deepEqual(await runStatus([heldReview(), approvedReview]), { code: ['failure'], security: [[SHA('a'), 'pending']] });
    // This pass's hold, though its review failed to post.
    assert.deepEqual(await runStatus([], { POST_RESULT: 'failure', HELD_BACK: 'true', WITHHELD_BLOCKING: 'true' }), {
        code: ['failure'],
        security: [[SHA('a'), 'pending']]
    });
});

test('status: security-review is success on a PR that never had a hold, and left alone once a hold was cleared', async () => {
    assert.deepEqual(await runStatus([approvedReview]), { code: ['success'], security: [[SHA('a'), 'success']] });
    // A held-back part that doesn't block starts no security review.
    assert.deepEqual(await runStatus([approvedReview], { HELD_BACK: 'true', WITHHELD_BLOCKING: 'false' }), {
        code: ['success'],
        security: [[SHA('a'), 'success']]
    });
    assert.deepEqual(await runStatus([heldReview('DISMISSED'), approvedReview]), { code: ['success'], security: [] });
});
