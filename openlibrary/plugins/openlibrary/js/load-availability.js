/**
 * Swaps a Borrow button for Join Waitlist when every copy is out.
 *
 * The server builds a Borrow button from Solr's ebook_access, which can't tell whether a copy is
 * free, and renders the Join Waitlist version in a `<template data-ol-load-availability="<ocaid>">`
 * right after it (LoanStatus.html.jinja). If the lookup fails, the Borrow buttons stay; the borrow
 * flow checks again when one is clicked.
 *
 * @param {NodeListOf<HTMLTemplateElement>} templates
 */
export async function loadAvailability(templates) {
    const ocaids = [...new Set([...templates].map(template => template.dataset.olLoadAvailability))];
    const params = new URLSearchParams({
        q: `ia:(${ocaids.map(ocaid => `"${ocaid}"`).join(' OR ')})`,
        fields: 'availability',
        limit: String(ocaids.length)
    });

    let docs;
    try {
        const response = await fetch(`/search/editions.json?${params}`);
        if (!response.ok) return;
        ({ docs } = await response.json());
    } catch {
        return;
    }

    const allCopiesOut = new Set(
        docs
            .map(doc => doc.availability)
            .filter(a => a?.is_lendable && !a.available_to_borrow && !a.available_to_browse)
            .map(a => a.identifier)
    );
    for (const template of templates) {
        if (allCopiesOut.has(template.dataset.olLoadAvailability)) showWaitlist(template);
    }
}

/** @param {HTMLTemplateElement} template */
function showWaitlist(template) {
    const borrowButton = template.previousElementSibling;
    const hadFocus = borrowButton.contains(document.activeElement);
    const waitlist = template.content.cloneNode(true);
    const firstControl = waitlist.querySelector('button, a');
    borrowButton.replaceWith(waitlist);
    template.remove();
    if (hadFocus) firstControl?.focus();
}
