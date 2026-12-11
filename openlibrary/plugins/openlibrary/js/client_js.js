/**
 * Loaded by shell/head.html.jinja on every page, bots included, as a
 * synchronous classic script: the client-js class has to be on <html> before
 * first paint, and the module bundle runs too late. CSS such as ol-tabs.css
 * reads it to lay out early what JS will enhance. It means JS is on, not that
 * the bundle loaded.
 */
document.documentElement.classList.add('client-js');

// Stylesheets marked data-ol-deferred-css start as media="print" so they don't
// block render; apply them once loaded. Load events don't bubble, so listen in
// the capture phase, which also catches links parsed after this script.
document.addEventListener(
    'load',
    event => {
        if (event.target instanceof HTMLLinkElement && event.target.hasAttribute('data-ol-deferred-css')) {
            event.target.media = 'all';
        }
    },
    true
);
