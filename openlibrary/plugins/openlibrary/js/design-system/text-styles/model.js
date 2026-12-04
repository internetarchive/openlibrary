/**
 * Turns scanned text into the rows of the text-style audit: one row per
 * distinct style, with where it is used and where its values come from.
 *
 * An occurrence is one element's text:
 *   { page, text, kind, desc, path, el, values, tokens, fallback }
 * `values` is scan.js's readValues(); `tokens` maps a property to
 * { token: name }, { derived: true } or null; `fallback` is true when the
 * first font in the stack is not the one drawn.
 */

/** The properties a style can be told apart by, in display order. */
export const PROPERTIES = [
    { id: 'family', label: 'Family', css: 'font-family' },
    { id: 'size', label: 'Size', css: 'font-size' },
    { id: 'weight', label: 'Weight', css: 'font-weight' },
    { id: 'italic', label: 'Italic', css: 'font-style' },
    { id: 'lh', label: 'Line height', css: 'line-height' },
    { id: 'ls', label: 'Letter spacing', css: 'letter-spacing' },
    { id: 'case', label: 'Case', css: 'text-transform' },
    { id: 'color', label: 'Colour', css: 'color' }
];

/** Colour varies with state and context far more than type does, so it does not split rows unless asked. */
export const DEFAULT_SPLIT = { family: true, size: true, weight: true, italic: true, lh: true, ls: true, case: true, color: false };

// A style counts as on tokens when these four all are; the rest are usually left at their defaults.
const CORE = ['family', 'size', 'weight', 'lh'];

const UNSET = { italic: false, ls: 0, case: 'none' };

export function formatValue(id, value) {
    if (id === 'size') return `${value}px`;
    if (id === 'italic') return value ? 'italic' : 'normal';
    if (id === 'ls') return value === 0 ? '0' : `${value > 0 ? '+' : ''}${value}em`;
    return String(value);
}

/** How one occurrence gets one property: 'token', 'derived' from a token, or 'none'. */
function sourceOf(occurrence, id) {
    const found = occurrence.tokens[id];
    if (found?.token) return { status: 'token', label: found.token };
    if (found?.derived) return { status: 'derived', label: formatValue(id, occurrence.values[id]) };
    return { status: 'none', label: formatValue(id, occurrence.values[id]) };
}

