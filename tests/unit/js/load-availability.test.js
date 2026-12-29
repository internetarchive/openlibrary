import {
    BATCH_DELAY,
    BATCH_SIZE,
    initLoadAvailability,
    loadAvailability,
    loadNewAvailability
} from '../../../openlibrary/plugins/openlibrary/js/load-availability';

// What LoanStatus.html.jinja renders for a Borrow built from Solr's ebook_access.
function cards(...ocaids) {
    return ocaids
        .map(
            ocaid => `
            <div class="result" id="${ocaid}">
                <div class="cta-button-group"><a class="cta-btn" href="/borrow/ia/${ocaid}?ref=ol">Borrow</a></div>
                <template data-ol-load-availability="${ocaid}" data-ol-availability="waitlist">
                    <form method="post" action="/borrow/ia/${ocaid}" class="join-waitlist">
                        <div class="cta-button-group"><button type="submit" class="cta-btn">Join Waitlist</button></div>
                    </form>
                </template>
                <template data-ol-load-availability="${ocaid}" data-ol-availability="checkedout">
                    <div class="cta-button-group"><a class="cta-btn" href="/books/${ocaid}">Learn More</a></div>
                </template>
            </div>`
        )
        .join('');
}

function mount(...ocaids) {
    document.body.innerHTML = cards(...ocaids);
    return document.querySelectorAll('template[data-ol-load-availability]');
}

const settle = () => new Promise(resolve => setTimeout(resolve, BATCH_DELAY + 20));
const askedFor = call => new URL(call[0], 'https://openlibrary.org').searchParams.get('q');

function respond(docs, ok = true) {
    global.fetch = vi.fn(() => Promise.resolve({ ok, json: () => Promise.resolve({ docs }) }));
}

const out = identifier => ({
    availability: { identifier, is_lendable: true, available_to_borrow: false, available_to_browse: false, available_to_waitlist: true }
});
const waitlistClosed = identifier => ({ availability: { ...out(identifier).availability, available_to_waitlist: false } });
const free = identifier => ({ availability: { identifier, is_lendable: true, available_to_borrow: true, available_to_browse: false } });
const cta = ocaid => document.getElementById(ocaid).querySelector('.cta-btn');

describe('loadAvailability', () => {
    test('asks for every book in one request', async () => {
        respond([]);
        await loadAvailability(mount('a00', 'b00'));

        const url = new URL(global.fetch.mock.calls[0][0], 'https://openlibrary.org');
        expect(global.fetch).toHaveBeenCalledTimes(1);
        expect(url.pathname).toBe('/search/editions.json');
        expect(url.searchParams.get('q')).toBe('ia:("a00" OR "b00")');
        expect(url.searchParams.get('fields')).toBe('availability');
    });

    test('swaps in the waitlist form when every copy is out', async () => {
        respond([out('a00'), free('b00')]);
        await loadAvailability(mount('a00', 'b00'));

        expect(cta('a00').textContent).toBe('Join Waitlist');
        expect(cta('a00').closest('form').getAttribute('action')).toBe('/borrow/ia/a00');
        expect(document.querySelector('#a00 template')).toBeNull();

        expect(cta('b00').textContent).toBe('Borrow');
        expect(document.querySelector('#b00 template')).not.toBeNull();
    });

    test('swaps in the checked-out version when the waitlist is closed', async () => {
        respond([waitlistClosed('a00')]);
        await loadAvailability(mount('a00'));

        expect(cta('a00').textContent).toBe('Learn More');
        expect(document.querySelector('#a00 template')).toBeNull();
    });

    test("a print-disabled patron's card swaps in Special Access when every copy is out", async () => {
        const specialAccess = ocaid => `
            <div class="result" id="${ocaid}">
                <div class="cta-button-group"><a class="cta-btn" href="/borrow/ia/${ocaid}?ref=ol">Borrow</a></div>
                <template data-ol-load-availability="${ocaid}" data-ol-availability="specialaccess">
                    <div class="cta-button-group"><a class="cta-btn" href="/borrow/ia/${ocaid}?ref=ol">Special Access</a></div>
                </template>
            </div>`;
        respond([waitlistClosed('pd00'), free('pd01')]);
        document.body.innerHTML = specialAccess('pd00') + specialAccess('pd01');
        await loadAvailability(document.querySelectorAll('template[data-ol-load-availability]'));

        expect(cta('pd00').textContent).toBe('Special Access');
        expect(document.querySelector('#pd00 template')).toBeNull();
        expect(cta('pd01').textContent).toBe('Borrow');
    });

    test('keeps keyboard focus on the button', async () => {
        respond([out('a00')]);
        const templates = mount('a00');
        cta('a00').focus();
        await loadAvailability(templates);

        expect(document.activeElement).toBe(cta('a00'));
        expect(document.activeElement.textContent).toBe('Join Waitlist');
    });

    test('leaves Borrow when the lookup fails', async () => {
        respond([out('a00')], false);
        const templates = mount('a00');
        await loadAvailability(templates);
        expect(cta('a00').textContent).toBe('Borrow');

        global.fetch = vi.fn(() => Promise.reject(new Error('offline')));
        await loadAvailability(templates);
        expect(cta('a00').textContent).toBe('Borrow');
    });
});

