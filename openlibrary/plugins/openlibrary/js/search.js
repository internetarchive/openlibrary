import { buildPartialsUrl, createElementFromMarkup, whenVisible } from './utils';

const HIDDEN_CLASS = 'ui-helper-hidden';

/**
 * Initializes the search page's search facet affordances.
 *
 * If the search facets sidebar is in `asyncLoad` mode, the sidebar will initially contain loading
 * indicators instead of facet counts.  In this case, a request is made for sidebar markup
 * containing the actual counts, and the existing sidebar is replaced with the new sidebar.
 *
 * In either case, the sidebar is hydrated.
 *
 * In `asyncLoad` mode, the markup for selected facets is also loaded asynchronously.
 *
 * @param {HTMLElement} facetsElem Root element of the search facets sidebar component
 */
export async function initSearchFacets(facetsElem) {
    if (facetsElem.dataset.asyncLoad === 'true') {
        const param = JSON.parse(facetsElem.dataset.param);
        await whenVisible(facetsElem);

        return fetchPartials(param)
            .then(data => {
                if (!data || typeof data.sidebar !== 'string') {
                    throw new Error('Search facets partials response is missing sidebar markup.');
                }
                if (data.activeFacets) {
                    const activeFacetsElem = createElementFromMarkup(data.activeFacets);
                    if (!(activeFacetsElem instanceof HTMLElement)) {
                        throw new Error('Search facets partials response contains invalid active facets markup.');
                    }
                    const activeFacetsContainer = document.querySelector('.selected-search-facets-container');
                    activeFacetsContainer.replaceChildren(activeFacetsElem);
                }
                const newFacetsElem = createElementFromMarkup(data.sidebar);
                if (!(newFacetsElem instanceof HTMLElement)) {
                    throw new Error('Search facets partials response contains invalid sidebar markup.');
                }
                facetsElem.replaceWith(newFacetsElem);
                hydrateFacets(newFacetsElem);

                document.title = data.title;
            })
            .catch(() => {
                showSearchFacetsError(facetsElem);
            });
    }
    hydrateFacets(facetsElem);
}

/**
 * Replaces the loading indicators with a localized failure message.
 *
 * @param {HTMLElement} facetsElem Root element of the search facets sidebar component
 */
function showSearchFacetsError(facetsElem) {
    facetsElem.querySelectorAll('.facet').forEach(facet => facet.remove());
    facetsElem.querySelector('.search-facets-error').classList.remove(HIDDEN_CLASS);
}

function hydrateFacets(facetsElem) {
    const { start_facet_count: initialCount, facet_inc: increment } = JSON.parse(facetsElem.dataset.config);

    for (const controls of facetsElem.querySelectorAll('.facetMoreLess')) {
        const entries = Array.from(controls.closest('.facet').querySelectorAll('.facetEntry'));
        const more = controls.querySelector('.header_more a');
        const less = controls.querySelector('.header_less a');
        const separator = controls.querySelector('.header_bull');
        let visibleCount;

        function showEntries(count) {
            visibleCount = count;
            entries.forEach((entry, index) => entry.classList.toggle(HIDDEN_CLASS, index >= visibleCount));

            const showMore = visibleCount < entries.length;
            const showLess = visibleCount > initialCount;
            more.classList.toggle(HIDDEN_CLASS, !showMore);
            less.classList.toggle(HIDDEN_CLASS, !showLess);
            separator.classList.toggle(HIDDEN_CLASS, !(showMore && showLess));
        }

        showEntries(entries.filter(entry => !entry.classList.contains(HIDDEN_CLASS)).length);

        more.addEventListener('click', event => {
            event.preventDefault();
            showEntries(Math.min(entries.length, visibleCount + increment));
        });

        less.addEventListener('click', event => {
            event.preventDefault();
            // Collapse only the remainder when More showed a partial final batch.
            const remainder = (visibleCount - initialCount) % increment;
            showEntries(Math.max(initialCount, visibleCount - (remainder || increment)));
        });
    }
}

/**
 * A successful response from the partials request
 *
 * @typedef {Object} PartialsResponse
 * @property {string} title - The new title for this page
 * @property {string} sidebar - HTML string for the facets sidebar
 * @property {string} [activeFacets] - HTML string for the selected facets
 */
/**
 * Using the given search parameters, makes call for a partially rendered facet affordances
 * and the new title for the page.
 *
 * @param {Object} param
 * @returns {Promise<PartialsResponse>}
 *
 * @throws Error when `/partials` response is not in 200-299 range.
 */
function fetchPartials(param) {
    const data = {
        param: param,
        path: location.pathname,
        query: location.search
    };

    return fetch(buildPartialsUrl('SearchFacets', { data: JSON.stringify(data) })).then(resp => {
        if (!resp.ok) {
            throw new Error(`Failed to fetch partials. Status code: ${resp.status}`);
        }
        return resp.json();
    });
}
