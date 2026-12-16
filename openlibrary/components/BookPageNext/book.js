/**
 * Helpers shared by the demo fixtures and the live catalog adapter. Both produce
 * the same book object, so the sections never need to know where it came from.
 */
import CONFIGS from '../configs.js';

/** The query parameter that switches a book page to this view. */
export const TOGGLE_PARAM = 'next';

/** Open Library's interface language codes mapped to the MARC codes editions carry. */
const MARC_LANGUAGE = {
    en: 'eng',
    es: 'spa',
    fr: 'fre',
    de: 'ger',
    it: 'ita',
    pt: 'por',
    ru: 'rus',
    zh: 'chi',
    ja: 'jpn',
    hi: 'hin',
    uk: 'ukr',
    cs: 'cze',
    hr: 'hrv',
    te: 'tel',
    ar: 'ara'
};

// Intl only knows the terminology codes; MARC uses the bibliographic ones.
const BIBLIOGRAPHIC_TO_TERMINOLOGY = { fre: 'fra', ger: 'deu', chi: 'zho', cze: 'ces', dut: 'nld', gre: 'ell', rum: 'ron', per: 'fas', wel: 'cym', ice: 'isl' };

export function marcLanguage(uiLang) {
    return MARC_LANGUAGE[(uiLang || 'en').slice(0, 2)] || 'eng';
}

/** A language's name in the page's language, or the code itself when the browser has no name for it. */
export function languageName(code, uiLang) {
    try {
        const names = new Intl.DisplayNames([uiLang || 'en'], { type: 'language', fallback: 'none' });
        return names.of(BIBLIOGRAPHIC_TO_TERMINOLOGY[code] || code) || code;
    } catch {
        return code;
    }
}

export function formatNumber(n, uiLang) {
    return new Intl.NumberFormat(uiLang || 'en').format(n);
}

/** @param {number|null} id - a cover ID. @param {'S'|'M'|'L'} size */
export function coverUrl(id, size = 'M') {
    return id ? `${CONFIGS.OL_BASE_COVERS}/b/id/${id}-${size}.jpg` : '';
}

/** The cover of an edition known only by its key. A 404 when it has none. */
export function editionCoverUrl(key, size = 'M') {
    return `${CONFIGS.OL_BASE_COVERS}/b/olid/${key.split('/').pop()}-${size}.jpg?default=false`;
}

/** The site that holds a book. Off openlibrary.org the demo books don't exist locally, so theirs is the public one. */
export function siteFor({ demo = false } = {}) {
    const local = /(^|\.)openlibrary\.org$/.test(location.hostname) || !demo;
    return local ? CONFIGS.OL_BASE_BOOKS : `https://${CONFIGS.OL_BASE_PUBLIC}`;
}

/** A link to another book that keeps the reader in this view. */
export function workHref(key, options) {
    return `${siteFor(options)}${key}?${TOGGLE_PARAM}`;
}

export function readerHref(ocaid) {
    return `https://archive.org/details/${encodeURIComponent(ocaid)}?ref=ol`;
}

export const isReadable = edition => edition.avail === 'read' || edition.avail === 'borrow';

/** Maps an entry from /availability/v2 to this view's availability states. */
export function availFromStatus(status) {
    return { open: 'read', borrow_available: 'borrow', borrow_unavailable: 'wait', private: 'pd' }[status] || 'none';
}

const AVAIL_RANK = { read: 4, borrow: 3, wait: 2, pd: 1, none: 0 };

/**
 * The edition to offer first: one the reader can open now, in their language,
 * preferring recent printings with a cover.
 *
 * @param {Array} editions
 * @param {string} language - MARC code of the reader's language
 * @returns {number|null} the edition's idx
 */
export function pickBestEdition(editions, language) {
    let best = null;
    let bestScore = -1;
    for (const e of editions) {
        const score = AVAIL_RANK[e.avail] * 10 + (e.lang === language ? 6 : 0) + (e.cover ? 1 : 0) + (e.year ? Math.min(e.year, 2100) / 10000 : 0);
        if (score > bestScore) {
            best = e.idx;
            bestScore = score;
        }
    }
    return best;
}

const TRAIT_PATTERNS = [
    ['Large print', /large[\s-]?(print|type)/i],
    ['Illustrated', /illustrat/i],
    ['Annotated', /annotat/i],
    ['Abridged', /abridg/i],
    ['Audiobook', /audio|\bcd\b|mp3/i],
    ['Anniversary edition', /anniversary/i],
    ['First edition', /\b(first|1st) ed/i]
];

/** Edition traits a reader chooses by, read off the free-text catalog fields. */
export function deriveTraits(edition) {
    const text = [edition.title, edition.subtitle, edition.edition_name, edition.physical_format, edition.by_statement].filter(Boolean).join(' ');
    return TRAIT_PATTERNS.filter(([, pattern]) => pattern.test(text)).map(([name]) => name);
}

/** Strip values (mention counts, or 0-3 presence levels) as cell opacities with a tooltip each. */
export function stripCells(vals, { mode, breaks = [], labels = null }, chapterLabel, mentionLabel) {
    const max = Math.max(1, ...vals);
    return vals.map((v, i) => {
        const name = labels ? labels[i] : chapterLabel(i + 1);
        const alpha = mode === 'levels' ? [0, 0.28, 0.6, 1][v] : v === 0 ? 0 : 0.16 + 0.84 * Math.sqrt(v / max);
        return { alpha, tip: mode === 'levels' ? name : mentionLabel(name, v), gap: breaks.includes(i) };
    });
}

/**
 * How many leading items fit on one line, leaving room for a "more" button
 * unless all of them fit. Always at least one.
 * @param {number[]} widths
 * @param {number} moreWidth
 * @param {number} available
 * @param {number} gap
 */
export function fitCount(widths, moreWidth, available, gap) {
    const total = widths.reduce((sum, width) => sum + width, 0) + gap * (widths.length - 1);
    if (total <= available) return widths.length;
    let used = moreWidth;
    const overflowAt = widths.findIndex(width => (used += width + gap) > available);
    return Math.max(1, overflowAt);
}
