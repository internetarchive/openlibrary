// Author profile for the book page's author card: photo, name, dates, a one-line byline, a
// Wikipedia link and social links. Combines the openlibrary.org author record with its linked
// Wikidata entity (if any), which is cached per QID in memory and localStorage.

const WIKIDATA_API = 'https://www.wikidata.org/w/rest.php/wikibase/v1/entities/items/';
const browserLang = (navigator.language || 'en').split('-')[0];
const CACHE_PREFIX = 'mk:wikidata:v2:';
const CACHE_TTL_MS = 7 * 24 * 60 * 60 * 1000;

/**
 * Profile links: the Wikidata property and/or openlibrary.org author identifier (remote_ids key)
 * holding each, and how a value becomes a URL. The OL identifier wins where both are set, since
 * it's what librarians curate on the author record.
 */
const SOCIAL_PROPERTIES = [
    { property: 'P856', label: 'Website', url: v => v },
    { property: 'P2003', remoteId: 'instagram', label: 'Instagram', url: v => `https://www.instagram.com/${v}/` },
    { property: 'P2002', remoteId: 'twitter', label: 'X', url: v => `https://x.com/${v}` },
    { property: 'P12361', remoteId: 'bluesky', label: 'Bluesky', url: v => `https://bsky.app/profile/${v}` },
    {
        property: 'P4033',
        label: 'Mastodon',
        url: v => {
            const [user, host] = v.split('@');
            return host ? `https://${host}/@${user}` : null;
        }
    },
    { property: 'P2013', label: 'Facebook', url: v => `https://www.facebook.com/${v}` },
    // Wikidata holds the channel ID; OL's youtube identifier is the path after youtube.com/
    {
        property: 'P2397',
        remoteId: 'youtube',
        label: 'YouTube',
        url: v => `https://www.youtube.com/channel/${v}`,
        remoteUrl: v => `https://www.youtube.com/${v}`
    },
    { property: 'P7085', label: 'TikTok', url: v => `https://www.tiktok.com/@${v}` },
    { property: 'P2963', remoteId: 'goodreads', label: 'Goodreads', url: v => `https://www.goodreads.com/author/show/${v}` }
];

/** @type {Map<string, Promise<WikidataSlim|null>>} */
const memo = new Map();

/**
 * @typedef {object} WikidataSlim
 * @property {Record<string, string>} descriptions - by language code
 * @property {Record<string, string>} labels - by language code (English and the browser's language only)
 * @property {Record<string, string>} wikipedia - article URL by language code
 * @property {Record<string, string[]>} statements - string values of the properties we use
 */

/**
 * @typedef {object} AuthorProfile
 * @property {string} key
 * @property {string} name
 * @property {string} [dates] - e.g. "1948–" or "1812–1870"
 * @property {string} [photo]
 * @property {string} [byline]
 * @property {string} [wikipedia]
 * @property {{label: string, url: string}[]} links
 * @property {Country[]} countries - birth country first (if known), then countries of citizenship
 */

/**
 * @typedef {object} Country
 * @property {string} code - ISO 3166-1 alpha-2, e.g. GB
 * @property {string} name
 * @property {boolean} born - country of birth
 * @property {boolean} citizen - country of citizenship
 */

/** @param {string|{value:string}|undefined} v - OL text fields come as either a string or {type, value} */
const textOf = v => (typeof v === 'string' ? v : v?.value || '').trim();