const tally = (items, keyOf) => {
    const counts = new Map();
    for (const item of items) {
        const key = keyOf(item);
        counts.set(key, (counts.get(key) || 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
};

function pickSample(occurrences, mostlyFallback) {
    const readable = o => o.kind === 'text' && o.text.length >= 10 && o.text.length <= 70 && /[a-z]{3}/i.test(o.text);
    return (
        occurrences.find(o => o.fallback === mostlyFallback && readable(o)) ||
        occurrences.find(readable) ||
        occurrences.find(o => o.text.length >= 4) ||
        occurrences[0]
    );
}

/**
 * Groups occurrences into distinct styles.
 * @param {object[]} occurrences
 * @param {Object<string, boolean>} split - Which properties tell two styles apart. Size always does.
 * @returns {object[]} Rows: { key, size, occurrences, pages, values, sources, tokenState, sample, fallback, near }.
 *   `values[id]` and `pages` are [value, count] pairs, most common first.
 *   `sources[id]` is [{ status, label, count }], most common first.
 *   `near` lists [row, property] for rows that differ from this one in that property alone.
 */
export function groupStyles(occurrences, split = DEFAULT_SPLIT) {
    const active = PROPERTIES.filter(property => property.id === 'size' || split[property.id]);
    const byKey = new Map();
    for (const occurrence of occurrences) {
        const key = active.map(property => occurrence.values[property.id]).join('|');
        if (!byKey.has(key)) byKey.set(key, { key, size: occurrence.values.size, occurrences: [] });
        byKey.get(key).occurrences.push(occurrence);
    }
    const rows = [...byKey.values()];
    for (const row of rows) {
        row.pages = tally(row.occurrences, o => o.page).sort((a, b) => a[0] - b[0]);
        row.values = {};
        row.sources = {};
        for (const { id } of PROPERTIES) {
            row.values[id] = tally(row.occurrences, o => o.values[id]);
            const sources = new Map();
            for (const occurrence of row.occurrences) {
                const source = sourceOf(occurrence, id);
                const key = `${source.status}|${source.label}`;
                if (!sources.has(key)) sources.set(key, { ...source, count: 0 });
                sources.get(key).count++;
            }
            row.sources[id] = [...sources.values()].sort((a, b) => b.count - a.count);
        }
        const onToken = CORE.map(id => row.sources[id].every(source => source.status === 'token'));
        const offToken = CORE.map(id => row.sources[id].every(source => source.status !== 'token'));
        row.tokenState = onToken.every(Boolean) ? 'on' : offToken.every(Boolean) ? 'off' : 'mixed';
        row.fallback = row.occurrences.filter(o => o.fallback).length;
        row.sample = pickSample(row.occurrences, row.fallback * 2 > row.occurrences.length);
        row.near = [];
    }
    linkNearRows(rows, active);
    return rows;
}

/** Styles one property apart are the first candidates to merge, so each row is told which those are. */
function linkNearRows(rows, active) {
    const compared = active.filter(property => property.id !== 'size');
    const bySize = new Map();
    for (const row of rows) {
        if (!bySize.has(row.size)) bySize.set(row.size, []);
        bySize.get(row.size).push(row);
    }
    for (const sameSize of bySize.values()) {
        for (let i = 0; i < sameSize.length; i++) {
            for (let j = i + 1; j < sameSize.length; j++) {
                const differing = compared.filter(property => sameSize[i].values[property.id][0][0] !== sameSize[j].values[property.id][0][0]);
                if (differing.length !== 1) continue;
                sameSize[i].near.push([sameSize[j], differing[0]]);
                sameSize[j].near.push([sameSize[i], differing[0]]);
            }
        }
    }
}

/** Whether a property is worth a chip on a row: always for the core four, otherwise only when it is set. */
export function isNotable(row, id) {
    if (!(id in UNSET)) return true;
    return row.values[id].some(([value]) => value !== UNSET[id]) || row.sources[id].some(source => source.status !== 'none');
}

function searchText(row) {
    const parts = [`${row.size}px`];
    for (const occurrence of row.occurrences) parts.push(occurrence.text, occurrence.desc, occurrence.path);
    for (const { id } of PROPERTIES) {
        for (const [value] of row.values[id]) parts.push(String(value));
        for (const source of row.sources[id]) parts.push(source.label);
    }
    return [...new Set(parts)].join(' ').toLowerCase();
}

/**
 * The rows to show, in order.
 * @param {object[]} rows - From groupStyles().
 * @param {{tokens: 'all'|'off'|'on', sort: 'largest'|'smallest'|'used', query: string}} view
 */
export function arrange(rows, { tokens = 'all', sort = 'largest', query = '' } = {}) {
    const needle = query.trim().toLowerCase();
    const shown = rows.filter(row => {
        if (tokens === 'on' && row.tokenState !== 'on') return false;
        if (tokens === 'off' && row.tokenState === 'on') return false;
        if (!needle) return true;
        row.search ??= searchText(row);
        return row.search.includes(needle);
    });
    const tie = (a, b) =>
        String(a.values.family[0][0]).localeCompare(String(b.values.family[0][0])) ||
        b.values.weight[0][0] - a.values.weight[0][0] ||
        b.occurrences.length - a.occurrences.length;
    if (sort === 'used') return shown.sort((a, b) => b.occurrences.length - a.occurrences.length || b.size - a.size);
    const direction = sort === 'smallest' ? 1 : -1;
    return shown.sort((a, b) => direction * (a.size - b.size) || tie(a, b));
}

/** The size-ramp tokens at each pixel size, e.g. 14 → ['--font-size-body-medium', …]. */
export function rampBySize(tokens) {
    const ramp = new Map();
    for (const token of tokens) {
        if (token.kind !== 'size' || !token.value.endsWith('px')) continue;
        const px = parseFloat(token.value);
        if (!ramp.has(px)) ramp.set(px, []);
        ramp.get(px).push(token.name);
    }
    return ramp;
}

/** The tokens a role token points at, outermost first: --font-size-overline → [--font-size-label-medium]. */
export function aliasChain(name, tokens) {
    const byName = new Map(tokens.map(token => [token.name, token]));
    const chain = [];
    for (let current = byName.get(name); current && chain.length < 5; current = byName.get(chain.at(-1))) {
        const target = /^var\(\s*(--[\w-]+)\s*\)$/.exec(current.raw)?.[1];
        if (!target) break;
        chain.push(target);
    }
    return chain;
}

// Primitives only: a hand-written 14px is best described by the ramp step it equals, not by every role built on it.
const PRIMITIVE_VALUE = { size: token => parseFloat(token.value), weight: token => Number(token.value), lh: token => Number(token.value) };

/** Tokens whose value a hand-written one already equals: the cheapest migrations. */
export function tokensWithValue(id, value, tokens) {
    const read = PRIMITIVE_VALUE[id];
    if (!read) return [];
    return tokens.filter(token => token.kind === id && !token.raw.startsWith('var(') && read(token) === value).map(token => token.name);
}

/** The headline numbers over a set of rows. */
export function summarize(rows, ramp) {
    const occurrences = rows.flatMap(row => row.occurrences);
    const distinct = id => new Set(occurrences.map(o => o.values[id])).size;
    const sizes = tally(rows, row => row.size).sort((a, b) => b[0] - a[0]);
    let fromToken = 0;
    for (const occurrence of occurrences) for (const id of CORE) if (occurrence.tokens[id]?.token) fromToken++;
    return {
        styles: rows.length,
        uses: occurrences.length,
        sizes,
        offRamp: sizes.filter(([size]) => !ramp.has(size)).length,
        weights: distinct('weight'),
        families: distinct('family'),
        lineHeights: distinct('lh'),
        tokenShare: occurrences.length ? fromToken / (occurrences.length * CORE.length) : 0,
        onTokens: rows.filter(row => row.tokenState === 'on').length
    };
}
