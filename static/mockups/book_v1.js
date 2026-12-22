// Client-side book page mockup. Everything is fetched in the browser straight from
// openlibrary.org and archive.org (both send CORS headers), so it works for any book
// on prod without importing anything into the local dev database.
// Served by the /mockup route (openlibrary/plugins/upstream/code.py → templates/mockups/shell.html).

// Carry this module's cache-busting query onto its imports so edits to them show on reload too
const bust = new URL(import.meta.url).search;
const { fetchBestDescription } = await import(`./services/descriptions.js${bust}`);
const { fetchBestToc, normalizeToc } = await import(`./services/toc.js${bust}`);
const { loadLoanStatus, loadScan } = await import(`./services/scans.js${bust}`);
const { findPreviewEdition } = await import(`./services/previews.js${bust}`);
const { fetchAuthorProfile, fetchAuthorTopWorks, flagEmoji } = await import(`./services/authors.js${bust}`);
const { fetchWorkTags } = await import(`./services/tags.js${bust}`);
const { fetchPraise, findPraiseAuthor } = await import(`./services/praise.js${bust}`);
const { fetchYouAndYours, fetchEditionCovers } = await import(`./services/you.js${bust}`);
const { fetchTockyResult } = await import(`./services/tocky.js${bust}`);
const { fetchRankedWorks, fetchRankings, findGenreQueries, ordinal } = await import(`./services/rankings.js${bust}`);
const { fetchSnippets } = await import(`./services/snippets.js${bust}`);
const { fetchEditions, fetchEditionAccess, slimEdition } = await import(`./services/editions.js${bust}`);
const { fetchAuthorWorks, fetchDecadeTops, fetchReadWorks, fetchSeriesWorks } = await import(`./services/context.js${bust}`);
const { computeDivisiveness } = await import(`./services/divisiveness.js${bust}`);
await import(`./components/timeline.js${bust}`);
const { fetchDdcClass, fetchLccClass } = await import(`./services/classifications.js${bust}`);
const {
    LANGUAGE_FILTER,
    READABLE_FILTER,
    buildSubjectQuery,
    countWorks,
    countWorksBatch,
    fetchSimilarWorks,
    filterGenericSubjects,
    findRelatedSubjects,
    listFictionSpellings,
    normalizeSubject
} = await import(`./services/similar.js${bust}`);
const { GENRE_ALIASES } = await import(`./services/feature_aliases.js${bust}`);

const OL = 'https://openlibrary.org';
const root = document.getElementById('mk-root');

/** @param {unknown} s */
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);

/** @param {string} url */
async function getJSON(url) {
    const r = await fetch(url);
    if (!r.ok) throw new Error(`${r.status} fetching ${url}`);
    return r.json();
}

/** @param {string|{value:string}|undefined} v - OL text fields come as either a string or {type, value} */
const textOf = v => (typeof v === 'string' ? v : v?.value || '');

/** @param {number|undefined} id @param {string} size - S, M or L; '' for the original upload */
const coverUrl = (id, size = 'L') => (id && id > 0 ? `https://covers.openlibrary.org/b/id/${id}${size ? `-${size}` : ''}.jpg` : null);

/**
 * An <img>'s src and srcset for a cover shown at a size, with the next size up for high-density
 * screens: -L at most, as the original can be huge.
 * @param {number} id
 * @param {'S'|'M'} size
 */
function renderCoverSrc(id, size) {
    const src = esc(coverUrl(id, size));
    return `src="${src}" srcset="${src} 1x, ${esc(coverUrl(id, size === 'S' ? 'M' : 'L'))} 2x"`;
}

/** Whose reading log stands for "you": ?user=, else whoever is logged in; empty when neither. */
const READER = new URLSearchParams(location.search).get('user') || root?.dataset.username || '';
/**
 * Links stay inside the mockup, keeping its options (?v=, ?user=) but not the edition picked for this page.
 * @param {string} key - e.g. /works/OL1W
 */
const mockupHref = key => {
    const params = new URLSearchParams(location.search);
    params.delete('edition');
    return `/mockup${key}${params.size ? `?${params}` : ''}`;
};

/** @param {string} s */
const extractYear = s => (String(s || '').match(/\d{4}/) || [])[0];

/** Tiny markdown subset for descriptions: paragraphs, line breaks, links, bold, italics. @param {string} md */
function renderMarkdown(md) {
    return md
        .trim()
        .split(/\n\s*\n/)
        .map(para => `<p>${renderInlineMarkdown(para)}</p>`)
        .join('');
}

/** The inline part of renderMarkdown, for a single paragraph. @param {string} md */
function renderInlineMarkdown(md) {
    return esc(md)
        .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2">$1</a>')
        .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
        .replace(/(^|\W)[*_]([^*_]+)[*_](?=\W|$)/g, '$1<i>$2</i>')
        .replace(/\n/g, '<br>');
}

// ---------------------------------------------------------------------------------------------
// Data loading

/**
 * Load everything the page needs for a /works or /books key.
 * @param {string} key
 */
async function loadBook(key) {
    let edition = null;
    let work;
    if (key.startsWith('/books/')) {
        edition = await getJSON(`${OL}${key}.json`);
        const workKey = edition.works?.[0]?.key;
        work = workKey ? await getJSON(`${OL}${workKey}.json`) : edition;
    } else {
        work = await getJSON(`${OL}${key}.json`);
    }
    if (work.type?.key === '/type/redirect') {
        location.replace(mockupHref(work.location));
        return null;
    }

    const searchFields = [
        'key',
        'first_publish_year',
        'number_of_pages_median',
        'edition_count',
        'lending_edition_s',
        'cover_edition_key',
        'ia',
        'ratings_average',
        'ratings_count',
        'ratings_count_1',
        'ratings_count_2',
        'ratings_count_3',
        'ratings_count_4',
        'ratings_count_5',
        'want_to_read_count',
        'currently_reading_count',
        'already_read_count',
        'ddc_sort',
        'lcc_sort',
        'author_key',
        'author_name',
        'cover_i',
        'cover_width',
        'cover_height'
    ].join(',');
    const [solr, editionsResp] = await Promise.all([
        getJSON(`${OL}/search.json?q=key:${encodeURIComponent(work.key)}&fields=${searchFields}`)
            .then(d => d.docs?.[0] || {})
            .catch(() => ({})),
        getJSON(`${OL}${work.key}/editions.json?limit=24`).catch(() => ({ entries: [], size: 0 }))
    ]);

    // As on the real work page: ?edition=key:/books/OL…M, or ?edition=ia:<id> (or a bare <id>) for the edition with that scan
    const requested = new URLSearchParams(location.search).get('edition') || '';
    if (!edition && requested) {
        const ia = requested.startsWith('ia:') ? requested.slice(3) : requested.includes(':') ? '' : requested;
        const editionKey = requested.startsWith('key:')
            ? requested.slice(4)
            : ia &&
              (await getJSON(`${OL}/search.json?q=ia:${encodeURIComponent(ia)}&fields=key,editions,editions.key`)
                  .then(d => d.docs?.[0]?.editions?.docs?.[0]?.key)
                  .catch(() => null));
        edition = editionKey ? await getJSON(`${OL}${editionKey}.json`).catch(() => null) : null;
    }

    // The lending edition, else one with a scan, else the cover edition, else one with a cover, else any
    if (!edition) {
        const entries = editionsResp.entries || [];
        const fetchEdition = olid => olid && getJSON(`${OL}/books/${olid}.json`).catch(() => null);
        const scanEditionKey = async () => {
            if (!solr.ia?.length) return null;
            const d = await getJSON(`${OL}/search.json?q=ia:${encodeURIComponent(solr.ia[0])}&fields=key,editions,editions.key`).catch(() => null);
            return d?.docs?.[0]?.editions?.docs?.[0]?.key?.split('/').pop();
        };
        edition =
            (await fetchEdition(solr.lending_edition_s)) ||
            entries.find(e => e.ocaid) ||
            (await fetchEdition(await scanEditionKey())) ||
            (await fetchEdition(solr.cover_edition_key)) ||
            entries.find(e => e.covers?.some(id => id > 0)) ||
            entries[0] ||
            work;
    }

    // Like the real page: the work's authors, falling back to the edition's only when the work has none
    const workAuthorKeys = (work.authors || []).map(a => a.author?.key || a.key).filter(Boolean);
    const authorKeys = [...new Set(workAuthorKeys.length ? workAuthorKeys : (edition.authors || []).map(a => a.key).filter(Boolean))].slice(0, 5);
    const coverId = [edition.covers?.[0], work.covers?.[0]].find(id => id > 0);
    const [authors, series, coverSize] = await Promise.all([
        Promise.all(authorKeys.map(k => getJSON(`${OL}${k}.json`).catch(() => null))).then(a => a.filter(Boolean)),
        loadSeries(work),
        loadCoverSize(coverId, edition, solr)
    ]);

    return {
        work,
        edition,
        editions: editionsResp.entries || [],
        editionCount: solr.edition_count || editionsResp.size,
        solr,
        authors,
        series,
        coverId,
        coverSize
    };
}

/** Keep the main cover's shimmer placeholder only until its image has arrived (or failed). */
function showCoverLoading() {
    const img = root.querySelector('.mk-cover-frame > img');
    if (!img) return;
    const done = () => img.classList.remove('mk-skel');
    if (img.complete) done();
    else {
        img.addEventListener('load', done, { once: true });
        img.addEventListener('error', done, { once: true });
    }
}

/** The coverstore shrinks an original to fit this box for -L, and never enlarges it. */
const COVER_L_BOX = 500;

/**
 * -L can be too few pixels for a high-density screen, but the original can be slow to load: keep
 * showing -L and swap in the original once it has downloaded, if it is any larger.
 * @param {number|undefined} coverId
 * @param {{width: number, height: number} | null} coverSize - the original's size, if known
 */
function sharpenCover(coverId, coverSize) {
    const img = root.querySelector('.mk-cover-frame > img');
    if (!img || window.devicePixelRatio <= 1) return;
    if (coverSize && Math.max(coverSize.width, coverSize.height) <= COVER_L_BOX) return;
    const original = new Image();
    original.onload = () => {
        img.src = original.src;
    };
    original.src = coverUrl(coverId, '');
}

/**
 * The shown cover's pixel size, so its space is kept before it loads: from the work's search doc
 * if it's the work's cover, else from the edition's. Null if search doesn't know it.
 * @param {number|undefined} coverId
 * @param {any} edition
 * @param {any} solr - the work's search doc
 * @returns {Promise<{width: number, height: number} | null>}
 */
async function loadCoverSize(coverId, edition, solr) {
    if (!coverId) return null;
    let doc = solr;
    if (coverId !== solr.cover_i && edition.key?.startsWith('/books/')) {
        const params = new URLSearchParams({ q: `key:${edition.key}`, fields: 'cover_i,cover_width,cover_height' });
        doc = await getJSON(`${OL}/search/editions.json?${params}`)
            .then(d => d.docs?.[0] || {})
            .catch(() => ({}));
    }
    return doc.cover_i === coverId && doc.cover_width && doc.cover_height ? { width: doc.cover_width, height: doc.cover_height } : null;
}

/**
 * The work's series with their names, e.g. [{key: '/series/OL326107L', name: 'The Inheritance Cycle', position: '1'}].
 * @param {any} work
 * @returns {Promise<{key: string, name: string, position?: string}[]>}
 */
async function loadSeries(work) {
    const refs = (work.series || []).filter(s => s.series?.key);
    const series = await Promise.all(
        refs.map(async s => {
            const doc = await getJSON(`${OL}${s.series.key}.json`).catch(() => null);
            return doc?.name ? { key: s.series.key, name: doc.name, position: s.position || undefined } : null;
        })
    );
    return series.filter(Boolean);
}

/** Decode a possibly-gzipped JSON response. @param {Response} resp */
async function readMaybeGzippedJSON(resp) {
    const buf = await resp.arrayBuffer();
    const bytes = new Uint8Array(buf);
    if (bytes[0] === 0x1f && bytes[1] === 0x8b) {
        return new Response(new Blob([buf]).stream().pipeThrough(new DecompressionStream('gzip'))).json();
    }
    return JSON.parse(new TextDecoder().decode(buf));
}

/**
 * A handful of non-blank pages of a public scan: title page, contents, then text-heavy pages
 * spread through the book. Blankness comes from per-page OCR text length in the hOCR page index.
 * @param {string} ocaid
 * @param {{server: string, dir: string}} scan - from loadScan
 * @param {number} bodyPages
 */
async function loadPagePreviews(ocaid, scan, bodyPages = 6) {
    const { server, dir } = scan;
    const params = new URLSearchParams({ id: ocaid, itemPath: dir, server, format: 'json', subPrefix: ocaid });
    const [jsia, pageIndex] = await Promise.all([
        getJSON(`https://${server}/BookReader/BookReaderJSIA.php?${params}`),
        fetch(`https://archive.org/download/${ocaid}/${ocaid}_hocr_pageindex.json.gz`).then(readMaybeGzippedJSON)
    ]);
    const pages = jsia.data.brOptions.data.flat();
    // One [text_start, text_end, hocr_start, hocr_end] entry per leaf, indexed by leafNum
    const chars = pg => (pageIndex[pg.leafNum] ? pageIndex[pg.leafNum][1] - pageIndex[pg.leafNum][0] : 0);

    const chosen = ['Title', 'Contents'].map(type => pages.findIndex(pg => pg.pageType === type && chars(pg) > 0)).filter(n => n >= 0);
    const after = chosen.length ? Math.max(...chosen) : 0;
    const body = pages.map((pg, n) => n).filter(n => n > after && pages[n].pageType === 'Normal' && chars(pages[n]) > 400);
    const step = Math.max(1, Math.floor(body.length / bodyPages));
    chosen.push(...body.filter((_, i) => i % step === 0).slice(0, bodyPages));

    return chosen.map(n => ({
        img: `${pages[n].uri}&scale=8&rotate=0`,
        href: `https://archive.org/details/${ocaid}/page/n${n}?ref=ol&view=theater`,
        ocaid,
        page: n,
        type: pages[n].pageType
    }));
}

// ---------------------------------------------------------------------------------------------
// Rendering

const ICON_EYE =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>';
const ICON_SEARCH =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>';

/** @param {number} avg */
function renderStars(avg) {
    const full = Math.round(avg);
    return `<span class="mk-stars" aria-hidden="true">${'★'.repeat(full)}${'☆'.repeat(5 - full)}</span>`;
}

/** @param {string} ocaid */
function renderSearchInside(ocaid) {
    return `
      <form class="mk-search-inside" action="https://archive.org/details/${esc(ocaid)}" method="get" role="search" data-mk-preview="${esc(ocaid)}">
        ${ICON_SEARCH}
        <input type="search" name="q" placeholder="Search inside" aria-label="Search inside this book">
        <input type="hidden" name="ref" value="ol">
        <input type="hidden" name="view" value="theater">
      </form>`;
}

/** @param {{img:string, href:string, ocaid:string, page:number, type:string}[]} previews */
function renderPeek(previews) {
    return `
      <div class="mk-peek">
        <div class="mk-peek-strip">
          ${previews.map(pv => `<a href="${esc(pv.href)}" title="${esc(pv.type)}" data-mk-preview="${esc(pv.ocaid)}" data-page="${pv.page}"><img src="${esc(pv.img)}" alt="" loading="lazy"></a>`).join('')}
        </div>
        ${renderPreviewButton(previews[0].ocaid)}
      </div>`;
}

/** The glassy Preview pill; positions itself at the bottom centre of its (relative) container. @param {string} ocaid */
function renderPreviewButton(ocaid) {
    return `<a class="mk-peek-btn" href="https://archive.org/details/${esc(ocaid)}?ref=ol&view=theater" data-mk-preview="${esc(ocaid)}">${ICON_EYE} Preview</a>`;
}

/** Scans borrowed from another edition, by ocaid, so the preview dialog can say whose pages they are. */
const previewEditions = new Map();

/** The page's one preview dialog, like the main site's #bookPreview. */
function getPreviewDialog() {
    let dialog = document.getElementById('mk-preview');
    if (!dialog) {
        document.body.insertAdjacentHTML(
            'beforeend',
            `
          <ol-dialog id="mk-preview" class="mk-preview-dialog" label="Preview Book" width="large">
            <div slot="header" class="mk-preview-header">
              <h2>Preview Book</h2>
              <a class="mk-preview-ia" href="#" rel="noopener" target="_blank">View on Internet Archive</a>
              <button type="button" class="mk-preview-close" aria-label="Close"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg></button>
            </div>
            <div class="mk-preview-content">
              <div class="mk-preview-banner" hidden></div>
              <iframe title="Book Preview" allowfullscreen></iframe>
            </div>
          </ol-dialog>`
        );
        dialog = document.getElementById('mk-preview');
        dialog.querySelector('.mk-preview-close').addEventListener('click', () => {
            dialog.open = false;
        });
        // Stop the reader (and any audio) when the dialog closes
        dialog.addEventListener('ol-after-close', () => {
            dialog.querySelector('iframe').src = 'about:blank';
        });
    }
    return dialog;
}

/**
 * @param {string} ocaid
 * @param {object} [opts]
 * @param {string} [opts.page] - leaf number to open at
 * @param {string} [opts.pageLabel] - printed page number to open at (instead of page)
 * @param {string} [opts.query] - search inside the book for this
 * @param {string} [opts.text] - BookReader text-highlight spec, as in archive.org's ?text= links
 */
function openPreview(ocaid, { page, pageLabel, query, text } = {}) {
    const dialog = getPreviewDialog();
    const pagePath = page ? `/page/n${encodeURIComponent(page)}` : pageLabel ? `/page/${encodeURIComponent(pageLabel)}` : '';
    const path = `${encodeURIComponent(ocaid)}${pagePath}`;
    const params = new URLSearchParams();
    if (query) params.set('q', query);
    if (text) params.set('text', text);
    const extra = params.size ? `&${params}` : '';
    dialog.querySelector('iframe').src = `https://archive.org/details/${path}?view=theater&wrapper=false${extra}`;
    dialog.querySelector('.mk-preview-ia').href = `https://archive.org/details/${path}?ref=ol${extra}`;

    const banner = dialog.querySelector('.mk-preview-banner');
    const other = previewEditions.get(ocaid);
    banner.hidden = !other;
    if (other) banner.innerHTML = `${ICON_EYE}<span>Preview from ${renderEditionLink(other)}</span>`;
    dialog.open = true;
}

document.addEventListener('click', event => {
    const trigger = event.target.closest('a[data-mk-preview]');
    if (!trigger || event.ctrlKey || event.metaKey || event.shiftKey || event.button !== 0) return;
    event.preventDefault();
    openPreview(trigger.dataset.mkPreview, { page: trigger.dataset.page, pageLabel: trigger.dataset.pageLabel });
});

document.addEventListener('submit', event => {
    const form = event.target.closest('form.mk-search-inside[data-mk-preview]');
    if (!form) return;
    event.preventDefault();
    const query = form.querySelector('input[name="q"]').value.trim();
    openPreview(form.dataset.mkPreview, { query: query || undefined });
});

/**
 * @param {string|undefined} ocaid
 * @param {string} access
 * @param {'available'|'waitlist'|'unavailable'} [loan] - live loan status, for access 'borrow'
 */
function renderPrimaryAction(ocaid, access, loan) {
    if (access === 'public') return `<a class="mk-btn mk-btn--primary" href="https://archive.org/details/${esc(ocaid)}?ref=ol&view=theater">Read</a>`;
    if (access === 'borrow' && loan === 'available') return `<a class="mk-btn mk-btn--primary" href="${OL}/borrow/ia/${esc(ocaid)}?ref=ol">Borrow</a>`;
    if (access === 'borrow' && loan === 'waitlist')
        return `<a class="mk-btn mk-btn--primary" href="https://archive.org/details/${esc(ocaid)}?ref=ol">Join waitlist</a>`;
    if (access === 'borrow') return '<span class="mk-btn mk-btn--muted">Checked out</span>';
    return '<span class="mk-btn mk-btn--muted">Not in library</span>';
}

/**
 * How thick to draw the cover's page block, in px: in proportion to its pages, capped so a
 * doorstop doesn't swamp the cover.
 * @param {number} pages
 */
function measureThickness(pages) {
    return Math.round(Math.min(36, 2 + pages / 24));
}

