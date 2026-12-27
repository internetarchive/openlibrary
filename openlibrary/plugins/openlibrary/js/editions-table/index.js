import { _, fmt } from '../i18n.js';
import { loadNewAvailability } from '../load-availability.js';

const DEFAULT_LENGTH = 3;
const LS_RESULTS_LENGTH_KEY = 'editions-table.resultsLength';
const initialized = new WeakSet();

function foldSearch(text) {
    return text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
}

function sortKeys(row) {
    return Array.from(row.cells, cell => cell.dataset.sort ?? '');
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
    const paginated = rows.length >= 4;
    const empty = document.createElement('tr');
    empty.insertCell().colSpan = headers.length;
    empty.cells[0].textContent = _('No matching records found');

    let column = 1;
    let ascending = true;
    let page = 1;
    let terms = [];

    function render() {
        const filtered = rows.filter(row => terms.every(term => row.search.includes(term)));
        const size = paginated && length.value !== '-1' ? Number(length.value) : Math.max(1, rows.length);
        const pages = Math.ceil(filtered.length / size);
        page = Math.min(page, Math.max(1, pages));
        const start = (page - 1) * size;
        const visible = filtered.slice(start, start + size);
        body.replaceChildren(...(visible.length ? visible.map(row => row.element) : [empty]));

        pagination.setAttribute('total-pages', String(pages));
        pagination.setAttribute('current-page', String(page));
        pager.hidden = pages < 2;
        if (paginated) {
            const summary = visible.length
                ? fmt(_('Showing %(start)s to %(end)s of %(total)s entries'), { start: start + 1, end: start + visible.length, total: filtered.length })
                : _('Showing 0 to 0 of 0 entries');
            const filteredSummary = filtered.length < rows.length ? fmt(_('(filtered from %(max)s total entries)'), { max: rows.length }) : '';
            info.textContent = [summary, filteredSummary].filter(Boolean).join(' ');
        }

        table.dispatchEvent(new Event('editions-table-draw', { bubbles: true }));
    }

    function updateSort() {
        rows.sort((left, right) => {
            const a = left.sort[column];
            const b = right.sort[column];
            if (a === b) return 0;
            return (a < b ? -1 : 1) * (ascending ? 1 : -1);
        });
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
            terms = Array.from(foldSearch(search.value).matchAll(/"([^"]+)"|(\S+)/g), match => match[1] ?? match[2]);
            page = 1;
            render();
        });
        let sizeBeforeChange = Number(length.value);
        length.addEventListener('change', () => {
            const previousStart = (page - 1) * sizeBeforeChange;
            sizeBeforeChange = Number(length.value);
            page = sizeBeforeChange > 0 ? Math.floor(previousStart / sizeBeforeChange) + 1 : 1;
            localStorage.setItem(LS_RESULTS_LENGTH_KEY, length.value);
            render();
        });
        pagination.addEventListener('ol-pagination-change', event => {
            event.preventDefault();
            page = event.detail.page;
            render();
        });
    }

    // Ask about every row before render() takes the other pages' rows out of the document.
    loadNewAvailability(table).then(() => {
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
