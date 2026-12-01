/**
 * snippets.js: the /snippets feed renders an <ol-snippet-card> per snippet, then
 * enriches the whole page with ONE bulk `ia:(…)` search.json request keyed on the
 * ocaid in each snippet's details URL. Matched cards are told their book and get
 * a work-keyed <ol-shelf-button>; unmatched snippets degrade to
 * image + link. What a card draws from its properties is OlSnippetCard.test.js's.
 */
import '../../../openlibrary/components/lit/OlSnippetCard.js';
import { initSnippets } from '../../../openlibrary/plugins/openlibrary/js/snippets.js';

// The shelf-button engine is exercised in book-state.test.js; stub it so this
// test sees only the search.json request snippets.js itself makes.
vi.mock('../../../openlibrary/plugins/openlibrary/js/book-state.js', () => ({
    initBookState: vi.fn()
}));

let apiCalls;
let searchCalls;
let deleteCalls;

/**
 * Route fetch by URL/method: /api/snippets returns `items`; /search.json returns
 * the `docs` (flattened, so a workDoc's editions can sit beside single
 * editionDocs; an error when `searchOk` is false); a DELETE is recorded and
 * answered per `deleteOk`. Records every call so the test can assert exactly one
 * search request fired, and which deletes ran.
 */
function stubFetch(items, docs, { searchOk = true, deleteOk = true } = {}) {
    apiCalls = [];
    searchCalls = [];
    deleteCalls = [];
    global.fetch = vi.fn(async (url, init = {}) => {
        const u = String(url);
        if (init.method === 'DELETE') {
            deleteCalls.push(u);
            return { ok: deleteOk, status: deleteOk ? 200 : 403, json: async () => ({ deleted: deleteOk }) };
        }
        if (u.includes('/api/snippets')) {
            apiCalls.push(u);
            return { ok: true, status: 200, json: async () => items };
        }
        if (u.includes('/search/editions.json')) {
            const parsed = new URL(u, 'https://ol.test');
            searchCalls.push(parsed);
            if (!searchOk) return { ok: false, status: 500, json: async () => ({}) };
            return { ok: true, status: 200, json: async () => ({ docs: docs.flat() }) };
        }
        throw new Error(`unexpected fetch ${u}`);
    });
}

const HOST = 'https://foobar.archive.org';
let nextId = 1;
const snippet = (ocaid, page = 1, id = nextId++) => ({ annotation: `${HOST}/details/${ocaid}/page/${page}/mode/2up?ref=ol`, uri: null, id });

/** An edition search doc, as search/editions.json returns it. */
const editionDoc = (key, title, ia, workKey = 'OL1W') => ({ key, title, ia, work_key: workKey ? [workKey] : [] });
/** One edition per scan of a work (`/works/OL…W`), each titled like the work. */
const workDoc = (key, title, ia) => ia.map((ocaid, i) => editionDoc(`/books/OL${i}_${ocaid}M`, title, [ocaid], key.split('/').pop()));

const COVERS = 'https://covers.test';

function container({ canDelete = false, coversHost = COVERS } = {}) {
    const canDeleteAttr = canDelete ? ' data-can-delete="true"' : '';
    const coversHostAttr = coversHost ? ` data-covers-host="${coversHost}"` : '';
    document.body.innerHTML = `<ul class="js-snippets"${canDeleteAttr}${coversHostAttr}></ul>`;
    return document.querySelector('.js-snippets');
}

const cards = () => [...document.querySelectorAll('.snippets-grid__item')];
const buttonsIn = li => li.querySelectorAll('ol-shelf-button');
const cardIn = li => li.querySelector('ol-snippet-card');
/** What the card's delete control fires. */
const requestDelete = li => cardIn(li).dispatchEvent(new CustomEvent('ol-snippet-card-delete', { bubbles: true, composed: true }));
/** Let the async click handler's fetch + DOM update settle. */
const flush = () => new Promise(resolve => setTimeout(resolve, 0));

afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = '';
});

test('issues exactly ONE search.json request for a page of several snippets', async () => {
    const items = [snippet('macklife0000mack'), snippet('annakarnina00tols')];
    const docs = [
        workDoc('/works/OL1W', 'Mack the Life', ['macklife0000mack', 'macklife0000mack_s3e6']),
        workDoc('/works/OL2W', 'Anna Karenina', ['annakarnina00tols', 'annakarenina0000coun'])
    ];
    stubFetch(items, docs);

    await initSnippets(container());

    expect(searchCalls).toHaveLength(1);
    const q = searchCalls[0].searchParams.get('q');
    expect(q).toBe('ia:(macklife0000mack OR annakarnina00tols)');
});

