// Tests for the label the bot keeps on a PR while a held-back part blocks (held_back_label.cjs).
import { test } from 'vitest';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import yaml from 'js-yaml';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..');
const load = createRequire(import.meta.url);
const { HELD_BACK_LABEL, syncHeldBackLabel } = load(join(ROOT, '.github', 'scripts', 'code_review', 'held_back_label.cjs'));

const bot = { login: 'openlibrary-bot' };
const heldReview = (state = 'CHANGES_REQUESTED') => ({ id: 1, user: bot, state, body: 'x\n<!-- ol-pr-review-bot f=0 h=1 -->' });
const cleanReview = { id: 2, user: bot, state: 'APPROVED', body: '<!-- ol-pr-review-bot f=0 -->' };

const run = async ({ reviews, labels = [], pr = '7' }) => {
    const calls = { add: [], remove: [] };
    const github = {
        rest: {
            pulls: { listReviews: async () => ({ data: reviews }) },
            issues: {
                get: async () => ({ data: { labels: labels.map(name => ({ name })) } }),
                addLabels: async p => calls.add.push(p),
                removeLabel: async p => calls.remove.push(p)
            }
        },
        paginate: async (method, params) => (await method(params)).data
    };
    const core = { info: () => {} };
    await syncHeldBackLabel({ github, context: { repo: { owner: 'o', repo: 'r' } }, core, process: { env: { PR: pr } } });
    return calls;
};

test('syncHeldBackLabel: adds the label while a held-back part blocks', async () => {
    const calls = await run({ reviews: [cleanReview, heldReview()] });
    assert.deepEqual(calls.add, [{ owner: 'o', repo: 'r', issue_number: 7, labels: [HELD_BACK_LABEL] }]);
    assert.deepEqual(calls.remove, []);
});

test('syncHeldBackLabel: removes it once that review is dismissed, and leaves it alone when nothing changes', async () => {
    const cleared = await run({ reviews: [heldReview('DISMISSED'), cleanReview], labels: [HELD_BACK_LABEL, 'Bot: Fast Review'] });
    assert.deepEqual(cleared.remove, [{ owner: 'o', repo: 'r', issue_number: 7, name: HELD_BACK_LABEL }]);
    assert.deepEqual(cleared.add, []);
    assert.deepEqual(await run({ reviews: [heldReview()], labels: [HELD_BACK_LABEL] }), { add: [], remove: [] });
    assert.deepEqual(await run({ reviews: [cleanReview] }), { add: [], remove: [] });
});

test("syncHeldBackLabel: only the bot's reviews count, and nothing happens without a PR", async () => {
    assert.deepEqual(await run({ reviews: [{ ...heldReview(), user: { login: 'someone' } }] }), { add: [], remove: [] });
    assert.deepEqual(await run({ reviews: [heldReview()], pr: '' }), { add: [], remove: [] });
});

test('the workflow syncs the label in `status`, after the check, with the PR PAT, and never fails the job', () => {
    const workflow = yaml.load(readFileSync(join(ROOT, '.github', 'workflows', 'code_review_action.yml'), 'utf8'));
    const steps = workflow.jobs.status.steps;
    const i = steps.findIndex(s => s.name === 'Sync the held-back label');
    assert.ok(i > steps.findIndex(s => s.id === 'decide'), 'after the status step');
    assert.equal(steps[i]['continue-on-error'], true);
    assert.equal(steps[i].with['github-token'], '${{ secrets.OL_BOT_PR_PAT }}');
    assert.match(steps[i].with.script, /syncHeldBackLabel/);
});

test("the label's name matches the one the staff script removes", () => {
    assert.match(readFileSync(join(ROOT, 'scripts', 'show_held_back_findings.mjs'), 'utf8'), /require\(join\(SCRIPTS, 'held_back_label\.cjs'\)\)/);
    assert.equal(HELD_BACK_LABEL, 'Needs: Held-back Review');
});