/** @param {any} entity - Wikidata REST API item */
function slimEntity(entity) {
    // P18 image, P27 citizenship, P19 place of birth, P17 country (of a place), P297 ISO alpha-2 code
    const wanted = ['P18', 'P27', 'P19', 'P17', 'P297', ...SOCIAL_PROPERTIES.map(s => s.property)];
    const statements = {};
    for (const p of wanted) {
        const values = (entity.statements?.[p] || [])
            .filter(s => s.rank !== 'deprecated')
            .map(s => s.value?.content)
            .filter(v => typeof v === 'string');
        if (values.length) statements[p] = values;
    }
    const wikipedia = {};
    for (const [site, link] of Object.entries(entity.sitelinks || {})) {
        const m = site.match(/^([a-z_]+)wiki$/);
        if (m && m[1] !== 'commons' && m[1] !== 'species') wikipedia[m[1]] = link.url;
    }
    const labels = {};
    for (const l of new Set(['en', browserLang])) if (entity.labels?.[l]) labels[l] = entity.labels[l];
    return { descriptions: entity.descriptions || {}, labels, wikipedia, statements };
}

/** @param {string} qid @returns {Promise<WikidataSlim|null>} */
function fetchWikidata(qid) {
    if (!memo.has(qid)) {
        let cached;
        try {
            const parsed = JSON.parse(localStorage.getItem(CACHE_PREFIX + qid) || 'null');
            if (parsed && Date.now() - parsed.at < CACHE_TTL_MS) cached = parsed.value;
        } catch {
            // ignore unreadable cache entries
        }
        const p = cached
            ? Promise.resolve(cached)
            : fetch(WIKIDATA_API + qid)
                  .then(r => (r.ok ? r.json() : null))
                  .then(entity => {
                      const slim = entity && slimEntity(entity);
                      try {
                          localStorage.setItem(CACHE_PREFIX + qid, JSON.stringify({ at: Date.now(), value: slim }));
                      } catch {
                          // quota or storage disabled
                      }
                      return slim;
                  })
                  .catch(() => null);
        memo.set(qid, p);
    }
    return memo.get(qid);
}

/** @param {string} code - ISO alpha-2 */
export const flagEmoji = code => String.fromCodePoint(...[...code.toUpperCase()].map(c => 0x1f1e6 + c.charCodeAt(0) - 65));

/**
 * The country (with an ISO code) for a Wikidata item that is either a country or a place in one.
 * Historical states without an ISO code give null.
 * @param {string} qid
 * @returns {Promise<{qid: string, code: string, name: string}|null>}
 */
async function countryOf(qid) {
    let item = await fetchWikidata(qid);
    if (item && !item.statements.P297 && item.statements.P17) {
        qid = item.statements.P17[0];
        item = await fetchWikidata(qid);
    }
    const code = item?.statements.P297?.[0];
    if (!code || !/^[A-Za-z]{2}$/.test(code)) return null;
    return { qid, code: code.toUpperCase(), name: item.labels[browserLang] || item.labels.en || code };
}

/**
 * Birth country first, then countries of citizenship; one entry per country.
 * @param {WikidataSlim|null} wd
 * @returns {Promise<Country[]>}
 */
async function fetchCountries(wd) {
    if (!wd) return [];
    const [birth, ...citizenships] = await Promise.all([
        wd.statements.P19?.[0] ? countryOf(wd.statements.P19[0]) : null,
        ...(wd.statements.P27 || []).slice(0, 4).map(countryOf)
    ]);
    /** @type {Map<string, Country>} */
    const byCode = new Map();
    if (birth) byCode.set(birth.code, { code: birth.code, name: birth.name, born: true, citizen: false });
    for (const c of citizenships.filter(Boolean)) {
        const existing = byCode.get(c.code);
        if (existing) existing.citizen = true;
        else byCode.set(c.code, { code: c.code, name: c.name, born: false, citizen: true });
    }
    return [...byCode.values()];
}

/** First line of an OL bio, cut to its first sentence when that line is long. @param {string} bio */
function firstLine(bio) {
    const line =
        bio
            .split(/\n/)
            .map(l => l.trim())
            .find(Boolean) || '';
    const plain = line.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1').replace(/[*_]/g, '');
    if (plain.length <= 220) return plain;
    const sentence = plain.match(/^.+?[.!?](?=\s|$)/);
    return sentence ? sentence[0] : `${plain.slice(0, 217)}…`;
}

