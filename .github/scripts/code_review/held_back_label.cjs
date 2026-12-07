// If you change how the code review bot behaves here, update docs/code-review-bot.md to match.
// Keeps HELD_BACK_LABEL on a PR while one of the bot's reviews still blocks on a held-back part, so
// maintainers can list those PRs with a label search. It says no more than the review's own note.
'use strict';

const { botReviews, heldBackOpen } = require('./shared.cjs');

// Also in scripts/show_held_back_findings.mjs, which removes it after a dismissal.
const HELD_BACK_LABEL = 'Needs: Held-back Review';

async function syncHeldBackLabel({ github, context, core, process }) {
    const { owner, repo } = context.repo;
    const pr = Number(process.env.PR);
    if (!Number.isInteger(pr) || pr <= 0) {
        core.info('No PR to label.');
        return;
    }
    const reviews = await github.paginate(github.rest.pulls.listReviews, { owner, repo, pull_number: pr, per_page: 100 });
    const held = heldBackOpen(botReviews(reviews));
    const { data: issue } = await github.rest.issues.get({ owner, repo, issue_number: pr });
    const has = (issue.labels || []).some(l => (typeof l === 'string' ? l : l && l.name) === HELD_BACK_LABEL);
    if (held && !has) {
        await github.rest.issues.addLabels({ owner, repo, issue_number: pr, labels: [HELD_BACK_LABEL] });
        core.info(`Added "${HELD_BACK_LABEL}".`);
    } else if (!held && has) {
        await github.rest.issues.removeLabel({ owner, repo, issue_number: pr, name: HELD_BACK_LABEL });
        core.info(`Removed "${HELD_BACK_LABEL}".`);
    } else {
        core.info(`"${HELD_BACK_LABEL}" is already ${held ? 'on' : 'off'}.`);
    }
}

module.exports = { HELD_BACK_LABEL, syncHeldBackLabel };
