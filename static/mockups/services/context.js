// Works to show alongside a work on a timeline: the rest of its series, its authors' other works, the most read works in
// its genres, and the most read works of each decade around them. From search.json; cached in memory and localStorage.

const OL = 'https://openlibrary.org';
const CACHE_PREFIX = 'mk:context:v2:';
const CACHE_TTL_MS = 24 * 60 * 60 * 1000;
const FIELDS = 'key,title,author_name,first_publish_year,cover_i,already_read_count,series_key,series_position,editions,editions.key,editions.cover_i';

/**
 * @typedef {object} ContextWork
 * @property {string} key
 * @property {string} title
 * @property {string[]} [author_name]
 * @property {number} [first_publish_year]
 * @property {number} [cover_i]
 * @property {number} [already_read_count]
 * @property {string[]} [series_key] - bare ids, e.g. OL326107L
 * @property {string[]} [series_position] - the work's place in each of series_key
 * @property {string} [edition] - the edition whose cover cover_i is, e.g. /books/OL1M
 */

/** @type {Map<string, Promise<ContextWork[]>>} */
const memo = new Map();

/**
 * A search.json doc as a ContextWork: on the edition search picked for it, with that edition's cover if it has one.
 * @param {any} doc
 * @returns {ContextWork}
 */
function toContextWork({ editions, ...work }) {
    const edition = editions?.docs?.[0];
    return edition ? { ...work, edition: edition.key, cover_i: edition.cover_i || work.cover_i } : work;
}

/**
 * search.json docs for a query, cached; each on the edition search picks for the browser's language.
 * @param {Record<string, string>} params - search.json params besides fields
 * @returns {Promise<ContextWork[]>}
 */
function searchWorks(params) {
    const qs = new URLSearchParams({ ...params, fields: FIELDS, lang: (navigator.language || 'en').split('-')[0] });
    const id = qs.toString();
    if (!memo.has(id)) {
        let cached;
        try {
            const parsed = JSON.parse(localStorage.getItem(CACHE_PREFIX + id) || 'null');
            if (parsed && Date.now() - parsed.at < CACHE_TTL_MS) cached = parsed.value;
        } catch {
            // ignore unreadable cache entries
        }
        const p = cached
            ? Promise.resolve(cached)
            : fetch(`${OL}/search.json?${qs}`)
                  .then(r => (r.ok ? r.json() : Promise.reject(new Error(`search.json ${r.status}`))))
                  .then(d => {
                      const works = d.docs.map(toContextWork);
                      try {
                          localStorage.setItem(CACHE_PREFIX + id, JSON.stringify({ at: Date.now(), value: works }));
                      } catch {
                          // quota or storage disabled
                      }
                      return works;
                  });
        p.catch(() => memo.delete(id));
        memo.set(id, p);
    }
    return memo.get(id);
}

/**
 * The most read works by any of these authors.
 * @param {string[]} authorKeys - bare ids, e.g. OL23919A
 * @param {number} limit
 * @returns {Promise<ContextWork[]>}
 */
export function fetchAuthorWorks(authorKeys, limit) {
    if (!authorKeys.length) return Promise.resolve([]);
    return searchWorks({ q: `author_key:(${authorKeys.join(' OR ')})`, sort: 'already_read', limit: String(limit) });
}

/**
 * The works in any of these series.
 * @param {string[]} seriesKeys - bare ids, e.g. OL326107L
 * @returns {Promise<ContextWork[]>}
 */
export function fetchSeriesWorks(seriesKeys) {
    if (!seriesKeys.length) return Promise.resolve([]);
    return searchWorks({ q: `series_key:(${seriesKeys.join(' OR ')})`, limit: '200' });
}

/**
 * The most read works first published in each decade, of all works or of those matching a query.
 * @param {number[]} decades - e.g. 1960 for the 1960s
 * @param {number} perDecade
 * @param {string} [within] - a search.json q the works must also match
 * @returns {Promise<Map<number, ContextWork[]>>}
 */
