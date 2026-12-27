import { RecentValueStore } from '../../../openlibrary/plugins/openlibrary/js/recent-values.js';
import {
    clearRecentValues,
    findTypesWithNewValues,
    getCurrentUserKey,
    initRecentValues
} from '../../../openlibrary/plugins/openlibrary/js/recent-values-boot.js';

const USER = '/people/alice';

/**
 * Read the stored values of a type, `__new__` ones included.
 * @param {string} [type]
 * @returns {Array<{key: string, name: string}>}
 */
const readStored = (type = 'series') => JSON.parse(window.localStorage.getItem(`ol.recent.${type}`)) || [];

/**
 * Stub the recentchanges lookup with one changeset per created key, newest first.
 * @param {string[]} createdKeys
 * @param {string} [author]
 * @returns {import('vitest').Mock}
 */
function stubCreatedKeys(createdKeys, author = USER) {
    const changesets = createdKeys.map(key => ({
        author: { key: author },
        changes: [
            { key: '/works/OL1W', revision: 4 },
            { key, revision: 1 }
        ]
    }));
    const fetchMock = vi.fn(async () => ({ ok: true, json: async () => changesets }));
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
}

let series;

beforeEach(() => {
    window.localStorage.clear();
    document.body.dataset.userKey = USER;
    series = new RecentValueStore('series');
});

afterEach(() => {
    vi.unstubAllGlobals();
    delete document.body.dataset.userKey;
});

describe('RecentValueStore', () => {
    test('keeps values per type, most recent first, de-duplicated, three at most', () => {
        for (const n of [1, 2, 3, 4]) series.addRecentValue({ key: `/series/OL${n}L`, name: `S${n}` });
        series.addRecentValue({ key: '/series/OL3L', name: 'S3' });
        new RecentValueStore('languages').addRecentValue({ key: '/languages/fre', name: 'French' });

        expect(series.getRecentValues().map(v => v.key)).toEqual(['/series/OL3L', '/series/OL4L', '/series/OL2L']);
        expect(readStored()).toHaveLength(3);
        expect(new RecentValueStore('languages').getRecentValues()).toEqual([{ key: '/languages/fre', name: 'French' }]);
    });

    test('storage in the old per-user shape counts as empty', () => {
        window.localStorage.setItem('ol.recent.series', JSON.stringify({ [USER]: [{ key: '/series/OL1L', name: 'Old' }] }));
        expect(series.getRecentValues()).toEqual([]);
        series.addRecentValue({ key: '/series/OL2L', name: 'New' });
        expect(readStored()).toEqual([{ key: '/series/OL2L', name: 'New' }]);
    });

    test('a __new__ value is kept once per name, and never offered', () => {
        series.addRecentValue({ key: '__new__', name: 'Brand New' });
        series.addRecentValue({ key: '__new__', name: 'brand new ' });
        expect(series.getRecentValues()).toEqual([]);
        expect(readStored()).toEqual([{ key: '__new__', name: 'brand new ' }]);
    });

    test('storage that throws remembers nothing and raises nothing', () => {
        const getItem = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
            throw new Error('blocked');
        });
        const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
            throw new Error('blocked');
        });
        try {
            series.addRecentValue({ key: '/series/OL1L', name: 'S' });
            expect(series.getRecentValues()).toEqual([]);
        } finally {
            getItem.mockRestore();
            setItem.mockRestore();
        }
    });
});

