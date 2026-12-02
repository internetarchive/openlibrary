import $ from 'jquery';
import { RecentValueStore } from '../../../openlibrary/plugins/openlibrary/js/recent-values.js';
import {
    highlight,
    init,
    mapApiResultsToAutocompleteSuggestions,
    addChangedRowsToRecentValues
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
