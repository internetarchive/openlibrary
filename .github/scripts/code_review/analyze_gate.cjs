// If you change how the code review bot behaves here, update docs/code-review-bot.md to match.
// The `analyze` job's "Gate the analysis before upload" step: runs gate.cjs on the model's
// review.json, replaces the file with what may be uploaded, and sets the outputs `status` reads.
'use strict';

const gate = require('./gate.cjs');
const { writeHeldBack } = require('./held_back.cjs');
const { diffAnchors, threadKind, isSuggestionThread } = require('./shared.cjs');

const BOT_LOGIN = 'openlibrary-bot';
// How many lines apart a finding and an open thread can be and still be about the same code.
const NEARBY_LINES = 3;

// Whether a finding repeats one of the bot's open, current threads: same file, and lines within
// NEARBY_LINES of each other. The model is told not to report an open thread again, but it can word
// the same problem differently, so this is checked here. An outdated thread is left out:
// the code under it changed, so a finding there may be new. A finding with no line repeats only a
// thread on the whole file.
const repeatsOpenThread = (f, threads) =>
    threads.some(t => {
        if (!t || t.isResolved || t.isOutdated || t.path !== f.path || isSuggestionThread(t, BOT_LOGIN)) return false;
        const c = t.comments && t.comments.nodes && t.comments.nodes[0];
        if (!c || !c.author || c.author.login !== BOT_LOGIN) return false;
        // oxlint-disable-next-line eqeqeq -- loose on purpose: null or undefined
        if (f.line == null || t.line == null) return f.line == null && t.line == null;
        const fEnd = Number(f.line),
            fStart = Number(f.start_line || f.line);
        const tEnd = Number(t.line),
            tStart = Number(t.startLine || t.line);
        return fStart <= tEnd + NEARBY_LINES && tStart <= fEnd + NEARBY_LINES;
    });

// The PR's review threads, read live.
async function liveThreads({ github, context, prNumber }) {
    let nodes = [],
        cursor = null;
    for (;;) {
        const page = await github.graphql(
            `query($owner:String!,$repo:String!,$pr:Int!,$cursor:String){
         repository(owner:$owner,name:$repo){
           pullRequest(number:$pr){
             reviewThreads(first:100, after:$cursor){
               nodes { id isResolved isOutdated path line startLine comments(first:1){ nodes { author { login } body } } }
               pageInfo { hasNextPage endCursor }
             }
           }
         }
       }`,
            { owner: context.repo.owner, repo: context.repo.repo, pr: prNumber, cursor }
        );
        const rt = page.repository.pullRequest.reviewThreads;
        nodes = nodes.concat(rt.nodes);
        if (!rt.pageInfo.hasNextPage) return nodes;
        cursor = rt.pageInfo.endCursor;
    }
}

