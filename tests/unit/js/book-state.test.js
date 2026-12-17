/**
 * book-state.js: the reader's key reaches every button, state is
 * fetched in one batch for the buttons the server left without it, and a
 * change on one button lands on every button for that work.
 */
import '../../../openlibrary/components/lit/OlShelfButton.js';
import { BATCH_SIZE, HYDRATE_DELAY, hydrate, initBookState, resetBookState } from '../../../openlibrary/plugins/openlibrary/js/book-state.js';

let calls;
let posts;

function stubFetch(works = {}, { status = 200 } = {}) {
    calls = [];
    posts = [];
    global.fetch = vi.fn(async (url, init) => {
        if (init?.method === 'POST') posts.push({ url: String(url), body: init.body });
        else calls.push(new URL(String(url)));
        return { ok: status < 400, status, json: async () => ({ user_key: '/people/tester', works }) };
    });
}

function page({ userKey = '/people/tester', buttons = '' } = {}) {
    if (userKey) document.body.dataset.userKey = userKey;
    else delete document.body.dataset.userKey;
    document.body.innerHTML = buttons;
}

const button = (workKey, attrs = '') => `<ol-shelf-button work-key="${workKey}" book-title="A book" ${attrs}></ol-shelf-button>`;
const all = () => [...document.querySelectorAll('ol-shelf-button')];
const tick = () => new Promise(r => setTimeout(r, 0));
/** Past the coalescing window, so the pass a mutation scheduled has run. */
const settle = () => new Promise(r => setTimeout(r, HYDRATE_DELAY + 10));

beforeAll(() => {
    window.matchMedia = query => ({
        matches: false,
        media: query,
        addEventListener() {},
        removeEventListener() {},
        addListener() {},
        removeListener() {}
    });
    global.ResizeObserver = class {
        observe() {}
        disconnect() {}
    };
});

afterEach(() => {
    resetBookState();
    document.body.innerHTML = '';
    delete document.body.dataset.userKey;
});

describe('hydrate', () => {
    test("hands every button the reader's key", async () => {
        stubFetch();
        page({ buttons: button('/works/OL1W') + button('/works/OL2W', 'user-key="/people/other" data-hydrated') });
        await hydrate();
        const [carousel, row] = all();
        expect(carousel.userKey).toBe('/people/tester');
        // A key the server rendered is the server's to set.
        expect(row.userKey).toBe('/people/other');
    });

    test('fetches state once, for the buttons the server left without it, and applies it', async () => {
        stubFetch({
            OL1W: { shelf: 2, rating: 4, read_date: null, event_id: null },
            OL3W: { shelf: null, rating: null, read_date: null, event_id: null }
        });
        page({
            buttons: [
                button('/works/OL1W'),
                button('/works/OL1W'), // the same work twice on a page
                button('/works/OL2W', 'data-hydrated shelf="1"'),
                button('/works/OL3W')
            ].join('')
        });
        await hydrate();
        expect(calls).toHaveLength(1);
        expect(calls[0].pathname).toBe('/partials/ReadingState.json');
        expect(calls[0].searchParams.get('work_ids')).toBe('OL1W,OL3W');
        const [a, b, row, c] = all();
        expect([a.shelf, a.rating]).toEqual([2, 4]);
        expect([b.shelf, b.rating]).toEqual([2, 4]);
        expect(row.shelf).toBe(1);
        expect(c.shelf).toBeNull();
        expect(all().every(el => el.hasAttribute('data-hydrated'))).toBe(true);

        // A second pass has nothing left to ask for.
        await hydrate();
        expect(calls).toHaveLength(1);
    });

    test('an edition with no work, or an author, is never asked about and never held pending', async () => {
        stubFetch({ OL1W: { shelf: 1, rating: null, read_date: null, event_id: null } });
        page({
            buttons: [
                button('/works/OL1W'),
                button('/works/OL7M'), // cached HTML from before the server knew an orphan
                button('/books/OL8M', 'lists-only'),
                button('/authors/OL9A', 'lists-only')
            ].join('')
        });
        await hydrate();
        expect(calls).toHaveLength(1);
        expect(calls[0].searchParams.get('work_ids')).toBe('OL1W');
        const [work, stale, edition, author] = all();
        expect(work.shelf).toBe(1);
        expect(stale.getAttribute('work-key')).toBe('/books/OL7M');
        expect(stale.listsOnly).toBe(true);
        expect([stale.pending, edition.pending, author.pending]).toEqual([false, false, false]);
    });

    test('holds a button pending until its state lands, so a click in that window cannot unshelve', async () => {
        let land;
        global.fetch = vi.fn(async () => {
            await new Promise(resolve => {
                land = resolve;
            });
            return { ok: true, status: 200, json: async () => ({ works: { OL1W: { shelf: 1, rating: null, read_date: null, event_id: null } } }) };
        });
        page({ buttons: button('/works/OL1W') });
        const pass = hydrate();
        const [el] = all();
        expect(el.pending).toBe(true);
        land();
        await pass;
        expect(el.pending).toBe(false);
        expect(el.shelf).toBe(1);
    });

    test('a button the server hydrated is never held', async () => {
        stubFetch();
        page({ buttons: button('/works/OL1W', 'data-hydrated shelf="2"') });
        await hydrate();
        expect(all()[0].pending).toBe(false);
    });

    test('a login through the login dialog hands every button the key and fetches their state', async () => {
        stubFetch({
            OL1W: { shelf: 1, rating: null, read_date: null, event_id: null },
            OL2W: { shelf: null, rating: null, read_date: null, event_id: null }
        });
        page({ userKey: '', buttons: button('/works/OL1W') + button('/works/OL2W') });
        initBookState();
        await settle();
        expect(calls).toHaveLength(0);
        expect(all().map(el => el.userKey)).toEqual(['', '']);

        document.dispatchEvent(new CustomEvent('ol-login-success', { detail: { userKey: '/people/tester', method: 'password' } }));
        // Held while the fetch is out, as for a button that just arrived.
        expect(all().every(el => el.pending)).toBe(true);
        await tick();
        await tick();

        expect(document.body.dataset.userKey).toBe('/people/tester');
        expect(all().map(el => el.userKey)).toEqual(['/people/tester', '/people/tester']);
        expect(calls).toHaveLength(1);
        expect(calls[0].searchParams.get('work_ids')).toBe('OL1W,OL2W');
        const [a, b] = all();
        expect(a.shelf).toBe(1);
        expect(b.shelf).toBeNull();
        expect(all().every(el => !el.pending)).toBe(true);
    });

    test('signed out, never asks for state', async () => {
        stubFetch();
        page({ userKey: '', buttons: button('/works/OL1W') });
        await hydrate();
        expect(calls).toHaveLength(0);
        expect(all()[0].userKey).toBe('');
    });

    test('asks in batches the server accepts', async () => {
        stubFetch();
        const buttons = Array.from({ length: BATCH_SIZE + 1 }, (_, i) => button(`/works/OL${i + 1}W`)).join('');
        page({ buttons });
        await hydrate();
        expect(calls).toHaveLength(2);
        expect(calls[0].searchParams.get('work_ids').split(',')).toHaveLength(BATCH_SIZE);
        expect(calls[1].searchParams.get('work_ids')).toBe(`OL${BATCH_SIZE + 1}W`);
    });

    test('a failed request is retried on the next pass', async () => {
        stubFetch({}, { status: 500 });
        page({ buttons: button('/works/OL1W') });
        await hydrate();
        expect(calls).toHaveLength(1);
        expect(all()[0].hasAttribute('data-hydrated')).toBe(false);
        // Still unknown, so still held: a click here would be the same guess.
        expect(all()[0].pending).toBe(true);
        stubFetch({ OL1W: { shelf: 1, rating: null, read_date: null, event_id: null } });
        await hydrate();
        expect(calls).toHaveLength(1);
        expect(all()[0].shelf).toBe(1);
    });
});

