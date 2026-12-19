// Finds another edition of a work, in the same language as the one being shown, that has a
// previewable scan. Used when the current edition has no preview of its own.

const bust = new URL(import.meta.url).search;
const { fetchEditions } = await import(`./editions.js${bust}`);
const { loadScan } = await import(`./scans.js${bust}`);

const CACHE_PREFIX = 'mk:preview-edition:v1:';
const CACHE_TTL_MS = 24 * 60 * 60 * 1000;
const MAX_SCAN_CHECKS = 6; // archive.org metadata lookups per search
const ACCESS_RANK = { public: 3, borrow: 2, printdisabled: 1 };

/**
 * @typedef {object} PreviewEdition
 * @property {import('./editions.js').SlimEdition} edition
 * @property {'public'|'borrow'|'printdisabled'} access
 */

/**
 * An edition with a previewable scan in the same language as `edition`, preferring public over
 * borrowable over print-disabled scans. An edition with no language matches any language.
 * @param {{key: string}} work
 * @param {{key?: string, languages?: {key: string}[]}} edition - the page's current edition
 * @returns {Promise<PreviewEdition|null>}
 */
export async function findPreviewEdition(work, edition) {
    if (!work.key?.startsWith('/works/')) return null;
    const lang = edition.languages?.[0]?.key || '';
    const cacheKey = `${CACHE_PREFIX}${work.key}:${lang}`;
    try {
        const raw = localStorage.getItem(cacheKey);
        const parsed = raw && JSON.parse(raw);
        if (parsed && Date.now() - parsed.at < CACHE_TTL_MS) return parsed.value;
    } catch {
        // ignore unreadable cache entries
    }

    const editions = await fetchEditions(work.key);
    const candidates = editions.filter(e => e.ocaid && e.key !== edition.key && (!lang || e.languages.includes(lang)));

    let best = null;
    for (const e of candidates.slice(0, MAX_SCAN_CHECKS)) {
        const { access } = await loadScan(e.ocaid);
        if (access !== 'none' && ACCESS_RANK[access] > (best ? ACCESS_RANK[best.access] : 0)) {
            best = { edition: e, access };
            if (access === 'public') break;
        }
    }

    try {
        localStorage.setItem(cacheKey, JSON.stringify({ at: Date.now(), value: best }));
    } catch {
        // quota or storage disabled
    }
    return best;
}
