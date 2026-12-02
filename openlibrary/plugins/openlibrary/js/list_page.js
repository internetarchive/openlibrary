import { trackEvent } from './ol.analytics.js';

/**
 * The list page's toolbar: the List / Covers switch and the readable filter.
 * Each changes which page of results is shown, so a change reloads from the first page.
 * @param {HTMLElement} page The `.list-page` element
 */
export function initListPage(page) {
    const reload = change => {
        const url = new URL(window.location.href);
        change(url.searchParams);
        url.searchParams.delete('page');
        window.location.assign(url);
    };

    page.querySelector('.list-page__view')?.addEventListener('ol-segmented-control-change', event => {
        const layout = event.detail.value;
        // The cookie search results use, so the choice carries between the two.
        document.cookie = `LBL=${layout}; path=/; max-age=31536000`;
        reload(params => params.set('layout', layout));
    });

    page.querySelector('.list-page__readable')?.addEventListener('ol-toggle-change', event => {
        trackEvent('ListPage', event.detail.checked ? 'ReadableOn' : 'ReadableOff');
        reload(params => (event.detail.checked ? params.set('readable', 'true') : params.delete('readable')));
    });
}
