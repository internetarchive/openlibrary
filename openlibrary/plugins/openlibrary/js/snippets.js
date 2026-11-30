/**
 * Snippets feed (/snippets).
 *
 * Fetches the most recently shared snippets from /api/snippets and renders a
 * grid of <ol-snippet-card>s. Each card's image is the book page (fetched
 * server-side by /cdn/snippets/<id> from the "download" host) and links to the
 * full "details" page (opened in a new tab). Usernames are intentionally not
 * shown.
 *
 * The cards are then enriched with ONE bulk search/editions.json request for
 * the whole page: every snippet's archive.org id (the "ocaid", the path segment
 * after /details/) is collected and resolved to the Open Library edition
 * scanned as it in a single `ia:(…)` query. Each matched card is told its
 * edition's cover, title and authors, and gets the standard <ol-shelf-button>
 * for its work in its actions slot, so a reader can shelve / add the book to a
 * list. book-state.js hydrates those buttons (user key + reading state).
 *
 * Note: /api/snippets returns openlibrary_work / openlibrary_edition as null,
 * so the book is resolved client-side from the ocaid rather than read off the
 * annotation.
 */

import { _ } from './i18n.js';

const LIMIT = 25;

/** The ocaid is the /details/<id>/ path segment; archive.org ids are limited
 * to this charset, so the pattern both extracts the id and rejects anything
 * that could inject solr query syntax into the `ia:(…)` lookup below. */
const OCAID_RE = /\/details\/([A-Za-z0-9._-]+)/;

/**
 * @param {HTMLElement} container - the <ul class="js-snippets"> element
 */
export async function initSnippets(container) {
    let items;
    try {
        const response = await fetch('/api/snippets?sort_by=created_date&order=desc');
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        items = (Array.isArray(data) ? data : []).slice(0, LIMIT);
    } catch (error) {
        // eslint-disable-next-line no-console
        console.error('Failed to load snippets:', error);
        showStatus(container, _('Sorry, snippets could not be loaded right now.'));
        return;
    }

    // Admins/super-librarians get a delete control on every card (the server
    // sets data-can-delete only for them; the DELETE endpoint re-checks the
    // role, so this is UI convenience, not the security boundary).
    const deletable = container.dataset.canDelete === 'true';
    const cards = items.map(item => createSnippetCard(item, deletable)).filter(Boolean);
    if (!cards.length) {
        showStatus(container, _('No snippets have been shared recently.'));
        return;
    }
    container.replaceChildren(...cards.map(({ li }) => li));
    container.setAttribute('aria-busy', 'false');
    if (deletable) {
        container.addEventListener('ol-snippet-card-delete', event => {
            const li = event.target.closest('.snippets-grid__item');
            if (li) deleteSnippet(li, li.dataset.snippetId);
        });
    }

    // Start the shelf-button engine so the buttons we add below get the
    // reader's key + reading state (it watches the DOM for new buttons).
    import('./book-state').then(module => module.initBookState()).catch(() => {});

    // Enrich the whole page with a single bulk solr lookup.
    await enrichCards(container, cards);
}

/**
 * Delete one snippet by id, then drop its card. On failure the card stays so the
 * librarian can retry; the endpoint is the real authority on who may delete.
 * @param {HTMLLIElement} li - the snippet's grid item
 * @param {string} id - the snippet's annotation id
 */
async function deleteSnippet(li, id) {
    // eslint-disable-next-line no-alert
    if (!window.confirm(_('Delete this snippet? This cannot be undone.'))) return;
    try {
        const response = await fetch(`/snippets/${encodeURIComponent(id)}`, {
            method: 'DELETE',
            headers: { 'X-Requested-With': 'XMLHttpRequest' }
        });
        if (response.ok) {
            li.remove();
        } else {
            // eslint-disable-next-line no-console
            console.error(`Failed to delete snippet ${id}: HTTP ${response.status}`);
        }
    } catch (error) {
        // eslint-disable-next-line no-console
        console.error(`Failed to delete snippet ${id}:`, error);
    }
}

