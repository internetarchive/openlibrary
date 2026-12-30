// A work's editions from openlibrary.org's /search/editions.json, slimmed to the fields the mockup
// uses. Search has no descriptions, page counts or formats: descriptions come from
// services/descriptions.js, and only the first batch (from editions.json) has the rest. Kept in
// memory only, so concurrent callers share one fetch.

const OL = 'https://openlibrary.org';
const PAGE_SIZE = 1000; // search's max page size
const MAX_PAGES = 5; // caps the scan at 5000 editions
const SEARCH_FIELDS = 'key,title,subtitle,publish_date,publisher,language,cover_i,isbn,ia,ebook_access';

// Earlier versions kept every edition in localStorage, which filled it up
try {
    Object.keys(localStorage)
        .filter(k => /^mk:(editions|edition-order|edition-access):/.test(k))
        .forEach(k => localStorage.removeItem(k));
} catch {
    // storage disabled
}

/** @type {Map<string, Promise<SlimEdition[]>>} */
const memo = new Map();

/**
 * @typedef {object} SlimEdition
 * @property {string} key - e.g. /books/OL1M
 * @property {string} [title]
 * @property {string} [subtitle]
 * @property {string} [ocaid]
 * @property {string[]} languages - language keys, e.g. /languages/eng
 * @property {string} [publish_date]
 * @property {string[]} [publishers]
 * @property {number} [cover] - first cover id
 * @property {string} [description] - editions.json only
 * @property {number} [number_of_pages] - editions.json only
 * @property {string} [physical_format] - editions.json only
 * @property {string} [isbn] - first ISBN-13, else first ISBN-10
 * @property {string} [ebook_access] - search only: public, borrowable, printdisabled or no_ebook
 */

/** @param {string|{value:string}|undefined} v - OL text fields come as either a string or {type, value} */
const textOf = v => (typeof v === 'string' ? v : v?.value || '').trim();

/**
 * @param {any} e - an editions.json entry
 * @returns {SlimEdition}
 */
export function slimEdition(e) {
    return {
        key: e.key,
        title: e.title,
        subtitle: e.subtitle,
        ocaid: e.ocaid,
        languages: (e.languages || []).map(l => l.key),
        publish_date: e.publish_date,
        publishers: e.publishers,
        cover: (e.covers || []).find(id => id > 0),
        description: textOf(e.description) || undefined,
        number_of_pages: e.number_of_pages,
        physical_format: e.physical_format,
        isbn: e.isbn_13?.[0] || e.isbn_10?.[0]
    };
}

/**
 * @param {any} doc - a /search/editions.json doc
 * @returns {SlimEdition}
 */
function slimSearchEdition(doc) {
    return {
        key: doc.key,
        title: doc.title,
        subtitle: doc.subtitle,
        ocaid: doc.ia?.[0],
        languages: (doc.language || []).map(code => `/languages/${code}`),
        publish_date: doc.publish_date?.[0],
        publishers: doc.publisher,
        cover: doc.cover_i > 0 ? doc.cover_i : undefined,
        isbn: doc.isbn?.find(isbn => isbn.length === 13) || doc.isbn?.[0],
        ebook_access: doc.ebook_access
    };
}

/**
 * @param {string} workKey
 * @param {''|'new'|'old'} sort
 */
async function fetchSearchPages(workKey, sort) {
    const editions = [];
    for (let page = 1; page <= MAX_PAGES; page++) {
        const params = new URLSearchParams({ q: `work_key:${workKey.split('/').pop()}`, fields: SEARCH_FIELDS, limit: String(PAGE_SIZE), page: String(page) });
        if (sort) params.set('sort', sort);
        const r = await fetch(`${OL}/search/editions.json?${params}`);
        if (!r.ok) throw new Error(`search/editions ${r.status}`);
        const d = await r.json();
        editions.push(...d.docs.map(slimSearchEdition));
        if (d.docs.length < PAGE_SIZE || page * PAGE_SIZE >= d.numFound) break;
    }
    return editions;
}

/**
 * A work's editions (up to 5000), in a publish-date order or search's own.
 * @param {string} workKey
 * @param {''|'new'|'old'} [sort]
 * @returns {Promise<SlimEdition[]>}
 */
export function fetchEditions(workKey, sort = '') {
    const id = `${workKey}|${sort}`;
    if (!memo.has(id)) {
        const p = fetchSearchPages(workKey, sort);
        // A failed fetch shouldn't stick: let the next caller retry
        p.catch(() => memo.delete(id));
        memo.set(id, p);
    }
    return memo.get(id);
}

/**
 * Each of a work's editions' ebook access level (public, borrowable, printdisabled). Editions
 * without an ebook are left out.
 * @param {string} workKey
 * @returns {Promise<Record<string, string>>} edition key → ebook_access
 */
export async function fetchEditionAccess(workKey) {
    const editions = await fetchEditions(workKey);
    return Object.fromEntries(editions.filter(e => e.ebook_access && e.ebook_access !== 'no_ebook').map(e => [e.key, e.ebook_access]));
}
