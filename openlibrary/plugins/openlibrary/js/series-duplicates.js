// @ts-check
import { _, fmt, ngettext } from './i18n.js';
import { debounce } from './nonjquery_utils.js';

/**
 * @typedef {Object} SeriesWork
 * @property {string} key - e.g. `/works/OL1W`
 * @property {string} title
 * @property {string} position - '' when the series gives it none
 * @property {number | null} cover_id
 */

/**
 * A series from /series/similar.json.
 * @typedef {Object} SeriesMatch
 * @property {string} key - e.g. `/series/OL1L`
 * @property {string} name
 * @property {number} work_count
 * @property {string[]} authors
 * @property {SeriesWork[]} works - its first few books
 * @property {string | null} matched_title - a book in it titled like the name asked about
 * @property {SeriesWork[]} shared - the books asked about that are in it
 */

/** A series becomes a page-level warning once it holds this many of the form's books. */
const OVERLAP_THRESHOLD = 2;

/**
 * @param {string} href
 * @param {string} text
 * @returns {HTMLAnchorElement} a link that opens in a new tab, so the form being filled in isn't lost
 */
function newTabLink(href, text) {
    const link = document.createElement('a');
    link.href = href;
    link.target = '_blank';
    link.rel = 'noopener';
    link.textContent = text;
    return link;
}

/**
 * Fills a translated string's `%(name)s` placeholders, one of them with an element.
 * @param {string} template - e.g. 'Already in %(series)s'
 * @param {Record<string, string | number | Node>} vars
 * @returns {DocumentFragment}
 */
export function fillTemplate(template, vars) {
    const fragment = document.createDocumentFragment();
    template.split(/(%\(\w+\)[sd])/).forEach(part => {
        const name = part.match(/^%\((\w+)\)[sd]$/)?.[1];
        const value = name ? (vars[name] ?? '') : part;
        fragment.append(value instanceof Node ? value : String(value));
    });
    return fragment;
}

/**
 * @param {SeriesMatch} match
 * @returns {string} e.g. '7 books · J. K. Rowling · Starts with Harry Potter and the Philosopher's Stone'
 */
export function seriesFacts(match) {
    const facts = [match.work_count ? fmt(ngettext('%(count)s book', '%(count)s books', match.work_count), { count: match.work_count }) : _('No books yet')];
    if (match.authors.length) facts.push(match.authors.join(', '));
    if (match.matched_title) {
        facts.push(fmt(_('Includes %(title)s'), { title: match.matched_title }));
    } else if (match.works[0]?.title) {
        facts.push(fmt(_('Starts with %(title)s'), { title: match.works[0].title }));
    }
    return facts.join(' · ');
}

/**
 * Lists the series named like the one being typed, as the name field's suggestions.
 * Each is a link, not an option: choosing one leaves for that series instead of filling the field.
 * The last row is the way out for someone whose series is none of them.
 * @param {HTMLElement} panel
 * @param {SeriesMatch[]} matches
 * @param {object} keep
 * @param {string} keep.name - the name as typed
 * @param {boolean} keep.isNew - whether the series is being created, not renamed
 * @param {() => void} keep.onKeep
 */
export function renderSimilar(panel, matches, keep) {
    const heading = document.createElement('p');
    heading.className = 'series-similar__heading';
    heading.textContent = _('Existing series');

    const list = document.createElement('ul');
    list.className = 'series-similar__list';
    for (const match of matches) {
        const link = newTabLink(match.key, '');
        link.className = 'ol-combobox__option series-similar__option';

        const coverId = match.works.find(work => work.cover_id)?.cover_id;
        const thumb = document.createElement(coverId ? 'img' : 'span');
        thumb.className = 'ol-combobox__thumb';
        if (thumb instanceof HTMLImageElement) {
            thumb.src = `https://covers.openlibrary.org/b/id/${coverId}-S.jpg`;
            thumb.alt = '';
            thumb.loading = 'lazy';
        }

        const text = document.createElement('span');
        text.className = 'ol-combobox__text';
        const name = document.createElement('span');
        name.className = 'ol-combobox__label';
        name.textContent = match.name;
        const facts = document.createElement('span');
        facts.className = 'ol-combobox__meta';
        facts.textContent = seriesFacts(match);
        text.append(name, facts);

        const opens = document.createElement('ol-icon');
        opens.setAttribute('name', 'external-link');
        opens.setAttribute('size', 'sm');
        opens.setAttribute('label', _('Opens in a new tab'));

        link.append(thumb, text, opens);
        const item = document.createElement('li');
        item.append(link);
        list.append(item);
    }

    const keepButton = document.createElement('button');
    keepButton.type = 'button';
    keepButton.className = 'ol-combobox__option series-similar__keep';
    const keepIcon = document.createElement('ol-icon');
    keepIcon.setAttribute('name', keep.isNew ? 'plus' : 'check');
    keepIcon.setAttribute('size', 'sm');
    const keepLabel = document.createElement('span');
    keepLabel.className = 'ol-combobox__label';
    keepLabel.textContent = fmt(keep.isNew ? _('Keep “%(name)s” as a new series') : _('Keep the name “%(name)s”'), { name: keep.name });
    keepButton.append(keepIcon, keepLabel);
    keepButton.addEventListener('click', keep.onKeep);
    const footer = document.createElement('div');
    footer.className = 'series-similar__footer';
    footer.append(keepButton);

    panel.replaceChildren(heading, list, footer);
}