describe("another scan of a shelf row's work", () => {
    // A shelf's row names its work, and its menu has a Listen link.
    function mountShelf() {
        const templates = mount('a00');
        templates.forEach(template => (template.dataset.olWork = 'OL1W'));
        cta('a00').insertAdjacentHTML('afterend', '<a class="listen" href="/borrow/ia/a00?ref=ol&_autoReadAloud=show">Listen</a>');
        return templates;
    }
    function respondWith(editionDocs, work, ok = true) {
        global.fetch = vi.fn(url =>
            Promise.resolve(
                url.startsWith('/availability/v2')
                    ? { ok, json: () => Promise.resolve({ OL1W: work }) }
                    : { ok: true, json: () => Promise.resolve({ docs: editionDocs }) }
            )
        );
    }

    test('is borrowed instead when it has a copy free', async () => {
        respondWith([out('a00')], free('z99').availability);
        await loadAvailability(mountShelf());

        expect(global.fetch.mock.calls[1][0]).toBe('/availability/v2?type=openlibrary_work&ids=OL1W');
        expect(cta('a00').textContent).toBe('Borrow');
        expect(cta('a00').getAttribute('href')).toBe('/borrow/ia/z99?ref=ol');
        expect(document.querySelector('.listen').getAttribute('href')).toBe('/borrow/ia/z99?ref=ol&_autoReadAloud=show');
        expect(document.querySelector('#a00 template')).toBeNull();
    });

    test.each([
        ['is out too', out('z99').availability, true],
        ["can't be borrowed", { identifier: 'z99', is_lendable: false }, true],
        ["can't be looked up", null, false]
    ])('leaves the waitlist when it %s', async (_, work, ok) => {
        respondWith([out('a00')], work, ok);
        await loadAvailability(mountShelf());

        expect(cta('a00').textContent).toBe('Join Waitlist');
    });

    test("isn't looked up for a print-disabled patron, who gets Special Access to the row's own scan", async () => {
        respondWith([out('a00')], free('z99').availability);
        const [template, other] = mountShelf();
        other.remove();
        template.dataset.olAvailability = 'specialaccess';
        template.innerHTML = '<a class="cta-btn" href="/borrow/ia/a00?ref=ol">Special Access</a>';
        await loadAvailability([template]);

        expect(global.fetch).toHaveBeenCalledTimes(1);
        expect(cta('a00').textContent).toBe('Special Access');
    });

    test("isn't looked up while the row's own scan has a copy free", async () => {
        respondWith([free('a00')], free('z99').availability);
        await loadAvailability(mountShelf());

        expect(global.fetch).toHaveBeenCalledTimes(1);
        expect(cta('a00').getAttribute('href')).toBe('/borrow/ia/a00?ref=ol');
    });
});

describe('initLoadAvailability', () => {
    let observer;
    afterEach(() => observer?.disconnect());

    test('checks the page, then cards that arrive later, each once', async () => {
        respond([out('late00')]);
        mount('a00');
        observer = initLoadAvailability();
        await settle();
        expect(global.fetch).toHaveBeenCalledTimes(1);
        expect(askedFor(global.fetch.mock.calls[0])).toBe('ia:("a00")');

        // A lazy carousel's cards, set with innerHTML like lazy-carousel.js does.
        const carousel = document.createElement('div');
        carousel.innerHTML = cards('late00');
        document.body.appendChild(carousel);
        await settle();

        expect(global.fetch).toHaveBeenCalledTimes(2);
        expect(askedFor(global.fetch.mock.calls[1])).toBe('ia:("late00")');
        expect(cta('late00').textContent).toBe('Join Waitlist');
        expect(cta('a00').textContent).toBe('Borrow');
    });

    test('carousels that land together share a request', async () => {
        respond([]);
        document.body.innerHTML = '';
        observer = initLoadAvailability();
        for (const ocaid of ['b00', 'c00']) {
            const carousel = document.createElement('div');
            carousel.innerHTML = cards(ocaid);
            document.body.appendChild(carousel);
            await new Promise(resolve => setTimeout(resolve, 10));
        }
        await settle();

        expect(global.fetch).toHaveBeenCalledTimes(1);
        expect(askedFor(global.fetch.mock.calls[0])).toBe('ia:("b00" OR "c00")');
    });
});

test('splits a long list of books into requests of BATCH_SIZE', async () => {
    respond([]);
    const ocaids = Array.from({ length: BATCH_SIZE + 1 }, (_, i) => `id${i}`);
    await loadAvailability(mount(...ocaids));
    expect(global.fetch).toHaveBeenCalledTimes(2);
    expect(askedFor(global.fetch.mock.calls[1])).toBe(`ia:("id${BATCH_SIZE}")`);
});

describe('editions table rows', () => {
    test('a borrowable row with every copy out sorts as checked out, in the document or not', async () => {
        respond([out('a00'), free('b00')]);
        const rows = ['a00', 'b00'].map(ocaid => {
            const row = document.createElement('tr');
            row.innerHTML = `<td data-sort="cccc">${cards(ocaid)}</td>`;
            return row;
        });
        const table = document.createElement('table');
        table.append(...rows);
        await loadNewAvailability(table);

        expect(rows.map(row => row.cells[0].dataset.sort)).toEqual(['dddd', 'cccc']);
    });
});
