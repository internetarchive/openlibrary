// What Tocky reads off a book's scan, via this server's /mockup/api/tocky/ (which holds the API key and
// lets librarians only): the publisher's blurb, printed review quotes and "About the author" texts, or
// the table of contents. A job takes a minute or so, so this asks again while it runs. Finished results
// are cached here and on the server.

const CACHE_PREFIX = 'mk:tocky:v2:';
const CACHE_TTL_MS = 7 * 24 * 60 * 60 * 1000;
/** Requests to make while the job runs; the server waits about 25s on each */
const MAX_TRIES = 8;

/**
 * @typedef {object} ScanReview
 * @property {string} quote - markdown
 * @property {string|null} attribution - markdown; the whole credit as printed
 * @property {{name: string, type: 'person'|'organization', description: string|null, works: string[]}[]} [authors]
 *   - who the credit names; description is markdown, e.g. "author of *Some Book*"
 */

/**
 * @typedef {object} ScanTexts
 * @property {string|null} description - markdown
 * @property {ScanReview[]} reviews
 * @property {{bio: string, name: string|null}[]} author_bios - bio is markdown
 */

/**
 * @typedef {object} ScanToc
 * @property {{level: number, label?: string, title?: string, pagenum?: string, authors?: string[]}[]} toc
 */

/**
 * @template {'description'|'toc'} T
 * @param {T} jobType
 * @param {string} ocaid
 * @returns {Promise<(T extends 'toc' ? ScanToc : ScanTexts)|null>} null if Tocky isn't set up, the reader
 *   isn't a librarian, the job failed, or it's still running after MAX_TRIES
 */
export async function fetchTockyResult(jobType, ocaid) {
    const cacheKey = `${CACHE_PREFIX}${jobType}:${ocaid}`;
    try {
        const parsed = JSON.parse(localStorage.getItem(cacheKey) || 'null');
        if (parsed && Date.now() - parsed.at < CACHE_TTL_MS) return parsed.value;
    } catch {
        // ignore unreadable cache entries
    }
    for (let i = 0; i < MAX_TRIES; i++) {
        const r = await fetch(`/mockup/api/tocky/${jobType}/${encodeURIComponent(ocaid)}`);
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
