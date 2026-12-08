// If you change how the code review bot behaves here, update docs/code-review-bot.md to match.
// Keeps HELD_BACK_LABEL on a PR while one of the bot's reviews still blocks on a held-back part, so
// maintainers can list those PRs with a label search.
'use strict';

const { botReviews, heldBackOpen } = require('./shared.cjs');

const HELD_BACK_LABEL = 'Needs: Held-back Review';

async function syncHeldBackLabel({ github, context, core, process }) {
    const { owner, repo } = context.repo;
    const issue_number = Number(process.env.PR);
    const reviews = await github.paginate(github.rest.pulls.listReviews, { owner, repo, pull_number: issue_number, per_page: 100 });
    if (heldBackOpen(botReviews(reviews))) {
        await github.rest.issues.addLabels({ owner, repo, issue_number, labels: [HELD_BACK_LABEL] });
        core.info(`"${HELD_BACK_LABEL}" is on.`);
        return;
    }
    try {
        await github.rest.issues.removeLabel({ owner, repo, issue_number, name: HELD_BACK_LABEL });
    } catch (e) {
        // Not on the PR.
        if (e.status !== 404) throw e;
    }
    core.info(`"${HELD_BACK_LABEL}" is off.`);
}

module.exports = { HELD_BACK_LABEL, syncHeldBackLabel };