describe('initBookState', () => {
    test('a shelf change on one button reaches every button for that work', async () => {
        stubFetch();
        page({ buttons: button('/works/OL1W', 'data-hydrated') + button('/works/OL1W', 'data-hydrated') + button('/works/OL2W', 'data-hydrated') });
        initBookState();
        await hydrate();
        const [a, b, other] = all();
        b.readDate = '2026-08';
        b.eventId = 7;
        a.dispatchEvent(
            new CustomEvent('ol-book-state-change', {
                bubbles: true,
                composed: true,
                detail: { key: '/works/OL1W', shelf: 3, rating: 5 }
            })
        );
        expect([a.shelf, a.rating, b.shelf, b.rating]).toEqual([3, 5, 3, 5]);
        expect(other.shelf).toBeNull();
        expect(b.readDate).toBe('2026-08');

        // Off the shelf takes the finish date with it.
        a.dispatchEvent(
            new CustomEvent('ol-book-state-change', {
                bubbles: true,
                composed: true,
                detail: { key: '/works/OL1W', shelf: null, rating: 5 }
            })
        );
        expect([b.shelf, b.readDate, b.eventId]).toEqual([null, null, null]);
    });

    test('a saved finish date reaches every button for that work', async () => {
        stubFetch();
        page({ buttons: button('/works/OL1W', 'data-hydrated') + button('/works/OL1W', 'data-hydrated') });
        initBookState();
        const [a, b] = all();
        a.dispatchEvent(
            new CustomEvent('ol-book-check-in', {
                bubbles: true,
                composed: true,
                detail: { key: '/works/OL1W', date: '2026-09-08', eventId: 42 }
            })
        );
        expect([b.readDate, b.eventId]).toEqual(['2026-09-08', 42]);
    });

    test('buttons that arrive later (a lazy carousel) are hydrated too', async () => {
        stubFetch({ OL9W: { shelf: 4, rating: null, read_date: null, event_id: null } });
        page({ buttons: '' });
        initBookState();
        await tick();
        expect(calls).toHaveLength(0);
        const carousel = document.createElement('div');
        carousel.innerHTML = button('/works/OL9W');
        document.body.appendChild(carousel);
        await settle(); // the observer's coalescing window
        await tick(); // the fetch
        expect(calls).toHaveLength(1);
        const late = all()[0];
        expect(late.userKey).toBe('/people/tester');
        expect(late.shelf).toBe(4);
    });

    test('carousels that land in separate macrotasks share one request', async () => {
        stubFetch({ OL1W: { shelf: 1 }, OL2W: { shelf: 2 } });
        page({ buttons: '' });
        initBookState();
        await tick();
        for (const key of ['/works/OL1W', '/works/OL2W']) {
            const carousel = document.createElement('div');
            carousel.innerHTML = button(key);
            document.body.appendChild(carousel);
            // A gap no zero-delay timeout could span, well inside the window.
            await new Promise(r => setTimeout(r, HYDRATE_DELAY / 4));
        }
        await settle();
        await tick();
        expect(calls).toHaveLength(1);
        expect(calls[0].searchParams.get('work_ids')).toBe('OL1W,OL2W');
    });
});

