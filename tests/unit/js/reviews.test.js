import { showToast } from '../../../openlibrary/components/lit/toast.js';
import { initObservationsModal } from '../../../openlibrary/plugins/openlibrary/js/modals/index.js';

vi.mock('../../../openlibrary/components/lit/toast.js', () => ({ showToast: vi.fn() }));

const fetchMock = vi.fn();

function view(workId) {
    return `<section class="observation-view">
        <ul class="observations-list" id="${workId}-observations-list"><li>Original review</li></ul>
        <div class="observation-buttons">
            <button class="delete-observations-button">Delete</button>
            <div class="observations-modal">
                <button class="observations-modal-link">Update Reviews</button>
                <ol-dialog data-reload-id="${workId}-observations-list"><div></div></ol-dialog>
            </div>
        </div>
    </section>`;
}

beforeEach(() => {
    document.body.innerHTML = view(123) + view(123) + view(456);
    vi.stubGlobal('fetch', fetchMock);
    initObservationsModal(document.querySelectorAll('.observations-modal-link'));
});

afterEach(() => {
    vi.resetAllMocks();
    vi.unstubAllGlobals();
    document.body.replaceChildren();
});

test('a dialog close refreshes duplicate lists for its work and renders values as text', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ Mood: ['<img src=x>'] })));
    const dialog = document.querySelector('ol-dialog');
    document.querySelector('.observations-modal-link').click();
    expect(dialog.open).toBe(true);
    dialog.firstElementChild.dispatchEvent(new Event('ol-after-close', { bubbles: true }));
    expect(fetchMock).not.toHaveBeenCalled();
    dialog.dispatchEvent(new Event('ol-after-close'));

    const lists = [...document.querySelectorAll('.observations-list')];
    await vi.waitFor(() => expect(lists.map(list => list.textContent)).toEqual(['Mood: <img src=x>', 'Mood: <img src=x>', 'Original review']));
    expect(document.querySelector('img')).toBeNull();
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith('/works/OL123W/observations', {
        method: 'GET',
        headers: { Accept: 'application/json', 'X-Requested-With': 'XMLHttpRequest' }
    });
});

test('delete-all empties those lists and an older refresh cannot restore deleted reviews', async () => {
    const stale = Promise.withResolvers();
    fetchMock.mockReturnValueOnce(stale.promise).mockResolvedValueOnce(new Response('{}'));
    const lists = [...document.querySelectorAll('.observations-list')];
    lists[0].dispatchEvent(new Event('contentReload'));
    document.querySelector('.delete-observations-button').click();
    await vi.waitFor(() => expect(lists[0].textContent).toBe('No observations for this work.'));
    expect(lists[1].textContent).toBe('No observations for this work.');
    expect(lists[2].textContent).toBe('Original review');
    expect(document.querySelectorAll('.delete-observations-button.hidden')).toHaveLength(2);
    expect(fetchMock).toHaveBeenNthCalledWith(2, '/works/OL123W/observations', {
        method: 'DELETE',
        headers: { Accept: 'application/json', 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' }
    });
    stale.resolve(new Response(JSON.stringify({ mood: ['stale'] })));
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(lists[0].textContent).toBe('No observations for this work.');
});

test.each(['GET', 'DELETE'])('a failed %s preserves the existing reviews and controls', async method => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 503 }));
    const list = document.querySelector('.observations-list');
    const button = document.querySelector('.delete-observations-button');
    if (method === 'GET') list.dispatchEvent(new Event('contentReload'));
    else button.click();
    await vi.waitFor(() => expect(showToast).toHaveBeenCalledWith('Something went wrong. Please try again.', { type: 'error' }));
    expect(list.hasAttribute('aria-busy')).toBe(false);
    expect(list.textContent).toBe('Original review');
    expect(button.disabled).toBe(false);
    expect(button.classList.contains('hidden')).toBe(false);
});

test('a refreshed list shows the page translations of the English names it receives', async () => {
    document.body.innerHTML = `<div data-observation-labels='{"Pace":"Ritmo","Slow paced":"Lento"}'>${view(123)}</div>`;
    initObservationsModal(document.querySelectorAll('.observations-modal-link'));
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ Pace: ['Slow paced', 'Meandering'] })));

    const list = document.querySelector('.observations-list');
    list.dispatchEvent(new Event('contentReload'));

    await vi.waitFor(() => expect(list.textContent).toBe('Ritmo: Lento, Meandering'));
});