test('decorates each matched card with the edition title and a work-keyed shelf button', async () => {
    const items = [snippet('macklife0000mack')];
    stubFetch(items, [editionDoc('/books/OL28228056M', 'Mack the Life', ['macklife0000mack'], 'OL1W')]);

    await initSnippets(container());

    const li = cards()[0];
    expect(cardIn(li).bookTitle).toBe('Mack the Life');
    expect(cardIn(li).bookHref).toBe('/books/OL28228056M/Mack_the_Life');
    const btn = buttonsIn(li)[0];
    expect(btn.slot).toBe('actions');
    expect(btn.getAttribute('work-key')).toBe('/works/OL1W');
    expect(btn.getAttribute('edition-key')).toBe('OL28228056M');
    expect(btn.getAttribute('book-title')).toBe('Mack the Life');
});

test('dedupes a repeated ocaid: two snippets, one query term, both decorated', async () => {
    const items = [snippet('annakarnina00tols', 5), snippet('annakarnina00tols', 9)];
    stubFetch(items, [workDoc('/works/OL2W', 'Anna Karenina', ['annakarnina00tols'])]);

    await initSnippets(container());

    expect(searchCalls[0].searchParams.get('q')).toBe('ia:(annakarnina00tols)');
    const list = cards();
    expect(buttonsIn(list[0])[0].getAttribute('work-key')).toBe('/works/OL2W');
    expect(buttonsIn(list[1])[0].getAttribute('work-key')).toBe('/works/OL2W');
});

test('a snippet whose ocaid has no solr match degrades to image + link, no button', async () => {
    const items = [snippet('macklife0000mack'), snippet('ghostocaid00none')];
    stubFetch(items, [workDoc('/works/OL1W', 'Mack the Life', ['macklife0000mack'])]);

    await initSnippets(container());

    const list = cards();
    expect(buttonsIn(list[0])).toHaveLength(1);
    expect(buttonsIn(list[1])).toHaveLength(0);
    expect(cardIn(list[1]).bookHref).toBe('');
    // Still a usable card: the linked image survives.
    expect(cardIn(list[1]).src).toBe(`/cdn/snippets/${items[1].id}`);
});

test('one edition doc whose ia lists several ocaids decorates every snippet of them', async () => {
    const items = [snippet('annakarnina00tols'), snippet('annakarenina0000coun')];
    stubFetch(items, [editionDoc('/books/OL5M', 'Anna Karenina', ['annakarnina00tols', 'annakarenina0000coun'], 'OL2W')]);

    await initSnippets(container());

    const [first, second] = cards();
    expect(cardIn(first).bookHref).toBe('/books/OL5M/Anna_Karenina');
    expect(cardIn(second).bookHref).toBe('/books/OL5M/Anna_Karenina');
});

test('rejects a details URL that is not an http(s) archive.org page', async () => {
    const items = [
        { id: 1, annotation: 'https://evil.example/details/macklife0000mack/page/3', uri: null },
        { id: 2, annotation: 'https://archive.org.evil.example/details/macklife0000mack/page/3', uri: null },
        { id: 3, annotation: 'https://notarchive.org/details/macklife0000mack/page/3', uri: null },
        { id: 4, annotation: 'javascript:alert(1)//archive.org/details/macklife0000mack/page/3', uri: null }
    ];
    stubFetch(items, []);

    await initSnippets(container());

    expect(cards()).toHaveLength(0);
    expect(searchCalls).toHaveLength(0);
});

test('rejects a details URL that is not a plain book page', async () => {
    const items = [
        { id: 1, annotation: 'https://archive.org/details/macklife0000mack', uri: null },
        { id: 2, annotation: 'https://archive.org/details/.hidden/page/1', uri: null },
        { id: 3, annotation: 'https://archive.org/details/macklife0000mack/page/..', uri: null },
        { id: 4, annotation: 'https://archive.org/details/macklife0000mack/page/%2e%2e%2fmetadata', uri: null }
    ];
    stubFetch(items, []);

    await initSnippets(container());

    expect(cards()).toHaveLength(0);
    expect(searchCalls).toHaveLength(0);
});

test('a failed search.json leaves plain cards, no shelf buttons, no throw', async () => {
    const items = [snippet('macklife0000mack')];
    stubFetch(items, [], { searchOk: false });

    await initSnippets(container());

    const li = cards()[0];
    expect(buttonsIn(li)).toHaveLength(0);
    expect(cardIn(li).bookHref).toBe('');
    expect(cardIn(li).src).toBe(`/cdn/snippets/${items[0].id}`);
});

// ---- admin [x] delete control ----

test('no delete control when the viewer is not an admin (data-can-delete unset)', async () => {
    stubFetch([snippet('macklife0000mack', 1, 42)], [workDoc('/works/OL1W', 'Mack', ['macklife0000mack'])]);

    await initSnippets(container());

    expect(cardIn(cards()[0]).deletable).toBe(false);
});

test('an admin gets an [x] delete control on every card, matched or not', async () => {
    const items = [snippet('macklife0000mack', 1, 42), snippet('ghostocaid00none', 1, 43)];
    stubFetch(items, [workDoc('/works/OL1W', 'Mack', ['macklife0000mack'])]);

    await initSnippets(container({ canDelete: true }));

    const list = cards();
    expect(cardIn(list[0]).deletable).toBe(true); // enriched card
    expect(cardIn(list[1]).deletable).toBe(true); // unmatched card — delete is independent of solr
});

