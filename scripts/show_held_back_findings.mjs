#!/usr/bin/env node
/**
 * Shows staff what the code review bot held back on a PR, and clears it once checked.
 * See docs/code-review-held-back-findings.md.
 *
 * Run it with no arguments for how to use it. Needs gh, logged in. HELD_BACK_KEY is the private key file (default
 * ~/.config/openlibrary/held-back-key.pem).
 */
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { homedir, tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const SCRIPTS = join(dirname(fileURLToPath(import.meta.url)), '..', '.github', 'scripts', 'code_review');
// The bot's own code, so this reads the files and reviews exactly as the bot writes them.
const { isPrivateKey, open } = require(join(SCRIPTS, 'held_back.cjs'));
const { botReviews, heldBackBlocking } = require(join(SCRIPTS, 'shared.cjs'));
const { HELD_BACK_LABEL } = require(join(SCRIPTS, 'held_back_label.cjs'));

const REPO = 'internetarchive/openlibrary';
const KEY = process.env.HELD_BACK_KEY || join(homedir(), '.config', 'openlibrary', 'held-back-key.pem');
const ME = 'scripts/show_held_back_findings.mjs';
const USAGE = `Usage:
  ${ME} --get-key                      Save the staff key from olsystem.
  ${ME} <PR number>                    Show what the bot held back.
  ${ME} <PR number> --dismiss "<why>"  Clear it, so it stops blocking.`;
// Anyone can encrypt with the public key, and a fork PR's `pull_request` run of an edited workflow can
// upload an artifact of the same name, so only a run of the bot's workflow on the events it runs for,
// which always use the base branch's copy, is trusted.
const BOT_WORKFLOW = '.github/workflows/code_review_action.yml';
const BOT_EVENTS = new Set(['pull_request_target', 'issue_comment', 'workflow_dispatch']);
// Control characters other than tab and newline, so model text can't send terminal escape sequences.
// oxlint-disable-next-line no-control-regex -- matching control characters is the point
const CONTROL = /[\u0000-\u0008\u000B-\u001F\u007F-\u009F]/g;

class Exit extends Error {
    constructor(message, code = 1) {
        super(message);
        this.code = code;
    }
}

const gh = (args, options = {}) => execFileSync('gh', args, { stdio: ['ignore', 'pipe', 'pipe'], maxBuffer: 64 * 1024 * 1024, ...options });
// Every item of a paginated list endpoint. `pick` gets the list out of a page that is an object.
const ghList = (path, pick = page => page) => JSON.parse(gh(['api', '--paginate', '--slurp', path], { encoding: 'utf8' })).flatMap(pick);
const ghError = e => String(e.stderr || e.message).trim();
const canGh = args => {
    try {
        gh(args);
        return true;
    } catch (e) {
        return false;
    }
};

function getKey() {
    if (existsSync(KEY)) throw new Exit(`You already have a key at ${KEY}. Move it away first to fetch it again.`);
    let key;
    try {
        key = gh(['api', 'repos/internetarchive/olsystem/contents/etc/code_review_held_back_key.pem', '-H', 'Accept: application/vnd.github.raw'], {
            encoding: 'utf8'
        });
    } catch (e) {
        if (!canGh(['auth', 'status'])) {
            throw new Exit(
                `gh isn't logged in to GitHub. Run \`gh auth login\` and try again, or copy etc/code_review_held_back_key.pem from olsystem to ${KEY} yourself and make it readable only by you (chmod 600).`
            );
        }
        throw new Exit(
            `Couldn't get etc/code_review_held_back_key.pem from internetarchive/olsystem (${ghError(e)}). If your GitHub account can't read olsystem, ask an Open Library maintainer for access.`
        );
    }
    if (!isPrivateKey(key)) throw new Exit("olsystem/etc/code_review_held_back_key.pem isn't the key this script expects.");
    mkdirSync(dirname(KEY), { recursive: true });
    // 'wx': never overwrite a key, even one that appeared since the check above.
    writeFileSync(KEY, key, { flag: 'wx', mode: 0o600 });
    console.log(`Saved the key to ${KEY} (readable only by you).`);
}

function show(pr) {
    if (!existsSync(KEY)) {
        throw new Exit(
            process.env.HELD_BACK_KEY
                ? `Can't read the key at ${KEY}, which HELD_BACK_KEY points to.`
                : `You don't have the key for held-back findings yet. Get it from olsystem with:\n\n    ${ME} --get-key`
        );
    }
    const privateKey = readFileSync(KEY, 'utf8');
    // One artifact per review run that held something back, newest first.
    const artifacts = ghList(`repos/${REPO}/actions/artifacts?name=code-review-held-back-${pr}&per_page=100`, page => page.artifacts)
        // An artifact with no workflow run can't be the bot's.
        .filter(a => !a.expired && a.workflow_run)
        .sort((a, b) => b.created_at.localeCompare(a.created_at));
    if (!artifacts.length) {
        console.log(`Nothing held back is stored for PR #${pr}. Files are kept for 90 days.`);
        return;
    }
    for (const a of artifacts) {
        console.log(`=== Review run of ${a.created_at}: https://github.com/${REPO}/actions/runs/${a.workflow_run.id}`);
        // Decrypted to the terminal only, so the plain text never touches the disk.
        process.stdout.write(readArtifact(a, pr, privateKey));
        console.log();
    }
    console.log(`Once you've checked it: ${ME} ${pr} --dismiss "<why it's fine>"`);
}

// The text of one artifact, or why it isn't shown.
function readArtifact(a, pr, privateKey) {
    const runId = String(a.workflow_run.id);
    const dir = mkdtempSync(join(tmpdir(), 'held-back-'));
    try {
        let sealed;
        try {
            const run = JSON.parse(gh(['api', `repos/${REPO}/actions/runs/${runId}`], { encoding: 'utf8' }));
            if (run.path !== BOT_WORKFLOW || !BOT_EVENTS.has(run.event)) return "(Not shown: the bot's review workflow didn't make this one.)\n";
            gh(['run', 'download', runId, '-R', REPO, '-n', a.name, '-D', dir]);
            sealed = JSON.parse(readFileSync(join(dir, 'held-back.json'), 'utf8'));
        } catch (e) {
            return `(Couldn't download this one: ${ghError(e).replace(CONTROL, '')})\n`;
        }
        let text;
        try {
            text = open(sealed, privateKey);
        } catch (e) {
            return "(Can't decrypt this one. It may have been encrypted with an earlier key.)\n";
        }
        if (!text.startsWith(`# Held back from the code review of PR #${pr}\n`)) return "(Not shown: it's about a different PR.)\n";
        return text.replace(CONTROL, '');
    } finally {
        rmSync(dir, { recursive: true, force: true });
    }
}

// Dismisses the bot's reviews that still block on a held-back part, then asks the bot to refresh the
// code-review check. A dismissed one also stops later held-back parts on this PR from blocking (see
// heldBackCleared in shared.cjs). Needs permission to dismiss reviews, which maintainers have.
function dismiss(pr, reason) {
    const blocking = botReviews(ghList(`repos/${REPO}/pulls/${pr}/reviews?per_page=100`)).filter(r => r.state !== 'DISMISSED' && heldBackBlocking(r.body));
    if (!blocking.length) {
        console.log(`Nothing to clear: none of the bot's reviews on PR #${pr} still blocks on a held-back part.`);
        return;
    }
    let dismissed = 0;
    for (const r of blocking) {
        const sha = String(r.commit_id).slice(0, 7);
        if (r.state === 'COMMENTED') {
            console.log(`Can't dismiss the review of ${sha}: GitHub only dismisses reviews that approve or request changes. ${r.html_url}`);
            continue;
        }
        gh([
            'api',
            '-X',
            'PUT',
            `repos/${REPO}/pulls/${pr}/reviews/${r.id}/dismissals`,
            '-f',
            `message=Checked the held-back part: ${reason}`,
            '-f',
            'event=DISMISS'
        ]);
        console.log(`Dismissed the review of ${sha} that held something back: ${r.html_url}`);
        dismissed++;
    }
    if (dismissed) {
        // The bot also removes it when it refreshes the check; this is only sooner.
        if (dismissed === blocking.length) canGh(['api', '-X', 'DELETE', `repos/${REPO}/issues/${pr}/labels/${encodeURIComponent(HELD_BACK_LABEL)}`]);
        gh(['api', `repos/${REPO}/issues/${pr}/comments`, '-f', 'body=@openlibrary-bot review']);
        console.log('Asked the bot to refresh the code-review check. It should update within a few minutes.');
    }
}

const usage = () => new Exit(USAGE, 2);

function main(args) {
    if (args[0] === '--get-key' && args.length === 1) return getKey();
    if (!/^[1-9]\d*$/.test(args[0] || '')) throw usage();
    if (args.length === 1) return show(args[0]);
    if (args.length === 3 && args[1] === '--dismiss' && args[2].trim()) return dismiss(args[0], args[2]);
    throw usage();
}

try {
    main(process.argv.slice(2));
} catch (e) {
    if (e instanceof Exit) {
        console.error(e.message);
        process.exit(e.code);
    }
    if (e.code === 'ENOENT' && e.path === 'gh') {
        console.error('gh is not installed: https://cli.github.com');
        process.exit(1);
    }
    throw e;
}
