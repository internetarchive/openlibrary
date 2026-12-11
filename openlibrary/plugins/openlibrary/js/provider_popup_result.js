/**
 * The last page in the borrow popup (templates/borrow/provider_popup_result.html.jinja):
 * tell the page that opened it, then get out of the way.
 *
 * Built as its own classic script rather than loaded through the main bundle,
 * because that page is rendered without the site layout; see lenny._popup_page.
 */

/**
 * @param {HTMLElement} result the #provider-borrow-result element, carrying the page's data attributes
 * @param {Window} win the popup window
 * @param {Screen} scr the screen, for sizing the reader
 */
export function showProviderBorrowResult(result, win = window, scr = screen) {
    const ok = result.dataset.ok === '1';

    let opener = null;
    try {
        opener = win.opener && !win.opener.closed ? win.opener : null;
    } catch {
        opener = null;
    }

    // Before navigating: an unload partway through loses the message, and
    // the message is the only thing that refreshes the book page.
    if (opener) {
        opener.postMessage({ type: result.dataset.messageType, ok }, win.location.origin);
    }

    if (ok) {
        // This window becomes the reader. A navigation, not window.open:
        // the Borrow click's user activation expired during the OAuth round
        // trip, so a popup opened here would be blocked.
        // provider_borrow_popup.js must NOT close this window.
        // `read_url` is Open Library's own mediated reader URL, built from
        // the redirect-URI config -- not the node issuer -- so nothing else
        // vets it. The node never sees the Open Library access token: it
        // only sees the single-use ticket the browser redeems here.
        const read = result.dataset.readUrl;
        if (!/^https?:\/\//i.test(read)) {
            if (opener) win.close();
            return;
        }
        if (opener) {
            try {
                win.resizeTo(Math.min(scr.availWidth, 1200), Math.min(scr.availHeight, 1000));
            } catch {
                // Some browsers refuse to resize a window they did not size.
            }
        }
        // Severed first: otherwise the node keeps a live cross-origin handle
        // to the patron's book-page window. replace(), so Back does not
        // re-send a spent code and state.
        win.opener = null;
        win.location.replace(read);
        return;
    }

    // A failure stays on screen to be read; its link acts on the opener
    // rather than loading a book page into a 520px window.
    if (!opener) return;
    const back = result.querySelector('.js-provider-borrow-return');
    if (back) {
        back.addEventListener('click', event => {
            try {
                opener.location.assign(back.href);
                opener.focus();
            } catch {
                return; // preventDefault not yet called, so the link still navigates
            }
            event.preventDefault();
            win.close();
        });
    }
}

const result = document.getElementById('provider-borrow-result');
if (result) {
    showProviderBorrowResult(result);
}
