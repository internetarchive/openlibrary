/**
 * Thin fetch wrappers for the book components. Every function resolves to
 * parsed JSON and rejects with an Error carrying `.status`, so callers can
 * branch on 401 (send to login) vs anything else (toast).
 */

import { trackEvent } from '../../../plugins/openlibrary/js/ol.analytics.js';
import { queueAction, buildPartialsUrl } from '../../../plugins/openlibrary/js/utils.js';
import { olLogin } from '../login-dialog.js';

export const SHELF = Object.freeze({
    WANT_TO_READ: 1,
    CURRENTLY_READING: 2,
    ALREADY_READ: 3,
    STOPPED_READING: 4
});

/** Shelf id → key into the components' label objects. */
export const SHELF_LABEL = Object.freeze({
    [SHELF.WANT_TO_READ]: 'wantToRead',
    [SHELF.CURRENTLY_READING]: 'currentlyReading',
    [SHELF.ALREADY_READ]: 'alreadyRead',
    [SHELF.STOPPED_READING]: 'stoppedReading'
});

/** Shelf id → ol-icon name: the glyph a shelf is drawn with wherever it appears. */
export const SHELF_ICON = Object.freeze({
    [SHELF.WANT_TO_READ]: 'bookmark',
    [SHELF.CURRENTLY_READING]: 'book-open',
    [SHELF.ALREADY_READ]: 'circle-check',
    [SHELF.STOPPED_READING]: 'circle-pause'
});

/** Solid counterparts of SHELF_ICON, for a glyph that floats over cover art. */
export const SHELF_ICON_FILLED = Object.freeze({
    [SHELF.WANT_TO_READ]: 'bookmark-filled',
    [SHELF.CURRENTLY_READING]: 'book-open-filled',
    [SHELF.ALREADY_READ]: 'circle-check-filled',
    [SHELF.STOPPED_READING]: 'circle-pause-filled'
});

/**
 * Matomo action names, kept identical to the legacy dropper's
 * `data-ol-link-track`. Indexed by shelf id; `null` (no shelf) is the removal.
 */
export const SHELF_EVENT = Object.freeze({
    [SHELF.WANT_TO_READ]: 'WantToRead',
    [SHELF.CURRENTLY_READING]: 'CurrentlyReading',
    [SHELF.ALREADY_READ]: 'AlreadyRead',
    [SHELF.STOPPED_READING]: 'StoppedReading',
    null: 'RemoveFromShelf'
});

/**
 * Count a failed request as `ShelfActions|Error`, labelled with the operation
 * and the HTTP status ("shelf:500"). Without it a broken endpoint reads as
 * readers who stopped saving books.
 */
export function trackError(operation, error) {
    trackEvent('ShelfActions', 'Error', `${operation}:${error?.status ?? 'no-response'}`);
}

/** Work key "/works/OL1W" → "OL1W". */
export function olid(key) {
    return key.split('/').pop();
}

/** The shared half: fetch and reject non-2xx with a `.status`-carrying Error. */
async function send(url, init) {
    const response = await fetch(url, { credentials: 'same-origin', ...init });
    if (!response.ok) {
        const error = new Error(`${init?.method || 'GET'} ${url} → ${response.status}`);
        error.status = response.status;
        throw error;
    }
    return response;
}

async function request(url, init) {
    const response = await send(url, init);
    const data = await response.json();
    // `bookshelves.json` answers a rejected write with 200 and an `error` key,
    // so checking the status alone would let a failed write look like a save.
    if (data && data.error) {
        const error = new Error(`${init?.method || 'GET'} ${url} → ${data.error}`);
        error.status = response.status;
        error.body = data;
        throw error;
    }
    return data;
}

function form(data) {
    const body = new URLSearchParams();
    for (const [k, v] of Object.entries(data)) {
        if (v !== undefined && v !== null) body.set(k, String(v));
    }
    return { method: 'POST', body, headers: { 'Content-Type': 'application/x-www-form-urlencoded' } };
}

function json(data) {
    return { method: 'POST', body: JSON.stringify(data), headers: { 'Content-Type': 'application/json' } };
}

/**
 * POST /works/OL..W/bookshelves.json. Posting the shelf the work is already
 * on removes it; `-1` removes unconditionally.
 */
export function setShelf(workKey, shelfId, { editionKey } = {}) {
    return request(`/works/${olid(workKey)}/bookshelves.json`, form({ bookshelf_id: shelfId, edition_id: editionKey }));
}