/**
 * Build the card profile for an openlibrary.org author record.
 * @param {any} author - /authors/OL…A.json
 * @param {string} [lang] - preferred language code for the byline and Wikipedia link
 * @returns {Promise<AuthorProfile>}
 */
export async function fetchAuthorProfile(author, lang = browserLang) {
    const qid = author.remote_ids?.wikidata;
    const wd = qid ? await fetchWikidata(qid) : null;
    const countries = await fetchCountries(wd).catch(() => []);
    const st = wd?.statements || {};

    const olPhoto = (author.photos || []).find(id => id > 0);
    const photo = olPhoto
        ? `https://covers.openlibrary.org/a/id/${olPhoto}-M.jpg`
        : st.P18?.[0] && `https://commons.wikimedia.org/wiki/Special:FilePath/${encodeURIComponent(st.P18[0].replace(/ /g, '_'))}?width=240`;

    const byline = wd?.descriptions?.[lang] || wd?.descriptions?.en || (textOf(author.bio) && firstLine(textOf(author.bio))) || undefined;

    const olLinks = author.links || [];
    const wikipedia = wd?.wikipedia?.[lang] || wd?.wikipedia?.en || author.wikipedia || olLinks.find(l => /wikipedia\.org/.test(l.url))?.url;

    const links = [];
    for (const s of SOCIAL_PROPERTIES) {
        const olValue = s.remoteId && author.remote_ids?.[s.remoteId];
        const urls = olValue ? [(s.remoteUrl || s.url)(String(olValue).replace(/^@/, ''))] : (st[s.property] || []).map(s.url);
        for (const url of urls.filter(Boolean)) links.push({ label: s.label, url });
    }
    if (!links.some(l => l.label === 'Website')) {
        const site = olLinks.find(l => /official|website|homepage/i.test(l.title || ''));
        if (site) links.unshift({ label: 'Website', url: site.url });
    }

    const born = author.birth_date && String(author.birth_date).match(/\d{4}/)?.[0];
    const died = author.death_date && String(author.death_date).match(/\d{4}/)?.[0];
    // Wikidata bylines often carry the years already, e.g. "American writer (1875–1950)"
    const dates = (born || died) && !(born && byline?.includes(born)) ? `${born || '?'}–${died || ''}` : undefined;

    return { key: author.key, name: author.name || author.personal_name || 'Unknown author', dates, photo, byline, wikipedia, links, countries };
}

/**
 * @typedef {object} AuthorTopWorks
 * @property {{key: string, workKey: string, title: string, cover_i?: number, cover_width?: number, cover_height?: number}[]} works - most read first; each is the
 *     edition search picked for the browser's language (falling back to the work's cover)
 * @property {number} total - the author's work count
 */

/**
 * The author's most read works (by reading log count: want to read + currently reading + already read).
 * @param {string} authorKey - e.g. /authors/OL21594A
 * @param {number} [limit]
 * @returns {Promise<AuthorTopWorks>}
 */
export async function fetchAuthorTopWorks(authorKey, limit = 10) {
    const params = new URLSearchParams({
        q: `author_key:${authorKey.split('/').pop()}`,
        sort: 'readinglog',
        fields: 'key,title,cover_i,cover_width,cover_height,editions,editions.key,editions.title,editions.cover_i,editions.cover_width,editions.cover_height',
        limit: String(limit),
        lang: browserLang
    });
    const r = await fetch(`https://openlibrary.org/search.json?${params}`);
    if (!r.ok) throw new Error(`${r.status} fetching top works for ${authorKey}`);
    const data = await r.json();
    const works = data.docs.map(work => {
        const edition = work.editions?.docs?.[0];
        const cover = edition?.cover_i ? edition : work;
        return {
            key: edition?.key || work.key,
            workKey: work.key,
            title: edition?.title || work.title,
            cover_i: cover.cover_i,
            cover_width: cover.cover_width,
            cover_height: cover.cover_height
        };
    });
    return { works, total: data.numFound };
}
