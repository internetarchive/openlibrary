/**
 * Unit tests for <ol-shelf-actions>: shelf/rating requests and their optimistic
 * updates, the state-change event, and the add-to-list pane (load, filter,
 * toggle, create, and the recently-used lists it leans on). Network is stubbed
 * at `fetch`.
 */
import { DEFAULT_LABELS, OlShelfActions, resetWorkEditionsCache } from '../../../openlibrary/components/lit/OlShelfActions.js';
import { fmt, plural, translate } from '../../../openlibrary/components/lit/utils/labels.js';
import { SHELF } from '../../../openlibrary/components/lit/utils/books-api.js';
import { quickYears } from '../../../openlibrary/components/lit/utils/dates.js';
import { getLists, resetListsStore } from '../../../openlibrary/components/lit/utils/lists-store.js';
import { clearRecentLists, getRecentLists, noteListUsed } from '../../../openlibrary/components/lit/utils/recent-lists.js';

const BOOK = { key: '/works/OL1W', title: 'Project Hail Mary', firstPublishYear: 2021, editionKey: 'OL9M' };

let calls;
let listData;
/** Editions of BOOK's work, as the WorkEditions partial would answer. */
let workEditions;
/** Set to a promise to hold that answer back and watch what the pane does meanwhile. */
let heldEditions;
/** Make the editions request fail, to check the pane still works without it. */
let failEditions;

function stubFetch({ failWith } = {}) {
    calls = [];
    workEditions = [];
    heldEditions = null;
    failEditions = false;
    listData = {
        '/people/tester/lists/OL1L': { listName: 'Summer 2026', members: ['/works/OL7W'] },
        '/people/tester/lists/OL2L': { listName: 'Sci-fi to reread', members: ['/works/OL1W'] }
    };
    global.fetch = vi.fn(async (url, init) => {
        calls.push({ url, init });
        if (failWith) return { ok: false, status: failWith, json: async () => ({}) };
        let body = {};
        if (String(url).includes('/partials/WorkEditions.json')) {
            if (failEditions) return { ok: false, status: 500, json: async () => ({}) };
            return { ok: true, status: 200, json: async () => ({ editions: heldEditions ? await heldEditions : workEditions }) };
        }
        if (url.endsWith('/partials/MyBooksDropperLists.json')) body = { dropper: '', listData };
        if (url.endsWith('/lists.json') && init?.method === 'POST') body = { key: '/people/tester/lists/OL3L', revision: 1 };
        if (url.includes('/check-ins')) body = { status: 'ok', id: 42 };
        return { ok: true, status: 200, json: async () => body };
    });
}

/** Pads the stub past FILTER_THRESHOLD, the count at which the pane offers a filter. */
function padLists(n = 7) {
    for (let i = 0; i < n; i++) listData[`/people/tester/lists/OL1${i}L`] = { listName: `Filler ${i}`, members: [] };
}

beforeAll(() => {
    global.ResizeObserver = class {
        observe() {}
        disconnect() {}
    };
    window.matchMedia = query => ({
        matches: false,
        media: query,
        addEventListener() {},
        removeEventListener() {},
        addListener() {},
        removeListener() {}
    });
});

beforeEach(() => {
    resetListsStore();
    resetWorkEditionsCache();
    clearRecentLists();
});

afterEach(() => {
    document.body.innerHTML = '';
});

async function tick(el) {
    await new Promise(r => setTimeout(r, 0));
    await el.updateComplete;
}

async function mount(props = {}) {
    const el = new OlShelfActions();
    el.book = BOOK;
    el.userKey = '/people/tester';
    Object.assign(el, props);
    const trigger = document.createElement('button');
    trigger.slot = 'trigger';
    el.appendChild(trigger);
    document.body.appendChild(el);
    await el.updateComplete;
    // Open the popover so the panel exists.
    el.shadowRoot.querySelector('ol-popover').open = true;
    await tick(el);
    return el;
}

const q = (el, sel) => el.shadowRoot.querySelector(sel);
const qa = (el, sel) => [...el.shadowRoot.querySelectorAll(sel)];

describe('fmt', () => {
    test('interpolates %(name)s placeholders', () => {
        expect(fmt('by %(name)s', { name: 'Andy' })).toBe('by Andy');
        expect(fmt('%(count)s items', { count: 3 })).toBe('3 items');
    });
});

describe('plural labels', () => {
    const FORMS = { one: '%(count)s item', other: '%(count)s items' };

    afterEach(() => {
        document.documentElement.removeAttribute('lang');
    });

    test('picks the form for the count', () => {
        expect(plural(FORMS, 1)).toBe('%(count)s item');
        expect(plural(FORMS, 0)).toBe('%(count)s items');
        expect(plural(FORMS, 12)).toBe('%(count)s items');
    });

    test('translate resolves a plural set and interpolates it', () => {
        expect(translate({}, { itemsInList: FORMS }, 'itemsInList', { count: 1 })).toBe('1 item');
        expect(translate({}, { itemsInList: FORMS }, 'itemsInList', { count: 2 })).toBe('2 items');
        expect(translate({}, DEFAULT_LABELS, 'onLists', { count: 1 })).toBe('On 1 list');
        expect(translate({}, DEFAULT_LABELS, 'onLists', { count: 3 })).toBe('On 3 lists');
    });

    test("uses the page language's rules, and falls back to other", () => {
        // Russian: 1 → one, 3 → few, 5 → many, 21 → one.
        document.documentElement.lang = 'ru';
        const ru = { one: 'один', few: 'несколько', many: 'много', other: 'other' };
        expect(plural(ru, 1)).toBe('один');
        expect(plural(ru, 3)).toBe('несколько');
        expect(plural(ru, 5)).toBe('много');
        expect(plural(ru, 21)).toBe('один');
        // A translation that only supplies the forms it has still resolves.
        expect(plural({ other: 'x' }, 3)).toBe('x');
    });
});

describe('ol-shelf-actions shelves', () => {
    test('renders header and four shelf rows with the current one pressed', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.CURRENTLY_READING });
        expect(q(el, '.header').textContent.replace(/\s+/g, ' ').trim()).toBe('Project Hail Mary (2021)');
        const rows = qa(el, '.group.shelves .row[data-shelf]');
        expect(rows.map(r => r.getAttribute('aria-pressed'))).toEqual(['false', 'true', 'false', 'false']);
    });

    test('clicking a shelf posts it, updates optimistically, and emits state', async () => {
        stubFetch();
        const el = await mount();
        const events = [];
        el.addEventListener('ol-book-state-change', e => events.push(e.detail));
        qa(el, '.group.shelves .row[data-shelf]')[0].click();
        expect(el.shelf).toBe(SHELF.WANT_TO_READ);
        await tick(el);
        const post = calls.find(c => c.url === '/works/OL1W/bookshelves.json');
        expect(post.init.method).toBe('POST');
        expect(post.init.body.get('bookshelf_id')).toBe('1');
        expect(post.init.body.get('edition_id')).toBe('OL9M');
        expect(events).toEqual([{ key: '/works/OL1W', shelf: SHELF.WANT_TO_READ, rating: null, owned: false }]);
    });

    test('clicking the current shelf removes it', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.WANT_TO_READ });
        qa(el, '.group.shelves .row[data-shelf]')[0].click();
        expect(el.shelf).toBeNull();
        await tick(el);
        // Server toggles off when it receives the current shelf id.
        expect(calls.find(c => c.url === '/works/OL1W/bookshelves.json').init.body.get('bookshelf_id')).toBe('1');
    });

    // Clicking the shelf you are on is the way off it, so a link on this pane
    // would be a second way of doing the same thing.
    test('no shelf offers a remove link on the main pane', async () => {
        stubFetch();
        for (const shelf of [null, ...Object.values(SHELF)]) {
            expect(q(await mount({ shelf }), '.group.shelves .clear')).toBeNull();
        }
    });

    test('rolls back and toasts on failure', async () => {
        stubFetch({ failWith: 500 });
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        expect(el.shelf).toBe(SHELF.ALREADY_READ);
        await tick(el);
        expect(el.shelf).toBeNull();
        expect(document.querySelector('ol-toast')).not.toBeNull();
    });
});

describe('ol-shelf-actions rating', () => {
    test('rating posts and moves the book to Already Read', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.star')[3].click();
        expect(el.rating).toBe(4);
        expect(el.shelf).toBe(SHELF.ALREADY_READ);
        await tick(el);
        const post = calls.find(c => c.url === '/works/OL1W/ratings.json');
        expect(post.init.body.get('rating')).toBe('4');
        expect(q(el, '.stars .caption').textContent).toBe('Clear rating');
    });

    // The server only auto-shelves when it isn't overwriting an explicit
    // choice, so the optimistic update has to make the same distinction.
    test.each([
        ['an unshelved book', null, SHELF.ALREADY_READ],
        ['a Want to Read book', SHELF.WANT_TO_READ, SHELF.ALREADY_READ],
        ['a Currently Reading book', SHELF.CURRENTLY_READING, SHELF.CURRENTLY_READING],
        ['a Stopped Reading book', SHELF.STOPPED_READING, SHELF.STOPPED_READING]
    ])('rating %s leaves it on the right shelf', async (_label, shelf, expected) => {
        stubFetch();
        const el = await mount({ shelf });
        const events = [];
        el.addEventListener('ol-book-state-change', e => events.push(e.detail));
        qa(el, '.star')[3].click();
        expect(el.shelf).toBe(expected);
        await tick(el);
        expect(el.shelf).toBe(expected);
        expect(events).toEqual([{ key: '/works/OL1W', shelf: expected, rating: 4, owned: false }]);
    });

    test('clicking the current star clears the rating', async () => {
        stubFetch();
        const el = await mount({ rating: 2, shelf: SHELF.ALREADY_READ });
        qa(el, '.star')[1].click();
        expect(el.rating).toBeNull();
        await tick(el);
        expect(calls.find(c => c.url === '/works/OL1W/ratings.json').init.body.has('rating')).toBe(false);
    });
});

