/**
 * A link that opens another ol-tabs panel and brings a field into view:
 * `<a href="#panel-id" data-tab-link="field-id">`. The click sets the tab
 * directly, since a hash link does nothing when the hash already names that panel.
 */
export function init() {
    document.addEventListener('click', async event => {
        const link = event.target.closest('a[data-tab-link]');
        const panel = link && document.getElementById(link.hash.slice(1));
        const tabs = panel?.closest('ol-tabs');
        if (!tabs) return;
        event.preventDefault();
        tabs.selected = panel.id;
        await tabs.updateComplete;
        const target = document.getElementById(link.dataset.tabLink) || panel;
        target.scrollIntoView({ block: 'center' });
        const field = target.querySelector('input:checked') || target.querySelector('input:not([type="hidden"])');
        field?.focus({ preventScroll: true });
    });
}
