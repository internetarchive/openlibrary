import { LitElement, html, css, nothing } from 'lit';
import { ifDefined } from 'lit/directives/if-defined.js';
import { repeat } from 'lit/directives/repeat.js';
import { FormAssociatedMixin } from './utils/form-associated-mixin.js';
import { FILTER_THRESHOLD } from './utils/filter-threshold.js';
import './OlIcon.js';
import './OlPopover.js';
import { menuRow } from './control-styles.js';
import { _ } from '../../plugins/openlibrary/js/i18n.js';

let _idCounter = 0;

/**
 * A trigger button paired with a popover containing a single-select list of
 * rich options. Each option can show a label, a description, and a count
 * (e.g. "Readable Books Only — Primary older digitized, preserved, physical
 * books — ~4.6M"). Used for filters with a small fixed set of mutually
 * exclusive choices.
 *
 * Composes `<ol-popover>` for animation, focus trap, mobile tray, and
 * Escape/outside-click dismissal. Use `<ol-select-popover>` instead when
 * the user can pick multiple values. A long list (past `searchThreshold`)
 * grows a filter input, so it also works as a searchable single-select field.
 *
 * Keyboard follows the WAI-ARIA radiogroup pattern: Arrow/Home/End move focus
 * between options and select the focused one (selection follows focus, staying
 * open); Enter/Space/click commit the choice and close. Native same-name radios
 * provide the roving tab stop, so Tab treats the group as one stop. Once the
 * filter shows, arrows only move focus: stepping through hundreds of options
 * shouldn't change the value at every step.
 *
 * @element ol-options-popover
 *
 * @prop {Array} items - List of `{ value, label, description?, count?,
 *     nested?, disabled? }` objects. Settable as JSON attribute or property. `nested: true`
 *     indents the option to show it's a subset of the option above it. `disabled: true`
 *     shows the option greyed out and unselectable; arrow keys skip it.
 * @prop {String} selected - Currently selected `value`, or empty string for
 *     no selection. Reflects to attribute.
 * @prop {String} name - Form field name. When set, the selected value submits
 *     with the enclosing `<form>` (see FormAssociatedMixin).
 * @prop {String} label - Default trigger button text (e.g. "Availability").
 * @prop {String} heading - Heading shown above the options list (default:
 *     uppercased `label`).
 * @prop {Number} searchThreshold - Show the filter input when `items.length`
 *     exceeds this value. Default `FILTER_THRESHOLD`. Attribute:
 *     `search-threshold`.
 * @prop {String} placeholder - Filter input placeholder.
 * @prop {String} noMatchesLabel - Empty-state text when the filter has no
 *     matches (default "No matches"). Attribute: `no-matches-label`.
 * @prop {Boolean} showSelection - The default trigger shows the selected
 *     option's label, falling back to `label` when nothing is picked. For use
 *     as a form field; filters leave it off and show the choice elsewhere.
 *     Attribute: `show-selection`.
 *
 * @attr aria-label - Accessible name for the popover dialog. Falls back to
 *     `label` if unset.
 *
 * @fires ol-options-popover-change - Fires when the selection changes.
 *     detail: { selected: String }
 *
 * @slot trigger - Optional custom trigger element. When omitted, an
 *     `<ol-button>` showing `label` is injected (see _createDefaultTrigger);
 *     its disclosure chevron comes from ol-button automatically.
 *
 * @example
 * <ol-options-popover
 *     label="Availability"
 *     items='[
 *       {"value":"all","label":"Full Card Catalog","description":"Info on every book","count":"~50M"},
 *       {"value":"readable","label":"Readable Books Only","description":"Older digitized, preserved","count":"~4.6M"}
 *     ]'
 * ></ol-options-popover>
 */
