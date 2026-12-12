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
const held = (state = 'CHANGES_REQUESTED', user = bot) => ({ user, state, body: 'x\n<!-- ol-pr-review-bot f=0 h=1 -->' });
const clean = { user: bot, state: 'APPROVED', body: '<!-- ol-pr-review-bot f=0 -->' };

const run = async (reviews, removeStatus = null) => {
    const calls = [];
    const github = {
        rest: {
            pulls: { listReviews: async () => ({ data: reviews }) },
            issues: {
                addLabels: async p => calls.push(['add', p.issue_number, p.labels]),
                removeLabel: async p => {
                    calls.push(['remove', p.issue_number, p.name]);
                    if (removeStatus) throw Object.assign(new Error('x'), { status: removeStatus });
                }
            }
        },
        paginate: async (method, params) => (await method(params)).data
    };
    await syncHeldBackLabel({ github, context: { repo: { owner: 'o', repo: 'r' } }, core: { info: () => {} }, process: { env: { PR: '7' } } });
    return calls;
};

test("syncHeldBackLabel: on while one of the bot's reviews blocks on a held-back part, off otherwise", async () => {
    assert.deepEqual(await run([clean, held()]), [['add', 7, [HELD_BACK_LABEL]]]);
    assert.deepEqual(await run([held('DISMISSED'), clean]), [['remove', 7, HELD_BACK_LABEL]]);
    assert.deepEqual(await run([held('CHANGES_REQUESTED', { login: 'someone' })]), [['remove', 7, HELD_BACK_LABEL]]);
    // A label that isn't there is fine; any other error is not.
    assert.deepEqual(await run([clean], 404), [['remove', 7, HELD_BACK_LABEL]]);
    await assert.rejects(run([clean], 500));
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
