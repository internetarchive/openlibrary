/**
 * The home page's top for a signed-in reader: the books they have out on loan
 * or a hold ready to borrow, and the books on their Currently Reading and Want
 * to Read shelves with a copy free now.
 *
 * The reader's own books are slow to look up, so they are fetched here after the
 * page loads, in two halves, and put in the skeleton home/index.html.jinja
 * leaves for it. Signed out, or with nothing to show, the slot is removed.
 *
 * @module home-member
 */
import { trackEvent } from './ol.analytics.js';
import { buildPartialsUrl } from './utils';

/** The section's halves, each fetched on its own so the quicker one doesn't wait for the other. */
const PARTS = ['loans', 'shelves'];

/**
 * @param {HTMLElement} slot - `.home-member-slot`, holding the section's skeleton
 * @returns {Promise<void>}
 */
export async function initHomeMember(slot) {
    const section = slot.querySelector('.home-now');
    if (!document.body.dataset.userKey || !section) {
        slot.remove();
        return;
    }
    const shown = await Promise.all(PARTS.map(part => loadPart(section, part)));
    if (!shown.some(Boolean)) {
        slot.remove();
        return;
    }
    // The cover link is in ol-book-cover's shadow root, out of reach of `data-ol-link-track`.
    section.addEventListener('ol-book-cover-click', e => {
        const track = e.target.closest('[data-cover-track]')?.dataset.coverTrack;
        if (track) trackEvent(...track.split('|'));
    });
    showLoadingOnAction(section);
    section.classList.remove('home-now--skeleton');
    section.querySelector('.home-now__loading')?.remove();
}

/**
 * Spins a book's button once it is pressed: borrowing and opening the reader
 * can take a few seconds to answer.
 *
 * @param {HTMLElement} section - `.home-now`
 */
function showLoadingOnAction(section) {
    section.addEventListener('submit', e => {
        const button = e.submitter?.closest('.home-now__action ol-button');
        if (button && !e.defaultPrevented) button.loading = true;
    });
    section.addEventListener('click', e => {
        const button = e.target.closest('.home-now__action ol-button[href]');
        if (!button || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        button.loading = true;
    });
    // Back/forward restores the page from bfcache with the spinner still showing.
    window.addEventListener('pageshow', () => {
        section.querySelectorAll('.home-now__action ol-button[loading]').forEach(button => (button.loading = false));
    });
}

/**
 * Fetches one half and puts it in place of its skeleton. A half that is empty,
 * or fails, gives up its place: the rest of the home page stands without it.
 *
 * @param {HTMLElement} section - `.home-now`
 * @param {string} part - one of PARTS
 * @returns {Promise<boolean>} whether the half has anything to show
 */
async function loadPart(section, part) {
    const fetched = document.createElement('template');
    try {
        const resp = await fetch(buildPartialsUrl('HomeMember', { part }));
        if (resp.ok) fetched.innerHTML = (await resp.json()).partials || '';
    } catch {
        // Left empty.
    }
    const placeholder = section.querySelector(`.home-now__${part}`);
    const content = fetched.content.querySelector(`.home-now__${part}`);
    if (!content) {
        placeholder.remove();
        section.classList.add(`home-now--no-${part}`);
        return false;
    }
    placeholder.replaceWith(content);
    // Seen, for the share of readers who go on to click.
    trackEvent('HomeMember', 'View', part);
    return true;
}