/** @param {any} data - from loadBook */
function renderPage(data) {
    const { work, edition, editions, editionCount, solr, authors, series, coverId, coverSize } = data;
    const title = edition.title || work.title || '';
    const subtitle = edition.subtitle || '';
    const cover = coverUrl(coverId);
    const firstYear = solr.first_publish_year || extractYear(work.first_publish_date) || extractYear(edition.publish_date);
    const subjects = work.subjects || [];
    const ocaid = edition.ocaid;
    const pages = edition.number_of_pages || solr.number_of_pages_median;

    document.title = `${title} | Open Library (mockup)`;

    const meta = [
        firstYear && `First published ${esc(firstYear)}`,
        editionCount && `${editionCount} edition${editionCount === 1 ? '' : 's'}`,
        solr.number_of_pages_median && `${solr.number_of_pages_median} pages`
    ]
        .filter(Boolean)
        .join(' · ');

    const stats = [
        solr.ratings_count && renderRating(solr),
        solr.want_to_read_count && `${solr.want_to_read_count.toLocaleString()} want to read`,
        solr.currently_reading_count && `${solr.currently_reading_count.toLocaleString()} reading`,
        solr.already_read_count && `${solr.already_read_count.toLocaleString()} have read`
    ]
        .filter(Boolean)
        .map(s => `<span>${s}</span>`)
        .join('');

    root.innerHTML = `
      <div class="mk-hero">
        <div class="mk-cover">
          <div class="mk-cover-frame"${cover && pages ? ` style="--mk-thickness: ${measureThickness(pages)}px"` : ''}>
            ${
                cover
                    ? `<img class="mk-skel" src="${esc(cover)}"${coverSize ? ` width="${coverSize.width}" height="${coverSize.height}"` : ''} alt="Cover of ${esc(title)}">`
                    : '<div class="mk-nocover">No cover</div>'
            }
            ${cover && pages ? '<div class="mk-cover-pages" aria-hidden="true"></div><div class="mk-cover-pages mk-cover-pages--bottom" aria-hidden="true"></div>' : ''}
          </div>
          ${ocaid ? renderSearchInside(ocaid) : ''}
          <div class="mk-peek-slot"></div>
        </div>
        <div>
          ${
              series.length
                  ? `
            <div class="mk-series">${series.map(s => `<a href="${OL}${esc(s.key)}">${esc(s.name)}${s.position ? `: Book ${esc(s.position)}` : ''}</a>`).join('<span aria-hidden="true"> · </span>')}</div>`
                  : ''
          }
          <h1>${esc(title)}</h1>
          ${subtitle ? `<p class="mk-subtitle">${esc(subtitle)}</p>` : ''}
          ${authors.length ? `<p class="mk-byline">by ${authors.map(a => `<a href="${OL}${esc(a.key)}">${esc(a.name)}</a>`).join(', ')}</p>` : ''}
          ${meta ? `<div class="mk-meta">${meta}</div>` : ''}
          ${stats ? `<div class="mk-stats">${stats}</div>` : ''}
          <div class="mk-rankings-slot"></div>
          <div class="mk-actions">
            <span class="mk-action-primary">${ocaid ? '<span class="mk-btn mk-btn--muted mk-skel">&nbsp;</span>' : renderPrimaryAction(null, 'none')}</span>
            <ol-shelf-button variant="split" work-key="${esc(work.key)}" book-title="${esc(title)}"${edition.key?.startsWith('/books/') ? ` edition-key="${esc(edition.key.split('/').pop())}"` : ''}></ol-shelf-button>
          </div>
          <div class="mk-blurb-slot" aria-busy="true">
            ${[100, 96, 98, 92, 60].map(w => `<div class="mk-skel mk-skel-line" style="width: ${w}%"></div>`).join('')}
          </div>
          <div class="mk-tags-slot"></div>
        </div>
      </div>

      <section class="mk-section mk-you" hidden></section>
      <section class="mk-section mk-toc-section" hidden></section>
      <section class="mk-section mk-rankings-section" hidden></section>
      <section class="mk-section mk-praise" hidden></section>
      <section class="mk-section mk-snippets" hidden></section>

      ${
          authors.length
              ? `
        <section class="mk-section mk-authors" aria-busy="true">
          <h2>About the author${authors.length > 1 ? 's' : ''}</h2>
          <div class="mk-author-grid">
            ${authors
                .slice(0, 3)
                .map(
                    () => `
              <div class="mk-author-card">
                <div class="mk-author-photo mk-skel"></div>
                <div class="mk-author-body">
                  <div class="mk-skel mk-skel-line" style="width: 45%; height: 18px"></div>
                  <div class="mk-skel mk-skel-line" style="width: 85%"></div>
                  <div class="mk-skel mk-skel-line" style="width: 60%"></div>
                </div>
              </div>`
                )
                .join('')}
          </div>
        </section>`
              : ''
      }

      ${
          subjects.length
              ? `
        <section class="mk-section">
          <h2>Subjects</h2>
          <ul class="mk-chips">
            ${subjects
                .slice(0, 30)
                .map(s => `<li><a href="${OL}/subjects/${encodeURIComponent(s.toLowerCase().replace(/\s+/g, '_'))}">${esc(s)}</a></li>`)
                .join('')}
          </ul>
        </section>`
              : ''
      }

      <section class="mk-section mk-timeline-section mk-context-section" hidden>
        <h2>Work in context</h2>
        <div class="mk-timeline-toolbar">
          <ul class="mk-timeline-legend"></ul>
        </div>
        <mk-timeline no-year-bars view-years="40"></mk-timeline>
      </section>

      <section class="mk-section mk-similar">
        <div class="mk-similar-head">
          <h2>Similar to this</h2>
          <ol-toggle class="mk-similar-readable" variant="button" size="small" label="Readable only" checked></ol-toggle>
        </div>
        <details class="mk-similar-debug"><summary>Debug</summary><div class="mk-similar-debug-body">Planning…</div></details>
        <div class="mk-similar-rows"><div class="mk-similar-books mk-skel"></div></div>
      </section>

      ${
          editions.length
              ? `
        <section class="mk-section mk-editions-section" data-view="${esc(getEditionsView())}">
          <h2>Editions</h2>
          <div class="mk-editions-toolbar">
            <ol-segmented-control value="${esc(getEditionsView())}" accessible-label="View as">
              <ol-segment value="grid"><ol-icon name="layout-grid"></ol-icon><span style="margin-left: 6px">Grid</span></ol-segment>
              <ol-segment value="list"><ol-icon name="list"></ol-icon><span style="margin-left: 6px">List</span></ol-segment>
              <ol-segment value="timeline"><ol-icon name="chart-column"></ol-icon><span style="margin-left: 6px">Timeline</span></ol-segment>
            </ol-segmented-control>
            <div class="mk-editions-menus">
              <div class="mk-editions-menu">
                <span aria-hidden="true">Sort by</span>
                <ol-menu-popover class="mk-editions-sort" label="Sort by" value="default" aria-label="Sort editions"
                                 items='[{"value": "default", "label": "Default"}, {"value": "new", "label": "Newest first"}, {"value": "old", "label": "Oldest first"}]'></ol-menu-popover>
              </div>
              <div class="mk-editions-menu">
                <span aria-hidden="true">Group by</span>
                <ol-menu-popover class="mk-editions-group" label="Group by" value="none" aria-label="Group editions"
                                 items='[{"value": "none", "label": "None"}, {"value": "language", "label": "Language"}, {"value": "cover", "label": "Has cover"}, {"value": "access", "label": "Ebook access"}]'></ol-menu-popover>
              </div>
            </div>
          </div>
          <div class="mk-editions-body"></div>
          <div class="mk-editions-timeline">
            <div class="mk-timeline-toolbar">
              <ol-menu-popover class="mk-timeline-color" label="Color by" value="cover" aria-label="Color editions by"
                               items='[{"value": "cover", "label": "Has cover"}, {"value": "language", "label": "Language"}, {"value": "access", "label": "Ebook access"}]'></ol-menu-popover>
              <ul class="mk-timeline-legend"></ul>
            </div>
            <mk-timeline></mk-timeline>
            <p class="mk-timeline-hint">Pinch or ctrl+scroll to zoom · drag or scroll sideways to pan</p>
          </div>
          <div class="mk-editions-independent" hidden></div>
        </section>`
              : ''
      }

      <footer class="mk-page-footer">
        <label><input type="checkbox" class="mk-use-mockup"${usesMockupEverywhere() ? ' checked' : ''}> Use this new book page for every book</label>
        <a href="${esc(classicHref(root.dataset.key))}">See the current book page</a>
      </footer>`;
}

/** Cookie that has the server send every work and edition page here (see code.py's view.GET). */
const MOCKUP_COOKIE = 'ol_mockup_book_page';

function usesMockupEverywhere() {
    return document.cookie.split('; ').includes(`${MOCKUP_COOKIE}=1`);
}

/** @param {boolean} on */
function setUsesMockupEverywhere(on) {
    document.cookie = `${MOCKUP_COOKIE}=${on ? '1' : ''}; path=/; max-age=${on ? 365 * 24 * 60 * 60 : 0}; SameSite=Lax`;
}

/**
 * The regular page for a work or edition, kept from redirecting back here. Leaves out ?v=, which
 * picks the mockup's variant here but a revision there.
 * @param {string} key
 */
function classicHref(key) {
    const params = new URLSearchParams(location.search);
    params.delete('v');
    const rest = params.toString();
    return `${key}?${rest ? `${rest}&` : ''}classic`;
}

const EDITIONS_VIEW_KEY = 'mk:editions-view';

/** @returns {'grid'|'list'|'timeline'} */
function getEditionsView() {
    try {
        const view = localStorage.getItem(EDITIONS_VIEW_KEY);
        return view === 'list' || view === 'timeline' ? view : 'grid';
    } catch {
        return 'grid';
    }
}

const HIDE_INDEPENDENT_KEY = 'mk:hide-independent';

/**
 * Whether to hide independently published editions; on unless turned off. Held here, as storage
 * can refuse to save it (e.g. full of cached editions).
 */
let hidingIndependent = (() => {
    try {
        return localStorage.getItem(HIDE_INDEPENDENT_KEY) !== '0';
    } catch {
        return true;
    }
})();

function hidesIndependent() {
    return hidingIndependent;
}

/** @param {boolean} on */
function setHidesIndependent(on) {
    hidingIndependent = on;
    try {
        localStorage.setItem(HIDE_INDEPENDENT_KEY, on ? '1' : '0');
    } catch {
        // storage disabled or full: the choice lasts until the page is left
    }
}

/** @param {{publishers?: string[]}} edition */
function isIndependentlyPublished(edition) {
    return Boolean(edition.publishers?.some(p => p.trim().toLowerCase() === 'independently published'));
}

/**
 * The editions to show, without independently published ones if they're hidden.
 * @template {{publishers?: string[]}} E
 * @param {E[]} editions
 * @returns {E[]}
 */
function filterEditions(editions) {
    return hidesIndependent() ? editions.filter(e => !isIndependentlyPublished(e)) : editions;
}

/**
 * A bar below the editions saying how many independently published editions are hidden (or
 * shown), with a button to flip it; only if the work has any.
 * @param {any} data - from loadBook
 */
async function setUpIndependentBar(data) {
    const section = root.querySelector('.mk-editions-section');
    const bar = section?.querySelector('.mk-editions-independent');
    if (!bar || !data.work.key?.startsWith('/works/')) return;
    const all = await fetchEditions(data.work.key).catch(() => []);
    const count = all.filter(isIndependentlyPublished).length;
    if (!count) return;
    const render = () => {
        const hidden = hidesIndependent();
        const noun = `${count.toLocaleString()} independently published edition${count === 1 ? '' : 's'}`;
        bar.innerHTML = `<span>${noun} ${hidden ? 'excluded' : 'shown'}</span><button type="button">${hidden ? 'Show' : 'Hide'}</button>`;
    };
    render();
    bar.hidden = false;
    bar.addEventListener('click', e => {
        if (!e.target.closest('button')) return;
        setHidesIndependent(!hidesIndependent());
        render();
        updateEditions(data);
        section.dispatchEvent(new Event('mk-editions-filter-change'));
    });
}

/** The editions' requested sort: '' for the default order. @returns {''|'new'|'old'} */
function getEditionsSort() {
    return root.querySelector('.mk-editions-section')?.dataset.sort || '';
}

/** What the editions are grouped by: '' for not at all. @returns {''|'language'|'cover'|'access'} */
function getEditionsGroup() {
    return root.querySelector('.mk-editions-section')?.dataset.group || '';
}

/** Editions per page in each view when they aren't grouped. */
const PAGE_SIZES = { grid: 24, list: 50 };
/** A list group's rows shown at first, and added by each "Show more". */
const GROUP_ROWS = 50;

/**
 * @typedef {object} EditionGroup
 * @property {string} key - the grouping and the label, e.g. "language:French", for its collapse state
 * @property {string} label
 * @property {import('./services/editions.js').SlimEdition[]} editions
 */

/** What the editions section is showing; rendered from by renderEditionsGridView/ListView. */
const editionsShown = {
    /** @type {import('./services/editions.js').SlimEdition[]} in order, filtered */
    editions: [],
    /** @type {EditionGroup[] | null} null when not grouped */
    groups: null,
    currentKey: '',
    pages: { grid: 1, list: 1 },
    /** @type {Set<string>} EditionGroup keys; kept across regroupings */
    collapsed: new Set(),
    /** Counts updates, so a slow earlier one can't overwrite a later one */
    version: 0
};

/**
 * Every edition of the work search knows about (up to 5000), in the requested order. The default
 * order keeps the page's first batch (editions.json's order) on top, so page 1 doesn't reshuffle
 * when the rest arrive.
 * @param {any} data - from loadBook
 * @param {''|'new'|'old'} sort
 */
async function fetchAllEditions(data, sort) {
    const firstBatch = data.editions.map(slimEdition);
    if (!data.work.key?.startsWith('/works/')) return firstBatch;
    const all = await fetchEditions(data.work.key, sort);
    if (sort) return all;
    const byKey = new Map(all.map(e => [e.key, e]));
    const firstKeys = new Set(firstBatch.map(e => e.key));
    return [...firstBatch.map(e => byKey.get(e.key) || e), ...all.filter(e => !firstKeys.has(e.key))];
}

/**
 * Split editions into the "Group by" menu's groups, using the same buckets as the timeline's
 * "Color by": largest first, the catch-alls ("No cover", "Other languages", "No ebook"...) last.
 * @param {import('./services/editions.js').SlimEdition[]} editions - in the order each group keeps
 * @param {'language'|'cover'|'access'} by
 * @param {string} workKey
 * @returns {Promise<EditionGroup[]>}
 */
async function groupEditions(editions, by, workKey) {
    const { groupOf, legend } = await bucketEditions(by, editions, workKey);
    const catchAll = new Set(legend.filter(l => l.catchAll).map(l => l.label));
    const groups = new Map();
    for (const e of editions) {
        const label = groupOf(e);
        if (!groups.has(label)) groups.set(label, []);
        groups.get(label).push(e);
    }
    return [...groups]
        .map(([label, eds]) => ({ key: `${by}:${label}`, label, editions: eds }))
        .sort((a, b) => catchAll.has(a.label) - catchAll.has(b.label) || b.editions.length - a.editions.length);
}

/**
 * Re-render the editions for the current sort, grouping and filter, back on page 1. Ungrouped in
 * the default order, the page's first batch shows at once while the full list loads.
 * @param {any} data - from loadBook
 */
async function updateEditions(data) {
    const section = root.querySelector('.mk-editions-section');
    const sort = getEditionsSort();
    const group = getEditionsGroup();
    const version = ++editionsShown.version;
    section.querySelector('.mk-editions-sort').value = sort || 'default';
    section.querySelector('.mk-editions-group').value = group || 'none';
    section.querySelectorAll('.mk-sort-btn').forEach(b => {
        b.dataset.sort = sort;
    });
    const firstBatch = data.editions.map(slimEdition);
    if (!sort && !group) showEditions(filterEditions(firstBatch), null, data.edition.key);
    section.setAttribute('aria-busy', 'true');
    let editions;
    try {
        editions = filterEditions(await fetchAllEditions(data, sort));
    } catch (e) {
        console.warn('loading editions failed', e);
        editions = filterEditions(firstBatch);
    }
    const groups = group ? await groupEditions(editions, group, data.work.key) : null;
    if (version !== editionsShown.version) return;
    section.removeAttribute('aria-busy');
    showEditions(editions, groups, data.edition.key);
}

/**
 * Render both views from page 1.
 * @param {import('./services/editions.js').SlimEdition[]} editions
 * @param {EditionGroup[] | null} groups
 * @param {string} currentKey
 */
function showEditions(editions, groups, currentKey) {
    Object.assign(editionsShown, { editions, groups, currentKey, pages: { grid: 1, list: 1 } });
    root.querySelector('.mk-editions-body').innerHTML = `
      <div class="mk-editions-grid-view">${renderEditionsGridView()}</div>
      <div class="mk-editions-list-view">${renderEditionsListView()}</div>`;
}

/**
 * The editions on the view's current page.
 * @param {'grid'|'list'} view
 */
function pageOfEditions(view) {
    const size = PAGE_SIZES[view];
    const start = (editionsShown.pages[view] - 1) * size;
    return editionsShown.editions.slice(start, start + size);
}

/**
 * A pager for the view, if its editions run to more than a page.
 * @param {'grid'|'list'} view
 */
function renderPager(view) {
    const pages = Math.ceil(editionsShown.editions.length / PAGE_SIZES[view]);
    if (pages < 2) return '';
    return `<ol-pagination class="mk-editions-pager" data-view="${view}" size="small" total-pages="${pages}" current-page="${editionsShown.pages[view]}" label-pagination="Editions pages"></ol-pagination>`;
}

/**
 * A group's collapse button: chevron, label and count.
 * @param {EditionGroup} group
 */
function renderGroupToggle(group) {
    const expanded = !editionsShown.collapsed.has(group.key);
    return `
      <button type="button" class="mk-ed-group-toggle" aria-expanded="${expanded}" data-group-key="${esc(group.key)}">
        <ol-icon name="chevron-down"></ol-icon>
        <span>${esc(group.label)}</span>
        <span class="mk-ed-group-count">· ${group.editions.length.toLocaleString()}</span>
      </button>`;
}

/** @param {EditionGroup} group */
function groupClass(group) {
    return `mk-ed-group${editionsShown.collapsed.has(group.key) ? ' mk-collapsed' : ''}`;
}

/** The grid view: a page of cards and a pager, or a carousel per group. */
function renderEditionsGridView() {
    const { groups, currentKey } = editionsShown;
    if (!groups) return renderEditionsGrid(pageOfEditions('grid'), currentKey) + renderPager('grid');
    return groups
        .map(
            g => `
      <section class="${groupClass(g)}" data-group-key="${esc(g.key)}">
        <h3 class="mk-ed-group-head">${renderGroupToggle(g)}</h3>
        <ol-carousel class="mk-editions-carousel" label="${esc(g.label)} editions" gap="20" breakpoints='[[360, 2], [540, 3], [720, 4], [900, 5], [null, 6]]'>
          ${g.editions.map(e => `<div class="mk-ed-card${e.key === currentKey ? ' mk-current' : ''}">${renderEditionCard(e)}</div>`).join('')}
        </ol-carousel>
      </section>`
        )
        .join('');
}

/** The list view: a page of rows and a pager, or each group's first rows under its heading. */
function renderEditionsListView() {
    const { groups, currentKey } = editionsShown;
    if (!groups)
        return (
            renderEditionsTable(
                `<tbody>${pageOfEditions('list')
                    .map(e => renderEditionRow(e, currentKey))
                    .join('')}</tbody>`
            ) + renderPager('list')
        );
    return renderEditionsTable(
        groups
            .map(
                g => `
          <tbody class="${groupClass(g)}" data-group-key="${esc(g.key)}">
            <tr class="mk-ed-group-head"><th colspan="7">${renderGroupToggle(g)}</th></tr>
            ${g.editions
                .slice(0, GROUP_ROWS)
                .map(e => renderEditionRow(e, currentKey))
                .join('')}
            ${renderMoreRow(g, GROUP_ROWS)}
          </tbody>`
            )
            .join('')
    );
}

/**
 * The "Show more" row under a list group's shown rows; nothing once they're all shown.
 * @param {EditionGroup} group
 * @param {number} shown
 */
function renderMoreRow(group, shown) {
    const left = group.editions.length - shown;
    if (left <= 0) return '';
    return `
      <tr class="mk-ed-more-row"><td colspan="7">
        <button type="button" class="mk-ed-more" data-shown="${shown}">Show ${Math.min(left, GROUP_ROWS).toLocaleString()} more</button>
        <span>${shown.toLocaleString()} of ${group.editions.length.toLocaleString()} shown</span>
      </td></tr>`;
}

/**
 * Wire up the editions' menus, pager, group headings and "Show more", and render them.
 * @param {any} data - from loadBook
 */
function setUpEditions(data) {
    const section = root.querySelector('.mk-editions-section');
    if (!section) return;
    section.querySelector('.mk-editions-sort').addEventListener('ol-menu-popover-select', e => {
        const sort = e.detail.value === 'default' ? '' : e.detail.value;
        if (sort === getEditionsSort()) return;
        section.dataset.sort = sort;
        updateEditions(data);
    });
    section.querySelector('.mk-editions-group').addEventListener('ol-menu-popover-select', e => {
        const group = e.detail.value === 'none' ? '' : e.detail.value;
        if (group === getEditionsGroup()) return;
        section.dataset.group = group;
        updateEditions(data);
    });
    section.addEventListener('ol-pagination-change', e => {
        e.preventDefault();
        const view = e.target.dataset.view;
        editionsShown.pages[view] = e.detail.page;
        const viewEl = section.querySelector(`.mk-editions-${view}-view`);
        viewEl.innerHTML = view === 'grid' ? renderEditionsGridView() : renderEditionsListView();
        if (viewEl.getBoundingClientRect().top < 0) viewEl.scrollIntoView();
    });
    section.addEventListener('click', e => {
        // The table's Published header cycles newest → oldest → default
        const sortBtn = e.target.closest('.mk-sort-btn');
        if (sortBtn) {
            section.dataset.sort = { '': 'new', new: 'old', old: '' }[getEditionsSort()];
            updateEditions(data);
            return;
        }
        const toggle = e.target.closest('.mk-ed-group-toggle');
        if (toggle) {
            toggleEditionGroup(section, toggle.dataset.groupKey);
            return;
        }
        const more = e.target.closest('.mk-ed-more');
        if (more) showMoreRows(more);
    });
    updateEditions(data);
}

/**
 * Collapse or expand a group in both views.
 * @param {HTMLElement} section
 * @param {string} key
 */
function toggleEditionGroup(section, key) {
    const collapsed = !editionsShown.collapsed.delete(key);
    if (collapsed) editionsShown.collapsed.add(key);
    section.querySelectorAll('.mk-ed-group').forEach(g => {
        if (g.dataset.groupKey === key) g.classList.toggle('mk-collapsed', collapsed);
    });
    section.querySelectorAll('.mk-ed-group-toggle').forEach(b => {
        if (b.dataset.groupKey === key) b.setAttribute('aria-expanded', String(!collapsed));
    });
}

/**
 * Add the next rows of a list group, moving focus to the next "Show more" if there's still one.
 * @param {HTMLElement} button
 */
function showMoreRows(button) {
    const tbody = button.closest('tbody');
    const group = editionsShown.groups?.find(g => g.key === tbody.dataset.groupKey);
    if (!group) return;
    const shown = Number(button.dataset.shown);
    const rows = group.editions.slice(shown, shown + GROUP_ROWS).map(e => renderEditionRow(e, editionsShown.currentKey));
    const moreRow = button.closest('tr');
    moreRow.insertAdjacentHTML('beforebegin', rows.join(''));
    moreRow.outerHTML = renderMoreRow(group, shown + rows.length);
    tbody.querySelector('.mk-ed-more')?.focus();
}

/** Switch the editions section between views when the toggle changes, remembering the choice. */
function setUpEditionsToggle() {
    const section = root.querySelector('.mk-editions-section');
    section?.querySelector('ol-segmented-control').addEventListener('ol-segmented-control-change', e => {
        section.dataset.view = e.detail.value;
        try {
            localStorage.setItem(EDITIONS_VIEW_KEY, e.detail.value);
        } catch {
            // storage disabled
        }
    });
}

/** @param {import('./services/editions.js').SlimEdition[]} editions @param {string} currentKey */
function renderEditionsGrid(editions, currentKey) {
    return `
      <ul class="mk-editions">
        ${editions.map(e => `<li class="mk-ed-card${e.key === currentKey ? ' mk-current' : ''}">${renderEditionCard(e)}</li>`).join('')}
      </ul>`;
}

/** A grid card's link: cover, title, date and publishers. @param {import('./services/editions.js').SlimEdition} e */
function renderEditionCard(e) {
    const c = coverUrl(e.cover, 'M');
    const sub = [e.publish_date, (e.publishers || []).join(', ')].filter(Boolean).join(' · ');
    return `
      <a href="${esc(mockupHref(e.key))}">
        <div class="mk-ed-cover">${c ? `<img ${renderCoverSrc(e.cover, 'M')} alt="" loading="lazy">` : '<div class="mk-nocover"></div>'}</div>
        <div>${esc(e.title)}</div>
        <div class="mk-ed-meta">${esc(sub)}</div>
      </a>`;
}

