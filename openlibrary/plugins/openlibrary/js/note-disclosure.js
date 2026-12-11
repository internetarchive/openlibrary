/**
 * Opening "Add a comment about your edit" is a request to type one, so put the cursor in it.
 * Keyed to the summary's click, not `toggle`, which also fires for a box rendered open.
 * @param {HTMLDetailsElement} details - a `details[data-note-disclosure]` holding the comment's textarea
 * @returns {void}
 */
export function focusNoteOnOpen(details) {
    if (details.open) return;
    details.addEventListener('toggle', () => details.open && details.querySelector('textarea')?.focus(), { once: true });
}
