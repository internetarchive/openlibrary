// Praise and critic reviews for a work: the work record's `praise` field, or pre-loaded data for
// works in data/praise.json until real records carry the field.

const bust = new URL(import.meta.url).search;

/**
 * @typedef {object} PraiseAuthor
 * @property {string} name - as credited, e.g. "Caitlin Moran"
 * @property {{key: string}} [author] - the person's Open Library author record, if any
 * @property {string} [description] - credential shown under the name, e.g. "author of How to Be a Woman"
 */

/**
 * One review or blurb.
 * @typedef {object} Praise
 * @property {'review'|'blurb'} [kind] - a published review, or praise printed on/in the book
 * @property {string[]} [quotes] - excerpts, in order; several from one review read as one pull quote each
 * @property {PraiseAuthor[]} [authors] - people credited; may be empty for unsigned reviews
 * @property {{name: string, url?: string}} [source] - publication, e.g. {name: "The New York Times"}
 * @property {string} [link] - the full review
 * @property {string} [date] - ISO date (or year) of publication
 * @property {{key: string}} [edition] - the edition it's printed in, for blurbs
 */

/** @type {Promise<Record<string, Praise[]>>|undefined} */
let preloaded;

/** @returns {Promise<Record<string, Praise[]>>} */
function fetchPreloaded() {
    preloaded ??= fetch(new URL(`../data/praise.json${bust}`, import.meta.url))
        .then(r => (r.ok ? r.json() : {}))
        .catch(() => ({}));
    return preloaded;
}

/**
 * @param {{key: string, praise?: Praise[]}} work
 * @returns {Promise<Praise[]>}
 */
export async function fetchPraise(work) {
    const list = work.praise || (await fetchPreloaded())[work.key] || [];
    return list.filter(p => p.quotes?.length);
}