/** MARC (ISO 639-2/B) codes that differ from the ISO 639-2/T codes Intl knows. */
const MARC_TO_ISO = {
    fre: 'fra',
    ger: 'deu',
    chi: 'zho',
    dut: 'nld',
    cze: 'ces',
    gre: 'ell',
    per: 'fas',
    rum: 'ron',
    slo: 'slk',
    wel: 'cym',
    arm: 'hye',
    baq: 'eus',
    bur: 'mya',
    geo: 'kat',
    ice: 'isl',
    mac: 'mkd',
    mao: 'mri',
    may: 'msa',
    alb: 'sqi',
    tib: 'bod'
};
const languageNames = new Intl.DisplayNames([navigator.language || 'en'], { type: 'language', fallback: 'code' });

/** @param {string} key - e.g. /languages/fre */
function languageName(key) {
    const code = key.split('/').pop();
    try {
        return languageNames.of(MARC_TO_ISO[code] || code);
    } catch {
        return code;
    }
}

/**
 * The editions table, with its column headers once above every body.
 * @param {string} tbodies - the table's <tbody> elements
 */
function renderEditionsTable(tbodies) {
    const sort = getEditionsSort();
    return `
      <div class="mk-editions-table-wrap">
        <table class="mk-editions-table no-table-collapse">
          <thead>
            <tr><th></th><th>Title</th><th aria-sort="${{ new: 'descending', old: 'ascending' }[sort] || 'none'}"><button type="button" class="mk-sort-btn" data-sort="${sort}">Published</button></th><th>Publisher</th><th>Language</th><th>ISBN</th><th></th></tr>
          </thead>
          ${tbodies}
        </table>
      </div>`;
}

/** @param {import('./services/editions.js').SlimEdition} e @param {string} currentKey */
function renderEditionRow(e, currentKey) {
    const c = coverUrl(e.cover, 'S');
    const langs = (e.languages || []).map(languageName).join(', ');
    return `
      <tr class="${e.key === currentKey ? 'mk-current' : ''}">
        <td class="mk-ed-thumb"><div>${c ? `<img ${renderCoverSrc(e.cover, 'S')} alt="" loading="lazy">` : '<div class="mk-nocover"></div>'}</div></td>
        <td class="mk-ed-title">
          <a href="${esc(mockupHref(e.key))}">${esc(e.title)}</a>${e.subtitle ? `<div class="mk-ed-meta">${esc(e.subtitle)}</div>` : ''}
          <div class="mk-ed-summary">${esc([e.publish_date, (e.publishers || [])[0], langs].filter(Boolean).join(' · '))}</div>
        </td>
        <td class="mk-ed-col">${esc(e.publish_date || '')}</td>
        <td class="mk-ed-col">${esc((e.publishers || []).join(', '))}</td>
        <td class="mk-ed-col">${esc(langs)}</td>
        <td class="mk-ed-col mk-ed-isbn">${esc(e.isbn || '')}</td>
        <td class="mk-ed-action">${e.ocaid ? `<a class="mk-ed-scan" href="https://archive.org/details/${esc(e.ocaid)}?ref=ol" data-mk-preview="${esc(e.ocaid)}" title="Preview this edition">${ICON_EYE}</a>` : ''}</td>
      </tr>`;
}

/**
 * A link to another edition, named by its year and publisher when known, e.g. "the 2011, Penguin edition".
 * @param {{key: string, publish_date?: string, publishers?: string[]}} ed
 */
function renderEditionLink(ed) {
    const label = [extractYear(ed.publish_date), (ed.publishers || [])[0]].filter(Boolean).join(', ');
    return `${label ? 'the ' : ''}<a href="${esc(mockupHref(ed.key))}">${label ? `${esc(label)} edition` : 'another edition'}</a>`;
}

/**
 * Fill in the description from the description service; says where it came from when it isn't
 * the edition being shown.
 * @param {any} work @param {any} edition
 * @returns {Promise<import('./services/descriptions.js').BestDescription|null>}
 */
async function renderDescription(work, edition) {
    const best = await fetchBestDescription(work, edition).catch(e => {
        console.warn('description failed', e);
        return null;
    });
    const note = best?.source === 'other-edition' ? `<p class="mk-blurb-source">From ${renderEditionLink(best.from)}</p>` : '';
    showDescription(best?.text, note);
    return best;
}

/**
 * @param {string|undefined} text - markdown; clears the slot when empty
 * @param {string} note - HTML saying where it's from, if not the edition shown
 */
function showDescription(text, note) {
    const slot = root.querySelector('.mk-blurb-slot');
    slot.removeAttribute('aria-busy');
    if (!text) {
        slot.innerHTML = '';
        return;
    }
    slot.innerHTML = `<ol-read-more class="mk-blurb" max-height="180px" style="min-height: 221px">${renderMarkdown(text)}${note}</ol-read-more>`;
    setUpReadMoreFade(slot.querySelector('ol-read-more'));
}

/**
 * Make a "Show more" button toggle extra content, turning into a "Show less" that sticks to the
 * bottom of the screen (book_v1.css) while expanded.
 * @param {HTMLElement} button - starts collapsed, with aria-expanded="false"
 * @param {(expanded: boolean) => void} apply - show or hide the extra content, and relabel the button
 */
function setUpShowMore(button, apply) {
    button.addEventListener('click', () => {
        const top = button.getBoundingClientRect().top;
        const expanded = button.getAttribute('aria-expanded') !== 'true';
        button.setAttribute('aria-expanded', String(expanded));
        apply(expanded);
        // Collapsing pulls the button up out of view; scroll with it so it stays under the pointer
        // (scroll anchoring can't: it never anchors to a sticky element, and the content in view vanishes)
        if (!expanded) window.scrollBy({ top: button.getBoundingClientRect().top - top, behavior: 'instant' });
    });
}

/**
 * Dewey classes that only hold fiction: the fiction of a literature (American, English, German,
 * French, Italian, Spanish, Portuguese, Russian, Chinese, Japanese, Korean), and the "[Fic]"
 * libraries file children's novels under.
 */
const FICTION_DDC = ['813', '823', '833', '843', '853', '863', '869.3', '891.73', '895.13', '895.63', '895.73', '[fic', 'fic'];
/** Library of Congress PZ (fiction in English, and juvenile belles lettres), as lcc_sort writes it. */
const FICTION_LCC = 'PZ-';

/**
 * Whether a work is fiction, as far as the catalogue can tell. Few works carry the fiction or
 * nonfiction tag yet, so a genre (only given to fiction) or a fiction-only class counts too; an
 * explicit Nonfiction tag wins over both.
 * @param {import('./services/tags.js').WorkTags} tags
 * @param {any} solr - the work's search doc, with ddc_sort and lcc_sort
 */
function isFiction(tags, solr) {
    const forms = tags.literaryForms.map(t => t.name.toLowerCase());
    if (forms.includes('nonfiction')) return false;
    const ddc = (solr.ddc_sort || '').toLowerCase();
    return (
        forms.includes('fiction') ||
        tags.genres.length > 0 ||
        tags.subgenres.length > 0 ||
        FICTION_DDC.some(prefix => ddc.startsWith(prefix)) ||
        (solr.lcc_sort || '').startsWith(FICTION_LCC)
    );
}

/** TOCs longer than this are collapsed to their first TOC_PEEK entries. */
const TOC_COLLAPSE_AT = 14;
const TOC_PEEK = 10;

/**
 * Fill in the "Inside this book" section from the edition's table of contents, or one borrowed
 * from another edition in the same language (saying so); stays hidden when there's none. Fiction's
 * chapter list says little about what's inside, so it's shown only when its entries have their own
 * authors, as in an anthology.
 * @param {any} work @param {any} edition
 * @param {any} solr - the work's search doc
 * @returns {Promise<import('./services/toc.js').TocEntry[]|null>} Open Library's TOC, if it has one
 */
async function renderToc(work, edition, solr) {
    const [tags, toc] = await Promise.all([
        fetchWorkTags(work).catch(() => ({ literaryForms: [], genres: [], subgenres: [] })),
        fetchBestToc(work, edition).catch(e => {
            console.warn('toc failed', e);
            return null;
        })
    ]);
    if (!toc) return null;
    if (isFiction(tags, solr) && !toc.entries.some(e => e.authors?.length)) return toc.entries;
    // Page numbers only match the scan of the edition they were written for
    const ocaid = toc.source === 'edition' ? edition.ocaid : toc.from.ocaid;
    const note = toc.source === 'other-edition' ? `<p class="mk-blurb-source mk-toc-source">From ${renderEditionLink(toc.from)}</p>` : '';
    showToc(toc.entries, ocaid, note);
    return toc.entries;
}

/**
 * @param {import('./services/toc.js').TocEntry[]} entries
 * @param {string|undefined} ocaid - the scan the page numbers are of
 * @param {string} note - HTML saying where it's from, if not the edition shown
 */
function showToc(entries, ocaid, note) {
    const section = root.querySelector('.mk-toc-section');
    const minLevel = Math.min(...entries.map(e => e.level));
    const collapsed = entries.length > TOC_COLLAPSE_AT;
    section.innerHTML = `
      <h2>Inside this book</h2>
      ${note}
      <div class="mk-toc-body">
      <ol class="mk-toc">
        ${entries
            .map((e, i) => {
                const next = entries[i + 1];
                return renderTocEntry(e, e.level - minLevel, Boolean(next && next.level > e.level), ocaid, collapsed && i >= TOC_PEEK);
            })
            .join('')}
      </ol>
      ${collapsed ? `<button type="button" class="mk-show-more" aria-expanded="false">${renderTocMoreLabel(entries.length)}</button>` : ''}
      </div>`;
    section.hidden = false;
    const button = section.querySelector('.mk-show-more');
    if (button) {
        setUpShowMore(button, expanded => {
            section.querySelectorAll('.mk-toc-entry').forEach((li, i) => (li.hidden = !expanded && i >= TOC_PEEK));
            button.textContent = expanded ? 'Show less' : renderTocMoreLabel(entries.length);
        });
    }
}

/**
 * @param {import('./services/toc.js').TocEntry} e
 * @param {number} depth - nesting below the TOC's shallowest level
 * @param {boolean} isParent - followed by deeper entries, so it heads a part
 * @param {string|null} ocaid - scan to open at the entry's page, if its page numbers belong to it
 * @param {boolean} hidden - beyond the collapsed TOC's peek
 */
function renderTocEntry(e, depth, isParent, ocaid, hidden) {
    const label = e.label && e.title ? e.label.replace(/[.:]$/, '') : '';
    const title = e.title || e.label || '';
    const page = e.pagenum ? `<span class="mk-toc-page" aria-label="Page ${esc(e.pagenum)}">${esc(e.pagenum)}</span>` : '';
    // As on the site's own TOC, an entry with a printed page number opens the scan there
    const line =
        ocaid && /^\d+$/.test(e.pagenum || '')
            ? `<a class="mk-toc-line" href="https://archive.org/details/${esc(ocaid)}/page/${esc(e.pagenum)}?ref=ol" data-mk-preview="${esc(ocaid)}" data-page-label="${esc(e.pagenum)}">`
            : '<div class="mk-toc-line">';
    const authors = e.authors?.length
        ? `<div class="mk-toc-authors">by ${e.authors.map(a => (a.author?.key ? `<a href="${OL}${esc(a.author.key)}">${esc(a.name)}</a>` : esc(a.name))).join(', ')}</div>`
        : '';
    return `
        <li class="mk-toc-entry${isParent ? ' mk-toc-part' : ''}${/^\d+$/.test(label) ? ' mk-toc-numbered' : ''}" style="--depth: ${depth}"${hidden ? ' hidden' : ''}>
          ${line}
            ${label ? `<span class="mk-toc-label">${esc(label)}</span>` : ''}
            <span class="mk-toc-title">${esc(title)}</span>
            ${page ? `<span class="mk-toc-dots" aria-hidden="true"></span>${page}` : ''}
          ${line.startsWith('<a') ? '</a>' : '</div>'}
          ${e.subtitle ? `<div class="mk-toc-subtitle">${esc(e.subtitle)}</div>` : ''}
          ${authors}
          ${e.description ? `<p class="mk-toc-desc">${esc(e.description)}</p>` : ''}
        </li>`;
}

/** @param {number} count - entries in the whole TOC */
const renderTocMoreLabel = count => `Show all ${count} entries`;

/**
 * The component fades with a solid colour, which can't match the gradient page background, so
 * fade with a mask instead (.mk-clamped); that needs to know when the content is clamped, which is
 * internal state the component doesn't reflect.
 * @param {any} readMore - an <ol-read-more>
 */
function setUpReadMoreFade(readMore) {
    const syncClamped = async () => {
        await readMore.updateComplete;
        readMore.classList.toggle('mk-clamped', !readMore._expanded && !readMore._unnecessary);
    };
    readMore.addEventListener('click', syncClamped);
    customElements.whenDefined('ol-read-more').then(() => requestAnimationFrame(syncClamped));
}

/** @param {import('./services/praise.js').PraiseAuthor} a */
function renderPraisePerson(a) {
    const initials = a.name
        .split(/\s+/)
        .map(w => w[0])
        .slice(0, 2)
        .join('');
    const name = a.author?.key ? `<a href="${OL}${esc(a.author.key)}">${esc(a.name)}</a>` : esc(a.name);
    return `
      <div class="mk-praise-person"${a.author?.key ? ` data-author-key="${esc(a.author.key)}"` : ''}>
        <div class="mk-praise-photo mk-author-initials" aria-hidden="true">${esc(initials)}</div>
        <div>
          <span class="mk-praise-who">${name}</span>
          <span class="mk-praise-cred">${a.description ? renderInlineMarkdown(a.description) : ''}</span>
        </div>
      </div>`;
}

/** @param {import('./services/praise.js').Praise} p */
function renderPraiseCard(p) {
    const source = p.source ? (p.source.url ? `<a href="${esc(p.source.url)}" rel="noopener">${esc(p.source.name)}</a>` : esc(p.source.name)) : '';
    const year = p.date ? extractYear(p.date) : '';
    return `
      <figure class="mk-praise-card mk-praise-card--${esc(p.kind || 'blurb')}">
        <figcaption>
          ${(p.authors || []).map(renderPraisePerson).join('')}
          ${source || year ? `<span class="mk-praise-source">${[source, esc(year || '')].filter(Boolean).join(', ')}</span>` : ''}
        </figcaption>
        <blockquote>${p.quotes.map(q => `<p>${renderInlineMarkdown(q)}</p>`).join('')}</blockquote>
        ${p.link ? `<a class="mk-praise-link" href="${esc(p.link)}" rel="noopener">Read the full review</a>` : ''}
      </figure>`;
}

/**
 * Fill in each linked person's photo and byline from their Open Library author record.
 * A credential given in the praise itself wins over the byline.
 * @param {HTMLElement} section
 */
async function renderPraisePeople(section) {
    for (const el of section.querySelectorAll('.mk-praise-person[data-author-key]')) {
        const profile = await getJSON(`${OL}${el.dataset.authorKey}.json`)
            .then(author => fetchAuthorProfile(author))
            .catch(e => {
                console.warn('praise author failed', el.dataset.authorKey, e);
                return null;
            });
        if (!profile) continue;
        if (profile.photo) el.querySelector('.mk-praise-photo').outerHTML = `<img class="mk-praise-photo" src="${esc(profile.photo)}" alt="" loading="lazy">`;
        const cred = el.querySelector('.mk-praise-cred');
        if (!cred.textContent && profile.byline) cred.textContent = capitalize(profile.byline);
    }
}

/** @param {any} work */
async function renderSnippets(work) {
    const snippets = await fetchSnippets(work).catch(e => {
        console.warn('snippets failed', e);
        return [];
    });
    if (!snippets.length) return;
    const section = root.querySelector('.mk-snippets');
    section.innerHTML = `
      <h2>Popular passages</h2>
      <ol-carousel class="mk-snippets-carousel" label="Popular passages" gap="24" peek="0" show-indicators no-drag
                   breakpoints='[[560, 1], [900, 2], [null, 3]]'>
        ${packSnippetColumns(snippets)
            .map(col => `<div class="mk-snippet-col">${col.map(renderSnippet).join('')}</div>`)
            .join('')}
      </ol-carousel>`;
    section.hidden = false;
    for (const fig of section.querySelectorAll('.mk-snippet[data-link]')) {
        const target = parseScanLink(fig.dataset.link);
        if (target) renderSnippetFind(fig, fig.dataset.link, () => openPreview(target.ocaid, target));
    }
}

/** @param {any} sn */
function renderSnippet(sn) {
    const caption = [sn.page && `p. ${esc(sn.page)}`, sn.count && `${sn.count.toLocaleString()} readers`].filter(Boolean).join(' · ');
    return `
          <figure class="mk-snippet" data-text="${esc(sn.text)}"${sn.link ? ` data-link="${esc(sn.link)}"` : ''}>
            <blockquote><mark>${esc(sn.text)}</mark></blockquote>
            ${caption ? `<figcaption>${caption}</figcaption>` : ''}
          </figure>`;
}

/** Characters' worth of height a passage card takes beyond its text: padding, caption and link. */
const SNIPPET_CARD_CHARS = 150;
/** Characters' worth of height a column of passages fills before starting the next: about 500px. */
const SNIPPET_COLUMN_CHARS = 680;
/**
 * Stack passages into carousel columns so short ones share a column: each goes in the first
 * column with room for it, so the order is kept but for short ones moving up to fill gaps.
 * @param {{text: string}[]} snippets
 * @returns {any[][]}
 */
function packSnippetColumns(snippets) {
    const weigh = sn => sn.text.length + SNIPPET_CARD_CHARS;
    /** @type {{used: number, items: any[]}[]} */
    const cols = [];
    for (const sn of snippets) {
        let col = cols.find(c => c.used + weigh(sn) <= SNIPPET_COLUMN_CHARS);
        if (!col) cols.push((col = { used: 0, items: [] }));
        col.items.push(sn);
        col.used += weigh(sn);
    }
    return cols.map(c => c.items);
}

/**
 * An archive.org scan link, e.g. https://archive.org/details/<ocaid>/page/46?text=…
 * @param {string} url
 * @returns {{ocaid: string, pageLabel?: string, text?: string}|null}
 */
function parseScanLink(url) {
    const u = new URL(url);
    const m = u.hostname === 'archive.org' && u.pathname.match(/^\/details\/([^/]+)(?:\/page\/([^/]+))?/);
    if (!m) return null;
    return { ocaid: m[1], pageLabel: m[2], text: u.searchParams.get('text') || undefined };
}

/**
 * A "Find in book" link: a plain click opens the preview dialog, a modified one follows the link.
 * @param {HTMLElement} fig
 * @param {string} href - the passage on archive.org
 * @param {() => void} onClick
 */
function renderSnippetFind(fig, href, onClick) {
    fig.insertAdjacentHTML('beforeend', `<a class="mk-snippet-find" href="${esc(href)}" rel="noopener">${ICON_SEARCH} Find in book</a>`);
    fig.querySelector('.mk-snippet-find').addEventListener('click', e => {
        if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button !== 0) return;
        e.preventDefault();
        onClick();
    });
}

/**
 * A search phrase for finding a passage in the scan: its opening words.
 * @param {string} text
 */
function snippetQuery(text) {
    const words = text.replace(/[—–-]+/g, ' ').match(/[\p{L}\p{N}']+/gu) || [];
    return `"${words.slice(0, 7).join(' ')}"`;
}

/** Add "Find in book" to passages without a link of their own, searching the given scan. @param {string} ocaid */
function renderSnippetLinks(ocaid) {
    for (const fig of root.querySelectorAll('.mk-snippet:not([data-link])')) {
        const query = snippetQuery(fig.dataset.text);
        renderSnippetFind(fig, `https://archive.org/details/${encodeURIComponent(ocaid)}?${new URLSearchParams({ q: query })}`, () =>
            openPreview(ocaid, { query })
        );
    }
}

/** @param {any} work @param {string} title */
async function renderPraise(work, title) {
    const praise = await fetchPraise(work).catch(e => {
        console.warn('praise failed', e);
        return [];
    });
    showPraise(praise, title);
    return praise;
}

/**
 * @param {import('./services/praise.js').Praise[]} praise
 * @param {string} title
 */
function showPraise(praise, title) {
    if (!praise.length) return;
    const section = root.querySelector('.mk-praise');
    section.innerHTML = `
      <h2>Praise for <i>${esc(title)}</i></h2>
      <ol-carousel class="mk-praise-carousel" label="Praise" gap="32" peek="0" show-indicators no-drag
                   breakpoints='[[560, 1], [900, 2], [null, 3]]'>
        ${praise.map(renderPraiseCard).join('')}
      </ol-carousel>`;
    section.hidden = false;
    renderPraisePeople(section);
}

const ICON_RISING =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m3 17 6-6 4 4 8-8"/><path d="M14 7h7v7"/></svg>';
const ICON_TROPHY =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 21h8M12 17v4M7 4h10v5a5 5 0 0 1-10 0z"/><path d="M17 5h3v2a3 3 0 0 1-3 3M7 5H4v2a3 3 0 0 0 3 3"/></svg>';

const compactNumber = new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 });

/** Big counts compact ("2.1M", "95K"); small ones in full ("5,054"). @param {number} n */
const formatCount = n => (n >= 10000 ? compactNumber.format(n) : n.toLocaleString());

/**
 * Podium tiers: top 3 gold, top 10 silver, the rest bronze. Rising is momentum, not an award, so
 * it's green whatever the rank.
 * @param {{rank: number, sort?: string}} r
 */
/**
 * The size of the set a card's ranking is within, e.g. "of 5,064 books". The heading already
 * names it ("in Sci-Fi"), so it only says "books" unless the heading has no scope of its own
 * ("Most divisive" → "of 333 books with 100+ ratings").
 * @param {import('./services/rankings.js').Ranking} r
 */
function describeSet(r) {
    return `of ${formatCount(r.total)} ${r.scope ? 'books' : r.noun}`;
}

const rankTier = r =>
    r.sort === 'trending' ? 'mk-rising' : r.sort === 'divisive' ? 'mk-split' : r.rank <= 3 ? 'mk-gold' : r.rank <= 10 ? 'mk-silver' : 'mk-bronze';

/**
 * Genre rankings with the same kind and rank, merged into one: "#1 Rising in Fantasy, Sci-Fi and
 * Romance". Others pass through.
 * @param {import('./services/rankings.js').Ranking[]} rankings
 * @returns {{rank: number, sort: string, label: string, scope: string, of: string, href: string, keys: string[], sources: import('./services/rankings.js').Ranking[]}[]}
 */
function groupRankings(rankings) {
    const groups = [];
    const genreGroups = new Map();
    for (const r of rankings) {
        if (r.type !== 'genre') {
            groups.push({ rank: r.rank, sort: r.sort, label: r.label, scope: r.scope, of: describeSet(r), href: r.href, keys: r.keys, sources: [r] });
            continue;
        }
        const id = `${r.sort}#${r.rank}`;
        if (!genreGroups.has(id)) {
            const group = { rank: r.rank, sort: r.sort, label: r.label, members: [], href: r.href, keys: r.keys };
            genreGroups.set(id, group);
            groups.push(group);
        }
        genreGroups.get(id).members.push(r);
    }
    const listFormat = new Intl.ListFormat('en', { type: 'conjunction' });
    return groups.map(g =>
        g.members
            ? {
                  rank: g.rank,
                  sort: g.sort,
                  label: g.label,
                  scope: `in ${listFormat.format(g.members.map(m => m.name))}`,
                  of: g.members.length === 1 ? describeSet(g.members[0]) : `in ${g.members.length} genres`,
                  href: g.href,
                  keys: g.keys,
                  sources: g.members
              }
            : g
    );
}