test('clicking [x] DELETEs /snippets/{id} and removes the card on success', async () => {
    window.confirm = vi.fn(() => true);
    stubFetch([snippet('macklife0000mack', 1, 42)], [workDoc('/works/OL1W', 'Mack', ['macklife0000mack'])]);

    await initSnippets(container({ canDelete: true }));
    requestDelete(cards()[0]);
    await flush();

    expect(deleteCalls).toEqual(['/snippets/42']);
    expect(cards()).toHaveLength(0);
});

test('a cancelled confirm deletes nothing and keeps the card', async () => {
    window.confirm = vi.fn(() => false);
    stubFetch([snippet('macklife0000mack', 1, 42)], [workDoc('/works/OL1W', 'Mack', ['macklife0000mack'])]);

    await initSnippets(container({ canDelete: true }));
    requestDelete(cards()[0]);
    await flush();

    expect(deleteCalls).toEqual([]);
    expect(cards()).toHaveLength(1);
});

test('a failed delete keeps the card so the librarian can retry', async () => {
    window.confirm = vi.fn(() => true);
    stubFetch([snippet('macklife0000mack', 1, 42)], [workDoc('/works/OL1W', 'Mack', ['macklife0000mack'])], {
        deleteOk: false
    });

    await initSnippets(container({ canDelete: true }));
    requestDelete(cards()[0]);
    await flush();

    expect(deleteCalls).toEqual(['/snippets/42']);
    expect(cards()).toHaveLength(1);
});

test('the image is served by the snippet image endpoint, keyed by annotation id', async () => {
    stubFetch([{ id: 42, annotation: `${HOST}/details/macklife0000mack/page/3`, uri: null }], []);

    await initSnippets(container());

    const card = cardIn(cards()[0]);
    expect(card.src).toBe('/cdn/snippets/42');
    // HOST is an archive.org subdomain; readers are sent to archive.org itself.
    expect(card.href).toBe('https://archive.org/details/macklife0000mack/page/3');
});

// ---- edition resolution ----

test('distinct scans of one work each link to their own edition', async () => {
    stubFetch(
        [snippet('annakarnina00tols'), snippet('annakarenina0000coun')],
        [
            editionDoc('/books/OL1M', 'Anna Karénina', ['annakarnina00tols'], 'OL2W'),
            editionDoc('/books/OL2M', 'Anna Karenina', ['annakarenina0000coun'], 'OL2W')
        ]
    );

    await initSnippets(container());

    expect(searchCalls).toHaveLength(1);
    const [first, second] = cards();
    expect(cardIn(first).bookHref).toBe('/books/OL1M/Anna_Karénina');
    expect(cardIn(second).bookHref).toBe('/books/OL2M/Anna_Karenina');
});

test('an edition without a work gets its title link but no shelf button', async () => {
    stubFetch([snippet('macklife0000mack')], [editionDoc('/books/OL9M', 'Orphan', ['macklife0000mack'], null)]);

    await initSnippets(container());

    const [li] = cards();
    expect(cardIn(li).bookHref).toBe('/books/OL9M/Orphan');
    expect(buttonsIn(li)).toHaveLength(0);
});

test('the card gets the edition cover from the coverstore', async () => {
    const doc = { ...editionDoc('/books/OL9M', 'Mack the life', ['macklife0000mack']), cover_i: 1234 };
    stubFetch([snippet('macklife0000mack')], [doc]);

    await initSnippets(container());

    expect(cardIn(cards()[0]).coverSrc).toBe(`${COVERS}/b/id/1234-M.jpg`);
});

test('lists every author, each linked with its name slug', async () => {
    const doc = {
        ...editionDoc('/books/OL9M', 'Collected', ['macklife0000mack']),
        author_key: ['OL1A', 'OL2A'],
        author_name: ['Jane Austen', 'Leo Tolstoy']
    };
    stubFetch([snippet('macklife0000mack')], [doc]);

    await initSnippets(container());

    expect(cardIn(cards()[0]).authors).toEqual([
        { name: 'Jane Austen', href: '/authors/OL1A/Jane_Austen' },
        { name: 'Leo Tolstoy', href: '/authors/OL2A/Leo_Tolstoy' }
    ]);
});

test('the edition link carries the same title slug as the server, so it needs no redirect', async () => {
    const title = `  Who? What: Where/When & "Why" ${'x'.repeat(120)}`;
    stubFetch([snippet('macklife0000mack')], [editionDoc('/books/OL9M', title, ['macklife0000mack'])]);

    await initSnippets(container());

    // core.helpers.urlsafe: runs of unsafe chars -> "_", trimmed, first 100 chars.
    const slug = `Who_What_Where_When_Why_${'x'.repeat(120)}`.slice(0, 100);
    expect(cardIn(cards()[0]).bookHref).toBe(`/books/OL9M/${slug}`);
});
