/**
 * Loaded by shell/head.html.jinja on every page, bots included, as a
 * synchronous classic script: the client-js class has to be on <html> before
 * first paint, and the module bundle runs too late. CSS such as ol-tabs.css
 * reads it to lay out early what JS will enhance. It means JS is on, not that
 * the bundle loaded.
 */
document.documentElement.classList.add('client-js');