/** Rankings shown before "Show more" where the grid is three across: the full-width top one and a row of three. */
const WIDE_RANKINGS_SHOWN = 4;

/** How far past the work's own rank a card's carousel runs, and the fewest books it shows. */
const RANK_CAROUSEL_AFTER = 10;
const RANK_CAROUSEL_MIN = 20;

/**
 * The figure a ranked book was ranked by, to show under its place, e.g. "★ 4.31" or "12K read".
 * @param {string} sort - the ranking's search.json sort
 * @param {import('./services/rankings.js').RankedWork} w
 */
function describeRankStat(sort, w) {
    switch (sort) {
        case 'already_read':
            return `${formatCount(w.already_read_count || 0)} read`;
        case 'readinglog':
            return `${formatCount(w.readinglog_count || 0)} readers`;
        case 'rating':
            return w.ratings_average ? `★ ${w.ratings_average.toFixed(2)}` : '';
        case 'trending':
            return `${formatCount(w.trending_score_hourly_sum || 0)} today`;
        case 'divisive':
            return `${Math.round(computeDivisiveness(w.star_counts).score * 100)}% split`;
        default:
            return '';
    }
}

/**
 * Every ranking, in the page's main flow, each with the ranked books around this one. The ones
 * badged under the title come first, the first of them the full row wide, and the rest wait for
 * "Show more". Clicking a card widens or narrows it, in place.
 * @param {import('./services/rankings.js').Ranking[]} rankings
 * @param {import('./services/rankings.js').Ranking[]} badges - the ones under the title
 * @param {string} workKey
 */
function renderRankingsSection(rankings, badges, workKey) {
    const section = root.querySelector('.mk-rankings-section');
    const isBadged = g => g.sources.some(r => badges.includes(r));
    const all = groupRankings(rankings);
    const groups = [...all.filter(isBadged), ...all.filter(g => !isBadged(g))];
    // Where the grid is three across, the top one and a full row of three show however many are badged
    const isFill = (g, i) => !isBadged(g) && i < WIDE_RANKINGS_SHOWN;
    const extra = groups.filter(g => !isBadged(g)).length;
    const wideExtra = groups.filter((g, i) => !isBadged(g) && !isFill(g, i)).length;
    const renderMoreLabel = () => `
        <span class="mk-rank-more-narrow">Show ${extra} more</span>
        <span class="mk-rank-more-wide">Show ${wideExtra} more</span>`;
    section.innerHTML = `
      <h2>Rankings</h2>
      <ul class="mk-rank-grid">
        ${groups
            .map(
                (r, i) => `
          <li class="mk-rank-card ${rankTier(r)}${i === 0 ? ' mk-rank-open' : ''}${isBadged(r) ? '' : ' mk-rank-extra'}${isFill(r, i) ? ' mk-rank-fill' : ''}" data-index="${i}">
            <div class="mk-rank-head">
              <button type="button" class="mk-rank-toggle" aria-expanded="${i === 0}">
                <span class="mk-rank-medal">#${r.rank}</span>
                <span class="mk-rank-text">
                  <span class="mk-rank-label">${esc([r.label, r.scope].filter(Boolean).join(' '))}</span>
                  <span class="mk-rank-of">${esc(r.of)}</span>
                </span>
              </button>
              <a class="mk-rank-more" href="${esc(r.href)}">Full list</a>
            </div>
            <div class="mk-rank-books mk-skel"></div>
          </li>`
            )
            .join('')}
      </ul>
      ${extra ? `<button type="button" class="mk-show-more mk-rank-show-more${wideExtra ? '' : ' mk-rank-narrow-only'}" aria-expanded="false">${renderMoreLabel()}</button>` : ''}`;
    const moreButton = section.querySelector('.mk-rank-show-more');
    if (moreButton) {
        setUpShowMore(moreButton, expanded => {
            section.querySelector('.mk-rank-grid').classList.toggle('mk-rank-all', expanded);
            moreButton.innerHTML = expanded ? 'Show less' : renderMoreLabel();
            moreButton.classList.toggle('mk-rank-narrow-only', !expanded && !wideExtra);
        });
    }
    // Each card's books load as it nears the screen
    const observer = new IntersectionObserver(
        entries => {
            for (const entry of entries) {
                if (!entry.isIntersecting) continue;
                observer.unobserve(entry.target);
                const card = /** @type {HTMLElement} */ (entry.target);
                showRankedBooks(card, groups[Number(card.dataset.index)], workKey);
            }
        },
        { rootMargin: '200px' }
    );
    section.querySelectorAll('.mk-rank-card').forEach(card => observer.observe(card));
    section.addEventListener('click', e => {
        const card = /** @type {HTMLElement} */ (e.target).closest('.mk-rank-card');
        // Covers, the full list link and the carousel's arrows keep their own clicks
        const control = e.composedPath().find(n => n instanceof Element && n.matches('a, button'));
        if (!card || (control && !control.matches('.mk-rank-toggle'))) return;
        const open = card.classList.toggle('mk-rank-open');
        card.querySelector('.mk-rank-toggle').setAttribute('aria-expanded', String(open));
        recenterRankedBooks(card);
        if (open) card.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    });
    section.hidden = false;
}

/**
 * Fill a ranking card with its ranked books as a carousel, centred on this work.
 * @param {HTMLElement} card
 * @param {{rank: number, sort: string, keys: string[]}} ranking
 * @param {string} workKey
 */
async function showRankedBooks(card, ranking, workKey) {
    const panel = card.querySelector('.mk-rank-books');
    const keys = ranking.keys.slice(0, Math.max(ranking.rank + RANK_CAROUSEL_AFTER, RANK_CAROUSEL_MIN));
    let works;
    try {
        works = await fetchRankedWorks(keys);
    } catch (e) {
        console.warn('ranked works failed', e);
        panel.classList.remove('mk-skel');
        panel.textContent = "Couldn't load this list.";
        return;
    }
    panel.classList.remove('mk-skel');
    panel.innerHTML = `
      <ol-carousel gap="12" no-snap label="Ranked books" breakpoints='${CAROUSEL_BREAKPOINTS}'>
        ${works
            .map(w => {
                const current = w.workKey === workKey;
                return `
              <div class="mk-carousel-book mk-rank-book${current ? ' mk-rank-current' : ''}">
                <a href="${esc(mockupHref(w.key))}" title="${esc(w.title)}"${current ? ' aria-current="page"' : ''}>
                  ${renderCarouselCover(w, w.author || '')}
                  <span class="mk-rank-pos">#${ranking.keys.indexOf(w.workKey) + 1}</span>
                  <span class="mk-rank-stat">${esc(describeRankStat(ranking.sort, w))}</span>
                </a>
                ${renderShelfBadge(w)}
              </div>`;
            })
            .join('')}
      </ol-carousel>`;
    await customElements.whenDefined('ol-carousel');
    await panel.querySelector('ol-carousel').updateComplete;
    requestAnimationFrame(() => centerRankedBook(panel.querySelector('ol-carousel')));
}

/**
 * Centre a card's carousel on this work again once the card has changed width.
 * @param {HTMLElement} card
 */
function recenterRankedBooks(card) {
    const carousel = card.querySelector('ol-carousel');
    if (!carousel) return;
    // The carousel re-measures on resize, and lays out its new columns in an update after that
    requestAnimationFrame(async () => {
        await carousel.updateComplete;
        requestAnimationFrame(() => centerRankedBook(carousel));
    });
}

/**
 * Scroll a ranking carousel so this work sits in the middle, as near as the ends allow.
 * @param {HTMLElement} carousel
 */
function centerRankedBook(carousel) {
    const item = carousel.querySelector('.mk-rank-current');
    const scroller = carousel.shadowRoot?.querySelector('.viewport');
    if (!item || !scroller) return;
    const itemBox = item.getBoundingClientRect();
    const box = scroller.getBoundingClientRect();
    scroller.scrollTo({ left: scroller.scrollLeft + itemBox.left + itemBox.width / 2 - (box.left + box.width / 2), behavior: 'instant' });
}

/**
 * The work's star rating, with a "Divisive" chip for ratings split between love and hate, and the
 * breakdown by star on hover or focus.
 * @param {any} solr - the work's search doc, with ratings_count_1..5
 */
function renderRating(solr) {
    const counts = readStarCounts(solr);
    const { isDivisive } = computeDivisiveness(counts);
    const max = Math.max(...counts);
    const total = counts.reduce((a, b) => a + b, 0);
    const bars = total
        ? counts
              .map(
                  (c, i) => `
        <li><span class="mk-hist-star">${i + 1}★</span>
          <span class="mk-hist-bar"><span style="width: ${((100 * c) / max).toFixed(1)}%"></span></span>
          <span class="mk-hist-pct">${Math.round((100 * c) / total)}%</span></li>`
              )
              .reverse()
              .join('')
        : '';
    const tip =
        bars &&
        `
      <span class="mk-rating-tip" id="mk-rating-tip" role="tooltip">
        <span class="mk-rating-tip-title">${isDivisive ? 'Readers are split: lots of 5★ and lots of 1★' : `${total.toLocaleString()} ratings`}</span>
        <ul class="mk-hist">${bars}</ul>
      </span>`;
    return `<span class="mk-rating${isDivisive ? ' mk-rating--divisive' : ''}"${tip ? ' tabindex="0" aria-describedby="mk-rating-tip"' : ''}>
      ${renderStars(solr.ratings_average)} <span class="mk-stars-avg">${solr.ratings_average.toFixed(1)}</span> (${solr.ratings_count.toLocaleString()} ratings)
      ${isDivisive ? `<span class="mk-divisive">${ICON_SPLIT}Divisive</span>` : ''}${tip}</span>`;
}

/**
 * Ratings per star, [1★, 2★, 3★, 4★, 5★].
 * @param {any} solr - the work's search doc
 */
function readStarCounts(solr) {
    return [1, 2, 3, 4, 5].map(star => solr[`ratings_count_${star}`] || 0);
}

/** Two arrows pointing apart. */
const ICON_SPLIT =
    '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21v-7M12 14 6 5M12 14l6-9M6 5v4M6 5h4M18 5v4M18 5h-4"/></svg>';

/**
 * Up to three badges for under the title, varied: at most one per scope (not both "most read" and
 * "top rated from the 1960s"), one genre ranking per kind, and one rising badge, the most general
 * (site-wide over a genre, a big genre over a small one).
 * @param {import('./services/rankings.js').Ranking[]} rankings - in display order
 */
function pickBadges(rankings) {
    const rising = rankings.filter(r => r.headline && r.sort === 'trending');
    const broadestRising = rising.reduce((best, r) => (!best || r.total > best.total ? r : best), null);
    const scopes = new Set();
    const genreKinds = new Set();
    return rankings
        .filter(r => {
            if (!r.headline) return false;
            if (r.sort === 'trending' && r !== broadestRising) return false;
            const scope = `${r.type}:${r.scope || r.sort}`;
            if (scopes.has(scope)) return false;
            if (r.type === 'genre' && genreKinds.has(r.sort)) return false;
            scopes.add(scope);
            if (r.type === 'genre') genreKinds.add(r.sort);
            return true;
        })
        .slice(0, 3);
}

/**
 * Badges for where the work ranks in its genres, among its authors' works, and in its decade.
 * @param {any} work
 * @param {any} solr - the work's search doc
 * @param {Promise<import('./services/classifications.js').Classification[]>} classes
 */
async function renderRankings(work, solr, classes) {
    if (!work.key?.startsWith('/works/')) return;
    const authors = (solr.author_key || []).map((key, i) => ({ key, name: solr.author_name?.[i] || key }));
    const rankings = await Promise.all([fetchWorkTags(work), classes])
        .then(([tags, found]) =>
            fetchRankings(work.key, tags, {
                firstPublishYear: solr.first_publish_year,
                classes: found,
                authors,
                isDivisive: computeDivisiveness(readStarCounts(solr)).isDivisive
            })
        )
        .catch(e => {
            console.warn('rankings failed', e);
            return [];
        });
    if (!rankings.length) return;
    const badges = pickBadges(rankings);
    renderRankingsSection(rankings, badges, work.key);
    root.querySelector('.mk-rankings-slot').innerHTML = `
      <ul class="mk-rankings">
        ${badges
            .map(
                r => `
          <li><a class="mk-ranking ${rankTier(r)}" href="${esc(r.href)}" title="#${r.rank} of ${formatCount(r.total)} ${esc(r.noun)}">
            ${r.sort === 'trending' ? ICON_RISING : r.sort === 'divisive' ? ICON_SPLIT : ICON_TROPHY}<b>#${r.rank}</b> ${esc([r.label, r.scope].filter(Boolean).join(' '))}
          </a></li>`
            )
            .join('')}
      </ul>`;
}

/**
 * The work's literary form, genre and subgenre tags, and its Dewey and LCC classes.
 * @param {any} work
 * @param {Promise<import('./services/classifications.js').Classification[]>} classes
 */
async function renderTags(work, classes) {
    const [{ literaryForms, genres, subgenres }, found] = await Promise.all([
        fetchWorkTags(work).catch(e => {
            console.warn('tags failed', e);
            return { literaryForms: [], genres: [], subgenres: [] };
        }),
        classes
    ]);
    if (!genres.length && !subgenres.length && !found.length) return;
    const schemeNames = { DDC: 'Dewey', LCC: 'Library of Congress' };
    /** @param {import('./services/tags.js').Tag} t @param {string} cls */
    const chip = (t, cls) => `<li><a class="${cls}" href="${OL}${esc(t.key)}"${t.description ? ` title="${esc(t.description)}"` : ''}>${esc(t.name)}</a></li>`;
    root.querySelector('.mk-tags-slot').innerHTML = `
      <ul class="mk-tags" aria-label="Genres">
        ${literaryForms.map(t => `<li class="mk-tag-form"${t.description ? ` title="${esc(t.description)}"` : ''}>${esc(t.name)}</li>`).join('')}
        ${genres.map(t => chip(t, 'mk-tag')).join('')}
        ${subgenres.map(t => chip(t, 'mk-tag mk-tag--sub')).join('')}
        ${found
            .map(
                c => `<li><a class="mk-tag mk-tag--class" href="${OL}/search?${new URLSearchParams({ q: `${c.field}:${c.query}` })}"
              title="${schemeNames[c.scheme]} ${esc(c.code)}: ${esc(c.path.join(' › '))}"><span class="mk-tag-class-code">${esc(c.code)}</span>${esc(c.shortName)}</a></li>`
            )
            .join('')}
      </ul>`;
}

/** Monochrome 24px icons for author links, keyed by link label. */
const LINK_ICONS = {
    Wikipedia:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><text x="12" y="17.5" text-anchor="middle" font-family="Georgia, \'Times New Roman\', serif" font-size="17" fill="currentColor">W</text></svg>',
    Website:
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.8 3 2.8 15 0 18M12 3c-2.8 3-2.8 15 0 18"/></svg>',
    Instagram:
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="3.5" y="3.5" width="17" height="17" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.2" cy="6.8" r="1" fill="currentColor" stroke="none"/></svg>',
    X: '<svg class="mk-icon-x" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M18.901 1.153h3.68l-8.04 9.19L24 22.846h-7.406l-5.8-7.584-6.638 7.584H.474l8.6-9.83L0 1.154h7.594l5.243 6.932ZM17.61 20.644h2.039L6.486 3.24H4.298Z"/></svg>',
    Bluesky:
        '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 10.8C10.6 8 7 3.4 4.6 3.9 2.7 4.3 3 8.6 4.2 10.6c.8 1.3 2.4 1.8 4 1.6-2.6.6-3.8 2.3-2.4 4 2.3 2.8 4.8.6 6.2-3 1.4 3.6 3.9 5.8 6.2 3 1.4-1.7.2-3.4-2.4-4 1.6.2 3.2-.3 4-1.6C21 8.6 21.3 4.3 19.4 3.9 17 3.4 13.4 8 12 10.8z"/></svg>',
    Mastodon:
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true"><path d="M20 12.5c0 3.5-2.5 5-6.5 5.3-1.6.1-3.4-.1-4.7-.6.2 1.6 1.6 2.4 3.6 2.6 1.4.1 2.6-.1 3.4-.4v1.8c-4.5 1.6-9.3.4-9.8-4.4C5.6 14.6 5 10 5 8c0-3.2 2.1-4.6 4.6-4.9 1.6-.2 3.2-.2 4.8 0C17.9 3.4 20 4.8 20 8z"/><path d="M8.5 13.5V9a1.8 1.8 0 0 1 3.5-.6 1.8 1.8 0 0 1 3.5.6v4.5"/></svg>',
    Facebook:
        '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M13.5 21v-7.5h2.6l.4-3h-3V8.6c0-.9.3-1.5 1.5-1.5h1.6V4.4c-.3 0-1.2-.1-2.3-.1-2.3 0-3.9 1.4-3.9 4v2.2H7.8v3h2.6V21z"/></svg>',
    YouTube:
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true"><rect x="2.5" y="5.5" width="19" height="13" rx="4"/><path d="M10 9.2v5.6l4.8-2.8z" fill="currentColor"/></svg>',
    TikTok: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3v11.5a3.5 3.5 0 1 1-3.5-3.5M14 3c.4 2.6 2.2 4.4 5 4.6"/></svg>',
    Goodreads:
        '<svg viewBox="0 0 24 24" aria-hidden="true"><text x="12" y="16.5" text-anchor="middle" font-family="Georgia, \'Times New Roman\', serif" font-size="17" font-weight="700" fill="currentColor">g</text></svg>'
};

/** @param {string} s */
const capitalize = s => s.charAt(0).toUpperCase() + s.slice(1);

/** @param {import('./services/authors.js').Country[]} countries */
function renderFlags(countries) {
    if (!countries.length) return '';
    const describe = c => (c.born ? `Born in ${c.name}${c.citizen ? ' · Citizen' : ''}` : `Citizen of ${c.name}`);
    return `<span class="mk-author-flags">${countries.map(c => `<span class="mk-author-flag" title="${esc(describe(c))}" role="img" aria-label="${esc(describe(c))}">${flagEmoji(c.code)}</span>`).join('')}</span>`;
}

/** @param {import('./services/authors.js').AuthorProfile} a */
function renderAuthorCard(a) {
    const initials = a.name
        .split(/\s+/)
        .map(w => w[0])
        .slice(0, 2)
        .join('');
    return `
      <article class="mk-author-card">
        ${
            a.photo
                ? `<img class="mk-author-photo" src="${esc(a.photo)}" alt="" loading="lazy">`
                : `<div class="mk-author-photo mk-author-initials" aria-hidden="true">${esc(initials)}</div>`
        }
        <div class="mk-author-body">
          <h3 class="mk-author-name"><a href="${OL}${esc(a.key)}">${esc(a.name)}</a>${renderFlags(a.countries)}</h3>
          ${a.dates ? `<div class="mk-author-dates">${esc(a.dates)}</div>` : ''}
          ${a.byline ? `<p class="mk-author-byline">${esc(capitalize(a.byline))}</p>` : ''}
          ${
              a.wikipedia || a.links.length
                  ? `
            <div class="mk-author-links">
              ${a.wikipedia ? `<a class="mk-author-wiki" href="${esc(a.wikipedia)}" rel="noopener">${LINK_ICONS.Wikipedia}<span>Wikipedia</span></a>` : ''}
              ${a.links.map(l => `<a class="mk-author-social" href="${esc(l.url)}" rel="noopener" title="${esc(l.label)}" aria-label="${esc(`${a.name} on ${l.label}`)}">${LINK_ICONS[l.label] || esc(l.label[0])}</a>`).join('')}
            </div>`
                  : ''
          }
        </div>
      </article>`;
}

/**
 * A stand-in cover for a book without one, as in the Library Explorer: title and author on a
 * spine-shaded card, in a hue picked from the book's key so it's the same every time.
 * @param {string} key
 * @param {string} title
 * @param {string} byline
 */
function renderPseudoCover(key, title, byline) {
    let hash = 0;
    for (const ch of key) hash = (hash * 31 + ch.charCodeAt(0)) | 0;
    const hue = Math.abs(hash) % 360;
    return `
      <div class="mk-pseudo-cover" role="img" aria-label="${esc(title)}" style="--hue: ${hue}">
        <div class="mk-pseudo-title">${esc(title)}</div>
        <hr>
        <div class="mk-pseudo-author">${esc(byline)}</div>
      </div>`;
}

/**
 * A carousel's cover at its own shape, shimmering until it loads, or a pseudo-cover if there's none.
 * @param {{key: string, title: string, cover_i?: number, cover_width?: number, cover_height?: number}} book
 * @param {string} byline - for the pseudo-cover
 */
function renderCarouselCover(book, byline) {
    if (!book.cover_i) return renderPseudoCover(book.key, book.title, byline);
    const size = book.cover_width && book.cover_height ? ` width="${book.cover_width}" height="${book.cover_height}"` : '';
    return `<img class="mk-skel" ${renderCoverSrc(book.cover_i, 'M')}${size} alt="${esc(book.title)}" loading="lazy">`;
}

// Carousel covers shimmer until they load (load and error don't bubble, so this listens on the way down)
for (const type of ['load', 'error']) {
    root.addEventListener(type, e => /** @type {HTMLElement} */ (e.target).classList?.remove('mk-skel'), true);
}

/**
 * The reading-log badge over a carousel cover, as in the site's carousels: the page's book-state
 * script fills in the reader's shelf and applies changes.
 * @param {{key: string, workKey: string, title: string}} book - key is the edition shown, if any
 */
function renderShelfBadge(book) {
    const edition = book.key.startsWith('/books/') ? ` edition-key="${esc(book.key.split('/').pop())}"` : '';
    return `<ol-shelf-button variant="icon" work-key="${esc(book.workKey)}" book-title="${esc(book.title)}"${edition}></ol-shelf-button>`;
}

/** Covers per view in the book carousels, by the carousel's width. */
// Phones show covers about as big as a wide screen's full-width carousel (~160px) rather than
// packing in as many as a narrow card on a wide screen does
const CAROUSEL_BREAKPOINTS = matchMedia('(max-width: 700px)').matches ? '[[440, 2], [null, 3]]' : '[[500, 3], [800, 4], [null, 6]]';

/**
 * The author's most read works as a carousel of covers, ending in a link to all their works.
 * @param {string} authorKey
 * @param {string} authorName
 * @param {import('./services/authors.js').AuthorTopWorks} top
 */
