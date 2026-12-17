import { buildPartialsUrl, whenVisible } from './utils';
import { initAsyncFollowing } from './following';

/**
 * Initializes lazy-loading the "Lists" section of Open Library book pages.
 *
 * @param elem {HTMLElement} Container for book page lists section
 */
export async function initListsSection(elem) {
    // Show loading indicator
    const loadingIndicator = elem.querySelector('.loadingIndicator');
    loadingIndicator.classList.remove('hidden');

    const ids = JSON.parse(elem.dataset.ids);

    await whenVisible(elem);

    const data = await fetchPartials(ids.work, ids.edition).then(resp => resp.json());

    // A book on no lists gets no section, and no tab pointing at one
    if (!data.hasLists) {
        for (const tab of document.querySelectorAll('a[href="#lists-section"]')) {
            tab.closest('li').remove();
        }
        document.getElementById('lists-section')?.remove();
        elem.remove();
        return;
    }

    // Replace loading indicator with partials
    const listSection = loadingIndicator.parentElement;
    const fragment = document.createDocumentFragment();

    for (const htmlString of data.partials) {
        const template = document.createElement('template');
        template.innerHTML = htmlString;
        fragment.append(...template.content.childNodes);
    }

    listSection.replaceChildren(fragment);

    // Move the link from the fetched partial beside the existing Lists heading.
    const showAllLink = listSection.querySelector('.list-follow-showcase__see-all');
    if (showAllLink) {
        const heading = elem.querySelector('.lists-heading');
        if (heading) {
            showAllLink.classList.remove('list-follow-showcase__see-all');
            heading.append(showAllLink);
        }
    }

    // Initialize private buttons after content is loaded
    initPrivateButtonsAfterLoad(listSection);

    const followForms = listSection.querySelectorAll('.follow-form');
    initAsyncFollowing(followForms);
}

/**
 * Initialize private buttons after the lists section has been loaded
 * @param {HTMLElement} container - The container that now has the loaded content
 */
function initPrivateButtonsAfterLoad(container) {
    const privateButtons = container.querySelectorAll('.list-follow-card__private-button');
    if (privateButtons.length > 0) {
        import('./private-button').then(module => {
            module.initPrivateButtons(privateButtons);
        });
    }
}

async function fetchPartials(workId, editionId) {
    const params = {};
    if (workId) {
        params.workId = workId;
    }
    if (editionId) {
        params.editionId = editionId;
    }

    return fetch(buildPartialsUrl('BPListsSection', params));
}
