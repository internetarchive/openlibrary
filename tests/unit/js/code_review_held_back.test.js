// Tests for keeping the held-back part of a review encrypted for staff (held_back.cjs): the hybrid
// ML-KEM-768 + X25519 encryption, the command staff run to make keys and read files, the analyze gate
// step that writes the file, and the workflow step that uploads it.
import { test } from 'vitest';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import yaml from 'js-yaml';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..');
const SCRIPTS = join(ROOT, '.github', 'scripts', 'code_review');
const HELD_BACK = join(SCRIPTS, 'held_back.cjs');
const load = createRequire(import.meta.url);
const hb = load(HELD_BACK);
const analyzeGate = load(join(SCRIPTS, 'analyze_gate.cjs'));

const { publicPem, privatePem } = hb.generateKeys();
const securityFinding = { dimension: 'security', severity: 'high', confidence: 8, title: 'authz gap', body: 'missing owner check', path: 'a.py', line: 3 };
const tempDir = () => mkdtempSync(join(tmpdir(), 'cr-held-back-'));

test('generateKeys: one ML-KEM-768 and one X25519 key in each file', () => {
    assert.equal((publicPem.match(/-----BEGIN PUBLIC KEY-----/g) || []).length, 2);
    assert.ok(hb.isPrivateKey(privatePem));
    assert.ok(!hb.isPrivateKey(publicPem));
});

test('seal: only the matching private key opens it, and the file holds none of the text', () => {
    const text = 'missing owner check ünïcode\n';
    const sealed = hb.seal(text, publicPem);
    assert.equal(hb.open(sealed, privatePem), text);
    assert.ok(!JSON.stringify(sealed).includes('owner'));
    assert.throws(() => hb.open(sealed, hb.generateKeys().privatePem));
    assert.notEqual(hb.seal(text, publicPem).data, sealed.data, 'new keys every time');
});

test('open: refuses a changed file and one in another format', () => {
    const sealed = hb.seal('missing owner check', publicPem);
    const data = Buffer.from(sealed.data, 'base64');
    data[0] ^= 1;
    assert.throws(() => hb.open({ ...sealed, data: data.toString('base64') }, privatePem));
    for (const field of ['kem', 'epk', 'iv', 'tag']) {
        const bytes = Buffer.from(sealed[field], 'base64');
        bytes[bytes.length - 1] ^= 1;
        assert.throws(() => hb.open({ ...sealed, [field]: bytes.toString('base64') }, privatePem), undefined, field);
    }
    assert.throws(() => hb.open({ ...sealed, tag: Buffer.from(sealed.tag, 'base64').subarray(0, 4).toString('base64') }, privatePem), undefined, 'a short tag');
    assert.throws(() => hb.open({ ...sealed, format: 'something-else' }, privatePem), /this version/);
});

test('seal and open: refuse a key file without exactly one key of each kind', () => {
    const [mlkem] = publicPem.match(/-----BEGIN PUBLIC KEY-----[\s\S]+?-----END PUBLIC KEY-----/g);
    assert.throws(() => hb.seal('x', mlkem), /one ML-KEM-768 key and one X25519 key/);
    assert.throws(() => hb.seal('x', ''), /one ML-KEM-768 key and one X25519 key/);
    assert.throws(() => hb.seal('x', publicPem + hb.generateKeys().publicPem), /one ML-KEM-768 key and one X25519 key/, 'two of each');
    assert.throws(() => hb.open(hb.seal('x', publicPem), privatePem + privatePem), /one ML-KEM-768 key and one X25519 key/, 'two of each');
});

test('keygen: writes a key pair that works, the private key readable only by you, and never overwrites', () => {
    const dir = tempDir();
    try {
        const [priv, pub] = [join(dir, 'private.pem'), join(dir, 'public.pem')];
        execFileSync(process.execPath, [HELD_BACK, 'keygen', priv, pub]);
        assert.equal(statSync(priv).mode & 0o777, 0o600);
        assert.throws(() => execFileSync(process.execPath, [HELD_BACK, 'keygen', priv, join(dir, 'other.pem')], { stdio: 'pipe' }));
        assert.equal(hb.open(hb.seal('missing owner check', readFileSync(pub, 'utf8')), readFileSync(priv, 'utf8')), 'missing owner check');
    } finally {
        rmSync(dir, { recursive: true, force: true });
    }
});

