/**
 * Turns the raw edition and work records into the labelled rows of the Details tab.
 */
import { languageName } from './book.js';
import { D } from './strings.js';

const text = value => (typeof value === 'string' ? value : value?.value || '');
const list = value => (value ? [value].flat().map(text).filter(Boolean) : []);
const isHttp = url => /^https?:\/\//i.test(url || '');
/** With a `field` (a key of D.fillFields), the row is kept when empty, as a place to add the value. */
const row = (label, values, field = null) => ({ label, field, values: values.map(v => (typeof v === 'object' ? v : { text: String(v) })) });
const filled = rows => rows.filter(r => r.values.length || r.field);

/** A recording has no page count. Mirrors is_audio in openlibrary/contribute/tasks.py. */
const isAudio = edition => /audio|mp3|cassette|compact disc|^\s*cd\s*$/i.test(edition.physical_format || '');

/** The edition's own fields that hold an identifier, in display order. */
const IDENTIFIER_FIELDS = ['ocaid', 'isbn_10', 'isbn_13', 'lccn', 'oclc_numbers'];
const CLASSIFICATION_FIELDS = ['dewey_decimal_class', 'lc_classifications'];
const EXPLORER_PREFIX = { dewey_decimal_class: 'ddc', lc_classifications: 'lcc' };

/** Sources that have a site but no record of ours to open. */
const LINK_ONLY = { promise: 'Promise Item', idb: 'ISBNdb', osp: 'ISBNdb', openalex: 'OpenAlex' };

/**
 * Where one source record came from. Mirrors openlibrary/core/source_records.py.
 * @param {string} id - e.g. "marc:marc_loc_2016/BooksAll.2016.part27.utf8:118801649:824"
 * @param {Object<string, string>} names - library names by MARC item
 * @returns {{id: string, name: string, href: string, record: string|null}} `record` is the path of our copy
 */
export function sourceRecord(id, names = {}) {
    let record = id.replace(/^marc:/, '');
    if (!record.includes('/') && record.includes('_meta.mrc:')) record = `ia:${record.split('_')[0]}`;
    const item = record.split('/')[0];
    const [prefix, rest = ''] = [item.split(':')[0], item.slice(item.indexOf(':') + 1)];
    const archive = `https://archive.org/details/${encodeURIComponent(rest)}`;
    const href = {
        ia: archive,
        promise: archive,
        amazon: 'https://www.amazon.com/',
        bwb: 'https://www.betterworldbooks.com/',
        google_books: 'https://books.google.com/',
        idb: 'https://isbndb.com/',
        osp: 'https://isbndb.com/',
        openalex: `https://openalex.org/${encodeURIComponent(rest)}`
    }[prefix];
    const name = { ia: 'Internet Archive', amazon: 'amazon.com', bwb: 'Better World Books', google_books: 'Google Books', ...LINK_ONLY }[prefix];
    return {
        id,
        name: name || names[item] || item,
        href: href || `https://archive.org/details/${encodeURIComponent(item)}`,
        record: prefix in LINK_ONLY ? null : `/show-records/${record}`
    };
}

/** @param {Object<string, {label: string, url?: string}>} config */
function identifierRows(record, fields, config) {
    const values = { ...Object.fromEntries(fields.map(name => [name, record[name]])), ...record.identifiers };
    return filled(
        Object.entries(values).map(([name, value]) =>
            row(
                config[name]?.label || name,
                list(value)
                    .filter(v => !v.includes('openlib-'))
                    .map(v => ({ text: v, href: config[name]?.url?.replace('@@@', v.replaceAll(' ', '')) }))
            )
        )
    );
}

function classificationRows(edition, labels) {
    const values = { ...Object.fromEntries(CLASSIFICATION_FIELDS.map(name => [name, edition[name]])), ...edition.classifications };
    return filled(
        Object.entries(values).map(([name, value]) =>
            row(
                labels[name] || name,
                list(value).map(v => ({
                    text: v,
                    href: EXPLORER_PREFIX[name] && `/explore?${new URLSearchParams({ jumpTo: `${EXPLORER_PREFIX[name]}:${v}` })}`
                }))
            )
        )
    );
}

/**
 * @param {object} edition - the raw /type/edition record
 * @param {object} work - the raw /type/work record
 * @param {object} options
 * @param {object} options.labels - names and links for identifiers, classifications and sources
 * @param {string} options.uiLang
 * @param {boolean} options.readable - whether the scan can be opened; its identifier is hidden otherwise
 */
export function buildDetails(edition, work, { labels = {}, uiLang = 'en', readable = false } = {}) {
    const languages = value => (value || []).map(({ key }) => languageName(key.split('/').pop(), uiLang));
    const publishers = list(edition.publishers).map(name => ({ text: name, href: `/publishers/${encodeURIComponent(name.replaceAll(' ', '_'))}` }));
    const links = [...(edition.links || []), ...(work.links || [])].filter(link => isHttp(link.url));
    return {
        edition: filled([
            row(D.subtitle, list(edition.subtitle)),
            row(D.editionName, list(edition.edition_name)),
            row(D.published, list(edition.publish_date), 'publish_date'),
            row(D.publisher, publishers, 'publishers'),
            row(D.publishedIn, list(edition.publish_places)),
            row(D.language, languages(edition.languages), 'languages'),
            row(D.byStatement, list(edition.by_statement)),
            ...(edition.contributors || []).map(c => row(c.role || D.contributors, list(c.name))),
            row(D.contributors, list(edition.contributions)),
            row(D.series, list(edition.series)),
            row(D.volume, list(edition.volume)),
            row(D.otherTitles, list(edition.other_titles)),
            row(D.copyright, list(edition.copyright_date)),
            row(D.translationOf, list(edition.translation_of)),
            row(D.translatedFrom, languages(edition.translated_from))
        ]),
        physical: filled([
            row(D.format, list(edition.physical_format)),
            row(D.pages, edition.number_of_pages ? [edition.number_of_pages] : [], isAudio(edition) ? null : 'number_of_pages'),
            row(D.pagination, list(edition.pagination)),
            row(D.dimensions, list(edition.physical_dimensions)),
            row(D.weight, list(edition.weight))
        ]),
        notes: text(edition.notes),
        classifications: classificationRows(edition, labels.classifications || {}),
        editionIds: [
            row('Open Library', [edition.key.split('/').pop()]),
            ...identifierRows(readable ? edition : { ...edition, ocaid: null }, IDENTIFIER_FIELDS, labels.edition || {})
        ],
        workIds: [row(D.workId, [work.key.split('/').pop()]), ...identifierRows(work, [], labels.work || {})],
        work: filled([row(D.originalLanguages, languages(work.original_languages))]),
        excerpts: (work.excerpts || [])
            .map(e => ({ text: text(e.excerpt), note: [e.pages && D.page(e.pages), text(e.comment)].filter(Boolean).join(' · ') }))
            .filter(e => e.text),
        links: [
            ...(isHttp(work.wikipedia) ? [{ text: 'Wikipedia', href: work.wikipedia }] : []),
            ...links.map(link => ({ text: link.title || link.url, href: link.url }))
        ],
        sources: [...new Set(edition.source_records || [])].map(id => sourceRecord(id, labels.sources))
    };
}
