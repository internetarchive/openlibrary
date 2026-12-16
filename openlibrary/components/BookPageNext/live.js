/**
 * Builds the book object for any work from Open Library's public JSON APIs.
 * Sections the catalog has no data for are left null and the view hides them.
 */
import CONFIGS from '../configs.js';
import { availFromStatus, deriveTraits, isReadable, languageName, marcLanguage, pickBestEdition } from './book.js';
import { LIVE } from './strings.js';

const SEARCH_FIELDS = [
    'key',
    'title',
    'author_name',
    'author_key',
    'first_publish_year',
    'cover_i',
    'edition_count',
    'ratings_average',
    'ratings_count',
    'want_to_read_count',
    'currently_reading_count',
    'already_read_count',
    'number_of_pages_median',
    'language',
    'lexile',
    'id_librivox'
].join(',');

const EDITION_LIMIT = 200;
const AVAILABILITY_BATCH = 50;

async function getJson(url) {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`${response.status} for ${url}`);
    return response.json();
}

/** Like getJson, for the optional requests: a failure only means that section is left out. */
async function getJsonOr(url, fallback) {
    try {
        return await getJson(url);
    } catch {
        return fallback;
    }
}

const text = value => (typeof value === 'string' ? value : value?.value || '');

/** The catalog description without its trailing source links and "contains" lists. */
export function cleanDescription(description) {
    return text(description)
        .split(/\n\s*(?:-{4,}|\(\[source\]|\[source\]|Contains:|See also:|Also contained in:)/i)[0]
        .replace(/\[([^\]]+)\]\[\d+\]/g, '$1')
        .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
        .trim();
}

export function yearOf(publishDate) {
    const match = /(?<!\d)(1[4-9]\d\d|20\d\d)(?!\d)/.exec(publishDate || '');
    return match ? Number(match[1]) : null;
}

function normalizeEdition(raw, idx, uiLang) {
    const lang = raw.languages?.[0]?.key?.split('/').pop() || 'und';
    return {
        idx,
        key: raw.key.split('/').pop(),
        year: yearOf(raw.publish_date),
        title: raw.title || '',
        publisher: raw.publishers?.[0] || '',
        lang,
        langName: lang === 'und' ? LIVE.unknownLanguage : languageName(lang, uiLang),
        format: raw.physical_format || '',
        pages: raw.number_of_pages || null,
        editionName: raw.edition_name || '',
        traits: deriveTraits(raw),
        ocaid: raw.ocaid || null,
        cover: raw.covers?.find(id => id > 0) || null,
        isbn: raw.isbn_13?.[0] || raw.isbn_10?.[0] || null,
        firstSentence: text(raw.first_sentence),
        toc: raw.table_of_contents || null,
        avail: 'none'
    };
}

async function fetchAvailability(ocaids) {
    const statuses = {};
    const batches = [];
    for (let i = 0; i < ocaids.length; i += AVAILABILITY_BATCH) {
        batches.push(ocaids.slice(i, i + AVAILABILITY_BATCH));
    }
    const results = await Promise.all(
        batches.map(batch => getJsonOr(`${CONFIGS.OL_BASE_BOOKS}/availability/v2?type=identifier&ids=${batch.map(encodeURIComponent).join(',')}`, {}))
    );
    for (const result of results) {
        for (const [ocaid, entry] of Object.entries(result)) {
            statuses[ocaid] = availFromStatus(entry?.status);
        }
    }
    return statuses;
}

function decadeCounts(editions) {
    const counts = new Map();
    for (const e of editions) {
        if (e.year) {
            const decade = Math.floor(e.year / 10) * 10;
            counts.set(decade, (counts.get(decade) || 0) + 1);
        }
    }
    return [...counts.entries()].sort((a, b) => a[0] - b[0]);
}