/**
 * @typedef {object} SnippetCard
 * @property {HTMLLIElement} li - the grid item, carrying the snippet id
 * @property {HTMLElement} card - its <ol-snippet-card>
 * @property {string} ocaid - the scan the snippet is from, or '' if unknown
 */

/**
 * Build a grid item holding the snippet's card: its page image (served by
 * /cdn/snippets/<id>) linking to the details page. Null for rows without an
 * id or a usable details URL.
 * @param {{id?: number|string|null, annotation?: string|null, uri?: string|null}} item - one /api/snippets row
 * @param {boolean} deletable - whether the card shows its delete control
 * @returns {SnippetCard|null}
 */
function createSnippetCard(item, deletable) {
    if (item.id === null || item.id === undefined) return null;
    const detailsUrl = parseDetailsUrl(item.annotation || item.uri);
    if (!detailsUrl) return null;

    const li = document.createElement('li');
    li.className = 'snippets-grid__item';
    li.dataset.snippetId = item.id;
    const card = document.createElement('ol-snippet-card');
    card.src = `/cdn/snippets/${encodeURIComponent(item.id)}`;
    card.href = toPublicDetailsUrl(detailsUrl);
    card.deletable = deletable;
    li.appendChild(card);
    return { li, card, ocaid: parseOcaid(detailsUrl) };
}

/**
 * Parse a snippet's details URL. Snippets are user-submitted, so only an
 * http(s) archive.org page under /details/ is accepted, as /cdn/snippets/
 * accepts server-side; anything else (another host, javascript:) never
 * reaches a card's link.
 * @param {string|null|undefined} detailsUrl
 * @returns {URL|null}
 */
function parseDetailsUrl(detailsUrl) {
    let url;
    try {
        url = new URL(detailsUrl);
    } catch {
        return null;
    }
    const host = url.hostname.toLowerCase();
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
    if (host !== 'archive.org' && !host.endsWith('.archive.org')) return null;
    return url.pathname.startsWith('/details/') ? url : null;
}

/**
 * Convert a details URL to one on archive.org itself rather than a subdomain.
 * @param {URL} detailsUrl - from parseDetailsUrl
 * @returns {string}
 */
function toPublicDetailsUrl(detailsUrl) {
    const url = new URL(detailsUrl);
    url.hostname = 'archive.org';
    return url.href;
}

/**
 * Resolve every snippet's edition in ONE search/editions.json request and
 * decorate each card whose ocaid matched. Snippets with no ocaid, or whose
 * ocaid has no solr match, keep their plain image + link (no bar, no shelf
 * button).
 * @param {HTMLElement} container - the grid, carrying data-covers-host
 * @param {SnippetCard[]} cards
 */
async function enrichCards(container, cards) {
    const ocaids = [...new Set(cards.map(({ ocaid }) => ocaid).filter(Boolean))];
    if (!ocaids.length) return;

    const byOcaid = await lookupEditionsByOcaid(ocaids);
    if (!byOcaid || !byOcaid.size) return;

    const coversHost = container.dataset.coversHost || '';
    for (const { card, ocaid } of cards) {
        const edition = ocaid && byOcaid.get(ocaid);
        if (edition) decorateCard(card, edition, coversHost);
    }
}

/**
 * Parse the archive.org id out of a details URL.
 * @param {URL} detailsUrl - from parseDetailsUrl
 * @returns {string} the ocaid, or '' if none
 */
function parseOcaid(detailsUrl) {
    const match = OCAID_RE.exec(detailsUrl.pathname);
    return match ? match[1] : '';
}

/**
 * @typedef {object} SnippetEdition
 * @property {string} key - "/books/OL…M"
 * @property {string} title
 * @property {string} workKey - "/works/OL…W", or '' if the edition has none
 * @property {string[]} authorKeys
 * @property {string[]} authorNames
 * @property {number|null} coverId
 */

