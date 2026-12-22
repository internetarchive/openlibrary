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

const AUTHOR_CACHE_PREFIX = 'mk:praise-author:v1:';
const AUTHOR_CACHE_TTL_MS = 30 * 24 * 60 * 60 * 1000;

/** Compare names ignoring case, accents, spacing and punctuation ("J.K. Rowling" = "J. K. Rowling"). @param {string} s */
const normalizeName = s =>
    s
        .normalize('NFD')
        .toLowerCase()
        .replace(/[^\p{L}]/gu, '');

/**
 * Find a credited person's Open Library author record from the works their credit names, e.g. "Foo Bar,
 * author of *Some Book*": the first search result by them that has one of those titles.
 * @param {string} name
 * @param {string[]} works - titles
 * @returns {Promise<{key: string}|null>}
 */
export async function findPraiseAuthor(name, works) {
    const cacheKey = AUTHOR_CACHE_PREFIX + JSON.stringify([name, works]);
    try {
        const parsed = JSON.parse(localStorage.getItem(cacheKey) || 'null');
        if (parsed && Date.now() - parsed.at < AUTHOR_CACHE_TTL_MS) return parsed.value;
    } catch {
        // ignore unreadable cache entries
    }
    const phrase = (/** @type {string} */ s) => `"${s.replace(/["\\]/g, ' ')}"`;
    const params = new URLSearchParams({
        q: `author:${phrase(name)} AND (${works.map(w => `title:${phrase(w)}`).join(' OR ')})`,
        fields: 'author_key,author_name',
        limit: '10'
    });
    const r = await fetch(`https://openlibrary.org/search.json?${params}`);
    if (!r.ok) throw new Error(`${r.status} searching for ${name}`);
    const target = normalizeName(name);
    let found = null;
    for (const doc of (await r.json()).docs) {
        const i = (doc.author_name || []).findIndex((/** @type {string} */ n) => normalizeName(n) === target);
        if (i >= 0) {
            found = { key: `/authors/${doc.author_key[i]}` };
            break;
        }
    }
    try {
        localStorage.setItem(cacheKey, JSON.stringify({ at: Date.now(), value: found }));
    } catch {
        // quota or storage disabled
    }
    return found;
}
