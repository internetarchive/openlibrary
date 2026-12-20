// Picks the table of contents for a book page from openlibrary.org data:
//   1. the current edition's own,
//   2. else the richest one (most entries, then most with descriptions, then with page numbers)
//      among other editions in the same language,
//   3. else, only when the current edition's language is unknown, the richest on any edition.
// Same language rules as descriptions.js: editions listing several languages are never borrowed
// from, but a multi-language current edition can borrow from a single-language edition in one of
// its languages. Steps 2 and 3 ask this server's /mockup/api/toc/, which reads every edition.

/**
 * @typedef {object} TocEntry
 * @property {number} level
 * @property {string} [label]
 * @property {string} [title]
 * @property {string} [pagenum]
 * @property {string} [subtitle]
 * @property {string} [description]
 * @property {{name: string, author?: {key: string}}[]} [authors]
 */

/**
 * @typedef {object} TocEdition
 * @property {string} key
 * @property {string[]} languages - language keys
 * @property {string} [publish_date]
 * @property {string[]} [publishers]
 * @property {any[]} table_of_contents - as stored, not yet normalised
 */

/**
 * @typedef {object} BestToc
 * @property {TocEntry[]} entries
 * @property {'edition'|'other-edition'} source
 * @property {TocEdition} [from] - set when source is 'other-edition'
 */

/** @param {any} v - OL text fields come as either a string or {type, value} */
const textOf = v => (typeof v === 'string' ? v : typeof v?.value === 'string' ? v.value : '').trim();

/**
 * Normalise stored TOC rows like TableOfContents.from_db: plain strings become level-0 titles,
 * empty rows are dropped. A lone row holding a MARC-style "A -- B -- C" contents note is split up.
 * @param {any[]|undefined} rows
 * @returns {TocEntry[]}
 */
export function normalizeToc(rows) {
    const entries = (Array.isArray(rows) ? rows : [])
        .map(r =>
            typeof r === 'string'
                ? { level: 0, title: r.trim() }
                : {
                      level: Number(r?.level) || 0,
                      label: textOf(r?.label),
                      title: textOf(r?.title) || textOf(r?.value),
                      pagenum: textOf(r?.pagenum),
                      subtitle: textOf(r?.subtitle),
                      description: textOf(r?.description),
                      authors: Array.isArray(r?.authors) ? r.authors.filter(a => a?.name) : []
                  }
        )
        .filter(e => e.label || e.title || e.pagenum || e.subtitle || e.description || e.authors?.length);
    if (entries.length === 1 && !entries[0].pagenum && / -- /.test(entries[0].title || '')) {
        return entries[0].title
            .split(/\s+--\s+/)
            .map(t => {
                // Cataloguers write "Title : subtitle"
                const [title, ...rest] = t.trim().replace(/\.$/, '').split(' : ');
                return { level: 0, title, subtitle: rest.join(' : ') };
            })
            .filter(e => e.title);
    }
    return entries;
}

/**
 * The richest table of contents on a single-language (or unknown-language) edition of a work.
 * @param {string} workKey
 * @param {string[]} [languages] - only consider editions in one of these (language keys); all if empty
 * @returns {Promise<TocEdition|null>}
 */
export async function fetchRichestEditionToc(workKey, languages = []) {
    const params = new URLSearchParams(languages.map(l => ['language', l]));
    const r = await fetch(`/mockup/api/toc/${workKey.split('/').pop()}?${params}`);
    if (!r.ok) throw new Error(`toc ${r.status}`);
    return r.json();
}

/**
 * The table of contents for a book page; null when it would have fewer than two entries.
 * @param {{key: string}} work
 * @param {{key?: string, table_of_contents?: any[], languages?: {key: string}[]}} edition - the page's current edition (may be the work itself)
 * @returns {Promise<BestToc|null>}
 */
export async function fetchBestToc(work, edition) {
    const own = edition.key !== work.key ? normalizeToc(edition.table_of_contents) : [];
    if (own.length > 1) return { entries: own, source: 'edition' };
    if (!work.key?.startsWith('/works/')) return null;

    const languages = edition.key !== work.key ? (edition.languages || []).map(l => l.key) : [];
    const other = await fetchRichestEditionToc(work.key, languages).catch(e => {
        console.warn('edition toc scan failed', e);
        return null;
    });
    const entries = other && other.key !== edition.key ? normalizeToc(other.table_of_contents) : [];
    return entries.length > 1 ? { entries, source: 'other-edition', from: other } : null;
}