function renderAuthorWorks(authorKey, authorName, top) {
    return `
      <ol-carousel class="mk-author-works" label="Most read works" gap="12" no-snap breakpoints='${CAROUSEL_BREAKPOINTS}'>
        ${top.works
            .map(
                w => `
          <div class="mk-carousel-book">
            <a href="${esc(mockupHref(w.key))}" title="${esc(w.title)}">${renderCarouselCover(w, authorName)}</a>
            ${renderShelfBadge(w)}
          </div>`
            )
            .join('')}
        <a class="mk-author-all" href="${OL}${esc(authorKey)}" title="All ${top.total.toLocaleString()} works"><span class="mk-peek-btn">See all</span></a>
      </ol-carousel>`;
}

/**
 * Fill in the author cards (independently of the rest of the page).
 * @param {any[]} authors - OL author records
 * @param {string} workKey - the page's work, left out of the authors' top works
 */
async function renderAuthors(authors, workKey) {
    const section = root.querySelector('.mk-authors');
    if (!section) return;
    const shown = authors.slice(0, 3);
    // Started alongside the profiles, but added to each card whenever they arrive so they never hold it up
    const topWorks = shown.map(a =>
        fetchAuthorTopWorks(a.key, 11)
            .then(top => ({ ...top, works: top.works.filter(w => w.workKey !== workKey).slice(0, 10) }))
            .catch(e => {
                console.warn('author top works failed', a.key, e);
                return null;
            })
    );
    const profiles = await Promise.all(
        shown.map(a =>
            fetchAuthorProfile(a).catch(e => {
                console.warn('author profile failed', a.key, e);
                return { key: a.key, name: a.name || 'Unknown author', links: [] };
            })
        )
    );
    section.removeAttribute('aria-busy');
    const grid = section.querySelector('.mk-author-grid');
    grid.innerHTML = profiles.map(renderAuthorCard).join('');
    grid.querySelectorAll('.mk-author-card').forEach(async (card, i) => {
        const top = await topWorks[i];
        if (top?.works.length) card.insertAdjacentHTML('beforeend', renderAuthorWorks(shown[i].key, profiles[i].name, top));
    });
}

/** Fewest pages a book needs for Tocky to look for its table of contents. */
const TOCKY_TOC_MIN_PAGES = 80;
/** Books published before this aren't read for a blurb, reviews or author bios */
const TOCKY_TEXTS_MIN_YEAR = 1940;

/**
 * What Tocky reads off the preview's scan: the blurb, reviews and author bios, and for nonfiction the
 * table of contents (fiction's chapter list says little). See renderScanTexts and renderScanToc.
 * @param {any} data - from loadBook
 * @param {string} ocaid - the scan previewed, in the shown edition's language
 * @param {{described: Promise<any>, praised: Promise<any[]>, authorsRendered: Promise<void>, olToc: Promise<any[]|null>}} rendered
 */
async function renderTockyParts(data, ocaid, { described, praised, authorsRendered, olToc }) {
    const tags = await fetchWorkTags(data.work).catch(() => ({ literaryForms: [], genres: [], subgenres: [] }));
    const scanEdition = previewEditions.get(ocaid);
    const from = scanEdition ? renderEditionLink(scanEdition) : 'this edition';
    const pages = scanEdition?.number_of_pages || data.edition.number_of_pages || data.solr.number_of_pages_median;
    // A TOC without page numbers is usually a poor one, e.g. a cataloguer's contents note
    const toc = await olToc;
    const wantsToc = detectForm(data.work, tags, data.solr) === 'nonfiction' && pages > TOCKY_TOC_MIN_PAGES && !toc?.some(e => e.pagenum);
    // Older books rarely have a publisher's blurb or printed praise
    const year = Number(extractYear(scanEdition ? scanEdition.publish_date : data.edition.publish_date));
    const wantsTexts = !(year < TOCKY_TEXTS_MIN_YEAR);
    const jobs = [
        wantsTexts && { label: 'Blurb, reviews and author bio', run: () => renderScanTexts(data, ocaid, from, described, praised, authorsRendered) },
        wantsToc && { label: 'Table of contents', run: () => renderScanToc(ocaid, from, Boolean(toc)) }
    ].filter(Boolean);
    if (!jobs.length) return;
    const markDone = showAnalyzingPill(jobs.map(j => j.label));
    jobs.forEach((j, i) => j.run().finally(() => markDone(i)));
}

/** How long a job can take before the analyzing pill shows, so cached results don't flash it. */
const ANALYZING_PILL_DELAY_MS = 500;

/**
 * A floating "Analyzing book…" pill while Tocky's jobs run, with a dot per job that fills in when
 * it finishes; it goes once they all have.
 * @param {string[]} jobs - what each job reads, for the dots' tooltips
 * @returns {(i: number) => void} marks job i done
 */
function showAnalyzingPill(jobs) {
    root.insertAdjacentHTML(
        'beforeend',
        `<div class="mk-analyzing" role="status" hidden>
          <span class="mk-analyzing-spinner" aria-hidden="true"></span>
          <span>Analyzing book…</span>
          <span class="mk-analyzing-dots">${jobs.map(j => `<span class="mk-analyzing-dot" title="${esc(j)}"></span>`).join('')}</span>
        </div>`
    );
    const pill = /** @type {HTMLElement} */ (root.lastElementChild);
    const timer = setTimeout(() => (pill.hidden = false), ANALYZING_PILL_DELAY_MS);
    let left = jobs.length;
    return i => {
        pill.querySelectorAll('.mk-analyzing-dot')[i].classList.add('mk-analyzing-dot--done');
        if (--left) return;
        clearTimeout(timer);
        pill.classList.add('mk-analyzing--done');
        setTimeout(() => pill.remove(), 600);
    };
}

/**
 * Fill in "Inside this book" from the table of contents Tocky reads off the scan.
 * @param {string} ocaid
 * @param {string} from - HTML naming the scan's edition
 * @param {boolean} replacing - whether it would replace Open Library's TOC (one without page numbers)
 */
async function renderScanToc(ocaid, from, replacing) {
    const found = await fetchTockyResult('toc', ocaid).catch(e => {
        console.warn('tocky toc failed', e);
        return null;
    });
    const entries = normalizeToc((found?.toc || []).map(e => ({ ...e, authors: (e.authors || []).map(name => ({ name })) })));
    if (entries.length > 1 && (!replacing || entries.some(e => e.pagenum)))
        showToc(entries, ocaid, `<p class="mk-blurb-source mk-toc-source">Read from the scan of ${from}</p>`);
}

/**
 * The printed blurb stands in for a description the shown edition lacks, its review quotes join the
 * praise, and each "About the author" goes in its author's card.
 * @param {any} data - from loadBook
 * @param {string} ocaid
 * @param {string} from - HTML naming the scan's edition
 * @param {Promise<import('./services/descriptions.js').BestDescription|null>} described - from renderDescription
 * @param {Promise<import('./services/praise.js').Praise[]>} praised - from renderPraise
 * @param {Promise<void>} authorsRendered - from renderAuthors
 */
async function renderScanTexts(data, ocaid, from, described, praised, authorsRendered) {
    const found = await fetchTockyResult('description', ocaid).catch(e => {
        console.warn('tocky failed', e);
        return null;
    });
    if (!found) return;

    if (found.description && (await described)?.source !== 'edition') {
        showDescription(found.description, `<p class="mk-blurb-source">Printed in ${from}</p>`);
    }

    const praise = await praised;
    if (found.reviews.length) {
        const printed = await Promise.all(found.reviews.map(toPrintedPraise));
        showPraise([...praise, ...printed], data.work.title || data.edition.title);
    }

    await authorsRendered;
    const cards = [...root.querySelectorAll('.mk-author-card')];
    const surname = (/** @type {string} */ s) => s.trim().split(/\s+/).pop().toLowerCase();
    for (const { bio, name } of found.author_bios) {
        // A bio names its author; with one author, an unnamed bio is theirs
        const card = name ? cards.find(c => surname(c.querySelector('.mk-author-name a').textContent) === surname(name)) : cards.length === 1 && cards[0];
        if (!card || card.querySelector('.mk-author-bio')) continue;
        const html = `<ol-read-more class="mk-author-bio" max-height="96px">${renderMarkdown(bio)}<p class="mk-blurb-source">Printed in ${from}</p></ol-read-more>`;
        const links = card.querySelector('.mk-author-links');
        if (links) links.insertAdjacentHTML('beforebegin', html);
        else card.querySelector('.mk-author-body').insertAdjacentHTML('beforeend', html);
    }
}

/**
 * A review quote printed in the book as praise: the people it credits (linked to their Open Library
 * author when the credit names their works) and the publication, if any.
 * @param {import('./services/tocky.js').ScanReview} review
 * @returns {Promise<import('./services/praise.js').Praise>}
 */
async function toPrintedPraise(review) {
    const credited = review.authors || [];
    const publication = credited.find(a => a.type === 'organization');
    const authors = [];
    for (const a of credited.filter(a => a.type !== 'organization')) {
        const author = a.works?.length
            ? await findPraiseAuthor(a.name, a.works).catch(e => {
                  console.warn('praise author search failed', a.name, e);
                  return null;
              })
            : null;
        authors.push({ name: a.name, description: a.description || undefined, author: author || undefined });
    }
    // Older Tocky results have only the credit as printed
    const sourceName = publication?.name || (!credited.length && review.attribution);
    return { kind: 'blurb', quotes: [review.quote], authors, source: sourceName ? { name: sourceName } : undefined };
}

/**
 * A check-in or shelving date, as precise as it was given: "2019", "June 2019" or "Jun 1, 2019".
 * @param {string} date - YYYY, YYYY-MM or YYYY-MM-DD, optionally with a time
 * @param {boolean} [short] - month and year only
 */
function formatReadDate(date, short = false) {
    const [y, m, d] = date.slice(0, 10).split('-').map(Number);
    if (!m) return String(y);
    const options = d && !short ? { year: 'numeric', month: 'short', day: 'numeric' } : { year: 'numeric', month: short ? 'short' : 'long' };
    return new Date(Date.UTC(y, m - 1, d || 1)).toLocaleDateString(undefined, { ...options, timeZone: 'UTC' });
}

/** A star with rounded points (Lucide's), filled */
const ICON_STAR =
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.123 2.123 0 0 0 1.595 1.16l5.166.756a.53.53 0 0 1 .294.904l-3.736 3.638a2.123 2.123 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-4.618-2.428a2.122 2.122 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.122 2.122 0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 1 .294-.906l5.165-.755a2.122 2.122 0 0 0 1.597-1.16z"/></svg>';

const ICON_NOTE =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>';

const ICON_EXPAND =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 3h6v6"/><path d="m21 3-7 7"/><path d="m3 21 7-7"/><path d="M9 21H3v-6"/></svg>';

const ICON_COLLAPSE =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m14 10 7-7"/><path d="M20 10h-6V4"/><path d="m3 21 7-7"/><path d="M4 14h6v6"/></svg>';

const ICON_CHECK =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';

/** A rating as five stars, for a whole number of stars. @param {number} rating */
function renderRatingStars(rating) {
    const stars = [1, 2, 3, 4, 5].map(i => ICON_STAR.replace('<svg', `<svg class="${i <= rating ? 'mk-you-star' : 'mk-you-star mk-you-star--empty'}"`));
    return `<span class="mk-you-stars" role="img" aria-label="${rating} of 5 stars">${stars.join('')}</span>`;
}

/**
 * Check-ins as reads: each finish closes the start before it, if any; a start never finished is a
 * read in progress. Progress updates only count when nothing else says it was started.
 * @param {import('./services/you.js').YouAndYours['check_ins']} checkIns - oldest first
 * @returns {{start?: string, finish?: string}[]}
 */
function pairReads(checkIns) {
    const reads = [];
    let open = null;
    for (const c of checkIns) {
        if (c.type === 'finish') {
            reads.push({ start: open?.start, finish: c.date });
            open = null;
        } else open ??= { start: c.date };
    }
    if (open) reads.push(open);
    return reads;
}

const FRIEND_DOING = {
    'Want to Read': 'wants to read it',
    'Currently Reading': 'is reading it',
    'Already Read': 'has read it',
    'Stopped Reading': 'put it down'
};

/** @param {import('./services/you.js').YouAndYours['friends'][number]} f */
function renderFriend(f) {
    const doing = f.finished ? `read it in ${formatReadDate(f.finished, true)}` : FRIEND_DOING[f.shelf] || 'rated it';
    return `
      <li class="mk-you-friend">
        <span class="mk-author-initials mk-you-avatar" aria-hidden="true">${esc(f.username.slice(0, 1).toUpperCase())}</span>
        <span><a href="${OL}/people/${encodeURIComponent(f.username)}">${esc(f.username)}</a> ${esc(doing)}${f.rating ? ` ${renderRatingStars(f.rating)}` : ''}</span>
      </li>`;
}

/**
 * The reader's reads as a small table: one row for most, a row per re-read for the rest.
 * @param {{start?: string, finish?: string}[]} reads
 * @param {(key: string|null) => string} describeEdition
 * @param {import('./services/you.js').YouAndYours['check_ins']} checkIns
 * @param {import('./services/you.js').YouAndYours['notes']} notes - per edition, so a read shows its edition's
 */
function renderReadsTable(reads, describeEdition, checkIns, notes) {
    // A read's edition is its finish's, else its start's
    const editionOf = (/** @type {{start?: string, finish?: string}} */ r) =>
        checkIns.find(c => c.date === r.finish && c.type === 'finish')?.edition || checkIns.find(c => c.date === r.start)?.edition || null;
    return `
      <div class="mk-you-reads-wrap"><table class="mk-you-reads">
        <thead><tr><th>Started</th><th>Finished</th><th>Edition</th><th></th></tr></thead>
        <tbody>${reads
            .map(r => {
                const edition = editionOf(r);
                const note = notes.find(n => n.edition === edition)?.notes;
                return `
          <tr>
            <td>${r.start ? esc(formatReadDate(r.start)) : '<span class="mk-you-muted">—</span>'}</td>
            <td>${r.finish ? esc(formatReadDate(r.finish)) : '<span class="mk-you-muted">Still reading</span>'}</td>
            <td>${describeEdition(edition) || '<span class="mk-you-muted">—</span>'}</td>
            <td class="mk-you-read-note-cell">
              <button type="button" class="mk-you-note-toggle mk-you-note-toggle--inline${note ? ' mk-you-note-toggle--has' : ''}"
                title="${esc(note || 'Add a note')}" aria-label="${note ? 'Your note' : 'Add a note'}" aria-expanded="false">${ICON_NOTE}</button>
            </td>
          </tr>
          <tr class="mk-you-read-note-row" hidden><td colspan="4"><div class="mk-you-read-note" data-edition="${esc(edition || '')}"></div></td></tr>`;
            })
            .join('')}</tbody>
      </table></div>`;
}

/**
 * Names another edition's link by its year and publisher, e.g. "2011 Scholastic edition".
 * @param {HTMLAnchorElement} link
 * @param {any[]} editions - the work's editions already loaded
 */
async function nameEdition(link, editions) {
    const key = link.dataset.edition;
    const edition = editions.find(e => e.key === key) || (await getJSON(`${OL}${key}.json`).catch(() => null));
    const year = edition?.publish_date?.match(/\d{4}/)?.[0];
    const name = [year, edition?.publishers?.[0]].filter(Boolean).join(' ');
    if (name) link.textContent = `${name} edition`;
}

/**
 * A note with a way to add or edit it. Saving only updates the page.
 * @param {HTMLElement} slot
 * @param {string} note - empty for none
 * @param {{label?: string, add: string, placeholder: string}} words - label heads the note, if given
 */
function setUpNote(slot, note, words) {
    const show = (/** @type {string} */ text) => {
        slot.innerHTML = text
            ? words.label
                ? `<figure class="mk-you-note">
                     <figcaption>${esc(words.label)} <button type="button" class="mk-you-link" data-edit>Edit</button></figcaption>
                     <div>${renderMarkdown(text)}</div>
                   </figure>`
                : `<div class="mk-you-note mk-you-note--bare">${renderMarkdown(text)}<button type="button" class="mk-you-link" data-edit>Edit</button></div>`
            : `<button type="button" class="mk-you-link" data-edit>+ ${esc(words.add)}</button>`;
        slot.querySelector('[data-edit]').addEventListener('click', () => edit(text));
    };
    const edit = (/** @type {string} */ text) => {
        slot.innerHTML = `
          <form class="mk-you-note-form">
            <textarea rows="3" placeholder="${esc(words.placeholder)}">${esc(text)}</textarea>
            <div><button type="submit" class="mk-btn">Save</button> <button type="button" class="mk-you-link" data-cancel>Cancel</button></div>
          </form>`;
        const form = slot.querySelector('form');
        form.querySelector('textarea').focus();
        form.addEventListener('submit', e => {
            e.preventDefault();
            show(form.querySelector('textarea').value.trim());
        });
        form.querySelector('[data-cancel]').addEventListener('click', () => show(text));
    };
    show(note);
}

/**
 * The card for the reader's own reading: shelf, rating, reads and their note.
 * @param {import('./services/you.js').YouAndYours} you
 * @param {(key: string|null) => string} describeEdition
 */
function renderYourReadingCard(you, describeEdition) {
    const reads = pairReads(you.check_ins);
    const shelf = you.shelves[0];
    return `
      <div class="mk-you-card mk-you-reading">
        <div class="mk-you-top">
          ${shelf ? `<span class="mk-you-shelf" title="Since ${esc(formatReadDate(shelf.shelved))}">${shelf.shelf === 'Already Read' ? ICON_CHECK : ''}${esc(shelf.shelf)}</span>` : ''}
          ${you.rating ? renderRatingStars(you.rating) : '<button type="button" class="mk-you-link">Rate it</button>'}
        </div>
        ${reads.length ? renderReadsTable(reads, describeEdition, you.check_ins, you.notes) : ''}
        <button type="button" class="mk-you-link mk-you-add">+ ${reads.length ? 'Add another read' : 'Add when you read it'}</button>
        ${reads.length ? '' : '<div class="mk-you-note-slot"></div>'}
      </div>`;
}

/**
 * The card for the reader's shelf around this book: the books either side under the dates they finished
 * them (or added them, off Already Read), and for Already Read where this one falls among that year's. Its books load once
 * it's on the page. With a timeline, it opens the full row to every book the reader has finished, and starts open.
 * @param {NonNullable<import('./services/you.js').YouAndYours['shelf_books']>} shelf
 * @param {string} username
 * @param {boolean} withTimeline
 */
function renderShelfCard(shelf, username, withTimeline) {
    const slug = shelf.shelf.toLowerCase().replaceAll(' ', '-');
    return `
        <div class="mk-you-card mk-you-shelf-card">
          <div class="mk-you-card-head">
            <span class="mk-you-card-title">${shelf.shelf === 'Already Read' && shelf.year ? `#${shelf.year_position} of ${shelf.year_total} from ${esc(shelf.year)}` : esc(shelf.shelf)}</span>
            <div class="mk-you-head-actions">
              <a class="mk-you-link" href="${OL}/people/${encodeURIComponent(username)}/books/${slug}">Your shelf</a>
              ${withTimeline ? `<button type="button" class="mk-you-expand" title="All your reads" aria-label="Show all your reads" aria-expanded="false">${ICON_EXPAND}</button>` : ''}
            </div>
          </div>
          <div class="mk-rank-books mk-skel"></div>
          ${withTimeline ? '<div class="mk-you-timeline" hidden><mk-timeline view-years="6"></mk-timeline></div>' : ''}
        </div>`;
}

/**
 * Works as fetchRankedWorks gives them, but showing the given editions (the reader's own) where they have covers.
 * @param {string[]} keys - work keys
 * @param {string[]} editions - edition keys
 */
async function fetchBooks(keys, editions) {
    const [works, covers] = await Promise.all([
        fetchRankedWorks(keys),
        fetchEditionCovers(editions).catch(e => {
            console.warn('edition covers failed', e);
            return new Map();
        })
    ]);
    return works.map(w => {
        const e = covers.get(w.workKey);
        return e ? { ...w, key: e.key, title: e.title || w.title, cover_i: e.cover_i, cover_width: e.cover_width, cover_height: e.cover_height } : w;
    });
}

/**
 * Fill a card's carousel with works, centred on this one.
 * @param {HTMLElement} panel - the card's .mk-rank-books
 * @param {string[]} keys - work keys, in order
 * @param {string} workKey - this work, ringed
 * @param {string} label - the carousel's
 * @param {{describe?: (key: string) => string, badge?: string, editions?: string[]}} [options] - the text
 *   under a work's cover, HTML over this work's cover, and the editions whose covers to show for their works
 */
async function showNearbyBooks(panel, keys, workKey, label, { describe = () => '', badge = '', editions = [] } = {}) {
    const works = await fetchBooks(keys, editions).catch(e => {
        console.warn(`${label} failed`, e);
        return null;
    });
    panel.classList.remove('mk-skel');
    if (!works) {
        panel.textContent = `Couldn't load ${label.toLowerCase()}.`;
        return;
    }
    panel.innerHTML = `
      <ol-carousel gap="12" no-snap label="${esc(label)}" breakpoints='[[null, 3]]'>
        ${works
            .map(w => {
                const current = w.workKey === workKey;
                const stat = describe(w.workKey);
                return `
              <div class="mk-carousel-book mk-rank-book${current ? ' mk-rank-current' : ''}">
                <a href="${esc(mockupHref(w.key))}" title="${esc(w.title)}"${current ? ' aria-current="page"' : ''}>
                  ${renderCarouselCover(w, w.author || '')}
                  ${stat ? `<span class="mk-rank-stat">${esc(stat)}</span>` : ''}
                </a>
                ${current ? badge : ''}
              </div>`;
            })
            .join('')}
      </ol-carousel>`;
    await customElements.whenDefined('ol-carousel');
    await panel.querySelector('ol-carousel').updateComplete;
    requestAnimationFrame(() => centerRankedBook(panel.querySelector('ol-carousel')));
}

/**
 * A card per list with this book, as the shelf card: the books near it on the list, with an icon on
 * this book's cover for its note on the list. Its books load once it's on the page.
 * @param {import('./services/you.js').YouAndYours['lists'][number]} list
 * @param {number} index - in the reader's lists
 */
function renderListCard(list, index) {
    return `
      <div class="mk-you-card mk-you-shelf-card mk-you-list-card" data-index="${index}">
        <div class="mk-you-card-head">
          <span>
            <a class="mk-you-card-title" href="${OL}${esc(list.key)}">${esc(list.name)}</a>
            <span class="mk-you-muted">${list.seed_count.toLocaleString()} ${list.seed_count === 1 ? 'book' : 'books'}</span>
          </span>
        </div>
        <div class="mk-you-list-note" hidden></div>
        <div class="mk-rank-books mk-skel"></div>
      </div>`;
}

/**
 * A check-in date as a timeline time, as precise as it was given.
 * @param {string} date - YYYY, YYYY-MM or YYYY-MM-DD
 * @returns {{time: number, span: number}}
 */
function toTimelineTime(date) {
    const [y, m, d] = date.slice(0, 10).split('-').map(Number);
    if (!m) return { time: y, span: 1 };
    const dayOfYear = (Date.UTC(y, m - 1, d || 1) - Date.UTC(y, 0, 1)) / 864e5;
    return { time: y + dayOfYear / 365.25, span: d ? 1 / 365 : 1 / 12 };
}

