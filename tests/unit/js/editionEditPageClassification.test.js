import { initClassificationValidation } from '../../../openlibrary/plugins/openlibrary/js/edit.js';
import { readClassification } from './html-test-data.js';

beforeEach(() => {
    vi.stubGlobal('$', undefined);
    vi.stubGlobal('jQuery', undefined);
    document.body.innerHTML = `<form>${readClassification}</form>`;
    initClassificationValidation();
});

afterEach(() => {
    vi.unstubAllGlobals();
});

test.each([
    ['', '', 'Please select a classification.', 'select-classification'],
    ['', 'Test', 'Please select a classification.', 'select-classification'],
    ['lc_classifications', '', 'You need to give a value to Library of Congress.', 'classification-value'],
    ['---', '', 'Please select a classification.', 'select-classification'],
    ['---', 'Test', 'Please select a classification.', 'select-classification']
])('validates selection %j and value %j in order', (name, value, message, focusId) => {
    document.getElementById('select-classification').value = name;
    document.getElementById('classification-value').value = value;
    document.querySelector('.repeat-add').click();

    const error = document.getElementById('classification-errors');
    expect(error.hidden).toBe(false);
    expect(error.textContent).toBe(message);
    expect(document.activeElement.id).toBe(focusId);
    expect(document.querySelectorAll('#classifications-display .repeat-item')).toHaveLength(1);
});

test('adds a classification with Enter and submits its key alongside its value', () => {
    const form = document.querySelector('form');
    const name = document.getElementById('select-classification');
    const value = document.getElementById('classification-value');
    name.value = 'lc_classifications';
    value.value = '  QA123 <Example>  ';
    const enter = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true });
    value.dispatchEvent(enter);

    expect(enter.defaultPrevented).toBe(true);
    expect(name.value).toBe('');
    expect(value.value).toBe('');
    expect(document.getElementById('classification-errors').hidden).toBe(true);

    const row = document.getElementById('classifications--1');
    expect(row.querySelector('strong').textContent).toBe('Library of Congress Classification');
    expect(row.querySelector('[data-repeat-text="value"]').textContent).toBe('QA123 <Example>');
    const fields = new FormData(form);
    expect(fields.get('edition--classifications--0--value')).toBe('530.1/1');
    expect(fields.get('edition--classifications--1--name')).toBe('lc_classifications');
    expect(fields.get('edition--classifications--1--value')).toBe('QA123 <Example>');

    row.querySelector('.repeat-remove').click();
    expect(new FormData(form).has('edition--classifications--1--value')).toBe(false);
});
