// Popular snippets for a work: passages readers quote or highlight. Pre-loaded from
// data/snippets.json, standing in for real data (e.g. aggregated reader highlights).

const bust = new URL(import.meta.url).search;

/**
 * @typedef {object} Snippet
 * @property {string} text
 * @property {{key: string}} [edition] - the edition the text and page refer to
 * @property {string} [page] - page label, e.g. "42"
 * @property {string} [link] - the passage in a scan on archive.org, e.g. …/page/46?text=… (BookReader highlights it)
 * @property {number} [count] - how many readers saved it
 */

/** @type {Promise<Record<string, Snippet[]>>|undefined} */
let preloaded;

/**
 * @param {{key: string}} work
 * @returns {Promise<Snippet[]>}
 */
export async function fetchSnippets(work) {
    preloaded ??= fetch(new URL(`../data/snippets.json${bust}`, import.meta.url))
        .then(r => (r.ok ? r.json() : {}))
        .catch(() => ({}));
    return ((await preloaded)[work.key] || []).filter(s => s.text);
}
