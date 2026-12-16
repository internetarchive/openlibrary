import { afterEach, describe, expect, test, vi } from 'vitest';
import { availFromStatus, deriveTraits, fitCount, pickBestEdition, stripCells } from '../../../openlibrary/components/BookPageNext/book.js';
import { DEMOS, DEMO_ORDER, demoForWork } from '../../../openlibrary/components/BookPageNext/fixtures.js';
import { cleanDescription, yearOf } from '../../../openlibrary/components/BookPageNext/live.js';
import { bucketPages, splitMatches } from '../../../openlibrary/components/BookPageNext/searchInside.js';
import { createStore } from '../../../openlibrary/components/BookPageNext/store.js';

describe('availFromStatus', () => {
    test.each([
        ['open', 'read'],
        ['borrow_available', 'borrow'],
        ['borrow_unavailable', 'wait'],
        ['private', 'pd'],
        ['error', 'none'],
        [undefined, 'none']
    ])('%s is %s', (status, expected) => {
        expect(availFromStatus(status)).toBe(expected);
    });
});

describe('pickBestEdition', () => {
    const edition = (idx, avail, lang, extra = {}) => ({ idx, avail, lang, year: 2000, cover: 1, ...extra });

    test('prefers an edition the reader can open now over one in their language', () => {
        expect(pickBestEdition([edition(0, 'pd', 'spa'), edition(1, 'borrow', 'eng')], 'spa')).toBe(1);
    });

    test('prefers the reader language among equally available editions', () => {
        expect(pickBestEdition([edition(0, 'borrow', 'eng'), edition(1, 'borrow', 'spa')], 'spa')).toBe(1);
    });

    test('prefers reading free over borrowing', () => {
        expect(pickBestEdition([edition(0, 'borrow', 'eng'), edition(1, 'read', 'eng')], 'eng')).toBe(1);
    });

    test('breaks ties with a cover, then the later year', () => {
        expect(pickBestEdition([edition(0, 'read', 'eng', { cover: null }), edition(1, 'read', 'eng')], 'eng')).toBe(1);
        expect(pickBestEdition([edition(0, 'read', 'eng', { year: 1950 }), edition(1, 'read', 'eng', { year: 1990 })], 'eng')).toBe(1);
    });

    test('returns null when there are no editions', () => {
        expect(pickBestEdition([], 'eng')).toBeNull();
    });
});

describe('deriveTraits', () => {
    test('reads traits off the free-text catalog fields', () => {
        expect(deriveTraits({ title: 'Dune', edition_name: '40th anniversary ed.', physical_format: 'Large Print' })).toEqual([
            'Large print',
            'Anniversary edition'
        ]);
        expect(deriveTraits({ title: 'Emma', physical_format: 'Audio CD', by_statement: 'illustrated by Hugh Thomson' })).toEqual(['Illustrated', 'Audiobook']);
    });

    test('finds none on a plain record', () => {
        expect(deriveTraits({ title: 'Emma', physical_format: 'Paperback' })).toEqual([]);
    });
});

describe('stripCells', () => {
    const chapter = n => `Chapter ${n}`;
    const mentions = (name, count) => `${name}: ${count}`;

    test('scales mention counts against the busiest chapter and marks breaks', () => {
        const cells = stripCells([0, 4, 16], { mode: 'counts', breaks: [2] }, chapter, mentions);
        expect(cells.map(c => c.alpha)).toEqual([0, 0.16 + 0.84 * 0.5, 1]);
        expect(cells.map(c => c.tip)).toEqual(['Chapter 1: 0', 'Chapter 2: 4', 'Chapter 3: 16']);
        expect(cells.map(c => c.gap)).toEqual([false, false, true]);
    });

    test('maps presence levels to fixed steps and uses given labels', () => {
        const cells = stripCells([0, 1, 3], { mode: 'levels', labels: ['One', 'Two', 'Three'] }, chapter, mentions);
        expect(cells.map(c => c.alpha)).toEqual([0, 0.28, 1]);
        expect(cells.map(c => c.tip)).toEqual(['One', 'Two', 'Three']);
    });
});