/**
 * Says how many series the closed panel holds, as a button that opens it again.
 * @param {HTMLElement} note
 * @param {number} count
 * @param {() => void} reopen
 */
export function renderSimilarNote(note, count, reopen) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'series-similar-note__button';
    button.textContent = fmt(ngettext('%(count)s existing series has a similar name', '%(count)s existing series have a similar name', count), { count });
    button.addEventListener('click', reopen);
    note.replaceChildren(button);
}

/**
 * Names, on each book's row, the other series that book is already in.
 * @param {HTMLElement} items - the form's list of book rows
 * @param {SeriesMatch[]} matches
 */
export function renderRowHints(items, matches) {
    items.querySelectorAll('.mia__input').forEach(row => {
        // Under the author line, in the chosen book's text column. A new preview replaces the
        // column, so the hint is made again here when it's missing.
        const text = row.querySelector('.ac-input__preview .ol-item__text');
        if (!text) return;
        let hint = /** @type {HTMLElement | null} */ (text.querySelector('.list-edit__in-series'));
        if (!hint) {
            hint = document.createElement('p');
            hint.className = 'list-edit__in-series';
            text.append(hint);
        }
        const key = /** @type {HTMLInputElement | null} */ (row.querySelector('.ac-input__value'))?.value;
        const lines = matches.flatMap(match => {
            const work = match.shared.find(shared => shared.key === key);
            if (!work) return [];
            const line = document.createElement('span');
            const template = work.position ? _('Already in %(series)s, position %(position)s') : _('Already in %(series)s');
            line.append(fillTemplate(template, { series: newTabLink(match.key, match.name), position: work.position }));
            return [line];
        });
        hint.replaceChildren(...lines);
        hint.hidden = !lines.length;
    });
}

/**
 * Warns, above the books, about each series that already holds several of them.
 * @param {HTMLElement} banner
 * @param {SeriesMatch[]} matches
 */
export function renderOverlap(banner, matches) {
    const overlapping = matches.filter(match => match.shared.length >= OVERLAP_THRESHOLD);
    banner.replaceChildren(
        ...overlapping.map(match => {
            const line = document.createElement('p');
            const template = ngettext(
                '%(count)s of these books is already in %(series)s.',
                '%(count)s of these books are already in %(series)s.',
                match.shared.length
            );
            line.append(fillTemplate(template, { count: match.shared.length, series: newTabLink(match.key, match.name) }));
            return line;
        })
    );
    banner.hidden = !overlapping.length;
}

/**
 * @param {HTMLElement} items - the form's list of book rows
 * @returns {string[]} the OLIDs of the works chosen so far, e.g. ['OL1W']
 */
export function chosenWorks(items) {
    const olids = [...items.querySelectorAll('.ac-input__value')]
        .map(input => /** @type {HTMLInputElement} */ (input).value.match(/^\/works\/(OL\d+W)$/)?.[1])
        .filter(olid => olid !== undefined);
    // The lookup takes no more than a series can hold.
    return [...new Set(olids)].sort().slice(0, 100);
}

/**
 * On the series form, shows which series already exist under a similar name as
 * the name is typed, and which series the chosen books are already in.
 * @param {HTMLFormElement} form - the series `#list-edit` form
 */
