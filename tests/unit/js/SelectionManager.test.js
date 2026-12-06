// oxlint-disable-next-line no-restricted-imports -- Existing consumer tracked in #14831.
import $ from 'jquery';
import { initEditionsTable } from '../../../openlibrary/plugins/openlibrary/js/editions-table/index.js';
import SelectionManager from '../../../openlibrary/plugins/openlibrary/js/ile/utils/SelectionManager/SelectionManager.js';
import { IntegratedLibrarianEnvironment } from '../../../openlibrary/plugins/openlibrary/js/ile/index.js';

function createTestElementsForProcessClick() {
    const listItem = document.createElement('li');
    listItem.classList.add('searchResultItem', 'ile-selectable');

    const link = document.createElement('a');
    listItem.appendChild(link);

    const bookTitle = document.createElement('div');
    bookTitle.classList.add('booktitle');
    const bookLink = document.createElement('a');
    bookLink.href = 'OL12345W'; // Mock href value
    bookTitle.appendChild(bookLink);

    listItem.appendChild(bookTitle);

    return { listItem, link };
}

function setupSelectionManager() {
    const sm = new SelectionManager(null, '/search');
    sm.ile = { $statusImages: { append: vi.fn() } };
    sm.selectedItems = { work: [] };
    sm.updateToolbar = vi.fn();
    return sm;
}

