/**
 * Filling in an empty field from the book page.
 *
 * An empty field's slot holds an "Add" button (`[data-book-fill]`). It opens a
 * modeless drawer beside the record and loads that field's form into it from
 * `/tasks/fill/OL…M/<field>`; the form posts back to the same address, and the
 * answer saves as a normal edit. The slot then shows the new value, so the page
 * matches the record without a reload, and the drawer moves on to the edition's
 * next open field under a receipt for the last one. A slot this module can't
 * reach, inside a component's shadow root, follows `ol-book-fill-change` instead. Each panel carries the run's
 * `trail` (`field.outcome,…`), which the next request sends back.
 */
import { focusNoteOnOpen } from './note-disclosure.js';
import { trackEvent } from './ol.analytics.js';

/** Matches the drawer's sheet breakpoint: no focus into a text field there, or the keyboard covers the sheet. */
const PHONE = '(max-width: 767px)';

/**
 * Put focus on the answer once a form is in the drawer, so a keyboard user can type straight away.
 * On a phone it goes to the question instead, keeping focus in the drawer without raising the keyboard.
 * @param {HTMLElement} body - the drawer's content
 * @returns {void}
 */
function focusAnswer(body) {
    const answer = body.querySelector('[data-book-fill-answer]');
    if (!answer || window.matchMedia(PHONE).matches) {
        body.querySelector('#book-fill-question')?.focus({ preventScroll: true });
        return;
    }
    // A Lit control (the language picker) renders its focusable after the markup lands; a frame later it's there.
    if (answer.localName.includes('-')) requestAnimationFrame(() => answer.focus({ preventScroll: true }));
    else answer.focus({ preventScroll: true });
}

/**
 * Wire the "Other editions say" chips to the answer: picking one fills it in, and picking it again clears it.
 * @param {HTMLElement} body - the drawer's content
 * @returns {void}
 */
function initSuggestions(body) {
    const group = body.querySelector('[data-book-fill-suggest]');
    const answer = body.querySelector('[data-book-fill-answer]');
    if (!group || !answer) return;
    const isPicker = answer.tagName === 'OL-OPTIONS-POPOVER';
    const read = () => (isPicker ? answer.selected : answer.value.trim());
    const chips = [...group.querySelectorAll('ol-chip')];
    const sync = () =>
        chips.forEach(chip => {
            chip.selected = chip.dataset.value === read();
        });
    group.addEventListener('ol-chip-select', event => {
        const value = event.detail.selected ? event.target.closest('ol-chip').dataset.value : '';
        if (isPicker) answer.selected = value;
        else answer.value = value;
        sync();
        if (value) trackEvent('BookFill', 'PickSuggestion', body.querySelector('[data-book-fill-panel]').dataset.field);
    });
    answer.addEventListener(isPicker ? 'ol-options-popover-change' : 'input', sync);
    sync();
}

/** Each settled slot as it was, so an Undo can put its "Add" back. */
const settled = new Map();

/**
 * Tell components on the page what happened to a field.
 * @param {string} field
 * @param {string} outcome - the receipt's outcome ("saved", "notfound", …) or "undone"
 * @param {string} [value] - the saved value, as shown to a reader
 * @returns {void}
 */
function announce(field, outcome, value = '') {
    document.dispatchEvent(new CustomEvent('ol-book-fill-change', { detail: { field, outcome, value } }));
}

/**
 * Show a dealt-with field on the page: its new value in the slot, or the slot gone when the reader couldn't find one.
 * @param {HTMLElement} done - the drawer's `[data-book-fill-done]` receipt
 * @returns {void}
 */
function settleSlot(done) {
    announce(done.dataset.field, done.dataset.bookFillDone, done.dataset.value);
    const slot = document.querySelector(`[data-book-fill-slot="${done.dataset.field}"]`);
    if (!slot) return;
    if (done.dataset.bookFillDone !== 'saved') {
        slot.remove();
        return;
    }
    const before = slot.cloneNode(true);
    settled.set(done.dataset.field, { before, after: slot });
    const value = document.createElement('span');
    value.textContent = done.dataset.value;
    slot.querySelector('ol-button').replaceWith(value);
    slot.classList.remove('edition-omniline-item--empty');
    slot.removeAttribute('data-book-fill-slot');
}

/**
 * Put back a slot's "Add" after its save was undone.
 * @param {string} field
 * @returns {void}
 */
function unsettleSlot(field) {
    announce(field, 'undone');
    const slot = settled.get(field);
    if (!slot) return;
    slot.after.replaceWith(slot.before);
    settled.delete(field);
}

/**
 * @param {HTMLElement} drawer - the page's `ol-drawer[data-book-fill-drawer]`
 * @returns {void}
 */