export function initSeriesDuplicates(form) {
    /** @type {HTMLInputElement | null} */
    const nameInput = form.querySelector('input[name="name"]');
    /** @type {HTMLElement | null} */
    const similarPanel = form.querySelector('.series-similar');
    /** @type {HTMLElement | null} */
    const similarNote = form.querySelector('.series-similar-note');
    /** @type {HTMLElement | null} */
    const overlapBanner = form.querySelector('.series-overlap');
    /** @type {HTMLElement | null} */
    const items = form.querySelector('.list-edit__items');
    // On an edit page, the series being edited is not a duplicate of itself.
    const exclude = /** @type {HTMLInputElement | null} */ (form.querySelector('input[name="key"]'))?.value.split('/').pop();

    /**
     * @param {Record<string, string>} params
     * @param {AbortSignal} signal
     * @returns {Promise<{by_name: SeriesMatch[], by_works: SeriesMatch[]}>}
     */
    async function similar(params, signal) {
        const query = new URLSearchParams(exclude ? { ...params, exclude } : params);
        const response = await fetch(`/series/similar.json?${query}`, { signal });
        if (!response.ok) throw new Error(`/series/similar.json: ${response.status}`);
        return response.json();
    }

    /**
     * Runs `lookup` with a signal that the next call aborts, so a slow answer never overwrites a newer one.
     * @param {(signal: AbortSignal) => Promise<void>} lookup
     * @returns {() => void}
     */
    function latestOnly(lookup) {
        /** @type {AbortController | undefined} */
        let controller;
        return () => {
            controller?.abort();
            controller = new AbortController();
            lookup(controller.signal).catch(error => {
                if (error.name !== 'AbortError') throw error;
            });
        };
    }

    if (nameInput && similarPanel && similarNote) {
        const combobox = /** @type {HTMLElement} */ (nameInput.parentElement);
        let count = 0;
        let dismissed = false;
        // Open only while the field or the panel has focus; closed, the note stands in for it.
        const setOpen = (/** @type {boolean} */ open) => {
            similarPanel.hidden = !(open && count && !dismissed);
            similarNote.hidden = !count || !similarPanel.hidden;
        };
        // Stays closed until the name changes or the note is pressed.
        const dismiss = () => {
            dismissed = true;
            setOpen(false);
            nameInput.focus({ preventScroll: true });
        };
        const reopen = () => {
            dismissed = false;
            nameInput.focus();
            setOpen(true);
        };
        const checkName = latestOnly(async signal => {
            const name = nameInput.value.trim();
            const matches = name.length < 3 ? [] : (await similar({ name }, signal)).by_name;
            count = matches.length;
            renderSimilar(similarPanel, matches, { name, isNew: !exclude, onKeep: dismiss });
            renderSimilarNote(similarNote, count, reopen);
            setOpen(combobox.contains(document.activeElement));
        });
        const checkNameSoon = debounce(checkName, 300);
        nameInput.addEventListener('input', () => {
            dismissed = false;
            checkNameSoon();
        });
        combobox.addEventListener('focusin', () => setOpen(true));
        combobox.addEventListener('focusout', event => {
            if (!combobox.contains(/** @type {Node | null} */ (event.relatedTarget))) setOpen(false);
        });
        // Safari doesn't focus a clicked link, so the field would blur and close the panel under the click.
        similarPanel.addEventListener('mousedown', event => event.preventDefault());
        combobox.addEventListener('keydown', event => {
            if (event.key === 'Escape' && !similarPanel.hidden) dismiss();
        });
        checkName();
    }

    if (items && overlapBanner) {
        /** @type {SeriesMatch[]} */
        let matches = [];
        let lookedUp = '';
        const render = () => {
            // Our own changes to the rows are not a reason to look again.
            observer.disconnect();
            renderRowHints(items, matches);
            renderOverlap(overlapBanner, matches);
            observer.observe(items, { childList: true, subtree: true });
        };
        const lookUp = latestOnly(async signal => {
            const works = chosenWorks(items).join(',');
            lookedUp = works;
            matches = works ? (await similar({ works }, signal)).by_works : [];
            render();
        });
        // Choosing, clearing or removing a book changes its row; there is no event for all three.
        const checkWorks = debounce(() => {
            if (chosenWorks(items).join(',') === lookedUp) render();
            else lookUp();
        }, 300);
        const observer = new MutationObserver(checkWorks);
        observer.observe(items, { childList: true, subtree: true });
        lookUp();
    }
}
