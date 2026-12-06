/**
 * Playgrounds embedded in the Imports developer portal at /developers/imports.
 * Each Patch type seeds one with an example and a validation `mode`, and checks
 * an edited Patch entirely in the browser — nothing is sent to the server.
 * Progressive: the page is readable with this bundle absent.
 *
 * Modes, so the page never claims validation it can't honestly do:
 *   schema — enforce the import schema's required fields and field types.
 *   edit   — the Edit IR has no record schema; check the envelope instead.
 *   json   — a type whose submission schema isn't settled; check well-formed
 *            JSON only, and say so.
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
        if (check && value !== null && !check(value)) {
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
    if (!Number.isInteger(patch.based_on)) {
        problems.push({ severity: 'error', message: 'based_on must be the integer revision your edit is based on.' });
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
export function validate(patch, spec) {
    if (patch === null || typeof patch !== 'object' || Array.isArray(patch)) {
        return [{ severity: 'error', message: 'A Patch must be a JSON object.' }];
    }
    if (spec.mode === 'edit') {
        return validateEdit(patch, spec);
    }
    if (spec.mode === 'json') {
        // No settled submission schema yet: well-formed JSON is the whole check.
        return [{ severity: 'note', message: 'Well-formed JSON. Full schema validation for this type ships with the capability.' }];
    }
    return validateSchema(patch, spec);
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

/**
 * Light language tabs for a Patch type's examples. Shows one panel at a time;
 * progressive — without this bundle every panel is visible (CSS reveals them).
 */
export function initImportsTabs(root) {
    const tabs = [...root.querySelectorAll('[data-imports-tab]')];
    const panels = [...root.querySelectorAll('[data-imports-panel]')];
    if (!tabs.length || !panels.length) return;
    // JS is present, so collapse to the active panel (CSS shows all without JS).
    root.classList.add('imports-tabs--js');

    function select(id) {
        for (const tab of tabs) {
            const on = tab.dataset.importsTab === id;
            tab.classList.toggle('is-active', on);
            tab.setAttribute('aria-selected', on ? 'true' : 'false');
        }
        for (const panel of panels) {
            panel.classList.toggle('is-hidden', panel.dataset.importsPanel !== id);
        }
    }

    for (const tab of tabs) {
        tab.addEventListener('click', () => select(tab.dataset.importsTab));
    }
    select(tabs[0].dataset.importsTab);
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
