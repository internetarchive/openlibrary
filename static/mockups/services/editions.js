// All of a work's editions from openlibrary.org, slimmed to the fields the mockup uses.
// Big works take several requests, so results are cached per work: in memory (concurrent callers
// share one fetch) and in localStorage with a TTL.

const OL = 'https://openlibrary.org';
const PAGE_SIZE = 1000; // editions.json's max page size
const MAX_PAGES = 5; // caps the scan at 5000 editions
const CACHE_PREFIX = 'mk:editions:v3:';
const ORDER_CACHE_PREFIX = 'mk:edition-order:v1:';
const ACCESS_CACHE_PREFIX = 'mk:edition-access:v1:';
const CACHE_TTL_MS = 24 * 60 * 60 * 1000;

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
 * @property {string} [description]
 * @property {number} [number_of_pages]
 * @property {string} [physical_format]
 * @property {string} [isbn] - first ISBN-13, else first ISBN-10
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

/** @param {string} workKey */
function readCache(workKey) {
    try {
        const raw = localStorage.getItem(CACHE_PREFIX + workKey);
        if (!raw) return undefined;
        const { at, value } = JSON.parse(raw);
        if (Date.now() - at > CACHE_TTL_MS) {
            localStorage.removeItem(CACHE_PREFIX + workKey);
            return undefined;
        }
        return value;
    } catch {
        return undefined;
    }
}

/** @param {string} workKey @param {SlimEdition[]} value */
function writeCache(workKey, value) {
    try {
        localStorage.setItem(CACHE_PREFIX + workKey, JSON.stringify({ at: Date.now(), value }));
    } catch {
        // Quota exceeded or storage disabled: the in-memory copy still serves this page
    }
}

/** @param {string} workKey */
async function fetchAllPages(workKey) {
    const editions = [];
    let url = `${OL}${workKey}/editions.json?limit=${PAGE_SIZE}`;
    for (let page = 0; url && page < MAX_PAGES; page++) {
        const r = await fetch(url);
        if (!r.ok) throw new Error(`${r.status} fetching ${url}`);
        const data = await r.json();
        editions.push(...(data.entries || []).map(slimEdition));
        url = data.links?.next ? `${OL}${data.links.next}` : null;
    }
    return editions;
}

/**
 * All editions of a work (up to 5000), cached.
 * @param {string} workKey
 * @returns {Promise<SlimEdition[]>}
 */
export function fetchEditions(workKey) {
    if (!memo.has(workKey)) {
        const cached = readCache(workKey);
        const p = cached
            ? Promise.resolve(cached)
            : fetchAllPages(workKey).then(editions => {
                  writeCache(workKey, editions);
                  return editions;
              });
        // A failed fetch shouldn't stick: let the next caller retry
        p.catch(() => memo.delete(workKey));
        memo.set(workKey, p);
    }
    return memo.get(workKey);
}

/** @type {Map<string, Promise<string[]>>} */
const orderMemo = new Map();

/**
 * A work's edition keys in a search sort order, from /search/editions.json (which sorts by the
 * publish year solr parsed from each edition's free-text date). Cached like the editions.
 * @param {string} workKey
 * @param {'new'|'old'} sort
 * @returns {Promise<string[]>}
 */
export function fetchEditionOrder(workKey, sort) {
    const id = `${workKey}:${sort}`;
    if (!orderMemo.has(id)) {
        let cached;
        try {
            const parsed = JSON.parse(localStorage.getItem(ORDER_CACHE_PREFIX + id) || 'null');
            if (parsed && Date.now() - parsed.at < CACHE_TTL_MS) cached = parsed.value;
        } catch {
            // ignore unreadable cache entries
        }
        const params = new URLSearchParams({ q: `work_key:${workKey.split('/').pop()}`, sort, fields: 'key', limit: '1000' });
        const p = cached
            ? Promise.resolve(cached)
            : fetch(`${OL}/search/editions.json?${params}`)
                  .then(r => (r.ok ? r.json() : Promise.reject(new Error(`search/editions ${r.status}`))))
                  .then(d => {
                      const keys = d.docs.map(doc => doc.key);
                      try {
                          localStorage.setItem(ORDER_CACHE_PREFIX + id, JSON.stringify({ at: Date.now(), value: keys }));
                      } catch {
                          // quota or storage disabled
                      }
                      return keys;
                  });
        p.catch(() => orderMemo.delete(id));
        orderMemo.set(id, p);
    }
    return orderMemo.get(id);
}

/** @type {Map<string, Promise<Record<string, string>>>} */
const accessMemo = new Map();

/**
 * Each of a work's editions' ebook access level (public, borrowable, printdisabled), from
 * /search/editions.json. Editions without an ebook are left out. Cached like the editions.
 * @param {string} workKey
 * @returns {Promise<Record<string, string>>} edition key → ebook_access
 */
export function fetchEditionAccess(workKey) {
    if (!accessMemo.has(workKey)) {
        let cached;
        try {
            const parsed = JSON.parse(localStorage.getItem(ACCESS_CACHE_PREFIX + workKey) || 'null');
            if (parsed && Date.now() - parsed.at < CACHE_TTL_MS) cached = parsed.value;
        } catch {
            // ignore unreadable cache entries
        }
        const p = cached
            ? Promise.resolve(cached)
            : fetchAccessPages(workKey).then(access => {
                  try {
                      localStorage.setItem(ACCESS_CACHE_PREFIX + workKey, JSON.stringify({ at: Date.now(), value: access }));
                  } catch {
                      // quota or storage disabled
                  }
                  return access;
              });
        p.catch(() => accessMemo.delete(workKey));
        accessMemo.set(workKey, p);
    }
    return accessMemo.get(workKey);
}

/**
 * @param {string} workKey
 * @returns {Promise<Record<string, string>>}
 */
async function fetchAccessPages(workKey) {
    /** @type {Record<string, string>} */
    const access = {};
    for (let page = 1; ; page++) {
        const params = new URLSearchParams({
            q: `work_key:${workKey.split('/').pop()}`,
            fields: 'key,ebook_access',
            limit: '1000',
            page: String(page)
        });
        const r = await fetch(`${OL}/search/editions.json?${params}`);
        if (!r.ok) throw new Error(`search/editions ${r.status}`);
        const d = await r.json();
        for (const doc of d.docs) {
            if (doc.ebook_access && doc.ebook_access !== 'no_ebook') access[doc.key] = doc.ebook_access;
        }
        if (d.docs.length < 1000 || page * 1000 >= d.numFound) return access;
    }
}