// NOT a FocusableHostMixin host: the focusable is the light-DOM trigger, not an
// element in this shadow root. See the mixin's "NOT for" note.
export class OlOptionsPopover extends FormAssociatedMixin(LitElement) {
    static properties = {
        items: { type: Array },
        selected: { type: String, reflect: true },
        label: { type: String },
        heading: { type: String },
        searchThreshold: { type: Number, attribute: 'search-threshold' },
        placeholder: { type: String },
        noMatchesLabel: { type: String, attribute: 'no-matches-label' },
        showSelection: { type: Boolean, attribute: 'show-selection' },
        _query: { state: true }
    };

    static styles = [
        menuRow,
        css`
            :host {
                display: inline-block;
                font-family: var(--font-family-body);

                /* Declared here rather than on .panel: the panel is slotted into
               <ol-popover>, whose tray clears these, and an override only
               reaches it by inheriting past the tray. */
                --ol-popover-content-max-width: 400px;
                --ol-popover-content-max-height: min(70vh, 480px);
            }

            /* The default trigger is a light-DOM <ol-button> (see
           _createDefaultTrigger), which paints itself — there are no trigger
           styles here. That keeps this trigger on the shared control-height
           tokens and gives it ol-button's automatic disclosure chevron, so it
           lines up with <ol-select-popover> beside it. */

            /* ── Panel layout ────────────────────────────────────────── */

            .panel {
                display: flex;
                flex-direction: column;
                min-width: 280px;
                max-width: var(--ol-popover-content-max-width);
                max-height: var(--ol-popover-content-max-height);
            }

            .list-area {
                display: flex;
                flex-direction: column;
                flex: 1;
                min-height: 0;
            }

            .group {
                list-style: none;
                margin: 0;
                padding: var(--menu-row-inset) 0;
                overflow-y: auto;
            }

            /* ── Filter input (mirrors OlSelectPopover) ──────────────── */

            .filter {
                position: relative;
                padding: var(--spacing-inset-sm);
                border-bottom: var(--border-divider);
            }

            .filter-input {
                box-sizing: border-box;
                width: 100%;
                padding: var(--spacing-inset-sm) var(--spacing-inset-sm) var(--spacing-inset-sm) 32px;
                background: var(--white);
                border: 1px solid var(--color-border-subtle);
                border-radius: var(--border-radius-input);
                font: inherit;
                font-size: var(--font-size-body-medium);
                color: inherit;
            }

            .filter-input::placeholder {
                color: var(--color-text-muted);
            }

            .filter-input:focus {
                outline: none;
                border-color: var(--color-border-focused);
                box-shadow: 0 0 0 1px var(--color-border-focused);
            }

            /* iOS zooms in on focus when the input font is < 16px. */
            @media (max-width: 767px) {
                .filter-input {
                    font-size: var(--font-size-body-large);
                }
            }

            .filter-icon {
                position: absolute;
                top: 50%;
                left: calc(var(--spacing-inset-sm) + 10px);
                width: 14px;
                height: 14px;
                color: var(--color-text-muted);
                pointer-events: none;
                transform: translateY(-50%);
            }

            .empty-state {
                padding: var(--spacing-inset-sm) var(--spacing-inset-md);
                color: var(--color-text-muted);
                font-size: var(--font-size-body-medium);
            }

            .group-heading {
                margin: 0;
                padding: var(--spacing-inset-sm) var(--spacing-inset-md) var(--spacing-inset-xs);
                color: var(--color-text-muted);
                font-size: var(--font-size-overline);
                font-weight: var(--font-weight-overline);
                letter-spacing: var(--letter-spacing-overline);
                text-transform: var(--text-transform-overline);
            }

            /* ── Items ───────────────────────────────────────────────── */

            .item {
                font-size: var(--font-size-label-large);
            }

            /* Geometry and hover are the shared .menu-row (control-styles.js). */
            .item-row {
                gap: var(--spacing-inline-md);
                user-select: none;
            }

            /* A description makes the row multi-line, so the radio rides the label
           rather than the whole box. */
            .item-row:has(.item-description) {
                align-items: flex-start;
            }

            /* Nudged onto the label's optical centre, which centring can't do
           once the row is top-aligned. */
            .item-row:has(.item-description) .item-radio {
                margin-top: 2px;
            }

            /* Nested options are a subset of the option above them; indent the
           whole row so the hierarchy reads at a glance. Less the row's own
           inset, so the indent is measured from the panel. */
            .item--nested .item-row {
                padding-left: calc(var(--spacing-inset-xl) - var(--menu-row-inset));
            }

            .item-row:focus-within {
                outline: none;
                background: var(--color-hover-overlay);
            }

            /* The selected row's look is the shared .menu-row rule (tint + link
           text, keyed on the checked radio). Keyboard focus on it deepens the
           tint like hover does, rather than greying it. */
            .item-row:has(> :checked):focus-within {
                background: var(--color-control-selected-bg-hover);
            }

            /* Shown so patrons know the option exists, but can't be picked here. */
            .item--disabled .item-row {
                color: var(--color-text-muted);
                cursor: not-allowed;
            }

            .item--disabled .item-row:hover {
                background: none;
            }

            /* Drawn rather than native, to match .ol-choice__input in
           choice-list.css: an input's edge at rest, the primary fill and a
           white dot when picked. */
            .item-radio {
                appearance: none;
                flex-shrink: 0;
                box-sizing: border-box;
                width: 16px;
                height: 16px;
                margin: 0;
                border: var(--border-width-control) solid var(--color-input-border);
                border-radius: var(--border-radius-circle);
                background: var(--color-surface);
                cursor: pointer;
            }

            .item-radio:checked {
                border-color: var(--color-primary);
                background: radial-gradient(circle, var(--color-on-primary) 3px, var(--color-primary) 3.5px);
            }

            /* The system draws its own radio where author colours are dropped. */
            @media (forced-colors: active) {
                .item-radio {
                    appearance: auto;
                }
            }

            .item-radio:focus-visible {
                outline: var(--focus-width) solid var(--color-focus-ring);
                outline-offset: 2px;
                border-radius: 50%;
            }

            .item-content {
                flex: 1;
                min-width: 0;
            }

            /* The label takes the row's control weight; the description and
           count describe the option, not the answer, so they stay regular. */
            .item-label {
                display: block;
            }

            .item-description {
                display: block;
                margin-top: 2px;
                color: var(--color-text-muted);
                font-size: var(--font-size-body-small);
                font-weight: var(--font-weight-regular);
                line-height: 1.35;
            }

            .item-count {
                flex-shrink: 0;
                margin-left: var(--spacing-inline-md);
                color: var(--color-text-muted);
                font-weight: var(--font-weight-regular);
                font-size: var(--font-size-body-small);
                font-variant-numeric: tabular-nums;
            }
        `
    ];