describe('ol-shelf-actions owned', () => {
    const ownedRow = el => q(el, '.group.owned .row');

    test('renders an unpressed owned toggle below the shelves and above the rating', async () => {
        stubFetch();
        const el = await mount();
        const row = ownedRow(el);
        expect(row).not.toBeNull();
        expect(row.getAttribute('aria-pressed')).toBe('false');
        expect(row.textContent.trim()).toBe(DEFAULT_LABELS.owned);
        // Ordering: shelves, then owned, then rating.
        const groups = qa(el, '.panel .group').map(g => g.className);
        const owned = groups.findIndex(c => c.includes('owned'));
        expect(groups.findIndex(c => c.includes('shelves'))).toBeLessThan(owned);
        expect(owned).toBeLessThan(groups.findIndex(c => c.includes('rating')));
    });

    test('shows pressed when the book is owned', async () => {
        stubFetch();
        const el = await mount({ owned: true });
        expect(ownedRow(el).getAttribute('aria-pressed')).toBe('true');
    });

    test('clicking marks owned (pinned to the edition), updates optimistically, and emits state', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ });
        const events = [];
        el.addEventListener('ol-book-state-change', e => events.push(e.detail));
        ownedRow(el).click();
        expect(el.owned).toBe(true);
        // Orthogonal: marking owned does not touch the shelf.
        expect(el.shelf).toBe(SHELF.ALREADY_READ);
        await tick(el);
        const post = calls.find(c => c.url === '/works/OL1W/owned.json');
        expect(post.init.method).toBe('POST');
        expect(post.init.body.get('owned')).toBe('true');
        expect(post.init.body.get('edition_id')).toBe('OL9M');
        expect(events).toEqual([{ key: '/works/OL1W', shelf: SHELF.ALREADY_READ, rating: null, owned: true }]);
    });

    test('clicking again removes ownership and sends no edition', async () => {
        stubFetch();
        const el = await mount({ owned: true });
        ownedRow(el).click();
        expect(el.owned).toBe(false);
        await tick(el);
        const post = calls.find(c => c.url === '/works/OL1W/owned.json');
        expect(post.init.body.get('owned')).toBe('false');
        expect(post.init.body.has('edition_id')).toBe(false);
    });

    test('with no edition in context, prompts instead of owning', async () => {
        stubFetch();
        const el = await mount({ book: { key: '/works/OL1W', title: 'No edition', firstPublishYear: 2021 } });
        ownedRow(el).click();
        expect(el.owned).toBe(false);
        await tick(el);
        expect(calls.find(c => c.url === '/works/OL1W/owned.json')).toBeUndefined();
        expect(document.querySelector('ol-toast')).not.toBeNull();
    });

    test('rolls back and toasts on failure', async () => {
        stubFetch({ failWith: 500 });
        const el = await mount();
        ownedRow(el).click();
        expect(el.owned).toBe(true);
        await tick(el);
        expect(el.owned).toBe(false);
        expect(document.querySelector('ol-toast')).not.toBeNull();
    });
});

