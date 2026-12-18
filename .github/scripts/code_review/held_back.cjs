// If you change how the code review bot behaves here, update docs/code-review-bot.md to match.
// Keeps what the gate held back, encrypted so that only staff can read it
// (docs/code-review-held-back-findings.md). The `analyze` gate step calls writeHeldBack with the
// gate's `held` list. Only the encrypted file is written, and nothing in the workflow can decrypt it:
// it has the public key, from the base branch so a PR can't swap in its own, and staff keep the
// private key in olsystem.
//
// Hybrid post-quantum encryption, as in TLS and OpenSSH: a file key is derived from both an ML-KEM-768
// shared secret and an X25519 one, so reading a file needs breaking both. The text is encrypted with
// AES-256-GCM, so a file changed after it was written won't decrypt. That doesn't show who wrote it:
// anyone can encrypt with the public key. Node's crypto has all of it from Node 24.
//
// scripts/show_held_back_findings.mjs uses `open` to read the files. To make a new key pair:
//   node held_back.cjs keygen <private key file> <public key file>
'use strict';

const crypto = require('node:crypto');
const gate = require('./gate.cjs');

const PUBLIC_KEY_PATH = '.github/code_review_held_back_key.pem';
const OUT_DIR = 'held-back';
const OUT_FILE = 'held-back.json';
const FORMAT = 'ol-code-review-held-back-v1';

