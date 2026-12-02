import { requirePickOnSubmit } from '../../../openlibrary/plugins/openlibrary/js/autocomplete.js';

const MESSAGE = 'Please choose one from the suggestions';

/**
 * Render a form with one author-autocomplete row, as templates/books/author-autocomplete.html does.
 * @param {{name?: string, key?: string}} row - the row's values
 * @returns {string} the row's HTML
 */
function renderAuthorRow({ name = '', key = '' }) {
    return `
        <div class="input ac-input mia__input">
            <input class="ac-input__visible" name="authors--0" type="text" value="${name}">
            <input class="ac-input__value" name="work--authors--0--author--key" type="hidden" value="${key}">
        </div>`;
}

/**
 * Render a form with one series-autocomplete row, as templates/books/series-autocomplete.html does.
 * @param {{name?: string, key?: string, position?: string}} row - the row's values
 * @returns {string} the row's HTML
 */
function renderSeriesRow({ name = '', key = '', position = '' }) {
    return `
        <div class="input ac-input mia__input">
            <label><input class="ac-input__visible" name="series--0" type="text" value="${name}"></label>
            <input class="ac-input__value" name="work--series--0--series--key" type="hidden" value="${key}">
            <label class="mias__position"><input name="work--series--0--position" type="text" value="${position}"></label>
        </div>`;
}

/**
 * Put the row in a form and set up requirePickOnSubmit on its container.
 * @param {string} rowHtml - HTML of the .ac-input row
 * @returns {{form: HTMLFormElement, nameInput: HTMLInputElement}}
 */
function setUpForm(rowHtml) {
    document.body.innerHTML = `
        <form id="addWork">
            <div class="multi-input-autocomplete">${rowHtml}</div>
            <button type="submit" name="_save">Save</button>
        </form>`;
    const container = document.querySelector('.multi-input-autocomplete');
    requirePickOnSubmit(container, MESSAGE);
    return { form: document.getElementById('addWork'), nameInput: container.querySelector('.ac-input__visible') };
}

/**
 * Dispatch a cancelable submit event on the form.
 * @param {HTMLFormElement} form - the form to submit
 * @returns {Event} the dispatched event
 */
function submit(form) {
    const event = new Event('submit', { bubbles: true, cancelable: true });
    form.dispatchEvent(event);
    return event;
}

describe('requirePickOnSubmit', () => {
    describe.each([
        ['author', renderAuthorRow],
        ['series', renderSeriesRow]
    ])('%s rows', (_field, renderRow) => {
        test('blocks saving a typed name with nothing picked', () => {
            const { form, nameInput } = setUpForm(renderRow({ name: 'Unpicked' }));
            expect(submit(form).defaultPrevented).toBe(true);
            expect(nameInput.validationMessage).toBe(MESSAGE);
        });

        test('allows saving a picked row', () => {
            const { form, nameInput } = setUpForm(renderRow({ name: 'Picked', key: '/x/OL1X' }));
            expect(submit(form).defaultPrevented).toBe(false);
            expect(nameInput.validationMessage).toBe('');
        });

        test('allows saving a "Create a new record" row', () => {
            const { form } = setUpForm(renderRow({ name: 'Brand new', key: '__new__' }));
            expect(submit(form).defaultPrevented).toBe(false);
        });

        test('allows saving an empty row', () => {
            const { form } = setUpForm(renderRow({}));
            expect(submit(form).defaultPrevented).toBe(false);
        });

        test('typing in the row clears the message', () => {
            const { form, nameInput } = setUpForm(renderRow({ name: 'Unpicked' }));
            submit(form);
            nameInput.dispatchEvent(new Event('input', { bubbles: true }));
            expect(nameInput.validationMessage).toBe('');
        });

        test('moving on from the row clears the message', () => {
            const { form, nameInput } = setUpForm(renderRow({ name: 'Unpicked' }));
            submit(form);
            nameInput.dispatchEvent(new FocusEvent('focusout', { bubbles: true }));
            expect(nameInput.validationMessage).toBe('');
        });
    });

    test('blocks saving a series position with no series picked', () => {
        const { form } = setUpForm(renderSeriesRow({ position: '3' }));
        expect(submit(form).defaultPrevented).toBe(true);
    });

    test('switches to the hidden tab holding the row before showing the message', async () => {
        const { form, nameInput } = setUpForm(renderAuthorRow({ name: 'Unpicked' }));
        // Stand-in for <ol-tabs>, which only shows its selected panel
        const tabs = document.createElement('ol-tabs');
        const otherPanel = document.createElement('div');
        otherPanel.id = 'edition';
        const panel = document.createElement('div');
        panel.id = 'about';
        form.before(tabs);
        tabs.append(otherPanel, panel);
        panel.append(form);
        tabs.selected = 'edition';
        let finishUpdate;
        tabs.updateComplete = new Promise(resolve => (finishUpdate = resolve));

        expect(submit(form).defaultPrevented).toBe(true);
        expect(tabs.selected).toBe('about');
        // The message waits for the panel to be shown
        expect(nameInput.validationMessage).toBe('');
        finishUpdate();
        await tabs.updateComplete;
        await Promise.resolve();
        expect(nameInput.validationMessage).toBe(MESSAGE);
    });
});