describe('RecentValueStore.resolveNewValues', () => {
    test("a match: takes the user's newest created record of its type not already remembered", async () => {
        series.addRecentValue({ key: '/series/OL1L', name: 'Known' });
        series.addRecentValue({ key: '__new__', name: 'Typed Name' });
        const fetchMock = stubCreatedKeys(['/series/OL1L', '/series/OL7L', '/series/OL6L']);

        await series.resolveNewValues(USER);

        expect(series.getRecentValues()).toEqual([
            { key: '/series/OL7L', name: 'Typed Name' },
            { key: '/series/OL1L', name: 'Known' }
        ]);
        expect(fetchMock.mock.calls[0][0]).toBe('/recentchanges/edit-book.json?author=%2Fpeople%2Falice&limit=20');
    });

    test('only records of the store type count', async () => {
        series.addRecentValue({ key: '__new__', name: 'Typed' });
        stubCreatedKeys(['/authors/OL1A', '/series/OL2L']);
        await series.resolveNewValues(USER);
        expect(readStored()).toEqual([{ key: '/series/OL2L', name: 'Typed' }]);
    });

    test('no match: the save created nothing, so the __new__ value goes', async () => {
        series.addRecentValue({ key: '/series/OL1L', name: 'Known' });
        series.addRecentValue({ key: '__new__', name: 'Abandoned' });
        stubCreatedKeys([]);
        await series.resolveNewValues(USER);
        expect(readStored()).toEqual([{ key: '/series/OL1L', name: 'Known' }]);
    });

    test('a failed request removes the __new__ value too, so it is never retried', async () => {
        series.addRecentValue({ key: '__new__', name: 'Typed' });
        vi.stubGlobal(
            'fetch',
            vi.fn(async () => ({ ok: false, status: 500 }))
        );
        await series.resolveNewValues(USER);
        await series.resolveNewValues(USER);
        expect(readStored()).toEqual([]);
        expect(fetch).toHaveBeenCalledTimes(1);
    });

    test('a partial match: the most recent __new__ value takes the newest record, the rest go', async () => {
        series.addRecentValue({ key: '__new__', name: 'Older' });
        series.addRecentValue({ key: '__new__', name: 'Newer' });
        stubCreatedKeys(['/series/OL1L']);
        await series.resolveNewValues(USER);
        expect(readStored()).toEqual([{ key: '/series/OL1L', name: 'Newer' }]);
    });

    test("ignores other people's changesets", async () => {
        series.addRecentValue({ key: '__new__', name: 'Mine' });
        stubCreatedKeys(['/series/OL8L'], '/people/bob');
        await series.resolveNewValues(USER);
        expect(readStored()).toEqual([]);
    });

    test('keeps what another tab wrote meanwhile: its resolution, and a value it added', async () => {
        series.addRecentValue({ key: '__new__', name: 'Looked up' });
        let respond;
        vi.stubGlobal(
            'fetch',
            vi.fn(() => new Promise(resolve => (respond = resolve)))
        );
        const lookup = series.resolveNewValues(USER);
        await vi.waitFor(() => expect(respond).toBeDefined());

        // The other tab, during the lookup.
        window.localStorage.setItem('ol.recent.series', JSON.stringify([{ key: '/series/OL7L', name: 'Looked up' }]));
        series.addRecentValue({ key: '__new__', name: 'Added meanwhile' });

        respond({ ok: true, json: async () => [{ author: { key: USER }, changes: [{ key: '/series/OL7L', revision: 1 }] }] });
        await lookup;

        expect(readStored()).toEqual([
            { key: '__new__', name: 'Added meanwhile' },
            { key: '/series/OL7L', name: 'Looked up' }
        ]);
    });
});

describe('initRecentValues, on every page load', () => {
    test('logged out: clears every RecentValueStore, but not the recent lists or anything else', async () => {
        series.addRecentValue({ key: '/series/OL1L', name: 'S' });
        new RecentValueStore('languages').addRecentValue({ key: '/languages/fre', name: 'French' });
        window.localStorage.setItem('ol.recentLists', '{}');
        window.localStorage.setItem('ol-recent-searches', '[]');

        delete document.body.dataset.userKey;
        expect(getCurrentUserKey()).toBe('');
        await initRecentValues();

        expect(window.localStorage.getItem('ol.recent.series')).toBeNull();
        expect(window.localStorage.getItem('ol.recent.languages')).toBeNull();
        expect(window.localStorage.getItem('ol.recentLists')).toBe('{}');
        expect(window.localStorage.getItem('ol-recent-searches')).toBe('[]');
    });

    test('no __new__ value: neither recent-values.js nor the changes are loaded', async () => {
        series.addRecentValue({ key: '/series/OL1L', name: 'Known' });
        const loadRecentValues = vi.fn();
        const fetchMock = vi.fn();
        vi.stubGlobal('fetch', fetchMock);
        await initRecentValues(loadRecentValues);
        expect(loadRecentValues).not.toHaveBeenCalled();
        expect(fetchMock).not.toHaveBeenCalled();
        expect(series.getRecentValues()).toHaveLength(1);
    });

    test("the user's __new__ value: resolved by a store of its type", async () => {
        series.addRecentValue({ key: '__new__', name: 'Typed' });
        new RecentValueStore('languages').addRecentValue({ key: '/languages/fre', name: 'French' });
        stubCreatedKeys(['/series/OL5L']);
        await initRecentValues(() => import('../../../openlibrary/plugins/openlibrary/js/recent-values.js'));
        expect(readStored()).toEqual([{ key: '/series/OL5L', name: 'Typed' }]);
        expect(fetch).toHaveBeenCalledTimes(1);
    });

    test('storage that throws, or a failed load, raises nothing', async () => {
        const getItem = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
            throw new Error('blocked');
        });
        try {
            expect(findTypesWithNewValues()).toEqual([]);
            expect(() => clearRecentValues()).not.toThrow();
        } finally {
            getItem.mockRestore();
        }
        series.addRecentValue({ key: '__new__', name: 'Typed' });
        await expect(initRecentValues(() => Promise.reject(new Error('offline')))).resolves.toBeUndefined();
    });
});
