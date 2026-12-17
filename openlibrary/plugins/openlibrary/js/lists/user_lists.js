import { olConfirm } from '../../../../components/lit/alert-dialog.js';
import { showToast } from '../../../../components/lit/toast.js';
import { _, fmt } from '../i18n.js';

/**
 * The Delete buttons on a reader's own lists page.
 * @param {HTMLElement} container The `.user-lists` element
 */
export function initUserLists(container) {
    container.addEventListener('click', async event => {
        const button = event.target.closest('.user-lists__delete');
        if (!button || button.loading) return;

        const { listKey, listName } = button.dataset;
        const confirmed = await olConfirm({
            title: _('Delete this list?'),
            message: fmt(_('“%(name)s” will be deleted. This cannot be undone.'), { name: listName }),
            confirmLabel: _('Delete list'),
            labelClose: _('Close'),
            destructive: true
        });
        if (!confirmed) return;

        button.loading = true;
        try {
            const response = await fetch(`${listKey}/delete.json`, { method: 'POST', credentials: 'same-origin' });
            if (!response.ok) throw new Error(response.statusText);
            // The sidebar and the page title count the lists too.
            window.location.reload();
        } catch {
            button.loading = false;
            showToast(_('The list could not be deleted. Please try again.'), { type: 'error' });
        }
    });
}