function initDrawer(drawer) {
    const body = drawer.querySelector('[data-book-fill-body]');
    const loading = drawer.querySelector('template[data-book-fill-loading]');
    // Not in the top layer, so it sits on <body>, clear of any transformed ancestor.
    document.body.appendChild(drawer);
    /** Bumped per request, so a slow response can't overwrite the field opened after it. */
    let request = 0;
    /** What this run of the drawer has done, as the last panel reported it; a closed drawer starts a new run. */
    let trail = '';

    const showMessage = text => {
        const message = document.createElement('p');
        message.className = 'ol-message ol-message--error';
        message.setAttribute('role', 'alert');
        message.textContent = text;
        const form = body.querySelector('[data-book-fill-form]');
        form?.querySelector('.ol-message')?.remove();
        if (form) form.prepend(message);
        else body.replaceChildren(message);
    };

    /**
     * Put a response's panel in the drawer. Returns false when there was none to show.
     * @param {Response} response
     * @param {number} mine - the request this response answers
     */
    const show = async (response, mine) => {
        if (response.status === 401) {
            showMessage(drawer.dataset.msgLogin);
            return false;
        }
        // 422 is the form again, with what was wrong.
        if (!response.ok && response.status !== 422) throw new Error(`Book fill: ${response.status}`);
        const html = await response.text();
        if (mine !== request) return false;
        // Server-rendered and escaped by Jinja; the same origin's own markup.
        body.innerHTML = html;
        const panel = body.querySelector('[data-book-fill-panel]');
        trail = panel?.dataset.trail ?? trail;
        const done = body.querySelector('[data-book-fill-done]');
        if (done) settleSlot(done);
        if (panel?.dataset.bookFillUndone) unsettleSlot(panel.dataset.bookFillUndone);
        initSuggestions(body);
        return true;
    };

    const open = async field => {
        const mine = ++request;
        body.replaceChildren(loading.content.cloneNode(true));
        drawer.setAttribute('aria-busy', 'true');
        drawer.open = true;
        try {
            const query = trail ? `?${new URLSearchParams({ trail })}` : '';
            const response = await fetch(`${drawer.dataset.url}/${field}${query}`, { headers: { Accept: 'text/html' } });
            if (await show(response, mine)) focusAnswer(body);
        } catch {
            if (mine === request) showMessage(drawer.dataset.msgError);
        } finally {
            if (mine === request) drawer.removeAttribute('aria-busy');
        }
    };

    /**
     * Take back the answer on the receipt and ask for that field again.
     * @param {HTMLElement} receipt - the `[data-book-fill-done]` receipt holding Undo
     */
    const undo = async receipt => {
        const mine = ++request;
        const data = new URLSearchParams({ value: receipt.dataset.value, trail });
        try {
            const response = await fetch(`${drawer.dataset.url}/${receipt.dataset.field}/undo`, {
                method: 'POST',
                body: data,
                headers: { Accept: 'text/html' }
            });
            if (response.status === 409) {
                if (mine !== request) return;
                const message = document.createElement('p');
                message.className = 'ol-message ol-message--error';
                message.setAttribute('role', 'alert');
                message.textContent = drawer.dataset.msgUndo;
                receipt.querySelector('[data-book-fill-undo]')?.remove();
                receipt.after(message);
                return;
            }
            if (await show(response, mine)) focusAnswer(body);
        } catch {
            if (mine === request) showMessage(drawer.dataset.msgError);
        }
    };

    document.addEventListener('click', event => {
        // The trigger may be in a component's shadow root, where event.target is only the component.
        const trigger = event.composedPath().find(node => node.matches?.('[data-book-fill]'));
        if (trigger) {
            if (!drawer.open) trail = '';
            const skipped = trigger.dataset.bookFillSkip;
            if (skipped) trail = [trail, `${skipped}.skipped`].filter(Boolean).join(',');
            open(trigger.dataset.bookFill);
        } else if (event.target.closest('[data-book-fill-undo]')) undo(event.target.closest('[data-book-fill-done]'));
        else if (event.target.closest('[data-book-fill-close]')) drawer.open = false;
        else if (event.target.closest('[data-note-disclosure] > summary')) focusNoteOnOpen(event.target.closest('details'));
    });

    body.addEventListener('submit', async event => {
        const form = event.target.closest('[data-book-fill-form]');
        if (!form) return;
        event.preventDefault();
        const mine = ++request;
        const field = form.closest('[data-book-fill-panel]').dataset.field;
        const pressed = event.submitter?.closest('ol-button');
        const buttons = form.querySelectorAll('ol-button[type="submit"]');
        // Read before the buttons disable: a loading ol-button disables the proxy that carries `then`.
        const data = new URLSearchParams(new FormData(form, event.submitter));
        buttons.forEach(button => {
            button.loading = button === pressed;
            button.disabled = button !== pressed;
        });
        try {
            const response = await fetch(form.action, { method: 'POST', body: data, headers: { Accept: 'text/html' } });
            const shown = await show(response, mine);
            const done = body.querySelector('[data-book-fill-done]');
            if (shown && done?.dataset.bookFillDone === 'saved') trackEvent('BookFill', 'Save', field);
            if (!shown) return;
            if (body.querySelector('[data-book-fill-form]')) focusAnswer(body);
            else body.querySelector('.book-fill__actions ol-button')?.focus({ preventScroll: true });
        } catch {
            if (mine === request) showMessage(drawer.dataset.msgError);
        } finally {
            // A replaced form took its buttons with it; these are the ones still on screen after a failure.
            buttons.forEach(button => {
                button.loading = false;
                button.disabled = false;
            });
        }
    });
}

export function init() {
    document.querySelectorAll('ol-drawer[data-book-fill-drawer]').forEach(initDrawer);
}
