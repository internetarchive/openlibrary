/**
 * Marks a pressed My Books sidebar row as the selected one, with a spinner in
 * place of its count, until the next page takes over.
 *
 * @param {NodeListOf<HTMLElement>} menus The desktop sidebar and the mobile menu panel.
 */
export function initMyBooksSidebar(menus) {
    menus.forEach(function (menu) {
        menu.addEventListener('click', function (e) {
            const row = e.target.closest('a.sb-row');
            if (!row) return;
            // New-tab / modified / non-left clicks don't navigate this window.
            if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
            clearPending(menus);
            menu.classList.add('is-navigating');
            row.classList.add('is-pending');
        });
    });

    // A back/forward restore reuses this DOM with the spinner still showing.
    window.addEventListener('pageshow', function (e) {
        if (e.persisted) clearPending(menus);
    });
}

/**
 * @param {NodeListOf<HTMLElement>} menus
 */
function clearPending(menus) {
    menus.forEach(function (menu) {
        menu.classList.remove('is-navigating');
        menu.querySelectorAll('.is-pending').forEach(function (row) {
            row.classList.remove('is-pending');
        });
    });
}

/**
 * Lets the header's My Books tab open and close the page's mobile menu.
 *
 * @param {HTMLButtonElement} trigger The header's `.mybooks-nav-trigger`.
 * @param {HTMLElement} popover The page's `.mobile-sidebar-popover` (`<ol-popover>`).
 */
export function initMyBooksNavTrigger(trigger, popover) {
    popover.anchorElement = trigger;

    // The popover closes itself on any click outside it, the trigger included,
    // before the trigger's own click runs; read its state ahead of that.
    let wasOpen = false;
    document.addEventListener(
        'click',
        function (e) {
            if (trigger.contains(e.target)) wasOpen = popover.open;
        },
        true,
    );
    trigger.addEventListener('click', function () {
        popover.open = !wasOpen;
    });

    new MutationObserver(function () {
        trigger.setAttribute('aria-expanded', String(popover.open));
    }).observe(popover, { attributes: true, attributeFilter: ['open'] });
}
