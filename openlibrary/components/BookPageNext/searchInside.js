/**
 * Full-text search inside one scanned book, using the same archive.org service
 * the book reader's search uses.
 */

const itemLocations = new Map();

async function locateItem(ocaid) {
    if (!itemLocations.has(ocaid)) {
        const response = await fetch(`https://archive.org/metadata/${encodeURIComponent(ocaid)}`);
        const item = await response.json();
        if (!item.server || !item.dir) throw new Error(`No archive.org item ${ocaid}`);
        itemLocations.set(ocaid, { server: item.server, dir: item.dir, pages: Number(item.metadata?.imagecount) || 0 });
    }
    return itemLocations.get(ocaid);
}

/** Splits "before <IA_FTS_MATCH>hit</IA_FTS_MATCH> after" into plain and matched runs. */
export function splitMatches(text) {
    return text
        .split(/(<IA_FTS_MATCH>.*?<\/IA_FTS_MATCH>)/)
        .filter(Boolean)
        .map(part => {
            const hit = part.startsWith('<IA_FTS_MATCH>');
            return { text: hit ? part.slice(14, -15) : part, hit };
        });
}

/**
 * How many matches fall in each of `count` equal slices of the book.
 *
 * @param {number[]} pages - the scan page of each match
 * @param {number} total - scan pages in the book
 */
export function bucketPages(pages, total, count = 60) {
    const span = Math.max(total, ...pages, 1);
    const buckets = Array.from({ length: count }, () => 0);
    for (const page of pages) {
        buckets[Math.min(count - 1, Math.floor((page / span) * count))] += 1;
    }
    return buckets;
}

/**
 * @param {string} ocaid - the scan's archive.org identifier
 * @param {string} query
 * @returns {Promise<{matches: Array<{page: number, parts: Array<{text: string, hit: boolean}>}>, pages: number}>}
 */
export async function searchInside(ocaid, query) {
    const { server, dir, pages } = await locateItem(ocaid);
    const params = new URLSearchParams({ item_id: ocaid, doc: ocaid, path: dir, q: query });
    const response = await fetch(`https://${server}/fulltext/inside.php?${params}`);
    if (!response.ok) throw new Error(`Search inside ${ocaid}: ${response.status}`);
    const result = await response.json();
    if (result.error) throw new Error(result.error);
    const matches = (result.matches || []).map(match => ({ page: match.par?.[0]?.page ?? 0, parts: splitMatches(match.text || '') }));
    return { matches, pages };
}

export function pageHref(ocaid, page, query) {
    return `https://archive.org/details/${encodeURIComponent(ocaid)}/page/n${page}/mode/2up?q=${encodeURIComponent(query)}`;
}

export function readerSearchHref(ocaid, query) {
    return `https://archive.org/details/${encodeURIComponent(ocaid)}?q=${encodeURIComponent(query)}`;
}
