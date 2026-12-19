// What kind of access an Internet Archive scan has, from archive.org's metadata API.
// Cached per ocaid in memory and in localStorage with a TTL.

const CACHE_PREFIX = 'mk:scan:v1:';
const CACHE_TTL_MS = 24 * 60 * 60 * 1000;

/** @type {Map<string, Promise<Scan>>} */
const memo = new Map();

/**
 * @typedef {object} Scan
 * @property {'public'|'borrow'|'printdisabled'|'none'} access - every access but 'none' has a preview
 * @property {string} [server] - the archive.org server holding the item, for BookReader URLs
 * @property {string} [dir] - the item's path on that server
 */

/** @param {string} ocaid @returns {Promise<Scan>} */
async function fetchScan(ocaid) {
    const r = await fetch(`https://archive.org/metadata/${ocaid}`);
    const md = r.ok ? await r.json() : null;
    if (!md?.metadata) return { access: 'none' };
    const collections = [].concat(md.metadata.collection || []);
    const restricted = String(md.metadata['access-restricted-item']) === 'true';
    const access = !restricted ? 'public' : collections.includes('inlibrary') ? 'borrow' : 'printdisabled';
    return { access, server: md.server, dir: md.dir };
}

/**
 * @param {string} ocaid
 * @returns {Promise<Scan>}
 */
export function loadScan(ocaid) {
    if (!memo.has(ocaid)) {
        let cached;
        try {
            const raw = localStorage.getItem(CACHE_PREFIX + ocaid);
            const parsed = raw && JSON.parse(raw);
            if (parsed && Date.now() - parsed.at < CACHE_TTL_MS) cached = parsed.value;
        } catch {
            // ignore unreadable cache entries
        }
        const p = cached
            ? Promise.resolve(cached)
            : fetchScan(ocaid).then(
                  scan => {
                      try {
                          localStorage.setItem(CACHE_PREFIX + ocaid, JSON.stringify({ at: Date.now(), value: scan }));
                      } catch {
                          // quota or storage disabled
                      }
                      return scan;
                  },
                  () => ({ access: 'none' })
              );
        memo.set(ocaid, p);
    }
    return memo.get(ocaid);
}
