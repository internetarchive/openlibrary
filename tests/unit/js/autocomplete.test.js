// oxlint-disable-next-line no-restricted-imports -- Existing consumer tracked in #14831.
import $ from 'jquery';
import { RecentValueStore } from '../../../openlibrary/plugins/openlibrary/js/recent-values.js';
import {
    highlight,
    init,
    mapApiResultsToAutocompleteSuggestions,
    addChangedRowsToRecentValues,
    requirePickOnSubmit
} from '../../../openlibrary/plugins/openlibrary/js/autocomplete.js';

describe('highlight', () => {
    test('Highlights terms with strong tag', () => {
        [
            ['Jon Robson', 'Jon', '<strong>Jon</strong> Robson'],
            ['No match', 'abcde', 'No match']
        ].forEach(test => {
            const highlightedText = highlight(test[0], test[1]);
            expect(highlightedText).toStrictEqual(test[2]);
        });
    });
});

describe('mapApiResultsToAutocompleteSuggestions', () => {
    test('API results are converted to suggestions using label function', () => {
        const suggestions = mapApiResultsToAutocompleteSuggestions(
            [
                {
                    key: 1,
                    name: 'Test'
                }
            ],
            r => r.name
        );

        expect(suggestions).toStrictEqual([
            {
                key: 1,
                label: 'Test',
                value: 'Test'
            }
        ]);
    });

    test('Add new item field can be added', () => {
        const suggestions = mapApiResultsToAutocompleteSuggestions(
            [
                {
                    key: 1,
                    name: 'Test'
                }
            ],
            r => r.name,
            'Add new item'
        );

        expect(suggestions[1]).toStrictEqual({
            key: '__new__',
            label: 'Add new item',
            value: 'Add new item'
        });
    });
});

