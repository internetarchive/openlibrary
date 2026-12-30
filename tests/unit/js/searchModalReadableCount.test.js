/**
 * The "Readable Only" count costs a second Solr query, so it waits for a query
 * the patron stops on instead of running for every partial.
 */
import { SearchModal } from '../../../openlibrary/plugins/openlibrary/js/search-modal/SearchModal.js';

const isCount = ([url]) => new URL(url, location.href).searchParams.get('limit') === '0';
const countRequests = () => fetch.mock.calls.filter(isCount).map(([url]) => new URL(url, location.href).searchParams.get('q'));

let numFound;

function type(modal, query) {
    modal._onQueryInput({ target: { value: query } });
}

beforeEach(() => {
    vi.useFakeTimers();
    numFound = 40;
    vi.stubGlobal(
        'fetch',
        vi.fn(async (...args) => ({ ok: true, json: async () => ({ docs: [], numFound: isCount(args) ? 7 : numFound }) }))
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

test('typing with pauses counts only the query it ends on', async () => {
    const modal = modalSetup();
    for (const query of ['dun', 'dune', 'dune ', 'dune m']) {
        type(modal, query);
        await vi.advanceTimersByTimeAsync(900);
    }
    expect(countRequests()).toEqual([]);

    await vi.advanceTimersByTimeAsync(2000);
    expect(countRequests()).toEqual(['dune m']);
    expect(modal._readableCount).toBe(7);
});

test('a keystroke just before the count is due cancels it', async () => {
    const modal = modalSetup();
    type(modal, 'dune');
    await vi.advanceTimersByTimeAsync(1550);
    type(modal, 'dune m');
    await vi.advanceTimersByTimeAsync(100);
    expect(countRequests()).toEqual([]);
});

test("a new search drops the previous query's count", async () => {
    const modal = modalSetup();
    type(modal, 'dune');
    await vi.advanceTimersByTimeAsync(2000);
    expect(modal._readableCount).toBe(7);

    type(modal, 'dune messiah');
    await vi.advanceTimersByTimeAsync(500);
    expect(modal._readableCount).toBeNull();
});

test('no hits means none are readable, without asking', async () => {
    numFound = 0;
    const modal = modalSetup();
    type(modal, 'zzzzqqq');
    await vi.advanceTimersByTimeAsync(3000);
    expect(modal._readableCount).toBe(0);
    expect(countRequests()).toEqual([]);
});

test('with the readable filter on, the results already carry the count', async () => {
    const modal = modalSetup();
    modal._availability = 'readable';
    type(modal, 'dune');
    await vi.advanceTimersByTimeAsync(3000);
    expect(modal._readableCount).toBe(40);
    expect(countRequests()).toEqual([]);
});