    constructor() {
        super();
        this.items = [];
        this.selected = '';
        this.label = '';
        this.heading = '';
        this.searchThreshold = FILTER_THRESHOLD;
        this.placeholder = _('Filter…');
        this.noMatchesLabel = _('No matches');
        this.showSelection = false;
        this._query = '';
        this._panelId = `ol-options-popover-${++_idCounter}`;
        this._radioName = `ol-options-popover-radio-${_idCounter}`;
        this._isOpen = false;
        this._pendingFocusFirst = false;
    }

    connectedCallback() {
        super.connectedCallback();
        const hasConsumerTrigger = Array.from(this.children).some(el => el !== this._defaultTrigger && el.getAttribute?.('slot') === 'trigger');
        if (!hasConsumerTrigger && !this._defaultTrigger) {
            this._createDefaultTrigger();
        }
        // Capture the authored default selection for <form>.reset().
        if (this._defaultSelected === undefined) this._defaultSelected = this.selected;
    }

    firstUpdated() {
        this._syncFormValue();
    }

    updated(changedProperties) {
        super.updated?.(changedProperties);
        // The default trigger lives in light DOM, outside Lit's template, so it
        // has to be refreshed by hand when anything it displays changes.
        if (['label', 'selected', 'items', 'showSelection'].some(p => changedProperties.has(p))) {
            this._updateDefaultTriggerLabel();
        }
        // Keep the form value in step with a programmatic `selected` change
        // (a documented, reflected property). The roving-selection path syncs
        // synchronously in _selectValue; a bare `el.selected = 'x'` only goes
        // through here, so without this the enclosing <form> would submit the
        // stale value. Mirrors OlToggle / OlSegmentedControl.
        if (changedProperties.has('selected')) {
            this._syncFormValue();
        }
    }

