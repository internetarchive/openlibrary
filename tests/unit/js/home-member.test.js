/**
 * The signed-in reader's section at the top of the home page.
 */
import { initHomeMember } from '../../../openlibrary/plugins/openlibrary/js/home-member.js';

/** What home/member.html.jinja renders for the loans half: one book that posts a form, one that links to the reader. */
const LOANS = `
    <div class="home-now__loans">
        <form class="home-now__action" method="post" action="/books/OL1M/x/borrow">
            <ol-button type="submit"><button type="submit" hidden></button>Borrow</ol-button>
        </form>
        <div class="home-now__action">
            <ol-button href="/borrow/ia/abc">Read</ol-button>
        </div>
        <ol-button class="elsewhere" href="/account/loans">See all</ol-button>
    </div>`;

/** The skeleton home/index.html.jinja leaves, filled by initHomeMember with the loans half only. */
async function mount() {
    document.body.dataset.userKey = '/people/reader';
    document.body.innerHTML = `
        <div class="home-member-slot">
            <section class="home-now home-now--skeleton">
                <div class="home-now__loans"></div>
                <div class="home-now__shelves"></div>
            </section>
        </div>`;
    globalThis.fetch = vi.fn(url => Promise.resolve(new Response(JSON.stringify({ partials: url.searchParams.get('part') === 'loans' ? LOANS : '' }))));
    await initHomeMember(document.querySelector('.home-member-slot'));
    // ol-button isn't registered here, so give its tags the one thing relied on: `loading` reflected to an attribute.
    document.querySelectorAll('ol-button').forEach(button => {
        Object.defineProperty(button, 'loading', {
            get: () => button.hasAttribute('loading'),
            set: on => {
                button.toggleAttribute('loading', Boolean(on));
            }
        });
    });
    return {
        form: document.querySelector('form.home-now__action'),
        submit: document.querySelector('form.home-now__action ol-button'),
        link: document.querySelector('div.home-now__action ol-button'),
        elsewhere: document.querySelector('.elsewhere')
    };
}

const submitWith = (form, submitter) => form.dispatchEvent(new SubmitEvent('submit', { submitter, bubbles: true, cancelable: true }));
const click = (el, init = {}) => el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, ...init }));

describe('home-member: a pressed button shows it is loading', () => {
    test('a form button spins once its form is submitted', async () => {
        const { form, submit, link } = await mount();

        submitWith(form, submit.querySelector('button'));

        expect(submit.loading).toBe(true);
        expect(link.loading).toBe(false);
    });

    test('a form button stays as it is when the submit is cancelled', async () => {
        const { form, submit } = await mount();
        form.addEventListener('submit', e => e.preventDefault());

        submitWith(form, submit.querySelector('button'));

        expect(submit.loading).toBe(false);
    });

    test('a form submitted without a button spins nothing', async () => {
        const { form, submit } = await mount();

        submitWith(form, null);

        expect(submit.loading).toBe(false);
    });

    test('a link button spins on a plain click', async () => {
        const { link, submit } = await mount();

        click(link);

        expect(link.loading).toBe(true);
        expect(submit.loading).toBe(false);
    });

    test.each([
        ['with the meta key', { metaKey: true }],
        ['with the ctrl key', { ctrlKey: true }],
        ['with the shift key', { shiftKey: true }],
        ['with the alt key', { altKey: true }],
        ['with the middle button', { button: 1 }]
    ])('a link button stays as it is on a click %s, which opens elsewhere', async (_name, init) => {
        const { link } = await mount();

        click(link, init);

        expect(link.loading).toBe(false);
    });

    test('a link button stays as it is when its click is cancelled', async () => {
        const { link } = await mount();
        link.addEventListener('click', e => e.preventDefault());

        click(link);

        expect(link.loading).toBe(false);
    });

    test('a click spins neither a form button nor a button outside a book', async () => {
        const { submit, elsewhere } = await mount();

        click(submit);
        click(elsewhere);

        expect(submit.loading).toBe(false);
        expect(elsewhere.loading).toBe(false);
    });

    test('coming back to the page stops the spinners', async () => {
        const { form, submit, link } = await mount();
        submitWith(form, submit.querySelector('button'));
        click(link);

        window.dispatchEvent(new Event('pageshow'));

        expect(submit.loading).toBe(false);
        expect(link.loading).toBe(false);
    });
});