describe('a page that lists one shelf', () => {
    // The reading log's Currently Reading page: sidebar counts, the heading,
    // and one row whose book is on that shelf.
    const shelfPage = (buttonAttrs = 'data-hydrated shelf="2"') => `
        <span class="li-count" data-shelf-count-for="2">27</span>
        <span class="li-count" data-shelf-count-for="3">194</span>
        <h2>Currently Reading <span class="shelf-count" data-shelf-count-for="2">27</span></h2>
        <ul class="list-books" data-shelf="2">
            <li class="searchResultItem">
                ${button('/works/OL1W', buttonAttrs)}
                <div class="searchResultItemCTA"><div class="searchResultItemCTA__shelf"></div></div>
            </li>
        </ul>`;
    const change = (shelf, rating = null) => document.dispatchEvent(new CustomEvent('ol-book-state-change', { detail: { key: '/works/OL1W', shelf, rating } }));
    const note = () => document.querySelector('.left-shelf-notice');
    const noteText = () => note()?.querySelector('.left-shelf-notice__text').textContent;
    const count = id => document.querySelector(`span[data-shelf-count-for="${id}"]`).textContent;

    test('a book that leaves the shelf keeps its row, marked, and the counts follow', () => {
        stubFetch();
        page({ buttons: shelfPage() });
        initBookState();
        change(3);
        expect(noteText()).toBe('Moved to Already Read');
        expect(note().getAttribute('role')).toBe('status');
        expect(note().parentElement.className).toBe('searchResultItemCTA__shelf');
        expect([count(2), count(3)]).toEqual(['26', '195']);
        expect(document.querySelector('h2').textContent).toBe('Currently Reading 26');

        // Off every shelf: the same note, reworded; only one of them.
        change(null);
        expect(noteText()).toBe('Removed from shelf');
        expect(document.querySelectorAll('.left-shelf-notice')).toHaveLength(1);
        expect([count(2), count(3)]).toEqual(['26', '194']);
    });

    test('back on the shelf, the mark goes and the counts return', () => {
        stubFetch();
        page({ buttons: shelfPage() });
        initBookState();
        change(3);
        change(2);
        expect(note()).toBeNull();
        expect([count(2), count(3)]).toEqual(['27', '194']);
    });

    test('Undo puts the book back on the shelf and posts it', async () => {
        stubFetch();
        page({ buttons: shelfPage() });
        initBookState();
        change(3, 4);
        note().querySelector('.left-shelf-notice__undo').click();
        // Optimistic, like the button: the row and counts move before the request lands.
        expect(all()[0].shelf).toBe(2);
        expect(all()[0].rating).toBe(4);
        expect(note()).toBeNull();
        expect(count(2)).toBe('27');
        await tick();
        expect(posts).toHaveLength(1);
        expect(posts[0].url).toContain('/works/OL1W/bookshelves.json');
        expect(posts[0].body.get('bookshelf_id')).toBe('2');
    });

    test('a failed Undo rolls the row back', async () => {
        stubFetch({}, { status: 500 });
        page({ buttons: shelfPage() });
        initBookState();
        change(3);
        note().querySelector('.left-shelf-notice__undo').click();
        await tick();
        await tick();
        expect(all()[0].shelf).toBe(3);
        expect(noteText()).toBe('Moved to Already Read');
        expect(count(2)).toBe('26');
    });

    test('a button whose state was never known moves no counts', () => {
        stubFetch();
        page({ buttons: shelfPage('') });
        initBookState();
        change(3);
        expect([count(2), count(3)]).toEqual(['27', '194']);
        // The row still says where the book went.
        expect(noteText()).toBe('Moved to Already Read');
    });

    test('a page with no shelf of its own is left alone', () => {
        stubFetch();
        page({ buttons: `<ul class="list-books"><li class="searchResultItem">${button('/works/OL1W', 'data-hydrated shelf="2"')}</li></ul>` });
        initBookState();
        change(3);
        expect(note()).toBeNull();
    });
});
