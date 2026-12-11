const WHOLE_NUMBER = /^\d+$/;

/**
 * The position to give a book just added to a series: one past the highest whole-number
 * position, or 1 for the first book. Blank when the series is numbered some other way.
 * @param {string[]} positions - the positions of the series' other books
 * @returns {string}
 */
export function nextPosition(positions) {
    const filled = positions.map(position => position.trim()).filter(Boolean);
    const whole = filled.filter(position => WHOLE_NUMBER.test(position)).map(Number);
    if (whole.length) return String(Math.max(...whole) + 1);
    return filled.length ? '' : '1';
}

/**
 * Numbers the books 1, 2, 3… in the order shown, but only when their positions are
 * already exactly 1 to n; any other numbering was written by hand and is left alone.
 * @param {string[]} positions - each book's position, in the order shown
 * @returns {string[] | null} the new positions, or null to leave them as they are
 */
export function renumberedPositions(positions) {
    const trimmed = positions.map(position => position.trim());
    if (!trimmed.every(position => WHOLE_NUMBER.test(position))) return null;
    const sorted = trimmed.map(Number).sort((a, b) => a - b);
    if (!sorted.every((position, index) => position === index + 1)) return null;
    return trimmed.map((_position, index) => String(index + 1));
}

/**
 * Keeps a series form's positions in step with its books: an added book takes the next
 * number, and reordering books numbered 1 to n renumbers them to match.
 * @param {HTMLElement} items - the form's list of book rows
 * @param {{isNew?: boolean}} [options] - isNew: the form creates a series, so books it
 *   opens with (from the search page's bulk select) are numbered in the order given
 */
export function initSeriesPositions(items, { isNew = false } = {}) {
    /** @param {Element} row */
    const positionInput = row => /** @type {HTMLInputElement} */ (row.querySelector('input[name$="--position"]'));
    const bookRows = () =>
        [...items.querySelectorAll('.mia__input')].filter(
            row => /** @type {HTMLInputElement | null} */ (row.querySelector('.ac-input__value'))?.value && positionInput(row)
        );

    if (isNew) {
        const inputs = bookRows().map(positionInput);
        if (inputs.every(input => !input.value.trim())) {
            inputs.forEach((input, index) => {
                input.value = String(index + 1);
            });
        }
    }

    items.addEventListener('ol-autocomplete-select', event => {
        const row = /** @type {Element} */ (event.target).closest('.mia__input');
        const input = row && positionInput(row);
        if (!input || input.value.trim()) return;
        input.value = nextPosition(
            bookRows()
                .filter(other => other !== row)
                .map(other => positionInput(other).value)
        );
    });

    items.addEventListener('mia-reorder', () => {
        const rows = bookRows();
        renumberedPositions(rows.map(row => positionInput(row).value))?.forEach((position, index) => {
            positionInput(rows[index]).value = position;
        });
    });
}
