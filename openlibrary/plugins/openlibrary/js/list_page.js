import { trackEvent } from './ol.analytics.js';

/**
 * The list page's toolbar: the List / Covers switch and the readable filter.
 * Changing view swaps the results in place; the filter reloads from the first page.
 * @param {HTMLElement} page The `.list-page` element
 */
export function initListPage(page) {
    const reload = change => {
        const url = new URL(window.location.href);
        change(url.searchParams);
        url.searchParams.delete('page');
        window.location.assign(url);
    };

    const view = page.querySelector('.list-page__view');
    let latest = 0;

    view?.addEventListener('ol-segmented-control-change', async event => {
        const layout = event.detail.value;
        // LAYOUT_COOKIE in list_page.py.
        document.cookie = `LIST_VIEW=${layout}; path=/; max-age=31536000`;

        // The two views hold a different number to a page, so keep the page that has the first book now shown.
        const results = page.querySelector('.list-page__results');
        const pageSize = Number(view.querySelector(`ol-segment[value="${layout}"]`)?.dataset.pageSize);
        const url = new URL(window.location.href);
        url.searchParams.set('layout', layout);
        url.searchParams.delete('page');
        if (results && pageSize) {
            const target = Math.floor(Number(results.dataset.firstIndex) / pageSize) + 1;
            if (target > 1) url.searchParams.set('page', target);
        }

        const request = ++latest;
        const fallback = () => window.location.assign(url);
        let served;
        try {
            const response = await fetch(url, { credentials: 'same-origin' });
            if (!response.ok) return fallback();
            served = new DOMParser().parseFromString(await response.text(), 'text/html');
        } catch {
            return fallback();
        }
        if (request !== latest) return;
        const incoming = served.querySelector('.list-page__results');
        if (!results || !incoming) return fallback();
        results.replaceWith(document.adoptNode(incoming));
        // Authors are drawn in the same view as the books below them.
        const others = served.querySelector('.list-page__others');
        if (others) page.querySelector('.list-page__others')?.replaceWith(document.adoptNode(others));
        // The sort links carry the view in their query string.
        const sortItems = served.querySelector('.sort-options')?.getAttribute('items');
        if (sortItems) page.querySelector('.sort-options')?.setAttribute('items', sortItems);
        window.history.replaceState(null, '', url);
    });

    page.querySelector('.list-page__readable')?.addEventListener('ol-toggle-change', event => {
        trackEvent('ListPage', event.detail.checked ? 'ReadableOn' : 'ReadableOff');
        reload(params => (event.detail.checked ? params.set('readable', 'true') : params.delete('readable')));
    });
}