// The held-back items as Markdown, for the maintainer who decrypts them.
const renderHeldBack = ({ pr, headSha, held }) => {
    const parts = [`# Held back from the code review of PR #${pr}`, `On commit \`${headSha}\`.`];
    for (const item of held) {
        if (item.finding) {
            const f = item.finding;
            const where = f.path ? `\`${f.path}${f.line ? `:${f.line}` : ''}\`` : 'No file';
            parts.push(
                `## ${String(f.severity || 'note').toUpperCase()} · ${gate.dimensions[f.dimension] || f.dimension} — ${f.title}`,
                `${where}${f.scope ? ` · scope: ${f.scope}` : ''}`,
                String(f.body || '')
            );
            if (f.suggestion) {
                // Longer than any run of backticks in the suggestion, so it can't close the block early.
                const fence = '`'.repeat(Math.max(3, ...(f.suggestion.match(/`+/g) || []).map(run => run.length + 1)));
                parts.push(`Suggested change:\n\n${fence}\n${f.suggestion}\n${fence}`);
            }
        } else if (item.summary !== undefined) {
            parts.push('## Summary', String(item.summary));
        } else if (item.note !== undefined) {
            parts.push(`## Note on ${gate.dimensions[item.dimension] || item.dimension}`, String(item.note));
        } else if (item.ticket) {
            const { ticket_url, ...lists } = item.ticket;
            parts.push(`## Linked issue ${ticket_url}`);
            for (const [k, v] of Object.entries(lists)) if (Array.isArray(v) && v.length) parts.push(`${k}:\n\n${v.map(x => `- ${x}`).join('\n')}`);
        }
    }
    return `${parts.join('\n\n')}\n`;
};

const requireMlKem = () => {
    if (typeof crypto.encapsulate !== 'function') throw new Error(`Node ${process.versions.node} has no ML-KEM: use the latest Node 24 or newer`);
};

// A key file holds two PEM keys, ML-KEM-768 and X25519, in either order.
const readKeys = (pem, create) => {
    const keys = {};
    const blocks = String(pem).match(/-----BEGIN [A-Z ]+-----[\s\S]+?-----END [A-Z ]+-----/g) || [];
    for (const block of blocks) {
        const key = create(block);
        keys[key.asymmetricKeyType] = key;
    }
    if (blocks.length !== 2 || !keys['ml-kem-768'] || !keys.x25519) throw new Error('expected one ML-KEM-768 key and one X25519 key');
    return keys;
};

// The file key, from both shared secrets and bound to both ciphertexts through a hash of them (HKDF's
// info would be too short to hold them).
const fileKey = (mlkemSecret, x25519Secret, kem, epk) =>
    Buffer.from(
        crypto.hkdfSync(
            'sha256',
            Buffer.concat([mlkemSecret, x25519Secret]),
            crypto.createHash('sha256').update(kem).update(epk).digest(),
            Buffer.from(FORMAT),
            32
        )
    );

const generateKeys = () => {
    requireMlKem();
    const pairs = [crypto.generateKeyPairSync('ml-kem-768'), crypto.generateKeyPairSync('x25519')];
    return {
        publicPem: pairs.map(p => p.publicKey.export({ type: 'spki', format: 'pem' })).join(''),
        privatePem: pairs.map(p => p.privateKey.export({ type: 'pkcs8', format: 'pem' })).join('')
    };
};

// `text` encrypted for the holder of the private keys matching `publicPem`, as a JSON-ready object.
const seal = (text, publicPem) => {
    requireMlKem();
    const pub = readKeys(publicPem, crypto.createPublicKey);
    const { sharedKey, ciphertext: kem } = crypto.encapsulate(pub['ml-kem-768']);
    const eph = crypto.generateKeyPairSync('x25519');
    const epk = eph.publicKey.export({ type: 'spki', format: 'der' });
    const key = fileKey(sharedKey, crypto.diffieHellman({ privateKey: eph.privateKey, publicKey: pub.x25519 }), kem, epk);
    const iv = crypto.randomBytes(12);
    const cipher = crypto.createCipheriv('aes-256-gcm', key, iv);
    cipher.setAAD(Buffer.from(FORMAT));
    const data = Buffer.concat([cipher.update(text, 'utf8'), cipher.final()]);
    const b64 = b => Buffer.from(b).toString('base64');
    return { format: FORMAT, kem: b64(kem), epk: b64(epk), iv: b64(iv), tag: b64(cipher.getAuthTag()), data: b64(data) };
};

// The text in `sealed`; throws if the key doesn't match or the file was changed.
const open = (sealed, privatePem) => {
    requireMlKem();
    if (!sealed || sealed.format !== FORMAT) throw new Error('not a held-back file this version can read');
    const priv = readKeys(privatePem, crypto.createPrivateKey);
    const [kem, epk, iv, tag, data] = ['kem', 'epk', 'iv', 'tag', 'data'].map(k => Buffer.from(String(sealed[k]), 'base64'));
    const ephPublic = crypto.createPublicKey({ key: epk, format: 'der', type: 'spki' });
    const key = fileKey(crypto.decapsulate(priv['ml-kem-768'], kem), crypto.diffieHellman({ privateKey: priv.x25519, publicKey: ephPublic }), kem, epk);
    const decipher = crypto.createDecipheriv('aes-256-gcm', key, iv, { authTagLength: 16 });
    decipher.setAAD(Buffer.from(FORMAT));
    decipher.setAuthTag(tag);
    return Buffer.concat([decipher.update(data), decipher.final()]).toString('utf8');
};

// Whether `pem` is a private key file this code can read with.
const isPrivateKey = pem => {
    try {
        readKeys(pem, crypto.createPrivateKey);
        return true;
    } catch (e) {
        return false;
    }
};

// Writes held-back/held-back.json under `workspace`. Returns whether it did: not when nothing was
// held back or the repo has no public key.
const writeHeldBack = ({ fs, workspace, pr, headSha, held }) => {
    if (!held || !held.length) return false;
    let publicPem;
    try {
        publicPem = fs.readFileSync(`${workspace}/${PUBLIC_KEY_PATH}`, 'utf8');
    } catch (e) {
        return false;
    }
    const sealed = seal(renderHeldBack({ pr, headSha, held }), publicPem);
    fs.mkdirSync(`${workspace}/${OUT_DIR}`, { recursive: true });
    fs.writeFileSync(`${workspace}/${OUT_DIR}/${OUT_FILE}`, JSON.stringify(sealed));
    return true;
};

if (require.main === module) {
    const fs = require('node:fs');
    const [command, a, b] = process.argv.slice(2);
    try {
        if (command === 'keygen' && a && b) {
            const { publicPem, privatePem } = generateKeys();
            // 'wx': never overwrite an existing key.
            fs.writeFileSync(a, privatePem, { flag: 'wx', mode: 0o600 });
            fs.writeFileSync(b, publicPem, { flag: 'wx' });
        } else {
            process.stderr.write('Usage: node held_back.cjs keygen <private key file> <public key file>\n');
            process.exit(2);
        }
    } catch (e) {
        process.stderr.write(`${e.message}\n`);
        process.exit(1);
    }
}

module.exports = { PUBLIC_KEY_PATH, OUT_DIR, OUT_FILE, renderHeldBack, generateKeys, seal, open, isPrivateKey, writeHeldBack };
