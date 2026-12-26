/* eslint no-console: 0 */
import { approveRequest, declineRequest, createRequest, REQUEST_TYPES } from '../../plugins/openlibrary/js/merge-request-table/MergeRequestService';
import CONFIGS from '../configs.js';
import { _, fmt } from '../../plugins/openlibrary/js/i18n.js';

const collator = new Intl.Collator('en-US', { numeric: true });
export const DEFAULT_EDITION_LIMIT = 200;

const FIELD_LABELS = {
    covers: _('covers'),
    key: _('key'),
    title: _('title'),
    subtitle: _('subtitle'),
    authors: _('authors'),
    author: _('author'),
    role: _('role'),
    error: _('error'),
    created: _('created'),
    last_modified: _('last modified'),
    revision: _('revision'),
    type: _('type'),
    location: _('location'),
    editions: _('editions'),
    references: _('references'),
    first_publish_date: _('first publish date'),
    dewey_number: _('dewey number'),
    lc_classifications: _('lc classifications'),
    subjects: _('subjects'),
    subject_people: _('subject people'),
    subject_places: _('subject places'),
    subject_times: _('subject times'),
    description: _('description'),
    excerpts: _('excerpts'),
    first_sentence: _('first sentence'),
    links: _('links'),
    series: _('series'),
    literary_forms: _('literary forms'),
    genres: _('genres'),
    subgenres: _('subgenres')
};

/**
 * Table header for a record field, or for several joined with `|`.
 * @param {string} field a record's own field name, such as `last_modified`
 * @returns {string}
 */
export function fieldLabel(field) {
    return field
        .split('|')
        .map(name => FIELD_LABELS[name] ?? name.replaceAll('_', ' '))
        .join(', ');
}

/**
 * Whether the work has more editions than a merge can move.
 * get_editions asks for one extra edition, so this only looks at the entries it got back:
 * `size` is a cached count that can be stale in either direction.
 * @param {{ entries: unknown[] }} editionList
 * @returns {boolean}
 */
export function isEditionListTruncated(editionList) {
    return editionList.entries.length > DEFAULT_EDITION_LIMIT;
}

/**
 * Deep copy of a JSON record. Unlike structuredClone, this also accepts Vue reactive proxies.
 * @template T
 * @param {T} value
 * @returns {T}
 */
export function cloneJSON(value) {
    return JSON.parse(JSON.stringify(value));
}

/**
 * Deep equality for JSON values; object key order is ignored.
 * @param {unknown} a
 * @param {unknown} b
 * @returns {boolean}
 */
export function isEqualJSON(a, b) {
    if (a === b) return true;
    if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false;
    if (Array.isArray(a) !== Array.isArray(b)) return false;
    const aKeys = Object.keys(a);
    return aKeys.length === Object.keys(b).length && aKeys.every(key => Object.prototype.hasOwnProperty.call(b, key) && isEqualJSON(a[key], b[key]));
}

/**
 * @template T
 * @param {T[]} items
 * @returns {T[]} items with deep-equal duplicates removed, keeping the first occurrence
 */
function uniqJSON(items) {
    return items.filter((item, i) => items.findIndex(other => isEqualJSON(item, other)) === i);
}

/**
 * @param {string | URL | Request} input
 * @param {RequestInit?} init
 * @returns {Promise<Response>}
 */
export async function fetchWithRetry(input, init = {}, maxRetries = 5, initialDelay = 2000) {
    let lastError = null;
    for (let attempt = 0; attempt < maxRetries; attempt++) {
        try {
            const response = await fetch(input, init);
            if (response.status !== 429) {
                return response;
            }
        } catch (error) {
            // This block catches network errors (e.g., DNS, connection refused) and the server errors we threw above.
            // 429s come here if there is a cors issue (like on localhost)
            lastError = error;
        }

        const backoff = Math.pow(2, attempt) * initialDelay;
        const jitter = Math.random() * 2000;
        const delay = backoff + jitter;
        await new Promise(resolve => setTimeout(resolve, delay));
    }

    if (lastError) {
        throw lastError;
    } else {
        throw new Error('Max retries exceeded for request');
    }
}

/**
 *
 * @param {string} field field from a work object
 * @param {*} value
 * @return {string}
 */
function hash_subel(field, value) {
    switch (field) {
        case 'authors': {
            // Handle the two possible formats for authors in works and editions
            const authorKey = value.author ? value.author.key : value.key;
            return (value.type.key || value.type) + authorKey;
        }
        case 'covers':
        case 'subjects':
        case 'subject_people':
        case 'subject_places':
        case 'subject_times':
        case 'excerpts':
        default:
            return JSON.stringify(value);
    }
}

/**
 *
 * @param {Object} master
 * @param {Object} dupes
 */
export function merge(master, dupes) {
    const result = cloneJSON(master);
    result.latest_revision++;
    result.revision = result.latest_revision;
    result.last_modified.value = new Date().toISOString().slice(0, -1);
    /** @type {{[field: string]: String}} field -> key where it came from */
    const sources = {};
    const subsources = {}; // for array elements

    for (const field in result) {
        sources[field] = [master.key];
        if (Array.isArray(result[field])) {
            for (const el of result[field]) {
                subsources[field] = {
                    [hash_subel(field, el)]: [master.key]
                };
            }
        }
    }

    for (const dupe of dupes) {
        for (const field in dupe) {
            if (!(field in result) && field !== 'subtitle') {
                result[field] = dupe[field];
                sources[field] = [dupe.key];
            } else if (Array.isArray(result[field])) {
                result[field] = result[field].concat(dupe[field]);
                sources[field].push(dupe.key);
            }
        }
    }

    // dedup
    for (const key in result) {
        if (!Array.isArray(result[key])) continue;
        switch (key) {
            case 'authors': {
                const authors = cloneJSON(result.authors);
                authors.filter(a => typeof a.type === 'string').forEach(a => (a.type = { key: a.type }));
                result.authors = uniqJSON(authors);
                break;
            }
            case 'covers':
            case 'subjects':
            case 'subject_people':
            case 'subject_places':
            case 'subject_times':
            case 'excerpts':
            default:
                result[key] = uniqJSON(result[key]);
                break;
        }
    }

    return [result, sources];
}

