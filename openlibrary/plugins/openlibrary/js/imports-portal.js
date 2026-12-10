/**
 * Playgrounds embedded in the Imports developer portal at /developers/imports.
 * Each Patch type seeds one with an example and a validation `mode`, and checks
 * an edited Patch entirely in the browser — nothing is sent to the server.
 * Progressive: the page is readable with this bundle absent.
 *
 * Modes, so the page never claims validation it can't honestly do:
 *   schema     — enforce the import schema's required fields and field types.
 *   edit       — the Edit IR has no record schema; check the envelope instead.
 *   delete     — the delete envelope: op plus a keys array of record keys.
 *   create-raw — the create-raw envelope: op, entity and a record object.
 *   create-relational — one new work with new linked authors and editions.
 *   json       — a type whose submission schema isn't settled; check well-formed
 *                JSON only, and say so.
 */

const TYPE_CHECKS = {
    string: value => typeof value === 'string',
    number: value => typeof value === 'number',
    integer: value => typeof value === 'number' && Number.isInteger(value),
    boolean: value => typeof value === 'boolean',
    array: value => Array.isArray(value),
    object: value => value !== null && typeof value === 'object' && !Array.isArray(value)
};

const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);

/** A non-negative integer revision, as a number or a digit string (mirrors `_parse_based_on`). */
const isVersion = value => {
    if (typeof value === 'boolean') return false;
    if (typeof value === 'number') return Number.isInteger(value) && value >= 0;
    return typeof value === 'string' && /^\d+$/.test(value);
};

/** Enforce the compact import-schema spec: required fields and coarse types. */
function validateSchema(patch, spec) {
    const problems = [];
    for (const name of spec.required || []) {
        const value = patch[name];
        const missing = value === undefined || value === null || value === '' || (Array.isArray(value) && value.length === 0);
        if (missing) {
            problems.push({ severity: 'error', message: `Missing required field: ${name}` });
        }
    }
    const allowed = spec.fields || {};
    for (const [name, value] of Object.entries(patch)) {
        if (!(name in allowed)) {
            if (spec.additionalProperties === false) {
                problems.push({ severity: 'error', message: `Unknown field: ${name}` });
            }
            continue;
        }
        const coarse = allowed[name];
        const check = TYPE_CHECKS[coarse];
        if (check && !check(value)) {
            problems.push({ severity: 'error', message: `Field ${name} should be ${coarse}.` });
        }
    }
    return problems;
}

/** Check the Edit IR envelope: a target key, based_on, and at least one verb. */
function validateEdit(patch, spec) {
    const problems = [];
    const targets = spec.targets || [];
    const verbs = spec.verbs || [];
    const named = targets.filter(name => name in patch);
    if (named.length === 0) {
        problems.push({ severity: 'error', message: `Name the record to edit with one of: ${targets.join(', ')}.` });
    } else if (named.length > 1) {
        problems.push({ severity: 'error', message: `Name only one record (${named.join(', ')} were all given).` });
    } else if (typeof patch[named[0]] !== 'string') {
        problems.push({ severity: 'error', message: `${named[0]} must be a record key, e.g. "/works/OL123W".` });
    }
    const usedVerbs = verbs.filter(verb => verb in patch);
    if (usedVerbs.length === 0) {
        problems.push({ severity: 'error', message: `Include at least one verb: ${verbs.join(', ')}.` });
    }
    for (const verb of usedVerbs) {
        if (!isObject(patch[verb])) {
            problems.push({ severity: 'error', message: `${verb} must be an object mapping fields to values.` });
        }
    }
    // based_on is required only for set/unset, which need a base revision to detect
    // a lost update; add/remove-only edits need none. It may be a number or a digit
    // string. Mirrors validate_edit_submission in edit_submissions.py.
    const needsBase = usedVerbs.includes('set') || usedVerbs.includes('unset');
    const hasBase = 'based_on' in patch && patch.based_on !== null;
    if (hasBase && !isVersion(patch.based_on)) {
        problems.push({ severity: 'error', message: 'based_on must be a non-negative integer revision.' });
    } else if (!hasBase && needsBase) {
        problems.push({ severity: 'error', message: 'based_on is required for set/unset — the revision your edit is based on.' });
    }
    const known = new Set([...targets, ...verbs, 'based_on', 'comment']);
    for (const name of Object.keys(patch)) {
        if (!known.has(name)) {
            problems.push({ severity: 'error', message: `Unknown key: ${name}` });
        }
    }
    return problems;
}

/**
 * Check one parsed Patch against its type's spec.
 * Returns a list of {severity, message}; an empty list means it validates.
 */
const DELETE_PREFIXES = ['/works/', '/books/', '/authors/'];