describe('ol-shelf-actions lists pane', () => {
    test('opening the popover prefetches lists so the count shows straight away', async () => {
        stubFetch();
        const el = await mount();
        await tick(el);
        expect(calls.some(c => c.url.endsWith('/partials/MyBooksDropperLists.json'))).toBe(true);
        // The stub puts OL1W in one of the two lists.
        expect(q(el, '.group:last-child .count').textContent).toBe('On 1 list');
    });

    test('a failed prefetch stays silent and lets the pane retry', async () => {
        stubFetch({ failWith: 500 });
        const el = await mount();
        await tick(el);
        expect(getLists()).toBeNull();
        expect(q(el, '.group:last-child .count')).toBeNull();
    });

    test('opens the pane, loads lists with membership and counts', async () => {
        stubFetch();
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        expect(el._pane).toBe('lists');
        // The track is translated by one panel width per pane index, so the
        // slide is derived rather than a per-pane class.
        expect(q(el, '.track').style.transform).toMatch(/^translateX\(-33\.3/);
        expect(calls.some(c => c.url.endsWith('/partials/MyBooksDropperLists.json'))).toBe(true);
        const rows = qa(el, '.list-row');
        expect(rows.map(r => r.querySelector('.name').textContent)).toEqual(['Summer 2026', 'Sci-fi to reread']);
        // Neither row is ticked: OL2L holds the book with no edition named, so
        // it carries the label instead of the tick.
        expect(rows.map(r => r.querySelector('input').checked)).toEqual([false, false]);
        expect(rows.map(r => r.querySelector('.other-form')?.textContent ?? null)).toEqual([null, 'Already on this list']);
        expect(rows.map(r => r.querySelector('.count').textContent)).toEqual(['1', '1']);
    });

    test('filter narrows the rows', async () => {
        stubFetch();
        padLists();
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        const input = q(el, '.pane:nth-child(2) .input');
        input.value = 'sci';
        input.dispatchEvent(new Event('input'));
        await el.updateComplete;
        expect(qa(el, '.list-row')).toHaveLength(1);
        input.value = 'zzz';
        input.dispatchEvent(new Event('input'));
        await el.updateComplete;
        expect(q(el, '.empty').textContent).toBe('No lists match.');
    });

    test('toggling a checkbox adds/removes the seed', async () => {
        stubFetch();
        // OL2L holds the edition this button writes, so its row is the ticked one.
        listData['/people/tester/lists/OL2L'].members = ['/books/OL9M'];
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        const [first, second] = qa(el, '.list-row input');
        first.checked = true;
        first.dispatchEvent(new Event('change'));
        second.checked = false;
        second.dispatchEvent(new Event('change'));
        await tick(el);
        const add = calls.find(c => c.url === '/people/tester/lists/OL1L/seeds.json');
        const remove = calls.find(c => c.url === '/people/tester/lists/OL2L/seeds.json');
        expect(JSON.parse(add.init.body)).toEqual({ add: [{ key: '/books/OL9M' }] });
        expect(JSON.parse(remove.init.body)).toEqual({ remove: [{ key: '/books/OL9M' }] });
        expect(qa(el, '.list-row .count').map(c => c.textContent)).toEqual(['2', '0']);
    });

    test('toggling a checkbox announces it with ol-list-change', async () => {
        stubFetch();
        listData['/people/tester/lists/OL2L'].members = ['/books/OL9M'];
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        const seen = [];
        el.addEventListener('ol-list-change', e => seen.push(e.detail));
        const [first, second] = qa(el, '.list-row input');
        first.checked = true;
        first.dispatchEvent(new Event('change'));
        await tick(el);
        second.checked = false;
        second.dispatchEvent(new Event('change'));
        await tick(el);
        expect(seen).toEqual([
            { key: '/people/tester/lists/OL1L', name: 'Summer 2026', seedKey: '/books/OL9M', member: true },
            { key: '/people/tester/lists/OL2L', name: 'Sci-fi to reread', seedKey: '/books/OL9M', member: false }
        ]);
    });

    test('a list holding another edition says so, and takes this one too', async () => {
        stubFetch();
        // OL2L holds /books/OL8M — another edition of the same work, filed from
        // some other surface. Nothing on this button names that key.
        listData['/people/tester/lists/OL2L'].members = ['/books/OL8M'];
        workEditions = ['OL9M', 'OL8M'];
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        const [, second] = qa(el, '.list-row');
        // Unticked, because this edition is not on it — but the row says the
        // book is, so adding is a choice rather than an accident.
        expect(second.querySelector('input').checked).toBe(false);
        expect(second.querySelector('.other-form').textContent).toBe('1 other edition');
        const input = second.querySelector('input');
        input.checked = true;
        input.dispatchEvent(new Event('change'));
        await tick(el);
        const add = calls.find(c => c.url === '/people/tester/lists/OL2L/seeds.json');
        expect(JSON.parse(add.init.body)).toEqual({ add: [{ key: '/books/OL9M' }] });
        // Both editions now, which is the whole point of allowing it.
        expect(getLists()['/people/tester/lists/OL2L'].members).toEqual(['/books/OL8M', '/books/OL9M']);
        // And the label stands: ticked, it is the count of copies on the list.
        expect(qa(el, '.list-row')[1].querySelector('.other-form').textContent).toBe('1 other edition');
    });

    test('the label counts every other edition the list holds', async () => {
        stubFetch();
        listData['/people/tester/lists/OL2L'].members = ['/books/OL8M', '/books/OL7M'];
        workEditions = ['OL9M', 'OL8M', 'OL7M'];
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        expect(qa(el, '.list-row')[1].querySelector('.other-form').textContent).toBe('2 other editions');
    });

    test('unticking takes only this edition, never the one already there', async () => {
        stubFetch();
        listData['/people/tester/lists/OL2L'].members = ['/books/OL8M', '/books/OL9M'];
        workEditions = ['OL9M', 'OL8M'];
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        const [, second] = qa(el, '.list-row input');
        expect(second.checked).toBe(true);
        second.checked = false;
        second.dispatchEvent(new Event('change'));
        await tick(el);
        const remove = calls.find(c => c.url === '/people/tester/lists/OL2L/seeds.json');
        expect(JSON.parse(remove.init.body)).toEqual({ remove: [{ key: '/books/OL9M' }] });
        expect(getLists()['/people/tester/lists/OL2L'].members).toEqual(['/books/OL8M']);
    });

    test('the lists pane waits rather than show a list the book is on as bare', async () => {
        stubFetch();
        let release;
        heldEditions = new Promise(resolve => {
            release = resolve;
        });
        listData['/people/tester/lists/OL2L'].members = ['/books/OL8M'];
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        // Editions still in flight: the spinner stands in, so no row can claim
        // the book is absent when another edition of it is already there.
        expect(q(el, '.loading')).not.toBeNull();
        expect(qa(el, '.list-row input')).toHaveLength(0);
        release(['OL9M', 'OL8M']);
        await tick(el);
        expect(q(el, '.loading')).toBeNull();
        expect(qa(el, '.list-row')[1].querySelector('.other-form').textContent).toBe('1 other edition');
    });

    test('the editions are fetched once for a book, however many popovers ask', async () => {
        stubFetch();
        workEditions = ['OL9M'];
        const el = await mount();
        const sibling = await mount();
        await tick(el);
        await tick(sibling);
        const fetches = calls.filter(c => String(c.url).includes('WorkEditions'));
        expect(fetches).toHaveLength(1);
    });

    test('a book whose editions cannot be fetched still matches on what it knows', async () => {
        stubFetch();
        failEditions = true;
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        // OL2L holds the work, which this button names itself, so the pane is
        // usable and correct without the fetch.
        expect(q(el, '.loading')).toBeNull();
        // OL2L holds the work, which this button names itself, so that much is
        // still known without the fetch — only sibling editions go unseen.
        expect(qa(el, '.list-row')[1].querySelector('.other-form').textContent).toBe('Already on this list');
    });

    test('a list holding the book with no edition named says so', async () => {
        stubFetch();
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        // OL2L holds /works/OL1W: the book, no edition named. This button
        // writes an edition, so the row is unticked and labelled.
        const [, second] = qa(el, '.list-row');
        expect(second.querySelector('input').checked).toBe(false);
        expect(second.querySelector('.other-form').textContent).toBe('Already on this list');
        // It still counts as the book being on a list.
        expect(el._listCount).toBe(1);
    });

    test('ticking a list that already holds the book drops the note', async () => {
        stubFetch();
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        const input = qa(el, '.list-row')[1].querySelector('input');
        input.checked = true;
        input.dispatchEvent(new Event('change'));
        await tick(el);
        expect(qa(el, '.list-row')[1].querySelector('.other-form')).toBeNull();
    });

    test('a list with neither the book nor any edition of it is bare', async () => {
        stubFetch();
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        const [first] = qa(el, '.list-row');
        expect(first.querySelector('input').checked).toBe(false);
        expect(first.querySelector('.other-form')).toBeNull();
    });

    test('with no edition in view the work is what gets filed', async () => {
        stubFetch();
        const el = await mount({ book: { key: '/works/OL1W', title: 'Project Hail Mary' } });
        q(el, '.group:last-child .row').click();
        await tick(el);
        const [first] = qa(el, '.list-row input');
        first.checked = true;
        first.dispatchEvent(new Event('change'));
        await tick(el);
        const add = calls.find(c => c.url === '/people/tester/lists/OL1L/seeds.json');
        expect(JSON.parse(add.init.body)).toEqual({ add: [{ key: '/works/OL1W' }] });
    });

    test('create list inlines an input, posts, and prepends the new list', async () => {
        stubFetch();
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        q(el, '.lists-header ol-button:not(.back)').click();
        await el.updateComplete;
        const form = q(el, 'form.field');
        expect(form).not.toBeNull();
        form.querySelector('input').value = 'Gothic autumn';
        form.dispatchEvent(new Event('submit', { cancelable: true }));
        await tick(el);
        const post = calls.find(c => c.url === '/people/tester/lists.json');
        expect(JSON.parse(post.init.body)).toEqual({ name: 'Gothic autumn', description: '', seeds: [{ key: '/books/OL9M' }] });
        expect(el._creating).toBe(false);
        const rows = qa(el, '.list-row');
        expect(rows[0].querySelector('.name').textContent).toBe('Gothic autumn');
        expect(rows[0].querySelector('input').checked).toBe(true);
    });

    test("links to the reader's lists below the rows", async () => {
        stubFetch();
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        const link = q(el, '.lists-footer ol-button');
        expect(link.getAttribute('href')).toBe('/people/tester/lists');
        expect(link.textContent.trim()).toBe('Manage lists');
    });

    test('Escape in the lists pane goes back instead of closing', async () => {
        stubFetch();
        const el = await mount();
        q(el, '.group:last-child .row').click();
        await tick(el);
        const popover = q(el, 'ol-popover');
        popover._requestClose('escape');
        await tick(el);
        expect(popover.open).toBe(true);
        expect(el._pane).toBe('main');
        popover._requestClose('escape');
        await tick(el);
        expect(popover.open).toBe(false);
    });
});

describe('ol-shelf-actions lists pane, sized to the reader', () => {
    const openPane = async el => {
        el.shadowRoot.querySelector('.group:last-child .row').click();
        await tick(el);
    };

    test('offers no filter until there are enough lists to need one', async () => {
        stubFetch();
        const el = await mount();
        await openPane(el);
        expect(q(el, '.pane:nth-child(2) .input')).toBeNull();
        // Focus lands on the first list instead, so the pane is still workable
        // from the keyboard.
        expect(el.shadowRoot.activeElement).toBe(qa(el, '.list-row input')[0]);
    });

    test('offers one once the lists stop being scannable', async () => {
        stubFetch();
        padLists();
        const el = await mount();
        await openPane(el);
        const input = q(el, '.pane:nth-child(2) .input');
        expect(input.getAttribute('aria-label')).toBe('Filter lists…');
        expect(el.shadowRoot.activeElement).toBe(input);
    });

    test('with no lists yet, the pane is the create form', async () => {
        stubFetch();
        listData = {};
        const el = await mount();
        await openPane(el);
        expect(q(el, '.pane:nth-child(2) .caption').textContent).toBe('Create your first list');
        const form = q(el, 'form.field');
        expect(form.querySelector('.input').getAttribute('aria-label')).toBe('List name');
        expect(el.shadowRoot.activeElement).toBe(form.querySelector('.input'));
        // Nothing else competing: no filter, no rows, and no second way in.
        expect(qa(el, '.list-row')).toHaveLength(0);
        expect(q(el, '.lists-header ol-button:not(.back)')).toBeNull();
        expect(q(el, '.lists-footer')).toBeNull();
    });

    test('the first list drops the create form and leaves a row', async () => {
        stubFetch();
        listData = {};
        const el = await mount();
        await openPane(el);
        const form = q(el, 'form.field');
        form.querySelector('input').value = 'Gothic autumn';
        form.dispatchEvent(new Event('submit', { cancelable: true }));
        await tick(el);
        expect(q(el, '.pane:nth-child(2) .caption')).toBeNull();
        expect(q(el, 'form.field')).toBeNull();
        expect(qa(el, '.list-row .name').map(n => n.textContent)).toEqual(['Gothic autumn']);
        // A list to go and see now, so the way to the lists appears, quietly.
        expect(q(el, '.lists-footer ol-button').getAttribute('href')).toBe('/people/tester/lists');
        expect(document.querySelector('ol-toast')).toBeNull();
    });

    test('Escape out of that form leaves the pane, not the form', async () => {
        stubFetch();
        listData = {};
        const el = await mount();
        await openPane(el);
        q(el, 'form.field .input').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
        await tick(el);
        expect(el._pane).toBe('main');
        expect(q(el, 'ol-popover').open).toBe(true);
    });
});

describe('ol-shelf-actions shared lists', () => {
    async function createList(el, name) {
        q(el, '.group:last-child .row').click();
        await tick(el);
        q(el, '.lists-header ol-button:not(.back)').click();
        await el.updateComplete;
        const form = q(el, 'form.field');
        form.querySelector('input').value = name;
        form.dispatchEvent(new Event('submit', { cancelable: true }));
        await tick(el);
    }

    test('creating a list announces it with ol-list-created', async () => {
        stubFetch();
        const el = await mount();
        const seen = [];
        document.addEventListener('ol-list-created', e => seen.push(e), { once: true });
        await createList(el, 'Gothic autumn');
        expect(seen).toHaveLength(1);
        expect(seen[0].detail).toEqual({ key: '/people/tester/lists/OL3L', name: 'Gothic autumn', seedKey: '/books/OL9M' });
    });

    test('a sibling popover picks up the new list without refetching', async () => {
        stubFetch();
        const el = await mount();
        const sibling = await mount({ book: { ...BOOK, key: '/works/OL2W', editionKey: 'OL8M' } });
        await tick(sibling);
        const fetches = () => calls.filter(c => c.url.endsWith('/partials/MyBooksDropperLists.json')).length;
        const before = fetches();
        await createList(el, 'Gothic autumn');
        // The sibling reads the shared store, so the new list is already there.
        sibling.shadowRoot.querySelector('.group:last-child .row').click();
        await tick(sibling);
        const firstRow = qa(sibling, '.list-row')[0];
        expect(firstRow.querySelector('.name').textContent).toBe('Gothic autumn');
        // Unchecked for the sibling: only the creator's seed is on the list.
        expect(firstRow.querySelector('input').checked).toBe(false);
        expect(fetches()).toBe(before);
    });
});

describe('recent lists store', () => {
    test('keeps the lists per user, most recent first, three at most', () => {
        ['/l/1', '/l/2', '/l/3', '/l/4'].forEach((key, i) => noteListUsed('/people/a', key, `L${i + 1}`));
        noteListUsed('/people/b', '/l/9', 'Theirs');
        expect(getRecentLists('/people/a').map(r => r.key)).toEqual(['/l/4', '/l/3', '/l/2']);
        expect(getRecentLists('/people/b')).toEqual([{ key: '/l/9', name: 'Theirs' }]);
    });

    test('using a list again moves it up rather than repeating it', () => {
        noteListUsed('/people/a', '/l/1', 'One');
        noteListUsed('/people/a', '/l/2', 'Two');
        noteListUsed('/people/a', '/l/1', 'One');
        expect(getRecentLists('/people/a').map(r => r.key)).toEqual(['/l/1', '/l/2']);
    });

    test('forgets lists last used too long ago to still be a session', () => {
        const stale = Date.now() - 30 * 24 * 60 * 60 * 1000;
        window.localStorage.setItem('ol.recentLists', JSON.stringify({ '/people/a': [{ key: '/l/1', name: 'Old', ts: stale }] }));
        expect(getRecentLists('/people/a')).toEqual([]);
    });
});

describe('ol-shelf-actions recent lists', () => {
    const openPane = async el => {
        el.shadowRoot.querySelector('.group:last-child .row').click();
        await tick(el);
    };

    const names = (el, sel = '.list-row .name') => qa(el, sel).map(n => n.textContent);

    async function reopen(el) {
        const popover = q(el, 'ol-popover');
        popover.open = false;
        await tick(el);
        popover.open = true;
        await tick(el);
    }

    async function toggle(el, index, checked) {
        const input = qa(el, '.list-row input')[index];
        input.checked = checked;
        input.dispatchEvent(new Event('change'));
        await tick(el);
    }

    test('a used list moves to the front of the store, but never under the open pane', async () => {
        stubFetch();
        const el = await mount();
        await openPane(el);
        await toggle(el, 1, false);
        // The store matches what a reload would show — the server sorts by
        // last_modified, and the write we just made bumped it.
        expect(Object.keys(getLists())[0]).toBe('/people/tester/lists/OL2L');
        // The pane keeps the order it opened with, so no row moves mid-session.
        expect(names(el)).toEqual(['Summer 2026', 'Sci-fi to reread']);
        await reopen(el);
        await openPane(el);
        expect(names(el)).toEqual(['Sci-fi to reread', 'Summer 2026']);
    });

    test('the next book offers the last list used, one tap away', async () => {
        stubFetch();
        const el = await mount();
        await openPane(el);
        await toggle(el, 0, true);

        const next = await mount({ book: { ...BOOK, key: '/works/OL2W', editionKey: 'OL8M' } });
        await tick(next);
        const shortcut = q(next, '.row.shortcut');
        expect(shortcut.querySelector('.label').textContent).toBe('Summer 2026');
        expect(shortcut.getAttribute('aria-pressed')).toBe('false');

        shortcut.click();
        await tick(next);
        const post = calls.filter(c => c.url === '/people/tester/lists/OL1L/seeds.json').pop();
        expect(JSON.parse(post.init.body)).toEqual({ add: [{ key: '/books/OL8M' }] });
        expect(q(next, '.row.shortcut').getAttribute('aria-pressed')).toBe('true');
    });

    test('the shortcut renders from the remembered name, so the panel never grows a row mid-open', async () => {
        noteListUsed('/people/tester', '/people/tester/lists/OL1L', 'Summer 2026');
        stubFetch();
        global.fetch = vi.fn(() => new Promise(() => {})); // lists never arrive
        const el = await mount();
        expect(getLists()).toBeNull();
        expect(q(el, '.row.shortcut .label').textContent).toBe('Summer 2026');
    });

    // No visible heading: the icon says what a tap does, and the group's name
    // is for screen readers, who don't see the rows sit under Add to list.
    test('the shortcuts lead with plus or check and are named for screen readers', async () => {
        noteListUsed('/people/tester', '/people/tester/lists/OL1L', 'Summer 2026');
        noteListUsed('/people/tester', '/people/tester/lists/OL2L', 'Sci-fi to reread');
        stubFetch();
        listData['/people/tester/lists/OL2L'].members = ['/books/OL9M'];
        const el = await mount();
        await tick(el);
        expect(q(el, '.shortcuts').getAttribute('aria-label')).toBe('Recently used');
        expect(qa(el, '.row.shortcut .label').map(n => n.textContent)).toEqual(['Sci-fi to reread', 'Summer 2026']);
        expect(qa(el, '.row.shortcut').map(r => [r.getAttribute('aria-pressed'), r.querySelector('ol-icon').getAttribute('name')])).toEqual([
            ['true', 'check'],
            ['false', 'plus']
        ]);
    });

    test('offers two recent lists at most, the store keeping a third for the pane', async () => {
        stubFetch();
        listData['/people/tester/lists/OL3L'] = { listName: 'List 3', members: [] };
        ['OL1L', 'OL2L', 'OL3L'].forEach(id => noteListUsed('/people/tester', `/people/tester/lists/${id}`, id));
        const el = await mount();
        await tick(el);
        expect(qa(el, '.row.shortcut .label').map(n => n.textContent)).toEqual(['List 3', 'Sci-fi to reread']);
    });

    test('no recent lists, no shortcuts group', async () => {
        stubFetch();
        const el = await mount();
        await tick(el);
        expect(q(el, '.shortcuts')).toBeNull();
    });

    test('a remembered list that has since gone takes its row with it', async () => {
        noteListUsed('/people/tester', '/people/tester/lists/OL9L', 'Deleted');
        stubFetch();
        const el = await mount();
        await tick(el);
        expect(q(el, '.shortcuts')).toBeNull();

        // With a live one beside it, only the gone row is dropped.
        noteListUsed('/people/tester', '/people/tester/lists/OL1L', 'Summer 2026');
        const next = await mount();
        await tick(next);
        expect(qa(next, '.row.shortcut .label').map(n => n.textContent)).toEqual(['Summer 2026']);
    });

    test('pins the recent lists above the rest once there are enough to scroll', async () => {
        stubFetch();
        [3, 4, 5, 6].forEach(n => {
            listData[`/people/tester/lists/OL${n}L`] = { listName: `List ${n}`, members: [] };
        });
        noteListUsed('/people/tester', '/people/tester/lists/OL5L', 'List 5');
        // A book on none of them, so recency is the only thing pinning rows.
        const el = await mount({ book: { ...BOOK, key: '/works/OL8W' } });
        await openPane(el);
        const groups = qa(el, '.group-lists');
        expect(groups.map(g => g.getAttribute('aria-label'))).toEqual(['Recently used', 'Other lists']);
        expect([...groups[0].querySelectorAll('.name')].map(n => n.textContent)).toEqual(['List 5']);
        // Pinned rows are hoisted, not copied.
        expect([...groups[1].querySelectorAll('.name')].map(n => n.textContent)).not.toContain('List 5');
    });

    test('pins the lists the book is on above the recent ones', async () => {
        stubFetch();
        [3, 4, 5, 6].forEach(n => {
            listData[`/people/tester/lists/OL${n}L`] = { listName: `List ${n}`, members: [] };
        });
        listData['/people/tester/lists/OL6L'].members = [BOOK.key];
        noteListUsed('/people/tester', '/people/tester/lists/OL5L', 'List 5');
        const el = await mount();
        await openPane(el);
        const groups = qa(el, '.group-lists');
        expect(groups.map(g => g.getAttribute('aria-label'))).toEqual(['On this book and recently used', 'Other lists']);
        // Members first, in store order, then the recents that are not members.
        expect([...groups[0].querySelectorAll('.name')].map(n => n.textContent)).toEqual(['Sci-fi to reread', 'List 6', 'List 5']);
        expect([...groups[1].querySelectorAll('.name')].map(n => n.textContent)).toEqual(['Summer 2026', 'List 3', 'List 4']);
    });

    test('a list the book is on is pinned once, even when it is also recent', async () => {
        stubFetch();
        [3, 4, 5, 6].forEach(n => {
            listData[`/people/tester/lists/OL${n}L`] = { listName: `List ${n}`, members: [] };
        });
        noteListUsed('/people/tester', '/people/tester/lists/OL2L', 'Sci-fi to reread');
        const el = await mount();
        await openPane(el);
        expect(names(el).filter(n => n === 'Sci-fi to reread')).toHaveLength(1);
    });

    test('ticking a box leaves the row where it is until the pane is reopened', async () => {
        stubFetch();
        [3, 4, 5, 6].forEach(n => {
            listData[`/people/tester/lists/OL${n}L`] = { listName: `List ${n}`, members: [] };
        });
        const el = await mount();
        await openPane(el);
        const before = names(el);
        expect(before[0]).toBe('Sci-fi to reread');
        // Add the book to the last list: it stays put for this open...
        await toggle(el, before.length - 1, true);
        expect(names(el)).toEqual(before);
        // ...and is pinned next time, where it no longer moves under a cursor.
        await reopen(el);
        await openPane(el);
        expect(names(el).slice(0, 2).sort()).toEqual([before[before.length - 1], 'Sci-fi to reread'].sort());
    });

    test('leaves a short list of lists alone', async () => {
        noteListUsed('/people/tester', '/people/tester/lists/OL2L', 'Sci-fi to reread');
        stubFetch();
        const el = await mount();
        await openPane(el);
        expect(qa(el, '.group-lists')).toHaveLength(0);
        expect(q(el, '.pane:nth-child(2) .input')).toBeNull();
        expect(names(el)).toEqual(['Summer 2026', 'Sci-fi to reread']);
    });

    test('Enter toggles the first filtered row and says which', async () => {
        stubFetch();
        padLists();
        const el = await mount();
        await openPane(el);
        const input = q(el, '.pane:nth-child(2) .input');
        // Nothing typed, nothing to commit to.
        expect(q(el, '.list-row.target')).toBeNull();

        input.value = 'summer';
        input.dispatchEvent(new Event('input'));
        await el.updateComplete;
        expect(q(el, '.list-row.target .name').textContent).toBe('Summer 2026');

        input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', cancelable: true }));
        await tick(el);
        const post = calls.find(c => c.url === '/people/tester/lists/OL1L/seeds.json');
        expect(JSON.parse(post.init.body)).toEqual({ add: [{ key: '/books/OL9M' }] });
        expect(q(el, '.sr-only').textContent).toBe('Added to Summer 2026');
        // The filter stays put: the row it matched is right there, now checked.
        expect(input.value).toBe('summer');
    });
});

describe('ol-shelf-actions hide-rating', () => {
    test('drops the stars but keeps shelves and lists', async () => {
        stubFetch();
        const el = await mount({ hideRating: true });
        expect(q(el, '.group.rating')).toBeNull();
        expect(qa(el, '.group.shelves .row[data-shelf]')).toHaveLength(4);
        expect(q(el, '.group.lists-entry')).not.toBeNull();
    });

    test('renders the stars by default', async () => {
        stubFetch();
        const el = await mount();
        expect(q(el, '.group.rating')).not.toBeNull();
    });
});

describe('ol-shelf-actions stars elsewhere', () => {
    // jsdom does no layout, so the form says whether it is visible.
    function starForm(workKey, visible) {
        const form = document.createElement('form');
        form.className = 'star-rating-form';
        form.dataset.workKey = workKey;
        form.checkVisibility = () => visible;
        document.body.appendChild(form);
        return form;
    }

    test('drops the stars while a visible star form for the book is on the page', async () => {
        stubFetch();
        starForm(BOOK.key, true);
        const el = await mount();
        expect(q(el, '.group.rating')).toBeNull();
        expect(qa(el, '.group.shelves .row[data-shelf]')).toHaveLength(4);
    });

    test('keeps the stars when that form is hidden, or is for another book', async () => {
        stubFetch();
        starForm(BOOK.key, false);
        starForm('/works/OL2W', true);
        const el = await mount();
        expect(q(el, '.group.rating')).not.toBeNull();
    });

    test('checks again on the next open, so a layout toggle is honoured', async () => {
        stubFetch();
        const form = starForm(BOOK.key, true);
        const el = await mount();
        expect(q(el, '.group.rating')).toBeNull();
        form.checkVisibility = () => false;
        el.open();
        await tick(el);
        expect(q(el, '.group.rating')).not.toBeNull();
    });
});

describe('ol-shelf-actions pending', () => {
    // Posting the shelf a book is already on removes it, so a click before the
    // state is known could undo a save. Held, not disabled: disabling the
    // focused row would drop focus.
    test('marks the shelf and rating groups busy and ignores their clicks', async () => {
        stubFetch();
        const el = await mount({ pending: true });
        expect(q(el, '.group.shelves').getAttribute('aria-busy')).toBe('true');
        expect(q(el, '.group.rating').getAttribute('aria-busy')).toBe('true');
        qa(el, '.group.shelves .row[data-shelf]')[0].click();
        qa(el, '.star')[3].click();
        await tick(el);
        expect(el.shelf).toBeNull();
        expect(el.rating).toBeNull();
        expect(calls.filter(c => c.url.startsWith('/works/'))).toHaveLength(0);
    });

    test('lets go once the state arrives', async () => {
        stubFetch();
        const el = await mount({ pending: true });
        el.pending = false;
        el.shelf = SHELF.CURRENTLY_READING;
        await el.updateComplete;
        expect(q(el, '.group.shelves').getAttribute('aria-busy')).toBe('false');
        expect(qa(el, '.group.shelves .row[data-shelf]')[1].getAttribute('aria-pressed')).toBe('true');
        qa(el, '.group.shelves .row[data-shelf]')[0].click();
        await tick(el);
        expect(el.shelf).toBe(SHELF.WANT_TO_READ);
    });
});

describe('ol-shelf-actions rejected writes', () => {
    // bookshelves.json answers a rejected write with 200 and an `error` key,
    // so a status-only check would let the optimistic update stand.
    test('a 200 carrying `error` rolls the shelf back', async () => {
        stubFetch();
        global.fetch = vi.fn(async (url, init) => {
            calls.push({ url, init });
            return { ok: true, status: 200, json: async () => ({ error: 'Invalid bookshelf' }) };
        });
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[0].click();
        await tick(el);
        expect(el.shelf).toBeNull();
    });

    // A rating moves two properties, so rolling back the rating alone would
    // leave the book on a shelf it was never put on.
    test('a rejected rating rolls back the shelf it implied too', async () => {
        stubFetch({ failWith: 500 });
        const el = await mount({ shelf: SHELF.WANT_TO_READ });
        qa(el, '.star')[3].click();
        expect(el.shelf).toBe(SHELF.ALREADY_READ);
        await tick(el);
        expect(el.rating).toBeNull();
        expect(el.shelf).toBe(SHELF.WANT_TO_READ);
    });

    test('a second write while one is in flight is dropped', async () => {
        stubFetch();
        let land;
        global.fetch = vi.fn((url, init) => {
            calls.push({ url, init });
            return new Promise(resolve => {
                land = () => resolve({ ok: true, status: 200, json: async () => ({}) });
            });
        });
        const el = await mount();

        // Both land before the re-render that disables the stars, so the guard
        // is what stops the second one.
        qa(el, '.star')[2].click();
        qa(el, '.star')[4].click();
        await tick(el);

        expect(calls.filter(c => c.url === '/works/OL1W/ratings.json')).toHaveLength(1);
        expect(el.rating).toBe(3);
        land();
    });
});

const checkInWrites = () => calls.filter(c => c.url.includes('/check-ins'));
const checkInPane = el => el.shadowRoot.querySelectorAll('.pane')[2];
const paneRows = el => [...checkInPane(el).querySelectorAll('.dates .row')];
const yearRows = el => [...checkInPane(el).querySelectorAll('.row.year')];
const otherDateRow = el => checkInPane(el).querySelector('.row.date-toggle');
const removeDateRow = el => checkInPane(el).querySelector('.row.remove-date');
const todayRow = el => checkInPane(el).querySelector('.row.today');
const skipRow = el => checkInPane(el).querySelector('.row.skip');
const dateLink = el => el.shadowRoot.querySelector('.group.shelves .date-link');

describe('quickYears', () => {
    test('one year once the new year has bedded in', () => {
        expect(quickYears(new Date(2026, 7, 22))).toEqual([2026]);
    });

    test('the year just gone stays on offer for the first 30 days', () => {
        expect(quickYears(new Date(2026, 0, 25))).toEqual([2026, 2025]);
        expect(quickYears(new Date(2026, 0, 1))).toEqual([2026, 2025]);
    });

    test('and drops off after them', () => {
        expect(quickYears(new Date(2026, 0, 31))).toEqual([2026]);
    });
});

describe('ol-shelf-actions check-in pane', () => {
    test('marking a book read slides the date question in', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        await tick(el);
        expect(el._pane).toBe('checkIn');
        expect(paneRows(el).map(r => r.textContent.trim())).toEqual(['Skip', 'Today', ...quickYears().map(y => `In ${y}`), 'Other date']);
    });

    // Otherwise "Add date" flashes up for the round trip, just before the pane slides over it.
    test('the date half stays hidden while the shelf saves on the way to the pane', async () => {
        stubFetch();
        let release;
        const stub = global.fetch;
        global.fetch = vi.fn((url, init) =>
            String(url).endsWith('/bookshelves.json')
                ? new Promise(resolve => {
                      release = () => resolve(stub(url, init));
                  })
                : stub(url, init)
        );
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        await el.updateComplete;
        expect(el.shelf).toBe(SHELF.ALREADY_READ);
        expect(el._pane).toBe('main');
        expect(dateLink(el)).toBeNull();
        release();
        await tick(el);
        expect(el._pane).toBe('checkIn');
        // Back on the main pane, the prompt is where it belongs.
        skipRow(el).click();
        await tick(el);
        expect(dateLink(el)).not.toBeNull();
    });

    test('Skip keeps the shelf, writes no date, and slides back', async () => {
        stubFetch();
        const el = await mount();
        const alreadyRead = qa(el, '.group.shelves .row[data-shelf]')[2];
        alreadyRead.click();
        await tick(el);
        // Focus lands on an answer, not on declining one.
        expect(el.shadowRoot.activeElement).toBe(todayRow(el));
        skipRow(el).click();
        await tick(el);
        expect(el._pane).toBe('main');
        expect(el.shelf).toBe(SHELF.ALREADY_READ);
        expect(checkInWrites()).toHaveLength(0);
        expect(el.shadowRoot.activeElement).toBe(alreadyRead);
    });

    // With a date, Skip would read as clearing it; Back keeps it.
    test('Skip is not offered once a date is recorded', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2025' });
        dateLink(el).click();
        await tick(el);
        expect(skipRow(el)).toBeNull();
    });

    test('the other three shelves do not', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[1].click();
        await tick(el);
        expect(el._pane).toBe('main');
    });

    // Toggle parity with the other three: the shelf half comes off in one click.
    test('Already Read toggles off like any other shelf', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2025', eventId: 12 });
        const alreadyRead = qa(el, '.group.shelves .row[data-shelf]')[2];
        alreadyRead.click();
        await tick(el);
        expect(el._pane).toBe('main');
        expect(el.shelf).toBeNull();
        expect(el.readDate).toBeNull();
        expect(calls.find(c => c.url === '/works/OL1W/bookshelves.json').init.body.get('bookshelf_id')).toBe('3');
        // Same element: the row was not re-rendered out from under focus.
        expect(qa(el, '.group.shelves .row[data-shelf]')[2]).toBe(alreadyRead);
    });

    test('the date half opens the pane to amend the date, and changes no shelf', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ });
        dateLink(el).click();
        await tick(el);
        expect(el._pane).toBe('checkIn');
        expect(calls.find(c => c.url === '/works/OL1W/bookshelves.json')).toBeUndefined();
    });

    test('Back from an amend returns focus to the date half', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2025' });
        dateLink(el).click();
        await tick(el);
        checkInPane(el).querySelector('.back').click();
        await tick(el);
        expect(el.shadowRoot.activeElement).toBe(dateLink(el));
    });

    test('rating a book does not, even though the server moves it to Already Read', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.star')[3].click();
        await tick(el);
        expect(el.shelf).toBe(SHELF.ALREADY_READ);
        expect(el._pane).toBe('main');
    });

    test('a failed shelf write asks nothing', async () => {
        stubFetch({ failWith: 500 });
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        await tick(el);
        expect(el._pane).toBe('main');
    });

    test('the date already given rides on the date half', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2026' });
        expect(dateLink(el).querySelector('.count').textContent).toBe('2026');
        expect(dateLink(el).getAttribute('aria-label')).toBe('Finished 2026');
        // The chevron sits on the half that only navigates; the shelf half has no
        // check, since the date half takes its place and the pressed color marks it.
        expect(dateLink(el).querySelector('.trail').getAttribute('name')).toBe('chevron-right');
        expect(qa(el, '.group.shelves .row[data-shelf]')[2].querySelector('.trail')).toBeNull();
    });

    test('with no date yet, the date half offers to add one', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ });
        expect(dateLink(el).querySelector('.count.hint').textContent).toBe('Add date');
        expect(dateLink(el).hasAttribute('aria-label')).toBe(false);
    });

    test('a partial date shows only what is known', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2026-08' });
        expect(dateLink(el).querySelector('.count').textContent).toBe('Aug 2026');
    });

    // The server keeps check-ins through a shelf move (only coming off the
    // shelves deletes them), so the date outlives the shelf it was given on.
    test('but not once the book has moved to another shelf', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.CURRENTLY_READING, readDate: '2026' });
        // Nor the hint: off the shelf, there is no read to date.
        expect(dateLink(el)).toBeNull();
        // The popover has not forgotten it; the date half returns with the shelf.
        expect(el.readDate).toBe('2026');
    });

    test('amending a date edits the same check-in rather than adding one', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2025', eventId: 12 });
        const events = [];
        el.addEventListener('ol-book-check-in', e => events.push(e.detail));
        dateLink(el).click();
        await tick(el);
        yearRows(el)[0].click();
        await tick(el);
        const body = JSON.parse(checkInWrites()[0].init.body);
        expect(body.event_id).toBe(12);
        expect(events).toEqual([{ key: '/works/OL1W', date: String(new Date().getFullYear()), eventId: 42 }]);
    });

    test('Today posts a full date', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        await tick(el);
        todayRow(el).click();
        await tick(el);
        const now = new Date();
        expect(JSON.parse(checkInWrites()[0].init.body)).toEqual({
            event_type: 3,
            year: now.getFullYear(),
            month: now.getMonth() + 1,
            day: now.getDate(),
            edition_key: 'OL9M',
            event_id: null
        });
        expect(el._pane).toBe('main');
    });

    test('this year posts a year on its own', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        await tick(el);
        yearRows(el)[0].click();
        await tick(el);
        const body = JSON.parse(checkInWrites()[0].init.body);
        expect(body.year).toBe(new Date().getFullYear());
        expect(body.month).toBeNull();
        expect(body.day).toBeNull();
    });

    test('other date reveals the selects, month and day gated in turn', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        await tick(el);
        otherDateRow(el).click();
        await tick(el);

        const selects = () => [...checkInPane(el).querySelectorAll('.select')];
        expect(selects()).toHaveLength(3);
        // Disclosed under the row, not in place of it: the one-tap answers
        // stay on screen.
        expect(paneRows(el)).toHaveLength(3 + yearRows(el).length);
        expect(selects()[1].disabled).toBe(true);
        expect(selects()[2].disabled).toBe(true);

        el._setDatePart('year', '2024');
        await tick(el);
        expect(selects()[1].disabled).toBe(false);
        expect(selects()[2].disabled).toBe(true);

        el._setDatePart('month', '2');
        await tick(el);
        expect(selects()[2].disabled).toBe(false);
        // 2024 is a leap year, so February has to offer the 29th.
        expect(selects()[2].querySelectorAll('option')).toHaveLength(30);
    });

    // The pane is as often amending a date as asking for one, so it has to show
    // what it already holds — otherwise three unmarked rows read as unanswered.
    describe('a date already recorded', () => {
        const pad = n => String(n).padStart(2, '0');
        const now = new Date();
        const today = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;

        const openPane = async readDate => {
            stubFetch();
            const el = await mount({ shelf: SHELF.ALREADY_READ, readDate });
            dateLink(el).click();
            await tick(el);
            return el;
        };
        const marked = el =>
            paneRows(el)
                .filter(r => r.getAttribute('aria-pressed') === 'true')
                .map(r => r.querySelector('.label').textContent);

        test("today's date marks Today", async () => {
            expect(marked(await openPane(today))).toEqual(['Today']);
        });

        test('a bare current year marks that year', async () => {
            expect(marked(await openPane(String(now.getFullYear())))).toEqual([`In ${now.getFullYear()}`]);
        });

        test('anything else marks Other date and shows the date on the row', async () => {
            const el = await openPane('1998-03-14');
            expect(marked(el)).toEqual(['Other date']);
            expect(q(el, '.date-toggle .count').textContent).toBe('Mar 14, 1998');
        });

        test('no date marks nothing', async () => {
            expect(marked(await openPane(null))).toEqual([]);
        });

        // A date the shortcuts cannot express is invisible behind a collapsed
        // row, so the pane opens on it.
        test('a date no shortcut can express opens the selects, seeded', async () => {
            const el = await openPane('1998-03-14');
            expect(el._pickingDate).toBe(true);
            expect(qa(el, '.select').map(s => s.value)).toEqual(['1998', '3', '14']);
        });

        test('a partial date seeds only the parts it knows', async () => {
            const el = await openPane('1998-03');
            expect(qa(el, '.select').map(s => s.value)).toEqual(['1998', '3', '']);
        });

        test('a date a shortcut covers leaves them closed', async () => {
            expect((await openPane(today))._pickingDate).toBe(false);
            expect((await openPane(String(now.getFullYear())))._pickingDate).toBe(false);
        });

        // Lit commits a select's own bindings before its children, so seeding
        // through the select's .value silently dropped; the selection rides on
        // each option instead. Clearing has to survive the same round trip.
        test('clearing the year blanks the selects it gated', async () => {
            const el = await openPane('1998-03-14');
            el._setDatePart('year', '');
            await tick(el);
            expect(qa(el, '.select').map(s => s.value)).toEqual(['', '', '']);
        });
    });

    test('other date is a disclosure, so pressing it again closes the selects', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        await tick(el);

        const toggle = () => checkInPane(el).querySelector('.date-toggle');
        // A down chevron, not a right one: nothing is being navigated to.
        expect(toggle().querySelector('.trail').getAttribute('name')).toBe('chevron-down');
        expect(toggle().getAttribute('aria-expanded')).toBe('false');

        toggle().click();
        await tick(el);
        expect(toggle().getAttribute('aria-expanded')).toBe('true');

        toggle().click();
        await tick(el);
        expect(toggle().getAttribute('aria-expanded')).toBe('false');
        expect(checkInPane(el).querySelectorAll('.select')).toHaveLength(0);
        // Closing the fields stays on the pane rather than backing out of it.
        expect(el._pane).toBe('checkIn');
    });

    test('Today still answers while the selects are open', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        await tick(el);
        otherDateRow(el).click();
        await tick(el);
        todayRow(el).click();
        await tick(el);
        expect(JSON.parse(checkInWrites()[0].init.body).day).toBe(new Date().getDate());
    });

    test('clearing the year clears what it gated', async () => {
        stubFetch();
        const el = await mount();
        el._setDatePart('year', '2024');
        el._setDatePart('month', '6');
        el._setDatePart('day', '15');
        el._setDatePart('year', '');
        expect(el._date).toEqual({ year: '', month: '', day: '' });
    });

    test('a partial date saves as a partial date', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        await tick(el);
        otherDateRow(el).click();
        await tick(el);
        el._setDatePart('year', '2024');
        el._setDatePart('month', '6');
        await tick(el);
        checkInPane(el)
            .querySelector('form')
            .dispatchEvent(new Event('submit', { cancelable: true }));
        await tick(el);
        const body = JSON.parse(checkInWrites()[0].init.body);
        expect([body.year, body.month, body.day]).toEqual([2024, 6, null]);
    });

    // Coming off Already Read takes the date with it: the server deletes the
    // book's check-ins along with the shelving.
    describe('taking the book off Already Read', () => {
        const offShelf = async el => {
            qa(el, '.group.shelves .row[data-shelf]')[2].click();
            await tick(el);
        };

        test('clears the date without a DELETE of its own', async () => {
            stubFetch();
            const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2025', eventId: 12 });
            await offShelf(el);
            expect(el.shelf).toBeNull();
            expect(el.readDate).toBeNull();
            expect(el.eventId).toBeNull();
            expect(checkInWrites()).toHaveLength(0);
        });

        test('so the next check-in adds an event instead of amending the deleted one', async () => {
            stubFetch();
            const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2025', eventId: 12 });
            await offShelf(el);
            await offShelf(el); // back on, which asks for the date
            yearRows(el)[0].click();
            await tick(el);
            expect(JSON.parse(checkInWrites()[0].init.body).event_id).toBeNull();
        });

        test('a failed removal puts the book and its date back', async () => {
            stubFetch({ failWith: 500 });
            const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2025', eventId: 12 });
            await offShelf(el);
            expect(el.shelf).toBe(SHELF.ALREADY_READ);
            expect(el.readDate).toBe('2025');
            expect(el.eventId).toBe(12);
        });
    });

    describe('Remove date', () => {
        const openPane = async (props = {}) => {
            const el = await mount({ shelf: SHELF.ALREADY_READ, ...props });
            dateLink(el).click();
            await tick(el);
            return el;
        };

        test('is offered only when there is a date to remove', async () => {
            stubFetch();
            expect(removeDateRow(await openPane())).toBeNull();
            expect(removeDateRow(await openPane({ readDate: '2025', eventId: 12 }))).not.toBeNull();
        });

        test('deletes the check-in, keeps the shelf and slides back', async () => {
            stubFetch();
            const el = await openPane({ readDate: '2025', eventId: 12 });
            const events = [];
            el.addEventListener('ol-book-check-in', e => events.push(e.detail));
            removeDateRow(el).click();
            await tick(el);

            expect(checkInWrites()).toHaveLength(1);
            expect(checkInWrites()[0].url).toBe('/check-ins/12');
            expect(checkInWrites()[0].init.method).toBe('DELETE');
            expect(calls.find(c => c.url === '/works/OL1W/bookshelves.json')).toBeUndefined();
            expect(el.shelf).toBe(SHELF.ALREADY_READ);
            expect(el.readDate).toBeNull();
            expect(el.eventId).toBeNull();
            expect(el._pane).toBe('main');
            expect(events).toEqual([{ key: '/works/OL1W', date: null, eventId: null }]);
        });

        test('so the next check-in adds an event instead of amending the deleted one', async () => {
            stubFetch();
            const el = await openPane({ readDate: '2025', eventId: 12 });
            removeDateRow(el).click();
            await tick(el);
            qa(el, '.group.shelves .row[data-shelf]')[2].click();
            await tick(el);
            yearRows(el)[0].click();
            await tick(el);
            expect(JSON.parse(checkInWrites()[1].init.body).event_id).toBeNull();
        });

        test('a failed delete keeps the date', async () => {
            stubFetch({ failWith: 500 });
            const el = await openPane({ readDate: '2025', eventId: 12 });
            removeDateRow(el).click();
            await tick(el);
            expect(el.readDate).toBe('2025');
            expect(el.eventId).toBe(12);
            expect(el._pane).toBe('checkIn');
        });
    });

    test('a removal made outside the popover drops it too', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2025', eventId: 12 });
        // What the split button's main click does, applied by the surface.
        el.shelf = null;
        await tick(el);
        expect(el.readDate).toBeNull();
        expect(el.eventId).toBeNull();
    });

    test('Escape from the pane goes back rather than closing', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[2].click();
        await tick(el);
        const event = new CustomEvent('ol-popover-close', { detail: { reason: 'escape' }, cancelable: true });
        q(el, 'ol-popover').dispatchEvent(event);
        await tick(el);
        expect(event.defaultPrevented).toBe(true);
        expect(el._pane).toBe('main');
    });

    // The old prompt and form reported under these names; the dashboards
    // built on them must keep counting when the same answers move in here.
    describe('analytics', () => {
        const events = () => window._paq.filter(e => e[0] === 'trackEvent' && String(e[1]).startsWith('CheckIn')).map(e => e.slice(1));

        beforeEach(() => {
            window._paq = [];
        });
        afterEach(() => {
            delete window._paq;
        });

        // On the shelf already, the date half opens it; otherwise marking the book read does.
        const openPane = async props => {
            stubFetch();
            const el = await mount(props);
            (props?.shelf === SHELF.ALREADY_READ ? dateLink(el) : qa(el, '.group.shelves .row[data-shelf]')[2]).click();
            await tick(el);
            return el;
        };

        // Marking a book read asks the question unbidden: that is the
        // impression the answers below are measured against.
        test('the prompt reports itself shown when it follows a shelf change', async () => {
            await openPane();
            expect(events()).toEqual([['CheckInPrompt', 'Shown']]);
        });

        test("Today is the prompt's SetDateToday", async () => {
            const el = await openPane();
            todayRow(el).click();
            await tick(el);
            expect(events()).toEqual([
                ['CheckInPrompt', 'Shown'],
                ['CheckInPrompt', 'SetDateToday']
            ]);
        });

        test("a quick year is the prompt's SetDateCurrentYear", async () => {
            const el = await openPane();
            yearRows(el)[0].click();
            await tick(el);
            expect(events()).toEqual([
                ['CheckInPrompt', 'Shown'],
                ['CheckInPrompt', 'SetDateCurrentYear']
            ]);
        });

        test("opening the fields is the prompt's Other; saving them is the form's submit", async () => {
            const el = await openPane();
            otherDateRow(el).click();
            await tick(el);
            expect(events()).toEqual([
                ['CheckInPrompt', 'Shown'],
                ['CheckInPrompt', 'SetDateCustom']
            ]);
            el._setDatePart('year', '2024');
            await tick(el);
            checkInPane(el)
                .querySelector('form')
                .dispatchEvent(new Event('submit', { cancelable: true }));
            await tick(el);
            expect(events()).toEqual([
                ['CheckInPrompt', 'Shown'],
                ['CheckInPrompt', 'SetDateCustom'],
                ['CheckInForm', 'SubmitCheckIn']
            ]);
        });

        test('Skip is its own event', async () => {
            const el = await openPane();
            skipRow(el).click();
            await tick(el);
            expect(events()).toEqual([
                ['CheckInPrompt', 'Shown'],
                ['CheckInPrompt', 'Skip']
            ]);
        });

        test("reopening the pane on a recorded date is the prompt's EditDate", async () => {
            await openPane({ shelf: SHELF.ALREADY_READ, readDate: '2025', eventId: 12 });
            expect(events()).toEqual([['CheckInPrompt', 'EditDate']]);
        });

        // Asked for by the reader, not put to them: neither shown nor an edit.
        test('reopening it with no date yet is not an edit', async () => {
            await openPane({ shelf: SHELF.ALREADY_READ });
            expect(events()).toEqual([]);
        });

        test("Remove date is the form's DeleteCheckIn", async () => {
            const el = await openPane({ shelf: SHELF.ALREADY_READ, readDate: '2025', eventId: 12 });
            removeDateRow(el).click();
            await tick(el);
            expect(events()).toEqual([
                ['CheckInPrompt', 'EditDate'],
                ['CheckInForm', 'DeleteCheckIn']
            ]);
        });

        // The shelf change reports as RemoveFromShelf; DeleteCheckIn keeps its old meaning.
        test('taking the book off the shelf is not, even with a date recorded', async () => {
            stubFetch();
            const el = await mount({ shelf: SHELF.ALREADY_READ, readDate: '2025', eventId: 12 });
            qa(el, '.group.shelves .row[data-shelf]')[2].click();
            await tick(el);
            expect(events().filter(([category]) => category.startsWith('CheckIn'))).toEqual([]);
        });
    });
});

