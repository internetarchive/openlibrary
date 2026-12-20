// Where a work ranks on openlibrary.org, e.g. "#3 most read in Sci-Fi" or "#12 most read from the
// 2010s". Uses search.json's sorts over a set of works (a genre, a decade); each (set, sort) top list
// is shared across works and cached in memory and localStorage.

const OL = 'https://openlibrary.org';
/** The divisive sort is only deployed on testing so far. */
const TESTING = 'https://testing.openlibrary.org';
const CACHE_PREFIX = 'mk:ranking:v6:';
const CACHE_TTL_MS = 24 * 60 * 60 * 1000;
/** How deep each top list goes; a work further down isn't ranked. */
const DEPTH = 100;

const { MIN_RATINGS } = await import(`./divisiveness.js${new URL(import.meta.url).search}`);

/**
 * The search sorts we rank by, how each reads, and how long a top list stays fresh.
 * "trending" sorts by trending_z_score: how far a work's recent activity is above its own norm,
 * so it reads as "Rising" rather than "Popular". The sort ranks every work, even ones with no
 * activity at all, so a small set's "#4 rising" can mean nothing happened; minScore keeps a
 * work out of the list unless its z-score says it really is up.
 */
// A few already-read logs would top a small set, so only works read by more than 10 people count
const READ = { sort: 'already_read', label: 'Most read', ttl: CACHE_TTL_MS, filter: 'already_read_count:[11 TO *]' };
/** By readinglog_count: everyone with the work on any shelf (want to read, reading, read). */
const POPULAR = { sort: 'readinglog', label: 'Most popular', ttl: CACHE_TTL_MS };
// A handful of 5-star ratings would top the list, so only works with enough ratings count
const RATED = { sort: 'rating', label: 'Top rated', ttl: CACHE_TTL_MS, filter: 'ratings_count:[10 TO *]' };
const RISING = { sort: 'trending', label: 'Rising', ttl: 60 * 60 * 1000, scoreField: 'trending_z_score', minScore: 2 };
const DIVISIVE = { sort: 'divisive', label: 'Most divisive', ttl: CACHE_TTL_MS, origin: TESTING };

/**
 * @typedef {object} Ranking
 * @property {number} rank - 1-based position
 * @property {string} label - e.g. "Most read"
 * @property {string} sort - search.json sort
 * @property {string} scope - what it ranks within, as read after the label: "in Sci-Fi", "from the 2010s";
 *     empty for site-wide
 * @property {string} noun - the ranked set, for "#3 of 5,049 <noun>": "Sci-Fi books", "books from the 2010s"
 * @property {number} total - works in that set
 * @property {string} href - the full list on openlibrary.org
 * @property {'genre'|'author'|'site'|'year'|'decade'|'century'} type
 * @property {string} [name] - the genre's name, for genre rankings
 * @property {boolean} headline - worth a badge under the title, not just a place in the full list
 * @property {string[]} keys - the ranked works' keys, best first, as deep as the list was fetched
 */

/**
 * A set of works to rank within.
 * @typedef {object} Scope
 * @property {string} q - search.json query selecting the set
 * @property {string} scope
 * @property {string} noun
 * @property {number|((total: number) => number)} maxRank - deepest rank worth a badge; big sets earn
 *   one further down, so it can depend on the set's size
 * @property {'genre'|'author'|'site'|'year'|'decade'|'century'} type
 * @property {number} [minTotal] - fewest works the set needs for a rank in it to mean anything
 * @property {{sort: string, label: string, ttl: number}[]} kinds - rankings to look up within it
 * @property {string} [name] - the genre's name, for genre scopes
 * @property {boolean} [minor] - list it with the rest, but not as a badge under the title
 */

/** @type {Map<string, Promise<{keys: string[], total: number}>>} */
const memo = new Map();

/** Solr field for a tag, by the work field it came from. */
const TAG_FIELDS = { genres: 'genre_key', subgenres: 'subgenre_key' };

/**
 * @param {string} setQ - the set of works ranked
 * @param {{sort: string, ttl: number, scoreField?: string, minScore?: number, origin?: string, filter?: string}} kind -
 *     filter narrows the set to the works this sort can rank fairly
 */
