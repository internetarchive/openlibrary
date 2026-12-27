import { fmt, ngettext } from './i18n.js';

/**
 * @typedef {Object} SeriesRow
 * @property {boolean} hasBook - whether a book has been chosen for this row
 * @property {string} position - the row's current position value
 */

/**
 * Numbers the rows that have a book 1, 2, 3… in the given order. Rows without a
 * book keep their value and don't take up a number.
 * @param {SeriesRow[]} rows
 * @returns {{positions: string[], overwritten: number}} the new position for each
 *   row, and how many non-empty positions would change
 */
export function enumeratePositions(rows) {
    let next = 1;
    let overwritten = 0;
    const positions = rows.map(({ hasBook, position }) => {
        if (!hasBook) return position;
        const value = String(next++);
        if (position.trim() && position.trim() !== value) overwritten++;
        return value;
    });
    return { positions, overwritten };
}

/**
 * Wires a button that fills a series form's position inputs with 1, 2, 3… in the
 * order the books are shown, asking first if that would replace any positions.
 * @param {HTMLElement} button - inside the series `#list-edit` form
 */
export function initSeriesEnumerate(button) {
    const form = button.closest('form');
    button.addEventListener('click', () => {
        const items = [...form.querySelectorAll('.list-edit__items .mia__input')];
        const inputs = items.map(item => item.querySelector('input[name$="--position"]'));
        const rows = items.map((item, i) => ({
            hasBook: Boolean(item.querySelector('.ac-input__value')?.value.trim()),
            position: inputs[i]?.value ?? ''
        }));
        const { positions, overwritten } = enumeratePositions(rows);
        if (
            overwritten &&
            !window.confirm(
                fmt(
                    ngettext(
                        'This will replace %(count)s existing position. Continue?',
                        'This will replace %(count)s existing positions. Continue?',
                        overwritten
                    ),
                    { count: overwritten }
                )
            )
        ) {
            return;
        }
        inputs.forEach((input, i) => {
            if (input) input.value = positions[i];
        });
    });
}