export async function fetchDecadeTops(decades, perDecade, within) {
    const tops = await fetchTopsByQuery(
        decades.map(d => `${within ? `${within} AND ` : ''}first_publish_year:[${d} TO ${d + 9}]`),
        perDecade
    );
    return new Map(decades.map((d, i) => [d, tops[i]]));
}

/**
 * The most read works of each query, two requests at a time.
 * @param {string[]} queries - search.json q values
 * @param {number} perQuery
 * @returns {Promise<ContextWork[][]>} in the queries' order
 */
async function fetchTopsByQuery(queries, perQuery) {
    /** @type {ContextWork[][]} */
    const results = [];
    let next = 0;
    const run = async () => {
        while (next < queries.length) {
            const i = next++;
            results[i] = await searchWorks({ q: queries[i], sort: 'already_read', limit: String(perQuery) }).catch(() => []);
        }
    };
    await Promise.all([run(), run()]);
    return results;
}

/**
 * Give each read work the cover of the edition the reader logged, else of the edition search.json
 * picks for the browser's language; the work's own cover when that edition has none.
 * @param {ContextWork[]} works - with edition set to the logged edition, if any
 */
async function pickReadEditions(works) {
    const lang = (navigator.language || 'en').split('-')[0];
    const logged = works.filter(w => w.edition);
    const unlogged = works.filter(w => !w.edition);
    const queries = [];
    for (let i = 0; i < logged.length; i += 100) {
        queries.push({
            q: `edition_key:(${logged
                .slice(i, i + 100)
                .map(w => w.edition.split('/').pop())
                .join(' OR ')})`
        });
    }
    for (let i = 0; i < unlogged.length; i += 100) {
        queries.push({
            q: `key:(${unlogged
                .slice(i, i + 100)
                .map(w => `"${w.key}"`)
                .join(' OR ')})`,
            lang
        });
    }
    const byWork = new Map(works.map(w => [w.key, w]));
    for (const params of queries) {
        const qs = new URLSearchParams({ ...params, fields: 'key,editions,editions.key,editions.cover_i', limit: '100' });
        const r = await fetch(`${OL}/search.json?${qs}`).catch(() => null);
        if (!r?.ok) continue;
        for (const doc of (await r.json()).docs) {
            const edition = doc.editions?.docs?.[0];
            const w = byWork.get(doc.key);
            if (!w || !edition) continue;
            w.edition = edition.key;
            if (edition.cover_i) w.cover_i = edition.cover_i;
        }
    }
}

/**
 * A reader's already-read shelf, as works shown by their logged (or best) edition; empty if it's private.
 * @param {string} username
 * @returns {Promise<ContextWork[]>}
 */
export async function fetchReadWorks(username) {
    const id = `read:v2:${username}`;
    if (!memo.has(id)) {
        const p = (async () => {
            try {
                const parsed = JSON.parse(localStorage.getItem(CACHE_PREFIX + id) || 'null');
                if (parsed && Date.now() - parsed.at < CACHE_TTL_MS) return parsed.value;
            } catch {
                // ignore unreadable cache entries
            }
            /** @type {ContextWork[]} */
            const works = [];
            for (let page = 1; page <= 10; page++) {
                const r = await fetch(`${OL}/people/${encodeURIComponent(username)}/books/already-read.json?page=${page}`);
                if (!r.ok) break;
                const d = await r.json();
                const entries = d.reading_log_entries || [];
                works.push(
                    ...entries.map(e => ({
                        key: e.work.key,
                        title: e.work.title,
                        author_name: e.work.author_names,
                        first_publish_year: e.work.first_publish_year,
                        cover_i: e.work.cover_id,
                        edition: e.logged_edition || undefined
                    }))
                );
                if (!entries.length || works.length >= (d.numFound || 0)) break;
            }
            await pickReadEditions(works);
            try {
                localStorage.setItem(CACHE_PREFIX + id, JSON.stringify({ at: Date.now(), value: works }));
            } catch {
                // quota or storage disabled
            }
            return works;
        })();
        p.catch(() => memo.delete(id));
        memo.set(id, p);
    }
    return memo.get(id);
}
