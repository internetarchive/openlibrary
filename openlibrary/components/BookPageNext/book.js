/**
 * Helpers shared by the demo fixtures and the live catalog adapter. Both produce
 * the same book object, so the sections never need to know where it came from.
 */
import { siteLanguageToMarc } from '../../plugins/openlibrary/js/search-modal/constants.js';
import CONFIGS from '../configs.js';

/** The query parameter that switches a book page to this view. */
export const TOGGLE_PARAM = 'next';

// Intl only knows the terminology codes; MARC uses the bibliographic ones.
const BIBLIOGRAPHIC_TO_TERMINOLOGY = { fre: 'fra', ger: 'deu', chi: 'zho', cze: 'ces', dut: 'nld', gre: 'ell', rum: 'ron', per: 'fas', wel: 'cym', ice: 'isl' };

/** The MARC code editions carry for one of the site's interface languages. */
export function marcLanguage(uiLang) {
    return siteLanguageToMarc((uiLang || 'en').slice(0, 2)) || 'eng';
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

/**
 * How hard the prose is, from a Lexile measure. Not an age or a school grade: Lexile ignores
 * subject matter, so horror and adult romance often measure the same as children's books.
 *
 * @returns {'beginner'|'easy'|'moderate'|'challenging'}
 */
export function difficultyOf(lexile) {
    if (lexile < 500) return 'beginner';
    if (lexile < 800) return 'easy';
    if (lexile < 1100) return 'moderate';
    return 'challenging';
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

/** Where an edition that can be opened opens. The demo books' scans may not exist on this site, so theirs open on archive.org. */
export function openHref(edition, { demo = false } = {}) {
    if (edition.partner) return `${siteFor({ demo })}/books/${edition.key}/-/borrow?action=${edition.avail === 'borrow' ? 'borrow' : 'read'}`;
    const ocaid = encodeURIComponent(edition.ocaid);
    return demo ? `https://archive.org/details/${ocaid}?ref=ol` : `${siteFor()}/borrow/ia/${ocaid}?ref=ol`;
}

/** A scan open only to readers with print disabilities ('pd') is one they can read ('special'). */
export const editionForReader = (edition, printDisabled) => (printDisabled && edition.avail === 'pd' ? { ...edition, avail: 'special' } : edition);

export const isReadable = edition => ['read', 'borrow', 'special'].includes(edition.avail);

/** Read, borrowed or listened to from this page. */
export const canOpen = edition => isReadable(edition) || edition.avail === 'listen';

/** Maps an entry from /availability/v2 to this view's availability states. */
export function availFromStatus(status) {
    return { open: 'read', borrow_available: 'borrow', borrow_unavailable: 'wait', private: 'pd' }[status] || 'none';
}

/** How this view offers each access a record's own `providers` can name; the rest can't be opened for free. */
const PROVIDER_AVAIL = { read: 'read', 'open-access': 'read', listen: 'listen', borrow: 'borrow' };

const hostOf = url => /^https?:\/\/(?:www\.)?([^/?#:]+)/i.exec(url || '')?.[1] || '';

/**
 * The partner whose own copy an edition opens ahead of any archive.org scan.
 * @param {object} raw - the edition record
 * @param {Object<string, string>} partners - partner names by identifier, in the site's order
 * @returns {{name: string, avail: string}|null}
 */
export function partnerFor(raw, partners = {}) {
    const id = Object.keys(partners).find(name => raw.identifiers?.[name]?.length);
    if (id) return { name: partners[id], avail: id === 'librivox' ? 'listen' : 'read' };
    for (const { access = 'read', format, url } of raw.providers || []) {
        const avail = PROVIDER_AVAIL[access];
        if (avail && hostOf(url)) return { name: hostOf(url), avail: avail === 'read' && format === 'audio' ? 'listen' : avail };
    }
    return null;
}

const OPENED_KIND = { read: 'read', borrow: 'borrow', listen: 'listen', special: 'special' };

/**
 * What the page offers for an edition. The server knows the reader's loan and
 * place in line; until it answers, the catalog's availability stands in.
 * @param {object} edition
 * @param {object|null} actions - the edition's /partials/EditionActions.json, once loaded
 * @param {{demo: boolean}} options
 */
export function accessFor(edition, actions, options) {
    if (actions) return actions.access;
    const kind = OPENED_KIND[edition.avail] || null;
    return { kind, href: kind && openHref(edition, options), provider: edition.partner || null, loan: null, waitlist: null };
}

/** Whether accessFor's answer lets the reader have the whole book now, which a preview or a checked-out copy doesn't. */
export const opensNow = access => access.kind in OPENED_KIND;

/** Full calendar years a US copyright lasts for a book of this age, after the year it was published. */
const US_COPYRIGHT_YEARS = 95;

/**
 * The January 1 on which a book enters the US public domain, when that is the next one.
 * Catalog dates can be wrong, so an edition from that year, in the language on offer, has to back the year up.
 * @param {object} book
 * @param {object} edition - the edition on offer
 * @param {Date} [now]
 * @returns {Date|null}
 */
export function publicDomainDate(book, edition, now = new Date()) {
    const published = now.getFullYear() - US_COPYRIGHT_YEARS;
    if (book.year !== published) return null;
    const backed = book.editions.list.some(e => e.year === published && e.lang === edition.lang);
    return backed ? new Date(Date.UTC(now.getFullYear() + 1, 0, 1)) : null;
}

const AVAIL_RANK = { read: 5, borrow: 4, special: 4, listen: 3, wait: 2, pd: 0, none: 0 };

const UNKNOWN_LANGUAGE = 'und';

/**
 * The edition to offer first: one in the reader's language, however easy others are to
 * open, as they probably can't read those. A language that isn't recorded is usually
 * English, so it comes next for an English reader. Among equals, one they can open now,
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
        const languageScore = e.lang === language ? 200 : e.lang === UNKNOWN_LANGUAGE && language === 'eng' ? 100 : 0;
        const score = languageScore + AVAIL_RANK[e.avail] * 10 + (e.cover ? 1 : 0) + (e.year ? Math.min(e.year, 2100) / 10000 : 0);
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
