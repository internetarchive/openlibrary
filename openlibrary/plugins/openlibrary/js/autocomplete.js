import { initCatalogCombobox } from './catalog-combobox.js';
import { initEditorRowReorder } from './editor-row-reorder.js';
import { _, fmt } from './i18n.js';

/**
 * Port of code in vendor/js/jquery-autocomplete removed in e91119b
 * @param {string} value
 * @param {string} term to highlight in value, its assumed these are plain text or safe HTML.
 * @return {string}
 */
export function highlight(value, term) {
    const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    return value.replace(new RegExp(`(?![^&;]+;)(?!<[^<>]*)(${escaped})(?![^<>]*>)(?![^&;]+;)`, 'gi'), '<strong>$1</strong>');
}

/** Normalize catalog results to the combobox value and optional key, with rendered labels. */
export const mapApiResultsToAutocompleteSuggestions = (results, labelFormatter, addNewFieldTerm) => {
    const mapAPIResultToSuggestedItem = r => ({
        key: r.key,
        label: labelFormatter(r),
        value: r.name,
        ...(r.recent ? { recent: true } : {})
    });

    const suggestions = results.map(mapAPIResultToSuggestedItem);
    if (addNewFieldTerm) {
        suggestions.push(mapAPIResultToSuggestedItem({ name: addNewFieldTerm, key: '__new__' }));
    }
    return suggestions;
};

/**
 * Add the value of every row of a multi-input autocomplete whose key changed
 * since the page loaded to a store of recent values. Each row holds its
 * original key in `data-recent-initial`; rows added on the page have none.
 * @param {HTMLElement} container - the `.multi-input-autocomplete` element
 * @param {import('./recent-values.js').RecentValueStore} store
 */
export function addChangedRowsToRecentValues(container, store) {
    container.querySelectorAll('.mia__input').forEach(row => {
        const key = row.querySelector('.ac-input__value')?.value;
        const name = row.querySelector('.ac-input__visible')?.value.trim();
        if (key && name && key !== (row.dataset.recentInitial || '')) {
            store.addRecentValue({ key, name });
            row.dataset.recentInitial = key;
        }
    });
}

/**
 * Block the enclosing form's submit while a row has text typed in but nothing picked
 * from the suggestions (an empty hidden key), and show `message` on that row instead.
 * @param {HTMLElement} container - the .multi-input-autocomplete element
 * @param {string} message - error shown on the row's visible input
 */
export function requirePickOnSubmit(container, message) {
    const form = container.closest('form');
    if (!form) {
        return;
    }
    // The browser checks validity before the submit event, so a message left set
    // would block the next save without this check re-running.
    container.addEventListener('input', clearUnpickedMessage);
    container.addEventListener('focusout', clearUnpickedMessage);
    form.addEventListener('submit', event => {
        // A hidden block, like translated-from on a book that isn't a translation, isn't saved.
        if (container.hidden) return;
        const row = findUnpickedRow(container);
        if (row) {
            event.preventDefault();
            showUnpickedMessage(row.querySelector('.ac-input__visible'), message);
        }
    });
}

/**
 * Find the first row with a value typed into any of its fields but no key picked.
 * @param {HTMLElement} container - the .multi-input-autocomplete element
 * @returns {HTMLElement|undefined} the row's .ac-input element
 */
function findUnpickedRow(container) {
    return [...container.querySelectorAll('.ac-input')].find(row => {
        const hasText = [...row.querySelectorAll('input:not([type="hidden"])')].some(input => input.value.trim());
        return hasText && !row.querySelector('.ac-input__value').value.trim();
    });
}

/**
 * Clear the unpicked-row message from the row the event happened in.
 * @param {Event} event - an input or focusout event from inside the container
 */
function clearUnpickedMessage(event) {
    event.target.closest('.ac-input')?.querySelector('.ac-input__visible').setCustomValidity('');
}

/**
 * Show `message` on the input, first switching to its <ol-tabs> panel if that is
 * hidden, since the browser can't show the message on a hidden field.
 * @param {HTMLInputElement} input - the row's visible input
 * @param {string} message - error to show
 * @returns {Promise<void>}
 */
async function showUnpickedMessage(input, message) {
    const panel = input.closest('ol-tabs > [id]');
    const tabs = panel?.parentElement;
    if (tabs && tabs.selected !== panel.id) {
        tabs.selected = panel.id;
        await tabs.updateComplete;
    }
    input.setCustomValidity(message);
    input.reportValidity();
}

function setupAutocomplete(
    input,
    { endpoint, formatItem, max, addNew, newName, recentStore, searchTerm = value => value.trim(), filterResults = results => results, select }
) {
    return initCatalogCombobox(input, {
        searchOnFocus: Boolean(recentStore),
        async query(value, signal) {
            const term = searchTerm(value);
            if (recentStore && !term) {
                return mapApiResultsToAutocompleteSuggestions(
                    recentStore.getRecentValues().map(({ key, name }) => ({ key, name, recent: true })),
                    formatItem
                );
            }
            if (term.length < 2) return [];
            const url = new URL(endpoint, location.href);
            url.searchParams.set('q', term);
            url.searchParams.set('limit', max);
            const lang = new URLSearchParams(location.search).get('lang');
            if (lang !== null) url.searchParams.set('lang', lang);
            const response = await fetch(url, { signal });
            const records = filterResults(await response.json(), value);
            const create = addNew === true || (typeof addNew === 'function' && addNew(term));
            return mapApiResultsToAutocompleteSuggestions(records, record => highlight(formatItem(record), term), create ? newName || term : null);
        },
        select
    });
}

