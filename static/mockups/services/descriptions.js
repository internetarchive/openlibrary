// Picks the best description for a book page from openlibrary.org data:
//   1. the longest description among editions in the same language, the current one included
//      (a fuller blurb on a sibling edition beats a terse one of its own),
//   2. else the work's description,
//   3. else, only when the current edition's language is unknown, the longest on any edition.
// Editions in other languages are skipped when the language is known, so an English edition
// never borrows a Turkish blurb.
// Step 1 reads every edition via the editions service, which caches them.

const { fetchEditions } = await import(`./editions.js${new URL(import.meta.url).search}`);

/**
 * @typedef {object} BestDescription
 * @property {string} text
 * @property {'edition'|'other-edition'|'work'} source
 * @property {import('./editions.js').SlimEdition} [from] - set when source is 'other-edition'
 */

/** @param {string|{value:string}|undefined} v - OL text fields come as either a string or {type, value} */
const textOf = v => (typeof v === 'string' ? v : v?.value || '').trim();

/**
 * The longest description on an edition of a work.
 * @param {string} workKey
 * @param {string[]} [languages] - only consider editions in one of these (language keys); all if empty
 * @returns {Promise<import('./editions.js').SlimEdition|null>}
 */
export async function fetchLongestEditionDescription(workKey, languages = []) {
    const editions = (await fetchEditions(workKey)).filter(e => !languages.length || e.languages.some(l => languages.includes(l)));
    return editions.reduce((best, e) => ((e.description?.length || 0) > (best?.description.length || 0) ? e : best), null);
}

/**
 * The best description for a book page.
 * @param {{key: string, description?: any}} work
 * @param {{key?: string, description?: any, languages?: {key: string}[]}} edition - the page's current edition (may be the work itself)
 * @returns {Promise<BestDescription|null>}
 */
export async function fetchBestDescription(work, edition) {
    const isEdition = edition.key !== work.key;
    const own = isEdition ? textOf(edition.description) : '';
    const languages = edition.key !== work.key ? (edition.languages || []).map(l => l.key) : [];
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
