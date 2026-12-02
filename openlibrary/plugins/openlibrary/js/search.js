// oxlint-disable-next-line no-restricted-imports -- Existing consumer tracked in #14831.
import $ from 'jquery';
/**
 * Functionalities for templates/work_search and related templates.
 */

import { buildPartialsUrl, createElementFromMarkup, whenVisible } from './utils';

/**
 * Displays more facets by removing the ui-helper-hidden class.
 *
 * @param {String} header class name
 * @param {Number} start_facet_count initial number of displayed facets
 * @param {Number} facet_inc number of hidden facets to be displayed
 */
export function more(header, start_facet_count, facet_inc) {
    const facetEntry = `div.${header} div.facetEntry`;
    const shown = $(`${facetEntry}:not(:hidden)`).length;
    const total = $(facetEntry).length;
    if (shown === start_facet_count) {
        $(`#${header}_less`).show();
        $(`#${header}_bull`).show();
    }
    if (shown + facet_inc >= total) {
        $(`#${header}_more`).hide();
        $(`#${header}_bull`).hide();
    }
    $(`${facetEntry}:hidden`).slice(0, facet_inc).removeClass('ui-helper-hidden');
}

/**
 * Hides facets by adding the ui-helper-hidden class.
 *
 * @param {String} header class name
 * @param {Number} start_facet_count initial number of displayed facets
 * @param {Number} facet_inc number of displayed facets to be hidden
 */
export function less(header, start_facet_count, facet_inc) {
    const facetEntry = `div.${header} div.facetEntry`;
    const shown = $(`${facetEntry}:not(:hidden)`).length;
    const total = $(facetEntry).length;
    const increment_extra = (shown - start_facet_count) % facet_inc;
    const facet_dec = increment_extra === 0 ? facet_inc : increment_extra;
    const next_shown = Math.max(start_facet_count, shown - facet_dec);
    if (shown === total) {
        $(`#${header}_more`).show();
        $(`#${header}_bull`).show();
    }
    if (next_shown === start_facet_count) {
        $(`#${header}_less`).hide();
        $(`#${header}_bull`).hide();
    }
    $(`${facetEntry}:not(:hidden)`).slice(next_shown, shown).addClass('ui-helper-hidden');
}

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
    const asyncLoad = facetsElem.dataset.asyncLoad;

    if (asyncLoad) {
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
                hydrateFacets();

                document.title = data.title;
            })
            .catch(() => {
                showSearchFacetsError(facetsElem);
            });
    }
    hydrateFacets();
}

/**
 * Replaces the loading indicators with a localized failure message.
 *
 * @param {HTMLElement} facetsElem Root element of the search facets sidebar component
 */
function showSearchFacetsError(facetsElem) {
    facetsElem.querySelectorAll('.facet').forEach(facet => facet.remove());
    facetsElem.querySelector('.search-facets-error').classList.remove('ui-helper-hidden');
}

/**
 * Adds click listeners to the "show more" and "show less" facet affordances.
 */
function hydrateFacets() {
    const data_config_json = $('#searchFacets').data('config');
    const start_facet_count = data_config_json['start_facet_count'];
    const facet_inc = data_config_json['facet_inc'];

    $('.header_bull').hide();
    $('.header_more').on('click', function () {
        more($(this).data('header'), start_facet_count, facet_inc);
    });
    $('.header_less').on('click', function () {
        less($(this).data('header'), start_facet_count, facet_inc);
    });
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
