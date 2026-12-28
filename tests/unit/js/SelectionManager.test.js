import { initEditionsTable } from '../../../openlibrary/plugins/openlibrary/js/editions-table/index.js';
import SelectionManager from '../../../openlibrary/plugins/openlibrary/js/ile/utils/SelectionManager/SelectionManager.js';
import { IntegratedLibrarianEnvironment } from '../../../openlibrary/plugins/openlibrary/js/ile/index.js';

function mountILE(path) {
    const ile = new IntegratedLibrarianEnvironment();
    ile.selectionManager = new SelectionManager(ile, path);
    ile.init();
    return ile;
}

function searchResult(item = 'OL12345W') {
    const row = document.createElement('li');
    row.className = 'searchResultItem';
    row.innerHTML = `<div class="booktitle"><a href="/works/${item}">Title</a></div>`;
    document.body.append(row);
    return row;
}

afterEach(() => {
    document.body.replaceWith(document.createElement('body'));
    sessionStorage.clear();
    vi.restoreAllMocks();
});

describe('SelectionManager', () => {
    test('initializes all selection types and persists selected OLIDs', () => {
        const ile = mountILE('/search');
        const sm = ile.selectionManager;
        expect(sm.selectedItems).toEqual({ work: [], edition: [], author: [] });

        sm.addSelectedItem('OL1W');
        expect(JSON.parse(sessionStorage.getItem('ile-items'))).toEqual({ work: ['OL1W'], edition: [], author: [] });
        expect(ile.statusImages.querySelector('img').title).toBe('OL1W');
    });

    test('delegates clicks to new rows while ignoring links and shadow DOM buttons', () => {
        const { selectionManager: sm } = mountILE('/search');
        const row = searchResult();
        const link = row.querySelector('a');
        link.addEventListener('click', event => event.preventDefault());
        const host = document.createElement('ol-shelf-button');
        const button = document.createElement('button');
        host.attachShadow({ mode: 'open' }).appendChild(button);
        row.append(host);

        link.click();
        button.click();
        expect(sm.selectedItems.work).toEqual([]);

        row.click();
        expect(row.classList.contains('ile-selected')).toBe(true);
        expect(sm.selectedItems.work).toEqual(['OL12345W']);
        row.click();
        expect(row.classList.contains('ile-selected')).toBe(false);
        expect(sm.selectedItems.work).toEqual([]);
    });

    test('synchronizes duplicate records and removes their shared image on deselect', () => {
        const first = searchResult();
        const second = searchResult();
        const ile = mountILE('/search');
        first.click();
        expect(second.classList.contains('ile-selected')).toBe(true);
        expect(ile.selectionManager.selectedItems.work).toEqual(['OL12345W']);
        expect(ile.statusImages.children).toHaveLength(1);

        second.click();
        expect(first.classList.contains('ile-selected')).toBe(false);
        expect(ile.statusImages.children).toHaveLength(0);
    });

    test('restores covers and delegates drag image and payload handling', () => {
        const row = searchResult('OL1W');
        sessionStorage.setItem('ile-items', JSON.stringify({ work: ['OL1W', 'OL2W:OL3M'] }));
        const ile = mountILE('/search');
        const transfer = { setDragImage: vi.fn(), setData: vi.fn() };
        const dragStart = Object.assign(new Event('dragstart', { bubbles: true }), { dataTransfer: transfer });
        expect(row.draggable).toBe(true);
        expect(Array.from(ile.statusImages.querySelectorAll('img'), image => image.title)).toEqual(['OL1W', 'OL2W:OL3M']);
        expect(ile.statusImages.querySelector('img[title="OL2W:OL3M"]').src).toContain('/b/olid/OL3M-M.jpg');

        row.dispatchEvent(dragStart);
        expect(transfer.setDragImage).toHaveBeenCalledWith(ile.dragStatus, 0, 0);
        const expected = JSON.stringify({ from: null, items: ['OL1W', 'OL2W'] });
        expect(transfer.setData).toHaveBeenCalledWith('text/plain', expected);
        expect(transfer.setData).toHaveBeenCalledWith('application/x.ile+json', expected);
        expect(ile.dragImages.classList.contains('drag-image')).toBe(true);
        row.dispatchEvent(new Event('dragend', { bubbles: true }));
        expect(ile.dragImages.classList.contains('drag-image')).toBe(false);

        ile.selectionActions.querySelector('button').click();
        expect(ile.toolbar.hidden).toBe(true);
        expect(row.draggable).toBe(false);
        transfer.setData.mockClear();
        row.dispatchEvent(dragStart);
        expect(transfer.setData).not.toHaveBeenCalled();
    });

    test('opens the bulk tagger with the selected work and edition IDs', () => {
        sessionStorage.setItem('ile-items', JSON.stringify({ work: ['OL1W:OL2M'], edition: ['OL3M'] }));
        const ile = mountILE('/search');
        const updateWorks = vi.spyOn(ile.bulkTagger, 'updateWorks').mockResolvedValue();
        ile.actions.querySelector('button[data-ile-action="tag-works"]').click();
        expect(updateWorks).toHaveBeenCalledWith(['OL1W', 'OL3M']);
        expect(ile.bulkTagger.rootElement.classList.contains('hidden')).toBe(false);
        expect(ile.actions.querySelector('a').getAttribute('href')).toBe('/works/merge?records=OL1W,OL3M');
    });
});