async function gateAnalysis({ github, context, core, require, process }) {
    const fs = require('node:fs');
    const file = `${process.env.GITHUB_WORKSPACE}/review.json`;
    let review = null;
    try {
        review = JSON.parse(fs.readFileSync(file, 'utf8'));
    } catch (e) {
        review = null;
    }
    // Upload the gate's allowlisted copy, never the model's file. Same log line either way:
    // the run log is public, and a difference would say which.
    // The diff the model read. A security finding is published only on lines it adds.
    let diff = '';
    try {
        diff = fs.readFileSync(`${process.env.GITHUB_WORKSPACE}/review.diff`, 'utf8');
    } catch (e) {
        diff = '';
    }
    const res = gate.check(review, diff);
    // Drop findings in dimensions .pr_agent.toml turned off. After the gate, so a security
    // concern filed under one of them still withholds the review.
    if (res.publish) {
        for (const d of JSON.parse(process.env.OFF_DIMENSIONS || '[]')) {
            res.clean.findings = res.clean.findings.filter(f => f.dimension !== d);
            res.clean.dimensions[d] = { status: 'none', note: 'Not reviewed (turned off in .pr_agent.toml).' };
        }
        // Read live rather than from prior-threads.json, which the model could have rewritten. If the
        // threads can't be read, nothing is dropped.
        const prNumber = Number(process.env.PR);
        if (github && context && prNumber && res.clean.findings.length) {
            try {
                const threads = await liveThreads({ github, context, prNumber });
                const before = res.clean.findings.length;
                res.clean.findings = res.clean.findings.filter(f => !repeatsOpenThread(f, threads));
                // `post` runs the gate again, which rejects a dimension marked as having findings with none left.
                for (const [k, d] of Object.entries(res.clean.dimensions)) {
                    if (d.status !== 'findings' || res.clean.findings.some(f => f.dimension === k)) continue;
                    res.clean.dimensions[k] =
                        k === 'security' ? { status: 'none' } : { status: 'none', note: 'Nothing new: open review threads already cover it.' };
                }
                if (res.clean.findings.length < before)
                    core.info(`Dropped ${before - res.clean.findings.length} finding(s) that repeat an open review thread.`);
            } catch (e) {
                core.warning(`Could not read the review threads (${e.message}); not checking for repeated findings.`);
            }
        }
    }
    fs.writeFileSync(file, JSON.stringify(res.publish ? res.clean : { withheld: true }));
    // Encrypted for staff, for the next step to upload. A failure loses only that copy, never the review.
    let kept = false;
    if (res.publish && res.heldBack) {
        try {
            kept = writeHeldBack({ fs, workspace: process.env.GITHUB_WORKSPACE, pr: process.env.PR, headSha: process.env.HEAD_SHA, held: res.held });
        } catch (e) {
            core.warning('Could not encrypt the held-back part of the review.');
        }
    }
    // Blocking findings in the published review: not low severity, and with a thread to go on (see
    // threadKind), counted the way `post` sorts them. A finding about no file the PR changes is
    // posted as a note that doesn't block, so it can't block with no thread to clear it (#14471).
    // With inline comments turned off, every finding is in the summary and blocks, as before.
    // Held-back findings are not counted, so the count reveals nothing about them.
    let prDiff = diff;
    try {
        prDiff = fs.readFileSync(`${process.env.GITHUB_WORKSPACE}/pr.diff`, 'utf8');
    } catch (e) {
        prDiff = diff;
    }
    const anchors = diffAnchors(prDiff);
    const inlineKeyIssues = process.env.INLINE_KEY_ISSUES !== 'false';
    const blocks = f => f.severity !== 'low' && (!inlineKeyIssues || threadKind(f, anchors) !== null);
    const pubCount = res.publish ? res.clean.findings.filter(blocks).length : 0;
    core.setOutput('public_findings_count', String(pubCount));
    // About what was not published, `status` gets only these bits: whether the whole review was
    // withheld (it was malformed), whether part of it was held back, and whether what was not
    // published blocks.
    core.setOutput('withheld', res.publish ? 'false' : 'true');
    core.setOutput('held_back', res.publish && res.heldBack ? 'true' : 'false');
    core.setOutput('held_back_kept', kept ? 'true' : 'false');
    core.setOutput('withheld_blocking', res.blocking ? 'true' : 'false');
    core.info('Gate evaluated; artifact prepared.');
}

// The `analyze` job's "Check the review's format" step, run right after the model and before the
// gate: says whether the gate would withhold review.json in full, so the model gets one try to fix it.
async function checkFormat({ core, require, process }) {
    const fs = require('node:fs');
    let review = null;
    try {
        review = JSON.parse(fs.readFileSync(`${process.env.GITHUB_WORKSPACE}/review.json`, 'utf8'));
    } catch (e) {
        review = null;
    }
    core.setOutput('malformed', gate.check(review, '').publish ? 'false' : 'true');
}

module.exports = { gateAnalysis, checkFormat };
