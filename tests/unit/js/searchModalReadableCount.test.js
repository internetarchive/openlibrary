/**
 * When the search modal requests the count shown beside "Readable Only".
 */
import { SearchModal } from '../../../openlibrary/plugins/openlibrary/js/search-modal/SearchModal.js';

const DEBOUNCE_MS = 400;

/** Requests in the order sent, each with a respond() to settle it. */
let requests;

function setup() {
    const modal = new SearchModal();
    modal._track = vi.fn();
    modal._languages = [];
    modal._availability = 'all';
    return modal;
}

function type(modal, value) {
    modal._onQueryInput({ target: { value } });
}

/** Types a query, then pauses long enough for it to be searched for. */
async function typeAndPause(modal, value) {
    type(modal, value);
    await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
}

const isCount = ({ params }) => params.get('limit') === '0';

beforeEach(() => {
    vi.useFakeTimers();
    requests = [];
    global.fetch = vi.fn(url => {
        const { pathname, searchParams } = new URL(url, 'https://openlibrary.org');
        // The fulltext band's requests are covered by its own tests.
        if (pathname !== '/search.json') return new Promise(() => {});
        return new Promise(resolve => {
            requests.push({
                params: searchParams,
                respond: async (numFound, { ok = true } = {}) => {
                    resolve({ ok, status: ok ? 200 : 503, json: async () => ({ numFound, docs: [{ key: '/works/OL1W', title: 'A' }] }) });
                    await vi.advanceTimersByTimeAsync(0);
                }
            });
        });
    });
});

afterEach(() => vi.useRealTimers());

describe('the readable count', () => {
    test('is requested once the results arrive', async () => {
        const modal = setup();
        await typeAndPause(modal, 'white whale');
        expect(requests.filter(isCount)).toHaveLength(0);

        await requests[0].respond(50);
        expect(requests.filter(isCount)).toHaveLength(1);

        await requests[1].respond(7);
        expect(modal._readableCount).toBe(7);
    });

    test('is not requested for a query already typed past', async () => {
        const modal = setup();
        await typeAndPause(modal, 'white');
        await typeAndPause(modal, 'white whale');
        await requests[0].respond(50);

        expect(requests.filter(isCount)).toHaveLength(0);
    });

    test('is not requested while the query is being edited', async () => {
        const modal = setup();
        await typeAndPause(modal, 'white');
        type(modal, 'white whale');
        await requests[0].respond(50);

        expect(requests.filter(isCount)).toHaveLength(0);
    });

    test('is not requested when a filter changed mid-search', async () => {
        const modal = setup();
        await typeAndPause(modal, 'white whale');
        modal._onLanguagesChange({ detail: { selected: ['fre'] } });
        await requests[0].respond(50);
        expect(requests.filter(isCount)).toHaveLength(0);

        await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);
        await requests[1].respond(20);
        expect(requests.filter(isCount).map(({ params }) => params.get('language'))).toEqual(['fre']);
    });

    test('is requested after an edit is undone', async () => {
        const modal = setup();
        await typeAndPause(modal, 'white');
        type(modal, 'white whale');
        await requests[0].respond(50);
        await typeAndPause(modal, 'white');
        await requests[1].respond(50);

        expect(requests.filter(isCount)).toHaveLength(1);
    });

    test('describes the Books results after a filter is changed and restored on the Inside tab', async () => {
        const modal = setup();
        await typeAndPause(modal, 'white whale');
        modal._selectMode('inside');
        modal._onLanguagesChange({ detail: { selected: ['fre'] } });
        await requests[0].respond(50);
        modal._onLanguagesChange({ detail: { selected: [] } });
        modal._selectMode('books');
        await vi.advanceTimersByTimeAsync(DEBOUNCE_MS);

        expect(requests).toHaveLength(2);
        expect(requests[1].params.has('language')).toBe(false);
        await requests[1].respond(7);
        expect(modal._readableCount).toBe(7);
    });

    test("does not leave the previous query's count beside new results", async () => {
        const modal = setup();
        await typeAndPause(modal, 'white');
        await requests[0].respond(50);
        await requests[1].respond(7);
        await typeAndPause(modal, 'white whale');
        await requests[2].respond(20);

        expect(modal._readableCount).toBeNull();
    });

    test('is not requested when the search fails', async () => {
        const modal = setup();
        await typeAndPause(modal, 'white whale');
        await requests[0].respond(0, { ok: false });

        expect(requests.filter(isCount)).toHaveLength(0);
        expect(modal._searchFailed).toBe(true);
    });

    test('is the total when only readable books are shown', async () => {
        const modal = setup();
        modal._availability = 'readable';
        await typeAndPause(modal, 'white whale');
        await requests[0].respond(50);

        expect(requests).toHaveLength(1);
        expect(modal._readableCount).toBe(50);
    });
});
