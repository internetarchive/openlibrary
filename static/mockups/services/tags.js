// A work's typed tags (literary form, genres, subgenres) resolved to their names, from
// openlibrary.org. Tag records rarely change, so each is cached in memory and localStorage.

const OL = 'https://openlibrary.org';
const CACHE_PREFIX = 'mk:tag:v1:';
const CACHE_TTL_MS = 7 * 24 * 60 * 60 * 1000;

/**
 * @typedef {object} Tag
 * @property {string} key - e.g. /tags/OL177T
 * @property {string} name
 * @property {string} [description]
 */

/**
 * @typedef {object} WorkTags
 * @property {Tag[]} literaryForms
 * @property {Tag[]} genres
 * @property {Tag[]} subgenres
 */

/** @type {Map<string, Promise<Tag|null>>} */
const memo = new Map();

/** @param {string} key @returns {Promise<Tag|null>} */
function fetchTag(key) {
    if (!memo.has(key)) {
        let cached;
        try {
            const parsed = JSON.parse(localStorage.getItem(CACHE_PREFIX + key) || 'null');
            if (parsed && Date.now() - parsed.at < CACHE_TTL_MS) cached = parsed.value;
        } catch {
            // ignore unreadable cache entries
        }
        const p = cached
            ? Promise.resolve(cached)
            : fetch(`${OL}${key}.json`)
                  .then(r => (r.ok ? r.json() : null))
                  .then(t => {
                      const tag = t?.name ? { key, name: t.name, description: t.tag_description || undefined } : null;
                      try {
                          localStorage.setItem(CACHE_PREFIX + key, JSON.stringify({ at: Date.now(), value: tag }));
                      } catch {
                          // quota or storage disabled
                      }
                      return tag;
                  })
                  .catch(() => null);
        memo.set(key, p);
    }
    return memo.get(key);
}

/**
 * Tag references are stored either as bare keys or as {key} objects.
 * @param {any} work
 * @param {string} field
 * @returns {Promise<Tag[]>}
 */
async function fetchTagsOf(work, field) {
    const keys = (work[field] || []).map(v => (typeof v === 'string' ? v : v?.key)).filter(Boolean);
    return (await Promise.all([...new Set(keys)].map(fetchTag))).filter(Boolean);
}

/**
 * @param {any} work - /works/OL…W.json
 * @returns {Promise<WorkTags>}
 */
export async function fetchWorkTags(work) {
    const [literaryForms, genres, subgenres] = await Promise.all(['literary_forms', 'genres', 'subgenres'].map(f => fetchTagsOf(work, f)));
    return { literaryForms, genres, subgenres };
}
