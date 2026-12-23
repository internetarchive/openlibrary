/**
 * Pausing on a query the modal has already searched for (after typing a space, or
 * retyping a deleted letter) reuses its results instead of asking Solr again.
 */
import { SearchModal } from '../../../openlibrary/plugins/openlibrary/js/search-modal/SearchModal.js';

const DOCS = [{ key: '/works/OL1W', title: 'Dune', author_key: ['OL1A'], author_name: ['Frank Herbert'] }];
let ok;

const searches = () =>
    fetch.mock.calls.map(([url]) => new URL(url, location.href)).filter(url => url.pathname === '/search.json' && url.searchParams.get('limit') === '10');

async function type(modal, query, pause = 500) {
    modal._onQueryInput({ target: { value: query } });
    await vi.advanceTimersByTimeAsync(pause);
}

beforeEach(() => {
    vi.useFakeTimers();
    ok = true;
    vi.stubGlobal(
        'fetch',
        vi.fn(async () => ({ ok, json: async () => ({ docs: DOCS, numFound: 1 }) }))
    );
});

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

function modalSetup() {
    const modal = new SearchModal();
    modal._track = vi.fn();
    return modal;
}

test('a trailing space keeps the results and the author row', async () => {
    const modal = modalSetup();
    await type(modal, 'herbert');
    await type(modal, 'herbert ');

    expect(searches()).toHaveLength(1);
    expect(modal._loading).toBe(false);
    expect(modal._results).toEqual(DOCS);
    expect(modal._authorSuggestions).toEqual([{ key: 'OL1A', name: 'Frank Herbert' }]);
});

test('a trailing space while the search is loading waits for it', async () => {
    let respond;
    fetch.mockReturnValueOnce(new Promise(resolve => (respond = resolve)));
    const modal = modalSetup();
    await type(modal, 'herbert');
    await type(modal, 'herbert ');
    expect(searches()).toHaveLength(1);
    expect(modal._loading).toBe(true);

    respond({ ok: true, json: async () => ({ docs: DOCS, numFound: 1 }) });
    await vi.advanceTimersByTimeAsync(0);
    expect(modal._loading).toBe(false);
    expect(modal._results).toEqual(DOCS);
});

test('a failed search is tried again', async () => {
    ok = false;
    const modal = modalSetup();
    await type(modal, 'herbert');
    ok = true;
    await type(modal, 'herbert ');
    expect(searches()).toHaveLength(2);
    expect(modal._results).toEqual(DOCS);
});

test('a changed filter searches again', async () => {
    const modal = modalSetup();
    await type(modal, 'herbert');
    modal._languages = ['fre'];
    modal._refetchIfActive();
    await vi.advanceTimersByTimeAsync(500);
    expect(searches()).toHaveLength(2);
});

test('clearing the box and typing the query again searches again', async () => {
    const modal = modalSetup();
    await type(modal, 'herbert');
    await type(modal, '');
    await type(modal, 'herbert');
    expect(searches()).toHaveLength(2);
    expect(modal._results).toEqual(DOCS);
});