/** Works per search request when loading a reader's whole history. */
const READS_PER_SEARCH = 100;

/**
 * Every book the reader has finished on a timeline, each at its finish date, with this book's reads
 * pinned and in the accent colour.
 * @param {HTMLElement} card
 * @param {import('./services/you.js').YouAndYours['reads']} reads
 * @param {string} workKey
 */
async function showReadsTimeline(card, reads, workKey) {
    const keys = [...new Set(reads.map(r => r.key))];
    const works = new Map();
    for (let i = 0; i < keys.length; i += READS_PER_SEARCH) {
        const chunk = keys.slice(i, i + READS_PER_SEARCH);
        const editions = reads.filter(r => r.edition && chunk.includes(r.key)).map(r => r.edition);
        const found = await fetchBooks(chunk, editions).catch(e => {
            console.warn('reads failed', e);
            return [];
        });
        for (const w of found) works.set(w.workKey, w);
    }
    const timeline = card.querySelector('mk-timeline');
    timeline.items = reads.map(r => {
        const w = works.get(r.key);
        return {
            key: `${r.key}@${r.date}`,
            ...toTimelineTime(r.date),
            label: [w?.title, w?.author, `finished ${formatReadDate(r.date)}`].filter(Boolean).join(' · '),
            image: w?.cover_i ? `https://covers.openlibrary.org/b/id/${w.cover_i}-M.jpg` : undefined,
            href: w ? mockupHref(w.key) : undefined,
            pinned: r.key === workKey
        };
    });
    timeline.colorBy = item => (item.pinned ? GROUP_COLORS[0] : GROUP_COLORS[5]);
}

/**
 * "You & yours": cards for everything tying the logged-in reader to this book (their reading and their
 * shelf around it, their lists) and what the people they follow did with it. Shown when any of that exists.
 * @param {any} data - from loadBook
 */
async function renderYouAndYours(data) {
    const you = await fetchYouAndYours(data.work.key).catch(e => {
        console.warn('you & yours failed', e);
        return null;
    });
    const mine = you && (you.shelves.length || you.check_ins.length || you.rating || you.notes.length || you.lists.length);
    if (!mine && !you?.friends.length) return;
    /** @param {string|null} key */
    const describeEdition = key =>
        !key
            ? ''
            : key === data.edition.key
              ? 'This edition'
              : `<a href="?edition=key:${encodeURIComponent(key)}" data-edition="${esc(key)}">Another edition</a>`;
    const friends = you.friends.length
        ? `
        <div class="mk-you-card mk-you-friends">
          <div class="mk-you-card-head"><span class="mk-you-card-title">Your friends</span></div>
          <ul>${you.friends.map(renderFriend).join('')}</ul>
        </div>`
        : '';
    const finished = you.reads.some(r => r.key === data.work.key);
    const section = root.querySelector('.mk-you');
    section.innerHTML = `
      <h2>You &amp; yours</h2>
      <div class="mk-you-grid">
        ${mine ? renderYourReadingCard(you, describeEdition) : ''}
        ${friends}
        ${you.shelf_books?.books.length > 1 ? renderShelfCard(you.shelf_books, you.username, finished) : ''}
        ${you.lists.map(renderListCard).join('')}
      </div>`;
    section.hidden = false;
    // A note is per edition: this one's, else the latest
    const note = you.notes.find(n => n.edition === data.edition.key) || you.notes[0];
    const noteSlot = section.querySelector('.mk-you-note-slot');
    if (noteSlot) setUpNote(noteSlot, note?.notes || '', { label: 'Your note', add: 'Add a note', placeholder: 'Only you can see your notes' });
    // A read's note opens in the row under it
    section.querySelectorAll('.mk-you-read-note-cell .mk-you-note-toggle').forEach(toggle => {
        const row = /** @type {HTMLElement} */ (toggle.closest('tr').nextElementSibling);
        const slot = /** @type {HTMLElement} */ (row.querySelector('.mk-you-read-note'));
        toggle.addEventListener('click', () => {
            row.hidden = !row.hidden;
            toggle.setAttribute('aria-expanded', String(!row.hidden));
            if (!row.hidden && !slot.childElementCount) {
                const readNote = you.notes.find(n => n.edition === (slot.dataset.edition || null))?.notes || '';
                setUpNote(slot, readNote, { label: 'Your note', add: 'Add a note', placeholder: 'Only you can see your notes' });
                if (!readNote) slot.querySelector('[data-edit]').click();
            }
        });
    });
    section.querySelectorAll('a[data-edition]').forEach(a => nameEdition(a, data.editions));
    section.querySelectorAll('.mk-you-list-card').forEach(card => {
        const list = you.lists[Number(card.dataset.index)];
        const slot = card.querySelector('.mk-you-list-note');
        card.addEventListener('click', e => {
            const toggle = /** @type {HTMLElement} */ (e.target).closest('.mk-you-note-toggle');
            if (!toggle) return;
            slot.hidden = !slot.hidden;
            toggle.setAttribute('aria-expanded', String(!slot.hidden));
            if (!slot.hidden && !slot.childElementCount) {
                setUpNote(slot, list.notes || '', { label: 'Your note', add: 'Add a note', placeholder: `Why it's on ${list.name}` });
                if (!list.notes) slot.querySelector('[data-edit]').click();
            }
        });
        const badge = `<button type="button" class="mk-you-note-toggle${list.notes ? ' mk-you-note-toggle--has' : ''}"
            title="${esc(list.notes || 'Add a note')}" aria-label="${list.notes ? 'Your note on this book' : 'Add a note on this book'}" aria-expanded="false">${ICON_NOTE}</button>`;
        showNearbyBooks(card.querySelector('.mk-rank-books'), list.books, data.work.key, list.name, { badge, editions: list.editions });
    });
    const shelfCard = section.querySelector('.mk-you-shelf-card:not(.mk-you-list-card)');
    if (shelfCard) {
        const shelf = you.shelf_books;
        const byKey = new Map(shelf.books.map(b => [b.key, b]));
        // Already Read shows when each was finished; a date shelved there would read as one
        const describe = (/** @type {string} */ key) =>
            shelf.shelf === 'Already Read'
                ? byKey.get(key)?.finished
                    ? formatReadDate(byKey.get(key).finished)
                    : 'No date'
                : formatReadDate(byKey.get(key)?.date);
        showNearbyBooks(
            shelfCard.querySelector('.mk-rank-books'),
            shelf.books.map(b => b.key),
            data.work.key,
            'Your shelf',
            { describe, editions: shelf.books.map(b => b.edition).filter(Boolean) }
        );
        const expand = shelfCard.querySelector('.mk-you-expand');
        expand?.addEventListener('click', () => {
            const open = shelfCard.classList.toggle('mk-you-open');
            const timeline = shelfCard.querySelector('.mk-you-timeline');
            shelfCard.querySelector('.mk-rank-books').hidden = open;
            timeline.hidden = !open;
            expand.innerHTML = open ? ICON_COLLAPSE : ICON_EXPAND;
            expand.setAttribute('aria-expanded', String(open));
            // The carousel was laid out hidden, so centre it again once shown
            const carousel = shelfCard.querySelector('ol-carousel');
            if (!open && carousel) requestAnimationFrame(() => centerRankedBook(carousel));
            // Laid out once shown, so it has its width
            if (open && !timeline.dataset.loaded) {
                timeline.dataset.loaded = '1';
                showReadsTimeline(timeline, you.reads, data.work.key);
            }
        });
        expand?.click();
    }
}

/** Fade the strip's edges only on a side with more to scroll to. @param {HTMLElement} strip */
function setUpStripFades(strip) {
    const update = () => {
        const maxScroll = strip.scrollWidth - strip.clientWidth;
        strip.style.setProperty('--fade-l', strip.scrollLeft > 1 ? '24px' : '0px');
        strip.style.setProperty('--fade-r', strip.scrollLeft < maxScroll - 1 ? '24px' : '0px');
    };
    strip.addEventListener('scroll', update, { passive: true });
    window.addEventListener('resize', update);
    strip.querySelectorAll('img').forEach(img => img.addEventListener('load', update));
    update();
}

/** Preview link (as plain text) just below the cover. @param {string} ocaid */
function renderPreviewBelow(ocaid) {
    return `<div class="mk-preview-below">${renderPreviewButton(ocaid)}</div>`;
}

/** Search's ebook_access values, as the access a reader has. */
const EDITION_ACCESS = { public: 'public', borrowable: 'borrow', printdisabled: 'printdisabled' };

/**
 * Fill in the scan-dependent parts (primary action, page previews) once archive.org answers. What a
 * reader can do comes from the edition's own search record, not its work's (which takes the best of
 * all its editions); the scan's metadata only says whether there's a preview.
 * @param {string} ocaid
 * @param {string} editionKey
 * @param {string} workKey
 * @returns {Promise<boolean>} whether the edition has a preview
 */
async function renderScanParts(ocaid, editionKey, workKey) {
    const [scan, accessByEdition] = await Promise.all([
        loadScan(ocaid),
        fetchEditionAccess(workKey).catch(e => {
            console.warn('edition access failed', e);
            return {};
        })
    ]);
    const access = EDITION_ACCESS[accessByEdition[editionKey]] || 'none';
    const loan =
        access === 'borrow'
            ? await loadLoanStatus(ocaid).catch(e => {
                  console.warn('loan status failed', e);
                  return 'available';
              })
            : undefined;
    root.querySelector('.mk-action-primary').innerHTML = renderPrimaryAction(ocaid, access, loan);
    if (!(access === 'public' || (access === 'borrow' && loan === 'available'))) moveSimilarUp();
    if (scan.access === 'none') return false;
    // Page thumbnails only load for public scans; otherwise the Preview pill sits just below the cover
    const previews =
        access === 'public'
            ? await loadPagePreviews(ocaid, scan).catch(e => {
                  console.warn('page previews failed', e);
                  return [];
              })
            : [];
    if (!previews.length) {
        root.querySelector('.mk-cover-frame').insertAdjacentHTML('afterend', renderPreviewBelow(ocaid));
        return true;
    }
    const slot = root.querySelector('.mk-peek-slot');
    slot.innerHTML = renderPeek(previews);
    setUpStripFades(slot.querySelector('.mk-peek-strip'));
    return true;
}

/**
 * When the shown edition has no preview, offer Preview and Search inside from another edition in
 * the same language.
 * @param {any} work @param {any} edition
 */
async function renderOtherEditionPreview(work, edition) {
    const found = await findPreviewEdition(work, edition).catch(e => {
        console.warn('preview edition search failed', e);
        return null;
    });
    if (!found) return null;
    const { ocaid } = found.edition;
    previewEditions.set(ocaid, found.edition);
    root.querySelector('.mk-search-inside')?.remove();
    root.querySelector('.mk-cover-frame').insertAdjacentHTML('afterend', renderPreviewBelow(ocaid) + renderSearchInside(ocaid));
    return ocaid;
}

/** /mockup/ with no key: a reader's already-read shelf to browse into the mockup. */
async function renderShelf() {
    const user = READER;
    if (!user) {
        root.innerHTML = '<div class="mk-loading">Log in, or add ?user=&lt;username&gt;, to browse a reader\'s already-read shelf.</div>';
        return;
    }
    root.innerHTML = '<div class="mk-loading">Loading shelf…</div>';
    const data = await getJSON(`${OL}/people/${encodeURIComponent(user)}/books/already-read.json?limit=500`);
    const entries = data.reading_log_entries || [];
    document.title = `Already read by ${user} | Open Library (mockup)`;
    root.innerHTML = `
      <div class="mk-shelf">
        <h1>Already read by ${esc(user)} <small style="color: var(--mk-muted); font-weight: 400">(${entries.length})</small></h1>
        <ul class="mk-editions">
          ${entries
              .map(e => {
                  const c = coverUrl(e.work.cover_id, 'M');
                  return `
              <li><a href="${esc(mockupHref(e.logged_edition || e.work.key))}">
                ${c ? `<img ${renderCoverSrc(e.work.cover_id, 'M')} alt="" loading="lazy">` : '<div class="mk-nocover"></div>'}
                <div>${esc(e.work.title)}</div>
                <div class="mk-ed-meta">${esc((e.work.author_names || []).join(', '))}</div>
              </a></li>`;
              })
              .join('')}
        </ul>
      </div>`;
}

/**
 * When an edition came out, as a fractional year and how unsure that is, from publish_date's many
 * shapes: "1965", "June 1984", "Aug 01, 1990", "1990-08-01".
 * @param {string} [s]
 * @returns {{time: number, span: number} | null}
 */
function parsePublishDate(s) {
    const year = s?.match(/\b(1[4-9]\d\d|20\d\d)\b/)?.[1];
    if (!year) return null;
    const rest = s.replace(year, '');
    const hasMonth = /jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|\d{4}-\d{1,2}/i.test(s);
    const date = new Date(s);
    if (hasMonth && !Number.isNaN(date.getTime()) && date.getFullYear() === Number(year)) {
        const dayOfYear = (date.getTime() - new Date(Number(year), 0, 1).getTime()) / 864e5;
        const hasDay = /\b\d{1,2}\b/.test(rest.replace(/\d{4}-\d{1,2}(?!-)/, '')) || /\d{4}-\d{1,2}-\d{1,2}/.test(s);
        return { time: Number(year) + dayOfYear / 365.25, span: hasDay ? 1 / 365 : 1 / 12 };
    }
    return { time: Number(year), span: 1 };
}

/**
 * Every edition of the work as a dot on a zoomable timeline, with a few covers called out: the
 * editions section's timeline view.
 * @param {any} work
 */
async function renderTimeline(work) {
    const section = root.querySelector('.mk-editions-timeline');
    if (!section || !work.key?.startsWith('/works/')) return;
    const editions = await fetchEditions(work.key).catch(() => []);
    const thisYear = new Date().getFullYear();
    /** @param {import('./services/editions.js').SlimEdition[]} shown */
    const toItems = shown =>
        shown.flatMap(e => {
            const when = parsePublishDate(e.publish_date);
            if (!when || when.time > thisYear + 1) return [];
            const label = [e.publish_date, (e.publishers || [])[0]].filter(Boolean).join(' · ');
            return [
                {
                    key: e.key,
                    ...when,
                    label,
                    image: e.cover ? `https://covers.openlibrary.org/b/id/${e.cover}-M.jpg` : undefined,
                    href: mockupHref(e.key)
                }
            ];
        });
    if (toItems(editions).length < 2) {
        section.innerHTML = '<p class="mk-timeline-hint">Too few editions with a publish date to show on a timeline.</p>';
        return;
    }
    const timeline = section.querySelector('mk-timeline');
    timeline.items = toItems(filterEditions(editions));
    const byKey = new Map(editions.map(e => [e.key, e]));
    /** @param {string} mode */
    let colorMode = 'cover';
    const colorTimeline = async mode => {
        colorMode = mode;
        const { groupOf, legend } = await bucketEditions(mode, filterEditions(editions), work.key);
        if (colorMode !== mode) return;
        const colors = new Map(legend.map(l => [l.label, l.color]));
        timeline.colorBy = item => colors.get(groupOf(byKey.get(item.key))) || OTHER_COLOR;
        timeline.highlight = null;
        renderLegend(legendEl, legend, timeline);
    };
    const legendEl = section.querySelector('.mk-timeline-legend');
    connectLegend(legendEl, timeline);
    colorTimeline('cover');
    section.closest('.mk-editions-section').addEventListener('mk-editions-filter-change', () => {
        timeline.items = toItems(filterEditions(editions));
        colorTimeline(colorMode);
    });
    section.querySelector('.mk-timeline-color').addEventListener('ol-menu-popover-select', e => colorTimeline(e.detail.value));
}

/**
 * @param {HTMLElement} legendEl
 * @param {{label: string, color: string, uncounted?: boolean}[]} legend
 * @param {any} timeline - the <mk-timeline> it's the legend of, with its items and colorBy set
 */
function renderLegend(legendEl, legend, timeline) {
    // Each entry's count is of the timeline's dots in its colour (bars aren't counted)
    const counts = new Map();
    for (const item of timeline.items) {
        if (item.end != null) continue;
        const color = timeline.colorBy(item);
        counts.set(color, (counts.get(color) || 0) + 1);
    }
    legendEl.innerHTML = legend
        .map(({ label, color, uncounted }) => {
            const text = uncounted ? label : `${label} (${(counts.get(color) || 0).toLocaleString()})`;
            return `<li tabindex="0" data-color="${esc(color)}"><span class="mk-swatch" style="background: ${color}"></span>${esc(text)}</li>`;
        })
        .join('');
}

/**
 * Hovering (or focusing) a legend entry highlights the timeline's items of its colour, plus any
 * pinned one. Pinching
 * (or scrolling sideways) over the legend drives the timeline, so a highlight can be kept while
 * zooming.
 * @param {HTMLElement} legendEl
 * @param {any} timeline - an <mk-timeline>
 */
function connectLegend(legendEl, timeline) {
    /** @param {Event} e */
    const highlightFrom = e => {
        const color = /** @type {HTMLElement} */ (e.target).closest?.('li')?.dataset.color;
        // A pinned item (this book) stays in view whatever's highlighted
        timeline.highlight = color ? item => item.pinned || timeline.colorBy(item) === color : null;
    };
    legendEl.addEventListener('mouseover', highlightFrom);
    legendEl.addEventListener('focusin', highlightFrom);
    legendEl.addEventListener('mouseleave', () => {
        timeline.highlight = null;
    });
    legendEl.addEventListener('focusout', () => {
        timeline.highlight = null;
    });
    legendEl.addEventListener('wheel', e => timeline.handleWheel(e), { passive: false });
}

/** How many of the authors' most read works to show in context (500 is about all of them). */
const AUTHOR_TOP_N = 500;
/** How many of each decade's most read works in the genres (or classes) to show in context. */
const GENRE_DECADE_TOP_N = 10;
/** How many of each decade's most read works to show in context. */
const DECADE_TOP_N = 5;
/** At most this many decades of most read works, the ones nearest the work. */
const MAX_DECADES = 25;

/**
 * The work on a timeline among the rest of its series, its authors' other works, the most read
 * works in its genres and classes, and the most read works of the decades around them, each in a
 * lane of its own, with its authors' lifespans as bars.
 * @param {any} work
 * @param {any} edition - the edition shown, whose cover stands for the work
 * @param {any} solr - the work's search.json doc
 * @param {Promise<import('./services/classifications.js').Classification[]>} classes
 * @param {any[]} authorRecords - the work's /authors/ records
 * @param {{key: string, name: string}[]} series - from loadSeries
 */
async function renderContext(work, edition, solr, classes, authorRecords, series) {
    const seriesIds = series.map(s => s.key.split('/').pop());
    const seriesWorks = fetchSeriesWorks(seriesIds).catch(() => []);
    const readWorks = READER ? fetchReadWorks(READER).catch(() => []) : Promise.resolve([]);
    const genres = Promise.all([fetchWorkTags(work).catch(() => ({})), classes]).then(([tags, found]) => {
        // Dewey and LCC classes only stand in for genre tags when there are none
        const queries = findGenreQueries(tags, found);
        return queries.some(g => !g.isClass) ? queries.filter(g => !g.isClass) : queries;
    });
    const year = solr.first_publish_year;
    const authorKeys = solr.author_key || [];
    const authorWorks = (await fetchAuthorWorks(authorKeys, AUTHOR_TOP_N).catch(() => [])).filter(w => w.first_publish_year);
    // A stray far-too-early date (a misattributed or misdated work) would stretch the whole range
    const sortedYears = authorWorks.map(w => w.first_publish_year).sort((a, b) => a - b);
    const earliest = Math.min(year || Infinity, (sortedYears[Math.floor(sortedYears.length / 10)] ?? Infinity) - 20);
    const byAuthor = authorWorks.filter(w => w.first_publish_year >= earliest);
    const years = [year, ...byAuthor.map(w => w.first_publish_year)].filter(Boolean);
    if (!years.length) return;
    const thisYear = new Date().getFullYear();
    const first = Math.floor(Math.min(...years) / 10) * 10 - 10;
    const last = Math.min(thisYear, Math.max(...years) + 10);
    let decades = [];
    for (let d = first; d <= last; d += 10) decades.push(d);
    const centre = year || (first + last) / 2;
    decades = decades.sort((a, b) => Math.abs(a + 5 - centre) - Math.abs(b + 5 - centre)).slice(0, MAX_DECADES);
    const genreTops = genres.then(gs => (gs.length ? fetchDecadeTops(decades, GENRE_DECADE_TOP_N, `(${gs.map(g => g.q).join(' OR ')})`) : new Map()));
    const [tops, genreList, genreDecadeTops, inSeries, read] = await Promise.all([
        fetchDecadeTops(decades, DECADE_TOP_N),
        genres,
        genreTops,
        seriesWorks,
        readWorks
    ]);

    const THIS_COLOR = GROUP_COLORS[0];
    const AUTHOR_COLOR = GROUP_COLORS[1];
    const SERIES_COLOR = GROUP_COLORS[4];
    const GENRE_COLOR = GROUP_COLORS[2];
    const DECADE_COLOR = GROUP_COLORS[3];
    const READ_COLOR = GROUP_COLORS[5];
    // Lanes top to bottom (2 is the authors' lifespans). This book goes with the rest of its series,
    // if it's in one, else with its authors' works. The genres' and decades' most read and the
    // reader's books share the bottom lane, with their images in the row under the axis; the rest
    // go above.
    const LANES = new Map([
        [THIS_COLOR, inSeries.length ? 0 : 1],
        [SERIES_COLOR, 0],
        [AUTHOR_COLOR, 1],
        [GENRE_COLOR, 3],
        [DECADE_COLOR, 3],
        [READ_COLOR, 3]
    ]);
    const BELOW = new Set([GENRE_COLOR, DECADE_COLOR, READ_COLOR]);
    /** @type {Map<string, {item: any, color: string}>} */
    const entries = new Map();
    /**
     * @param {import('./services/context.js').ContextWork} w
     * @param {string} color
     * @param {string} [note]
     */
    const add = (w, color, note) => {
        if (!w.first_publish_year || entries.has(w.key)) return;
        const label = [w.title, (w.author_name || []).join(', '), w.first_publish_year, note].filter(Boolean).join(' · ');
        // Opens on the edition shown, as /works/ does with ?edition=
        const base = mockupHref(w.key);
        const href = w.edition ? `${base}${base.includes('?') ? '&' : '?'}edition=key:${encodeURIComponent(w.edition)}` : base;
        entries.set(w.key, {
            color,
            item: {
                key: w.key,
                time: w.first_publish_year,
                span: 1,
                label,
                image: w.cover_i ? `https://covers.openlibrary.org/b/id/${w.cover_i}-M.jpg` : undefined,
                href,
                pinned: color === THIS_COLOR,
                lane: LANES.get(color),
                row: BELOW.has(color) ? 'below' : 'above'
            }
        });
    };
    add(
        {
            key: work.key,
            title: work.title,
            author_name: solr.author_name,
            first_publish_year: year,
            cover_i: [...(edition.covers || []), ...(work.covers || [])].find(c => c > 0)
        },
        THIS_COLOR,
        'this book'
    );
    for (const w of inSeries) {
        const i = series.findIndex((_, j) => w.series_key?.includes(seriesIds[j]));
        const s = series[Math.max(0, i)];
        const position = i >= 0 ? w.series_position?.[w.series_key.indexOf(seriesIds[i])] : undefined;
        add(w, SERIES_COLOR, position ? `book ${position} of ${s.name}` : `in ${s.name}`);
    }
    for (const w of byAuthor) add(w, AUTHOR_COLOR);
    // Books the reader has read, within the years the decades span
    const readHere = read.filter(w => w.first_publish_year >= first && w.first_publish_year < last + 10);
    for (const w of readHere) add(w, READ_COLOR, `read by ${READER}`);
    const genreNames = genreList.map(g => g.name).join(', ');
    for (const [d, docs] of genreDecadeTops) {
        docs.forEach((w, i) => add(w, GENRE_COLOR, `#${i + 1} most read in ${genreNames} of the ${d}s`));
    }
    for (const [d, docs] of tops) {
        docs.forEach((w, i) => add(w, DECADE_COLOR, `#${i + 1} most read of the ${d}s`));
    }
    if (entries.size < 2) return;
    const lifespans = authorRecords.flatMap(a => {
        const born = Number(extractYear(a.birth_date));
        if (!born) return [];
        const died = Number(extractYear(a.death_date));
        return [
            {
                key: a.key,
                time: born,
                end: died || thisYear + 1,
                ongoing: !died,
                label: `${a.name} · ${born}–${died || ''}`,
                href: `${OL}${a.key}`,
                lane: 2
            }
        ];
    });

    const section = root.querySelector('.mk-context-section');
    section.hidden = false;
    const timeline = section.querySelector('mk-timeline');
    timeline.items = [...entries.values()].map(e => e.item).concat(lifespans);
    timeline.colorBy = item => (item.end != null ? AUTHOR_COLOR : entries.get(item.key)?.color || OTHER_COLOR);
    const authors = (solr.author_name || []).join(', ');
    const legendEl = section.querySelector('.mk-timeline-legend');
    renderLegend(
        legendEl,
        [
            { label: 'This book', color: THIS_COLOR, uncounted: true },
            ...(inSeries.length ? [{ label: `In ${series.map(s => s.name).join(', ')}`, color: SERIES_COLOR }] : []),
            ...(byAuthor.length ? [{ label: `By ${authors}`, color: AUTHOR_COLOR }] : []),
            ...(genreList.length ? [{ label: `Most read in ${genreList.map(g => g.name).join(', ')}`, color: GENRE_COLOR }] : []),
            { label: 'Most read of their decade', color: DECADE_COLOR },
            ...(readHere.length ? [{ label: "Books you've read", color: READ_COLOR }] : [])
        ],
        timeline
    );
    connectLegend(legendEl, timeline);
}

