const LIMIT = 12;
const FIELDS = 'key,title,author_name,first_publish_year,cover_i';

/**
 * Build one book card for a carousel.
 * @param {Object} doc a /search.json doc
 * @returns {HTMLElement}
 */
function renderCard(doc) {
    const wrapper = document.createElement('div');
    wrapper.className = 'mlt__card';

    const cover = document.createElement('ol-book-cover');
    cover.setAttribute('size', 'small');
    cover.setAttribute('src', doc.cover_i ? `//covers.openlibrary.org/b/id/${doc.cover_i}-M.jpg` : '');
    cover.setAttribute('book-title', doc.title || doc.key);
    cover.setAttribute('authors', (doc.author_name || []).join(', '));
    cover.setAttribute('year', doc.first_publish_year || '');
    cover.setAttribute('href', doc.key);
    wrapper.appendChild(cover);

    const title = document.createElement('p');
    title.className = 'mlt__card-title';
    title.textContent = doc.title || doc.key;
    wrapper.appendChild(title);

    return wrapper;
}

/**
 * Read the tuning straight off the page's own url, so what the carousels
 * request is always what the address bar (and the share link) says.
 * @returns {URLSearchParams}
 */
function getMltParams() {
    const mltParams = new URLSearchParams();
    for (const [key, value] of new URLSearchParams(location.search)) {
        if (key.startsWith('mlt_') && value) mltParams.set(key, value);
    }
    return mltParams;
}

/**
 * Run a pane's query and show its results as a carousel.
 * @param {HTMLElement} pane
 * @param {URLSearchParams} mltParams
 */
async function fillPane(pane, mltParams) {
    const query = pane.dataset.mltQuery;
    const rail = pane.querySelector('[data-mlt-rail]');
    const timing = pane.querySelector('[data-mlt-timing]');
    if (!query) return;

    // Only the more-like-this side has a {!mlt} clause for them to affect.
    const tuning = pane.dataset.mltKind === 'like' && mltParams.size ? `&${mltParams}` : '';
    const url = `/search.json?q=${encodeURIComponent(query)}&fields=${FIELDS}&limit=${LIMIT}${tuning}`;
    const started = performance.now();
    let payload;
    try {
        const response = await fetch(url);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        payload = await response.json();
    } catch (error) {
        rail.innerHTML = '';
        const failed = document.createElement('p');
        failed.className = 'mlt__status';
        // A `like:` seed missing from the index makes solr reject the
        // whole query, so a failure here is a result worth reading.
        failed.textContent = `Query failed: ${error.message}`;
        rail.appendChild(failed);
        return;
    }
    const elapsed = Math.round(performance.now() - started);

    const docs = payload.docs || [];
    timing.textContent = `${payload.num_found ?? 0} found · ${elapsed} ms`;
    rail.innerHTML = '';

    if (!docs.length) {
        const empty = document.createElement('p');
        empty.className = 'mlt__status';
        empty.textContent = 'No results.';
        rail.appendChild(empty);
        return;
    }

    const carousel = document.createElement('ol-carousel');
    carousel.setAttribute('label', `Results for ${query}`);
    docs.forEach(doc => carousel.appendChild(renderCard(doc)));
    rail.appendChild(carousel);
}

/**
 * Fill the carousels on /developers/more-like-this.
 *
 * Sequential on purpose: ten rows is twenty queries, and firing them all
 * at once buries the solr this page exists to measure, making the
 * reported timings meaningless.
 * @param {NodeListOf<HTMLElement>} panes
 */
export async function init(panes) {
    const mltParams = getMltParams();
    for (const pane of panes) {
        await fillPane(pane, mltParams);
    }
}