    /**
     * @override
     * @returns {string|null} The selected value, or nothing when unselected.
     */
    get formAssociatedValue() {
        return this.selected || null;
    }

    /**
     * @override
     * @returns {void}
     */
    formAssociatedReset() {
        this.selected = this._defaultSelected;
    }

    render() {
        return html`
            <ol-popover
                aria-label="${ifDefined(this.getAttribute('aria-label') || this.label || undefined)}"
                @ol-popover-open=${this._onPopoverOpen}
                @ol-popover-close=${this._onPopoverClose}
            >
                <slot name="trigger" slot="trigger" @keydown=${this._onTriggerKeydown}></slot>
                ${this._renderPanel()}
            </ol-popover>
        `;
    }

    /**
     * Focus the trigger, as `focus()` on a native `<select>` would. The trigger
     * is a light-DOM child, so the host has nothing of its own to focus.
     *
     * @override
     * @param {FocusOptions} [options]
     * @returns {void}
     */
    focus(options) {
        const trigger = this.querySelector(':scope > [slot="trigger"]');
        if (trigger) trigger.focus(options);
        else super.focus(options);
    }

    /**
     * Build the default trigger as a real light-DOM child, structurally
     * identical to a consumer-supplied trigger. Mirrors
     * <ol-select-popover>._createDefaultTrigger.
     *
     * @returns {void}
     */
    _createDefaultTrigger() {
        const btn = document.createElement('ol-button');
        btn.setAttribute('slot', 'trigger');
        // ol-button moves this span into its own label wrapper on upgrade, but
        // the node identity survives, so label updates can mutate it in place.
        const text = document.createElement('span');
        // ol-button is nowrap with no max-width, so clamp long labels here.
        // Inline so it applies inside other components' shadow roots too.
        text.style.cssText = 'display:block;max-width:18ch;overflow:hidden;text-overflow:ellipsis';
        btn.appendChild(text);
        this._defaultTrigger = btn;
        this._defaultTriggerText = text;
        this._updateDefaultTriggerLabel();
        this.appendChild(btn);
    }

    /**
     * Label the trigger with the filter category (e.g. "Availability"). The
     * selection is surfaced by the consumer (e.g. a chip row), so the trigger
     * takes no `selected` tint; `show-selection` labels it with the choice
     * instead, and the `trigger` slot replaces it outright.
     *
     * @returns {void}
     */
    _updateDefaultTriggerLabel() {
        const btn = this._defaultTrigger;
        if (!btn || !this._defaultTriggerText) return;
        const selectedItem = (this.items || []).find(it => it.value === this.selected);
        this._defaultTriggerText.textContent = (this.showSelection && selectedItem?.label) || this.label;
        // A form field has room for its value; a filter button clamps.
        this._defaultTriggerText.style.maxWidth = this.showSelection ? 'none' : '18ch';
        // Visible text may name only the category, so name the choice for AT.
        if (selectedItem) {
            btn.setAttribute('aria-label', `${this.label}, ${selectedItem.label}`);
        } else {
            btn.removeAttribute('aria-label');
        }
    }

