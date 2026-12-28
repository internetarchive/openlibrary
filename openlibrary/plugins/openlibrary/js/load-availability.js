/**
 * Swaps a Borrow button for Special Access, Join Waitlist, or what a checked-out book shows, when every copy is out.
 *
 * The server builds a Borrow button from Solr's ebook_access, which can't tell whether a copy is
 * free, and renders the alternatives right after it in `<template data-ol-load-availability="<ocaid>"
 * data-ol-availability="specialaccess|waitlist|checkedout">`s (LoanStatus.html.jinja). If the lookup
 * fails, the Borrow buttons stay; the borrow flow checks again when one is clicked.
 *
 * On a template with `data-ol-work="<OLID>"`, another free scan of that work is offered before any alternative.
 *
 * @module load-availability
 */
import { debounce } from './nonjquery_utils.js';

/** The most docs /search/editions.json returns with availability. */
const MAX_DOCS = 100;
/** Most ocaids in one request: half of MAX_DOCS, so a scan shared by two editions can't crowd another out. */
export const BATCH_SIZE = MAX_DOCS / 2;
/** How long insertions are pooled before a pass, so carousels that load together share a request. */
export const BATCH_DELAY = 100;

const SELECTOR = 'template[data-ol-load-availability]';

/** Each template's lookup, finished or not. */
const lookups = new WeakMap();

/**
 * Look up these templates' books and swap in the matching template for the ones with every copy out.
 *
 * @param {Iterable<HTMLTemplateElement>} templates
 * @returns {Promise<void>}
 */
export async function loadAvailability(templates) {
    templates = [...templates];
    const ocaids = [...new Set(templates.map(template => template.dataset.olLoadAvailability))];
    const chunks = [];
    for (let i = 0; i < ocaids.length; i += BATCH_SIZE) chunks.push(ocaids.slice(i, i + BATCH_SIZE));
    const states = new Map((await Promise.all(chunks.map(fetchAllCopiesOut))).flat());
    // Special Access opens this scan whether or not a copy is free, so those cards need no other.
    const works = templates
        .filter(template => states.has(template.dataset.olLoadAvailability) && template.dataset.olAvailability !== 'specialaccess')
        .map(template => template.dataset.olWork);
    const availableScans = await fetchAvailableScans([...new Set(works.filter(Boolean))]);
    for (const template of templates) {
        // my-loan.js may have replaced the button already, with the reader's own loan or place in line.
        if (!template.parentNode) continue;
        const state = states.get(template.dataset.olLoadAvailability);
        const availableScan = state && availableScans.get(template.dataset.olWork);
        if (availableScan) {
            offerScan(template, availableScan);
            continue;
        }
        // A print-disabled patron's card has only the specialaccess template, which fits either state.
        if (state && [state, 'specialaccess'].includes(template.dataset.olAvailability)) swapIn(template);
    }
}

/**
 * @param {string[]} ocaids
 * @returns {Promise<[string, 'waitlist' | 'checkedout'][]>} the lendable books with no copy free to borrow or browse,
 *     and whether their waitlist is open
 */
async function fetchAllCopiesOut(ocaids) {
    const params = new URLSearchParams({
        q: `ia:(${ocaids.map(ocaid => `"${ocaid}"`).join(' OR ')})`,
        fields: 'availability',
        limit: String(MAX_DOCS)
    });
    try {
        const response = await fetch(`/search/editions.json?${params}`);
        if (!response.ok) return [];
        const { docs } = await response.json();
        return docs
            .map(doc => doc.availability)
            .filter(a => a?.is_lendable && !a.available_to_borrow && !a.available_to_browse)
            .map(a => [a.identifier, a.available_to_waitlist ? 'waitlist' : 'checkedout']);
    } catch {
        return [];
    }
}

/**
 * @param {string[]} works OLIDs
 * @returns {Promise<Map<string, string>>} a scan with a copy free to borrow or browse, for the works archive.org finds one for
 */
async function fetchAvailableScans(works) {
    if (!works.length) return new Map();
    try {
        const response = await fetch(`/availability/v2?${new URLSearchParams({ type: 'openlibrary_work', ids: works.join(',') })}`);
        if (!response.ok) return new Map();
        const free = Object.entries(await response.json()).filter(([, a]) => a.identifier && a.is_lendable && (a.available_to_borrow || a.available_to_browse));
        return new Map(free.map(([work, a]) => [work, a.identifier]));
    } catch {
        return new Map();
    }
}

/**
 * @param {HTMLTemplateElement} template
 * @returns {{borrowButton: Element, alternatives: Element[]}} the button before the template, and every template for it
 */
function findButton(template) {
    let borrowButton = template.previousElementSibling;
    while (borrowButton.matches(SELECTOR)) borrowButton = borrowButton.previousElementSibling;
    const alternatives = [];
    for (let el = borrowButton.nextElementSibling; el?.matches(SELECTOR); el = el.nextElementSibling) alternatives.push(el);
    return { borrowButton, alternatives };
}

/**
 * Point the Borrow button, and the Listen link in its menu, at another scan.
 *
 * @param {HTMLTemplateElement} template
 * @param {string} ocaid
 */
function offerScan(template, ocaid) {
    const { borrowButton, alternatives } = findButton(template);
    for (const link of borrowButton.querySelectorAll('a[href^="/borrow/ia/"]')) {
        link.setAttribute('href', link.getAttribute('href').replace(/^\/borrow\/ia\/[^?]+/, `/borrow/ia/${ocaid}`));
    }
    alternatives.forEach(el => el.remove());
}

/** @param {HTMLTemplateElement} template */
function swapIn(template) {
    const { borrowButton, alternatives } = findButton(template);
    const hadFocus = borrowButton.contains(document.activeElement);
    // The editions table sorts by this: a borrowable row ("cccc") with every copy out sorts as checked out.
    const cell = template.dataset.olAvailability !== 'specialaccess' && template.closest('td[data-sort="cccc"]');
    if (cell) cell.dataset.sort = 'dddd';
    const replacement = template.content.cloneNode(true);
    const firstControl = replacement.querySelector('button, a, ol-button');
    borrowButton.replaceWith(replacement);
    alternatives.forEach(el => el.remove());
    if (hadFocus) firstControl?.focus();
}

/**
 * Look up the templates under `root` that haven't been.
 *
 * @param {ParentNode} [root]
 * @returns {Promise<unknown>} settles once every template under `root` has been looked up
 */
export function loadNewAvailability(root = document) {
    const templates = [...root.querySelectorAll(SELECTOR)];
    const fresh = templates.filter(template => !lookups.has(template));
    if (fresh.length) {
        const lookup = loadAvailability(fresh);
        fresh.forEach(template => lookups.set(template, lookup));
    }
    return Promise.all(templates.map(template => lookups.get(template)));
}

/**
 * Handle the templates on the page now and any that arrive later, such as lazy carousels and
 * their "load more" cards, so whatever inserts them needs no call of its own.
 *
 * @returns {MutationObserver}
 */
export function initLoadAvailability() {
    loadNewAvailability();
    const observer = new MutationObserver(debounce(() => loadNewAvailability(), BATCH_DELAY));
    observer.observe(document.body, { childList: true, subtree: true });
    return observer;
}
