/**
 * Unit tests for <ol-cover-manager>: what it lists, when replacing a cover asks
 * why, how picking and removing read in the footer, and the exact payload Save
 * sends. Network is stubbed at `fetch`.
 */
import '../../../openlibrary/components/lit/OlCoverManager.js';

const STATE = {
    key: '/books/OL1M',
    current: 'img:10',
    items: [
        { id: 'suggestion:archive-cover', kind: 'archive_cover', suggestion: 'archive-cover', image_id: null, thumb: 'scan-cover.jpg' },
        { id: 'suggestion:archive-title', kind: 'archive_title', suggestion: 'archive-title', image_id: null, thumb: 'scan-title.jpg' },
        {
            id: 'img:10',
            kind: 'upload',
            image_id: 10,
            thumb: '10-M.jpg',
            added_by: { key: '/people/ada', name: 'Ada' },
            created: '2024-03-02T00:00:00',
            width: 1200,
            height: 1800
        },
        { id: 'img:11', kind: 'upload', image_id: 11, thumb: '11-M.jpg', added_by: null, created: null }
    ]
};

/** An edition with no cover of its own: the page shows its Internet Archive scan. */
const FALLBACK = {
    key: '/books/OL1M',
    current: null,
    suggested: 'suggestion:archive-cover',
    items: STATE.items.slice(0, 2)
};

const NO_COVER = {
    key: '/books/OL1M',
    current: null,
    items: [{ id: 'suggestion:amazon', kind: 'amazon', suggestion: 'amazon', image_id: null, thumb: 'amazon.jpg', isbn: '0140449132' }]
};

let calls;

function stubFetch(routes = {}) {
    calls = [];
    global.fetch = vi.fn(async (url, init = {}) => {
        calls.push({ url, init });
        const reply = routes[`${init.method ?? 'GET'} ${url}`] ?? { body: STATE };
        if (reply.network) throw new TypeError('Failed to fetch');
        // `proxy`: an answer from nginx or the firewall, which isn't JSON.
        const headers = new Headers({ 'content-type': reply.proxy ? 'text/html' : 'application/json' });
        return { ok: reply.ok ?? true, status: reply.status ?? (reply.ok === false ? 400 : 200), statusText: '', headers, json: async () => reply.body };
    });
}

beforeAll(() => {
    global.URL.createObjectURL = () => 'blob:preview';
    global.URL.revokeObjectURL = () => {};
    // jsdom never loads images: "missing" 404s, "blank" is Amazon's 1x1 GIF, anything else is a cover.
    global.Image = class {
        set src(url) {
            setTimeout(() => {
                if (url.includes('missing')) return this.onerror?.();
                this.naturalWidth = url.includes('blank') ? 1 : 300;
                this.naturalHeight = url.includes('blank') ? 1 : 450;
                this.onload?.();
            });
        }
    };
});

const q = (el, selector) => el.renderRoot.querySelector(selector);
const qa = (el, selector) => [...el.renderRoot.querySelectorAll(selector)];
const status = el => q(el, '.status').textContent.trim();
const saveButton = el => q(el, 'ol-button[variant="primary"]');
const picks = el => qa(el, '.row input[type="radio"]');
const rows = el => qa(el, '.row');
const picked = el => picks(el).filter(input => input.checked);
const slotImage = (el, slot) => q(el, `.slot.${slot} img`)?.getAttribute('src');
const currentPick = el => picks(el).find(b => b.getAttribute('aria-label').endsWith('(current cover)'));
const file = (name, type, size = 10) => new File([new Uint8Array(size)], name, { type });
const formFields = body => ({
    ...Object.fromEntries([...body].filter(([name]) => name !== 'files' && name !== 'removed')),
    removed: body.getAll('removed')
});
const savePost = () => calls.find(c => c.init.method === 'POST');
/** A save's form fields as sent, with `removed` gathered from its repeats; its files are under `files`. */
const sent = () => formFields(savePost().init.body);

async function chooseReason(el, value, note) {
    const select = q(el, '.reason select');
    select.value = value;
    select.dispatchEvent(new Event('change'));
    await el.updateComplete;
    await el.updateComplete;
    if (note !== undefined) {
        const input = q(el, '.reason .note');
        input.value = note;
        input.dispatchEvent(new Event('input'));
        await el.updateComplete;
    }
}

async function mount(docKey = '/books/OL1M') {
    const el = document.createElement('ol-cover-manager');
    el.docKey = docKey;
    document.body.appendChild(el);
    await vi.waitFor(() => expect(el._loadState).toBe('ready'));
    await el.updateComplete;
    return el;
}

afterEach(() => {
    document.body.innerHTML = '';
});

