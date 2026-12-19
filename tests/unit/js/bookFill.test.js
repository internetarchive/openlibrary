import { init } from '../../../openlibrary/plugins/openlibrary/js/book-fill.js';

const flush = () => new Promise(resolve => setTimeout(resolve, 0));

/** A fetch whose responses the test hands back one at a time, in any order. */
function deferredFetch() {
    const calls = [];
    globalThis.fetch = vi.fn(
        (url, options) =>
            new Promise(resolve => {
                calls.push({ url, options, respond: (html, status = 200) => resolve(new Response(html, { status })) });
            })
    );
    return calls;
}

const panel = (field, inner = '') => `<div data-book-fill-panel data-field="${field}" data-trail="">${inner}</div>`;
const receipt = (field, value) =>
    `<div data-book-fill-done="saved" data-field="${field}" data-value="${value}"><button data-book-fill-undo>Undo</button></div>`;

let drawer;
let body;

// book-fill.js listens on document, so the page is built and wired once for the whole file.
beforeAll(() => {
    window.matchMedia = () => ({ matches: false });
    document.body.innerHTML = `
        <div class="edition-omniline-item edition-omniline-item--empty" data-book-fill-slot="publishers">
            <ol-button data-book-fill="publishers">Add</ol-button>
        </div>
        <div class="edition-omniline-item edition-omniline-item--empty" data-book-fill-slot="number_of_pages">
            <ol-button data-book-fill="number_of_pages">Add</ol-button>
        </div>
        <button data-book-fill="publish_date">Add date</button>
        <ol-drawer data-book-fill-drawer data-url="/tasks/fill/OL1M" data-msg-error="Something went wrong" data-msg-undo="Someone has changed it since">
            <div data-book-fill-body></div>
            <template data-book-fill-loading><div class="book-fill--loading"></div></template>
        </ol-drawer>`;
    drawer = document.querySelector('[data-book-fill-drawer]');
    body = drawer.querySelector('[data-book-fill-body]');
    init();
});

test('shows the placeholder while a field loads, then the form', async () => {
    const calls = deferredFetch();
    document.querySelector('[data-book-fill="publish_date"]').click();

    expect(drawer.open).toBe(true);
    expect(drawer.getAttribute('aria-busy')).toBe('true');
    expect(body.querySelector('.book-fill--loading')).not.toBeNull();
    expect(calls[0].url).toBe('/tasks/fill/OL1M/publish_date');

    calls[0].respond(panel('publish_date'));
    await flush();

    expect(body.querySelector('.book-fill--loading')).toBeNull();
    expect(body.querySelector('[data-book-fill-panel]').dataset.field).toBe('publish_date');
    expect(drawer.hasAttribute('aria-busy')).toBe(false);
});

test('a slow response does not replace the field opened after it', async () => {
    const calls = deferredFetch();
    document.querySelector('[data-book-fill="publishers"]').click();
    document.querySelector('[data-book-fill="publish_date"]').click();

    calls[1].respond(panel('publish_date'));
    await flush();
    calls[0].respond(panel('publishers'));
    await flush();

    expect(body.querySelector('[data-book-fill-panel]').dataset.field).toBe('publish_date');
    expect(drawer.hasAttribute('aria-busy')).toBe(false);
});

test('a saved answer fills its slot, and Undo puts the "Add" back', async () => {
    const calls = deferredFetch();
    document.querySelector('[data-book-fill="publishers"]').click();
    calls[0].respond(panel('publish_date', receipt('publishers', 'Vintage')));
    await flush();

    const slot = document.querySelector('.edition-omniline-item');
    expect(slot.textContent.trim()).toBe('Vintage');
    expect(slot.classList.contains('edition-omniline-item--empty')).toBe(false);
    expect(slot.hasAttribute('data-book-fill-slot')).toBe(false);

    body.querySelector('[data-book-fill-undo]').click();
    expect(calls[1].url).toBe('/tasks/fill/OL1M/publishers/undo');
    expect(calls[1].options.body.get('value')).toBe('Vintage');
    calls[1].respond(`<div data-book-fill-panel data-field="publishers" data-trail="" data-book-fill-undone="publishers"></div>`);
    await flush();

    const restored = document.querySelector('[data-book-fill-slot="publishers"]');
    expect(restored.classList.contains('edition-omniline-item--empty')).toBe(true);
    expect(restored.querySelector('[data-book-fill="publishers"]')).not.toBeNull();
});

test('a failed load says so in the drawer', async () => {
    const calls = deferredFetch();
    document.querySelector('[data-book-fill="publish_date"]').click();
    calls[0].respond('', 500);
    await flush();

    expect(body.querySelector('[role="alert"]').textContent).toBe('Something went wrong');
    expect(drawer.hasAttribute('aria-busy')).toBe(false);
});

test('a field marked not found takes its "Add" off the page', async () => {
    const calls = deferredFetch();
    document.querySelector('[data-book-fill="number_of_pages"]').click();
    calls[0].respond(panel('publish_date', '<div data-book-fill-done="notfound" data-field="number_of_pages"></div>'));
    await flush();

    expect(document.querySelector('[data-book-fill-slot="number_of_pages"]')).toBeNull();
    expect(document.querySelector('[data-book-fill="number_of_pages"]')).toBeNull();
});

test('an Undo refused because the field changed since says so and keeps the value', async () => {
    const calls = deferredFetch();
    document.querySelector('[data-book-fill="publishers"]').click();
    calls[0].respond(panel('publish_date', receipt('publishers', 'Vintage')));
    await flush();

    const done = body.querySelector('[data-book-fill-done]');
    done.querySelector('[data-book-fill-undo]').click();
    calls[1].respond('', 409);
    await flush();

    expect(done.querySelector('[data-book-fill-undo]')).toBeNull();
    expect(done.nextElementSibling.getAttribute('role')).toBe('alert');
    expect(done.nextElementSibling.textContent).toBe('Someone has changed it since');
    expect(document.querySelector('.edition-omniline-item').textContent.trim()).toBe('Vintage');
});

test('a trigger in a shadow root opens the drawer, and its save is announced', async () => {
    const calls = deferredFetch();
    const host = document.body.appendChild(document.createElement('div'));
    host.attachShadow({ mode: 'open' }).innerHTML = '<button data-book-fill="languages">Add</button>';
    const heard = [];
    document.addEventListener('ol-book-fill-change', event => heard.push(event.detail), { once: true });

    host.shadowRoot.querySelector('button').click();
    expect(calls[0].url).toContain('/languages');
    calls[0].respond(panel('languages', receipt('languages', 'English')));
    await flush();

    expect(heard).toEqual([{ field: 'languages', outcome: 'saved', value: 'English' }]);
    host.remove();
});
