// The logged-in reader's ties to a work, from this server's /mockup/api/you/: their shelf, check-ins,
// rating, notes and lists, and what the people they follow (with public reading logs) did with it. Not cached,
// as it changes whenever they shelve or rate the book.

/**
 * @typedef {object} YouAndYours
 * @property {string} username
 * @property {{shelf: string, edition: string|null, shelved: string}[]} shelves
 * @property {{type: 'start'|'update'|'finish', date: string, edition: string|null}[]} check_ins - oldest first;
 *   dates are YYYY, YYYY-MM or YYYY-MM-DD
 * @property {number|null} rating
 * @property {{edition: string|null, notes: string, updated: string}[]} notes - newest first; one per edition
 * @property {{key: string, name: string, seed: string, notes: string|null, seed_count: number, books: string[], editions: string[]}[]} lists - with
 *   the seed for this book (the work or one of its editions), its note on the list, and the works near it on the
 *   list, with the editions among those seeds
 * @property {{shelf: string, year: string|null, year_position: number, year_total: number, books: {key: string, edition: string|null, date: string, finished: string|null}[]}|null} shelf_books
 *   - the reader's shelf around this book, in the order they read it (by finish date, else date shelved),
 *   and, once finished, where it falls among the books finished that year (year is null otherwise)
 * @property {{key: string, edition: string|null, date: string}[]} reads - every book they've finished, oldest first, once per finish date
 * @property {{username: string, shelf?: string, shelved?: string, rating?: number, finished?: string}[]} friends
 */

/**
 * @param {string} workKey - e.g. /works/OL1W
 * @returns {Promise<YouAndYours|null>} null when logged out
 */
export async function fetchYouAndYours(workKey) {
    const r = await fetch(`/mockup/api/you${workKey}`);
    if (r.status === 401) return null;
    if (!r.ok) throw new Error(`${r.status} fetching your reading of ${workKey}`);
    return r.json();
}

const OL = 'https://openlibrary.org';
/** Editions per search request */
const EDITIONS_PER_SEARCH = 100;

/**
 * The covers of particular editions, as the reader logged or listed them, by their work's key: one per work,
 * whichever of its editions search matches first.
 * @param {string[]} editionKeys - e.g. /books/OL1M
 * @returns {Promise<Map<string, {key: string, title: string, cover_i: number, cover_width?: number, cover_height?: number}>>}
 *   only editions with a cover
 */
export async function fetchEditionCovers(editionKeys) {
    const keys = [...new Set(editionKeys)];
    const covers = new Map();
    for (let i = 0; i < keys.length; i += EDITIONS_PER_SEARCH) {
        const chunk = keys.slice(i, i + EDITIONS_PER_SEARCH).map(k => k.split('/').pop());
        const params = new URLSearchParams({
            // Searching by edition makes each work's edition the one matched
            q: `edition_key:(${chunk.join(' OR ')})`,
            fields: 'key,editions,editions.key,editions.title,editions.cover_i,editions.cover_width,editions.cover_height',
            limit: String(chunk.length)
        });
        const r = await fetch(`${OL}/search.json?${params}`);
        if (!r.ok) throw new Error(`search ${r.status}`);
        for (const work of (await r.json()).docs) {
            const edition = work.editions?.docs?.[0];
            if (edition?.cover_i && !covers.has(work.key)) covers.set(work.key, edition);
        }
    }
    return covers;
}
