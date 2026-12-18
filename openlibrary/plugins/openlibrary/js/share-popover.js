import { showToast } from '../../../components/lit/toast.js';
import { _ } from './i18n.js';

export function initSharePopover() {
    document.addEventListener('click', onShareAction);
}

async function onShareAction(event) {
    const action = event.target instanceof Element ? event.target.closest('.share-popover__link') : null;
    const popover = action?.closest('ol-popover.share-popover');
    if (!popover) return;

    if (action.classList.contains('copy-url-btn')) {
        event.preventDefault();
        try {
            await navigator.clipboard.writeText(window.location.href);
            showToast(_('URL copied to clipboard'), { type: 'success' });
        } catch {
            // Clipboard access may be unavailable or denied.
        }
    } else if (action.classList.contains('embed-work-btn')) {
        event.preventDefault();
        if (action.dataset.embedCode) {
            prompt(_('Copy embed code to clipboard:'), action.dataset.embedCode);
        }
    }

    popover.open = false;
}
