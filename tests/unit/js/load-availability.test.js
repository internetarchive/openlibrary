import { loadAvailability } from '../../../openlibrary/plugins/openlibrary/js/load-availability';

// What LoanStatus.html.jinja renders for a Borrow built from Solr's ebook_access.
function mount(...ocaids) {
    document.body.innerHTML = ocaids
        .map(
            ocaid => `
            <div class="result" id="${ocaid}">
                <div class="cta-button-group"><a class="cta-btn" href="/borrow/ia/${ocaid}?ref=ol">Borrow</a></div>
                <template data-ol-load-availability="${ocaid}">
                    <form method="post" action="/borrow/ia/${ocaid}" class="join-waitlist">
                        <div class="cta-button-group"><button type="submit" class="cta-btn">Join Waitlist</button></div>
                    </form>
                </template>
            </div>`
        )
        .join('');
    return document.querySelectorAll('template[data-ol-load-availability]');
}

function respond(docs, ok = true) {
    global.fetch = vi.fn(() => Promise.resolve({ ok, json: () => Promise.resolve({ docs }) }));
}

const out = identifier => ({ availability: { identifier, is_lendable: true, available_to_borrow: false, available_to_browse: false } });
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
