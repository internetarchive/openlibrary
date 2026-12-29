import { _, fmt, ngettext } from './i18n.js';

const importLabel = count => fmt(ngettext('Import %(count)s Book', 'Import %(count)s Books', count), { count });
const CHUNK_SIZE = 20;

/**
 * Sends one batch of books to the server, which imports them and reports on each one.
 * @param {string} url
 * @param {HTMLTableRowElement[]} rows
 * @returns {Promise<{row_id: string, status: string, reason?: string, warnings?: string[]}[]>}
 */
async function importBooks(url, rows) {
    const books = rows.map(({ dataset }) => ({
        row_id: dataset.rowid,
        isbn: dataset.isbn,
        isbn13: dataset.isbn13,
        shelves: dataset.shelves
            .split(',')
            .map(shelf => shelf.trim())
            .filter(Boolean),
        rating: dataset.rating,
        date_read: dataset.dateRead
    }));
    const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ books }),
        redirect: 'error'
    });
    if (!response.ok) throw new Error(`Import failed: ${response.status}`);
    return (await response.json()).results;
}

function showResult(row, result) {
    const imported = result?.status === 'success';
    const status = row.querySelector('.import-status');
    const reason = row.querySelector('.status-reason');
    row.classList.toggle('import-success', imported);
    row.classList.toggle('import-failure', !imported);
    status.textContent = imported ? _('Imported') : _('Error');
    status.classList.toggle('success-imported', imported);
    status.classList.toggle('error-imported', !imported);

    const details = result?.warnings?.join(', ');
    reason.classList.toggle('warning-imported', imported && Boolean(details));
    if (imported) {
        reason.textContent = details ? fmt(_('Warning: %(details)s'), { details }) : '';
    } else {
        reason.textContent = result?.reason || _('Something went wrong. Try again.');
    }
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
 * Builds a CSV of the books that could not be imported, with the tables' own columns (ISBN,
 * Title, My Rating, Shelves, ...) followed by the reason, so the patron can add those books by hand.
 * @param {HTMLTableElement | null} table the books that were sent to the server
 * @param {HTMLTableElement | null} missingIsbnTable the books without an ISBN, which are never sent
 * @returns {string}
 */
export function buildFailuresCsv(table, missingIsbnTable) {
    const text = cells => [...cells].map(cell => cell.textContent.trim());
    // The import table starts with a checkbox and ends with the status and its reason;
    // the other one ends with an action.
    const columns = table ? text(table.tHead.rows[0].cells).slice(1, -2) : text(missingIsbnTable.tHead.rows[0].cells).slice(0, -1);
    const lines = [[...columns, _('Reason')]];
    for (const row of table?.querySelectorAll('tr.import-failure') ?? []) {
        const cells = text(row.cells);
        lines.push([...cells.slice(1, -2), cells.at(-1)]);
    }
    for (const row of missingIsbnTable?.tBodies[0].rows ?? []) {
        lines.push([...text(row.cells).slice(0, -1), _('No ISBN')]);
    }
    return lines.map(fields => fields.map(toCsvField).join(',')).join('\r\n');
}

/**
 * Shows how many books were imported and how many were not, and offers the ones that were not as
 * a CSV. Called once every row has its outcome. The summary box is a status region that is on the
 * page from the start, and only its contents appear here: screen readers announce a change to a
 * live region that is already in the accessibility tree, not one that is revealed and filled at once.
 * @param {HTMLTableElement | null} table
 * @param {HTMLTableElement | null} missingIsbnTable
 */
function showImportSummary(table, missingIsbnTable) {
    const summary = document.querySelector('.import-summary');
    const imported = table?.querySelectorAll('tr.import-success').length ?? 0;
    const failed = (table?.querySelectorAll('tr.import-failure').length ?? 0) + (missingIsbnTable?.tBodies[0].rows.length ?? 0);
    const text = summary.querySelector('.import-summary-text');
    text.textContent = fmt(_('%(imported)s imported, %(failed)s could not be imported'), { imported, failed });
    text.classList.remove('hidden');
    summary.querySelector('.download-failures').classList.toggle('hidden', failed === 0);
}

export function initGoodreadsImport() {
    const table = document.querySelector('.import-table:not(.import-table--missing-isbns)');
    const missingIsbnTable = document.querySelector('.import-table--missing-isbns');

    document.querySelector('.download-failures').addEventListener('click', () => {
        // The byte order mark lets spreadsheet apps read non-ASCII titles as UTF-8
        const url = URL.createObjectURL(new Blob([`\uFEFF${buildFailuresCsv(table, missingIsbnTable)}`], { type: 'text/csv;charset=utf-8' }));
        const link = document.createElement('a');
        link.href = url;
        link.download = 'goodreads-import-failures.csv';
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 0);
    });

    if (!table) {
        showImportSummary(table, missingIsbnTable);
        return;
    }

    const form = document.getElementById('import-form');
    const submit = form.querySelector('.import-submit');
    const cancel = form.querySelector('.cancel-button');
    const toggleAll = table.querySelector('th.toggle-all input');
    const inputs = [...table.querySelectorAll('input.add-book')];
    // Books that are imported can't be sent again, the failed ones can
    const isImported = input => input.closest('tr').classList.contains('import-success');
    const selectedBooks = () => inputs.filter(input => input.checked && !isImported(input));

    function syncSelection() {
        const count = selectedBooks().length;
        const remaining = inputs.filter(input => !isImported(input)).length;
        submit.textContent = importLabel(count);
        submit.disabled = count === 0;
        toggleAll.disabled = remaining === 0;
        toggleAll.checked = count > 0 && count === remaining;
        toggleAll.indeterminate = count > 0 && count !== remaining;
    }

    toggleAll.addEventListener('change', () => {
        for (const input of inputs) {
            if (!isImported(input)) input.checked = toggleAll.checked;
        }
        syncSelection();
    });
    for (const input of inputs) input.addEventListener('change', syncSelection);
    syncSelection();

    cancel.addEventListener('click', () => window.location.reload());
    form.addEventListener('submit', async event => {
        event.preventDefault();
        const rows = selectedBooks().map(input => input.closest('tr'));
        if (submit.disabled || !rows.length) return;
        submit.disabled = true;
        toggleAll.disabled = true;
        for (const input of inputs) input.disabled = true;
        cancel.classList.remove('hidden');
        for (const item of table.querySelectorAll('.import-status, .status-reason')) item.classList.remove('hidden');

        for (let start = 0; start < rows.length; start += CHUNK_SIZE) {
            const progress = rows.length > CHUNK_SIZE ? ` (${start}/${rows.length})` : '';
            submit.textContent = _('Importing, please wait...') + progress;
            const chunk = rows.slice(start, start + CHUNK_SIZE);
            // Without a result, every book of the batch is shown as failed
            const results = await importBooks(form.action, chunk).catch(() => []);
            for (const row of chunk) {
                showResult(
                    row,
                    results.find(result => result.row_id === row.dataset.rowid)
                );
            }
        }

        for (const input of inputs) {
            input.disabled = isImported(input);
            if (input.disabled) input.checked = false;
        }
        syncSelection();
        cancel.classList.add('hidden');
        if (table.querySelector('tr.import-success')) document.getElementById('go-to-log-btn').classList.remove('hidden');
        showImportSummary(table, missingIsbnTable);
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
