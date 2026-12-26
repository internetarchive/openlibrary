// Works like a given one, for the book page's "Similar to this" carousels: search.json's top works
// for a query, and how many works carry a subject. Answers are memoized in memory by full query,
// and at most two requests are out at once, to go easy on search.

const OL = 'https://openlibrary.org';
const MAX_IN_FLIGHT = 2;
/** The site's UI language, as the header search passes it to its own language helpers. */
const siteLang = /** @type {HTMLElement|null} */ (document.querySelector('[data-search-lang]'))?.dataset.searchLang || document.documentElement.lang || 'en';

/**
 * A copy of UI_LANG_TO_MARC in openlibrary/plugins/openlibrary/js/search-modal/constants.js: that
 * file is only served inside hashed webpack bundles, so this unbundled page can't import it.
 */
const UI_LANG_TO_MARC = {
    ar: 'ara',
    as: 'asm',
    az: 'aze',
    bn: 'ben',
    ca: 'cat',
    cs: 'cze',
    de: 'ger',
    en: 'eng',
    es: 'spa',
    fr: 'fre',
    hi: 'hin',
    hr: 'hrv',
    id: 'ind',
    it: 'ita',
    ja: 'jpn',
    kn: 'kan',
    ko: 'kor',
    mr: 'mar',
    nl: 'dut',
    pl: 'pol',
    pt: 'por',
    ro: 'rum',
    ru: 'rus',
    sc: 'srd',
    sl: 'slv',
    sq: 'alb',
    sv: 'swe',
    te: 'tel',
    tl: 'tgl',
    tr: 'tur',
    uk: 'ukr',
    zh: 'chi'
};
const marcLanguage = UI_LANG_TO_MARC[siteLang] || '';

// Search applies the edition.* clauses of a query together to each edition, so with both filters a
// work only matches through an edition that is readable *and* in the site's language; the plain
// clauses keep out works without editions, which edition.* clauses let through.
/** Matches works with an edition in the site's language; empty for languages not mapped. */
export const LANGUAGE_FILTER = marcLanguage ? `language:${marcLanguage} edition.language:${marcLanguage}` : '';
/** Matches works with a scan that can be read or borrowed, as the site's own carousels do. */
export const READABLE_FILTER = 'ebook_access:[borrowable TO *] edition.ebook_access:[borrowable TO *]';

/**
 * Subjects too broad (or too much about the library itself) to say what a book is like; from
 * Work.filter_problematic_subjects on the site, plus a few common catch-alls.
 */
const GENERIC_SUBJECTS = new Set([
    'accessible_book',
    'protected_daisy',
    'in_library',
    'overdrive',
    'large_type_books',
    'internet_archive_wishlist',
    'fiction',
    'popular_print_disabled_books',
    'fiction_in_english',
    'open_library_staff_picks',
    'inlibrary',
    'printdisabled',
    'browserlending',
    'biographies',
    'open_syllabus_project',
    'history',
    'long_now_manual_for_civilization',
    'popular_works',
    'nonfiction',
    'literature',
    'biography',
    'autobiography',
    'memoir',
    'adult',
    'contemporary',
    'new_york_times_bestseller',
    'autobiographies'
]);

let inFlight = 0;
/** @type {(() => void)[]} */
const waiting = [];

/**
 * Fetch JSON, waiting for a free request slot first.
 * @param {string} url
 */
async function fetchPolitely(url) {
    if (inFlight < MAX_IN_FLIGHT) inFlight++;
    // The finishing request hands its slot straight over, so inFlight stays counted
    else await new Promise(resolve => waiting.push(resolve));
    try {
        const r = await fetch(url);
        if (!r.ok) throw new Error(`search ${r.status}`);
        return await r.json();
    } finally {
        const next = waiting.shift();
        if (next) next();
        else inFlight--;
    }
}

/** @type {Map<string, Promise<any>>} */
const memo = new Map();

/**
 * Memoized fetchPolitely, forgetting failures so they can be retried.
 * @param {string} url
 */
function fetchMemoized(url) {
    if (!memo.has(url)) {
        memo.set(
            url,
            fetchPolitely(url).catch(e => {
                memo.delete(url);
                throw e;
            })
        );
    }
    return memo.get(url);
}

/**
 * The top works matching a query, each shown by an edition in the site's language where there is one.
 * @param {string} q - search.json query
 * @param {string} [sort] - search.json sort; relevance when empty
 * @param {number} [limit]
 * @returns {Promise<{works: {key: string, workKey: string, title: string, cover_i?: number, cover_width?: number, cover_height?: number, author?: string}[], total: number}>}
 */
