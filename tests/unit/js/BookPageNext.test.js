import { afterEach, describe, expect, test, vi } from 'vitest';
import {
    accessFor,
    availFromStatus,
    deriveTraits,
    difficultyOf,
    fitCount,
    marcLanguage,
    openHref,
    partnerFor,
    pickBestEdition,
    publicDomainDate,
    stripCells
} from '../../../openlibrary/components/BookPageNext/book.js';
import { applyFill } from '../../../openlibrary/components/BookPageNext/bookFill.js';
import { buildDetails, sourceRecord } from '../../../openlibrary/components/BookPageNext/details.js';
import { DEMOS, DEMO_ORDER } from '../../../openlibrary/components/BookPageNext/fixtures.js';
import { cleanDescription, fetchLists, loadLiveBook, seriesOrder, yearOf } from '../../../openlibrary/components/BookPageNext/live.js';
import { bucketPages, splitMatches } from '../../../openlibrary/components/BookPageNext/searchInside.js';
import { createStore } from '../../../openlibrary/components/BookPageNext/store.js';
import { F } from '../../../openlibrary/components/BookPageNext/strings.js';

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

describe('print-disabled access', () => {
    const availOf = printDisabled => {
        const store = createStore({ demo: 'silent', printDisabled });
        return { edition: store.edition, kind: accessFor(store.edition, undefined, { demo: true }).kind };
    };

    test('opens a restricted scan for a reader who qualifies', () => {
        expect(availOf(true)).toMatchObject({ edition: { avail: 'special' }, kind: 'special' });
    });

    test('offers nobody else the scan', () => {
        expect(availOf(false)).toMatchObject({ edition: { avail: 'pd' }, kind: null });
    });
});

describe('marcLanguage', () => {
    test.each([
        ['pl', 'pol'],
        ['nl', 'dut'],
        ['es-MX', 'spa'],
        ['', 'eng'],
        ['xx', 'eng']
    ])('%s is %s', (uiLang, expected) => {
        expect(marcLanguage(uiLang)).toBe(expected);
    });
});

