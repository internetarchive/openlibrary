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
    if (!inputs.length) showStatuses();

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
