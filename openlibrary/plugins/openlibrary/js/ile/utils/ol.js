import { uniqBy } from '../../nonjquery_utils.js';

/** @typedef {String} OLID @example OL123W */
/** @typedef {OLID} WorkOLID */
/** @typedef {OLID} EditionOLID */
/** @typedef {OLID} AuthorOLID */

/** @typedef {{total: Number, failed: Number}} MoveResult */

const EDITION_OLID_REGEX = /^OL\d+M$/;

/**
 * Check whether an OLID identifies an edition (`OL…M`).
 * @param {unknown} olid
 * @returns {boolean}
 */
export function isEditionOlid(olid) {
    return typeof olid === 'string' && EDITION_OLID_REGEX.test(olid);
}

/**
 * Move the given editions from one work to another.
 * @param {EditionOLID[]} edition_ids
 * @param {WorkOLID} old_work
 * @param {WorkOLID} new_work
 * @returns {Promise<MoveResult>}
 */
export async function move_to_work(edition_ids, old_work, new_work) {
    let failed = 0;
    for (const olid of edition_ids) {
        if (!isEditionOlid(olid)) {
            failed += 1;
            // eslint-disable-next-line no-console
            console.warn(`skipping non-edition ${olid}`);
            continue;
        }
        const url = `/books/${olid}.json`;
        const record = await fetch(url).then(r => r.json());
        if (!record || (record.type?.key && record.type.key !== '/type/edition')) {
            failed += 1;
            // eslint-disable-next-line no-console
            console.warn(`skipping non-edition ${olid}`);
            continue;
        }

        record.works = [{ key: `/works/${new_work}` }];
        record._comment = 'move to correct work';
        const r = await fetch(url, { method: 'PUT', body: JSON.stringify(record) });
        if (r.ok) {
            // eslint-disable-next-line no-console
            console.log(`moved ${olid}; ${r.status}`);
        } else {
            failed += 1;
            // eslint-disable-next-line no-console
            console.warn(`failed to move ${olid}; ${r.status}`);
        }
    }
    return { total: edition_ids.length, failed };
}

/**
 * Move the given works from one author to another.
 * @param {WorkOLID[]} edition_ids
 * @param {AuthorOLID} old_author
 * @param {AuthorOLID} new_author
 * @returns {Promise<MoveResult>}
 */
export async function move_to_author(work_ids, old_author, new_author) {
    let failed = 0;
    for (const olid of work_ids) {
        const url = `/works/${olid}.json`;
        const record = await fetch(url).then(r => r.json());
        if (record.authors.some(a => a.author.key.includes(old_author))) {
            record.authors = uniqBy(
                record.authors.map(a => {
                    if (!a.author.key.includes(old_author)) return a;

                    const copy = JSON.parse(JSON.stringify(a));
                    copy.author.key = `/authors/${new_author}`;
                    return copy;
                }),
                a => a.author.key
            );
            record._comment = 'move to correct author';
            const r = await fetch(url, { method: 'PUT', body: JSON.stringify(record) });
            if (r.ok) {
                // eslint-disable-next-line no-console
                console.log(`moved ${olid}; ${r.status}`);
            } else {
                failed += 1;
                // eslint-disable-next-line no-console
                console.warn(`failed to move ${olid}; ${r.status}`);
            }
        } else {
            // eslint-disable-next-line no-console
            console.warn(`${old_author} not in ${url}!`);
        }
    }
    return { total: work_ids.length, failed };
}