describe('ol-shelf-actions screen reader and keyboard', () => {
    test('a shelf click keeps focus on the row through the request', async () => {
        stubFetch();
        const el = await mount();
        const row = qa(el, '.group.shelves .row[data-shelf]')[1];
        row.focus();
        row.click();
        // Mid-flight: the group is busy, the row is not disabled, focus stays.
        await el.updateComplete;
        expect(q(el, '.group.shelves').getAttribute('aria-busy')).toBe('true');
        expect(row.disabled).toBe(false);
        expect(el.shadowRoot.activeElement).toBe(row);
        await tick(el);
        expect(q(el, '.group.shelves').getAttribute('aria-busy')).toBe('false');
        expect(el.shadowRoot.activeElement).toBe(row);
    });

    test('a star click keeps focus on the star', async () => {
        stubFetch();
        const el = await mount();
        const star = qa(el, '.star')[2];
        star.focus();
        star.click();
        await tick(el);
        expect(star.disabled).toBe(false);
        expect(el.shadowRoot.activeElement).toBe(star);
    });

    test('shelf and rating changes are announced', async () => {
        stubFetch();
        const el = await mount();
        const live = q(el, '.sr-only');
        expect(live.getAttribute('role')).toBe('status');
        // Outside the track, so it is never inside an inert pane.
        expect(live.closest('.track')).toBeNull();

        qa(el, '.group.shelves .row[data-shelf]')[1].click();
        await tick(el);
        expect(live.textContent).toBe('Added to Currently Reading');

        qa(el, '.group.shelves .row[data-shelf]')[1].click();
        await tick(el);
        expect(live.textContent).toBe('Removed from shelf');

        qa(el, '.star')[3].click();
        await tick(el);
        expect(live.textContent).toBe('Rated 4 of 5. Added to Already Read');

        q(el, '.stars .clear').click();
        await tick(el);
        expect(live.textContent).toBe('Rating cleared');
    });

    test('the same announcement twice running is re-spoken', async () => {
        stubFetch();
        const el = await mount();
        const live = q(el, '.sr-only');
        el._say('Added to Summer 2026');
        await tick(el);
        expect(live.textContent).toBe('Added to Summer 2026');
        el._say('Added to Summer 2026');
        // Cleared on the first update, set on the next: a change either way.
        await el.updateComplete;
        expect(live.textContent).toBe('');
        await tick(el);
        expect(live.textContent).toBe('Added to Summer 2026');
    });

    test('shelf rows are toggle buttons in a named group, not menu items', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.WANT_TO_READ });
        const group = q(el, '.group.shelves');
        expect(group.getAttribute('role')).toBe('group');
        expect(group.getAttribute('aria-label')).toBe('Reading log');
        const rows = qa(el, '.group.shelves .row[data-shelf]');
        expect(rows.every(r => r.getAttribute('role') === null)).toBe(true);
        expect(rows.map(r => r.getAttribute('aria-pressed'))).toEqual(['true', 'false', 'false', 'false']);
    });

    test('stars keep their names, and the current one is the single tab stop', async () => {
        stubFetch();
        const el = await mount({ rating: 3 });
        const stars = qa(el, '.star');
        expect(stars.map(s => s.getAttribute('aria-label'))).toEqual(['Rate 1 of 5', 'Rate 2 of 5', 'Rate 3 of 5', 'Rate 4 of 5', 'Rate 5 of 5']);
        expect(stars.map(s => s.getAttribute('aria-checked'))).toEqual(['false', 'false', 'true', 'false', 'false']);
        expect(stars.map(s => s.getAttribute('tabindex'))).toEqual(['-1', '-1', '0', '-1', '-1']);
    });

    test('unrated, the first star is the tab stop', async () => {
        stubFetch();
        const el = await mount();
        expect(qa(el, '.star').map(s => s.getAttribute('tabindex'))).toEqual(['0', '-1', '-1', '-1', '-1']);
    });

    test('arrow keys move between stars without rating, and preview like hover', async () => {
        stubFetch();
        const el = await mount({ rating: 2 });
        const stars = qa(el, '.star');
        stars[1].focus();
        const press = (target, key) => target.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));

        press(stars[1], 'ArrowRight');
        expect(el.shadowRoot.activeElement).toBe(stars[2]);
        await el.updateComplete;
        // Focus previews: three stars filled, but nothing was posted.
        expect(qa(el, '.star ol-icon').map(i => i.hasAttribute('filled'))).toEqual([true, true, true, false, false]);
        expect(calls.some(c => c.url.endsWith('/ratings.json'))).toBe(false);
        expect(el.rating).toBe(2);

        press(stars[2], 'ArrowLeft');
        press(stars[1], 'ArrowUp');
        expect(el.shadowRoot.activeElement).toBe(stars[0]);
        press(stars[0], 'ArrowLeft');
        expect(el.shadowRoot.activeElement).toBe(stars[4]);
        press(stars[4], 'End');
        expect(el.shadowRoot.activeElement).toBe(stars[4]);
        press(stars[4], 'Home');
        expect(el.shadowRoot.activeElement).toBe(stars[0]);
        // An unrelated key is left alone.
        const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
        stars[0].dispatchEvent(tab);
        expect(tab.defaultPrevented).toBe(false);
    });

    test('the check-in question names its group and rows are toggle buttons', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ });
        dateLink(el).click();
        await tick(el);
        const pane = q(el, '.pane:nth-child(3)');
        const group = pane.querySelector('.group.dates');
        const question = pane.querySelector('#check-in-question');
        expect(question.textContent).toBe('When did you finish this book?');
        expect(group.getAttribute('aria-labelledby')).toBe('check-in-question');
        // Skip declines rather than answers, so it holds no pressed state.
        const rows = [...group.querySelectorAll('.row:not(.skip)')];
        expect(rows.every(r => r.hasAttribute('aria-pressed'))).toBe(true);
        expect(rows.every(r => r.getAttribute('aria-current') === null)).toBe(true);
        expect(group.querySelector('.row.skip').hasAttribute('aria-pressed')).toBe(false);
    });

    test('Other date only claims aria-controls once the fields exist', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ });
        dateLink(el).click();
        await tick(el);
        const toggle = q(el, '.date-toggle');
        expect(toggle.hasAttribute('aria-controls')).toBe(false);
        toggle.click();
        await tick(el);
        expect(toggle.getAttribute('aria-controls')).toBe('date-fields');
        expect(el.shadowRoot.getElementById('date-fields')).not.toBeNull();
    });

    test('saving a date announces it and returns focus to the half that led there', async () => {
        stubFetch();
        const el = await mount({ shelf: SHELF.ALREADY_READ });
        dateLink(el).click();
        await tick(el);
        todayRow(el).click();
        await tick(el);
        await tick(el);
        expect(el._pane).toBe('main');
        expect(el.shadowRoot.activeElement).toBe(dateLink(el));
        expect(q(el, '.sr-only').textContent).toMatch(/^Finished /);
    });

    test('leaving the lists pane returns focus to Add to list', async () => {
        stubFetch();
        const el = await mount();
        const entry = q(el, '.group.lists-entry .row');
        entry.click();
        await tick(el);
        q(el, '.pane:nth-child(2) .back').click();
        await tick(el);
        expect(el.shadowRoot.activeElement).toBe(entry);
    });

    test('the lists pane is a named group', async () => {
        stubFetch();
        const el = await mount();
        const pane = q(el, '.pane:nth-child(2)');
        expect(pane.getAttribute('role')).toBe('group');
        expect(pane.getAttribute('aria-label')).toBe('Add to list');
        expect(q(el, '.pane:nth-child(1)').hasAttribute('role')).toBe(false);
    });

    test('creating a list lands focus on its row', async () => {
        stubFetch();
        const el = await mount();
        q(el, '.group.lists-entry .row').click();
        await tick(el);
        q(el, '.lists-header ol-button:not(.back)').click();
        await tick(el);
        const input = q(el, 'form.field .input');
        expect(input.disabled).toBe(false);
        input.value = 'New one';
        q(el, 'form.field').dispatchEvent(new Event('submit', { cancelable: true }));
        await tick(el);
        await tick(el);
        expect(el.shadowRoot.activeElement).toBe(q(el, '.pane:nth-child(2) .list-row input'));
    });

    test('opening the create form lands on the name field', async () => {
        stubFetch();
        const el = await mount();
        q(el, '.group.lists-entry .row').click();
        await tick(el);
        q(el, '.lists-header ol-button:not(.back)').click();
        await tick(el);
        expect(el.shadowRoot.activeElement).toBe(q(el, 'form.field .input'));
    });

    describe('on mobile', () => {
        // ol-popover's tray breakpoint; the soft keyboard would cover the pane.
        const mobile = query => ({
            matches: query === '(max-width: 767px)',
            media: query,
            addEventListener() {},
            removeEventListener() {},
            addListener() {},
            removeListener() {}
        });
        let desktop;
        beforeEach(() => {
            desktop = window.matchMedia;
            window.matchMedia = mobile;
        });
        afterEach(() => {
            window.matchMedia = desktop;
        });
        // The tray's scroll lock restores the page position on close; jsdom has no scrollTo.
        beforeAll(() => {
            window.scrollTo = () => {};
        });

        test('the lists pane opens on Back, not the filter', async () => {
            stubFetch();
            padLists();
            const el = await mount();
            q(el, '.group.lists-entry .row').click();
            await tick(el);
            expect(q(el, '.pane:nth-child(2) .input')).not.toBeNull();
            expect(el.shadowRoot.activeElement).toBe(q(el, '.pane:nth-child(2) .back'));
        });

        test('the create form does not raise the keyboard', async () => {
            stubFetch();
            const el = await mount();
            q(el, '.group.lists-entry .row').click();
            await tick(el);
            q(el, '.lists-header ol-button:not(.back)').click();
            await tick(el);
            expect(q(el, 'form.field .input')).not.toBeNull();
            expect(el.shadowRoot.activeElement).toBe(q(el, '.pane:nth-child(2) .back'));
        });
    });

    test('list item counts are pluralised', async () => {
        stubFetch();
        const el = await mount();
        q(el, '.group.lists-entry .row').click();
        await tick(el);
        expect(qa(el, '.list-row .count').map(c => c.getAttribute('aria-label'))).toEqual(['1 item', '1 item']);
        listData['/people/tester/lists/OL1L'].members.push('/works/OL8W');
        resetListsStore();
        const next = await mount();
        q(next, '.group.lists-entry .row').click();
        await tick(next);
        expect(qa(next, '.list-row .count')[0].getAttribute('aria-label')).toBe('2 items');
    });
});