describe('ILE edition selection', () => {
    function editionRow(number, title = true) {
        const href = `/books/OL${number}M`;
        return `<tr><td class="book" data-sort="${number}" data-isbns="${number === 8 ? '0143038257 0-545-01022-5 9780306406157' : ''}">
            <div class="cover"><a href="${href}">Cover</a></div>
            <div class="title">${title ? `<a href="${href}">${number === 8 ? 'Édition spéciale' : `Edition ${number}`}</a>` : ''}</div>
        </td><td></td></tr>`;
    }

    beforeEach(() => {
        localStorage.removeItem('editions-table.resultsLength');
    });

    test('ignores carousel cards and restores a titleless edition on a book page', () => {
        document.body.innerHTML = `<main id="test-body-mobile">
            <div class="book carousel__item"></div>
            <table id="editions"><tbody>${editionRow(1, false)}<tr><td class="book">No cover link</td></tr></tbody></table>
            <a href="/authors/OL1A">Author</a>
        </main>`;
        sessionStorage.setItem('ile-items', JSON.stringify({ edition: ['OL1M'], work: [], author: [] }));

        const sm = mountILE('/books/OL1M').selectionManager;
        const edition = document.querySelector('#editions .book');
        const card = document.querySelector('.carousel__item');

        expect(edition.classList.contains('ile-selected')).toBe(true);
        expect(edition.draggable).toBe(true);
        expect(card.classList.contains('ile-selectable')).toBe(false);
        expect(document.querySelector('a[href="/authors/OL1A"] .ile-select-handle')).not.toBeNull();
        card.click();
        const incomplete = document.querySelector('#editions .book:not(.ile-selectable)');
        incomplete.click();
        expect(sm.selectedItems.edition).toEqual(['OL1M']);
        edition.click();
        expect(sm.selectedItems.edition).toEqual([]);
    });

    test('selects all eight editions when the table initializes first', () => {
        document.body.innerHTML = `<main id="test-body-mobile">
            <div id="editions-controls" hidden>
                <label>Search: <input type="search"></label>
                <select><option value="3">3</option></select>
            </div>
            <table id="editions" class="editions-table--progressively-enhanced">
                <thead><tr><th class="title"><button>Edition</button></th><th class="read"><button>Availability</button></th></tr></thead>
                <tbody>${Array.from({ length: 8 }, (_, i) => editionRow(i + 1)).join('')}</tbody>
            </table>
            <output id="editions-info"></output>
            <div id="editions-pagination"><ol-pagination></ol-pagination></div>
        </main>`;
        initEditionsTable();
        const pager = document.querySelector('#editions-pagination ol-pagination');
        const turnPage = page => pager.dispatchEvent(new CustomEvent('ol-pagination-change', { detail: { page } }));
        expect(document.querySelectorAll('#editions .book')).toHaveLength(3);
        const sm = mountILE('/works/OL1W').selectionManager;

        for (let page = 1; page <= 3; page++) {
            turnPage(page);
            for (const edition of document.querySelectorAll('#editions .book')) {
                expect(edition.classList.contains('ile-selectable')).toBe(true);
                edition.click();
                expect(edition.draggable).toBe(true);
            }
        }
        expect(sm.selectedItems.edition).toEqual(Array.from({ length: 8 }, (_, i) => `OL${i + 1}M`));

        turnPage(2);
        expect(document.querySelectorAll('#editions .ile-selected')).toHaveLength(3);
        sm.clearSelectedItems();
        turnPage(1);
        for (const edition of document.querySelectorAll('#editions .book')) {
            expect(edition.classList.contains('ile-selected')).toBe(false);
            expect(edition.draggable).toBe(false);
        }

        turnPage(2);
        const [first, , last] = document.querySelectorAll('#editions .book');
        first.click();
        last.dispatchEvent(new MouseEvent('click', { bubbles: true, shiftKey: true }));
        expect(sm.selectedItems.edition).toEqual(['OL4M', 'OL5M', 'OL6M']);

        const search = document.querySelector('#editions-controls input');
        for (const query of ['edition speciale', '0545010225', '0-545-01022-5']) {
            search.value = query;
            search.dispatchEvent(new Event('input'));
            expect(document.querySelectorAll('#editions td.book')).toHaveLength(1);
            expect(document.querySelector('#editions .cover a').getAttribute('href')).toBe('/books/OL8M');
        }
        document.querySelector('#editions .book').click();
        expect(sm.selectedItems.edition).toEqual(['OL4M', 'OL5M', 'OL6M', 'OL8M']);
        search.value = '';
        search.dispatchEvent(new Event('input'));
        turnPage(3);
        expect(document.querySelectorAll('#editions .ile-selected')).toHaveLength(1);

        const editionSort = document.querySelector('#editions th.title button');
        editionSort.click();
        expect(document.querySelector('#editions th.title').getAttribute('aria-sort')).toBe('ascending');
        editionSort.click();
        expect(document.querySelector('#editions .cover a').getAttribute('href')).toBe('/books/OL8M');
        document.querySelector('#editions th.read button').click();
        expect(document.querySelector('#editions .cover a').getAttribute('href')).toBe('/books/OL8M');
    });
});