function fetchTopList(setQ, { sort, ttl, scoreField, minScore = -Infinity, origin = OL, filter }) {
    const q = filter ? `(${setQ}) AND ${filter}` : setQ;
    const id = `${q}|${sort}`;
    if (!memo.has(id)) {
        let cached;
        try {
            const parsed = JSON.parse(localStorage.getItem(CACHE_PREFIX + id) || 'null');
            if (parsed && Date.now() - parsed.at < ttl) cached = parsed.value;
        } catch {
            // ignore unreadable cache entries
        }
        const fields = scoreField ? `key,${scoreField}` : 'key';
        const params = new URLSearchParams({ q, sort, fields, limit: String(DEPTH) });
        const p = cached
            ? Promise.resolve(cached)
            : fetch(`${origin}/search.json?${params}`)
                  .then(r => (r.ok ? r.json() : Promise.reject(new Error(`search ${r.status}`))))
                  .then(d => {
                      const docs = scoreField ? d.docs.filter(doc => (doc[scoreField] ?? 0) >= minScore) : d.docs;
                      const value = { keys: docs.map(doc => doc.key), total: d.numFound };
                      try {
                          localStorage.setItem(CACHE_PREFIX + id, JSON.stringify({ at: Date.now(), value }));
                      } catch {
                          // quota or storage disabled
                      }
                      return value;
                  })
                  .catch(e => {
                      memo.delete(id);
                      throw e;
                  });
        memo.set(id, p);
    }
    return memo.get(id);
}

/**
 * @typedef {object} RankedWork
 * @property {string} key - the edition to show (in the browser's language where there is one), or the work
 * @property {string} workKey
 * @property {string} title
 * @property {number} [cover_i]
 * @property {number} [cover_width]
 * @property {number} [cover_height]
 * @property {string} [author]
 * @property {number} [already_read_count]
 * @property {number} [readinglog_count]
 * @property {number} [ratings_sortable] - the rating sort's score: the average, discounted for few ratings
 * @property {number[]} star_counts - ratings per star, [1★ … 5★]
 * @property {number} [trending_score_hourly_sum] - reading log activity over the last 24 hours
 */

/** @type {Map<string, Promise<RankedWork[]>>} */
const rankedWorksMemo = new Map();

/**
 * Titles, covers and authors for a ranked list's works, in the list's order.
 * @param {string[]} keys - work keys
 * @returns {Promise<RankedWork[]>}
 */
export function fetchRankedWorks(keys) {
    const id = keys.join(',');
    if (!rankedWorksMemo.has(id)) {
        const params = new URLSearchParams({
            q: `key:(${keys.map(k => `"${k}"`).join(' OR ')})`,
            fields:
                'key,title,cover_i,cover_width,cover_height,editions,editions.key,editions.title,editions.cover_i,editions.cover_width,editions.cover_height,author_name,' +
                'already_read_count,readinglog_count,ratings_sortable,ratings_count_1,ratings_count_2,ratings_count_3,ratings_count_4,ratings_count_5,trending_score_hourly_sum',
            limit: String(keys.length),
            lang: (navigator.language || 'en').split('-')[0]
        });
        const p = fetch(`${OL}/search.json?${params}`)
            .then(r => (r.ok ? r.json() : Promise.reject(new Error(`search ${r.status}`))))
            .then(d => {
                const byKey = new Map(
                    d.docs.map(work => {
                        const edition = work.editions?.docs?.[0];
                        const cover = edition?.cover_i ? edition : work;
                        return [
                            work.key,
                            {
                                key: edition?.key || work.key,
                                workKey: work.key,
                                title: edition?.title || work.title,
                                cover_i: cover.cover_i,
                                cover_width: cover.cover_width,
                                cover_height: cover.cover_height,
                                author: work.author_name?.[0],
                                already_read_count: work.already_read_count,
                                readinglog_count: work.readinglog_count,
                                ratings_sortable: work.ratings_sortable,
                                star_counts: [1, 2, 3, 4, 5].map(n => work[`ratings_count_${n}`] || 0),
                                trending_score_hourly_sum: work.trending_score_hourly_sum
                            }
                        ];
                    })
                );
                return keys.map(k => byKey.get(k)).filter(Boolean);
            })
            .catch(e => {
                rankedWorksMemo.delete(id);
                throw e;
            });
        rankedWorksMemo.set(id, p);
    }
    return rankedWorksMemo.get(id);
}