describe('ol-cover-manager listing', () => {
    test('loads the covers endpoint and lists suggestions before uploads', async () => {
        stubFetch();
        const el = await mount();
        expect(calls[0].url).toBe('/books/OL1M/covers.json');
        const labels = picks(el).map(b => b.getAttribute('aria-label'));
        expect(labels).toEqual([
            'Internet Archive, Cover',
            'Internet Archive, Title page',
            'Uploaded by Ada, 1,200 × 1,800 px (current cover)',
            'Uploaded cover, Image 11'
        ]);
    });

    test('Amazon’s cover is named by its source, with the size of the image it loaded', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: NO_COVER } });
        const el = await mount();
        expect(picks(el).map(b => b.getAttribute('aria-label'))).toEqual(['Amazon, 300 × 450 px']);
        expect([...rows(el)[0].querySelectorAll('.meta .detail')].map(d => d.textContent)).toEqual(['300 × 450 px']);
    });

    test('an upload’s row shows its size, not its date', async () => {
        stubFetch();
        const el = await mount();
        const row = rows(el).find(r => r.textContent.includes('Uploaded by Ada'));
        expect([...row.querySelectorAll('.meta .detail')].map(d => d.textContent)).toEqual(['1,200 × 1,800 px']);
    });

    test('a suggestion whose image doesn’t exist is never listed, not even briefly', async () => {
        const items = [
            { ...NO_COVER.items[0], thumb: 'amazon-blank.gif' },
            { id: 'suggestion:archive-title', kind: 'archive_title', suggestion: 'archive-title', image_id: null, thumb: 'missing-title.jpg' }
        ];
        stubFetch({ 'GET /books/OL1M/covers.json': { body: { ...NO_COVER, items } } });
        const el = document.createElement('ol-cover-manager');
        el.docKey = '/books/OL1M';
        const listed = [];
        document.body.appendChild(el);
        // Sample every render until the dialog settles: neither row may ever appear.
        await vi.waitFor(async () => {
            await el.updateComplete;
            listed.push(...picks(el));
            expect(el._loadState).toBe('ready');
        });
        await new Promise(resolve => setTimeout(resolve));
        await el.updateComplete;
        expect(listed).toHaveLength(0);
        expect(picks(el)).toHaveLength(0);
    });

    test('author records use the photos endpoint', async () => {
        stubFetch();
        const el = document.createElement('ol-cover-manager');
        el.docKey = '/authors/OL1A';
        document.body.appendChild(el);
        await vi.waitFor(() => expect(calls[0]?.url).toBe('/authors/OL1A/photos.json'));
    });

    test('opens with the current cover selected and in its slot, the New slot empty, and nothing asked', async () => {
        stubFetch();
        const el = await mount();
        expect(picked(el)).toHaveLength(1);
        expect(picked(el)[0].getAttribute('aria-label')).toContain('current cover');
        expect(q(el, '.slot.current .overline').textContent).toBe('Current cover');
        expect(slotImage(el, 'current')).toBe('10-M.jpg');
        expect(q(el, '.slot.new .overline').textContent).toBe('New cover');
        expect(q(el, '.slot.new .slot-empty ol-button')).toBeNull();
        expect(q(el, '.panel .overline').textContent).toBe('Images');
        expect(q(el, '.reason')).toBeNull();
        expect(q(el, '.slot.new .slot-note')).toBeNull();
        expect(status(el)).toBe('');
        expect(saveButton(el).disabled).toBe(true);
    });

    test('a record with no image and nothing to suggest opens on one wide drop zone, with no Save', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: { key: '/books/OL1M', current: null, items: [] } } });
        const el = await mount();
        expect(q(el, '.empty')).not.toBeNull();
        expect(q(el, '.slot')).toBeNull();
        expect(q(el, '.empty ol-button[variant="primary"]').textContent.trim()).toBe('Upload an image');
        expect(q(el, '.footer ol-button[variant="primary"]')).toBeNull();

        el._addFiles([file('cover.png', 'image/png')]);
        await el.updateComplete;
        expect(q(el, '.empty')).toBeNull();
        expect(rows(el)).toHaveLength(1);
    });

    test('a book without a cover has only the New slot, empty until something is picked', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: NO_COVER } });
        const el = await mount();
        expect(q(el, '.slot.current')).toBeNull();
        expect(q(el, '.slot.new .slot-empty')).not.toBeNull();
        expect(picked(el)).toHaveLength(0);
        picks(el)[0].click();
        await el.updateComplete;
        expect(q(el, '.slot.new .slot-empty')).toBeNull();
        expect(slotImage(el, 'new')).toBe('amazon.jpg');
        expect(q(el, '.reason')).toBeNull();
        expect(saveButton(el).disabled).toBe(false);
    });

    test('a scan page that fails to load is dropped', async () => {
        stubFetch();
        const el = await mount();
        qa(el, '.row img')[1].dispatchEvent(new Event('error'));
        await el.updateComplete;
        expect(picks(el)).toHaveLength(3);
    });

    test('an image already on the record stays listed when its thumbnail fails to load', async () => {
        const imported = { id: 'img:20', kind: 'archive_cover', image_id: 20, thumb: '20-M.jpg' };
        stubFetch({ 'GET /books/OL1M/covers.json': { body: { ...STATE, items: [imported, ...STATE.items.slice(1)] } } });
        const el = await mount();
        qa(el, '.row img')[0].dispatchEvent(new Event('error'));
        await el.updateComplete;
        expect(picks(el)).toHaveLength(4);
    });

    test('a failed load offers a retry', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { ok: false, body: {} } });
        const el = document.createElement('ol-cover-manager');
        el.docKey = '/books/OL1M';
        document.body.appendChild(el);
        await vi.waitFor(() => expect(el._loadState).toBe('error'));
        await el.updateComplete;
        expect(q(el, '[role="alert"]').textContent).toContain('couldn’t be loaded');
    });
});

