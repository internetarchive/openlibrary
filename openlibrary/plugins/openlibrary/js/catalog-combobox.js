import { _ } from './i18n.js';

let nextListId = 0;

/**
 * Enhance an editor's existing input and keep its native form association.
 * Selections use the ol-autocomplete-select event from #14598 with an extra catalog key.
 */
export function initCatalogCombobox(input, { query, select, searchOnFocus = false, searchOnArrowDown = false, selectExactMatch = false }) {
    const list = document.createElement('ul');
    list.className = 'ac_results';
    list.id = `catalog-options-${nextListId++}`;
    list.setAttribute('role', 'listbox');
    list.style.position = 'fixed';
    list.style.display = 'block';

    // A textarea may not take role=combobox; it stays a textbox, which supports aria-activedescendant.
    const isTextInput = input.tagName === 'INPUT';
    if (isTextInput) {
        input.setAttribute('role', 'combobox');
        input.setAttribute('aria-expanded', 'false');
    }
    input.setAttribute('autocomplete', 'off');
    input.setAttribute('aria-autocomplete', 'list');

    let items = [];
    let active = -1;
    let timeout;
    let request;

    function positionList() {
        const rect = input.getBoundingClientRect();
        const below = window.innerHeight - rect.bottom;
        const above = rect.top;
        const height = Math.min(list.scrollHeight, 290);
        const flip = below < height && above > below;
        list.style.minWidth = `${Math.min(rect.width, window.innerWidth)}px`;
        list.style.maxWidth = `${Math.min(600, window.innerWidth)}px`;
        list.style.maxHeight = `${Math.max(0, Math.min(290, flip ? above : below))}px`;
        list.style.left = `${Math.max(0, Math.min(rect.left, window.innerWidth - list.offsetWidth))}px`;
        list.style.top = `${flip ? rect.top - list.offsetHeight : rect.bottom}px`;
    }

    function close() {
        items = [];
        active = -1;
        list.remove();
        window.removeEventListener('scroll', positionList, true);
        window.removeEventListener('resize', positionList);
        if (isTextInput) input.setAttribute('aria-expanded', 'false');
        input.removeAttribute('aria-controls');
        input.removeAttribute('aria-activedescendant');
    }

    function cancel() {
        clearTimeout(timeout);
        request?.abort();
        request = undefined;
        close();
    }

    function show(results) {
        if (!results.length) return;
        items = results;
        if (selectExactMatch) {
            // Typing a value that exactly matches one of the suggestions counts as
            // picking it, so the hidden key is filled without a click.
            const typed = input.value.trim().toLowerCase();
            const exact = items.findIndex(item => typeof item.value === 'string' && item.value.trim().toLowerCase() === typed);
            if (exact !== -1) {
                pick(exact);
                return;
            }
        }
        list.replaceChildren();
        if (items.some(item => item.recent)) {
            const heading = document.createElement('li');
            heading.className = 'ac_heading';
            heading.setAttribute('role', 'presentation');
            heading.textContent = _('Recently used');
            list.append(heading);
        }
        items.forEach((item, index) => {
            const option = document.createElement('li');
            option.id = `${list.id}-${index}`;
            option.dataset.option = index;
            option.setAttribute('role', 'option');
            option.setAttribute('aria-selected', 'false');
            // Labels come from the escaped renderers in autocomplete-items.js.
            option.innerHTML = item.label;
            list.append(option);
        });
        document.body.append(list);
        if (isTextInput) input.setAttribute('aria-expanded', 'true');
        input.setAttribute('aria-controls', list.id);
        positionList();
        window.addEventListener('scroll', positionList, true);
        window.addEventListener('resize', positionList);
    }

    function search(delay) {
        cancel();
        timeout = setTimeout(async () => {
            const current = new AbortController();
            request = current;
            try {
                const results = await query(input.value, current.signal);
                if (current === request) show(results);
            } catch {
                // This lookup is optional. The field stays editable when it fails.
            } finally {
                if (current === request) request = undefined;
            }
        }, delay);
    }

    function pick(index) {
        const item = items[index];
        if (!item) return;
        cancel();
        select(item);
        const { key, value } = item;
        input.dispatchEvent(new CustomEvent('ol-autocomplete-select', { bubbles: true, composed: true, detail: { key, value, isNew: key === '__new__' } }));
    }

    function setActive(index) {
        if (active === index) return;
        const previous = document.getElementById(`${list.id}-${active}`);
        previous?.classList.remove('ac_over');
        previous?.setAttribute('aria-selected', 'false');
        active = index;
        const option = document.getElementById(`${list.id}-${active}`);
        option.classList.add('ac_over');
        option.setAttribute('aria-selected', 'true');
        input.setAttribute('aria-activedescendant', option.id);
        return option;
    }

    list.addEventListener('pointermove', event => {
        const option = event.target.closest('[data-option]');
        if (option) setActive(Number(option.dataset.option));
    });
    list.addEventListener('mousedown', event => event.preventDefault());
    list.addEventListener('click', event => {
        const option = event.target.closest('[data-option]');
        if (option) pick(Number(option.dataset.option));
    });

    input.addEventListener('input', event => {
        if (!event.isComposing) search(300);
    });
    input.addEventListener('compositionstart', cancel);
    input.addEventListener('compositionend', () => search(300));
    input.addEventListener('focus', () => {
        if (searchOnFocus && !input.value.trim()) search(0);
    });
    input.addEventListener('blur', cancel);
    input.addEventListener('keydown', event => {
        if (event.isComposing || event.keyCode === 229) return;
        if (event.key === 'Escape') {
            if (items.length) {
                event.preventDefault();
                event.stopPropagation();
            }
            cancel();
        } else if (items.length && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
            event.preventDefault();
            const index = event.key === 'ArrowDown' ? (active + 1) % items.length : active <= 0 ? items.length - 1 : active - 1;
            setActive(index)?.scrollIntoView?.({ block: 'nearest' });
        } else if (searchOnArrowDown && event.key === 'ArrowDown' && input.value.trim().length >= 2) {
            event.preventDefault();
            if (!request && !event.repeat) search(0);
        } else if (active >= 0 && (event.key === 'Enter' || event.key === 'Tab')) {
            if (event.key === 'Enter') event.preventDefault();
            pick(active);
        }
    });

    return cancel;
}
