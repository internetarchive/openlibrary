export function initHeaderDropdowns() {
    document.querySelectorAll('.header-dropdown > details').forEach(details => {
        const dropdown = details.parentElement;
        const summary = details.querySelector('summary');

        details.addEventListener('keydown', event => {
            if (event.key === 'Escape' && details.open) {
                summary.focus();
                details.open = false;
            }
        });

        details.addEventListener('focusout', event => {
            // A pointer click can blur a link without moving focus to another control.
            if (event.relatedTarget && !details.contains(event.relatedTarget)) {
                details.open = false;
            }
        });

        document.addEventListener('click', event => {
            if (details.open && !dropdown.contains(event.target)) {
                details.open = false;
            }
        });
    });
}