/** @param {number} n e.g. 21 → "21st" */
function ordinal(n) {
    const suffix = { one: 'st', two: 'nd', few: 'rd', other: 'th' }[new Intl.PluralRules('en', { type: 'ordinal' }).select(n)];
    return `${n}${suffix}`;
}

/**
 * Search queries for the works in each of a work's genres, subgenres and Dewey and LCC classes.
 * A class reads like a genre ("Top rated in American poetry in English"); the *_sort fields hold
 * a work's primary number, so a work with a stray 811 among others doesn't crowd the list.
 * @param {{genres?: import('./tags.js').Tag[], subgenres?: import('./tags.js').Tag[]}} tags
 * @param {import('./classifications.js').Classification[]} classes
 * @returns {{q: string, name: string, isClass: boolean}[]}
 */
export function findGenreQueries(tags, classes) {
    return [
        ...classes.map(c => ({ q: `${c.field}:${c.query}`, name: c.shortName, isClass: true })),
        ...Object.entries(TAG_FIELDS).flatMap(([workField, solrField]) =>
            (tags[workField] || []).map(tag => ({ q: `${solrField}:${tag.key.split('/').pop()}`, name: tag.name, isClass: false }))
        )
    ];
}

/**
 * The sets a work can rank within: each of its genres and subgenres, its Dewey and LCC classes, its
 * authors' works, its publication year if that's this year or last, its decade and its century.
 * @param {{genres?: import('./tags.js').Tag[], subgenres?: import('./tags.js').Tag[]}} tags
 * @param {number} [firstPublishYear]
 * @param {import('./classifications.js').Classification[]} [classes]
 * @param {{key: string, name: string}[]} [authors]
 * @param {boolean} [isDivisive] - whether its ratings are split enough to rank among divisive works
 * @returns {Scope[]}
 */
function scopesFor(tags, firstPublishYear, classes = [], authors = [], isDivisive = false) {
    const scopes = [];
    // Genre tags are the better headline, so a class only earns a badge for works without any
    const hasGenres = Object.keys(TAG_FIELDS).some(field => tags[field]?.length);
    for (const g of findGenreQueries(tags, classes)) {
        scopes.push({
            q: g.q,
            scope: `in ${g.name}`,
            noun: `${g.name} books`,
            maxRank: 10,
            type: 'genre',
            kinds: [POPULAR, READ, RATED, RISING],
            name: g.name,
            minor: g.isClass && hasGenres
        });
    }
    // "#1 most read by Stephen King" is news; "#1 of an author's 3 books" isn't. Among a dozen
    // books only a podium place stands out; it takes a big body of work for a top 10 to.
    for (const author of authors) {
        scopes.push({
            q: `author_key:${author.key.split('/').pop()}`,
            scope: `by ${author.name}`,
            noun: `books by ${author.name}`,
            maxRank: total => (total >= 40 ? 10 : 3),
            minTotal: 10,
            type: 'author',
            kinds: [POPULAR, READ, RATED]
        });
    }
    scopes.push({ q: '*:*', scope: '', noun: 'books', maxRank: DEPTH, type: 'site', kinds: [RISING] });
    // The sort ranks every work, so only a work that reads as divisive gets ranked among them
    if (isDivisive) {
        scopes.push({
            q: `ratings_count:[${MIN_RATINGS} TO *]`,
            scope: '',
            noun: `books with ${MIN_RATINGS}+ ratings`,
            maxRank: 25,
            type: 'site',
            kinds: [DIVISIVE]
        });
    }
    // Only "this year" and "last year": a work from 2026 or 2025 ranks among that year's works
    const thisYear = new Date().getFullYear();
    if (firstPublishYear === thisYear || firstPublishYear === thisYear - 1) {
        scopes.push({
            q: `first_publish_year:${firstPublishYear}`,
            scope: `of ${firstPublishYear}`,
            noun: `books from ${firstPublishYear}`,
            maxRank: 25,
            type: 'year',
            kinds: [POPULAR, READ, RATED]
        });
    }
    if (firstPublishYear) {
        const decade = Math.floor(firstPublishYear / 10) * 10;
        // A decade holds millions of works, so even #100 stands out
        scopes.push({
            q: `first_publish_year:[${decade} TO ${decade + 9}]`,
            scope: `from the ${decade}s`,
            noun: `books from the ${decade}s`,
            maxRank: DEPTH,
            type: 'decade',
            kinds: [POPULAR, READ, RATED],
            minor: decade < 1900
        });
    }
    if (firstPublishYear > 0) {
        // Calendar-style hundreds (1900–1999 is "the 20th century"), matching how people say it
        const start = Math.floor(firstPublishYear / 100) * 100;
        const name = `${ordinal(start / 100 + 1)} century`;
        scopes.push({
            q: `first_publish_year:[${start} TO ${start + 99}]`,
            scope: `from the ${name}`,
            noun: `books from the ${name}`,
            maxRank: DEPTH,
            type: 'century',
            kinds: [POPULAR, READ, RATED]
        });
    }
    return scopes;
}