/** Colours for the timeline's "Color by" groups, most common group first. */
const GROUP_COLORS = ['#b0413e', '#2f6f9f', '#3f8f5a', '#c58b1c', '#7a4fa0', '#2a9d9a', '#c0607d', '#7d7a2e'];
/** The catch-all buckets' colours */
const OTHER_COLOR = 'rgba(61, 61, 66, .55)';
const MULTI_COLOR = 'rgba(61, 61, 66, .35)';
const UNKNOWN_COLOR = 'rgba(61, 61, 66, .18)';

/**
 * @typedef {object} EditionBuckets
 * @property {(e: any) => string} groupOf - an edition's bucket's label
 * @property {{label: string, color: string, catchAll?: boolean}[]} legend - every bucket, in legend
 *     order; catch-alls ("No cover", "Other languages"...) go last when grouping
 */

/**
 * Bucket editions for the timeline's "Color by" and the editions' "Group by".
 * @param {'cover'|'language'|'access'} by
 * @param {import('./services/editions.js').SlimEdition[]} editions - the ones shown; languages
 *   get their own bucket by how common they are among these
 * @param {string} workKey
 * @returns {Promise<EditionBuckets>}
 */
async function bucketEditions(by, editions, workKey) {
    if (by === 'language') return bucketByLanguage(editions);
    if (by === 'access') return bucketByAccess(await fetchEditionAccess(workKey).catch(() => ({})));
    return bucketByCover();
}

/**
 * Editions by whether they have a cover.
 * @returns {EditionBuckets}
 */
function bucketByCover() {
    return {
        groupOf: e => (e?.cover ? 'Has cover' : 'No cover'),
        legend: [
            { label: 'Has cover', color: GROUP_COLORS[0] },
            { label: 'No cover', color: OTHER_COLOR, catchAll: true }
        ]
    };
}

const ACCESS_LEVELS = [
    { value: 'public', label: 'Public', color: '#3f8f5a' },
    { value: 'borrowable', label: 'Borrowable', color: '#2f6f9f' },
    { value: 'printdisabled', label: 'Preview only', color: '#c58b1c' }
];

/**
 * Editions by their ebook access level.
 * @param {Record<string, string>} access - edition key → ebook_access, without the no-ebook ones
 * @returns {EditionBuckets}
 */
function bucketByAccess(access) {
    const labels = new Map(ACCESS_LEVELS.map(l => [l.value, l.label]));
    const counts = new Map();
    for (const level of Object.values(access)) counts.set(level, (counts.get(level) || 0) + 1);
    return {
        groupOf: e => labels.get(access[e?.key]) || 'No ebook',
        legend: [
            ...ACCESS_LEVELS.filter(l => counts.get(l.value)).map(l => ({ label: l.label, color: l.color })),
            { label: 'No ebook', color: OTHER_COLOR, catchAll: true }
        ]
    };
}

/**
 * Editions by their (first) language: the most common get their own bucket, the rest share one.
 * @param {import('./services/editions.js').SlimEdition[]} editions
 * @returns {EditionBuckets}
 */
function bucketByLanguage(editions) {
    /** @param {any} e @returns {string} a language key, or 'multi' or '' */
    const languageOf = e => (e?.languages.length > 1 ? 'multi' : e?.languages[0] || '');
    const counts = new Map();
    for (const e of editions) {
        const lang = languageOf(e);
        counts.set(lang, (counts.get(lang) || 0) + 1);
    }
    const top = [...counts]
        .filter(([lang]) => lang && lang !== 'multi')
        .sort((a, b) => b[1] - a[1])
        .slice(0, GROUP_COLORS.length);
    const colors = new Map(top.map(([lang], i) => [lang, GROUP_COLORS[i]]));
    const others = [...counts.keys()].some(lang => lang && lang !== 'multi' && !colors.has(lang));
    return {
        groupOf: e => {
            const lang = languageOf(e);
            if (lang === 'multi') return 'Multiple languages';
            if (!lang) return 'Unknown language';
            return colors.has(lang) ? languageName(lang) : 'Other languages';
        },
        legend: [
            ...top.map(([lang]) => ({ label: languageName(lang), color: colors.get(lang) })),
            ...(others ? [{ label: 'Other languages', color: OTHER_COLOR, catchAll: true }] : []),
            ...(counts.has('multi') ? [{ label: 'Multiple languages', color: MULTI_COLOR, catchAll: true }] : []),
            ...(counts.has('') ? [{ label: 'Unknown language', color: UNKNOWN_COLOR, catchAll: true }] : [])
        ]
    };
}

/** Fewest works (besides this one, its authors' and those in earlier carousels) a "Similar to this" carousel needs to be worth showing. */
const SIMILAR_MIN_WORKS = 6;
/** Most works in a "Similar to this" carousel. */
const SIMILAR_ROW_SIZE = 12;
/** Carousels requested at a time; many combinations turn out empty and stay hidden. */
const SIMILAR_BATCH = 6;
/** Carousels shown at first, and added by each "Show more carousels" (as far as there are any). */
const SIMILAR_FIRST_SHOWN = 3;
const SIMILAR_MORE_SHOWN = 4;
/** Most works a "Similar to this" carousel may draw from: a bigger set (e.g. LCC PN, 400K works) says little about the book. Applies to the carousel's whole query, so a broad feature can still narrow an intersection. */
const SIMILAR_MAX_SET = 100000;

/**
 * @typedef {object} SimilarRow
 * @property {string} kind - what its books share with this one, e.g. "Genres" or "Dewey 823"
 * @property {string} name - e.g. "Romance · Classics"
 * @property {string} q - search.json query for its books
 * @property {string} [sort] - search.json sort; relevance when empty
 */

/**
 * @typedef {object} SimilarFeature
 * @property {'author'|'audience'|'subject'|'genre'|'person'|'place'|'time'|'class'|'era'|'length'} kind
 * @property {string} label - heading of its own carousel, e.g. "Set in" or "Dewey 618"
 * @property {string} name - e.g. "Boston"
 * @property {string} q - search.json query for works with it
 * @property {number} [count] - works with it under the section's filters
 * @property {SimilarFeature[]} [members] - the features collapsed into it (see collapseSimilarFeatures)
 */

/** How a feature's kind reads in a pair's heading, in the order a pair names them. */
const FEATURE_KIND_NAMES = {
    author: 'Author',
    audience: 'Audience',
    subject: 'Subject',
    genre: 'Genre',
    person: 'Person',
    place: 'Place',
    time: 'Time',
    class: 'Class',
    era: 'Era',
    length: 'Length'
};
const FEATURE_KINDS = Object.keys(FEATURE_KIND_NAMES);
/** Kinds whose features pair with each other; two eras, classes or places mostly restate one another. */
const SELF_PAIRING_KINDS = ['subject', 'genre'];
/**
 * Works the catalogue marks as fiction: the Fiction tag, a genre or subgenre (only given to
 * fiction), the Fiction subject, or a fiction-only class.
 */
const FICTION_QUERY = [
    'literary_form_key:OL183T',
    'genre_key:*',
    'subgenre_key:*',
    'subject_key:fiction',
    `lcc_sort:${FICTION_LCC}*`,
    ...FICTION_DDC.filter(prefix => /^\d/.test(prefix)).map(prefix => `ddc_sort:${prefix}*`)
].join(' OR ');
/**
 * A Library of Congress class outside language and literature (P), as lcc_sort writes it: nonfiction.
 * Checked on fetched works rather than searched, as a range this broad times search out.
 */
const NONFICTION_LCC = /^[A-NQ-Z]/;
/** Works the catalogue marks as nonfiction: the Nonfiction tag, or a Dewey class outside literature. */
const NONFICTION_QUERY = 'literary_form_key:OL184T OR ddc_sort:[000 TO 799.99] OR ddc_sort:[900 TO 999.99]';

/**
 * Whether a work is fiction or nonfiction, as far as the catalogue can tell (see isFiction), the
 * Fiction subject and a Dewey or LCC class outside literature counting too; null when it can't tell.
 * @param {any} work
 * @param {import('./services/tags.js').WorkTags} tags
 * @param {any} solr - the work's search doc, with ddc_sort and lcc_sort
 * @returns {'fiction'|'nonfiction'|null}
 */
function detectForm(work, tags, solr) {
    if (tags.literaryForms.some(t => t.name.toLowerCase() === 'nonfiction')) return 'nonfiction';
    if (isFiction(tags, solr) || (work.subjects || []).some(s => /\bfiction\b/i.test(s))) return 'fiction';
    if (/^[0-79]\d\d/.test(solr.ddc_sort || '') || NONFICTION_LCC.test(solr.lcc_sort || '')) return 'nonfiction';
    return null;
}

/** Works for children, as their subjects say; any other is taken to be for adults. */
const JUVENILE_QUERY = "subject_key:(juvenile_fiction OR juvenile_literature OR children's_fiction)";

/**
 * Whether a work is for children: its subjects call it juvenile fiction or literature, or children's fiction.
 * @param {any} work
 */
