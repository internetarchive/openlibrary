import { initSearchModal } from './search-modal/SearchModal';

const ONE_YEAR_IN_SECONDS = 60 * 60 * 24 * 365;

/*
Sets the key in the website cookie to the specified value, for a year
*/
function setValueInCookie(key, value) {
    document.cookie = `${key}=${value};path=/;max-age=${ONE_YEAR_IN_SECONDS}`;
}

export default function init() {
    const searchComponent = document.querySelector('header#header-bar .search-component');
    initSearchModal(searchComponent?.querySelector('.search-bar-trigger'));

    initWebsiteTranslationOptions();
    // Page view counts (openlibrary/utils/pageviews.py) tell browsers that run JavaScript by this cookie
    setValueInCookie('ol_js', '1');
}

export function initWebsiteTranslationOptions() {
    document.querySelectorAll('.locale-options li a').forEach(link => {
        link.addEventListener('click', event => {
            event.preventDefault();
            const locale = link.dataset.langId;
            setValueInCookie('HTTP_LANG', locale);
            const href = withoutLangParam(location.href);
            if (href === location.href) {
                location.reload();
            } else {
                location.replace(href);
            }
        });
    });
}

/**
 * The server reads ?lang= ahead of the cookie, so leaving it in the URL would undo the choice.
 */
export function withoutLangParam(href) {
    const url = new URL(href);
    if (!url.searchParams.has('lang')) return href;
    url.searchParams.delete('lang');
    return url.href;
}