describe('SelectionManager "Add to..." menu', () => {
    /**
     * @param {object} selectedItems - OLIDs by type, in click order
     * @returns {HTMLElement | null} the toolbar's "Add to..." menu, if shown
     */
    function renderAddToMenu(selectedItems) {
        const sm = new SelectionManager(null, '/search');
        sm.ile = {
            actions: document.createElement('div'),
            selectionActions: document.createElement('div'),
            bulkTagger: { hideTaggingMenu: vi.fn() },
            setStatusText: vi.fn()
        };
        sm.selectedItems = { work: [], edition: [], author: [], ...selectedItems };
        sm.updateToolbar();
        return sm.ile.actions.querySelector('ol-menu-popover');
    }

    /**
     * @param {HTMLElement} menu
     * @returns {string[]} the menu's option labels
     */
    function getOptionLabels(menu) {
        return menu.items.map(item => item.label);
    }

    /**
     * @param {HTMLElement} menu
     * @param {string} label
     * @returns {string} the URL the option labelled `label` opens
     */
    function getOptionUrl(menu, label) {
        return menu.items.find(item => item.label === label).value;
    }

    test('is hidden when nothing is selected', () => {
        expect(renderAddToMenu({})).toBeNull();
    });

    test('offers lists and a series for works only', () => {
        const menu = renderAddToMenu({ work: ['OL1W'] });
        expect(menu.getAttribute('label')).toBe('Add to...');
        expect(menu.querySelector('[slot="trigger"]').textContent).toBe('Add to...');
        expect(getOptionLabels(menu)).toEqual(['New user list', 'New community list', 'New series']);
    });

    test('offers only lists for editions only', () => {
        const menu = renderAddToMenu({ edition: ['OL3M'] });
        expect(getOptionLabels(menu)).toEqual(['New user list', 'New community list']);
    });

    test('offers lists and a series for works and editions', () => {
        const menu = renderAddToMenu({ work: ['OL1W'], edition: ['OL3M'] });
        expect(getOptionLabels(menu)).toEqual(['New user list', 'New community list', 'New series']);
    });

    test('list options seed every selected item; the series only works, in click order', () => {
        const menu = renderAddToMenu({ work: ['OL2W:OL5M', 'OL1W'], edition: ['OL3M'] });
        expect(getOptionUrl(menu, 'New user list')).toBe('/account/lists/add?seeds=OL2W,OL1W,OL3M');
        expect(getOptionUrl(menu, 'New community list')).toBe('/lists/add?seeds=OL2W,OL1W,OL3M');
        expect(getOptionUrl(menu, 'New series')).toBe('/series/add?seeds=OL2W,OL1W');
    });

    test('choosing an option opens its URL in a new tab', () => {
        const open = vi.spyOn(window, 'open').mockImplementation(() => null);
        const menu = renderAddToMenu({ work: ['OL1W'] });

        menu.dispatchEvent(new CustomEvent('ol-menu-popover-select', { detail: { value: '/series/add?seeds=OL1W' } }));

        expect(open).toHaveBeenCalledWith('/series/add?seeds=OL1W', '_blank');
        open.mockRestore();
    });
});