describe('pickBestEdition', () => {
    const edition = (idx, avail, lang, extra = {}) => ({ idx, avail, lang, year: 2000, cover: 1, ...extra });

    test('prefers an edition in the reader language over one in another that can be opened', () => {
        expect(pickBestEdition([edition(0, 'wait', 'eng'), edition(1, 'borrow', 'chi')], 'eng')).toBe(0);
    });

    test('prefers an edition in the reader language over an open one whose language is not recorded', () => {
        expect(pickBestEdition([edition(0, 'none', 'eng', { cover: null, year: null }), edition(1, 'read', 'und')], 'eng')).toBe(0);
    });

    test('prefers one whose language is not recorded over an open one in another language, for an English reader only', () => {
        const editions = [edition(0, 'none', 'und'), edition(1, 'borrow', 'chi')];
        expect(pickBestEdition(editions, 'eng')).toBe(0);
        expect(pickBestEdition(editions, 'swe')).toBe(1);
    });

    test('offers another language when there is nothing else', () => {
        expect(pickBestEdition([edition(0, 'none', 'fre'), edition(1, 'borrow', 'fre')], 'eng')).toBe(1);
    });

    test('gives a restricted scan no edge over an edition in the reader language', () => {
        expect(pickBestEdition([edition(0, 'pd', 'eng'), edition(1, 'none', 'spa')], 'spa')).toBe(1);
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

describe('partnerFor', () => {
    const partners = { librivox: 'LibriVox', standard_ebooks: 'Standard Ebooks' };

    test('names the partner an identifier belongs to', () => {
        expect(partnerFor({ identifiers: { standard_ebooks: ['jane-austen/emma'] } }, partners)).toEqual({ name: 'Standard Ebooks', avail: 'read' });
        expect(partnerFor({ identifiers: { librivox: ['253'] } }, partners)).toEqual({ name: 'LibriVox', avail: 'listen' });
    });

    test('reads the links on the record itself, skipping what cannot be opened for free', () => {
        const buy = { access: 'buy', url: 'https://shop.example.com/1' };
        expect(partnerFor({ providers: [buy, { access: 'read', url: 'https://www.example.org/book' }] })).toEqual({ name: 'example.org', avail: 'read' });
        expect(partnerFor({ providers: [{ url: 'https://example.org/a.mp3', format: 'audio' }] })).toEqual({ name: 'example.org', avail: 'listen' });
        expect(partnerFor({ providers: [buy, { access: 'read', url: 'javascript:alert(1)' }] })).toBeNull();
    });

    test('is null for an edition no partner holds', () => {
        expect(partnerFor({ identifiers: { goodreads: ['1'] } }, partners)).toBeNull();
    });
});

describe('accessFor', () => {
    test('opens the catalog availability until the server answers', () => {
        const scan = { key: 'OL1M', ocaid: 'emma', avail: 'borrow', partner: null };
        expect(accessFor(scan, undefined, { demo: false })).toMatchObject({ kind: 'borrow', loan: null, waitlist: null });
        expect(openHref(scan)).toMatch(/\/borrow\/ia\/emma\?ref=ol$/);
        expect(openHref(scan, { demo: true })).toBe('https://archive.org/details/emma?ref=ol');
        expect(accessFor({ key: 'OL1M', avail: 'wait' }, undefined, { demo: false })).toMatchObject({ kind: null, href: null });
    });

    test('opens a partner copy through the edition', () => {
        const copy = { key: 'OL1M', ocaid: null, avail: 'read', partner: 'Standard Ebooks' };
        expect(openHref(copy)).toMatch(/\/books\/OL1M\/-\/borrow\?action=read$/);
    });

    test("takes the server's answer over the catalog's", () => {
        const access = { kind: 'read', href: '/borrow/ia/emma', loan: { return_url: '/borrow/ia/emma' } };
        expect(accessFor({ key: 'OL1M', ocaid: 'emma', avail: 'wait' }, { access }, { demo: false })).toBe(access);
    });
});

describe('publicDomainDate', () => {
    const now = new Date(2026, 11, 16);
    const english = { year: 1931, lang: 'eng' };
    const book = (year, list) => ({ year, editions: { list } });

    test('is the next January 1 for a book published 95 years ago', () => {
        expect(publicDomainDate(book(1931, [english]), { year: 1958, lang: 'eng' }, now).toISOString()).toBe('2027-01-01T00:00:00.000Z');
    });

    test('says nothing about a book from any other year', () => {
        expect(publicDomainDate(book(1932, [{ year: 1932, lang: 'eng' }]), english, now)).toBeNull();
        expect(publicDomainDate(book(1930, [{ year: 1930, lang: 'eng' }]), english, now)).toBeNull();
    });

    test('says nothing when no edition from that year is in the language on offer, as with a later translation', () => {
        expect(publicDomainDate(book(1931, [english]), { year: 1960, lang: 'fre' }, now)).toBeNull();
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

describe('difficultyOf', () => {
    test.each([
        [499, 'beginner'],
        [500, 'easy'],
        [799, 'easy'],
        [800, 'moderate'],
        [1099, 'moderate'],
        [1100, 'challenging']
    ])('%iL is %s', (lexile, expected) => {
        expect(difficultyOf(lexile)).toBe(expected);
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
    test('each demo offers an edition from its own list', () => {
        for (const id of DEMO_ORDER) {
            const book = DEMOS[id];
            expect(book.editions.list.map(e => e.idx)).toContain(book.best);
        }
    });

    test('a demo shows only when asked for, even on its own work', () => {
        const { workKey } = DEMOS.dune;
        expect(createStore({ workKey }).demoId).toBeNull();
        expect(createStore({ workKey, demo: 'dune' }).demoId).toBe('dune');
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

describe('cover', () => {
    const storeWith = cover => {
        const store = createStore({ workKey: '/works/OL1W' });
        store.liveBook = { id: 'live', cover: 1, best: 0, editions: { list: [{ idx: 0, key: 'OL1M', lang: 'eng', avail: 'none', cover }] } };
        return store;
    };

    test('is that of the edition on offer', () => {
        expect(storeWith(2).cover).toBe(2);
    });

    test("is the work's when the edition has none", () => {
        expect(storeWith(null).cover).toBe(1);
    });
});

describe('title', () => {
    const WORK_TITLE = 'Le Tour du Monde en Quatre-Vingts Jours';
    const storeWith = (title, workTitle = WORK_TITLE) => {
        const store = createStore({ workKey: '/works/OL1W' });
        store.liveBook = { id: 'live', title: workTitle, best: 0, editions: { list: [{ idx: 0, key: 'OL1M', lang: 'eng', avail: 'none', title }] } };
        return store;
    };

    test("is the edition's, with the work's alongside when they differ", () => {
        const store = storeWith('Around the World in Eighty Days');
        expect(store.title).toBe('Around the World in Eighty Days');
        expect(store.workTitle).toBe(WORK_TITLE);
    });

    test("is the work's alone when the edition has none", () => {
        const store = storeWith('');
        expect(store.title).toBe(WORK_TITLE);
        expect(store.workTitle).toBe('');
    });

    test("leaves out a work's title that differs only in case or punctuation", () => {
        expect(storeWith('Pride and prejudice.', 'Pride and Prejudice').workTitle).toBe('');
    });

    test('follows the edition the reader picks', () => {
        const store = storeWith('Around the World in Eighty Days');
        store.liveBook.editions.list.push({ idx: 1, key: 'OL2M', lang: 'ger', avail: 'none', title: 'Reise um die Erde in 80 Tagen' });
        store.myEdition.live = 1;
        expect(store.title).toBe('Reise um die Erde in 80 Tagen');
    });
});

describe('an edition opened on its own page', () => {
    const edition = (idx, avail, lang = 'eng') => ({ idx, key: `OL${idx}M`, avail, lang });
    const storeWith = (editions, { opened = 0, best = 1 } = {}) => {
        const store = createStore({ workKey: '/works/OL1W' });
        store.liveBook = { id: 'live', opened, best, editions: { list: editions } };
        return store;
    };

    test('stays on offer when a readable one is in the reader language', () => {
        const store = storeWith([edition(0, 'read', 'fre'), edition(1, 'borrow')], { best: 0 });
        expect(store.routedEdition).toBe(1);
        expect(store.edition.idx).toBe(0);
        expect(store.betterEdition).toBeNull();
    });

    test('points to a readable one when it cannot be read', () => {
        expect(storeWith([edition(0, 'none'), edition(1, 'borrow')]).betterEdition.idx).toBe(1);
    });

    test.each([
        ['it can be read too', [edition(0, 'borrow'), edition(1, 'read')]],
        ['the only readable one is in another language', [edition(0, 'wait'), edition(1, 'borrow', 'chi')]],
        ['the best one cannot be read either', [edition(0, 'none'), edition(1, 'wait')]]
    ])('points nowhere when %s', (_name, editions) => {
        expect(storeWith(editions).betterEdition).toBeNull();
    });

    test('points nowhere when the reader has it on loan', () => {
        const store = storeWith([edition(0, 'wait'), edition(1, 'borrow')]);
        store.actions.OL0M = { access: { kind: 'read', loan: {} } };
        expect(store.betterEdition).toBeNull();
    });

    test('gives way to one the reader picks', () => {
        const store = storeWith([edition(0, 'none'), edition(1, 'borrow')]);
        store.myEdition.live = 1;
        expect(store.edition.idx).toBe(1);
        expect(store.showsOpened).toBe(false);
        expect(store.betterEdition).toBeNull();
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

    const rated = async (shelf, ok) => {
        answer({}, ok);
        const store = createStore({ workKey: KEY });
        store.liveBook = { workKey: KEY, best: null, editions: { list: [] } };
        store.reading[KEY] = { shelf, rating: null };
        const error = await store.rate(4).catch(e => e);
        return { error, reading: store.reading[KEY] };
    };

    test.each([
        ['an unshelved book', null, 3],
        ['a wanted book', 1, 3],
        ['a book being read', 2, 2]
    ])('rating %s leaves it on the shelf the server picks', async (_name, shelf, expected) => {
        expect((await rated(shelf, true)).reading).toMatchObject({ rating: 4, shelf: expected });
    });

    test('a rating that fails to save is taken back', async () => {
        const { error, reading } = await rated(1, false);
        expect(error.status).toBe(500);
        expect(reading).toEqual({ shelf: 1, rating: null });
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

    test('labels and links what the record holds, keeping only the empty rows a reader can fill in', () => {
        const details = buildDetails(edition, work, { labels, readable: true });
        expect(texts(details.edition)).toEqual([
            ['Publish Date', ''],
            ['Publisher', 'Puffin Books'],
            ['Language', 'English'],
            ['Illustrator', 'Quentin Blake']
        ]);
        expect(texts(details.physical)).toEqual([['Number of pages', '']]);
        expect(details.classifications[0].values[0].href).toBe('/explore?jumpTo=lcc%3APZ7+.D1515');
        expect(details.editionIds.at(-1)).toMatchObject({
            label: 'Goodreads',
            values: [{ text: '773689', href: 'https://www.goodreads.com/book/show/773689' }]
        });
        expect(details.links).toEqual([{ text: 'Good', href: 'https://example.org' }]);
    });

    test('does not ask for the page count of a recording', () => {
        const details = buildDetails({ ...edition, physical_format: 'Audio CD' }, work, { labels });
        expect(texts(details.physical)).toEqual([['Format', 'Audio CD']]);
    });

    test('names the scan only when it can be opened', () => {
        const ids = readable => texts(buildDetails(edition, work, { labels, readable }).editionIds).map(([, value]) => value);
        expect(ids(true)).toContain('fox00dahl');
        expect(ids(false)).not.toContain('fox00dahl');
    });
});

describe('applyFill', () => {
    const filled = { label: 'Publisher', field: 'publishers', values: [{ text: 'Puffin' }] };
    const empty = { label: 'Publish Date', field: 'publish_date', values: [] };
    const visitor = { fill: undefined, settled: {}, signedIn: false };
    const member = { fill: { publish_date: 'Fill in publish date' }, settled: {}, signedIn: true };

    test('shows every empty field to a visitor, without the drawer', () => {
        expect(applyFill([filled, empty], visitor)).toEqual([filled, { ...empty, fillable: false }]);
    });

    test('opens the drawer for a member, and drops a field they already looked for', () => {
        expect(applyFill([empty], member)).toEqual([{ ...empty, fillable: true }]);
        expect(applyFill([empty], { ...member, fill: {} })).toEqual([]);
    });

    test('follows what the drawer did', () => {
        expect(applyFill([empty], { ...member, settled: { publish_date: '1988' } })[0].values).toEqual([{ text: '1988' }]);
        expect(applyFill([empty], { ...member, settled: { publish_date: null } })).toEqual([]);
    });
});

test.each([
    ['1', 6, '#1 of 6 in Earthsea'],
    [1, 6, '#1 of 6 in Earthsea'],
    ['1', 1, '#1 in Earthsea'],
    ['2', null, '#2 in Earthsea'],
    ['2.5', 6, '#2.5 in Earthsea'],
    ['1-3', 6, '#1-3 in Earthsea'],
    ['Prequel', 6, 'Earthsea: Prequel'],
    ['', 6, 'Earthsea']
])('seriesPlace words position %j of %j as "%s"', (position, total, words) => {
    expect(F.seriesPlace('Earthsea', position, total)).toBe(words);
});

test('seriesOrder sorts ranges by their start and unnumbered books last', () => {
    expect(['', '10', '1-3', '2.5', '2'].sort((a, b) => seriesOrder(a) - seriesOrder(b) || 0)).toEqual(['1-3', '2', '2.5', '10', '']);
});

test("loadLiveBook adds the edition search finds for the reader's language when the first page of editions lacks it", async () => {
    const edition = (key, lang) => ({ key: `/books/${key}`, title: key, languages: [{ key: `/languages/${lang}` }] });
    const answers = {
        '/works/OL1W.json': { title: 'Emma' },
        '/works/OL1W/editions.json': { entries: [edition('OL1M', 'eng')], size: 300 },
        '/search.json': { docs: [{ edition_count: 300, editions: { docs: [{ key: '/books/OL2M' }] } }] },
        '/books/OL2M.json': edition('OL2M', 'dut')
    };
    vi.stubGlobal(
        'fetch',
        vi.fn(async url => {
            const body = answers[new URL(url, 'http://localhost').pathname];
            return { ok: !!body, status: body ? 200 : 404, json: async () => body };
        })
    );

    const book = await loadLiveBook({ workKey: '/works/OL1W', uiLang: 'nl' });

    expect(book.editions.list[book.best]).toMatchObject({ key: 'OL2M', lang: 'dut' });
    const search = fetch.mock.calls.map(([url]) => new URL(url, 'http://localhost')).find(url => url.pathname === '/search.json');
    expect(search.searchParams.get('lang')).toBe('nl');
    vi.unstubAllGlobals();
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