describe('recent values in autocompletes', () => {
    test('suggestions carry the recent flag only for recent values', () => {
        const suggestions = mapApiResultsToAutocompleteSuggestions(
            [
                { key: 'a', name: 'A', recent: true },
                { key: 'b', name: 'B' }
            ],
            r => r.name
        );
        expect(suggestions.map(s => s.recent)).toEqual([true, undefined]);
    });

    test('only rows the patron changed are added, a new record under __new__', () => {
        window.localStorage.clear();
        const container = document.createElement('div');
        container.innerHTML = ['/series/OL1L', '', '/series/OL3L']
            .map(
                (initial, i) => `
                <div class="mia__input" data-recent-initial="${initial}">
                    <input class="ac-input__visible" value="Name ${i}">
                    <input class="ac-input__value" type="hidden" value="${initial}">
                </div>`
            )
            .join('');
        const [, added, changed] = container.querySelectorAll('.ac-input__value');
        added.value = '__new__';
        changed.value = '/series/OL4L';

        const store = new RecentValueStore('series');
        addChangedRowsToRecentValues(container, store);
        addChangedRowsToRecentValues(container, store);

        expect(JSON.parse(window.localStorage.getItem('ol.recent.series'))).toEqual([
            { key: '/series/OL4L', name: 'Name 2' },
            { key: '__new__', name: 'Name 1' }
        ]);
    });

    describe('in a multi-input autocomplete', () => {
        let form;
        let ajax;

        beforeAll(() => init());

        beforeEach(() => {
            window.localStorage.clear();
            new RecentValueStore('series').addRecentValue({ key: '/series/OL1L', name: 'Discworld' });
            new RecentValueStore('series').addRecentValue({ key: '/series/OL2L', name: 'The Expanse' });
            form = document.createElement('form');
            form.innerHTML = `
                <div class="multi-input-autocomplete">
                    <div class="ac-input mia__input">
                        <input class="ac-input__visible" type="text" value="">
                        <input class="ac-input__value" type="hidden" value="">
                    </div>
                    <a class="mia__add">add</a>
                </div>`;
            form.addEventListener('submit', e => e.preventDefault());
            document.body.appendChild(form);
            ajax = vi.spyOn($, 'ajax').mockImplementation(() =>
                $.Deferred()
                    .resolve([
                        { key: '/series/OL2L', name: 'The Expanse' },
                        { key: '/series/OL9L', name: 'Expanse Extras' }
                    ])
                    .promise()
            );
            $(form.querySelector('.multi-input-autocomplete')).setup_multi_input_autocomplete(
                () => '',
                { endpoint: '/series/_autocomplete', addnew: true, recent_store: new RecentValueStore('series') },
                { minChars: 2, max: 11, formatItem: item => item.name }
            );
        });

        afterEach(() => {
            ajax.mockRestore();
            $('.ac_results').remove();
            form.remove();
        });

        /** Items of the input's open menu (jsdom has no layout, so `:visible` can't tell). */
        const menuTexts = () => {
            const $menu = $(form.querySelector('.ac-input__visible')).autocompleteHTML('widget');
            return $menu.css('display') === 'none'
                ? []
                : $menu
                      .find('li')
                      .map((i, li) => $(li).text().trim())
                      .get();
        };

        test('focusing the empty field lists the recent values under a heading, without searching', async () => {
            const input = form.querySelector('.ac-input__visible');
            input.focus();
            await vi.waitFor(() => expect(menuTexts()).toEqual(['Recently used', 'The Expanse', 'Discworld']));
            expect(ajax).not.toHaveBeenCalled();
        });

        test('a typed term shows only the search results, with no recent values or heading', async () => {
            const input = form.querySelector('.ac-input__visible');
            input.focus();
            await vi.waitFor(() => expect(menuTexts()).toContain('Recently used'));
            $(input).val('expan').autocompleteHTML('search', 'expan');
            await vi.waitFor(() => expect(menuTexts()).toEqual(['The Expanse', 'Expanse Extras', 'expan']));
            expect(ajax).toHaveBeenCalledTimes(1);
        });

        test('one typed character closes the recent values; clearing the field brings them back', async () => {
            const input = form.querySelector('.ac-input__visible');
            input.focus();
            await vi.waitFor(() => expect(menuTexts()).toContain('Recently used'));
            // jsdom can't hide the menu (jQuery UI only closes what is `:visible`), so check what it was given.
            const responses = [];
            $(input).on('autocompleteresponse', (event, ui) => responses.push(ui.content.length));
            $(input).val('e').autocompleteHTML('search', 'e');
            await vi.waitFor(() => expect(responses).toEqual([0]));
            $(input).val('').autocompleteHTML('search', '');
            await vi.waitFor(() => expect(menuTexts()).toEqual(['Recently used', 'The Expanse', 'Discworld']));
            expect(ajax).not.toHaveBeenCalled();
        });

        test('setting up looks nothing up, even with a __new__ value waiting', () => {
            new RecentValueStore('series').addRecentValue({ key: '__new__', name: 'Pending' });
            const fetchMock = vi.fn();
            vi.stubGlobal('fetch', fetchMock);
            try {
                const container = document.createElement('div');
                container.innerHTML = '<div class="ac-input mia__input"><input class="ac-input__visible"><input class="ac-input__value" type="hidden"></div>';
                form.appendChild(container);
                $(container).setup_multi_input_autocomplete(() => '', { endpoint: '/series/_autocomplete', recent_store: new RecentValueStore('series') }, {});
                expect(fetchMock).not.toHaveBeenCalled();
                expect(JSON.parse(window.localStorage.getItem('ol.recent.series'))[0].key).toBe('__new__');
            } finally {
                vi.unstubAllGlobals();
            }
        });

        test('saving records the picked value', () => {
            form.querySelector('.ac-input__visible').value = 'Dune';
            form.querySelector('.ac-input__value').value = '/series/OL5L';
            form.dispatchEvent(new Event('submit', { cancelable: true }));
            expect(new RecentValueStore('series').getRecentValues()[0]).toEqual({ key: '/series/OL5L', name: 'Dune' });
        });
    });
});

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
