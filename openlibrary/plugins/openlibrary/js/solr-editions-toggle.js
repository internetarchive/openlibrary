/**
 * The librarian-only "Solr Editions" checkbox on /search. Ticking it says whether
 * search should use the editions core; the server reads the choice back from the
 * SOLR_EDITIONS cookie on the next request, so a change reloads the page.
 */

/**
 * @param {HTMLElement} toggle - the label element wrapping the checkbox.
 */
export function initSolrEditionsToggle(toggle) {
    const checkbox = toggle.querySelector('input[type="checkbox"]');
    if (!checkbox) return;

    checkbox.addEventListener('change', () => {
        document.cookie = `SOLR_EDITIONS=${checkbox.checked ? 'true' : 'false'}`;
        window.location.reload();
    });
}