describe('SelectionManager', () => {
    afterEach(() => {
        window.sessionStorage.clear();
    });

    test('getSelectedItems initializes selected item types', () => {
        const sm = new SelectionManager(null, '/search');
        sm.getSelectedItems();
        expect(sm.selectedItems).toEqual({
            work: [],
            edition: [],
            author: []
        });
    });

    test('addSelectedItem', () => {
        const sm = new SelectionManager(null, '/search');
        sm.getSelectedItems(); // to initialize types for push to work
        sm.addSelectedItem('OL1W');
        expect(sm.selectedItems).toEqual({
            work: ['OL1W'],
            edition: [],
            author: []
        });
    });

    test('processClick - clicking on a link or button', () => {
        const sm = setupSelectionManager();
        const { listItem, link } = createTestElementsForProcessClick();

        listItem.addEventListener('click', sm.processClick);

        expect(listItem.classList.contains('ile-selected')).toBe(false);
        link.click();
        expect(listItem.classList.contains('ile-selected')).toBe(false);

        vi.clearAllMocks();
    });

    test('processClick - clicking on listItem', () => {
        const sm = setupSelectionManager();
        const { listItem } = createTestElementsForProcessClick();

        listItem.addEventListener('click', sm.processClick);

        expect(listItem.classList.contains('ile-selected')).toBe(false);
        listItem.click();
        expect(listItem.classList.contains('ile-selected')).toBe(true);
        listItem.click();
        expect(listItem.classList.contains('ile-selected')).toBe(false);

        vi.clearAllMocks();
    });

    test('processClick - clicking a button inside a web component', () => {
        const sm = setupSelectionManager();
        const { listItem } = createTestElementsForProcessClick();

        // The button lives in a shadow root, so the row sees the host as the target.
        const host = document.createElement('ol-shelf-button');
        const button = document.createElement('button');
        host.attachShadow({ mode: 'open' }).appendChild(button);
        listItem.appendChild(host);
        listItem.addEventListener('click', sm.processClick);

        button.click();
        expect(listItem.classList.contains('ile-selected')).toBe(false);
        host.click();
        expect(listItem.classList.contains('ile-selected')).toBe(true);

        vi.clearAllMocks();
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

    function initILE(path) {
        const ile = new IntegratedLibrarianEnvironment();
        ile.selectionManager = new SelectionManager(ile, path);
        ile.bulkTagger = { hideTaggingMenu: vi.fn() };
        document.body.append(ile.$toolbar[0]);
        window.ILE = ile;
        ile.selectionManager.init();
        return ile.selectionManager;
    }

    afterEach(() => {
        delete window.ILE;
        document.body.innerHTML = '';
        sessionStorage.clear();
        localStorage.removeItem('editions-table.resultsLength');
    });

    test('ignores carousel cards and restores a titleless edition on a book page', () => {
        document.body.innerHTML = `<main id="test-body-mobile">
            <div class="book carousel__item"></div>
            <table id="editions"><tbody>${editionRow(1, false)}</tbody></table>
            <a href="/authors/OL1A">Author</a>
        </main>`;
        sessionStorage.setItem('ile-items', JSON.stringify({ edition: ['OL1M'], work: [], author: [] }));

        const sm = initILE('/books/OL1M');
        const edition = document.querySelector('#editions .book');
        const card = document.querySelector('.carousel__item');

        expect(edition.classList.contains('ile-selected')).toBe(true);
        expect(edition.draggable).toBe(true);
        expect(card.classList.contains('ile-selectable')).toBe(false);
        expect(document.querySelector('a[href="/authors/OL1A"] .ile-select-handle')).not.toBeNull();
        card.click();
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
        const sm = initILE('/works/OL1W');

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
     * @returns {HTMLElement | undefined} the toolbar's "Add to..." menu, if shown
     */
    function renderAddToMenu(selectedItems) {
        const sm = new SelectionManager(null, '/search');
        sm.ile = {
            $actions: $('<div></div>'),
            $selectionActions: $('<div></div>'),
            bulkTagger: { hideTaggingMenu: vi.fn() },
            setStatusText: vi.fn()
        };
        sm.selectedItems = { work: [], edition: [], author: [], ...selectedItems };
        sm.updateToolbar();
        return sm.ile.$actions.find('ol-menu-popover')[0];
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
        expect(renderAddToMenu({})).toBeUndefined();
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

/**
 * Selecting an element sets `draggable` and binds drag listeners as well as
 * adding the class, so clearing has to undo all three. When it only dropped
 * the class, the link stayed draggable and the browser kept starting a native
 * drag on it -- which is why an author's name could not be selected as text
 * after "Clear Selections".
 */
describe('IntegratedLibrarianEnvironment.reset', () => {
    /** @returns {HTMLAnchorElement} an author link, in the document so $() finds it */
    function createAuthorLink() {
        const link = document.createElement('a');
        link.href = '/authors/OL1A';
        link.textContent = 'Some Author';
        document.body.appendChild(link);
        return link;
    }

    afterEach(() => {
        document.body.innerHTML = '';
        window.sessionStorage.clear();
    });

    test('clears draggable, not just the class', () => {
        const ile = new IntegratedLibrarianEnvironment();
        const link = createAuthorLink();

        ile.selectionManager.setElementSelectionAttributes(link, true);
        expect(link.classList.contains('ile-selected')).toBe(true);
        expect(link.draggable).toBe(true);

        ile.reset();

        expect(link.classList.contains('ile-selected')).toBe(false);
        expect(link.draggable).toBe(false);
    });

    test('unbinds both drag listeners', () => {
        const ile = new IntegratedLibrarianEnvironment();
        const link = createAuthorLink();
        // Swapped in before selecting, so these are the references that get
        // bound -- and the ones reset() must pass to removeEventListener.
        ile.selectionManager.dragStart = vi.fn();
        ile.selectionManager.dragEnd = vi.fn();

        ile.selectionManager.setElementSelectionAttributes(link, true);
        ile.reset();
        link.dispatchEvent(new Event('dragstart'));
        link.dispatchEvent(new Event('dragend'));

        expect(ile.selectionManager.dragStart).not.toHaveBeenCalled();
        expect(ile.selectionManager.dragEnd).not.toHaveBeenCalled();
    });

    test('"Clear Selections" clears the drag state of every selected element', () => {
        const ile = new IntegratedLibrarianEnvironment();
        const first = createAuthorLink();
        const second = createAuthorLink();
        ile.selectionManager.getSelectedItems();

        for (const link of [first, second]) {
            ile.selectionManager.setElementSelectionAttributes(link, true);
        }
        ile.selectionManager.clearSelectedItems();

        for (const link of [first, second]) {
            expect(link.classList.contains('ile-selected')).toBe(false);
            expect(link.draggable).toBe(false);
        }
    });
});