/** POST /works/OL..W/ratings.json. `null` clears the rating. */
export function setRating(workKey, rating, { editionKey } = {}) {
    return request(`/works/${olid(workKey)}/ratings.json`, form({ rating, edition_id: editionKey }));
}

/** BookshelfEvent.FINISH — the only event type this client records. */
const FINISH_EVENT = 3;

/**
 * POST /works/OL..W/check-ins — when the reader finished the book.
 * `month` and `day` are optional: a year alone, or a year and month, are both
 * valid check-ins, which is what lets the UI offer "in 2026".
 *
 * `eventId` edits that check-in in place. Without it the server records another
 * one, which would count as a second book finished — so pass it whenever the
 * reader is changing a date they already gave.
 */
export function setCheckIn(workKey, { year, month = null, day = null, editionKey, eventId = null } = {}) {
    return request(
        `/works/${olid(workKey)}/check-ins`,
        json({
            event_type: FINISH_EVENT,
            year,
            month,
            day,
            edition_key: editionKey || null,
            event_id: eventId || null
        })
    );
}

/**
 * DELETE /check-ins/:id — drops a recorded date, leaving the book on its shelf.
 * Answers 200 with an empty body, so it goes through `send` rather than
 * `request`. The reader's own events only; the server 403s on anyone else's.
 */
export async function deleteCheckIn(eventId) {
    await send(`/check-ins/${eventId}`, { method: 'DELETE' });
}

/**
 * The user's lists with membership: `{ [listKey]: { listName, members: [seedKey…] } }`.
 * Reuses the dropper partial so the list-modelling stays in one place.
 */
export async function fetchUserLists() {
    const data = await request(String(buildPartialsUrl('MyBooksDropperLists')));
    return data.listData || {};
}

/**
 * The work's edition keys, as `/books/OL…M`. A list records whichever copy the
 * reader was looking at, so a list holding any edition of this work already
 * holds the book — without these, such a list reads as empty and ticking it
 * files the book twice. Asked per book on open, so carousels pay nothing.
 */
export async function fetchWorkEditions(workKey) {
    const workOlid = workKey.split('/').pop();
    const url = buildPartialsUrl('WorkEditions');
    url.searchParams.set('work_id', workOlid);
    const data = await request(String(url));
    return (data.editions || []).map(key => `/books/${key}`);
}

export function addToList(listKey, seedKey) {
    return request(`${listKey}/seeds.json`, json({ add: [{ key: seedKey }] }));
}

/** Takes one or more keys out of the list in a single request. */
export function removeFromList(listKey, seedKeys) {
    return request(`${listKey}/seeds.json`, json({ remove: seedKeys.map(key => ({ key })) }));
}

/** Resolves to `{ key, ... }` of the new list. */
export function createList(userKey, name, seedKey) {
    return request(`${userKey}/lists.json`, json({ name, description: '', seeds: seedKey ? [{ key: seedKey }] : [] }));
}

/** Where a logged-out visitor lands back after signing in. */
function resumeTarget(resumeUrl) {
    return resumeUrl || window.location.pathname + window.location.search;
}

/**
 * Queue the action (js/utils.js `queueAction`, so the page the visitor lands
 * on after signing in can pick it back up), then send them to log in.
 */
export function redirectToLogin({ action, title, type = 'book', resumeUrl } = {}) {
    const target = resumeTarget(resumeUrl);
    if (action && title) queueAction(action, title, target, type);
    window.location.href = `/account/login?redirect=${encodeURIComponent(target)}`;
}

/**
 * Ask a signed-out visitor to log in without leaving the page: the login
 * dialog, with `message` saying why. The intent is queued first, as for the
 * redirect, so a visitor who goes on to sign up still finds it waiting on My
 * Books. Without the dialog (the components bundle did not load) it falls back
 * to the login page.
 * @returns {Promise<boolean>} true once the visitor is logged in.
 */
export async function requestLogin({ action, title, type = 'book', resumeUrl, message, heading } = {}) {
    if (!customElements.get('ol-login-dialog')) {
        redirectToLogin({ action, title, type, resumeUrl });
        return false;
    }
    const target = resumeTarget(resumeUrl);
    if (action && title) queueAction(action, title, target, type);
    return Boolean(await olLogin({ message, heading, redirect: target }));
}