    _renderPanel() {
        const items = this._visibleItems;
        const heading = this.heading || (this.label || '').toUpperCase();
        const showSearch = this._showSearch;
        const rows =
            items.length === 0 && this._query.trim()
                ? html`<li class="empty-state">${this.noMatchesLabel}</li>`
                : repeat(
                      items,
                      it => it.value,
                      it => this._renderItem(it)
                  );

        // FIX (WCAG 1.3.1): role="radiogroup" must NOT be on the <ul> because
        // that strips list semantics and makes <li> children invalid in the
        // accessibility tree. Separate the roles: a <div> owns radiogroup +
        // keyboard handler, the <ul> stays a pure list.
        return html`
            <div class="panel">
                ${
                    showSearch
                        ? html`
                              <div class="filter">
                                  <ol-icon class="filter-icon" name="search"></ol-icon>
                                  <input
                                      type="search"
                                      class="filter-input"
                                      aria-label=${this.placeholder}
                                      aria-controls=${this._panelId}
                                      placeholder=${this.placeholder}
                                      .value=${this._query}
                                      @input=${this._onQueryInput}
                                      @keydown=${this._onFilterKeydown}
                                  />
                              </div>
                          `
                        : nothing
                }
                <div class="list-area" role="radiogroup" aria-label=${this.label} @keydown=${this._onListKeydown}>
                    ${heading ? html`<div class="group-heading" aria-hidden="true">${heading}</div>` : nothing}
                    <ul class="group" id=${this._panelId}>
                        ${rows}
                    </ul>
                </div>
            </div>
        `;
    }

    _renderItem(item) {
        const isSelected = item.value === this.selected;
        // FIX (WCAG 1.3.1): no leading whitespace/newline before <li> — Lit
        // template literal whitespace creates real text nodes that accesslint
        // flags as direct text content inside <ul>.
        return html`<li class="item ${item.nested ? 'item--nested' : ''} ${item.disabled ? 'item--disabled' : ''}">
            <label class="item-row menu-row">
                <input
                    type="radio"
                    class="item-radio"
                    name=${this._radioName}
                    .checked=${isSelected}
                    .value=${item.value}
                    ?disabled=${item.disabled}
                    @change=${this._onItemChange}
                />
                <span class="item-content">
                    <span class="item-label">${item.label}</span>
                    ${item.description ? html`<span class="item-description">${item.description}</span>` : nothing}
                </span>
                ${item.count ? html`<span class="item-count">${item.count}</span>` : nothing}
            </label>
        </li>`;
    }

    // ── State helpers ────────────────────────────────────────────

    get _showSearch() {
        return (this.items?.length ?? 0) > this.searchThreshold;
    }

    get _visibleItems() {
        const items = this.items || [];
        const query = this._query.trim().toLowerCase();
        if (!query) return items;
        return items.filter(it => (it.label || '').toLowerCase().includes(query));
    }

    // ── Event handlers ───────────────────────────────────────────

    _onTriggerKeydown(e) {
        if (e.key === 'ArrowDown' && !this._isOpen) {
            e.preventDefault();
            const popover = this.shadowRoot?.querySelector('ol-popover');
            if (!popover) return;
            this._pendingFocusFirst = true;
            popover.open = true;
        }
    }

    async _onPopoverOpen() {
        this._isOpen = true;
        this.setAttribute('data-open', '');
        this._query = '';
        await this.updateComplete;
        // In a long list the current choice may be far below the fold.
        this._radio(this.selected)?.scrollIntoView?.({ block: 'nearest' });

        if (this._pendingFocusFirst) {
            this._pendingFocusFirst = false;
            this._focusSelectedOrFirst();
        } else if (this._showSearch && !window.matchMedia('(max-width: 767px)').matches) {
            // Desktop: focus the filter so typing starts filtering. Skipped on
            // mobile (ol-popover's tray breakpoint) so the keyboard doesn't
            // cover the list.
            this.shadowRoot.querySelector('.filter-input')?.focus();
        }
    }

    _onQueryInput(e) {
        this._query = e.target.value;
    }

