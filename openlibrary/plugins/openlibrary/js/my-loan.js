/**
 * Shows a signed-in reader their own loan or place in line on the book page.
 *
 * The server renders the button every reader sees, so the page never waits on archive.org for the
 * reader's loans. Before it go `<template data-ol-my-loan="<ocaid>" data-ol-my-loan-state="borrowed|waiting">`s
 * and after it a `<template data-ol-my-loan-end>` (LoanStatus.html.jinja). If the reader has the book out
 * or is in line for it, everything between them is replaced. If the lookup fails, the button stays; the
 * borrow flow checks the reader's loans again when it is clicked.
 *
 * @module my-loan
 */
import { _, fmt } from './i18n.js';
import { initReturnForms } from './return-form';

/**
 * @param {HTMLTemplateElement} borrowedTemplate the first of the group
 * @param {DocumentFragment} replacement what the reader sees instead
 */
function swapIn(borrowedTemplate, replacement) {
    const replaced = [];
    for (let node = borrowedTemplate; node; node = node.nextSibling) {
        replaced.push(node);
        if (node.matches?.('template[data-ol-my-loan-end]')) break;
    }
    const hadFocus = replaced.some(node => node.contains(document.activeElement));
    const firstControl = replacement.querySelector('button, a, ol-button');
    borrowedTemplate.before(replacement);
    replaced.forEach(node => node.remove());
    if (hadFocus) firstControl?.focus();
}

/**
 * @param {DocumentFragment} fragment the borrowed call to action
 * @param {string | null} [expiry] when the loan ends, in UTC, as archive.org writes it ("2026-12-24 04:27:39")
 */
function addExpiry(fragment, expiry) {
    // An unfulfilled loan has no expiry yet.
    if (!expiry) return;
    const when = new Date(`${expiry.replace(' ', 'T')}Z`);
    const line = document.createElement('div');
    line.className = 'local-date-time';
    const time = document.createElement('time');
    time.dateTime = when.toISOString();
    time.title = time.dateTime;
    time.textContent = when.toLocaleString(document.documentElement.lang || undefined, { dateStyle: 'medium', timeStyle: 'short' });
    line.append(`${_('Expires')} `, time);
    fragment.querySelector('form.return-form').append(line);
}

/**
 * @param {DocumentFragment} fragment the waitlist call to action
 * @param {{position: number, wl_size: number}} place
 */
function setPlaceInLine(fragment, place) {
    // Translations are ours and the numbers are numbers, so the strings' <strong> is safe to parse.
    fragment.querySelector('.waitinglist-message').innerHTML =
        place.position === 1
            ? _('You are <strong>next</strong> on the waiting list')
            : fmt(_('You are <strong>#%(spot)d</strong> of %(wlsize)d on the waiting list.'), {
                  spot: Number(place.position),
                  wlsize: Number(place.wl_size)
              });
}

/**
 * The templates are only on the page's own edition, so this is for a reader who can read or borrow this page's book:
 * the server may have rendered the page for a book with no copy free, with the "unavailable" banner and lending state
 * for that (EditionNavBar.html).
 *
 * @param {'borrowed' | 'borrowable'} lendingState
 */
function showPageAsAvailable(lendingState) {
    document.querySelectorAll('.nav-bar-banner').forEach(banner => banner.remove());
    document.getElementById('contentBody')?.setAttribute('data-lending-state', lendingState);
}

/**
 * Look up the reader's loans and places in line, and show them in place of the buttons for those books.
 *
 * @returns {Promise<void>}
 */
export async function initMyLoan() {
    const data = await fetch('/account/loans.json')
        .then(response => (response.ok ? response.json() : null))
        .catch(() => null);
    if (!data) return;
    const loans = new Map(data.loans.map(loan => [loan.ocaid, loan]));
    const waiting = new Map(data.waiting.map(place => [place.identifier, place]));
    for (const borrowedTemplate of document.querySelectorAll('template[data-ol-my-loan-state="borrowed"]')) {
        const ocaid = borrowedTemplate.dataset.olMyLoan;
        if (loans.has(ocaid)) {
            const fragment = borrowedTemplate.content.cloneNode(true);
            addExpiry(fragment, loans.get(ocaid).expiry);
            initReturnForms(fragment.querySelectorAll('form.return-form'));
            swapIn(borrowedTemplate, fragment);
            showPageAsAvailable('borrowed');
        } else if (waiting.has(ocaid)) {
            const fragment = borrowedTemplate.nextElementSibling.content.cloneNode(true);
            const place = waiting.get(ocaid);
            setPlaceInLine(fragment, place);
            const isTheirTurn = place.status === 'available';
            if (!isTheirTurn) fragment.querySelector('.cta-btn--borrow').closest('.cta-button-group').remove();
            swapIn(borrowedTemplate, fragment);
            if (isTheirTurn) showPageAsAvailable('borrowable');
        }
    }
}