test('selecting and clearing an author handle restores text selection on the author link', () => {
    const link = document.createElement('a');
    link.href = '/authors/OL1A';
    link.textContent = 'Some Author';
    document.body.append(link);
    const ile = mountILE('/books/OL1M');
    const handle = link.querySelector('.ile-select-handle');

    const textSelected = vi.spyOn(window, 'getSelection').mockReturnValue({ toString: () => 'selected text' });
    const clickWithSelection = new MouseEvent('click', { bubbles: true, cancelable: true });
    handle.dispatchEvent(clickWithSelection);
    expect(clickWithSelection.defaultPrevented).toBe(true);
    expect(ile.selectionManager.selectedItems.author).toEqual([]);
    textSelected.mockRestore();

    const click = new MouseEvent('click', { bubbles: true, cancelable: true });
    handle.dispatchEvent(click);
    expect(click.defaultPrevented).toBe(true);
    expect(link.classList.contains('ile-selected')).toBe(true);
    expect(link.draggable).toBe(true);

    ile.clearAndReset();
    expect(link.classList.contains('ile-selected')).toBe(false);
    expect(link.draggable).toBe(false);
});

describe('SelectionManager "Move to this work" drop handler', () => {
    const originalFetch = global.fetch;

    afterEach(() => {
        global.fetch = originalFetch;
        delete window.ILE;
        history.replaceState({}, '', '/');
    });

    function setupDropTarget(path) {
        const dropTarget = document.createElement('div');
        dropTarget.id = 'test-body-mobile';
        document.body.append(dropTarget);
        history.replaceState({}, '', path);
        const ile = mountILE(path);
        window.ILE = ile;
        return { ile, dropTarget };
    }

    function dropPayload(dropTarget, payload) {
        const event = new Event('drop', { bubbles: true, cancelable: true });
        Object.defineProperty(event, 'dataTransfer', {
            value: {
                types: ['application/x.ile+json'],
                getData: type => (type === 'application/x.ile+json' ? JSON.stringify(payload) : '')
            }
        });
        dropTarget.dispatchEvent(event);
    }

    test('rejects dropped work OLIDs without fetching or saving', async () => {
        const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
        const logSpy = vi.spyOn(console, 'log').mockImplementation(() => {});
        global.fetch = vi.fn();
        const { ile, dropTarget } = setupDropTarget('/books/OL3M');

        dropPayload(dropTarget, { from: 'OL1W', items: ['OL99W'] });
        await Promise.resolve();

        expect(global.fetch).not.toHaveBeenCalled();
        expect(ile.statusText.textContent).toBe('Something went wrong: 1/1 failed to save.');
        expect(warnSpy).toHaveBeenCalledWith('skipping non-edition OL99W');
        logSpy.mockRestore();
    });

    test('moves valid editions and skips non-editions in a mixed drop', async () => {
        const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});
        const logSpy = vi.spyOn(console, 'log').mockImplementation(() => {});
        global.fetch = vi
            .fn()
            .mockResolvedValueOnce({ json: () => Promise.resolve({ type: { key: '/type/edition' }, works: [{ key: '/works/OL1W' }] }) })
            .mockResolvedValueOnce({ ok: true, status: 200 });
        const { ile, dropTarget } = setupDropTarget('/works/OL2W');

        dropPayload(dropTarget, { from: 'OL1W', items: ['OL99W', 'OL5M'] });
        await vi.waitFor(() => {
            expect(ile.statusText.textContent).toBe('Something went wrong: 1/2 failed to save.');
        });

        expect(global.fetch).toHaveBeenCalledTimes(2);
        expect(global.fetch.mock.calls[0][0]).toBe('/books/OL5M.json');
        expect(global.fetch.mock.calls[1][0]).toBe('/books/OL5M.json');
        expect(JSON.parse(global.fetch.mock.calls[1][1].body).works).toEqual([{ key: '/works/OL2W' }]);
        expect(warnSpy).toHaveBeenCalledWith('skipping non-edition OL99W');
        logSpy.mockRestore();
    });
});