describe('ol-cover-manager choosing and removing', () => {
    test('picking another image fills the New slot beside the current cover, and picking the current row empties it', async () => {
        stubFetch();
        const el = await mount();
        picks(el)[0].click();
        await el.updateComplete;
        expect(slotImage(el, 'new')).toBe('scan-cover.jpg');
        expect(slotImage(el, 'current')).toBe('10-M.jpg');
        currentPick(el).click();
        await el.updateComplete;
        expect(el._selected).toBe('img:10');
        expect(q(el, '.slot.new .slot-empty')).not.toBeNull();
        expect(q(el, '.reason')).toBeNull();
    });

    test('suggestions have no Remove; every attached image has one, the current cover too', async () => {
        stubFetch();
        const el = await mount();
        const removable = rows(el).filter(row => row.querySelector('.text-action.danger'));
        expect(removable.map(row => row.querySelector('input').getAttribute('aria-label'))).toEqual([
            'Uploaded by Ada, 1,200 × 1,800 px (current cover)',
            'Uploaded cover, Image 11'
        ]);
    });

    test('removing the only cover leaves the book with none, without asking why, and Undo brings it back', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: { ...STATE, items: [STATE.items[2]] } } });
        const el = await mount();
        rows(el)[0].querySelector('.text-action.danger').click();
        await el.updateComplete;
        expect(el._selected).toBeNull();
        expect(status(el)).toBe('1 image will be removed. The book will have no cover.');
        expect(q(el, '.reason')).toBeNull();
        expect(saveButton(el).disabled).toBe(false);
        rows(el)[0].querySelector('.text-action:not(.danger)').click();
        await el.updateComplete;
        expect(el._selected).toBe('img:10');
        expect(saveButton(el).disabled).toBe(true);
    });

    test('Remove and Undo are one button, so keyboard focus stays on it', async () => {
        stubFetch();
        const el = await mount();
        const button = rows(el)[3].querySelector('.text-action');
        button.focus();
        button.click();
        await el.updateComplete;
        expect(el.renderRoot.activeElement).toBe(button);
        expect(button.textContent.trim()).toBe('Undo');
        button.click();
        await el.updateComplete;
        expect(el.renderRoot.activeElement).toBe(button);
        expect(button.textContent.trim()).toBe('Remove');
    });

    test('removing the current cover picks the next image the book has', async () => {
        stubFetch();
        const el = await mount();
        el._remove(STATE.items[2]);
        await el.updateComplete;
        expect(el._selected).toBe('img:11');
        expect(q(el, '.reason')).not.toBeNull();
    });

    test('a copy imported from a suggestion can be removed', async () => {
        const imported = { id: 'img:20', kind: 'archive_cover', image_id: 20, thumb: '20-M.jpg' };
        stubFetch({ 'GET /books/OL1M/covers.json': { body: { ...STATE, items: [imported, ...STATE.items.slice(1)] } } });
        const el = await mount();
        expect(rows(el)[0].querySelector('.text-action.danger')).not.toBeNull();
    });

    test('the current cover can be removed once something else is picked', async () => {
        stubFetch();
        const el = await mount();
        picks(el)[0].click();
        await el.updateComplete;
        expect(rows(el)[2].querySelector('.text-action.danger')).not.toBeNull();
    });

    test('remove disables the row and Undo restores it, with no reason asked', async () => {
        stubFetch();
        const el = await mount();
        const row = () => rows(el)[3];
        row().querySelector('.text-action.danger').click();
        await el.updateComplete;
        expect(row().querySelector('input').disabled).toBe(true);
        expect(row().querySelector('.removed-tag').textContent).toBe('Removed');
        // The count is for screen readers, which don't get the tag.
        expect(status(el)).toBe('1 image will be removed.');
        expect(q(el, '.status .visually-hidden').textContent).toContain('1 image will be removed.');
        expect(q(el, '.reason')).toBeNull();
        expect(saveButton(el).disabled).toBe(false);
        row().querySelector('.text-action:not(.danger)').click();
        await el.updateComplete;
        expect(row().querySelector('input').disabled).toBe(false);
        expect(row().querySelector('.removed-tag')).toBeNull();
        expect(saveButton(el).disabled).toBe(true);
    });
});