function languageCounts(editions, uiLang) {
    const counts = new Map();
    for (const e of editions) {
        if (e.lang !== 'und') counts.set(e.lang, (counts.get(e.lang) || 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]).map(([code, count]) => ({ code, name: languageName(code, uiLang), count }));
}

function subjectGroups(work) {
    const groups = [
        [LIVE.subjects, work.subjects],
        [LIVE.people, work.subject_people],
        [LIVE.places, work.subject_places],
        [LIVE.times, work.subject_times]
    ];
    return groups.filter(([, items]) => items?.length).map(([label, items]) => ({ label, items: [...new Set(items)] }));
}

function contentsFrom(editions) {
    const source = editions.find(e => e.toc?.length > 2);
    if (!source) return null;
    const rows = source.toc
        .map((entry, idx) => ({ idx, n: '', title: text(entry.title) || text(entry.label), sum: entry.pagenum ? LIVE.page(entry.pagenum) : '' }))
        .filter(row => row.title);
    if (rows.length < 3) return null;
    return { groups: [{ label: '', rows }], place: null, tag: 'catalog', note: LIVE.contentsNote(source.year || '') };
}

async function fetchMoreByAuthor(authorKey, workKey) {
    if (!authorKey) return [];
    const params = new URLSearchParams({
        q: `author_key:${authorKey}`,
        sort: 'readinglog',
        fields: 'key,title,author_name,first_publish_year,cover_i,ratings_average,ebook_access',
        limit: '7'
    });
    const result = await getJsonOr(`${CONFIGS.OL_BASE_SEARCH}/search.json?${params}`, { docs: [] });
    return result.docs
        .filter(doc => doc.key !== workKey)
        .slice(0, 6)
        .map(doc => ({
            key: doc.key,
            title: doc.title,
            author: doc.author_name?.[0] || '',
            year: doc.first_publish_year || '',
            cover: doc.cover_i || null,
            rating: doc.ratings_average ? Math.round(doc.ratings_average * 10) / 10 : null,
            access: doc.ebook_access || 'no_ebook',
            why: ''
        }));
}

/**
 * The signed-in reader's shelf, rating and finish date for a work.
 * @param {string} workKey
 */
export async function fetchReading(workKey) {
    const olid = workKey.split('/').pop();
    const { works } = await getJson(`${CONFIGS.OL_BASE_SAVES}/partials/ReadingState.json?work_ids=${olid}`);
    const state = works[olid];
    return { shelf: state?.shelf ?? null, rating: state?.rating ?? null, readDate: state?.read_date ?? null, eventId: state?.event_id ?? null };
}

/**
 * @param {object} options
 * @param {string} options.workKey - e.g. "/works/OL66554W"
 * @param {string} [options.editionKey] - the edition the page was opened on, e.g. "/books/OL1M"
 * @param {string} [options.uiLang] - the page's interface language, e.g. "es"
 */
export async function loadLiveBook({ workKey, editionKey = '', uiLang = 'en' }) {
    const base = CONFIGS.OL_BASE_BOOKS;
    const searchParams = new URLSearchParams({ q: `key:${workKey}`, fields: SEARCH_FIELDS, limit: '1' });
    const [work, search, editionPage, ratings, shelves] = await Promise.all([
        getJson(`${base}${workKey}.json`),
        getJsonOr(`${CONFIGS.OL_BASE_SEARCH}/search.json?${searchParams}`, { docs: [] }),
        getJsonOr(`${base}${workKey}/editions.json?limit=${EDITION_LIMIT}`, { entries: [], size: 0 }),
        getJsonOr(`${base}${workKey}/ratings.json`, null),
        getJsonOr(`${base}${workKey}/bookshelves.json`, null)
    ]);
    const doc = search.docs[0] || {};
    const authorKey = doc.author_key?.[0] || work.authors?.[0]?.author?.key?.split('/').pop() || '';

    const editions = editionPage.entries.map((raw, i) => normalizeEdition(raw, i, uiLang)).sort((a, b) => (a.year || 9999) - (b.year || 9999));
    editions.forEach((edition, idx) => {
        edition.idx = idx;
    });
    const [statuses, more, author] = await Promise.all([
        fetchAvailability(editions.filter(e => e.ocaid).map(e => e.ocaid)),
        fetchMoreByAuthor(authorKey, workKey),
        doc.author_name?.[0] || !authorKey ? null : getJsonOr(`${base}/authors/${authorKey}.json`, null)
    ]);
    for (const e of editions) {
        if (e.ocaid) e.avail = statuses[e.ocaid] || 'none';
    }

    const total = doc.edition_count || editionPage.size || editions.length;
    const langs = languageCounts(editions, uiLang);
    const readerLang = marcLanguage(uiLang);
    const opened = editionKey ? editions.find(e => `/books/${e.key}` === editionKey) : null;
    const best = opened ? opened.idx : pickBestEdition(editions, readerLang);
    const bestEdition = best === null ? null : editions[best];
    const description = cleanDescription(work.description);
    const firstSentence =
        text(work.first_sentence) || bestEdition?.firstSentence || editions.find(e => e.lang === readerLang && e.firstSentence)?.firstSentence || '';
    const pages = doc.number_of_pages_median || bestEdition?.pages || null;
    const lexile = doc.lexile?.[0] || null;
    const hours = pages ? Math.max(1, Math.round((pages * 275) / 250 / 60)) : null;
    const dist = ratings?.counts || null;
    const ratingCount = ratings?.summary?.count || doc.ratings_count || 0;
    const counts = shelves?.counts || {};
    const librivox = doc.id_librivox?.[0];
    const readable = bestEdition && isReadable(bestEdition);

    return {
        id: 'live',
        demo: false,
        workKey,
        title: work.title || doc.title || '',
        author: doc.author_name?.[0] || author?.name || '',
        authorKey,
        authorYears: '',
        year: doc.first_publish_year || editions.find(e => e.year)?.year || null,
        kindLine: '',
        cover: work.covers?.find(id => id > 0) || doc.cover_i || bestEdition?.cover || null,
        pages,
        rating: ratingCount ? { avg: Math.round((ratings?.summary?.average || doc.ratings_average || 0) * 100) / 100, count: ratingCount, dist } : null,
        counts: {
            want: counts.want_to_read ?? doc.want_to_read_count ?? 0,
            reading: counts.currently_reading ?? doc.currently_reading_count ?? 0,
            read: counts.already_read ?? doc.already_read_count ?? 0
        },
        summary: description ? { text: description, tag: 'catalog' } : null,
        tagGroups: subjectGroups(work),
        tagsTag: 'catalog',
        badges: [],
        level:
            lexile || hours
                ? { lexile, time: hours ? LIVE.aboutHours(hours) : '', timeNote: hours ? LIVE.fromPages(pages) : '', timeTag: 'catalog', meters: [] }
                : null,
        fit: null,
        pulse: null,
        best,
        bestWhy: opened ? LIVE.openedEdition : bestEdition ? LIVE.bestWhy(bestEdition.lang === readerLang, bestEdition.avail) : '',
        route: {},
        listen: librivox
            ? { title: LIVE.listenFree, detail: LIVE.librivoxDetail, action: LIVE.play, href: `https://librivox.org/${librivox}`, tag: 'catalog' }
            : readable
              ? { title: LIVE.readAloud, detail: LIVE.readAloudDetail, action: LIVE.open, href: null, tag: 'catalog' }
              : null,
        libs: [],
        langs: langs.filter(l => l.code !== readerLang).slice(0, 4),
        moreLangs: Math.max(0, langs.filter(l => l.code !== readerLang).length - 4),
        taste: firstSentence
            ? { mode: 'locked', first: firstSentence, rest: [], epigraph: '', source: LIVE.firstSentenceSource, cta: '', tag: 'catalog' }
            : null,
        contents: contentsFrom(editions),
        search: { chips: [], default: '' },
        cast: null,
        editions: {
            total,
            nlang: doc.language?.length || langs.length,
            scanned: null,
            since: doc.first_publish_year || null,
            decades: decadeCounts(editions),
            list: editions,
            handPicked: false,
            note: total > editions.length ? LIVE.editionSample(editions.length, total) : LIVE.editionAll
        },
        honours: null,
        reviews: null,
        quotes: null,
        recs: { tag: 'catalog', items: more },
        series: null,
        adaptations: null
    };
}