/**
 * Where the work ranks within its genres, subgenres, Dewey class, publication year (if this year or
 * last), decade and century: rising rankings first, then the most impressive (see the sort below).
 * @param {string} workKey
 * @param {{genres?: import('./tags.js').Tag[], subgenres?: import('./tags.js').Tag[]}} tags
 * @param {object} [opts]
 * @param {number} [opts.firstPublishYear] - for the year, decade and century rankings
 * @param {import('./classifications.js').Classification[]} [opts.classes]
 * @param {{key: string, name: string}[]} [opts.authors]
 * @param {boolean} [opts.isDivisive]
 * @returns {Promise<Ranking[]>}
 */
export async function fetchRankings(workKey, tags, { firstPublishYear, classes, authors, isDivisive } = {}) {
    const jobs = scopesFor(tags, firstPublishYear, classes, authors, isDivisive).flatMap(scope => scope.kinds.map(kind => ({ scope, kind })));
    let rankings = [];
    // Two at a time, to go easy on search
    for (let i = 0; i < jobs.length; i += 2) {
        const results = await Promise.all(
            jobs.slice(i, i + 2).map(async ({ scope, kind }) => {
                const list = await fetchTopList(scope.q, kind).catch(() => null);
                const rank = list ? list.keys.indexOf(workKey) + 1 : 0;
                const maxRank = typeof scope.maxRank === 'function' ? scope.maxRank(list.total) : scope.maxRank;
                if (!rank || rank > maxRank || list.total < (scope.minTotal || 0)) return null;
                const href = `${kind.origin || OL}/search?${new URLSearchParams({ q: kind.filter ? `(${scope.q}) AND ${kind.filter}` : scope.q, sort: kind.sort })}`;
                return {
                    rank,
                    label: kind.label,
                    sort: kind.sort,
                    scope: scope.scope,
                    noun: scope.noun,
                    total: list.total,
                    href,
                    type: scope.type,
                    name: scope.name,
                    headline: !scope.minor,
                    keys: list.keys
                };
            })
        );
        rankings.push(...results.filter(Boolean));
    }
    // "#4 rising in Romance" says nothing "#4 rising" doesn't already: a set's rank can only match
    // or beat the site-wide one, so keep it only when it beats it
    const siteRising = rankings.find(r => r.type === 'site' && r.sort === RISING.sort);
    if (siteRising) {
        rankings = rankings.filter(r => r.type === 'site' || r.sort !== RISING.sort || r.rank < siteRising.rank);
    }
    // Rising first (it's news, and gone next week); the rest by impressiveness: medal tier first
    // (#1-3, #4-10, beyond), so a #3 in a genre beats a #10 in a century; within a tier the rarer
    // standing first (rank as a share of the set), so #1 of 2.1M beats #1 of 5,000
    const rising = r => (r.sort === RISING.sort ? 0 : 1);
    const tier = r => (r.rank <= 3 ? 0 : r.rank <= 10 ? 1 : 2);
    return rankings.sort((a, b) => rising(a) - rising(b) || tier(a) - tier(b) || a.rank / a.total - b.rank / b.total);
}