describe('ol-cover-manager asking why', () => {
    test('replacing a book’s own cover asks why, without holding Save back', async () => {
        stubFetch();
        const el = await mount();
        picks(el)[1].click();
        await el.updateComplete;
        expect(q(el, '.reason')).not.toBeNull();
        expect(q(el, '.footer .reason label').textContent).toBe('Why are you replacing it?');
        expect(qa(el, '.reason option').map(o => o.textContent.trim())).toEqual([
            'Choose a reason',
            'Wrong cover',
            'Better image',
            'Not the front cover',
            'Something else'
        ]);
        expect(status(el)).toBe('');
        expect(saveButton(el).disabled).toBe(false);
        await chooseReason(el, 'not_front');
        expect(el._reason).toBe('not_front');
        expect(q(el, '.reason .note')).toBeNull();
        expect(status(el)).toBe('');
        expect(saveButton(el).disabled).toBe(false);
    });

    test('“Something else” opens a note and puts focus in it', async () => {
        stubFetch();
        const el = await mount();
        picks(el)[0].click();
        await el.updateComplete;
        await chooseReason(el, 'other');
        expect(el.renderRoot.activeElement).toBe(q(el, '.reason .note'));
        expect(saveButton(el).disabled).toBe(false);
    });

    test('adding a spare image beside the current cover never asks', async () => {
        stubFetch();
        const el = await mount();
        el._addFiles([file('c.jpg', 'image/jpeg')]);
        expect(el._selected).toBe('local:1');
        await el.updateComplete;
        // The upload is picked as the new cover, so the question appears; picking the current cover again withdraws it.
        expect(q(el, '.reason')).not.toBeNull();
        currentPick(el).click();
        await el.updateComplete;
        expect(q(el, '.reason')).toBeNull();
        expect(status(el)).toBe('1 new image will be added.');
        expect(saveButton(el).disabled).toBe(false);
    });

    test('a scan shown in place of a cover is neither current nor picked, and says it isn’t saved once picked', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: FALLBACK } });
        const el = await mount();
        expect(q(el, '.slot.current')).toBeNull();
        expect(currentPick(el)).toBeUndefined();
        expect(picked(el)).toEqual([]);
        expect(q(el, '.slot.new .slot-empty')).not.toBeNull();
        expect(q(el, '.slot.new .slot-note')).toBeNull();
        expect(saveButton(el).disabled).toBe(true);
        picks(el)[0].click();
        await el.updateComplete;
        expect(slotImage(el, 'new')).toBe('scan-cover.jpg');
        expect(q(el, '.slot.new .slot-note').textContent).toContain('isn’t saved as the cover yet');
        expect(saveButton(el).disabled).toBe(false);
        picks(el)[1].click();
        await el.updateComplete;
        expect(slotImage(el, 'new')).toBe('scan-title.jpg');
        expect(q(el, '.slot.new .slot-note')).toBeNull();
        expect(q(el, '.reason')).toBeNull();
    });

    test('saves the suggested scan as the cover', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: FALLBACK }, 'POST /books/OL1M/covers.json': { body: { cover_id: 77 } } });
        const el = await mount();
        picks(el)[0].click();
        await el._save();
        expect(sent()).toEqual({ suggestion: 'archive-cover', removed: [] });
    });

    test('an author photo never asks', async () => {
        stubFetch({
            'GET /authors/OL1A/photos.json': {
                body: {
                    key: '/authors/OL1A',
                    current: 'img:5',
                    items: [
                        { id: 'img:5', kind: 'upload', image_id: 5, thumb: '5.jpg' },
                        { id: 'img:6', kind: 'upload', image_id: 6, thumb: '6.jpg' }
                    ]
                }
            }
        });
        const el = await mount('/authors/OL1A');
        picks(el)[1].click();
        await el.updateComplete;
        expect(q(el, '.reason')).toBeNull();
        expect(saveButton(el).disabled).toBe(false);
    });

    test('titles the dialog for adding when a scan stands in for the cover', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: FALLBACK } });
        // ol-dialog isn't registered here; an open stand-in is enough for the manager to load and title it.
        const dialog = document.createElement('ol-dialog');
        dialog.open = true;
        const el = document.createElement('ol-cover-manager');
        el.docKey = '/books/OL1M';
        dialog.appendChild(el);
        document.body.appendChild(dialog);
        await vi.waitFor(() => expect(el._loadState).toBe('ready'));
        expect(dialog.label).toBe('Add a cover');
    });
});

