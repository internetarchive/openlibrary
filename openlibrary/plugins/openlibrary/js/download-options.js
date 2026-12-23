/**
 * Corrects the download links the server guessed from the identifier, using the item's real files.
 * If the lookup fails, the guessed links stay.
 *
 * @module download-options
 */

/**
 * @param {HTMLElement} section the element with `data-ol-download-options="<ocaid>"`
 * @returns {Promise<void>}
 */
export async function initDownloadOptions(section) {
    let options;
    try {
        const response = await fetch(`/download_options/ia/${encodeURIComponent(section.dataset.olDownloadOptions)}.json`);
        if (!response.ok) return;
        options = await response.json();
    } catch {
        return;
    }
    if (options.restricted) {
        section.remove();
        return;
    }
    for (const item of section.querySelectorAll('li[data-format]')) {
        const url = options.formats[item.dataset.format];
        if (url) item.querySelector('a').href = url;
        item.hidden = !url;
    }
}