export async function fetchSimilarWorks(q, sort = '', limit = 12) {
    const params = new URLSearchParams({
        q,
        fields: 'key,title,cover_i,cover_width,cover_height,author_name,lcc_sort,editions,editions.key,editions.title,editions.cover_i,editions.cover_width,editions.cover_height',
        limit: String(limit),
        lang: siteLang
    });
    if (sort) params.set('sort', sort);
    const data = await fetchMemoized(`${OL}/search.json?${params}`);
    const works = data.docs.map(work => {
        const edition = work.editions?.docs?.[0];
        const cover = edition?.cover_i ? edition : work;
        return {
            key: edition?.key || work.key,
            workKey: work.key,
            title: edition?.title || work.title,
            cover_i: cover.cover_i,
            cover_width: cover.cover_width,
            cover_height: cover.cover_height,
            author: work.author_name?.[0],
            lcc: work.lcc_sort
        };
    });
    return { works, total: data.numFound };
}

/**
 * How many works match a query.
 * @param {string} q
 * @returns {Promise<number>}
 */
export async function countWorks(q) {
    const params = new URLSearchParams({ q, fields: 'key', limit: '0' });
    return (await fetchMemoized(`${OL}/search.json?${params}`)).numFound;
}

/**
 * How many works match each query, in order, null where a search failed; counted (and cached for a
 * day) by this server, which searches several at once, so one request covers what would otherwise
 * queue here.
 * @param {string[]} queries - at most 300
 * @returns {Promise<(number|null)[]>}
 */
export async function countWorksBatch(queries) {
    if (!queries.length) return [];
    const r = await fetch('/mockup/api/counts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ queries })
    });
    if (!r.ok) throw new Error(`counts ${r.status}`);
    return (await r.json()).counts;
}

/**
 * The subjects worth searching by, as the site's "Available books like this one" carousel picks
 * them: no catch-alls, and only plain words, which search can match as a phrase.
 * @param {string[]} subjects
 */
export function findRelatedSubjects(subjects) {
    return filterGenericSubjects(subjects).filter(s => /^[a-z0-9 ]+$/i.test(s));
}

/**
 * A work's subjects bar duplicates and catch-alls.
 * @param {string[]} subjects
 */
export function filterGenericSubjects(subjects) {
    return [...new Set(subjects)].filter(s => !GENERIC_SUBJECTS.has(toSubjectKey(s)));
}

/** Characters search drops from a subject's key (normalize_subject_name's _SUBJECT_CHARS_TO_DROP). */
const SUBJECT_CHARS_TO_DROP = /[;/?:@&=+$,<>#%"{}|\\^[\]`\n\r]/g;

/**
 * A subject's key as search stores it in subject_key, e.g. "Change (Psychology)" → "change_(psychology)".
 * @param {string} subject
 */
function toSubjectKey(subject) {
    return subject.trim().toLowerCase().replace(SUBJECT_CHARS_TO_DROP, '').replaceAll(' ', '_');
}

/**
 * The query for works with exactly one of these subjects, rather than any subject containing their words.
 * @param {...string} subjects
 */
export function buildSubjectQuery(...subjects) {
    // Quoted, as keys keep characters like parentheses that search would otherwise parse
    const keys = [...new Set(subjects.map(s => `"${toSubjectKey(s)}"`))];
    return `subject_key:${keys.length > 1 ? `(${keys.join(' OR ')})` : keys[0]}`;
}

/**
 * A subject with and without a trailing "fiction", spelled as the catalogue does,
 * e.g. "Middle East, fiction" → "Middle East", "Middle East, fiction", "Middle East--Fiction".
 * @param {string} subject
 */
export function listFictionSpellings(subject) {
    const core = subject.replace(/\s*(,|--)\s*fiction$/i, '');
    // "Domestic fiction" already says it
    if (/fiction$/i.test(core)) return [subject];
    return [core, `${core}, fiction`, `${core}--Fiction`];
}

/** Parts of a subject saying only that it's fiction, e.g. in "Librarians--Fiction" or "FICTION / Horror / General". */
const FORM_PARTS = new Set(['fiction', 'general']);

/**
 * A subject reduced to what it's about, to tell spellings of one subject apart from different ones:
 * lowercase, its "/", ",", "--" or " - " separated parts bar FORM_PARTS, e.g. "Fiction, fantasy,
 * general" → "fantasy", "Time travel--Fiction" → "time travel".
 * @param {string} subject
 */
export function normalizeSubject(subject) {
    return subject
        .toLowerCase()
        .split(/\s*(?:\/|,|--| - )\s*/)
        .map(part => part.trim().replace(/\.$/, ''))
        .filter(part => part && !FORM_PARTS.has(part))
        .join(', ');
}