describe('ol-cover-manager upload button', () => {
    const uploadButtons = el => qa(el, 'ol-button').filter(button => button.querySelector('ol-icon[name="upload"]'));
    const reselectCurrent = el => {
        picks(el)[0].click();
        currentPick(el).click();
    };
    const addFile = el => el._addFiles([file('c.jpg', 'image/jpeg')]);

    test.each([
        ['a cover, nothing picked', STATE, null, '.list-head'],
        ['a cover, a scan picked', STATE, el => picks(el)[0].click(), '.list-head'],
        ['a cover, a new file picked', STATE, addFile, '.list-head'],
        ['a cover, then the current one picked again', STATE, reselectCurrent, '.list-head'],
        ['only a scan, nothing picked', FALLBACK, null, '.list-head'],
        ['only a scan, picked', FALLBACK, el => picks(el)[0].click(), '.list-head'],
        ['suggestions, none picked', NO_COVER, null, '.list-head'],
        ['no images at all', { ...NO_COVER, items: [] }, null, '.empty'],
        ['no images, then a new file', { ...NO_COVER, items: [] }, addFile, '.list-head']
    ])('is offered exactly once: %s', async (_name, body, act, place) => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body } });
        const el = await mount();
        act?.(el);
        await el.updateComplete;
        const buttons = uploadButtons(el);
        expect(buttons).toHaveLength(1);
        expect(buttons[0].closest(place)).not.toBeNull();

        const openPicker = vi.spyOn(q(el, 'input[type="file"]'), 'click').mockImplementation(() => {});
        buttons[0].click();
        expect(openPicker).toHaveBeenCalledTimes(1);
    });

    test('is the same button before and after a file is added, so keyboard focus stays on it', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: FALLBACK } });
        const el = await mount();
        const [button] = uploadButtons(el);
        addFile(el);
        await el.updateComplete;
        expect(uploadButtons(el)).toEqual([button]);
        expect(button.isConnected).toBe(true);
    });

    test('a picked scan that fails to load is dropped, leaving the New slot open for an upload', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: FALLBACK } });
        const el = await mount();
        picks(el)[0].click();
        await el.updateComplete;
        qa(el, '.row img')[0].dispatchEvent(new Event('error'));
        await el.updateComplete;
        expect(picks(el)).toHaveLength(1);
        expect(picked(el)).toEqual([]);
        expect(q(el, '.slot.new .slot-empty')).not.toBeNull();
        expect(saveButton(el).disabled).toBe(true);
    });

    test('a picked scan that fails to load gives the pick back to the current cover', async () => {
        stubFetch();
        const el = await mount();
        picks(el)[0].click();
        await el.updateComplete;
        qa(el, '.row img')[0].dispatchEvent(new Event('error'));
        await el.updateComplete;
        expect(el._selected).toBe(STATE.current);
        expect(saveButton(el).disabled).toBe(true);
    });

    test('removing a new file leaves nothing picked when the book has only a scan', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: FALLBACK } });
        const el = await mount();
        addFile(el);
        await el.updateComplete;
        q(el, '.row .text-action.danger').click();
        await el.updateComplete;
        expect(picked(el)).toEqual([]);
        expect(q(el, '.slot.new .slot-empty')).not.toBeNull();
        expect(saveButton(el).disabled).toBe(true);
    });

    test('a scan that fails to load leaves a new file picked', async () => {
        stubFetch({ 'GET /books/OL1M/covers.json': { body: FALLBACK } });
        const el = await mount();
        addFile(el);
        await el.updateComplete;
        qa(el, '.row img')[0].dispatchEvent(new Event('error'));
        await el.updateComplete;
        expect(el._selected).toBe('local:1');
        expect(saveButton(el).disabled).toBe(false);
    });
});

