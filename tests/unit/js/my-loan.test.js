import { loadAvailability } from '../../../openlibrary/plugins/openlibrary/js/load-availability';
import { initMyLoan } from '../../../openlibrary/plugins/openlibrary/js/my-loan';

// What LoanStatus.html.jinja renders on the book page for a signed-in reader, with load-availability's templates too.
function mount(ocaid = 'a00') {
    document.body.innerHTML = `
        <div id="cta">
            <div class="cta-button-group book-preview-buttons"><a class="preview-btn">Preview</a></div>
            <template data-ol-my-loan="${ocaid}" data-ol-my-loan-state="borrowed">
                <div class="cta-button-group"><a class="cta-btn" href="/borrow/ia/${ocaid}?ref=ol">Read</a></div>
                <form action="/borrow/ia/${ocaid}" method="post" class="return-form"><ol-button>Return book</ol-button></form>
            </template>
            <template data-ol-my-loan="${ocaid}" data-ol-my-loan-state="waiting">
                <p class="waitinglist-message"></p>
                <div class="cta-button-group"><a class="cta-btn cta-btn--borrow" href="/borrow/ia/${ocaid}?ref=ol">Borrow</a></div>
                <form method="post" action="/borrow/ia/${ocaid}" class="leave-waitlist">
                    <div class="cta-button-group"><button type="submit" class="cta-btn">Leave waiting list</button></div>
                </form>
            </template>
            <div class="cta-button-group"><a class="cta-btn" href="/borrow/ia/${ocaid}?ref=ol">Borrow</a></div>
            <template data-ol-load-availability="${ocaid}" data-ol-availability="waitlist">
                <form method="post" action="/borrow/ia/${ocaid}" class="join-waitlist">
                    <div class="cta-button-group"><button type="submit" class="cta-btn">Join Waitlist</button></div>
                </form>
            </template>
            <template data-ol-my-loan-end></template>
        </div>`;
}

function respond(body, ok = true) {
    global.fetch = vi.fn(() => Promise.resolve({ ok, json: () => Promise.resolve(body) }));
}

const ctas = () => [...document.querySelectorAll('#cta .cta-btn')].map(el => el.textContent);

describe('initMyLoan', () => {
    test('shows Read and Return for a book the reader has out, with when it is due', async () => {
        mount();
        respond({ loans: [{ ocaid: 'a00', expiry: '2026-12-24 04:27:39' }], waiting: [] });
        await initMyLoan();

        expect(global.fetch).toHaveBeenCalledWith('/account/loans.json');
        expect(ctas()).toEqual(['Read']);
        expect(document.querySelector('.return-form time').dateTime).toBe('2026-12-24T04:27:39.000Z');
        expect(document.querySelector('#cta template')).toBeNull();
        expect(document.querySelector('.preview-btn')).not.toBeNull();
    });

    test('keeps keyboard focus on the button it replaces', async () => {
        mount();
        document.querySelector('#cta .cta-btn').focus();
        respond({ loans: [{ ocaid: 'a00' }], waiting: [] });
        await initMyLoan();

        expect(document.activeElement.textContent).toBe('Read');
    });

    test('asks before returning the book, like the server-rendered Return button', async () => {
        mount();
        respond({ loans: [{ ocaid: 'a00' }], waiting: [] });
        await initMyLoan();
        window.confirm = vi.fn(() => false);
        const submit = new Event('submit', { cancelable: true });
        document.querySelector('.return-form').dispatchEvent(submit);

        expect(window.confirm).toHaveBeenCalled();
        expect(submit.defaultPrevented).toBe(true);
    });

    test('shows Read and Return for a loan with no expiry yet', async () => {
        mount();
        respond({ loans: [{ ocaid: 'a00', expiry: null }], waiting: [] });
        await initMyLoan();

        expect(ctas()).toEqual(['Read']);
        expect(document.querySelector('.return-form time')).toBeNull();
    });

    test('drops the "unavailable" banner and marks the page borrowed for a book the reader has out', async () => {
        mount();
        document.body.insertAdjacentHTML('afterbegin', '<div class="nav-bar-banner"><ol-banner>Unavailable</ol-banner></div>');
        document.body.insertAdjacentHTML('beforeend', '<div id="contentBody" data-lending-state="checkedout"></div>');
        respond({ loans: [{ ocaid: 'a00' }], waiting: [] });
        await initMyLoan();

        expect(document.querySelector('.nav-bar-banner')).toBeNull();
        expect(document.getElementById('contentBody').dataset.lendingState).toBe('borrowed');
    });

    test('keeps the banner for a reader who is only in line', async () => {
        mount();
        document.body.insertAdjacentHTML('afterbegin', '<div class="nav-bar-banner"><ol-banner>Unavailable</ol-banner></div>');
        respond({ loans: [], waiting: [{ identifier: 'a00', position: 2, wl_size: 3 }] });
        await initMyLoan();

        expect(document.querySelector('.nav-bar-banner')).not.toBeNull();
    });

    test.each([
        [1, 1, 'You are next on the waiting list'],
        [3, 5, 'You are #3 of 5 on the waiting list.']
    ])('shows a reader at %i of %i their place in line', async (position, size, message) => {
        mount();
        respond({ loans: [], waiting: [{ identifier: 'a00', position, wl_size: size, status: 'waiting' }] });
        await initMyLoan();

        expect(ctas()).toEqual(['Leave waiting list']);
        expect(document.querySelector('.waitinglist-message').textContent).toBe(message);
    });

    test('offers Borrow to a reader whose turn has come, and drops the "unavailable" banner', async () => {
        mount();
        document.body.insertAdjacentHTML('afterbegin', '<div class="nav-bar-banner"><ol-banner>Unavailable</ol-banner></div>');
        document.body.insertAdjacentHTML('beforeend', '<div id="contentBody" data-lending-state="checkedout"></div>');
        respond({ loans: [], waiting: [{ identifier: 'a00', position: 1, wl_size: 2, status: 'available' }] });
        await initMyLoan();

        expect(ctas()).toEqual(['Borrow', 'Leave waiting list']);
        expect(document.querySelector('.nav-bar-banner')).toBeNull();
        expect(document.getElementById('contentBody').dataset.lendingState).toBe('borrowable');
    });

    test.each([
        ['another book', { loans: [{ ocaid: 'b00' }], waiting: [{ identifier: 'c00', position: 1, wl_size: 1 }] }, true],
        ['a failed lookup', {}, false]
    ])('leaves the button alone for %s', async (_case, body, ok) => {
        mount();
        respond(body, ok);
        await initMyLoan();

        expect(ctas()).toEqual(['Borrow']);
        expect(document.querySelectorAll('#cta template[data-ol-my-loan]')).toHaveLength(2);
    });

    test('leaves the button alone when the request throws', async () => {
        mount();
        global.fetch = vi.fn(() => Promise.reject(new Error('offline')));
        await initMyLoan();

        expect(ctas()).toEqual(['Borrow']);
    });

    test("an availability lookup that finishes after the reader's loan is shown changes nothing", async () => {
        mount();
        const templates = document.querySelectorAll('template[data-ol-load-availability]');
        respond({ loans: [{ ocaid: 'a00' }], waiting: [] });
        await initMyLoan();
        respond({ docs: [{ availability: { identifier: 'a00', is_lendable: true, available_to_waitlist: true } }] });
        await loadAvailability(templates);

        expect(ctas()).toEqual(['Read']);
    });
});