/**
 * Look up the page's editions in one bulk `ia:(id OR id …)` search. Returns a
 * Map from ocaid to the edition scanned as it. An edition's `ia` lists the ocaids of
 * its scans, so one edition can back several snippets.
 * @param {string[]} ocaids - unique, already validated by OCAID_RE
 * @returns {Promise<Map<string, SnippetEdition>|null>}
 */
async function lookupEditionsByOcaid(ocaids) {
    const q = `ia:(${ocaids.join(' OR ')})`;
    const fields = 'key,title,work_key,ia,author_key,author_name,cover_i';
    try {
        // Rarely, one scan is attached to several editions; leave room for them.
        const url = `/search/editions.json?q=${encodeURIComponent(q)}&fields=${fields}&limit=${ocaids.length * 2}`;
        const response = await fetch(url);
        if (!response.ok) return null;
        const data = await response.json();
        const docs = (data && data.docs) || [];

        const wanted = new Set(ocaids);
        const byOcaid = new Map();
        for (const doc of docs) {
            if (!doc || !doc.key) continue;
            const workKey = (doc.work_key || [])[0];
            const edition = {
                key: doc.key,
                title: doc.title || '',
                workKey: workKey ? `/works/${workKey}` : '',
                authorKeys: doc.author_key || [],
                authorNames: doc.author_name || [],
                coverId: doc.cover_i || null
            };
            for (const ia of doc.ia || []) {
                if (wanted.has(ia) && !byOcaid.has(ia)) byOcaid.set(ia, edition);
            }
        }
        return byOcaid;
    } catch {
        return null;
    }
}

/**
 * Name the card's book: its cover, title and authors, and an
 * <ol-shelf-button> for its work in the card's actions slot.
 * @param {HTMLElement} card - an <ol-snippet-card>
 * @param {SnippetEdition} edition
 * @param {string} coversHost - the coverstore's origin; covers are skipped without it
 */
function decorateCard(card, edition, coversHost) {
    card.bookTitle = edition.title;
    card.bookHref = `${edition.key}/${slugify(edition.title || 'untitled')}`;
    card.coverSrc = edition.coverId && coversHost ? `${coversHost}/b/id/${edition.coverId}-M.jpg` : '';
    card.authors = edition.authorNames.map((name, i) => {
        const key = edition.authorKeys[i];
        return { name, href: key ? `/authors/${key}/${slugify(name || 'unnamed')}` : '' };
    });

    // Shelving acts on a work, so an edition without one gets no button.
    if (edition.workKey) {
        // Standard shelf / add-to-list control. No user-key: book-state.js fills
        // in the reader's key and reading state once it's in the DOM.
        const button = document.createElement('ol-shelf-button');
        button.slot = 'actions';
        button.setAttribute('variant', 'outline');
        button.setAttribute('work-key', edition.workKey);
        button.setAttribute('edition-key', edition.key.split('/').pop());
        button.setAttribute('book-title', edition.title || _('Untitled'));
        card.appendChild(button);
    }
}

/** Runs of the chars RFC 2396 calls unsafe in a path; see slugify(). */
const UNSAFE_PATH_CHARS_RE = /[;/?:@&=+$,<>#%"{}|\\^[\]` \n\r]+/g;

/**
 * Turn a title into the slug Open Library puts after a key
 * ("/books/OL…M/<slug>"); the same as core.helpers.urlsafe, so links skip the
 * redirect to the canonical URL.
 * @param {string} title
 * @returns {string}
 */
function slugify(title) {
    const slug = title.replace(UNSAFE_PATH_CHARS_RE, '_').replace(/^_+|_+$/g, '');
    return Array.from(slug).slice(0, 100).join('');
}

/**
 * Replace the grid's contents with one status line.
 * @param {HTMLElement} container - the grid
 * @param {string} message
 */
function showStatus(container, message) {
    const li = document.createElement('li');
    li.className = 'snippets-grid__status';
    li.textContent = message;
    container.replaceChildren(li);
    container.setAttribute('aria-busy', 'false');
}
