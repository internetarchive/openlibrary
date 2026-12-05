/**
 * Playground for the Imports developer portal at /developers/imports/playground.
 * Validates a Book Record Patch against the published import schema, entirely in
 * the browser — nothing is sent to the server. Progressive: the page is readable
 * with this bundle absent.
 */

const TYPE_CHECKS = {
    string: value => typeof value === 'string',
    number: value => typeof value === 'number',
    integer: value => typeof value === 'number' && Number.isInteger(value),
    boolean: value => typeof value === 'boolean',
    array: value => Array.isArray(value),
    object: value => value !== null && typeof value === 'object' && !Array.isArray(value)
};

/**
 * Check one parsed Patch against the compact import-schema spec.
 * Returns a list of {severity, message}; an empty list means it validates.
 */
export function validate(patch, spec) {
    const problems = [];
    if (patch === null || typeof patch !== 'object' || Array.isArray(patch)) {
        return [{ severity: 'error', message: 'A Patch must be a JSON object.' }];
    }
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

function render(resultEl, problems) {
    resultEl.textContent = '';
    if (!problems.length) {
        const ok = document.createElement('p');
        ok.className = 'imports-playground__ok';
        ok.textContent = 'Valid against the import schema.';
        resultEl.append(ok);
        return;
    }
    const heading = document.createElement('p');
    heading.className = 'imports-playground__fail';
    const errors = problems.filter(p => p.severity === 'error').length;
    heading.textContent = `${errors} problem${errors === 1 ? '' : 's'} found.`;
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
