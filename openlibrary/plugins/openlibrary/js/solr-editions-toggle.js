/**
 * The librarian-only "Solr Editions" checkbox on /search. Ticking it says whether
 * search should use the editions core; the server reads the choice back from the
 * SOLR_EDITIONS cookie on the next request, so a change reloads the page.
 */

/**
 * @param {HTMLInputElement} checkbox - the checkbox element.
 * @param {() => void} [reload] - how to reload the page; injectable because jsdom's
 *   `window.location.reload` can't be replaced.
 */
export function initSolrEditionsToggle(checkbox, reload = () => window.location.reload()) {
    checkbox.addEventListener('change', () => {
        document.cookie = `SOLR_EDITIONS=${checkbox.checked ? 'true' : 'false'}; path=/`;
        reload();
    });
}