/** Check a delete envelope: {op: "delete", keys: ["/works/...W", "/books/...M"]}. */
function validateDelete(patch) {
    const problems = [];
    if (patch.op !== 'delete') {
        problems.push({ severity: 'error', message: 'A delete Patch needs "op": "delete".' });
    }
    const keys = patch.keys;
    if (!Array.isArray(keys) || keys.length === 0) {
        problems.push({ severity: 'error', message: 'A delete Patch needs a non-empty "keys" array of record keys.' });
    } else {
        for (const key of keys) {
            if (typeof key !== 'string' || !DELETE_PREFIXES.some(p => key.startsWith(p))) {
                problems.push({ severity: 'error', message: `${JSON.stringify(key)}: a delete key must be a /works/, /books/ or /authors/ key.` });
            }
        }
    }
    for (const name of Object.keys(patch)) {
        if (name !== 'op' && name !== 'keys') problems.push({ severity: 'error', message: `Unknown key: ${name}` });
    }
    return problems;
}

/** Check a create-raw envelope: {op: "create-raw", entity: "work|edition|author", record: {...}}. */
function validateCreateRaw(patch) {
    const problems = [];
    const entities = ['work', 'edition', 'author'];
    if (patch.op !== 'create-raw') {
        problems.push({ severity: 'error', message: 'A create-raw Patch needs "op": "create-raw".' });
    }
    if (!entities.includes(patch.entity)) {
        problems.push({ severity: 'error', message: `create-raw.entity must be one of: ${entities.join(', ')}.` });
    }
    if (!isObject(patch.record)) {
        problems.push({ severity: 'error', message: 'create-raw.record must be the new record object.' });
    }
    for (const name of Object.keys(patch)) {
        if (name !== 'op' && name !== 'entity' && name !== 'record') problems.push({ severity: 'error', message: `Unknown key: ${name}` });
    }
    return problems;
}

/**
 * Check a create-relational envelope: one new Work with new linked Authors and
 * Editions. {op: "create-relational", work: {...}, authors: [...], editions: [...]}.
 * Authors attach to the work and editions reference it, so editions carry no
 * authors or works field and the work carries no authors field.
 */
function validateCreateRelational(patch) {
    const problems = [];
    if (patch.op !== 'create-relational') {
        problems.push({ severity: 'error', message: 'A create-relational Patch needs "op": "create-relational".' });
    }
    if (!isObject(patch.work)) {
        problems.push({ severity: 'error', message: 'create-relational.work must be the new work object.' });
    } else {
        if (!patch.work.title) problems.push({ severity: 'error', message: 'work.title is required.' });
        if ('authors' in patch.work) problems.push({ severity: 'error', message: 'Put new authors in the top-level "authors" array, not on the work.' });
    }
    const authors = patch.authors;
    if (authors !== undefined) {
        if (!Array.isArray(authors) || authors.length === 0) {
            problems.push({ severity: 'error', message: '"authors" must be a non-empty array of new author objects.' });
        } else {
            for (const author of authors) {
                if (!isObject(author) || !author.name) problems.push({ severity: 'error', message: 'Each author needs a "name".' });
            }
        }
    }
    const editions = patch.editions;
    if (editions !== undefined) {
        if (!Array.isArray(editions) || editions.length === 0) {
            problems.push({ severity: 'error', message: '"editions" must be a non-empty array of new edition objects.' });
        } else {
            for (const edition of editions) {
                if (!isObject(edition) || !edition.title) problems.push({ severity: 'error', message: 'Each edition needs a "title".' });
                else if ('works' in edition) problems.push({ severity: 'error', message: 'Editions link to the new work automatically — omit "works".' });
                else if ('authors' in edition)
                    problems.push({ severity: 'error', message: 'Authorship is on the work, not the edition — omit edition "authors".' });
            }
        }
    }
    if (authors === undefined && editions === undefined) {
        problems.push({ severity: 'error', message: 'Create at least one linked "authors" or "editions"; for a standalone work use op=create-raw.' });
    }
    const known = new Set(['op', 'work', 'authors', 'editions']);
    for (const name of Object.keys(patch)) {
        if (!known.has(name)) problems.push({ severity: 'error', message: `Unknown key: ${name}` });
    }
    return problems;
}

/** Check a merge envelope: {merge: {type, master, duplicates: [...]}}. */
function validateMerge(patch) {
    const problems = [];
    const m = patch.merge;
    if (!isObject(m)) {
        return [{ severity: 'error', message: 'A merge Patch needs a "merge" object.' }];
    }
    const types = ['author', 'work', 'edition', 'subject'];
    if (!types.includes(m.type)) {
        problems.push({ severity: 'error', message: `merge.type must be one of: ${types.join(', ')}.` });
    }
    if (typeof m.master !== 'string') {
        problems.push({ severity: 'error', message: 'merge.master must be the surviving record key.' });
    }
    if (!Array.isArray(m.duplicates) || m.duplicates.length === 0) {
        problems.push({ severity: 'error', message: 'merge.duplicates must be a non-empty array of record keys.' });
    }
    for (const name of Object.keys(patch)) {
        if (name !== 'merge') problems.push({ severity: 'error', message: `Unknown key: ${name}` });
    }
    return problems;
}

