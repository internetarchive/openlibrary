import { _ } from './i18n.js';
import { confirmFromTemplate } from './confirm-template';

/**
 * Row actions on /import/feeds (import_feeds/index.html.jinja): each row's
 * <ol-menu-popover> sits in a POST form, submitted once the action is confirmed.
 *
 * @param {HTMLFormElement[]} forms The rows' `.feed-actions` forms
 * @param {HTMLTemplateElement} template The confirmation message
 */
export function initImportFeeds(forms, template) {
    for (const form of forms) {
        const menu = form.querySelector('ol-menu-popover');
        menu.addEventListener('ol-menu-popover-select', async event => {
            // An action menu has no current item; don't leave the last one checked.
            menu.value = '';
            if (event.detail.value !== 'reimport') return;
            const confirmed = await confirmFromTemplate(template, {
                title: _('Force full re-import?'),
                confirmLabel: _('Re-import')
            });
            if (confirmed) form.submit();
        });
    }
}