describe('ol-cover-manager adding', () => {
    test('rejects files that are not JPG, GIF, PNG or WebP', async () => {
        stubFetch();
        const el = await mount();
        el._addFiles([file('notes.pdf', 'application/pdf')]);
        await el.updateComplete;
        expect(q(el, '.error').textContent).toContain('JPG, GIF, PNG or WebP');
        expect(calls).toHaveLength(1);
    });

    test('rejects images over 10 MB and keeps the ones under it', async () => {
        stubFetch();
        const el = await mount();
        el._addFiles([file('big.jpg', 'image/jpeg', 10 * 1024 * 1024 + 1), file('ok.jpg', 'image/jpeg', 10 * 1024 * 1024)]);
        await el.updateComplete;
        expect(q(el, '.error').textContent).toContain('10 MB or smaller');
        expect(el._added.map(item => item.file.name)).toEqual(['ok.jpg']);
    });

    test('a pasted image becomes the selection, and nothing is sent before Save', async () => {
        stubFetch();
        const el = await mount();
        const paste = new Event('paste', { cancelable: true });
        paste.clipboardData = { files: [file('image.png', 'image/png')] };
        document.dispatchEvent(paste);
        expect(paste.defaultPrevented).toBe(true);
        expect(el._selected).toBe('local:1');
        await vi.waitFor(() => expect(el._added[0].width).toBe(300));
        await el.updateComplete;
        expect(picks(el)[2].getAttribute('aria-label')).toBe('Your upload, 300 × 450 px');
        expect(slotImage(el, 'new')).toBe('blob:preview');
        expect(calls).toHaveLength(1);
    });

    test('closing the dialog drops new files without sending them', async () => {
        stubFetch();
        const el = await mount();
        el._addFiles([file('c.jpg', 'image/jpeg')]);
        el._reset();
        expect(el._added).toHaveLength(0);
        expect(calls).toHaveLength(1);
    });

    test('a picked image under 500 px on its long side is flagged as small; a large one is not', async () => {
        stubFetch();
        const el = await mount();
        el._addFiles([file('small.png', 'image/png')]);
        await vi.waitFor(() => expect(el._added[0].width).toBe(300));
        await el.updateComplete;
        expect(q(el, '.compare > .small-image').textContent).toContain('This image is small');

        el._selected = 'img:11';
        el._data.items.find(item => item.id === 'img:11').width = 1000;
        el._data.items.find(item => item.id === 'img:11').height = 1500;
        await el.updateComplete;
        expect(q(el, '.small-image')).toBeNull();
    });

    test('a file the browser can’t decode is dropped and says so', async () => {
        stubFetch();
        const el = await mount();
        const createObjectURL = URL.createObjectURL;
        URL.createObjectURL = () => 'blob:missing';
        try {
            el._addFiles([file('cover.jpg', 'image/jpeg')]);
            await vi.waitFor(() => expect(el._fileError).toBe('Choose a JPG, GIF, PNG or WebP image.'));
        } finally {
            URL.createObjectURL = createObjectURL;
        }
        expect(el._added).toHaveLength(0);
        expect(el._selected).toBe('img:10');
    });

    test('new images can add up to 40 MB per save', async () => {
        stubFetch();
        const el = await mount();
        const big = () => file('c.jpg', 'image/jpeg', 9 * 1024 * 1024);
        el._addFiles([big(), big(), big(), big(), big()]);
        expect(el._added).toHaveLength(4);
        expect(el._fileError).toContain('40 MB per save');
    });

    test('takes at most ten new images at a time', async () => {
        stubFetch();
        const el = await mount();
        el._addFiles(Array.from({ length: 11 }, () => file('c.jpg', 'image/jpeg')));
        expect(el._added).toHaveLength(10);
        expect(el._fileError).toBe('You can add up to 10 images at a time.');
    });
});