test('renderHeldBack: each kind of held-back item, under the PR and commit', () => {
    const text = hb.renderHeldBack({
        pr: '7',
        headSha: 'a'.repeat(40),
        held: [
            { finding: { ...securityFinding, scope: 'existing', suggestion: 'check(owner)' } },
            { summary: 'Guards against SQL injection.' },
            { note: 'Tokens look fine.', dimension: 'correctness' },
            { ticket: { ticket_url: 'https://github.com/o/r/issues/1', not_compliant_requirements: ['secret rotation'] } }
        ]
    });
    assert.match(text, /^# Held back from the code review of PR #7\n\nOn commit `a{40}`\./);
    assert.match(text, /## HIGH · Security — authz gap\n\n`a\.py:3` · scope: existing\n\nmissing owner check\n\nSuggested change:\n\n```\ncheck\(owner\)\n```/);
    assert.match(text, /## Summary\n\nGuards against SQL injection\./);
    assert.match(text, /## Note on Correctness\n\nTokens look fine\./);
    assert.match(text, /## Linked issue https:\/\/github\.com\/o\/r\/issues\/1\n\nnot_compliant_requirements:\n\n- secret rotation/);
});

// The analyze gate step in a workspace laid out as the base checkout is.
const runGate = async ({ withKey, review, key = publicPem, env: extraEnv = {} }) => {
    const dir = tempDir();
    try {
        if (withKey) {
            mkdirSync(join(dir, '.github'));
            writeFileSync(join(dir, hb.PUBLIC_KEY_PATH), key);
        }
        writeFileSync(join(dir, 'review.json'), JSON.stringify(review));
        const outputs = {};
        const warnings = [];
        const core = { setOutput: (k, v) => (outputs[k] = v), info: () => {}, warning: w => warnings.push(w) };
        const env = { GITHUB_WORKSPACE: dir, PR: '7', HEAD_SHA: 'a'.repeat(40), ...extraEnv };
        await analyzeGate.gateAnalysis({ core, require: load, process: { env } });
        const file = join(dir, hb.OUT_DIR, hb.OUT_FILE);
        return {
            outputs,
            warnings,
            sealed: existsSync(file) ? JSON.parse(readFileSync(file, 'utf8')) : null,
            uploaded: readFileSync(join(dir, 'review.json'), 'utf8')
        };
    } finally {
        rmSync(dir, { recursive: true, force: true });
    }
};
const reviewWith = findings => ({
    summary: 'Looks fine.',
    dimensions: {
        correctness: { status: 'none', note: 'ok' },
        security: { status: findings.length ? 'findings' : 'none', note: 'ok' },
        accessibility: { status: 'none', note: 'ok' },
        test_coverage: { status: 'none', note: 'ok' },
        styleguide: { status: 'none', note: 'ok' }
    },
    findings
});

test('analyze gate: keeps a held-back finding encrypted, and only encrypted', async () => {
    const { outputs, sealed, uploaded } = await runGate({ withKey: true, review: reviewWith([securityFinding]) });
    assert.equal(outputs.held_back, 'true');
    assert.equal(outputs.held_back_kept, 'true');
    assert.match(hb.open(sealed, privatePem), /## HIGH · Security — authz gap[\s\S]*missing owner check/);
    assert.ok(!uploaded.includes('owner'), 'review.json still leaves it out');
});

test('analyze gate: keeps every kind of held-back text, not what replaced it in the review', async () => {
    const review = {
        ...reviewWith([]),
        summary: 'Guards against SQL injection.',
        dimensions: { ...reviewWith([]).dimensions, correctness: { status: 'none', note: 'XSS risk here' } },
        ticket_compliance: [
            {
                ticket_url: 'https://github.com/o/r/issues/1',
                fully_compliant_requirements: ['Adds a list page'],
                not_compliant_requirements: ['CSRF token check']
            }
        ]
    };
    const { outputs, sealed, uploaded } = await runGate({ withKey: true, review });
    assert.equal(outputs.held_back_kept, 'true');
    const text = hb.open(sealed, privatePem);
    assert.match(text, /## Summary\n\nGuards against SQL injection\./);
    assert.match(text, /## Note on Correctness\n\nXSS risk here/);
    assert.match(text, /## Linked issue https:\/\/github\.com\/o\/r\/issues\/1\n\nnot_compliant_requirements:\n\n- CSRF token check/);
    assert.doesNotMatch(text, /Adds a list page/, 'what was published is not repeated');
    for (const s of ['SQL injection', 'XSS', 'CSRF']) assert.ok(!uploaded.includes(s), s);
});

test('analyze gate: keeps a held-back finding even in a dimension .pr_agent.toml turned off', async () => {
    const finding = { ...securityFinding, dimension: 'correctness', title: 'SQL injection in the query' };
    const base = reviewWith([]);
    const review = { ...base, dimensions: { ...base.dimensions, correctness: { status: 'findings', note: 'ok' } }, findings: [finding] };
    const { outputs, sealed } = await runGate({ withKey: true, review, env: { OFF_DIMENSIONS: '["correctness"]' } });
    assert.equal(outputs.held_back, 'true');
    assert.match(hb.open(sealed, privatePem), /SQL injection in the query/);
});

test('renderHeldBack: a suggestion containing a code fence stays inside its block', () => {
    const text = hb.renderHeldBack({ pr: '7', headSha: 'a'.repeat(40), held: [{ finding: { ...securityFinding, suggestion: 'a\n```\nb' } }] });
    assert.match(text, /Suggested change:\n\n````\na\n```\nb\n````/);
});

test('analyze gate: when encrypting fails, says so in fixed words and still writes the review', async () => {
    const { outputs, warnings, sealed, uploaded } = await runGate({ withKey: true, key: 'not a key', review: reviewWith([securityFinding]) });
    assert.deepEqual(warnings, ['Could not encrypt the held-back part of the review.']);
    assert.equal(outputs.held_back, 'true');
    assert.equal(outputs.held_back_kept, 'false');
    assert.equal(sealed, null);
    assert.ok(JSON.parse(uploaded).findings, 'the review is still there for post');
});

test('analyze gate: keeps nothing when nothing is held back or the repo has no public key', async () => {
    const clean = await runGate({ withKey: true, review: reviewWith([]) });
    assert.equal(clean.outputs.held_back_kept, 'false');
    assert.equal(clean.sealed, null);
    const noKey = await runGate({ withKey: false, review: reviewWith([securityFinding]) });
    assert.equal(noKey.outputs.held_back, 'true');
    assert.equal(noKey.outputs.held_back_kept, 'false');
    assert.equal(noKey.sealed, null);
});

test('the workflow uploads only the encrypted file, when it was written, for 90 days', () => {
    const workflow = yaml.load(readFileSync(join(ROOT, '.github', 'workflows', 'code_review_action.yml'), 'utf8'));
    const steps = workflow.jobs.analyze.steps;
    const i = steps.findIndex(s => s.name === 'Upload the encrypted held-back part');
    assert.ok(i > steps.findIndex(s => s.id === 'analyze-gate'));
    const step = steps[i];
    assert.equal(step.if, "steps['analyze-gate'].outputs.held_back_kept == 'true'");
    assert.equal(step['continue-on-error'], true, 'a failed upload never stops the review');
    assert.match(step.uses, /^actions\/upload-artifact@[0-9a-f]{40}$/);
    assert.equal(step.with.name, 'code-review-held-back-${{ steps.range.outputs.pr }}');
    assert.equal(step.with.path, `${hb.OUT_DIR}/${hb.OUT_FILE}`);
    assert.equal(step.with['retention-days'], 90);
    assert.equal(workflow.jobs.post.steps.find(s => s.id === 'post').env.HELD_BACK_KEPT, '${{ needs.analyze.outputs.held_back_kept }}');
});

// scripts/show_held_back_findings.mjs against a fake `gh`, which logs its arguments and answers from
// files named in its environment.
const SCRIPT = join(ROOT, 'scripts', 'show_held_back_findings.mjs');
const FAKE_GH = `#!/usr/bin/env node
const fs = require('node:fs');
const path = require('node:path');
const args = process.argv.slice(2);
const env = process.env;
fs.appendFileSync(env.GH_LOG, JSON.stringify(args) + '\\n');
const joined = args.join(' ');
const read = f => fs.readFileSync(f, 'utf8');
const fail = message => {
    process.stderr.write(message + '\\n');
    process.exit(1);
};
if (joined.includes('olsystem/contents')) {
    if (!env.FAKE_KEY) fail('gh: Not Found (HTTP 404)');
    process.stdout.write(read(env.FAKE_KEY));
} else if (joined === 'auth status') {
    if (env.GH_LOGGED_OUT) process.exit(1);
} else if (/^api repos\\/[^ ]+\\/actions\\/runs\\/\\d+$/.test(joined)) {
    const runs = env.FAKE_RUN_INFO ? JSON.parse(read(env.FAKE_RUN_INFO)) : {};
    process.stdout.write(JSON.stringify(runs[args[1].split('/').pop()] || { path: '.github/workflows/code_review_action.yml', event: 'pull_request_target' }));
} else if (joined.includes('/reviews?per_page')) {
    process.stdout.write(JSON.stringify([JSON.parse(read(env.FAKE_REVIEWS))]));
} else if (joined.includes('/actions/artifacts?name=')) {
    process.stdout.write(JSON.stringify([{ artifacts: env.FAKE_ARTIFACTS ? JSON.parse(read(env.FAKE_ARTIFACTS)) : [] }]));
} else if (args[0] === 'run' && args[1] === 'download') {
    const src = path.join(env.FAKE_RUNS, args[2] + '.json');
    if (!fs.existsSync(src)) fail('no artifact matches any of the names or patterns provided');
    fs.copyFileSync(src, path.join(args[args.indexOf('-D') + 1], 'held-back.json'));
}
`;
// Runs the script with `setup(dir)` adding environment variables, and without the caller's HELD_BACK_KEY,
// so the default path under the fake HOME is used unless setup sets one.
const runScript = (args, setup = () => ({})) => {
    const dir = tempDir();
    try {
        mkdirSync(join(dir, 'bin'));
        writeFileSync(join(dir, 'bin', 'gh'), FAKE_GH, { mode: 0o755 });
        writeFileSync(join(dir, 'gh.log'), '');
        const extra = setup(dir);
        const env = { ...process.env, PATH: `${join(dir, 'bin')}:${process.env.PATH}`, HOME: join(dir, 'home'), GH_LOG: join(dir, 'gh.log'), ...extra };
        if (!('HELD_BACK_KEY' in extra)) delete env.HELD_BACK_KEY;
        let out = '',
            err = '',
            code = 0;
        try {
            out = execFileSync(process.execPath, [SCRIPT, ...args], { env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
        } catch (e) {
            ({ stdout: out, stderr: err, status: code } = e);
        }
        const keyFile = join(dir, 'home', '.config', 'openlibrary', 'held-back-key.pem');
        return {
            out,
            err,
            code,
            calls: readFileSync(join(dir, 'gh.log'), 'utf8').trim().split('\n').filter(Boolean).map(JSON.parse),
            key: existsSync(keyFile) ? { text: readFileSync(keyFile, 'utf8'), mode: statSync(keyFile).mode & 0o777 } : null
        };
    } finally {
        rmSync(dir, { recursive: true, force: true });
    }
};
// Writes `files` into `dir` and returns their paths, for setup functions.
const fixtures = (dir, files) =>
    Object.fromEntries(
        Object.entries(files).map(([k, v]) => {
            writeFileSync(join(dir, k), v);
            return [k, join(dir, k)];
        })
    );

test('script: usage on anything else, and how to get the key when it is missing', () => {
    for (const args of [[], ['abc'], ['007'], ['1', '--dismiss'], ['1', '--dismiss', ' '], ['--get-key', 'x']]) {
        const res = runScript(args);
        assert.equal(res.code, 2, args.join(' '));
        assert.match(res.err, /^Usage:\n {2}scripts\/show_held_back_findings\.mjs --get-key/);
    }
    const missing = runScript(['14858']);
    assert.equal(missing.code, 1);
    assert.equal(
        missing.err,
        "You don't have the key for held-back findings yet. Get it from olsystem with:\n\n    scripts/show_held_back_findings.mjs --get-key\n"
    );
    assert.match(
        runScript(['14858'], () => ({ HELD_BACK_KEY: '/nowhere/key.pem' })).err,
        /Can't read the key at \/nowhere\/key\.pem, which HELD_BACK_KEY points to\./
    );
});

test('script --get-key: saves the key from olsystem readable only by you, and never overwrites it', () => {
    const got = runScript(['--get-key'], dir => ({ FAKE_KEY: fixtures(dir, { 'key.pem': privatePem })['key.pem'] }));
    assert.equal(got.code, 0, got.err);
    assert.deepEqual(got.key, { text: privatePem, mode: 0o600 });
    assert.match(got.out, /Saved the key to \S+held-back-key\.pem \(readable only by you\)\./);
    const already = runScript(['--get-key'], dir => {
        mkdirSync(join(dir, 'home', '.config', 'openlibrary'), { recursive: true });
        writeFileSync(join(dir, 'home', '.config', 'openlibrary', 'held-back-key.pem'), 'mine');
        return { FAKE_KEY: fixtures(dir, { 'key.pem': privatePem })['key.pem'] };
    });
    assert.match(already.err, /You already have a key at .*\. Move it away first/);
    assert.equal(already.key.text, 'mine');
    const wrong = runScript(['--get-key'], dir => ({ FAKE_KEY: fixtures(dir, { 'key.pem': 'not a key' })['key.pem'] }));
    assert.match(wrong.err, /isn't the key this script expects/);
    assert.equal(wrong.key, null);
    const noAccess = runScript(['--get-key']);
    assert.equal(
        noAccess.err,
        "Couldn't get etc/code_review_held_back_key.pem from internetarchive/olsystem (gh: Not Found (HTTP 404)). If your GitHub account can't read olsystem, ask an Open Library maintainer for access.\n"
    );
    assert.equal(noAccess.key, null);
    const loggedOut = runScript(['--get-key'], () => ({ GH_LOGGED_OUT: '1' }));
    assert.match(
        loggedOut.err,
        /gh isn't logged in to GitHub\. Run `gh auth login` and try again, or copy etc\/code_review_held_back_key\.pem from olsystem to \S+held-back-key\.pem yourself/
    );
    assert.equal(loggedOut.key, null);
});

test('script: shows only genuine files about this PR, newest first, says why it skips the rest, and how to clear them', () => {
    const header = pr => `# Held back from the code review of PR #${pr}\n\n`;
    const res = runScript(['7'], dir => {
        mkdirSync(join(dir, 'runs'));
        const run = (id, text, key = publicPem) => writeFileSync(join(dir, 'runs', `${id}.json`), JSON.stringify(hb.seal(text, key)));
        run(101, `${header(7)}missing \u001B]8;;https://example.com\u0007owner\u001B]8;;\u0007 check\r\n`);
        run(102, `${header(7)}other key`, hb.generateKeys().publicPem);
        run(104, `${header(7)}forged by a fork`);
        run(105, `${header(8)}another PR`);
        const artifact = (id, day, expired = false) => ({
            name: 'code-review-held-back-7',
            created_at: `2026-12-0${day}T00:00:00Z`,
            expired,
            workflow_run: { id }
        });
        return {
            HELD_BACK_KEY: fixtures(dir, { 'key.pem': privatePem })['key.pem'],
            FAKE_RUNS: join(dir, 'runs'),
            FAKE_RUN_INFO: fixtures(dir, {
                'runs.json': JSON.stringify({
                    104: { path: '.github/workflows/code_review_action.yml', event: 'pull_request' },
                    105: { path: '.github/workflows/code_review_action.yml', event: 'issue_comment' }
                })
            })['runs.json'],
            FAKE_ARTIFACTS: fixtures(dir, {
                'artifacts.json': JSON.stringify([
                    artifact(101, 1),
                    artifact(102, 2),
                    artifact(103, 3, true),
                    artifact(104, 4),
                    artifact(105, 5),
                    artifact(106, 6)
                ])
            })['artifacts.json']
        };
    });
    assert.equal(res.code, 0, res.err);
    const run = (id, day) => `=== Review run of 2026-12-0${day}T00:00:00Z: https://github.com/internetarchive/openlibrary/actions/runs/${id}`;
    assert.equal(
        res.out,
        [
            run(106, 6),
            "(Couldn't download this one: no artifact matches any of the names or patterns provided)",
            '',
            run(105, 5),
            "(Not shown: it's about a different PR.)",
            '',
            run(104, 4),
            "(Not shown: the bot's review workflow didn't make this one.)",
            '',
            run(102, 2),
            "(Can't decrypt this one. It may have been encrypted with an earlier key.)",
            '',
            run(101, 1),
            '# Held back from the code review of PR #7',
            '',
            'missing ]8;;https://example.comowner]8;; check',
            '',
            'Once you\'ve checked it: scripts/show_held_back_findings.mjs 7 --dismiss "<why it\'s fine>"',
            ''
        ].join('\n')
    );
    const downloaded = res.calls.filter(c => c[0] === 'run').map(c => c[2]);
    assert.deepEqual(downloaded, ['106', '105', '102', '101'], 'neither an expired artifact nor one from another workflow run is downloaded');
    assert.match(
        runScript(['7'], dir => ({ HELD_BACK_KEY: fixtures(dir, { 'key.pem': privatePem })['key.pem'] })).out,
        /Nothing held back is stored for PR #7\./
    );
});

test('script --dismiss: dismisses only the bot reviews that still block on a held-back part, then refreshes the check', () => {
    const bot = { login: 'openlibrary-bot' };
    const held = 'x\n<!-- ol-pr-review-bot f=0 h=1 -->';
    const reviews = [
        { id: 1, user: bot, state: 'CHANGES_REQUESTED', commit_id: 'a'.repeat(40), html_url: 'u1', body: held },
        { id: 2, user: bot, state: 'DISMISSED', commit_id: 'b'.repeat(40), html_url: 'u2', body: held },
        {
            id: 3,
            user: bot,
            state: 'COMMENTED',
            commit_id: 'c'.repeat(40),
            html_url: 'u3',
            body: `${held}\n<!-- ol-pr-review-bot superseded reviewed=${'c'.repeat(40)} -->`
        },
        { id: 4, user: { login: 'someone' }, state: 'CHANGES_REQUESTED', commit_id: 'd'.repeat(40), html_url: 'u4', body: held },
        { id: 5, user: bot, state: 'COMMENTED', commit_id: 'e'.repeat(40), html_url: 'u5', body: held },
        { id: 6, user: bot, state: 'CHANGES_REQUESTED', commit_id: 'f'.repeat(40), html_url: 'u6', body: 'x\n<!-- ol-pr-review-bot f=1 -->' }
    ];
    const res = runScript(['7', '--dismiss', 'a test fixture'], dir => ({ FAKE_REVIEWS: fixtures(dir, { 'r.json': JSON.stringify(reviews) })['r.json'] }));
    assert.equal(res.code, 0, res.err);
    assert.deepEqual(
        res.calls.filter(c => c.includes('PUT')),
        [
            [
                'api',
                '-X',
                'PUT',
                'repos/internetarchive/openlibrary/pulls/7/reviews/1/dismissals',
                '-f',
                'message=Checked the held-back part: a test fixture',
                '-f',
                'event=DISMISS'
            ]
        ]
    );
    assert.deepEqual(res.calls.at(-1), ['api', 'repos/internetarchive/openlibrary/issues/7/comments', '-f', 'body=@openlibrary-bot review']);
    assert.equal(
        res.out,
        [
            'Dismissed the review of aaaaaaa that held something back: u1',
            "Can't dismiss the review of eeeeeee: GitHub only dismisses reviews that approve or request changes. u5",
            'Asked the bot to refresh the code-review check. It should update within a few minutes.',
            ''
        ].join('\n')
    );
    assert.ok(!res.calls.some(c => c.includes('DELETE')), 'one review still blocks, so the label stays');
    const all = runScript(['7', '--dismiss', 'fine'], dir => ({ FAKE_REVIEWS: fixtures(dir, { 'r.json': JSON.stringify([reviews[0]]) })['r.json'] }));
    assert.deepEqual(
        all.calls.filter(c => c.includes('DELETE')),
        [['api', '-X', 'DELETE', 'repos/internetarchive/openlibrary/issues/7/labels/Needs%3A%20Held-back%20Review']]
    );
    assert.deepEqual(all.calls.at(-1), ['api', 'repos/internetarchive/openlibrary/issues/7/comments', '-f', 'body=@openlibrary-bot review']);
    const none = runScript(['7', '--dismiss', 'fine'], dir => ({
        FAKE_REVIEWS: fixtures(dir, { 'r.json': JSON.stringify([reviews[1], reviews[5]]) })['r.json']
    }));
    assert.match(none.out, /Nothing to clear: none of the bot's reviews on PR #7 still blocks on a held-back part\./);
    assert.ok(!none.calls.some(c => c.includes('PUT') || c[1].endsWith('/comments')), 'nothing dismissed, so no refresh');
});
