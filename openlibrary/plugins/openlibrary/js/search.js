import { buildPartialsUrl, createElementFromMarkup, showRetryPrompt, whenVisible } from './utils';

/**
 * Initializes the search page's facets sidebar.
 *
 * The sidebar is rendered with a placeholder for each facet. Counting a facet is expensive for
 * Solr, so each one is only requested once its placeholder is visible.
 *
 * @param {HTMLElement} facetsElem Root element of the search facets sidebar component
 * @returns {Promise<void[]>} Resolves once every facet has been requested
 */
export function initSearchFacets(facetsElem) {
    const param = JSON.parse(facetsElem.dataset.param);
    const config = JSON.parse(facetsElem.dataset.config);

    return Promise.all(
        Array.from(facetsElem.querySelectorAll('.facet--placeholder'), async placeholder => {
            // The chip of a selected author needs the name that comes with the author facet.
            const isNeededNow = placeholder.dataset.facet === 'author_key' && param.author_key?.length > 0;
            if (!isNeededNow) {
                await whenVisible(placeholder);
            }
            await loadFacet(placeholder, param, config);
        })
    );
}

/**
 * Replaces a facet's placeholder with its entries, or shows a retry prompt in it on failure.
 *
 * @param {HTMLElement} placeholder
 * @param {Object} param The page's search parameters
 * @param {{ start_facet_count: number, facet_inc: number }} config
 * @returns {Promise<void>}
 */
async function loadFacet(placeholder, param, config) {
    try {
        const data = await fetchFacet(placeholder.dataset.facet, param);
        if (typeof data?.facet !== 'string') {
            throw new Error('Search facets partials response is missing facet markup.');
        }
        // Empty when there are too few values to choose between.
        if (data.facet) {
            const facetElem = createElementFromMarkup(data.facet);
            if (!(facetElem instanceof HTMLElement)) {
                throw new Error('Search facets partials response contains invalid facet markup.');
            }
            hydrateFacet(facetElem, config);
            placeholder.replaceWith(facetElem);
        } else {
            placeholder.remove();
        }

        if (data.activeFacets) {
            document.querySelector('.selected-search-facets-container').replaceChildren(createElementFromMarkup(data.activeFacets));
        }
        if (data.title) {
            document.title = data.title;
        }
    } catch {
        showRetryPrompt(placeholder, () => loadFacet(placeholder, param, config));
    }
}

/**
 * Wires up a facet's More and Less buttons, if it has enough entries to need them.
 *
 * @param {HTMLElement} facetElem
 * @param {{ start_facet_count: number, facet_inc: number }} config
 */
function hydrateFacet(facetElem, { start_facet_count: initialCount, facet_inc: increment }) {
    const controls = facetElem.querySelector('.facetMoreLess');
    if (!controls) return;

    const entries = Array.from(facetElem.querySelectorAll('.facetEntry'));
    const more = controls.querySelector('.header_more button');
    const less = controls.querySelector('.header_less button');
    const separator = controls.querySelector('.header_bull');
    let visibleCount;

    function showEntries(count) {
        visibleCount = count;
        entries.forEach((entry, index) => {
            entry.hidden = index >= visibleCount;
        });

        const showMore = visibleCount < entries.length;
        const showLess = visibleCount > initialCount;
        more.hidden = !showMore;
        less.hidden = !showLess;
        separator.hidden = !(showMore && showLess);
    }

    showEntries(entries.filter(entry => !entry.hidden).length);

    more.addEventListener('click', () => {
        showEntries(Math.min(entries.length, visibleCount + increment));
    });

    less.addEventListener('click', () => {
        // Collapse only the remainder when More showed a partial final batch.
        const remainder = (visibleCount - initialCount) % increment;
        showEntries(Math.max(initialCount, visibleCount - (remainder || increment)));
    });
}

/**
 * A successful response from the partials request
 *
 * @typedef {Object} PartialsResponse
 * @property {string} facet - HTML string for the facet; empty if it has nothing to show
 * @property {string} [title] - The new title for this page
 * @property {string} [activeFacets] - HTML string for the selected facets
 */
/**
 * Fetches one rendered facet for the given search parameters.
 *
 * @param {string} facet Name of the facet, e.g. 'subject_facet'
 * @param {Object} param
 * @returns {Promise<PartialsResponse>}
 *
 * @throws Error when `/partials` response is not in 200-299 range.
 */
async function fetchFacet(facet, param) {
    const data = {
        param: param,
        path: location.pathname,
        query: location.search
    };

    const resp = await fetch(buildPartialsUrl('SearchFacets', { facet, data: JSON.stringify(data) }));
    if (!resp.ok) {
        throw new Error(`Failed to fetch the ${facet} facet. Status code: ${resp.status}`);
    }
    return resp.json();
}