describe('ol-shelf-actions lists-only', () => {
    const AUTHOR = { key: '/authors/OL3A', title: 'Ursula K. Le Guin' };

    test('opens on the lists pane with the seed as heading, no shelves, stars or back', async () => {
        stubFetch();
        listData['/people/tester/lists/OL1L'].members.push('/authors/OL3A');
        const el = await mount({ book: AUTHOR, listsOnly: true });
        await tick(el);
        expect(el._pane).toBe('lists');
        expect(q(el, '.lists-title').textContent).toBe('Ursula K. Le Guin');
        expect(q(el, '.back')).toBeNull();
        expect(q(el, '.group.shelves')).toBeNull();
        expect(q(el, '.group.rating')).toBeNull();
        // The rows are the reader's lists, checked where the author is a member.
        const rows = qa(el, '.list-row input');
        expect(rows).toHaveLength(2);
        expect(rows.filter(r => r.checked)).toHaveLength(1);
    });

    test('toggling a list posts the seed and reports the change', async () => {
        stubFetch();
        const el = await mount({ book: AUTHOR, listsOnly: true });
        await tick(el);
        const events = [];
        el.addEventListener('ol-list-change', e => events.push(e.detail));
        const row = qa(el, '.list-row input').find(r => !r.checked);
        row.click();
        await tick(el);
        const post = calls.find(c => c.url.endsWith('/seeds.json'));
        expect(JSON.parse(post.init.body)).toEqual({ add: [{ key: '/authors/OL3A' }] });
        expect(events[0]).toMatchObject({ seedKey: '/authors/OL3A', member: true });
    });

    test('escape closes instead of stepping back to a main pane it does not have', async () => {
        stubFetch();
        const el = await mount({ book: AUTHOR, listsOnly: true });
        await tick(el);
        const popover = q(el, 'ol-popover');
        const close = new CustomEvent('ol-popover-close', { cancelable: true, detail: { reason: 'escape' } });
        popover.dispatchEvent(close);
        expect(close.defaultPrevented).toBe(false);
        expect(el._pane).toBe('lists');
    });
});

