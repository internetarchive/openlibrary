import { _, fmt } from '../i18n.js';
import { loadNewAvailability } from '../load-availability.js';
import { buildPartialsUrl } from '../utils.js';

const DEFAULT_LENGTH = 3;
const MAX_LAZY_PAGE_SIZE = 100;
const SEARCH_DEBOUNCE_MS = 250;
const LS_RESULTS_LENGTH_KEY = 'editions-table.resultsLength';
const SORT_OPTIONS = [
    ['new', 'old'],
    ['ebook_access desc,new', 'ebook_access asc,new']
];
const initialized = new WeakSet();

function foldSearch(text) {
    return text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
}

function sortKeys(row) {
    return Array.from(row.cells, cell => cell.dataset.sort ?? '');
}

function parseTableRows(rowsHtml) {
    if (!rowsHtml) return [];
    const tpl = document.createElement('template');
    tpl.innerHTML = `<table><tbody>${rowsHtml}</tbody></table>`;
    const tbody = tpl.content.querySelector('tbody');
    return tbody ? Array.from(tbody.children) : [];
}

export function initEditionsTable() {
    const table = document.querySelector('#editions.editions-table--progressively-enhanced');
    if (!table || initialized.has(table)) return;
    initialized.add(table);

    const body = table.tBodies[0];
    const headers = Array.from(table.tHead.rows[0].cells);
    const rows = Array.from(body.rows, row => {
        const isbns = row.cells[0].dataset.isbns ?? '';
        return {
            element: row,
            sort: sortKeys(row),
            search: foldSearch([row.textContent, isbns, isbns.replaceAll('-', '')].join(' ').replace(/\s+/g, ' '))
        };
    });
    const controls = document.getElementById('editions-controls');
    const length = controls?.querySelector('select');
    const search = controls?.querySelector('input');
    const info = document.getElementById('editions-info');
    const pager = document.getElementById('editions-pagination');
    const pagination = pager.querySelector('ol-pagination');

    const workId = (table.dataset.workKey ?? '').replace(/^\/works\//, '');
    const ebooksOnly = table.dataset.ebooksOnly === 'true';
    const selectedEdition = (table.dataset.selectedEdition ?? '').replace(/^\/books\//, '');
    const parsedTotal = Number(table.dataset.totalCount);
    const unfilteredTotal = table.dataset.totalCount !== undefined && Number.isFinite(parsedTotal) ? parsedTotal : rows.length;
    const isLazy = table.dataset.lazy === 'true' && Boolean(workId) && unfilteredTotal > rows.length;
    const paginated = (isLazy ? unfilteredTotal : rows.length) >= 4;

    const empty = document.createElement('tr');
    empty.insertCell().colSpan = headers.length;
    empty.cells[0].textContent = _('No matching records found');

    const loadError = document.createElement('tr');
    loadError.insertCell().colSpan = headers.length;
    loadError.cells[0].textContent = _('Failed to load editions. Please try again.');

    let column = 1;
    let ascending = true;
    let page = 1;
    let queryText = '';
    let terms = [];
    let activeController = null;
    let searchTimer = null;

    function getPageSize() {
        if (!paginated) return Math.max(1, rows.length);
        if (length.value === '-1') return isLazy ? MAX_LAZY_PAGE_SIZE : Math.max(1, rows.length);
        return Number(length.value);
    }

    function canServeFromInitialSsr() {
        return isLazy && page === 1 && column === 1 && ascending && !queryText && getPageSize() <= rows.length;
    }

    function updatePagerAndInfo(visibleCount, totalMatching, startOffset, filtered) {
        const size = getPageSize();
        const pages = Math.ceil(totalMatching / size);
        pagination.setAttribute('total-pages', String(pages));
        pagination.setAttribute('current-page', String(page));
        pager.hidden = pages < 2;
        if (paginated) {
            const summary = visibleCount
                ? fmt(_('Showing %(start)s to %(end)s of %(total)s entries'), { start: startOffset + 1, end: startOffset + visibleCount, total: totalMatching })
                : _('Showing 0 to 0 of 0 entries');
            const filteredSummary =
                filtered && totalMatching < unfilteredTotal ? fmt(_('(filtered from %(max)s total entries)'), { max: unfilteredTotal }) : '';
            info.textContent = [summary, filteredSummary].filter(Boolean).join(' ');
        }
    }

    function renderLocal() {
        const filtered = rows.filter(row => terms.every(term => row.search.includes(term)));
        const size = getPageSize();
        const totalMatching = canServeFromInitialSsr() ? unfilteredTotal : filtered.length;
        const pages = Math.ceil(totalMatching / size);
        page = Math.min(page, Math.max(1, pages));
        const start = (page - 1) * size;
        const visible = filtered.slice(start, start + size);
        body.replaceChildren(...(visible.length ? visible.map(row => row.element) : [empty]));
        updatePagerAndInfo(visible.length, totalMatching, start, filtered.length < rows.length);
        table.dispatchEvent(new Event('editions-table-draw', { bubbles: true }));
    }

    async function fetchPage() {
        activeController?.abort();
        const controller = new AbortController();
        activeController = controller;

        table.setAttribute('aria-busy', 'true');
        body.classList.add('editions-table__body--loading');

        try {
            const size = getPageSize();
            const offset = (page - 1) * size;
            const params = {
                work_id: workId,
                q: queryText,
                offset: String(offset),
                limit: String(size),
                ebooks_only: String(ebooksOnly),
                sort: SORT_OPTIONS[column][ascending ? 0 : 1],
                redirect_to: window.location.pathname + window.location.search
            };
            if (selectedEdition) {
                params.selected_edition = selectedEdition;
            }
            const response = await fetch(buildPartialsUrl('WorkEditionsTable', params), {
                credentials: 'same-origin',
                signal: controller.signal
            });
            if (controller.signal.aborted) return;
            if (!response.ok) {
                throw new Error(`WorkEditionsTable returned HTTP ${response.status}`);
            }
            const data = await response.json();
            if (controller.signal.aborted) return;

            const numFound = Number(data.num_found ?? 0);
            const pages = Math.ceil(numFound / size);
            if (page > Math.max(1, pages)) {
                page = Math.max(1, pages);
                return fetchPage();
            }

            const fetchedRows = parseTableRows(data.rows);
            body.replaceChildren(...(fetchedRows.length ? fetchedRows : [empty]));
            if (fetchedRows.length) void loadNewAvailability(body);
            updatePagerAndInfo(fetchedRows.length, numFound, offset, Boolean(queryText));
            table.dispatchEvent(new Event('editions-table-draw', { bubbles: true }));
        } catch (error) {
            if (controller.signal.aborted || error?.name === 'AbortError') return;
            body.replaceChildren(loadError);
            if (paginated) info.textContent = '';
            table.dispatchEvent(new Event('editions-table-draw', { bubbles: true }));
        } finally {
            if (activeController === controller) {
                activeController = null;
                table.removeAttribute('aria-busy');
                body.classList.remove('editions-table__body--loading');
            }
        }
    }

    function render() {
        if (!isLazy || canServeFromInitialSsr()) {
            activeController?.abort();
            activeController = null;
            table.removeAttribute('aria-busy');
            body.classList.remove('editions-table__body--loading');
            renderLocal();
            return;
        }
        void fetchPage();
    }

    function updateSort() {
        if (!isLazy) {
            rows.sort((left, right) => {
                const a = left.sort[column];
                const b = right.sort[column];
                if (a === b) return 0;
                return (a < b ? -1 : 1) * (ascending ? 1 : -1);
            });
        }
        const titles = [
            column !== 0 ? _('Sort by publish date') : ascending ? _('Sort latest to earliest') : _('Sort earliest to latest'),
            column !== 1 ? _('Available to read') : ascending ? _('Push readable versions to the bottom') : _('Sort by editions to read')
        ];
        headers.forEach((header, index) => {
            if (index === column) header.setAttribute('aria-sort', ascending ? 'ascending' : 'descending');
            else header.removeAttribute('aria-sort');
            header.querySelector('button').title = titles[index];
        });
    }

    headers.forEach((header, index) => {
        const button = header.querySelector('button');
        button.disabled = false;
        button.addEventListener('click', () => {
            clearTimeout(searchTimer);
            ascending = column !== index || !ascending;
            column = index;
            page = 1;
            updateSort();
            render();
        });
    });

    if (paginated) {
        const saved = localStorage.getItem(LS_RESULTS_LENGTH_KEY);
        length.value = Array.from(length.options).some(option => option.value === saved) ? saved : String(DEFAULT_LENGTH);
        // Translators can place the select anywhere in the label.
        const [before, after] = _('Show %(menu)s entries').split('%(menu)s');
        length.before(before);
        length.after(after ?? '');
        controls.hidden = false;
        info.hidden = false;
        search.addEventListener('input', () => {
            queryText = search.value.trim();
            terms = Array.from(foldSearch(search.value).matchAll(/"([^"]+)"|(\S+)/g), match => match[1] ?? match[2]);
            page = 1;
            if (!isLazy) {
                render();
                return;
            }
            clearTimeout(searchTimer);
            if (!queryText) {
                render();
                return;
            }
            searchTimer = setTimeout(() => {
                void fetchPage();
            }, SEARCH_DEBOUNCE_MS);
        });
        let sizeBeforeChange = getPageSize();
        length.addEventListener('change', () => {
            clearTimeout(searchTimer);
            const previousStart = (page - 1) * sizeBeforeChange;
            sizeBeforeChange = getPageSize();
            page = sizeBeforeChange > 0 ? Math.floor(previousStart / sizeBeforeChange) + 1 : 1;
            localStorage.setItem(LS_RESULTS_LENGTH_KEY, length.value);
            render();
        });
        pagination.addEventListener('ol-pagination-change', event => {
            clearTimeout(searchTimer);
            event.preventDefault();
            page = event.detail.page;
            render();
        });
    }

    // Ask about every row before render() takes the other pages' rows out of the document.
    loadNewAvailability(table).then(() => {
        if (isLazy) return;
        const changed = rows.filter(row => String(row.sort) !== String(sortKeys(row.element)));
        if (!changed.length) return;
        changed.forEach(row => {
            row.sort = sortKeys(row.element);
        });
        updateSort();
        render();
    });
    updateSort();
    render();
}
