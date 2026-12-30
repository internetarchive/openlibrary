/**
 * Matomo setup, loaded by shell/head.html.jinja on every page with analytics.
 *
 * A synchronous classic script in the head, not part of the bundle: it creates
 * window._paq before anything else pushes to it. ol.analytics.js drops events
 * when _paq is missing, and account/verify.html pushes from an inline script
 * in the body.
 */

const ACTIVATION_COOKIE = /(?:^|;\s*)ol_activation=1/;
const TAG_MANAGER_CONTAINER = 'https://apollo.archive.org/js/container_7cLc1b4U.js';

/**
 * @param {string} daysRegistered the visit-scoped "Days Since Registration" value, e.g. "visitor" or "d90+"
 * @param {Window} win
 * @param {Document} doc
 */
export function setUpMatomo(daysRegistered, win = window, doc = document) {
    const paq = (win._paq = win._paq || []);
    // Dimension 1 (visit-scoped): the ID must match the Matomo admin config (#12144).
    paq.push(['setCustomDimension', 1, daysRegistered]);
    // Set by /account/verify on a successful email activation; cleared at once so it fires once.
    if (ACTIVATION_COOKIE.test(doc.cookie)) {
        paq.push(['trackEvent', 'Account', 'ActivationSuccess']);
        doc.cookie = 'ol_activation=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
    }

    const mtm = (win._mtm = win._mtm || []);
    mtm.push({ 'mtm.startTime': new Date().getTime(), event: 'mtm.Start' });
    const container = doc.createElement('script');
    container.async = true;
    container.src = TAG_MANAGER_CONTAINER;
    const first = doc.getElementsByTagName('script')[0];
    first.parentNode.insertBefore(container, first);
}

const daysRegistered = document.currentScript?.dataset.daysRegistered;
if (daysRegistered !== undefined) {
    setUpMatomo(daysRegistered);
}