/** Check a move envelope: editions→to_work, or works→to_author. */
function validateMove(patch) {
    const problems = [];
    const mv = patch.move;
    if (!isObject(mv)) {
        return [{ severity: 'error', message: 'A move Patch needs a "move" object.' }];
    }
    if (Array.isArray(mv.editions)) {
        if (typeof mv.to_work !== 'string') {
            problems.push({ severity: 'error', message: 'Moving editions needs to_work (a work key).' });
        }
    } else if (Array.isArray(mv.works)) {
        if (typeof mv.to_author !== 'string') {
            problems.push({ severity: 'error', message: 'Moving works needs to_author (an author key).' });
        }
    } else {
        problems.push({ severity: 'error', message: 'Name editions (with to_work) or works (with to_author) to move.' });
    }
    const known = new Set(['editions', 'works', 'to_work', 'to_author']);
    for (const name of Object.keys(mv)) {
        if (!known.has(name)) problems.push({ severity: 'error', message: `Unknown move field: ${name}` });
    }
    for (const name of Object.keys(patch)) {
        if (name !== 'move') problems.push({ severity: 'error', message: `Unknown key: ${name}` });
    }
    return problems;
}

const VALIDATORS = {
    edit: validateEdit,
    delete: validateDelete,
    'create-raw': validateCreateRaw,
    'create-relational': validateCreateRelational,
    merge: validateMerge,
    move: validateMove,
    schema: validateSchema
};

/**
 * Check one parsed Patch against its type's spec. Returns {severity, message}[];
 * no errors means it validates. A ``preview`` spec is a proposed contract, so a
 * clean result says it may still change.
 */
export function validate(patch, spec) {
    if (patch === null || typeof patch !== 'object' || Array.isArray(patch)) {
        return [{ severity: 'error', message: 'A Patch must be a JSON object.' }];
    }
    if (spec.mode === 'json') {
        return [{ severity: 'note', message: 'Well-formed JSON. A validator for this type ships with the capability.' }];
    }
    const validator = VALIDATORS[spec.mode] || validateSchema;
    const problems = validator(patch, spec);
    if (!problems.some(p => p.severity === 'error') && spec.preview) {
        problems.push({
            severity: 'note',
            message: `Valid against the proposed ${spec.title || 'contract'} — this contract is not yet ratified and may change.`
        });
    }
    return problems;
}

function render(resultEl, problems) {
    resultEl.textContent = '';
    const errors = problems.filter(p => p.severity === 'error');
    const notes = problems.filter(p => p.severity !== 'error');
    if (!errors.length) {
        const ok = document.createElement('p');
        ok.className = 'imports-playground__ok';
        ok.textContent = notes.length ? notes[0].message : 'Valid.';
        resultEl.append(ok);
        return;
    }
    const heading = document.createElement('p');
    heading.className = 'imports-playground__fail';
    heading.textContent = `${errors.length} problem${errors.length === 1 ? '' : 's'} found.`;
    resultEl.append(heading);
    const list = document.createElement('ul');
    list.className = 'imports-playground__problems';
    for (const problem of problems) {
        const item = document.createElement('li');
        item.className = `imports-playground__problem imports-playground__problem--${problem.severity}`;
        item.textContent = problem.message;
        list.append(item);
    }
    resultEl.append(list);
}

export function initImportsPlayground(root) {
    const input = root.querySelector('.imports-playground__input');
    const resultEl = root.querySelector('.imports-playground__result');
    const validateBtn = root.querySelector('[data-imports-validate]');
    const resetBtn = root.querySelector('[data-imports-reset]');
    if (!root.dataset.importsSpec || !input || !resultEl || !validateBtn) return;

    let spec;
    try {
        spec = JSON.parse(root.dataset.importsSpec);
    } catch {
        return;
    }
    const example = JSON.stringify(spec.example || {}, null, 2);
    if (!input.value) input.value = example;

    validateBtn.addEventListener('click', () => {
        let patch;
        try {
            patch = JSON.parse(input.value);
        } catch (err) {
            render(resultEl, [{ severity: 'error', message: `Invalid JSON: ${err.message}` }]);
            return;
        }
        render(resultEl, validate(patch, spec));
    });

    if (resetBtn) {
        resetBtn.addEventListener('click', () => {
            input.value = example;
            resultEl.textContent = '';
        });
    }
}

/**
 * The status callout under the page title: the native <summary> toggle opens it;
 * once open, a click anywhere in the callout (outside the summary, whose own
 * click already toggles) collapses it again.
 */
export function initImportsCallout(callout) {
    callout.addEventListener('click', event => {
        const link = event.target.closest('a');
        if (link) {
            // A same-page `#section` link navigates within the page; leave it native.
            // An external link inside the <summary> would otherwise toggle the callout
            // as a side effect, so suppress the native toggle and follow it ourselves.
            const href = link.getAttribute('href') || '';
            if (!href.startsWith('#')) {
                event.preventDefault();
                window.open(link.href, link.target || '_self', 'noopener');
            }
            return;
        }
        if (callout.open && !event.target.closest('summary')) {
            callout.open = false;
        }
    });
}
