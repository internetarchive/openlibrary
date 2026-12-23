/**
 * Short queries in the search modal: submitting one always works, while searching
 * as someone types waits for a query specific enough to be worth a Solr request.
 */
import { SearchModal } from '../../../openlibrary/plugins/openlibrary/js/search-modal/SearchModal.js';

function modalSetup(query) {
    const modal = new SearchModal();
    modal._track = vi.fn();
    modal._navigate = vi.fn();
    modal._debouncedFetch = vi.fn();
    modal._query = query;
    // Never mounted, so there is no input to fill.
    modal.renderRoot = document.createDocumentFragment();
    return modal;
}

function press(modal, init) {
    const event = new KeyboardEvent('keydown', { key: 'Enter', cancelable: true, ...init });
    modal._onInputKeydown(event);
    return event;
}

/** The footer button's `disabled` binding, rendered for real. */
async function seeAllDisabled(query, mode) {
    const modal = document.createElement('ol-search-modal');
    document.body.append(modal);
    await modal.updateComplete;
    modal._mode = mode;
    modal._query = query;
    await modal.updateComplete;
    return modal.renderRoot.querySelector('ol-button[variant="primary"]').hasAttribute('disabled');
}

beforeEach(() => {
    localStorage.clear();
    vi.stubGlobal('fetch', vi.fn().mockReturnValue(new Promise(() => {})));
});

afterEach(() => {
    document.body.replaceChildren();
    vi.unstubAllGlobals();
});

describe('submitting', () => {
    test.each(['鲁迅', '李', 'Li', 'x'])('Enter searches for %s', query => {
        const modal = modalSetup(query);
        expect(press(modal).defaultPrevented).toBe(true);
        expect(modal._navigate).toHaveBeenCalledWith(`/search?${new URLSearchParams({ q: query })}`);
    });

    test('Enter does nothing without a query', () => {
        const modal = modalSetup('  ');
        press(modal);
        expect(modal._navigate).not.toHaveBeenCalled();
    });

    test('Enter that accepts an input method suggestion does not search', () => {
        const modal = modalSetup('鲁迅');
        expect(press(modal, { keyCode: 229, isComposing: true }).defaultPrevented).toBe(false);
        expect(modal._navigate).not.toHaveBeenCalled();
    });

    test('Enter searches while an Android keyboard is still composing the word', () => {
        const modal = modalSetup('dune');
        press(modal, { keyCode: 13, isComposing: true });
        expect(modal._navigate).toHaveBeenCalledWith('/search?q=dune');
    });

    test.each(['books', 'inside'])('the %s footer button is enabled by any query', async mode => {
        expect(await seeAllDisabled('李', mode)).toBe(false);
        expect(await seeAllDisabled(' ', mode)).toBe(true);
    });

    test('a short search is remembered, and reopening it goes to the full page', () => {
        const modal = modalSetup('Li');
        press(modal);
        expect(modal._recentSearches).toEqual(['Li']);

        modal._navigate.mockClear();
        modal._onRecentSearchClick('Li');
        expect(modal._navigate).toHaveBeenCalledWith('/search?q=Li');
        expect(modal._debouncedFetch).not.toHaveBeenCalled();
    });

    test('reopening a longer search shows its results inline', () => {
        const modal = modalSetup('');
        modal._onRecentSearchClick('鲁迅');
        expect(modal._debouncedFetch).toHaveBeenCalled();
        expect(modal._navigate).not.toHaveBeenCalled();
    });
});

describe('searching as you type', () => {
    test.each([
        ['鲁迅', 1],
        ['김구', 1],
        ['dun', 1],
        ['李', 0],
        ['li', 0],
        ['the', 0]
    ])('typing %s requests results %i time(s)', (query, times) => {
        const modal = modalSetup('');
        modal._onQueryInput({ target: { value: query } });
        expect(modal._debouncedFetch).toHaveBeenCalledTimes(times);
    });

    test.each([
        ['typing', modal => modal._onQueryInput({ target: { value: '李' } })],
        ['dropping', modal => modal._applyDroppedText('李')]
    ])("%s a short query forgets the previous query's results, even ones still loading", async (_name, change) => {
        let respond;
        fetch.mockReturnValue(new Promise(resolve => (respond = resolve)));
        const modal = modalSetup('dune');
        modal._results = [{ key: '/works/OL1W' }];
        modal._numFound = 1234;
        modal._fetchResults();

        change(modal);
        respond({ ok: true, json: async () => ({ docs: [{ key: '/works/OL1W' }], numFound: 1234 }) });
        await new Promise(resolve => setTimeout(resolve));

        expect(modal._results).toEqual([]);
        expect(modal._numFound).toBeNull();
    });
});
