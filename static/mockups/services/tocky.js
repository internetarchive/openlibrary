// What Tocky reads off a book's scan: the publisher's blurb, printed review quotes and "About the
// author" texts, via this server's /mockup/api/tocky/ (which holds the API key). A job takes a
// minute or so, so this asks again while it runs. Finished results are cached here and on the server.

const CACHE_PREFIX = 'mk:tocky:v1:';
const CACHE_TTL_MS = 7 * 24 * 60 * 60 * 1000;
/** Requests to make while the job runs; the server waits about 25s on each */
const MAX_TRIES = 8;

/**
 * @typedef {object} ScanTexts
 * @property {string|null} description
 * @property {{quote: string, attribution: string|null}[]} reviews
 * @property {{bio: string, name: string|null}[]} author_bios
 */

/**
 * @param {string} ocaid
 * @returns {Promise<ScanTexts|null>} null if Tocky isn't set up, failed, or is still running after MAX_TRIES
 */
export async function fetchScanTexts(ocaid) {
    const cacheKey = CACHE_PREFIX + ocaid;
    try {
        const parsed = JSON.parse(localStorage.getItem(cacheKey) || 'null');
        if (parsed && Date.now() - parsed.at < CACHE_TTL_MS) return parsed.value;
    } catch {
        // ignore unreadable cache entries
    }
    for (let i = 0; i < MAX_TRIES; i++) {
        const r = await fetch(`/mockup/api/tocky/description/${encodeURIComponent(ocaid)}`);
        if (!r.ok) return null;
        const found = await r.json();
        if (!found.done) continue;
        try {
            localStorage.setItem(cacheKey, JSON.stringify({ at: Date.now(), value: found }));
        } catch {
            // quota or storage disabled
        }
        return found;
    }
    return null;
}