function isForChildren(work) {
    return (work.subjects || []).some(s => /juvenile (fiction|literature)|children's fiction/i.test(s));
}
/** Rarest features (see compareRarity), paired with each other and with SIMILAR_PARTNERS broader ones. */
const SIMILAR_ANCHORS = 8;
/** Least broad features of SIMILAR_RARE works or more, each paired with every anchor: a broad partner leaves a rare anchor room. */
const SIMILAR_PARTNERS = 12;
/** Fewest works a feature needs to be paired: a rarer one's pairs seldom reach SIMILAR_PAIR_MIN. */
const SIMILAR_ANCHOR_MIN = 50;
/** Fewest works a pair needs: enough to fill a carousel after earlier ones take their share. */
const SIMILAR_PAIR_MIN = 12;
/** Works below which a feature or pair is rare enough: among those, more books (surviving de-duplication better) come first. */
const SIMILAR_RARE = 1000;
/** Share of its smaller feature's works above which a pair adds nothing, its features meaning the same (often a subject and its translation). */
const SIMILAR_REDUNDANT = 0.8;

/**
 * Order by rarity, all under SIMILAR_RARE being rare enough, among which bigger sets come first.
 * @param {{count: number}} m
 * @param {{count: number}} n
 */
function compareRarity(m, n) {
    return Math.max(m.count, SIMILAR_RARE) - Math.max(n.count, SIMILAR_RARE) || n.count - m.count;
}
/** Words of subjects about a book's form, audience or cataloguing rather than its content. */
const SIMILAR_FILLER_WORDS = new Set(
    (
        "fiction fictional literature juvenile children children's general in into from and for english american " +
        'translations translation language materials accelerated reader pictorial works classics history stories ' +
        'spanish french german ficción juvenil literatura'
    ).split(' ')
);
/**
 * A feature's name for a carousel title: a subject without a trailing ", fiction", which the
 * carousels' fiction filter already says.
 * @param {SimilarFeature} feature
 */
function formatFeatureName(feature) {
    return feature.kind === 'subject' ? feature.name.replace(/(,|--)\s*fiction$/i, '') : feature.name;
}

/**
 * Whether a subject is all filler words, e.g. "American fiction" but not "Fiction, suspense".
 * @param {string} subject
 */
function isFillerSubject(subject) {
    return subject
        .toLowerCase()
        .split(/[^\p{L}']+/u)
        .filter(Boolean)
        .every(w => SIMILAR_FILLER_WORDS.has(w));
}

/**
 * Whether two features' names share a word, e.g. "Boys" and "Teenage boys": one is often a subset
 * of the other, or both the same thing, so books with both are mostly books with either.
 * @param {SimilarFeature} a
 * @param {SimilarFeature} b
 */
function shareNameWord(a, b) {
    const words = listNameWords(a.name);
    return listNameWords(b.name).some(w => words.includes(w));
}

/**
 * A name's telling words, singular, e.g. "High schools" → ["high", "school"].
 * @param {string} name
 */
function listNameWords(name) {
    return name
        .toLowerCase()
        .split(/[^\p{L}']+/u)
        .filter(w => w.length > 2 && w !== 'the' && !SIMILAR_FILLER_WORDS.has(w))
        .map(w => w.replace(/(?<!s)s$/, ''));
}

/**
 * Spans of first publication a work falls in, narrowest first: its year if this year or last,
 * its decade from 1900 on, or before then its century (calendar-style, 1800–1899 is the 19th):
 * decades cover the 20th and 21st centuries better.
 * @param {number} [year]
 * @returns {{name: string, q: string}[]}
 */
function listEras(year) {
    if (!year) return [];
    const thisYear = new Date().getFullYear();
    const decade = Math.floor(year / 10) * 10;
    const century = Math.floor(year / 100) * 100;
    return [
        ...(year === thisYear ? [{ name: 'This year', q: `first_publish_year:${year}` }] : []),
        ...(year === thisYear - 1 ? [{ name: 'Last year', q: `first_publish_year:${year}` }] : []),
        ...(decade >= 1900 ? [{ name: `${decade}s`, q: `first_publish_year:[${decade} TO ${decade + 9}]` }] : []),
        ...(year > 0 && century < 1900 ? [{ name: `${ordinal(century / 100 + 1)} century`, q: `first_publish_year:[${century} TO ${century + 99}]` }] : [])
    ];
}

/**
 * A work's length as a feature, if it's notably short or long: in between says little.
 * Under 200 pages is the usual line for a quick read (most novellas and short novels).
 * @param {number|undefined} pages - its median page count
 * @returns {{name: string, q: string}[]}
 */
function findLength(pages) {
    if (pages && pages < 200) return [{ name: 'Quick reads', q: 'number_of_pages_median:[1 TO 199]' }];
    if (pages >= 600) return [{ name: 'Long-haul reads', q: 'number_of_pages_median:[600 TO *]' }];
    return [];
}

/**
 * Everything a work could share with others for "Similar to this": its audience if for children, its authors, subjects (bar
 * isFillerSubject), genres, people, places, time,
 * Dewey and LCC classes, publication eras and length, spellings of one feature collapsed (see collapseSimilarFeatures).
 * @param {any} work
 * @param {any} solr - the work's search doc
 * @param {import('./services/tags.js').WorkTags} tags
 * @param {import('./services/classifications.js').Classification[]} classes
 * @returns {SimilarFeature[]}
 */
function listSimilarFeatures(work, solr, tags, classes) {
    /** @param {string} s */
    const quote = s => `"${s.replaceAll('"', '')}"`;
    const time = work.subject_times?.[0];
    const genres = findGenreQueries(tags, []);
    const authorNames = solr.author_name || [];
    const subjects = filterGenericSubjects(work.subjects || []).filter(s => !isFillerSubject(s));
    // The first 40 subjects counting each subject's spellings once, as they collapse into one feature
    const firstSubjects = new Set([...new Set(subjects.map(normalizeSubject))].slice(0, 40));
    return collapseSimilarFeatures([
        // For adults' books, juvenile fiction is filtered out of every carousel instead
        ...(isForChildren(work) ? [{ kind: 'audience', label: 'For', name: 'Children', q: JUVENILE_QUERY }] : []),
        ...(solr.author_key || []).slice(0, 2).map((k, i) => ({ kind: 'author', label: 'By', name: authorNames[i] || k, q: `author_key:${k}` })),
        ...subjects.filter(s => firstSubjects.has(normalizeSubject(s))).map(s => ({ kind: 'subject', label: 'Subject', name: s, q: buildSubjectQuery(s) })),
        ...genres.map(g => ({ kind: 'genre', label: 'Genre', name: g.name, q: g.q })),
        // One-word names are mostly characters' first names, which match unrelated books
        ...(work.subject_people || [])
            .filter(p => p.includes(' '))
            .slice(0, 4)
            .map(p => ({ kind: 'person', label: 'About', name: p, q: `person:${quote(p)}` })),
        ...(work.subject_places || []).slice(0, 4).map(p => ({ kind: 'place', label: 'Set in', name: p, q: `place:${quote(p)}` })),
        ...(time ? [{ kind: 'time', label: 'Set in', name: time, q: `time:${quote(time)}` }] : []),
        ...classes.map(c => ({ kind: 'class', label: `${c.scheme === 'DDC' ? 'Dewey' : 'LCC'} ${c.code}`, name: c.shortName, q: `${c.field}:${c.query}` })),
        ...listEras(solr.first_publish_year).map(e => ({ kind: 'era', label: 'Published', name: e.name, q: e.q })),
        ...findLength(solr.number_of_pages_median).map(l => ({ kind: 'length', label: 'Length', name: l.name, q: l.q }))
    ]);
}

/** The GENRE_ALIASES genre each alias belongs to, by "q:<query>" or "subject:<normalizeSubject name>". */
const GENRE_OF_ALIAS = new Map(
    Object.entries(GENRE_ALIASES).flatMap(([genre, aliases]) => [
        ...(aliases.queries || []).map(q => /** @type {[string, string]} */ ([`q:${q}`, genre])),
        ...aliases.subjects.map(s => /** @type {[string, string]} */ ([`subject:${normalizeSubject(s)}`, genre]))
    ])
);

/**
 * What a feature means, the same for every spelling of it: its GENRE_ALIASES genre, else for a
 * subject, genre or class its normalized name (so a subject named like a class is that class), else its query.
 * @param {SimilarFeature} f
 */
function findFeatureIdentity(f) {
    const name = f.kind === 'subject' ? normalizeSubject(f.name) : f.kind === 'genre' || f.kind === 'class' ? f.name.toLowerCase() : null;
    const genre = GENRE_OF_ALIAS.get(`q:${f.q}`) || (f.kind === 'subject' && GENRE_OF_ALIAS.get(`subject:${name}`));
    if (genre) return `alias:${genre}`;
    return name === null ? `${f.kind}:${f.q}` : `name:${name}`;
}

/**
 * Features meaning the same (see findFeatureIdentity) as one, matching works with any of them. A
 * GENRE_ALIASES genre also matches every alias listed for it, the book's own spellings being an
 * accident of cataloguing: its carousel should be the genre's, whichever spelling the book has.
 * @param {SimilarFeature[]} features
 * @returns {SimilarFeature[]}
 */
function collapseSimilarFeatures(features) {
    return [...Map.groupBy(features, findFeatureIdentity)].map(([identity, members]) => {
        const genre = identity.startsWith('alias:') ? identity.slice('alias:'.length) : null;
        if (!genre && members.length === 1 && members[0].kind !== 'subject') return members[0];
        const aliases = genre ? GENRE_ALIASES[genre] : { queries: [], subjects: [] };
        const subjects = [...aliases.subjects, ...members.filter(f => f.kind === 'subject').flatMap(f => listFictionSpellings(f.name))];
        const clauses = [
            ...new Set([...(aliases.queries || []), ...members.filter(f => f.kind !== 'subject').map(f => f.q)]),
            ...(subjects.length ? [buildSubjectQuery(...subjects)] : [])
        ];
        // Named as a genre if any member is one, else a class, else by its plainest spelling, e.g. "Librarians" over "Librarians--Fiction"
        const base =
            members.find(f => f.kind === 'genre') ||
            members.find(f => f.kind === 'class') ||
            members.find(f => normalizeSubject(f.name) === f.name.toLowerCase()) ||
            members[0];
        return {
            kind: genre ? 'genre' : base.kind,
            label: genre ? 'Genre' : base.label,
            name: genre || base.name,
            q: clauses.length > 1 ? `(${clauses.join(' OR ')})` : clauses[0],
            ...(members.length > 1 ? { members } : {})
        };
    });
}

/**
 * The carousels to offer for a work, most telling first. Its features are counted under the
 * section's filters, and those on too few books dropped. Books sharing several traits are more like
 * it than books sharing one, so pairs lead: every pair with books enough to fill a carousel whose
 * features don't just restate each other, by lift (how many times more often its features go
 * together than chance would have them: a real niche, not a coincidental overlap), with each
 * feature's pairs spread out so no one feature fills the section. Only pairs with an anchor (one
 * of the SIMILAR_ANCHORS rarest features of SIMILAR_ANCHOR_MIN works or more, or the audience) are
 * counted, its partner another anchor or one of the SIMILAR_PARTNERS least broad features, so pairs
 * of two broad features go unshown. Before the pairs come works sharing the
 * most of its subjects (as the site's "Available books like this one" finds them); single features
 * follow, rarest first. See compareRarity for what rarest means.
 * @param {any} work
 * @param {SimilarFeature[]} features - from listSimilarFeatures
 * @param {string} filters - query clauses every carousel adds
 * @returns {Promise<{rows: SimilarRow[], total: number, counted: SimilarFeature[], counts: {a: SimilarFeature, b: SimilarFeature, count: number, affinity: number, lift: number|null}[], anchors: SimilarFeature[], partners: SimilarFeature[], ordered: {a: SimilarFeature, b: SimilarFeature}[]}>}
 */
async function planSimilarRows(work, features, filters) {
    // key:* counts every work under the filters, the base rate lift compares against; it can time out
    const [total, ...counts] = await countWorksBatch([`(key:*) ${filters}`, ...features.map(f => `(${f.q}) ${filters}`)]);
    const counted = features.map((f, i) => ({ ...f, count: counts[i] ?? 0 }));
    const pool = counted.filter(f => f.count >= SIMILAR_MIN_WORKS).sort(compareRarity);
    /** @type {(a: SimilarFeature, b: SimilarFeature) => boolean} */
    const canPair = (a, b) => (a.kind !== b.kind || SELF_PAIRING_KINDS.includes(a.kind)) && !shareNameWord(a, b);
    // A pair has no more works than its smaller feature, so the tiniest leave the slots to ones that
    // can pair. An audience is always an anchor, being what narrows a broad feature to books for children
    const pairable = pool.filter(f => f.count >= SIMILAR_ANCHOR_MIN && f.kind !== 'audience');
    const anchors = [...pairable.slice(0, SIMILAR_ANCHORS), ...pool.filter(f => f.kind === 'audience')];
    const partners = pairable.filter(f => f.count >= SIMILAR_RARE && !anchors.includes(f)).slice(0, SIMILAR_PARTNERS);
    const candidates = [...listPairs(anchors), ...anchors.flatMap(a => partners.map(b => /** @type {[SimilarFeature, SimilarFeature]} */ ([a, b])))].filter(
        ([a, b]) => canPair(a, b)
    );
    const pairCounts = await countWorksBatch(candidates.map(([a, b]) => `(${a.q} AND ${b.q}) ${filters}`));
    const pairs = candidates.map(([a, b], i) => {
        const [x, y] = [a, b].sort((m, n) => FEATURE_KINDS.indexOf(m.kind) - FEATURE_KINDS.indexOf(n.kind) || m.q.localeCompare(n.q));
        const count = pairCounts[i] ?? 0;
        // Lift without the total, which is the same for every pair, so orders them the same
        const affinity = count / (x.count * y.count);
        return { a: x, b: y, count, affinity, lift: total ? affinity * total : null };
    });
    const kept = pairs.filter(p => p.count >= SIMILAR_PAIR_MIN && p.count < SIMILAR_REDUNDANT * Math.min(p.a.count, p.b.count));
    // Highest lift first, but a feature's later pairs wait until every feature has had a turn
    const byCount = [...kept].sort((m, n) => n.affinity - m.affinity);
    const ordered = [];
    const uses = new Map();
    for (let turns = 1; ordered.length < byCount.length; turns++) {
        for (const p of byCount) {
            if (ordered.includes(p) || (uses.get(p.a) || 0) >= turns || (uses.get(p.b) || 0) >= turns) continue;
            ordered.push(p);
            uses.set(p.a, (uses.get(p.a) || 0) + 1);
            uses.set(p.b, (uses.get(p.b) || 0) + 1);
        }
    }
    const subjects = findRelatedSubjects(work.subjects || []);
    const rows = [
        ...(subjects.length > 1 ? [{ kind: 'Shares subjects', name: 'Books like this one', q: `subject:(${subjects.map(s => `"${s}"`).join(' OR ')})` }] : []),
        ...ordered.map(({ a, b }) => ({
            kind: a.kind === b.kind ? `${FEATURE_KIND_NAMES[a.kind]}s` : `${FEATURE_KIND_NAMES[a.kind]} & ${FEATURE_KIND_NAMES[b.kind].toLowerCase()}`,
            name: `${formatFeatureName(a)} · ${formatFeatureName(b)}`,
            q: `${a.q} AND ${b.q}`,
            sort: 'readinglog'
        })),
        // The author section already shows each author's books
        ...pool.filter(f => f.kind !== 'author').map(f => ({ kind: f.label, name: formatFeatureName(f), q: f.q, sort: 'readinglog' }))
    ];
    return { rows, total: total ?? 0, counted, counts: pairs, anchors, partners, ordered };
}

/**
 * Why each of a work's subjects, people, places and times isn't a feature, for the debug panel.
 * @param {any} work
 * @param {SimilarFeature[]} features - from listSimilarFeatures
 * @returns {{kind: string, value: string, reason: string}[]}
 */
function listSkippedValues(work, features) {
    const used = new Set(features.map(f => `${f.kind}|${f.name}`));
    const mergedInto = new Map(features.flatMap(f => (f.members || []).map(m => [`${m.kind}|${m.name}`, f.name])));
    /** @param {string} s */
    const explainSubject = s => {
        if (mergedInto.has(`subject|${s}`)) return `merged into ${mergedInto.get(`subject|${s}`)}`;
        if (!filterGenericSubjects([s]).length) return 'generic';
        if (isFillerSubject(s)) return 'only filler words';
        return 'duplicate, or past the first 40';
    };
    return [
        ...[...new Set(work.subjects || [])].filter(s => !used.has(`subject|${s}`)).map(s => ({ kind: 'subject', value: s, reason: explainSubject(s) })),
        ...(work.subject_people || [])
            .filter(p => !used.has(`person|${p}`))
            .map(p => ({ kind: 'person', value: p, reason: p.includes(' ') ? 'past the first 4' : 'one-word name' })),
        ...(work.subject_places || []).filter(p => !used.has(`place|${p}`)).map(p => ({ kind: 'place', value: p, reason: 'past the first 4' })),
        ...(work.subject_times || []).slice(1).map(t => ({ kind: 'time', value: t, reason: 'only the first time is used' }))
    ];
}

/**
 * Show how "Similar to this" was planned: its filters, every feature's count and fate, every pair
 * counted and why it was kept or not, and what never became a feature.
 * @param {HTMLElement} section
 * @param {any} work
 * @param {SimilarFeature[]} features - from listSimilarFeatures
 * @param {string} filters
 * @param {'fiction'|'nonfiction'|null} form - from detectForm
 * @param {Awaited<ReturnType<typeof planSimilarRows>>} plan
 */
function showSimilarDebug(section, work, features, filters, form, plan) {
    const { counted, counts, anchors, partners, ordered } = plan;
    const pool = counted.filter(f => f.count >= SIMILAR_MIN_WORKS).sort(compareRarity);
    /** @param {SimilarFeature} f */
    const describeFeature = f => {
        if (f.count < SIMILAR_MIN_WORKS) return `dropped: under ${SIMILAR_MIN_WORKS} books`;
        const notes = [];
        if (anchors.includes(f)) notes.push('anchor');
        else if (partners.includes(f)) notes.push('partner');
        else if (f.count < SIMILAR_ANCHOR_MIN) notes.push(`not paired: under ${SIMILAR_ANCHOR_MIN}`);
        else if (f.count < SIMILAR_RARE) notes.push(`not paired: past the ${SIMILAR_ANCHORS} anchors`);
        else notes.push(`not paired: past the ${SIMILAR_PARTNERS} partners`);
        notes.push(f.kind === 'author' ? 'no carousel of its own' : `own carousel #${pool.filter(g => g.kind !== 'author').indexOf(f) + 1}`);
        return notes.join('; ');
    };
    /** @param {{a: SimilarFeature, b: SimilarFeature, count: number}} p */
    const describePair = p => {
        const at = ordered.findIndex(o => o.a === p.a && o.b === p.b);
        if (at >= 0) return `kept: pair #${at + 1}`;
        if (p.count < SIMILAR_PAIR_MIN) return `too few: under ${SIMILAR_PAIR_MIN}`;
        const smaller = p.a.count < p.b.count ? p.a : p.b;
        return `redundant: ${Math.round((p.count / smaller.count) * 100)}% of ${smaller.name}`;
    };
    /** @type {(part: number, whole: number) => string} */
    const formatShare = (part, whole) => (whole ? `${((part / whole) * 100).toFixed(part / whole < 0.01 ? 2 : 0)}%` : '–');
    const keptFirst = [...counts].sort((m, n) => {
        const i = ordered.findIndex(o => o.a === m.a && o.b === m.b);
        const j = ordered.findIndex(o => o.a === n.a && o.b === n.b);
        return (i < 0 ? Infinity : i) - (j < 0 ? Infinity : j) || n.count - m.count;
    });
    const skipped = listSkippedValues(work, features);
    section.querySelector('.mk-similar-debug-body').innerHTML = `
      <p><b>Form:</b> ${form ? `${form}, so only ${form} (or works that can't be told) shows` : "can't tell, so not filtered"}</p>
      <p><b>Audience:</b> ${isForChildren(work) ? 'children (a juvenile subject)' : 'adults (no juvenile subject), so juvenile books are filtered out'}</p>
      <p><b>Filters on every count and carousel:</b> <code>${esc(filters)}</code> (${plan.total ? plan.total.toLocaleString() : 'unknown number of'} works)</p>
      <p>Rarity: under ${SIMILAR_RARE} books counts as rare enough (bigger first); above it, fewer books first. Pairs need ${SIMILAR_PAIR_MIN}+ books and under ${SIMILAR_REDUNDANT * 100}% of their smaller feature, and go highest lift first: both × total ÷ (first × second), how many times more often the two go together than by chance. Carousels over ${SIMILAR_MAX_SET.toLocaleString()} works (unfiltered) are hidden. Opening this panel also shows hidden carousels, faded, with why.</p>
      <h4>Features (${counted.length}), rarest first</h4>
      <table>
        <tr><th>Kind</th><th>Name</th><th>Books</th><th>Status</th><th>Query</th></tr>
        ${[...pool, ...counted.filter(f => f.count < SIMILAR_MIN_WORKS)]
            .map(
                f =>
                    `<tr><td>${esc(f.kind)}</td><td>${esc(f.name)}${f.members ? `<br><small>= ${f.members.map(m => esc(`${m.name} (${m.kind})`)).join(', ')}</small>` : ''}</td><td>${f.count.toLocaleString()}</td><td>${esc(describeFeature(f))}</td><td><code>${esc(f.q)}</code></td></tr>`
            )
            .join('')}
      </table>
      <h4>Pairs counted (${counts.length}), ${ordered.length} kept</h4>
      <table>
        <tr><th>Pair</th><th>Both</th><th>First</th><th>Second</th><th>Share of first</th><th>Share of second</th><th>Lift</th><th>Status</th></tr>
        ${keptFirst
            .map(
                p =>
                    `<tr><td>${esc(p.a.name)} · ${esc(p.b.name)}</td><td>${p.count.toLocaleString()}</td><td>${p.a.count.toLocaleString()}</td><td>${p.b.count.toLocaleString()}</td><td>${formatShare(p.count, p.a.count)}</td><td>${formatShare(p.count, p.b.count)}</td><td>${p.lift === null ? '–' : p.lift.toFixed(1)}</td><td>${esc(describePair(p))}</td></tr>`
            )
            .join('')}
      </table>
      <h4>Not features (${skipped.length})</h4>
      <table>
        <tr><th>Kind</th><th>Value</th><th>Why</th></tr>
        ${skipped.map(x => `<tr><td>${esc(x.kind)}</td><td>${esc(x.value)}</td><td>${esc(x.reason)}</td></tr>`).join('')}
      </table>`;
}

/**
 * Every pair of a list's items, in order.
 * @template T
 * @param {T[]} items
 * @returns {[T, T][]}
 */
function listPairs(items) {
    return items.flatMap((a, i) => items.slice(i + 1).map(b => /** @type {[T, T]} */ ([a, b])));
}

/**
 * Move "Similar to this" up under the table of contents, for a book that can't be read or borrowed
 * right now: readable books like it are then the most useful thing the page can offer.
 */
function moveSimilarUp() {
    root.querySelector('.mk-toc-section').after(root.querySelector('.mk-similar'));
}

/**
 * Fill in "Similar to this": carousels of books sharing this one's subjects, genres, setting or
 * class, planned once the section nears the screen, and again when "Readable only" is toggled.
 * @param {any} work
 * @param {any} solr - the work's search doc
 * @param {Promise<import('./services/classifications.js').Classification[]>} classes
 */
async function renderSimilar(work, solr, classes) {
    const section = root.querySelector('.mk-similar');
    if (!work.key?.startsWith('/works/')) {
        section.hidden = true;
        return;
    }
    const near = new Promise(resolve => {
        const observer = new IntersectionObserver(
            entries => {
                if (!entries.some(e => e.isIntersecting)) return;
                observer.disconnect();
                resolve();
            },
            { rootMargin: '400px' }
        );
        observer.observe(section);
    });
    const [tags, found] = await Promise.all([fetchWorkTags(work).catch(() => ({ literaryForms: [], genres: [], subgenres: [] })), classes, near]);
    const features = listSimilarFeatures(work, solr, tags, found);
    const form = detectForm(work, tags, solr);
    // Fiction shows only fiction (or works the catalogue can't tell), and nonfiction only nonfiction
    const formFilter = { fiction: `-(${NONFICTION_QUERY})`, nonfiction: `-(${FICTION_QUERY})` }[form];
    let latest = 0;
    /** @param {boolean} readable */
    const show = async readable => {
        const run = ++latest;
        const filters = [LANGUAGE_FILTER, readable && READABLE_FILTER, !isForChildren(work) && `-${JUVENILE_QUERY}`, formFilter, `-key:"${work.key}"`]
            .filter(Boolean)
            .join(' ');
        const plan = await planSimilarRows(work, features, filters).catch(e => {
            console.warn('similar rows failed', e);
            return null;
        });
        if (run !== latest) return;
        if (plan) showSimilarDebug(section, work, features, filters, form, plan);
        showSimilarRows(section, plan?.rows || [], filters, readable, form);
    };
    const debug = section.querySelector('.mk-similar-debug');
    debug.addEventListener('toggle', () => section.classList.toggle('mk-similar-debugging', debug.open));
    const toggle = section.querySelector('.mk-similar-readable');
    toggle.addEventListener('ol-toggle-change', e => show(e.detail.checked));
    show(toggle.hasAttribute('checked'));
}

/**
 * Lay out the section's carousels of books in the site's language, requested a batch at a time
 * until enough have shown, with a "Show more carousels" button asking for a few more. Carousels that turn
 * out empty disappear; if they all do, so does the section, unless the readable-only filter emptied
 * them, so it can still be turned off.
 * @param {HTMLElement} section
 * @param {SimilarRow[]} rows
 * @param {string} filters - query clauses every carousel adds
 * @param {boolean} readable - whether filters keep only books that can be read or borrowed
 * @param {'fiction'|'nonfiction'|null} form - the work's, from detectForm
 */
function showSimilarRows(section, rows, filters, readable, form) {
    const container = section.querySelector('.mk-similar-rows');
    const queries = rows.map(r => `(${r.q}) ${filters}`);
    container.innerHTML = '<div class="mk-similar-list"></div><button type="button" class="mk-show-more" hidden>Show more carousels</button>';
    const list = container.querySelector('.mk-similar-list');
    const button = container.querySelector('.mk-show-more');
    section.hidden = false;
    /** Shows why there's nothing, or hides the section when nothing could show */
    const showEmpty = () => {
        if (readable)
            container.innerHTML =
                '<p class="mk-similar-empty">No books like this one can be read or borrowed in your language yet. Turn off “Readable only” to see more.</p>';
        else section.hidden = true;
    };
    if (!rows.length) return showEmpty();
    /** @type {string[][]} work keys of each carousel shown so far */
    const shown = [];
    let added = 0;
    let unresolved = 0;
    /** @type {(() => void)[]} rows ready beyond those wanted, shown by "Show more carousels" first */
    const held = [];
    // Rows wanted on screen: requested in batches until that many have shown or none are left
    let wanted = SIMILAR_FIRST_SHOWN;
    // Rows are fetched as they're reached but decided in order, so an earlier row keeps the books they share
    let decided = Promise.resolve();
    /** @param {HTMLElement} row */
    const loadRow = row => {
        const i = Number(row.dataset.index);
        const fetched = fetchSimilarWorks(queries[i], rows[i].sort, SIMILAR_ROW_SIZE * 2)
            .then(found => (form === 'fiction' ? { ...found, works: found.works.filter(w => !NONFICTION_LCC.test(w.lcc || '')) } : found))
            .catch(e => {
                console.warn('similar works failed', queries[i], e);
                return { works: [] };
            });
        // Relevance-sorted carousels rank by likeness, so only the others need a narrow enough set
        const total = rows[i].sort ? countWorks(rows[i].q).catch(() => 0) : 0;
        decided = decided.then(async () => {
            const n = await total;
            if (n > SIMILAR_MAX_SET) {
                row.hidden = true;
                row.querySelector('.mk-similar-row-head').dataset.debug =
                    `hidden: ${n.toLocaleString()} works unfiltered, over ${SIMILAR_MAX_SET.toLocaleString()}`;
            } else if (shown.length >= wanted) {
                const found = await fetched;
                row.hidden = true;
                row.querySelector('.mk-similar-row-head').dataset.debug = 'held for "Show more carousels"';
                held.push(() => {
                    row.hidden = false;
                    showSimilarBooks(row, found, shown);
                });
            } else showSimilarBooks(row, await fetched, shown);
            if (--unresolved) return;
            if (shown.length < wanted && added < rows.length) return addRows(SIMILAR_BATCH);
            button.hidden = added >= rows.length && !held.length;
            if (!shown.length && added >= rows.length) showEmpty();
        });
    };
    /** @param {number} count - rows to add */
    const addRows = count => {
        const next = rows.slice(added, added + count);
        list.insertAdjacentHTML(
            'beforeend',
            next
                .map(
                    (r, k) => `
          <div class="mk-similar-row" data-index="${added + k}" data-batch="${added}">
            <div class="mk-similar-row-head">
              <h3><span class="mk-similar-kind">${esc(r.kind)}</span> ${esc(r.name)}</h3>
              <a href="${esc(`${OL}/search?${new URLSearchParams(r.sort ? { q: queries[added + k], sort: r.sort } : { q: queries[added + k] })}`)}">See all</a>
            </div>
            <div class="mk-similar-books mk-skel"></div>
          </div>`
                )
                .join('')
        );
        // Loaded at once rather than as each nears the screen: most end up hidden, and the section
        // itself only starts once it's near
        list.querySelectorAll(`.mk-similar-row[data-batch="${added}"]`).forEach(row => loadRow(/** @type {HTMLElement} */ (row)));
        added += next.length;
        unresolved += next.length;
        // Held back while a batch is out, so a click always waits for what's on its way
        button.hidden = true;
    };
    button.addEventListener('click', () => {
        wanted = shown.length + SIMILAR_MORE_SHOWN;
        while (held.length && shown.length < wanted) held.shift()();
        if (shown.length < wanted && added < rows.length) addRows(SIMILAR_BATCH);
        else button.hidden = added >= rows.length && !held.length;
    });
    addRows(SIMILAR_BATCH);
}

/**
 * Fill a "Similar to this" row with its books not already in an earlier row (popular books top many
 * of the lists), or hide it when too few are left.
 * @param {HTMLElement} row
 * @param {{works: {key: string, workKey: string, title: string, author?: string}[], total?: number}} found - from fetchSimilarWorks
 * @param {string[][]} shown - work keys of each row shown so far; this row's are added if it's shown
 */
function showSimilarBooks(row, found, shown) {
    const seen = new Set(shown.flat());
    const works = found.works.filter(w => !seen.has(w.workKey)).slice(0, SIMILAR_ROW_SIZE);
    const left = `${found.works.length} fetched of ${(found.total ?? 0).toLocaleString()}, ${works.length} not in earlier carousels`;
    row.querySelector('.mk-similar-row-head').dataset.debug = works.length < SIMILAR_MIN_WORKS ? `hidden: ${left}, under ${SIMILAR_MIN_WORKS}` : left;
    if (works.length < SIMILAR_MIN_WORKS) {
        row.hidden = true;
        return;
    }
    shown.push(works.map(w => w.workKey));
    const panel = row.querySelector('.mk-similar-books');
    panel.classList.remove('mk-skel');
    panel.innerHTML = `
      <ol-carousel gap="12" no-snap label="${esc(row.querySelector('h3').textContent.trim())}" breakpoints='${CAROUSEL_BREAKPOINTS}'>
        ${works
            .map(
                w => `
          <div class="mk-carousel-book mk-rank-book">
            <a href="${esc(mockupHref(w.key))}" title="${esc(w.title)}">${renderCarouselCover(w, w.author || '')}</a>
            ${renderShelfBadge(w)}
          </div>`
            )
            .join('')}
      </ol-carousel>`;
}

async function main() {
    const key = root.dataset.key;
    if (!key) return renderShelf();
    root.innerHTML = '<div class="mk-loading">Loading from openlibrary.org…</div>';
    const data = await loadBook(key);
    if (!data) return;
    renderPage(data);
    showCoverLoading();
    sharpenCover(data.coverId, data.coverSize);
    root.querySelector('.mk-use-mockup').addEventListener('change', e => setUsesMockupEverywhere(e.target.checked));
    setUpEditionsToggle();
    setUpEditions(data);
    setUpIndependentBar(data);
    const described = renderDescription(data.work, data.edition);
    const olToc = renderToc(data.work, data.edition, data.solr);
    const classes = Promise.all([fetchDdcClass(data.solr.ddc_sort), fetchLccClass(data.solr.lcc_sort)])
        .then(found => found.filter(Boolean))
        .catch(() => []);
    renderTags(data.work, classes);
    if (root.dataset.username) renderYouAndYours(data);
    renderRankings(data.work, data.solr, classes);
    const praised = renderPraise(data.work, data.work.title || data.edition.title);
    const snippetsRendered = renderSnippets(data.work);
    const authorsRendered = renderAuthors(data.authors, data.work.key);
    renderTimeline(data.work);
    renderContext(data.work, data.edition, data.solr, classes, data.authors, data.series);
    renderSimilar(data.work, data.solr, classes);
    if (!data.edition.ocaid) moveSimilarUp();
    const hasPreview = data.edition.ocaid ? await renderScanParts(data.edition.ocaid, data.edition.key, data.work.key) : false;
    const previewOcaid = hasPreview ? data.edition.ocaid : await renderOtherEditionPreview(data.work, data.edition);
    if (previewOcaid) snippetsRendered.then(() => renderSnippetLinks(previewOcaid));
    if (previewOcaid) renderTockyParts(data, previewOcaid, { described, praised, authorsRendered, olToc });
}

main().catch(e => {
    console.error(e);
    root.innerHTML = `<div class="mk-loading">Couldn't load this book: ${esc(e.message)}</div>`;
});