export function initMultiInputAutocomplete(container, renderInput, options) {
    const rows = () => [...container.querySelectorAll('.mia__input')];
    const closeMenus = new WeakMap();
    const form = container.closest('form');
    const { allowEmpty, recentStore, requirePickMessage, sortable, preserveKey } = options;

    function bindInput(input) {
        if (input.type === 'hidden' || input.readOnly) return;
        const row = input.closest('.ac-input');
        const key = row.querySelector('.ac-input__value');
        const preview = row.querySelector('.ac-input__preview');
        const original = { value: input.value, key: key.value };
        const cancel = setupAutocomplete(input, {
            ...options,
            select(item) {
                input.value = item.value;
                key.value = item.key;
                original.value = item.value;
                original.key = item.key;
                if (preview) preview.innerHTML = item.label;
                input.classList.add('accept');
            }
        });
        closeMenus.set(row, cancel);
        input.addEventListener('input', () => {
            input.classList.remove('accept', 'reject');
            if (preserveKey) return;
            key.value = input.value.trim() === original.value.trim() ? original.key : '';
            if (preview) preview.replaceChildren();
        });
    }

    function updateRemoveButtons() {
        const hide = !allowEmpty && rows().length <= 1;
        container.querySelectorAll('.mia__input .mia__remove').forEach(button => {
            button.hidden = hide;
        });
    }

    function updateIndices() {
        rows().forEach((row, index) => {
            row.querySelectorAll('.mia__index').forEach(label => {
                label.textContent = label.textContent.replace(/\d+/, index + 1);
            });
            const ids = new Map();
            row.querySelectorAll('[name]').forEach(field => {
                const indexSegment = /(^|--)(\d+)(?=--|$)/;
                const match = field.name.match(indexSegment);
                if (!match) return;
                field.name = field.name.replace(indexSegment, `${match[1]}${index}`);
                if (!field.id) return;
                const oldId = field.id;
                const oldIndex = match[2];
                field.id = oldId.replace(new RegExp(`(^|-)${oldIndex}(?=-|$)`), (_segment, prefix) => `${prefix}${index}`);
                ids.set(oldId, field.id);
            });
            row.querySelectorAll('label[for]').forEach(label => {
                if (ids.has(label.htmlFor)) label.htmlFor = ids.get(label.htmlFor);
            });
        });
    }

    container.querySelectorAll('.ac-input__visible').forEach(bindInput);
    updateRemoveButtons();
    if (requirePickMessage) requirePickOnSubmit(container, requirePickMessage);
    if (recentStore) {
        rows().forEach(row => {
            row.dataset.recentInitial = row.querySelector('.ac-input__value').value;
        });
        form?.addEventListener('submit', event => {
            if (event.submitter?.name === '_delete' || (requirePickMessage && findUnpickedRow(container))) return;
            addChangedRowsToRecentValues(container, recentStore);
        });
    }
    if (sortable) initEditorRowReorder(container, rows, updateIndices);

    container.addEventListener('click', event => {
        const action = event.target.closest('.mia__add, .mia__remove, .mia__move');
        if (!action) return;
        event.preventDefault();
        if (action.classList.contains('mia__add')) {
            const template = document.createElement('template');
            template.innerHTML = renderInput(rows().length, { key: '', name: '' });
            const row = template.content.firstElementChild;
            action.before(row);
            bindInput(row.querySelector('.ac-input__visible'));
            updateRemoveButtons();
            return;
        }

        const row = action.closest('.mia__input');
        if (!row) return;
        const allRows = rows();
        if (action.classList.contains('mia__remove')) {
            if (!allowEmpty && allRows.length <= 1) return;
            closeMenus.get(row)?.();
            row.remove();
            updateRemoveButtons();
            updateIndices();
            return;
        }

        const total = allRows.length;
        const requested = prompt(fmt(_('Enter the new position (1-%(total)s):'), { total }));
        if (requested === null) return;
        const position = Number(requested);
        if (!Number.isInteger(position) || position < 1 || position > total) {
            alert(fmt(_('Please enter a valid number between 1 and %(total)s.'), { total }));
            return;
        }
        const current = allRows.indexOf(row) + 1;
        if (position === current) {
            alert(_('Item is already at that position.'));
            return;
        }
        const target = allRows[position - 1];
        if (position < current) target.before(row);
        else target.after(row);
        updateIndices();
        action.focus();
    });
}

function csvFields(value) {
    return Array.from(`,${value}`.matchAll(/,\s*("(?:[^"]|"")*(?:"|$)|[^,]*)/g), ([, field]) => {
        const text = field.trim();
        return text.startsWith('"') ? text.slice(1).replace(/"$/, '').replace(/""/g, '"') : text;
    });
}

export function initCsvAutocomplete(input, endpoint, formatItem) {
    setupAutocomplete(input, {
        endpoint,
        formatItem,
        max: 25,
        searchTerm: value => csvFields(value).pop(),
        filterResults(records, value) {
            const existing = new Set(csvFields(value).slice(0, -1));
            return records.filter(record => !existing.has(record.name));
        },
        select(item) {
            const terms = new Set(csvFields(input.value).slice(0, -1).filter(Boolean));
            terms.add(item.value);
            const escaped = [...terms].map(term => (/[",]/.test(term) ? `"${term.replace(/"/g, '""')}"` : term));
            input.value = `${escaped.join(', ')}, `;
            input.dispatchEvent(new Event('input', { bubbles: true }));
        }
    });
}
