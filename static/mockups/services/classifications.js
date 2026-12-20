// Labels for a work's Dewey Decimal and Library of Congress classifications, from the Library
// Explorer's class trees (data/ddc.json and data/lcc.json, copies of the ones in
// openlibrary/components/LibraryExplorer). The Dewey tree stops at sections (811.54 resolves to
// 811 "American poetry in English"); the LCC one at subclasses (PS3553 to PS "American literature").

const bust = new URL(import.meta.url).search;

/**
 * @typedef {object} Classification
 * @property {'DDC'|'LCC'} scheme
 * @property {string} field - the search field its query applies to: "ddc_sort" or "lcc_sort"
 * @property {string} code - the deepest matching class, e.g. "811" or "PS"
 * @property {string} name - its full heading
 * @property {string} shortName - the heading's first part, for headings that list several things
 *   ("German literature – Dutch literature – …" reads as "German literature")
 * @property {string} query - its prefix query on field, e.g. "811*" or "PS*"
 * @property {string[]} path - names from the top, e.g. ["Language and Literature", "American literature"]
 * @property {number} [count] - works in it when the tree was built
 */

/** @type {Map<string, Promise<any[]>>} */
const trees = new Map();

/** A class tree node standing in for subclasses its class doesn't have */
const PLACEHOLDER = /does not have any (official )?subclasses/i;

/**
 * The deepest class in a scheme's tree containing a sortable call number.
 * @param {'DDC'|'LCC'} scheme
 * @param {string} [sortable] - as in the search index's ddc_sort ("811.54") or lcc_sort ("PS-3553.00000000.O47478")
 * @returns {Promise<Classification|null>}
 */
async function findClass(scheme, sortable) {
    if (!sortable) return null;
    const file = scheme.toLowerCase();
    if (!trees.has(file)) {
        trees.set(
            file,
            fetch(new URL(`../data/${file}.json${bust}`, import.meta.url)).then(r => (r.ok ? r.json() : []))
        );
    }
    let nodes = await trees.get(file);
    let found = null;
    const path = [];
    for (;;) {
        const node = nodes?.find(n => n.query?.endsWith('*') && sortable.startsWith(n.query.slice(0, -1)));
        if (!node) break;
        // LCC classes E and F have a lone child that only says "E does not have any subclasses":
        // keep its narrower query under its parent's name
        const name = PLACEHOLDER.test(node.name) && found ? found.name : node.name;
        if (name !== found?.name) path.push(name);
        found = {
            scheme,
            field: `${file}_sort`,
            code: node.short.replace(/X+$/, '') || node.short,
            name,
            shortName: shortenHeading(name),
            query: node.query,
            path: [...path],
            count: node.count
        };
        nodes = node.children;
    }
    return found;
}

/**
 * The first part of a long heading that lists several things.
 * @param {string} name
 */
function shortenHeading(name) {
    return name.length > 40 ? name.split(/ – |\. /)[0] : name;
}

/**
 * The Dewey class a work belongs to.
 * @param {string} [ddcSort] - the work's ddc_sort, e.g. "811.54"
 */
export function fetchDdcClass(ddcSort) {
    return findClass('DDC', ddcSort);
}

/**
 * The Library of Congress subclass a work belongs to.
 * @param {string} [lccSort] - the work's lcc_sort, e.g. "PS-3553.00000000.O47478 T76 2005"
 */
export function fetchLccClass(lccSort) {
    return findClass('LCC', lccSort);
}
