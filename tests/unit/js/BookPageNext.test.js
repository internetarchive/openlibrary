import { afterEach, describe, expect, test, vi } from 'vitest';
import { availFromStatus, deriveTraits, fitCount, pickBestEdition, stripCells } from '../../../openlibrary/components/BookPageNext/book.js';
import { buildDetails, sourceRecord } from '../../../openlibrary/components/BookPageNext/details.js';
import { DEMOS, DEMO_ORDER, demoForWork } from '../../../openlibrary/components/BookPageNext/fixtures.js';
import { cleanDescription, fetchLists, seriesOrder, yearOf } from '../../../openlibrary/components/BookPageNext/live.js';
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

describe('sourceRecord', () => {
    const names = { marc_loc_2016: 'Library of Congress' };
    test.each([
        ['marc:marc_loc_2016/Books.utf8:1:2', 'Library of Congress', '/show-records/marc_loc_2016/Books.utf8:1:2'],
        ['ia:dune00herb_5', 'Internet Archive', '/show-records/ia:dune00herb_5'],
        ['dune00herb_meta.mrc:0:555', 'Internet Archive', '/show-records/ia:dune00herb'],
        ['bwb:9780141301136', 'Better World Books', '/show-records/bwb:9780141301136'],
        ['promise:bwb_daily_pallets_2022-05-25', 'Promise Item', null],
        ['unknown_library/file:1:2', 'unknown_library', '/show-records/unknown_library/file:1:2']
    ])('%s', (id, name, record) => {
        expect(sourceRecord(id, names)).toMatchObject({ name, record });
    });
});

describe('buildDetails', () => {
    const labels = {
        edition: { goodreads: { label: 'Goodreads', url: 'https://www.goodreads.com/book/show/@@@' } },
        classifications: { lc_classifications: 'LC' }
    };
    const work = {
        key: '/works/OL1W',
        links: [
            { title: 'Bad', url: 'data:text/html,x' },
            { title: 'Good', url: 'https://example.org' }
        ]
    };
    const edition = {
        key: '/books/OL2M',
        publishers: ['Puffin Books'],
        languages: [{ key: '/languages/eng' }],
        ocaid: 'fox00dahl',
        isbn_10: ['0141301139'],
        lc_classifications: ['PZ7 .D1515'],
        identifiers: { goodreads: ['773689'] },
        contributors: [{ role: 'Illustrator', name: 'Quentin Blake' }]
    };
    const texts = rows => rows.map(r => [r.label, r.values.map(v => v.text).join('|')]);

    test('labels and links what the record holds and leaves out the rest', () => {
        const details = buildDetails(edition, work, { labels, readable: true });
        expect(texts(details.edition)).toEqual([
            ['Publisher', 'Puffin Books'],
            ['Language', 'English'],
            ['Illustrator', 'Quentin Blake']
        ]);
        expect(details.physical).toEqual([]);
        expect(details.classifications[0].values[0].href).toBe('/explore?jumpTo=lcc%3APZ7+.D1515');
        expect(details.editionIds.at(-1)).toEqual({ label: 'Goodreads', values: [{ text: '773689', href: 'https://www.goodreads.com/book/show/773689' }] });
        expect(details.links).toEqual([{ text: 'Good', href: 'https://example.org' }]);
    });

    test('names the scan only when it can be opened', () => {
        const ids = readable => texts(buildDetails(edition, work, { labels, readable }).editionIds).map(([, value]) => value);
        expect(ids(true)).toContain('fox00dahl');
        expect(ids(false)).not.toContain('fox00dahl');
    });
});

test('seriesOrder sorts ranges by their start and unnumbered books last', () => {
    expect(['', '10', '1-3', '2.5', '2'].sort((a, b) => seriesOrder(a) - seriesOrder(b) || 0)).toEqual(['1-3', '2', '2.5', '10', '']);
});

test('fetchLists gives each list the covers of its other books', async () => {
    const replies = [
        {
            numFound: 9,
            docs: [{ key: '/people/ann/lists/OL1L', name: 'Foxes', seed_count: 3, seed: ['/works/OL1W', '/works/OL2W', '/books/OL3M', '/subjects/fox'] }]
        },
        { docs: [{ key: '/works/OL2W', cover_i: 22 }] }
    ];
    vi.stubGlobal(
        'fetch',
        vi.fn(async () => ({ ok: true, json: async () => replies.shift() }))
    );
    const lists = await fetchLists(['/works/OL1W']);
    vi.unstubAllGlobals();
    expect(lists.total).toBe(9);
    expect(lists.items[0]).toMatchObject({ href: '/people/ann/lists/OL1L', name: 'Foxes', owner: 'ann', count: 3 });
    expect(lists.items[0].covers.map(url => url.split('/b/')[1])).toEqual(['id/22-M.jpg', 'olid/OL3M-M.jpg?default=false']);
});
