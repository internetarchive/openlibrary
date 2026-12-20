// Picks the best description for a book page from openlibrary.org data:
//   1. the longest description among editions in the same language, the current one included
//      (a fuller blurb on a sibling edition beats a terse one of its own),
//   2. else the work's description,
//   3. else, only when the current edition's language is unknown, the longest on any edition.
// Editions in other languages are skipped when the language is known, so an English edition
// never borrows a Turkish blurb. Editions listing several languages are never borrowed from: they
// are often bilingual, with a blurb in either language. A multi-language current edition can still
// show its own, or borrow from a single-language edition in one of its languages.
// Step 1 asks this server's /mockup/api/description/, which reads every edition (search has no
// descriptions) and caches them.

/**
 * @typedef {object} DescribedEdition
 * @property {string} key
 * @property {string[]} languages - language keys
 * @property {string} [publish_date]
 * @property {string[]} [publishers]
 * @property {string} description
 */

/**
 * @typedef {object} BestDescription
 * @property {string} text
 * @property {'edition'|'other-edition'|'work'} source
 * @property {DescribedEdition} [from] - set when source is 'other-edition'
 */

/** @param {string|{value:string}|undefined} v - OL text fields come as either a string or {type, value} */
const textOf = v => (typeof v === 'string' ? v : v?.value || '').trim();

/**
 * The longest description on a single-language (or unknown-language) edition of a work.
 * @param {string} workKey
 * @param {string[]} [languages] - only consider editions in one of these (language keys); all if empty
 * @returns {Promise<DescribedEdition|null>}
 */
export async function fetchLongestEditionDescription(workKey, languages = []) {
    const params = new URLSearchParams(languages.map(l => ['language', l]));
    const r = await fetch(`/mockup/api/description/${workKey.split('/').pop()}?${params}`);
    if (!r.ok) throw new Error(`description ${r.status}`);
    return r.json();
}

/**
 * The best description for a book page.
 * @param {{key: string, description?: any}} work
 * @param {{key?: string, description?: any, languages?: {key: string}[]}} edition - the page's current edition (may be the work itself)
 * @returns {Promise<BestDescription|null>}
 */
export async function fetchBestDescription(work, edition) {
    const languages = edition.key !== work.key ? (edition.languages || []).map(l => l.key) : [];
    const own = edition.key !== work.key ? textOf(edition.description) : '';
    /** @param {string[]} langs */
    const longestIn = langs =>
        work.key?.startsWith('/works/')
            ? fetchLongestEditionDescription(work.key, langs).catch(e => {
                  console.warn('edition description scan failed', e);
                  return null;
              })
            : null;

    const sameLanguage = languages.length ? await longestIn(languages) : null;
    if (sameLanguage && sameLanguage.key !== edition.key && sameLanguage.description.length > own.length) {
        return { text: sameLanguage.description, source: 'other-edition', from: sameLanguage };
    }
    if (own) return { text: own, source: 'edition' };

    const workText = textOf(work.description);
    if (workText) return { text: workText, source: 'work' };

    const any = languages.length ? null : await longestIn([]);
    return any ? { text: any.description, source: 'other-edition', from: any } : null;
}