describe('ol-cover-manager saving', () => {
    test('sends the selection, new uploads, removals and the reason, then reports the cover', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { body: { cover_id: 77 } } });
        const el = await mount();
        el._addFiles([file("Portrait d’Ada's.JPEG", 'image/jpeg')]);
        el._select(STATE.items[0]);
        el._remove(STATE.items[3]);
        await el.updateComplete;
        await chooseReason(el, 'wrong');
        expect(status(el)).toBe('1 image will be removed. 1 new image will be added.');

        const saved = vi.fn();
        el.addEventListener('ol-cover-manager-save', e => saved(e.detail));
        await el._save();
        expect(savePost().url).toBe('/books/OL1M/covers.json');
        expect(sent()).toEqual({ suggestion: 'archive-cover', removed: ['11'], reason: 'wrong' });
        // Under a neutral name: the firewall rejects some real ones.
        expect(
            savePost()
                .init.body.getAll('files')
                .map(f => f.name)
        ).toEqual(['image.jpg']);
        expect(saved).toHaveBeenCalledWith({ coverId: 77 });
    });

    test('a new image picked as the cover is sent as its place among the files', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { body: { cover_id: 99 } } });
        const el = await mount();
        el._addFiles([file('a.jpg', 'image/jpeg'), file('b.png', 'image/png')]);
        // Newest first: b.png is files[0] and is picked; pick a.jpg instead.
        el._select(el._added[1]);
        await el._save();
        expect(sent()).toEqual({ upload: '1', removed: [] });
        expect(
            savePost()
                .init.body.getAll('files')
                .map(f => f.name)
        ).toEqual(['image.png', 'image.jpg']);
    });

    test('removing the last cover sends no selection', async () => {
        stubFetch({
            'GET /books/OL1M/covers.json': { body: { ...STATE, items: [STATE.items[2]] } },
            'POST /books/OL1M/covers.json': { body: { cover_id: null } }
        });
        const el = await mount();
        const saved = vi.fn();
        el.addEventListener('ol-cover-manager-save', e => saved(e.detail));
        el._remove(STATE.items[2]);
        await el._save();
        expect(sent()).toEqual({ removed: ['10'] });
        expect(saved).toHaveBeenCalledWith({ coverId: null });
    });

    test('files the proxy turns away as too large say so', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { ok: false, status: 413, body: {} } });
        const el = await mount();
        el._addFiles([file('c.jpg', 'image/jpeg')]);
        await el._save();
        await el.updateComplete;
        expect(q(el, '.footer .error').textContent).toContain('40 MB per save');
    });

    test('a file the server can’t read says so', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { ok: false, status: 415, body: {} } });
        const el = await mount();
        el._addFiles([file('c.jpg', 'image/jpeg')]);
        await el._save();
        await el.updateComplete;
        expect(q(el, '.footer .error').textContent).toContain('isn’t a JPG, GIF, PNG or WebP file');
    });

    // Each failure says whether to fix the file, wait, reload, or report it; only the last offers details to copy.
    test.each([
        ['no response', { network: true }, 'connection dropped', false],
        ['400, the record changed', { ok: false, status: 400, body: { detail: '/books/OL1M changed while saving' } }, 'Reload the page', false],
        ['401', { ok: false, status: 401, body: { detail: 'Authentication required' } }, 'signed out', false],
        ['403 from Open Library', { ok: false, status: 403, body: { detail: 'Permission denied' } }, 'account can’t change images', false],
        ['403 from the firewall', { ok: false, status: 403, proxy: true }, 'security filter', true],
        ['404', { ok: false, status: 404, body: { detail: 'Not found' } }, 'no longer exists', false],
        ['429', { ok: false, status: 429, body: { status: 429 } }, 'Wait a minute', false],
        ['460', { ok: false, status: 460, proxy: true }, 'security filter', true],
        ['500', { ok: false, status: 500, proxy: true }, 'went wrong on our side', true],
        ['502 from the coverstore', { ok: false, status: 502, body: { detail: 'Upload failed' } }, 'image server didn’t respond', false],
        ['502 from the proxy', { ok: false, status: 502, proxy: true }, 'Open Library didn’t respond', false],
        ['504', { ok: false, status: 504, proxy: true }, 'Open Library didn’t respond', false],
        ['an unexpected status', { ok: false, status: 418, proxy: true }, 'couldn’t be saved', true]
    ])('%s: says so', async (_name, reply, message, report) => {
        stubFetch({ 'POST /books/OL1M/covers.json': reply });
        const el = await mount();
        el._addFiles([file('c.jpg', 'image/jpeg')]);
        await el._save();
        await el.updateComplete;
        expect(q(el, '.footer .error').textContent).toContain(message);
        expect(Boolean(q(el, '.footer .error .text-action'))).toBe(report);
    });

    test('Copy details copies what a bug report needs', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { ok: false, status: 460, proxy: true } });
        const writeText = vi.fn(async () => {});
        Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
        const el = await mount();
        el._addFiles([file('c.jpg', 'image/jpeg', 1536 * 1024)]);
        await el._save();
        await el.updateComplete;
        q(el, '.footer .error .text-action').click();
        await vi.waitFor(() => expect(writeText).toHaveBeenCalled());
        const details = writeText.mock.calls[0][0];
        expect(details).toContain('Error 460 (blocked before reaching Open Library)');
        expect(details).toContain('POST /books/OL1M/covers.json');
        expect(details).toContain('JPEG, 1.5 MB');
        // Said on the link: a toast would sit under the modal dialog.
        await vi.waitFor(() => expect(q(el, '.footer .error .text-action').textContent.trim()).toBe('Details copied'));
        expect(q(el, '.footer [role="status"]').textContent).toBe('Details copied');
        // Outside the alert, so the new label doesn't read the error out again.
        expect(q(el, '.footer [role="alert"]').contains(q(el, '.footer .error .text-action'))).toBe(false);
        delete navigator.clipboard;
    });

    test('without clipboard access the details are shown to select', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { ok: false, status: 500, body: { detail: 'Internal Server Error' } } });
        Object.defineProperty(navigator, 'clipboard', {
            value: {
                writeText: async () => {
                    throw new Error('denied');
                }
            },
            configurable: true
        });
        const el = await mount();
        el._remove(STATE.items[3]);
        await el._save();
        await el.updateComplete;
        q(el, '.footer .error .text-action').click();
        await vi.waitFor(() => expect(q(el, '.error-details')).toBeTruthy());
        expect(q(el, '.error-details').textContent).toContain('Error 500 (from Open Library)');
        expect(q(el, '.error-details').textContent).toContain('Server said: Internal Server Error');
        expect(q(el, '.error-details').textContent).toContain('New images: none');
        // Focus stays on the link, so a screen reader is told the block appeared.
        expect(q(el, '.footer [role="status"]').textContent).toContain('shown below the message');
        delete navigator.clipboard;
    });

    test('“Something else” sends its note', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { body: { cover_id: 10 } } });
        const el = await mount();
        el._select(STATE.items[1]);
        await el.updateComplete;
        await chooseReason(el, 'other', '  Movie tie-in ');
        await el._save();
        expect(sent()).toMatchObject({ suggestion: 'archive-title', reason: 'other', reason_note: 'Movie tie-in' });
    });

    test('the reason is optional: Save without one sends none', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { body: { cover_id: 10 } } });
        const el = await mount();
        el._select(STATE.items[1]);
        await el.updateComplete;
        await el._save();
        expect(sent()).toEqual({ suggestion: 'archive-title', removed: [] });
    });

    test('“Something else” with an empty note sends the reason alone', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { body: { cover_id: 10 } } });
        const el = await mount();
        el._select(STATE.items[1]);
        await el.updateComplete;
        await chooseReason(el, 'other', '   ');
        await el._save();
        expect(sent()).toEqual({ suggestion: 'archive-title', removed: [], reason: 'other' });
    });

    test('a change that keeps the cover sends no reason', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { body: { cover_id: 10 } } });
        const el = await mount();
        el._remove(STATE.items[3]);
        await el.updateComplete;
        await el._save();
        expect(sent()).toEqual({ image_id: '10', removed: ['11'] });
    });

    test('removing a new image drops it, so there is nothing to save', async () => {
        stubFetch();
        const el = await mount();
        el._addFiles([file('c.jpg', 'image/jpeg')]);
        el._remove(el._added[0]);
        await el.updateComplete;
        expect(el._added).toHaveLength(0);
        expect(el._selected).toBe('img:10');
        expect(status(el)).toBe('');
        expect(saveButton(el).disabled).toBe(true);
    });

    test('a failed save keeps the dialog state and shows an error', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { ok: false, body: {} } });
        const el = await mount();
        el._select(STATE.items[1]);
        await el.updateComplete;
        await chooseReason(el, 'better');
        await el._save();
        await el.updateComplete;
        // In the footer, where the sticky footer can't cover it.
        expect(q(el, '.footer .error').textContent).toContain('Reload the page');
        expect(el._selected).toBe('suggestion:archive-title');
        expect(el._reason).toBe('better');
    });
});