describe('cleanDescription', () => {
    test('accepts the catalog text object and drops source links and "contains" lists', () => {
        const description = {
            type: '/type/text',
            value: 'A [fox][1] outwits [three farmers](https://example.org).\n\n----------\nContains: other things\n[1]: https://example.org'
        };
        expect(cleanDescription(description)).toBe('A fox outwits three farmers.');
    });

    test('is empty for a missing description', () => {
        expect(cleanDescription(undefined)).toBe('');
    });
});

describe('yearOf', () => {
    test.each([
        ['March 1813', 1813],
        ['2002-10-22', 2002],
        ['c1965.', 1965],
        ['19uu', null],
        ['', null],
        [undefined, null]
    ])('%s gives %s', (publishDate, expected) => {
        expect(yearOf(publishDate)).toBe(expected);
    });
});

describe('splitMatches', () => {
    test('splits a snippet into plain and matched runs', () => {
        expect(splitMatches('at <IA_FTS_MATCH>Pemberley</IA_FTS_MATCH> with you')).toEqual([
            { text: 'at ', hit: false },
            { text: 'Pemberley', hit: true },
            { text: ' with you', hit: false }
        ]);
    });

    test('keeps a snippet without matches whole', () => {
        expect(splitMatches('no match')).toEqual([{ text: 'no match', hit: false }]);
    });
});

describe('bucketPages', () => {
    test('counts matches per equal slice of the book', () => {
        expect(bucketPages([0, 10, 99, 99], 100, 4)).toEqual([2, 0, 0, 2]);
    });

    test('stretches to the last match when the page count is unknown', () => {
        expect(bucketPages([5, 10], 0, 2)).toEqual([0, 2]);
        expect(bucketPages([], 0, 2)).toEqual([0, 0]);
    });
});

describe('demo fixtures', () => {
    test('each demo is found by its work key and offers an edition from its own list', () => {
        for (const id of DEMO_ORDER) {
            const book = DEMOS[id];
            expect(demoForWork(book.workKey)).toBe(id);
            expect(book.editions.list.map(e => e.idx)).toContain(book.best);
        }
    });

    test('other works have no demo', () => {
        expect(demoForWork('/works/OL1W')).toBeNull();
    });
});

describe('fitCount', () => {
    test.each([
        ['everything fits, without reserving room for the button', [30, 30, 30], 100, 3],
        ['leaves room for the button', [30, 30, 30, 30], 100, 2],
        ['keeps one even when it is too wide', [300, 30], 100, 1],
        ['nothing to show', [], 100, 0]
    ])('%s', (_name, widths, available, expected) => {
        expect(fitCount(widths, 25, available, 5)).toBe(expected);
    });
});

describe('reading state', () => {
    const KEY = '/works/OL1W';
    const answer = (body, ok = true) => vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok, status: ok ? 200 : 500, json: async () => body }));
    afterEach(() => vi.unstubAllGlobals());

    test('loads the shelf, and drops the finish date when the book leaves it', async () => {
        answer({ works: { OL1W: { shelf: 3, rating: 4, read_date: '2026-01', event_id: 7 } } });
        const store = createStore({ workKey: KEY });
        await store.loadReading(KEY);
        expect(store.reading[KEY]).toEqual({ shelf: 3, rating: 4, readDate: '2026-01', eventId: 7 });

        store.setReading({ key: KEY, shelf: null, rating: 4 });
        expect(store.reading[KEY]).toEqual({ shelf: null, rating: 4, readDate: null, eventId: null });
    });

    test('stays unknown when the request fails', async () => {
        answer({}, false);
        const store = createStore({ workKey: KEY });
        await store.loadReading(KEY);
        expect(store.reading[KEY]).toBeUndefined();
    });
});
