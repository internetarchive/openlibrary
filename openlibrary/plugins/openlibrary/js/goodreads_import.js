import { _, fmt, ngettext } from './i18n.js';

const importLabel = count => fmt(ngettext('Import %(count)s Book', 'Import %(count)s Books', count), { count });
const shelves = new Map([
    ['read', 3],
    ['currently-reading', 2],
    ['to-read', 1]
]);

async function postImport(path, body, json = false) {
    const response = await fetch(path, {
        method: 'POST',
        headers: json ? { 'Content-Type': 'application/json', Accept: 'application/json' } : { Accept: 'application/json' },
        body: json ? JSON.stringify(body) : new URLSearchParams(body),
        redirect: 'error'
    });
    if (!response.ok || (await response.json())?.error) {
        throw new Error(`Import step failed: ${response.status}`);
    }
}

async function importBook({ isbn, shelf, rating, readDate }) {
    if (!isbn) return { imported: false, failures: [_('No ISBN')] };
    const shelfId = shelves.get(shelf);
    if (!shelfId) return { imported: false, failures: [_('Custom shelves are not supported')] };

    let edition;
    try {
        const response = await fetch(`/isbn/${encodeURIComponent(isbn)}.json`);
        if (!response.ok) throw new Error('ISBN lookup failed');
        edition = await response.json();
        if (!edition.key || !edition.works?.[0]?.key) throw new Error('ISBN has no work');
    } catch {
        return { imported: false, failures: [_('Book not in collection')] };
    }

    const work = edition.works[0].key;
    const fields = { edition_id: edition.key, bookshelf_id: shelfId };
    try {
        await postImport(`${work}/bookshelves.json`, { ...fields, dont_remove: true });
    } catch {
        return { imported: false, failures: [_('Failed to add book to reading log')] };
    }

    const failures = [];
    if (rating && rating !== '0') {
        try {
            await postImport(`${work}/ratings.json`, { ...fields, rating: Number(rating) });
        } catch {
            failures.push(_('Failed to add rating'));
        }
    }
    if (readDate) {
        const [year, month, day] = readDate.split('/').map(Number);
        try {
            await postImport(`${work}/check-ins`, { edition_key: edition.key, event_type: 3, year, month, day }, true);
        } catch {
            failures.push(_('Failed to set the read date'));
        }
    }
    return { imported: true, failures };
}

/**
 * Quotes one CSV field when it needs it (RFC 4180): a field holding a comma, a double quote or a
 * line break is wrapped in double quotes, with every double quote inside it doubled.
 * @param {string} value
 * @returns {string}
 */
export function toCsvField(value) {
    // A field starting with one of these is read as a formula by spreadsheet apps, so it gets a
    // leading apostrophe, which they show as plain text (OWASP's advice for CSV injection).
    const field = ['=', '+', '-', '@', '\t', '\r'].includes(value[0]) ? `'${value}` : value;
    // No regex literal with a quote in it here: Babel's JavaScript extractor, which builds
    // messages.pot, reads that quote as the start of a string and skips every _() after it.
    const needsQuotes = ['"', ',', '\r', '\n'].some(ch => field.includes(ch));
    return needsQuotes ? `"${field.replaceAll('"', '""')}"` : field;
}

/**
 * The rows of the import table that could not be imported: the ones the import marked as failed,
 * and the ones without an ISBN, which are never sent.
 * @param {HTMLTableElement} table
 * @returns {HTMLTableRowElement[]}
 */
export function getFailedRows(table) {
    return [...table.tBodies[0].rows].filter(row => row.classList.contains('import-failure') || row.querySelector('td.books-wo-isbn') !== null);
}

/**
 * Builds a CSV of the books that could not be imported, with the table's own columns (ISBN,
 * Title, My Rating, Exclusive Shelf, Date Read) followed by the reason, so the patron can add
 * those books by hand.
 * @param {HTMLTableElement} table
 * @returns {string}
 */
export function buildFailuresCsv(table) {
    const headers = [...table.tHead.rows[0].cells].map(th => th.textContent.trim());
    // The first column is the checkbox, the last two are the import status and its reason
    const columns = headers.slice(1, -2);
    const lines = [[...columns, headers[headers.length - 1]]];
    for (const row of getFailedRows(table)) {
        const cells = [...row.cells].map(td => td.textContent.trim());
        lines.push([...cells.slice(1, 1 + columns.length), cells[cells.length - 1]]);
    }
    return lines.map(fields => fields.map(toCsvField).join(',')).join('\r\n');
}

