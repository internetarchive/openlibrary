import { showToast } from '../../../openlibrary/components/lit/toast.js';
import { addNotesPageButtonListeners } from '../../../openlibrary/plugins/openlibrary/js/modals/index.js';

vi.mock('../../../openlibrary/components/lit/toast.js', () => ({ showToast: vi.fn() }));

const fetchMock = vi.fn();
const confirmMock = vi.fn();

function note(workId, editionId) {
    return `<li class="notes-list-item"><div class="book-note" data-work-id="${workId}" data-edition-id="${editionId}">
        <textarea>Original note</textarea>
        <div class="note-page-buttons">
            <button type="button" class="update-note-link-button">Save Note</button>
            <button type="button" class="delete-note-button">Delete Note</button>
        </div>
    </div></li>`;
}

function group(workId, editions) {
    return `<li class="main-list-item"><ul class="notes-list">${editions.map(edition => note(workId, edition)).join('')}</ul></li>`;
}

function render(groups) {
    document.body.innerHTML = `<ul class="list-container">${groups}</ul>`;
    const list = document.querySelector('.list-container');
    addNotesPageButtonListeners(list);
    return list;
}

function expectPost(call, workId, fields) {
    const [url, options] = fetchMock.mock.calls[call];
    expect(url).toBe(`/works/OL${workId}W/notes.json`);
    expect(options.method).toBe('POST');
    expect(options.headers).toBeUndefined();
    expect(options.body).toBeInstanceOf(FormData);
    expect(Object.fromEntries(options.body)).toEqual(fields);
}

beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock);
    vi.spyOn(window, 'confirm').mockImplementation(confirmMock);
    fetchMock.mockResolvedValue(new Response('{}'));
    confirmMock.mockReturnValue(true);
});

afterEach(() => {
    vi.resetAllMocks();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.body.replaceChildren();
});

test.each([
    [-1, {}],
    [456, { edition_id: 'OL456M' }]
])('saves note edition %s with the expected multipart fields', async (editionId, editionField) => {
    const list = render(group(123, [editionId]));
    list.querySelector('textarea').value = 'Edited notes\nSecond line';
    list.querySelector('.update-note-link-button').click();

    await vi.waitFor(() => expect(showToast).toHaveBeenCalledWith('Update successful!', { type: 'success' }));
    expectPost(0, 123, { ...editionField, notes: 'Edited notes\nSecond line' });
    expect(confirmMock).not.toHaveBeenCalled();
});

test('deleting notes removes their row, then their group, then shows the empty state', async () => {
    const list = render(group(123, [456, -1]) + group(999, [-1]));

    list.querySelector('.delete-note-button').click();
    await vi.waitFor(() => expect(list.querySelectorAll('.notes-list-item')).toHaveLength(2));
    expectPost(0, 123, { edition_id: 'OL456M' });
    expect(list.querySelectorAll('.main-list-item')).toHaveLength(2);

    list.querySelector('.delete-note-button').click();
    await vi.waitFor(() => expect(list.querySelectorAll('.main-list-item')).toHaveLength(1));
    expectPost(1, 123, {});
    expect(list.querySelector('.book-note').dataset.workId).toBe('999');

    list.querySelector('.delete-note-button').click();
    await vi.waitFor(() => expect(list.textContent).toBe('No notes found.'));
    expectPost(2, 999, {});
    expect(showToast).toHaveBeenLastCalledWith('Note deleted.', { type: 'success' });
});

test('cancelling the existing confirmation leaves the note in place', () => {
    confirmMock.mockReturnValue(false);
    const list = render(group(123, [-1]));
    list.querySelector('.delete-note-button').click();

    expect(confirmMock).toHaveBeenCalledWith('Really delete this book note?');
    expect(fetchMock).not.toHaveBeenCalled();
    expect(list.querySelector('.notes-list-item')).not.toBeNull();
});

test.each([
    ['.update-note-link-button', 'Could not save your note. Please try again.'],
    ['.delete-note-button', 'Could not delete your note. Please try again.']
])('failed requests from %s keep the note and re-enable its buttons', async (selector, message) => {
    const request = Promise.withResolvers();
    fetchMock.mockReturnValueOnce(request.promise);
    const list = render(group(123, [-1]));
    const textarea = list.querySelector('textarea');
    textarea.value = 'Unsaved text';
    list.querySelector(selector).click();
    expect([...list.querySelectorAll('button')].every(button => button.disabled)).toBe(true);
    list.querySelector('.delete-note-button').click();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    request.resolve(new Response(null, { status: 500 }));
    await vi.waitFor(() => expect(showToast).toHaveBeenCalledWith(message, { type: 'error' }));
    expect(textarea.isConnected).toBe(true);
    expect(textarea.value).toBe('Unsaved text');
    expect([...list.querySelectorAll('button')].some(button => button.disabled)).toBe(false);
});
