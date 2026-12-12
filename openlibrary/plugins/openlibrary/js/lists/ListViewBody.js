import { showToast } from '../../../../components/lit/toast.js';
import { confirmFromTemplate } from '../confirm-template.js';
import { _ } from '../i18n.js';

async function refreshCount(count, listKey) {
    const response = await fetch(window.location.href, { cache: 'no-store' });
    if (!response.ok) throw new Error('Could not refresh list count.');

    const page = document.createElement('template');
    page.innerHTML = await response.text();
    const updated = page.content.querySelector('#list-items-count');
    const label = updated?.querySelector('strong');
    if (!label || updated.dataset.seedCount === undefined) throw new Error('Missing list count.');

    count.querySelector('strong').textContent = label.textContent;
    count.dataset.seedCount = updated.dataset.seedCount;

    for (const sidebarLink of document.querySelectorAll('.list-overflow a')) {
        if (sidebarLink.getAttribute('href') !== listKey) continue;
        const sidebarCount = sidebarLink.querySelector('.li-count');
        if (sidebarCount) sidebarCount.textContent = updated.dataset.seedCount;
    }
}

export function initListDeletion(results) {
    for (const [selector, id] of [
        ['.deleteList .resultTitle', 'delete-list-control'],
        ['.deleteSeed .resultTitle', 'remove-seed-control']
    ]) {
        const template = document.getElementById(id);
        if (template) {
            results.querySelectorAll(selector).forEach(title => title.prepend(template.content.cloneNode(true)));
        }
    }

    const count = document.getElementById('list-items-count');
    let pending = false;

    results.addEventListener('click', async event => {
        const link = event.target.closest('.listDelete a');
        if (!link) return;
        event.preventDefault();
        const row = link.closest('[data-list-key]');
        if (!row || pending) return;

        const { listKey, seedKey } = row.dataset;
        const isSeries = listKey.split('/').at(-2) === 'series';
        const deleteList = link.closest('.listDelete--myLists') || (count?.dataset.seedCount === '1' && !isSeries);
        const template = document.getElementById(deleteList ? 'delete-list-dialog' : 'remove-seed-dialog');
        if (!template || (!deleteList && !seedKey)) return;

        pending = true;
        try {
            const confirmed = await confirmFromTemplate(template, {
                title: deleteList ? _('Delete this list?') : _('Remove from this list?'),
                confirmLabel: deleteList ? _('Delete list') : _('Remove')
            });
            if (!confirmed) return;

            const headers = { Accept: 'application/json' };
            const request = { method: 'POST', headers };
            if (!deleteList) {
                headers['Content-Type'] = 'application/json';
                const seed = seedKey.startsWith('/') ? { key: seedKey } : seedKey;
                request.body = JSON.stringify({ remove: [seed] });
            }

            const response = await fetch(`${listKey}/${deleteList ? 'delete' : 'seeds'}.json`, request);
            if (!response.ok || (await response.json())?.error) throw new Error('List update failed.');

            if (deleteList) {
                window.location.reload();
                return;
            }

            row.remove();
            if (count) {
                try {
                    await refreshCount(count, listKey);
                } catch {
                    window.location.reload();
                }
            }
        } catch {
            showToast(_('Something went wrong. Please try again.'), { type: 'error' });
        } finally {
            pending = false;
        }
    });
}