export async function do_merge(merged_record, dupes, editions, mrid) {
    editions.forEach(ed => (ed.works = [{ key: merged_record.key }]));
    const edits = [merged_record, ...dupes.map(dupe => make_redirect(merged_record.key, dupe)), ...editions];

    let comment = 'Merge works';
    if (mrid) {
        comment += ` (MRID: ${mrid})`;
    }

    return await save_many(edits, comment, 'merge-works', {
        master: merged_record.key,
        duplicates: dupes.map(dupe => dupe.key),
        mrid: mrid
    });
}

export function make_redirect(master_key, dupe) {
    return {
        location: master_key,
        key: dupe.key,
        type: { key: '/type/redirect' }
    };
}

export function get_editions(work_key) {
    const endpoint = `${work_key}/editions.json`;
    let base = '';
    if (CONFIGS.OL_BASE_BOOKS) {
        base = CONFIGS.OL_BASE_BOOKS;
    } else {
        // FIXME Fetch from prod openlibrary.org, otherwise it's outdated
        base = location.host.endsWith('.openlibrary.org') ? 'https://openlibrary.org' : '';
    }
    return fetchWithRetry(`${base}${endpoint}?${new URLSearchParams({ limit: DEFAULT_EDITION_LIMIT + 1 })}`).then(r => {
        if (r.ok) return r.json();
        if (confirm(fmt(_('Network error; failed to load editions for %(key)s. Click OK to reload.'), { key: work_key }))) location.reload();
    });
}

export function get_lists(key, limit = 10) {
    return fetchWithRetry(`${CONFIGS.OL_BASE_BOOKS}${key}/lists.json?${new URLSearchParams({ limit })}`).then(r => {
        if (r.ok) return r.json();
        return { error: true };
    });
}

export function get_bookshelves(key) {
    return fetchWithRetry(`${CONFIGS.OL_BASE_BOOKS}${key}/bookshelves.json`).then(r => {
        if (r.ok) return r.json();
        return { error: true };
    });
}

export function get_ratings(key) {
    return fetchWithRetry(`${CONFIGS.OL_BASE_BOOKS}${key}/ratings.json`).then(r => {
        if (r.ok) return r.json();
        return { error: true };
    });
}

/**
 * Composes and POSTs a merge request update.
 *
 * @param {Number} mrid The unique ID of the merge request.
 * @param {'approve' | 'decline'} action What is to be done with this request.
 * @param {string} comment Optional comment from the reviewer.
 *
 * @returns {Promise<Response>} A response to the request
 */
export function update_merge_request(mrid, action, comment) {
    if (action === 'approve') {
        return approveRequest(mrid, comment);
    } else if (action === 'decline') {
        return declineRequest(mrid, comment);
    }
}

/**
 * Composes and POSTs a new merge request.
 *
 * @param {Array<string>} workIds Un-normalized work OLIDs
 * @param {string} primaryRecord The record in which to merge other records
 * @param {'create-merged'|'create-pending'} action Determines the status code of the new request
 * @param {string} comment Optional comment from request submitter
 *
 * @returns {Promise<Response>}
 */
export function createMergeRequest(workIds, primaryRecord, action = 'create-merged', comment = null) {
    const normalizedIds = prepareIds(workIds).join(',');
    return createRequest(normalizedIds, action, REQUEST_TYPES['WORK_MERGE'], comment, primaryRecord);
}

/**
 * Normalizes and sorts an array of OLIDs.
 *
 * OLIDs will be naturally ordered in the returned array.
 *
 * @param {Array<string>} workIds Un-normalized work OLIDs
 * @returns {Array<string>} Noralized and sorted array of OLIDs
 */
function prepareIds(workIds) {
    return Array.from(workIds, id => {
        const splitArr = id.split('/');
        return splitArr[splitArr.length - 1];
    }).sort(collator.compare);
}

/**
 *
 * @param {Array<Object>} items
 * @param {String} comment
 * @param {String} action
 * @param {Object} data
 */
function save_many(items, comment, action, data) {
    const headers = {
        Opt: '"http://openlibrary.org/dev/docs/api"; ns=42',
        '42-comment': comment,
        '42-action': action,
        '42-data': JSON.stringify(data)
    };

    return fetchWithRetry(`${CONFIGS.OL_BASE_SAVES}/api/save_many`, {
        method: 'POST',
        headers,
        body: JSON.stringify(items)
    });
}

/**
 * Fetches name associated with the author key
 * @param {Object[]} works
 * @returns {Promise<Record<string,object>} A response to the request
 */
export async function get_author_names(works) {
    const authorIds = [...new Set(works)].flatMap(record => (record.authors || []).map(authorEntry => authorEntry.author?.key ?? authorEntry.key));

    if (!authorIds.length) return {};

    const queryParams = new URLSearchParams({
        q: `key:(${authorIds.join(' OR ')})`,
        mode: 'everything',
        fields: 'key,name'
    });

    const response = await fetchWithRetry(`${CONFIGS.OL_BASE_SEARCH}/search/authors.json?${queryParams}`);

    if (!response.ok) {
        throw new Error('Failed to fetch author data');
    }

    const results = await response.json();

    const authorDirectory = {};

    for (const doc of results.docs) {
        authorDirectory[doc.key] = doc.name;
    }

    return authorDirectory;
}