    /**
     * ArrowDown moves into the list; Enter commits when the query names one
     * option: the only match left, or an exact label match.
     */
    _onFilterKeydown(e) {
        if (e.key === 'ArrowDown') {
            e.preventDefault();
            this.shadowRoot.querySelector('.item-radio:not(:disabled)')?.focus();
        } else if (e.key === 'Enter') {
            e.preventDefault();
            const items = this._visibleItems;
            const query = this._query.trim().toLowerCase();
            const pick = items.length === 1 ? items[0] : items.find(it => (it.label || '').toLowerCase() === query);
            if (query && pick && !pick.disabled) this._commitSelection(pick.value);
        }
    }

    _radio(value) {
        return Array.from(this.shadowRoot?.querySelectorAll('.item-radio') || []).find(r => r.value === value);
    }

    _onPopoverClose() {
        this._isOpen = false;
        this._query = '';
        this._pendingFocusFirst = false;
        this.removeAttribute('data-open');
    }

    _onItemChange(e) {
        // Native change fires from a pointer click (or a tap on the row label).
        // Treat it as an explicit commit: select and close.
        this._commitSelection(e.target.value);
    }

    /**
     * Selection follows focus (WAI-ARIA radiogroup pattern): update the
     * selected value and notify consumers, but keep the popover open so the
     * user can keep arrowing through options. Returns true when the value
     * actually changed.
     */
    _selectValue(value) {
        if (value === this.selected) return false;
        this.selected = value;
        this._syncFormValue();
        this.dispatchEvent(
            new CustomEvent('ol-options-popover-change', {
                bubbles: true,
                composed: true,
                detail: { selected: value }
            })
        );
        return true;
    }

    /**
     * Commit a choice: select it (if not already) and close. Mirrors native
     * <select> / dropdown-filter conventions where activating an option both
     * picks it and dismisses the menu. <ol-popover> restores focus to the
     * trigger.
     */
    _commitSelection(value) {
        this._selectValue(value);
        const popover = this.shadowRoot?.querySelector('ol-popover');
        if (popover) popover.open = false;
    }

    _onListKeydown(e) {
        const radios = Array.from(this.shadowRoot.querySelectorAll('.item-radio:not(:disabled)'));
        if (radios.length === 0) return;

        const active = this.shadowRoot.activeElement;

        // Enter / Space on the focused radio commits the choice and closes.
        // (Space on an already-checked radio fires no native change, so we
        // handle it here rather than relying on `_onItemChange`.)
        if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar') {
            if (active && active.classList.contains('item-radio')) {
                e.preventDefault();
                this._commitSelection(active.value);
            }
            return;
        }

        if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp' && e.key !== 'Home' && e.key !== 'End') {
            return;
        }
        const idx = radios.indexOf(active);

        const filter = this.shadowRoot.querySelector('.filter-input');
        let next;
        if (e.key === 'ArrowDown') {
            next = idx === -1 ? 0 : (idx + 1) % radios.length;
        } else if (e.key === 'ArrowUp') {
            // With a filter, the top of the list leads back up to it.
            if (filter && idx === 0) {
                e.preventDefault();
                filter.focus();
                return;
            }
            next = idx === -1 ? radios.length - 1 : (idx - 1 + radios.length) % radios.length;
        } else if (e.key === 'Home') {
            next = 0;
        } else if (e.key === 'End') {
            next = radios.length - 1;
        }
        e.preventDefault();
        // Roving selection: move focus to the next radio AND check it, staying
        // open. The keyed `repeat` reuses the radio nodes across re-render, so
        // focus is preserved when `_selectValue` flips `.checked`.
        radios[next].focus();
        if (!filter) this._selectValue(radios[next].value);
    }

    _focusSelectedOrFirst() {
        const radio = this._radio(this.selected) || this.shadowRoot.querySelector('.item-radio:not(:disabled)');
        radio?.focus();
    }
}

if (!customElements.get('ol-options-popover')) {
    customElements.define('ol-options-popover', OlOptionsPopover);
}