/**
 * Shows how many books were imported and how many were not, and offers the ones that were not as
 * a CSV. Called once every row has its outcome. The summary box is a status region that is on the
 * page from the start, and only its contents appear here: screen readers announce a change to a
 * live region that is already in the accessibility tree, not one that is revealed and filled at once.
 * @param {HTMLTableElement} table
 */
function showImportSummary(table) {
    const summary = document.querySelector('.import-summary');
    const imported = table.querySelectorAll('td.success-imported').length;
    const failed = getFailedRows(table).length;
    const text = summary.querySelector('.import-summary-text');
    text.textContent = fmt(_('%(imported)s imported, %(failed)s could not be imported'), { imported, failed });
    text.classList.remove('hidden');
    summary.querySelector('.download-failures').classList.toggle('hidden', failed === 0);
}

export function initGoodreadsImport() {
    const table = document.querySelector('.import-table');
    const submit = document.querySelector('.import-submit');
    const toggleAll = table.querySelector('th.toggle-all input');
    const inputs = Array.from(table.querySelectorAll('input.add-book'));
    const cancel = document.querySelector('.cancel-button');
    const progress = document.getElementById('myProgress');
    const bar = document.getElementById('myBar');

    function selectedBooks() {
        return inputs.filter(input => input.checked);
    }

    function syncSelection() {
        const count = selectedBooks().length;
        submit.value = importLabel(count);
        submit.disabled = count === 0;
        toggleAll.checked = count > 0 && count === inputs.length;
        toggleAll.indeterminate = count > 0 && count !== inputs.length;
    }

    function showStatuses() {
        for (const item of table.querySelectorAll('.import-status, .status-reason, .books-wo-isbn')) {
            item.classList.remove('hidden');
        }
    }

    toggleAll.addEventListener('change', () => {
        for (const input of inputs) input.checked = toggleAll.checked;
        syncSelection();
    });
    for (const input of inputs) input.addEventListener('change', syncSelection);
    syncSelection();
    if (!inputs.length) {
        showStatuses();
        showImportSummary(table);
    }

    document.querySelector('.download-failures').addEventListener('click', () => {
        // The byte order mark lets spreadsheet apps read non-ASCII titles as UTF-8
        const url = URL.createObjectURL(new Blob([`\uFEFF${buildFailuresCsv(table)}`], { type: 'text/csv;charset=utf-8' }));
        const link = document.createElement('a');
        link.href = url;
        link.download = 'goodreads-import-failures.csv';
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 0);
    });

    cancel.addEventListener('click', () => window.location.reload());
    submit.addEventListener('click', async () => {
        const books = selectedBooks();
        if (submit.disabled || !books.length) return;
        submit.disabled = true;
        submit.classList.add('hidden');
        toggleAll.disabled = true;
        for (const input of inputs) input.disabled = true;
        progress.classList.remove('hidden');
        cancel.classList.remove('hidden');
        showStatuses();

        let completed = 0;
        for (const input of books) {
            const row = input.closest('tr');
            row.classList.add('selected');
            const { imported, failures } = await importBook(input.dataset);
            row.classList.remove('selected');
            row.classList.toggle('import-failure', !imported);
            const status = row.insertCell();
            status.className = imported ? 'success-imported' : 'error-imported';
            status.textContent = imported ? _('Imported') : _('Error');
            const reason = row.insertCell();
            if (failures.length) {
                const details = failures.join(', ');
                reason.className = imported ? 'warning-imported' : 'error-imported';
                reason.textContent = imported ? fmt(_('Warning: %(details)s'), { details }) : details;
            }
            completed++;
            bar.style.width = `${(completed / books.length) * 100}%`;
            bar.textContent = fmt(ngettext('%(count)s Book', '%(count)s Books', completed), { count: completed });
        }
        const link = document.createElement('a');
        link.href = '/account/books';
        link.style.color = 'white';
        link.textContent = _('Go to your Reading Log');
        bar.replaceChildren(link);
        cancel.classList.add('hidden');
        showImportSummary(table);
    });
}

/**
 * The "express interest" buttons for imports Open Library doesn't support yet:
 * the click is tracked, and this thanks the patron.
 * @param {NodeListOf<HTMLButtonElement>} buttons
 */
export function initExpressInterest(buttons) {
    for (const button of buttons) {
        button.addEventListener('click', () => alert(_('Interest recorded, thank you!')));
    }
}
