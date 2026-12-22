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
 * @property {{key: string, name: string, seed: string, notes: string|null, seed_count: number, books: string[]}[]} lists - with the
 *   seed for this book (the work or one of its editions), its note on the list, and the works near it on the list
 * @property {{shelf: string, year: string, year_position: number, year_total: number, books: {key: string, date: string}[]}|null} shelf_books
 *   - the reader's shelf around this book, in the order they read it (by finish date, else date shelved),
 *   and where it falls among that shelf's books from the same year
 * @property {{key: string, date: string}[]} reads - every book they've finished, oldest first, once per finish date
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
