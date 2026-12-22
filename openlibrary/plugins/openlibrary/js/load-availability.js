/**
 * Swaps a Borrow button for Special Access, Join Waitlist, or what a checked-out book shows, when every copy is out.
 *
 * The server builds a Borrow button from Solr's ebook_access, which can't tell whether a copy is
 * free, and renders the alternatives right after it in `<template data-ol-load-availability="<ocaid>"
 * data-ol-availability="specialaccess|waitlist|checkedout">`s (LoanStatus.html.jinja). If the lookup
 * fails, the Borrow buttons stay; the borrow flow checks again when one is clicked.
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

/** Templates already looked up, or being looked up. */
const requested = new WeakSet();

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
    for (const template of templates) {
        const state = states.get(template.dataset.olLoadAvailability);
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

/** @param {HTMLTemplateElement} template */
function swapIn(template) {
    let borrowButton = template.previousElementSibling;
    while (borrowButton.matches(SELECTOR)) borrowButton = borrowButton.previousElementSibling;
    const alternatives = [];
    for (let el = borrowButton.nextElementSibling; el?.matches(SELECTOR); el = el.nextElementSibling) alternatives.push(el);
    const hadFocus = borrowButton.contains(document.activeElement);
    const replacement = template.content.cloneNode(true);
    const firstControl = replacement.querySelector('button, a, ol-button');
    borrowButton.replaceWith(replacement);
    alternatives.forEach(el => el.remove());
    if (hadFocus) firstControl?.focus();
}

/** Look up every template on the page not looked up yet. */
function loadNewAvailability() {
    const fresh = [...document.querySelectorAll(SELECTOR)].filter(template => !requested.has(template));
    fresh.forEach(template => requested.add(template));
    loadAvailability(fresh);
}

/**
 * Handle the templates on the page now and any that arrive later, such as lazy carousels and
 * their "load more" cards, so whatever inserts them needs no call of its own.
 *
 * @returns {MutationObserver}
 */
export function initLoadAvailability() {
    loadNewAvailability();
    const observer = new MutationObserver(debounce(loadNewAvailability, BATCH_DELAY));
    observer.observe(document.body, { childList: true, subtree: true });
    return observer;
}
