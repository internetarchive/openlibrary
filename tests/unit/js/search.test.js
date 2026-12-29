import { initSearchFacets } from '../../../openlibrary/plugins/openlibrary/js/search.js';

/** Fake IntersectionObserver whose targets only become visible through show(). */
class ManualObserver {
    static instances = [];

    constructor(callback) {
        this.callback = callback;
        this.targets = new Set();
        ManualObserver.instances.push(this);
    }

    observe(target) {
        this.targets.add(target);
    }

    unobserve(target) {
        this.targets.delete(target);
    }

    disconnect() {
        this.targets.clear();
    }

    static show(target) {
        for (const observer of ManualObserver.instances) {
            if (observer.targets.has(target)) {
                observer.callback([{ isIntersecting: true, target }], observer);
            }
        }
    }
}

function renderSidebar({ facets = ['language', 'subject_facet'], param = {}, initial = 2, increment = 2 } = {}) {
    const placeholders = facets.map(
        facet => `
            <div class="facet facet--placeholder ${facet}" data-facet="${facet}">
                <span class="small loadingIndicator">Loading...</span>
                <span class="small async-partial-retry hidden">Something went wrong. <a href="#" class="retry-btn">Retry</a></span>
            </div>`
    );
    document.body.innerHTML = `
        <span class="selected-search-facets-container">Server chips</span>
        <div id="searchFacets"
            data-param='${JSON.stringify(param)}'
            data-config='${JSON.stringify({ start_facet_count: initial, facet_inc: increment })}'>
            ${placeholders.join('')}
        </div>`;
    initSearchFacets(document.getElementById('searchFacets'));
}

function facetMarkup({ total = 5, visible = 2 } = {}) {
    const entries = Array.from({ length: total }, (_, index) => {
        const hidden = index >= visible ? ' hidden' : '';
        return `<div class="facetEntry"${hidden}>Facet ${index + 1}</div>`;
    }).join('');

    return `
        <div class="facet test">
            ${entries}
            <div class="facetMoreLess">
                <span class="header_more" data-header="test"><button type="button" id="test_more" class="text-button">More</button></span>
                <span id="test_bull" class="header_bull" hidden>&bull;</span>
                <span class="header_less" data-header="test"><button type="button" id="test_less" class="text-button" hidden>Less</button></span>
            </div>
        </div>`;
}

function stubFetch(body) {
    const fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => body });
    vi.stubGlobal('fetch', fetch);
    return fetch;
}

const placeholder = facet => document.querySelector(`.facet--placeholder.${facet}`);
const requestedFacets = fetch => fetch.mock.calls.map(([url]) => url.searchParams.get('facet'));

function expectFacetVisibility(count, { more, less }) {
    const visibleEntries = document.querySelectorAll('.facetEntry:not([hidden])');
    expect(Array.from(visibleEntries, entry => entry.textContent)).toEqual(Array.from({ length: count }, (_, index) => `Facet ${index + 1}`));
    expect(document.getElementById('test_more').hidden).toBe(!more);
    expect(document.getElementById('test_less').hidden).toBe(!less);
    expect(document.getElementById('test_bull').hidden).toBe(!(more && less));
}

describe('initSearchFacets', () => {
    beforeEach(() => {
        ManualObserver.instances = [];
        vi.stubGlobal('IntersectionObserver', ManualObserver);
    });

    afterEach(() => {
        vi.unstubAllGlobals();
        document.body.replaceChildren();
        document.title = '';
    });

    test('requests each facet only once it is visible', async () => {
        const fetch = stubFetch({ facet: facetMarkup(), title: 'Search results' });
        renderSidebar();
        expect(fetch).not.toHaveBeenCalled();

        ManualObserver.show(placeholder('subject_facet'));
        await vi.waitFor(() => expect(placeholder('subject_facet')).toBeNull());

        expect(requestedFacets(fetch)).toEqual(['subject_facet']);
        expect(placeholder('language')).not.toBeNull();
        expect(document.title).toBe('Search results');
        expect(document.querySelector('.selected-search-facets-container').textContent).toBe('Server chips');
    });

    test('requests the author facet right away when an author is selected', async () => {
        const fetch = stubFetch({ facet: '', title: 'Tolkien - search', activeFacets: '<div class="selected-search-facets">Tolkien</div>' });
        renderSidebar({ facets: ['language', 'author_key'], param: { author_key: ['OL26320A'] } });
        await vi.waitFor(() => expect(placeholder('author_key')).toBeNull());

        expect(requestedFacets(fetch)).toEqual(['author_key']);
        expect(document.querySelector('.selected-search-facets-container').textContent).toBe('Tolkien');
    });

    test('expands and collapses a loaded facet in batches', async () => {
        stubFetch({ facet: facetMarkup() });
        renderSidebar({ facets: ['language'] });
        ManualObserver.show(placeholder('language'));
        await vi.waitFor(() => expect(placeholder('language')).toBeNull());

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
        stubFetch({ facet: facetMarkup({ total: 7, visible: 5 }) });
        renderSidebar({ facets: ['language'], increment: 3 });
        ManualObserver.show(placeholder('language'));
        await vi.waitFor(() => expect(placeholder('language')).toBeNull());

        expectFacetVisibility(5, { more: true, less: true });
        document.getElementById('test_more').click();
        expectFacetVisibility(7, { more: false, less: true });
        document.getElementById('test_less').click();
        expectFacetVisibility(5, { more: true, less: true });
    });

    test.each([
        ['the request fails', { ok: false, status: 503 }],
        ['the response is not facet markup', { ok: true, json: async () => ({ facet: 'Unable to render this page.' }) }]
    ])('offers a retry in that facet alone when %s', async (_, badResponse) => {
        const fetch = stubFetch({ facet: facetMarkup() }).mockResolvedValueOnce(badResponse);
        renderSidebar();
        const failed = placeholder('language');
        const isRetryShown = elem => !elem.querySelector('.async-partial-retry').classList.contains('hidden');
        ManualObserver.show(failed);
        await vi.waitFor(() => expect(isRetryShown(failed)).toBe(true));

        expect(failed.querySelector('.loadingIndicator').classList.contains('hidden')).toBe(true);
        expect(failed.textContent).not.toContain('Unable to render this page.');
        expect(isRetryShown(placeholder('subject_facet'))).toBe(false);

        failed.querySelector('.retry-btn').click();
        await vi.waitFor(() => expect(placeholder('language')).toBeNull());
        expect(requestedFacets(fetch)).toEqual(['language', 'language']);
    });
});
