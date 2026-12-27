import { showToast } from '../../../openlibrary/components/lit/toast.js';
import { confirmFromTemplate } from '../../../openlibrary/plugins/openlibrary/js/confirm-template.js';
import { initListDeletion } from '../../../openlibrary/plugins/openlibrary/js/lists/ListViewBody.js';

vi.mock('../../../openlibrary/components/lit/toast.js', () => ({ showToast: vi.fn() }));
vi.mock('../../../openlibrary/plugins/openlibrary/js/confirm-template.js', () => ({ confirmFromTemplate: vi.fn() }));

const listKey = '/people/openlibrary/lists/OL1L';
const fetchMock = vi.fn();

function render(rows, count = '') {
    document.body.innerHTML = `
        <template id="delete-list-dialog">Deleting a list cannot be undone.</template>
        <template id="remove-seed-dialog">Remove this item.</template>
        <template id="delete-list-control"><span class="listDelete listDelete--myLists"><a href="#"><span></span>Delete</a></span></template>
        <template id="remove-seed-control"><span class="listDelete"><a href="#"><span></span>Remove</a></span></template>
        ${count}
        <ul id="listResults">${rows}</ul>`;
    const results = document.getElementById('listResults');
    initListDeletion(results);
    return results;
}

function item(seedKey, key = listKey) {
    return `<li data-list-key="${key}" data-seed-key="${seedKey}">
        <span class="listDelete"><a href="#"><span></span>Remove</a></span>
    </li>`;
}

beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock);
    confirmFromTemplate.mockResolvedValue(true);
});

afterEach(() => {
    vi.resetAllMocks();
    vi.unstubAllGlobals();
    document.body.replaceChildren();
});

test.each([
    ['/books/OL1M', { key: '/books/OL1M' }],
    ['subject:History', 'subject:History']
])('removes %s using its existing payload and refreshes only the count', async (seedKey, payload) => {
    fetchMock.mockResolvedValueOnce(new Response('{}')).mockResolvedValueOnce(
        new Response(`
            <span id="list-items-count" data-seed-count="2"><strong>2 localized items</strong></span>
            <p id="unrelated">CHANGED</p>`)
    );
    const results = render(item(seedKey), '<span id="list-items-count" data-seed-count="3"><strong>3 items</strong></span>');
    results.insertAdjacentHTML(
        'afterend',
        `
        <p id="unrelated">ORIGINAL</p>
        <div class="list-overflow">
            <a href="${listKey}"><span class="li-count">3</span></a>
            <a href="/people/infolib/lists/OL2L"><span class="li-count">4</span></a>
        </div>`
    );
    results.querySelector('.listDelete a span').click();

    await vi.waitFor(() => expect(document.getElementById('list-items-count').textContent).toBe('2 localized items'));
    expect(confirmFromTemplate.mock.calls[0][0].id).toBe('remove-seed-dialog');
    expect(fetchMock).toHaveBeenCalledWith(`${listKey}/seeds.json`, {
        method: 'POST',
        headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
        body: JSON.stringify({ remove: [payload] })
    });
    expect(fetchMock).toHaveBeenNthCalledWith(2, window.location.href, { cache: 'no-store' });
    expect(document.getElementById('list-items-count').dataset.seedCount).toBe('2');
    expect(document.querySelectorAll('#list-items-count')).toHaveLength(1);
    expect(document.getElementById('unrelated').textContent).toBe('ORIGINAL');
    expect([...document.querySelectorAll('.li-count')].map(count => count.textContent)).toEqual(['2', '4']);
    expect(results.children).toHaveLength(0);
});

test.each([
    ['last seed', item('/books/OL1M'), '<span id="list-items-count" data-seed-count="1"><strong>1 item</strong></span>', listKey],
    [
        'last seed for a patron named series',
        item('/books/OL1M', '/people/series/lists/OL1L'),
        '<span id="list-items-count" data-seed-count="1"><strong>1 item</strong></span>',
        '/people/series/lists/OL1L'
    ],
    ['My Lists delete control', `<li class="deleteList" data-list-key="${listKey}"><span class="resultTitle"></span></li>`, '', listKey]
])('uses the whole-list confirmation for the %s', async (_, row, count, key) => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 403 }));
    const results = render(row, count);
    results.querySelector('.listDelete a').click();

    await vi.waitFor(() => expect(showToast).toHaveBeenCalledTimes(1));
    expect(confirmFromTemplate.mock.calls[0][0].id).toBe('delete-list-dialog');
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith(`${key}/delete.json`, {
        method: 'POST',
        headers: { Accept: 'application/json' }
    });
    expect(results.children).toHaveLength(1);
});

test.each(['/series/OL1L', '/people/openlibrary/series/OL1L'])('removing the last item in %s uses seed removal', async key => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 500 }));
    const results = render(item('/books/OL1M', key), '<span id="list-items-count" data-seed-count="1"><strong>1 item</strong></span>');
    results.querySelector('.listDelete a').click();

    await vi.waitFor(() => expect(showToast).toHaveBeenCalledTimes(1));
    expect(confirmFromTemplate.mock.calls[0][0].id).toBe('remove-seed-dialog');
    expect(fetchMock.mock.calls[0][0]).toBe(`${key}/seeds.json`);
});

test('a failed seed POST preserves the row and the count', async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 500 }));
    const results = render(item('/books/OL1M'), '<span id="list-items-count" data-seed-count="2"><strong>2 items</strong></span>');
    results.querySelector('.listDelete a').click();

    await vi.waitFor(() => expect(showToast).toHaveBeenCalledTimes(1));
    expect(results.children).toHaveLength(1);
    expect(document.getElementById('list-items-count').textContent).toBe('2 items');
    expect(fetchMock).toHaveBeenCalledTimes(1);
});

test('removing a membership for a seed retains its other list rows', async () => {
    fetchMock.mockResolvedValueOnce(new Response('{}'));
    const results = render(
        `<li class="deleteSeed" data-list-key="${listKey}" data-seed-key="subject:History"><span class="resultTitle"></span></li>
        <li class="deleteSeed" data-list-key="${listKey.replace('OL1L', 'OL2L')}" data-seed-key="subject:History"><span class="resultTitle"></span></li>`
    );
    expect(results.querySelectorAll('.listDelete')).toHaveLength(2);
    results.querySelector('.listDelete a').click();

    await vi.waitFor(() => expect(results.children).toHaveLength(1));
    expect(results.firstElementChild.dataset.listKey).toContain('OL2L');
    expect(fetchMock).toHaveBeenCalledTimes(1);
});

test('a cancelled confirmation sends no request and ignores overlapping clicks', async () => {
    const confirmation = Promise.withResolvers();
    confirmFromTemplate.mockReturnValueOnce(confirmation.promise);
    const results = render(item('/books/OL1M') + item('/books/OL2M'));
    const links = [...results.querySelectorAll('.listDelete a')];
    links[0].click();
    links[1].click();
    expect(confirmFromTemplate).toHaveBeenCalledTimes(1);

    confirmation.resolve(false);
    await confirmation.promise;
    expect(fetchMock).not.toHaveBeenCalled();
    expect(results.children).toHaveLength(2);
});