describe('ol-cover-manager analytics', () => {
    const events = () => window._paq.filter(e => e[1] === 'CoverManager').map(e => e.slice(2).join('|'));

    beforeEach(() => {
        window._paq = [];
    });

    afterEach(() => {
        delete window._paq;
    });

    test('reports opening, then the saved cover’s source and the reason', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { body: { cover_id: 77 } } });
        const el = await mount();
        el._select(STATE.items[1]);
        await el.updateComplete;
        await chooseReason(el, 'not_front');
        await el._save();
        expect(events()).toEqual(['Open|change', 'Save|archive_title', 'Reason|not_front']);
    });

    test('a replacement saved without a reason is counted as skipped', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { body: { cover_id: 77 } } });
        const el = await mount();
        el._select(STATE.items[1]);
        await el.updateComplete;
        await el._save();
        expect(events()).toEqual(['Open|change', 'Save|archive_title', 'Reason|skipped']);
    });

    test.each(['picker', 'drop', 'paste', 'paste-button'])(
        'a fresh upload saves with how it was added (%s), with no reason when adding a first cover',
        async via => {
            stubFetch({
                'GET /books/OL1M/covers.json': { body: NO_COVER },
                'POST /books/OL1M/covers.json': { body: { cover_id: 99 } }
            });
            const el = await mount();
            el._addFiles([file('c.jpg', 'image/jpeg')], via);
            await el._save();
            expect(events()).toEqual(['Open|add', `Save|upload-${via}`]);
        }
    );

    test('a pasted image is reported as pasted', async () => {
        stubFetch({
            'GET /books/OL1M/covers.json': { body: NO_COVER },
            'POST /books/OL1M/covers.json': { body: { cover_id: 99 } }
        });
        const el = await mount();
        el._handlePaste({ clipboardData: { files: [file('c.png', 'image/png')] }, preventDefault() {} });
        await el._save();
        expect(events()).toEqual(['Open|add', 'Save|upload-paste']);
    });

    test('closing unsaved says where it stopped', async () => {
        stubFetch();
        const el = await mount();
        el._trackClose();
        el._select(STATE.items[0]);
        await el.updateComplete;
        el._trackClose();
        await chooseReason(el, 'wrong');
        el._trackClose();
        expect(events()).toEqual(['Open|change', 'Close|untouched', 'Close|reason-pending', 'Close|unsaved']);
    });

    test('a failed save is counted', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { ok: false, body: {} } });
        const el = await mount();
        el._remove(STATE.items[3]);
        await el._save();
        expect(events()).toEqual(['Open|change', 'SaveError|400']);
    });

    test('a failed save names where it was stopped', async () => {
        stubFetch({ 'POST /books/OL1M/covers.json': { ok: false, status: 460, proxy: true } });
        const el = await mount();
        el._remove(STATE.items[3]);
        await el._save();
        expect(events()).toEqual(['Open|change', 'SaveError|460-proxy']);
    });
});
