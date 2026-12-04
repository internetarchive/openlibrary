import { initSearchFacets } from '../../../openlibrary/plugins/openlibrary/js/search.js';

function createAsyncSearchFacets() {
    const facets = document.createElement('div');
    facets.id = 'searchFacets';
    facets.dataset.asyncLoad = 'true';
    facets.dataset.param = '{}';
    facets.innerHTML = `
        <p class="search-facets-error ui-helper-hidden" role="status">Search filters are temporarily unavailable.</p>
        <div class="facet"><span class="small">Loading...</span></div>
    `;
    return facets;
}

class ImmediatelyVisibleObserver {
    constructor(callback) {
        this.callback = callback;
    }

    observe(target) {
        this.callback([{ isIntersecting: true, target }], this);
    }

    unobserve() {}
    disconnect() {}
}

function searchFacetsMarkup({ total = 5, initial = 2, increment = 2, visible = initial } = {}) {
    const entries = Array.from({ length: total }, (_, index) => {
        const hidden = index >= visible ? ' ui-helper-hidden' : '';
        return `<div class="facetEntry${hidden}">Facet ${index + 1}</div>`;
    }).join('');

    return `
        <div id="searchFacets" data-async-load="false" data-param="{}" data-config='${JSON.stringify({ start_facet_count: initial, facet_inc: increment })}'>
            <p class="search-facets-error ui-helper-hidden" role="status">Search filters are temporarily unavailable.</p>
            <div class="facet test">
                ${entries}
                <div class="facetMoreLess">
                    <span class="header_more" data-header="test"><button type="button" id="test_more" class="text-button">More</button></span>
                    <span id="test_bull" class="header_bull">&bull;</span>
                    <span class="header_less" data-header="test"><button type="button" id="test_less" class="text-button ui-helper-hidden">Less</button></span>
                </div>
            </div>
        </div>
    `;
}

function expectFacetVisibility(count, { more, less }) {
    const visibleEntries = document.querySelectorAll('.facetEntry:not(.ui-helper-hidden)');
    expect(Array.from(visibleEntries, entry => entry.textContent)).toEqual(Array.from({ length: count }, (_, index) => `Facet ${index + 1}`));
    expect(document.getElementById('test_more').classList.contains('ui-helper-hidden')).toBe(!more);
    expect(document.getElementById('test_less').classList.contains('ui-helper-hidden')).toBe(!less);
    expect(document.getElementById('test_bull').classList.contains('ui-helper-hidden')).toBe(!(more && less));
}

describe('initSearchFacets', () => {
    afterEach(() => {
        vi.unstubAllGlobals();
        document.body.replaceChildren();
        document.title = '';
    });

    test('expands and collapses server-rendered facets in batches', async () => {
        document.body.innerHTML = searchFacetsMarkup();
        vi.stubGlobal('IntersectionObserver', ImmediatelyVisibleObserver);
        const fetch = vi.fn().mockResolvedValue({ ok: false, status: 503 });
        vi.stubGlobal('fetch', fetch);

        await initSearchFacets(document.getElementById('searchFacets'));

        expect(fetch).not.toHaveBeenCalled();
        expect(document.querySelectorAll('.facetEntry')).toHaveLength(5);
        expectFacetVisibility(2, { more: true, less: false });
        document.getElementById('test_more').click();
        expectFacetVisibility(4, { more: true, less: true });
        document.getElementById('test_more').click();
        expectFacetVisibility(5, { more: false, less: true });
        document.getElementById('test_less').click();
        expectFacetVisibility(4, { more: true, less: true });
        document.getElementById('test_less').click();
        expectFacetVisibility(2, { more: true, less: false });
    });

    test('uses the configured batch size and keeps the last partial batch reversible', async () => {
        document.body.innerHTML = searchFacetsMarkup({ total: 7, initial: 2, increment: 3, visible: 5 });
        await initSearchFacets(document.getElementById('searchFacets'));

        expect(document.querySelectorAll('.facetEntry')).toHaveLength(7);
        expectFacetVisibility(5, { more: true, less: true });
        document.getElementById('test_more').click();
        expectFacetVisibility(7, { more: false, less: true });
        document.getElementById('test_less').click();
        expectFacetVisibility(5, { more: true, less: true });
    });

    test('binds More and Less on the replacement sidebar after async loading', async () => {
        const loadingSidebar = createAsyncSearchFacets();
        document.body.replaceChildren(loadingSidebar);
        vi.stubGlobal('IntersectionObserver', ImmediatelyVisibleObserver);
        vi.stubGlobal(
            'fetch',
            vi.fn().mockResolvedValue({
                ok: true,
                json: async () => ({ title: 'Search results', sidebar: searchFacetsMarkup() })
            })
        );

        await initSearchFacets(loadingSidebar);

        expect(loadingSidebar.isConnected).toBe(false);
        expect(document.title).toBe('Search results');
        expectFacetVisibility(2, { more: true, less: false });
        document.getElementById('test_more').click();
        expectFacetVisibility(4, { more: true, less: true });
        document.getElementById('test_less').click();
        expectFacetVisibility(2, { more: true, less: false });
    });

    test('shows a fallback message when the partials request fails', async () => {
        const loadingSidebar = createAsyncSearchFacets();
        document.body.replaceChildren(loadingSidebar);
        vi.stubGlobal('IntersectionObserver', ImmediatelyVisibleObserver);
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 503 }));

        await initSearchFacets(loadingSidebar);

        expect(document.querySelector('.search-facets-error').classList.contains('ui-helper-hidden')).toBe(false);
        expect(document.querySelector('.facet')).toBeNull();
        expect(document.body.textContent).not.toContain('Loading...');
    });

    test('shows a fallback message instead of rendering a plain-text sidebar payload', async () => {
        const loadingSidebar = createAsyncSearchFacets();
        document.body.replaceChildren(loadingSidebar);
        vi.stubGlobal('IntersectionObserver', ImmediatelyVisibleObserver);
        vi.stubGlobal(
            'fetch',
            vi.fn().mockResolvedValue({
                ok: true,
                json: async () => ({
                    title: 'Search results',
                    sidebar: 'Unable to render this page.'
                })
            })
        );

        await initSearchFacets(loadingSidebar);

        expect(document.querySelector('.search-facets-error').classList.contains('ui-helper-hidden')).toBe(false);
        expect(document.body.textContent).not.toContain('undefined');
        expect(document.body.textContent).not.toContain('Unable to render this page.');
    });
});