describe('ol-shelf-actions analytics labels', () => {
    const events = () => window._paq.map(e => e.slice(1));

    beforeEach(() => {
        window._paq = [];
    });
    afterEach(() => {
        delete window._paq;
    });

    // "menu" tells these apart from the split button's one-tap half, which says "quick".
    test('a shelf change reports that it came from the menu', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[1].click();
        await tick(el);
        expect(events()).toEqual([['ReadingLog', 'CurrentlyReading', 'menu']]);
    });

    // The server shelves a rated book only off no shelf or Want to Read, and once.
    test.each([
        [
            'an unshelved book',
            null,
            [
                ['StarRating', 'BookRated'],
                ['ReadingLog', 'AlreadyRead', 'rating']
            ]
        ],
        [
            'a Want to Read book',
            SHELF.WANT_TO_READ,
            [
                ['StarRating', 'BookRated'],
                ['ReadingLog', 'AlreadyRead', 'rating']
            ]
        ],
        ['an Already Read book', SHELF.ALREADY_READ, [['StarRating', 'BookRated']]],
        ['a Currently Reading book', SHELF.CURRENTLY_READING, [['StarRating', 'BookRated']]]
    ])('rating %s reports a shelf move only when there is one', async (_label, shelf, expected) => {
        stubFetch();
        const el = await mount({ shelf });
        qa(el, '.star')[3].click();
        await tick(el);
        expect(events()).toEqual(expected);
    });

    test('a failed request reports the operation and status, and no save', async () => {
        stubFetch({ failWith: 500 });
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[0].click();
        await tick(el);
        qa(el, '.star')[3].click();
        await tick(el);
        expect(events()).toEqual([
            ['ShelfActions', 'Error', 'shelf:500'],
            ['ShelfActions', 'Error', 'rating:500']
        ]);
    });

    test('a request that never gets a response says so', async () => {
        stubFetch();
        global.fetch = vi.fn(async () => {
            throw new TypeError('Failed to fetch');
        });
        const el = await mount();
        qa(el, '.group.shelves .row[data-shelf]')[0].click();
        await tick(el);
        expect(events()).toEqual([['ShelfActions', 'Error', 'shelf:no-response']]);
    });
});
