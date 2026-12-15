// @ts-check
import { _, fmt, ngettext } from '../../../i18n.js';
import { move_to_work, move_to_author } from '../ol.js';
import './SelectionManager.css';

const EDITION_TABLE_SELECTOR = 'table:is(#editions, #listResults)';
const EDITION_CELL_SELECTOR = `${EDITION_TABLE_SELECTOR} td.book`;

/**
 * The SelectionManager is responsible for making things (e.g. books in search results,
 * or authors on books pages) on Open Library selectable and drag/droppable from one
 * Open Library window to another.
 *
 * Selected items are stored in tab-specific storage until manually cleared, in an object
 * containing arrays of olids keyed by type: {'edition':['OL1M','OL2M'], 'work':[],...}
 * The work array may contain entries of the form OL3W:OL4M where the second value is the
 * id of the specific edition surfaced in a search result.
 */
/**
 * A toolbar entry for a link action the selection is too big for: it says why,
 * rather than linking to a page that can't load.
 *
 * @param {{label: string, max_items: number, over_max_message: (max: number, count: number) => string}} action
 * @param {number} count - how many records the action would act on
 * @returns {HTMLSpanElement}
 */
function createOverLimitAction(action, count) {
    const element = document.createElement('span');
    element.className = 'ile-action--disabled';
    element.setAttribute('aria-disabled', 'true');
    element.title = action.over_max_message(action.max_items, count);
    element.textContent = fmt(_('%(action)s (max %(max)s)'), { action: action.label, max: action.max_items });
    return element;
}

export default class SelectionManager {
    /**
     * @param {import('../../index.js').IntegratedLibrarianEnvironment} ile
     */
    constructor(ile, curpath = location.pathname) {
        this.ile = ile;
        this.curpath = curpath;
        this.inited = false;
        this.selectedItems = {};
        this.lastClicked = null;
        this.providers = SelectionManager.SELECTION_PROVIDERS.filter(provider => provider.path.test(curpath));
        this.selectionSelector = this.providers.map(provider => provider.selector).join(', ');

        this.processClick = this.processClick.bind(this);
        this.dragStart = this.dragStart.bind(this);
        this.dragEnd = this.dragEnd.bind(this);
        this.onDrop = this.onDrop.bind(this);
        this.allowDrop = this.allowDrop.bind(this);

        // Collator used to naturally order OLIDs before constructing URL
        this.collator = new Intl.Collator('en-US', { numeric: true });
    }

    init() {
        if (this.inited) return;
        this.inited = true;

        for (const item of this.getSelectedItems()) this.addStatusImage(item);
        this.updateToolbar();

        document.body.addEventListener('click', this.processClick);
        document.body.addEventListener('dragstart', this.dragStart);
        document.body.addEventListener('dragend', this.dragEnd);

        // The table can detach rows during any redraw. Reapply the stored selection to the visible cells.
        const editions = this.providers.find(provider => provider.selector === EDITION_CELL_SELECTOR);
        if (editions) {
            document.body.addEventListener('editions-table-draw', event => {
                if (event.target instanceof HTMLTableElement) this.refreshProvider(editions, event.target);
            });
        }

        this.ile.toolbar.addEventListener('click', event => {
            if (!(event.target instanceof Element)) return;
            const command = event.target.closest('button[data-ile-action]')?.getAttribute('data-ile-action');
            if (command === 'clear') this.clearSelectedItems();
            if (command === 'tag-works') {
                const tagAction = SelectionManager.ACTIONS.find(action => action.command === 'tag-works');
                const olids = this.getActionOlids(tagAction);
                if (olids) this.ile.updateAndShowBulkTagger(olids);
            }
        });

        const dropTarget = document.getElementById('test-body-mobile');
        dropTarget?.addEventListener('drop', this.onDrop);
        dropTarget?.addEventListener('dragover', this.allowDrop);
    }

    /** @param {ParentNode} root */
    refreshProvider(provider, root = document) {
        for (const el of root.querySelectorAll(provider.selector)) {
            const item = provider.data(el);
            el.classList.toggle('ile-selectable', Boolean(item));
            if (item && provider.addHandle && !el.querySelector(':scope > .ile-select-handle')) {
                const handle = document.createElement('span');
                handle.className = 'ile-select-handle';
                handle.textContent = '•';
                el.prepend(handle);
            }
            const selected = this.isSelected(item);
            if (selected || el.classList.contains('ile-selected')) this.setElementSelectionAttributes(el, selected);
        }
    }

    /** @param {MouseEvent} clickEvent */
    processClick(clickEvent) {
        if (!this.selectionSelector || !(clickEvent.target instanceof Element)) return;
        const el = clickEvent.target.closest(this.selectionSelector);
        if (!el || !this.getProvider(el).data(el)) return;

        const onHandle = clickEvent.target.classList.contains('ile-select-handle');
        if (onHandle) clickEvent.preventDefault();
        if (!clickEvent.shiftKey && window.getSelection()?.toString()) return;
        // Use the composed path so controls inside a web component are still excluded.
        const onControl = clickEvent.composedPath().some(node => node instanceof Element && node.matches('a, button, details, [popover]'));
        if (onControl && !onHandle) return;

        if (clickEvent.shiftKey && this.lastClicked) {
            // Shift-click can create a browser text range alongside the row selection.
            window.getSelection()?.removeAllRanges();
            const siblingSet = this.getSelectableRange(el);
            const lastClickedIndex = siblingSet.indexOf(this.lastClicked);
            const elIndex = siblingSet.indexOf(el);
            if (lastClickedIndex > -1 && elIndex > -1 && Math.abs(elIndex - lastClickedIndex) > 1) {
                let affectedElements;
                if (elIndex > lastClickedIndex) {
                    affectedElements = siblingSet.slice(lastClickedIndex + 1, elIndex + 1);
                } else {
                    affectedElements = siblingSet.slice(elIndex, lastClickedIndex);
                }
                const stateChange = this.lastClicked.classList.contains('ile-selected');
                for (const element of affectedElements) this.toggleSelected(element, stateChange);
            } else {
                this.toggleSelected(el);
            }
        } else {
            this.toggleSelected(el);
        }
        this.lastClicked = el;
        this.updateToolbar();
    }

    /**
     * Sets of selectable elements are sometimes HTML siblings and sometimes not. This function
     * hides that complexity by finding the common parent between the passed element and the last
     * clicked element and generating a set of siblings from that information
     *
     * @param {Element} clicked
     * @return {Element[]}
     */
    getSelectableRange(clicked) {
        let commonParent = undefined;
        const curEls = { clicked, lastClicked: this.lastClicked };
        // Only check up to 3 levels up in the tree
        for (let i = 0; i < 3; i++) {
            if (!curEls.clicked || !curEls.lastClicked) {
                break;
            } else if (curEls.clicked === curEls.lastClicked) {
                commonParent = curEls.clicked;
                break;
            } else {
                curEls.clicked = curEls.clicked.parentElement;
                curEls.lastClicked = curEls.lastClicked.parentElement;
            }
        }
        return commonParent ? Array.from(commonParent.querySelectorAll('.ile-selectable')) : [clicked];
    }

    /**
     * @param {Element} el
     * @param {boolean} [forceSelected]
     * If included, turns the toggle into a one way-only operation. If set to false, elements will only
     * be deselected, not selected. If set to true, elements will only be selected, but not deselected.
     */
    toggleSelected(el, forceSelected) {
        const item = this.getProvider(el)?.data(el);
        if (!item) return;
        const selected = this.isSelected(item);
        if (selected === forceSelected) return;
        if (selected) this.removeSelectedItem(item);
        else this.addSelectedItem(item);
    }

    isSelected(item) {
        const type = this.getType(item);
        return Boolean(type && this.selectedItems[type.singular]?.includes(item));
    }

    setElementSelectionAttributes(el, selected) {
        el.classList.toggle('ile-selected', selected);
        el.draggable = selected;
    }

    addStatusImage(item) {
        const image = document.createElement('img');
        image.alt = '';
        image.title = item;
        image.src = this.getType(item).image(item);
        const preview = document.createElement('li');
        preview.append(image);
        this.ile.statusImages.append(preview);
    }

    updateToolbar() {
        const statusParts = [];
        for (const provider of this.providers) this.refreshProvider(provider);
        this.ile.actions.replaceChildren();
        this.ile.selectionActions.replaceChildren();
        this.ile.bulkTagger.hideTaggingMenu();
        SelectionManager.TYPES.forEach(type => {
            const count = this.selectedItems[type.singular].length;
            if (count) statusParts.push(type.label(count));
        });

        if (statusParts.length) {
            this.ile.setStatusText(fmt(_('%(items)s selected'), { items: statusParts.join(', ') }));
            this.ile.selectionActions.append(createActionButton('clear', _('Clear Selections')));
        } else {
            this.ile.setStatusText('');
        }

        for (const action of SelectionManager.ACTIONS) {
            if (action.options) {
                const menuItems = [];
                for (const option of action.options) {
                    const olids = this.getActionOlids(option);
                    if (olids) menuItems.push({ value: option.href(olids), label: option.label });
                }
                if (menuItems.length) this.ile.actions.append(createLinkMenu(action.label, menuItems));
                continue;
            }
            const olids = this.getActionOlids(action);
            if (!olids) continue;
            if (action.href && action.max_items && olids.length > action.max_items) {
                this.ile.actions.append(createOverLimitAction(action, olids.length));
            } else if (action.href) {
                const link = document.createElement('a');
                link.target = '_blank';
                link.href = action.href(olids);
                link.textContent = action.label;
                this.ile.actions.append(link);
            } else if (action.command) {
                this.ile.actions.append(createActionButton(action.command, action.label));
            }
        }
    }

    /**
     * Gets the OLIDs an action would act on, in the order they were selected.
     *
     * @param {{applies_to_type: string[], requires_type: string[], multiple_only?: boolean}} action
     * @returns {string[] | null} null when the current selection doesn't enable the action
     */
    getActionOlids(action) {
        if (!action.requires_type.every(type => this.selectedItems[type].length > 0)) return null;
        const items = action.applies_to_type.flatMap(type => this.selectedItems[type]);
        const hasEnoughItems = action.multiple_only ? items.length > 1 : items.length > 0;
        return hasEnoughItems ? this.getOlidsFromSelectionList(items) : null;
    }

    addSelectedItem(item) {
        const type = this.getType(item);
        if (!type || this.isSelected(item)) return;
        this.selectedItems[type.singular].push(item);
        this.addStatusImage(item);
        sessionStorage.setItem('ile-items', JSON.stringify(this.selectedItems));
    }

    removeSelectedItem(item) {
        const type = this.getType(item);
        const index = this.selectedItems[type.singular].indexOf(item);
        if (index > -1) {
            this.selectedItems[type.singular].splice(index, 1);
            const image = Array.from(this.ile.statusImages.querySelectorAll('img')).find(preview => preview.title === item);
            image?.parentElement.remove();
            sessionStorage.setItem('ile-items', JSON.stringify(this.selectedItems));
        }
    }

    getSelectedItems() {
        if (Object.keys(this.selectedItems).length === 0) {
            const stored = JSON.parse(sessionStorage.getItem('ile-items') ?? '{}');
            for (const { singular } of SelectionManager.TYPES) {
                const items = stored?.[singular];
                this.selectedItems[singular] = Array.isArray(items) ? [...new Set(items)].filter(item => this.getType(item)?.singular === singular) : [];
            }
        }

        return Object.values(this.selectedItems).flat();
    }

    clearSelectedItems() {
        this.lastClicked = null;
        for (const type in this.selectedItems) this.selectedItems[type] = [];
        sessionStorage.setItem('ile-items', JSON.stringify(this.selectedItems));
        this.ile.reset();
    }

    /**
     * @param {DragEvent} ev
     */
    dragStart(ev) {
        if (!(ev.target instanceof Element) || !ev.target.closest('.ile-selected') || !ev.dataTransfer) return;
        const items = this.getSelectedItems();
        const from = this.curpath.match(/OL\d+[AWM]/);
        if (items.length > 1) {
            this.ile.dragImages.classList.add('drag-image');
            ev.dataTransfer.setDragImage(this.ile.dragStatus, 0, 0);
        }
        const data = {
            from: from ? from[0] : null,
            items: this.getOlidsFromSelectionList(items)
        };
        ev.dataTransfer.setData('text/plain', JSON.stringify(data));
        ev.dataTransfer.setData('application/x.ile+json', JSON.stringify(data));
    }

    dragEnd() {
        this.ile.dragImages.classList.remove('drag-image');
    }

    /**
     * @param {DragEvent} ev
     */
    onDrop(ev) {
        const handler = this.getHandler();
        if (!handler || !ev.dataTransfer?.types.includes('application/x.ile+json')) return;
        ev.preventDefault();
        const data = JSON.parse(ev.dataTransfer.getData('application/x.ile+json'));
        handler.ondrop(data);
        document.getElementById('test-body-mobile').classList.remove('ile-drag-over');
    }

    /**
     * @param {DragEvent} ev
     */
    allowDrop(ev) {
        if (!ev.dataTransfer?.types.includes('application/x.ile+json') || document.querySelector('.ile-selected')) return;
        const handler = this.getHandler();
        if (!handler) return;

        ev.preventDefault();
        this.ile.setStatusText(handler.message);
        document.getElementById('test-body-mobile').classList.add('ile-drag-over');
    }

    getType(olid) {
        return SelectionManager.TYPES.find(t => t.regex.test(olid));
    }

    getHandler() {
        return SelectionManager.DROP_HANDLERS.find(h => h.path.test(this.curpath));
    }

    /**
     * @param {Element} el
     */
    getProvider(el) {
        return this.providers.find(provider => el.matches(provider.selector));
    }

    getOlidsFromSelectionList(list) {
        return list.map(item => item.split(':')[0]);
    }
}

function createActionButton(command, label) {
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.ileAction = command;
    button.textContent = label;
    return button;
}

/**
 * Creates a menu whose items each open a URL in a new tab.
 *
 * @param {string} label - Trigger text, also the menu's accessible name
 * @param {Array<{value: string, label: string}>} items - `value` is the URL to open
 * @returns {HTMLElement} an `<ol-menu-popover>`
 */
function createLinkMenu(label, items) {
    const menu = /** @type {HTMLElement & {items: object[], value: string}} */ (document.createElement('ol-menu-popover'));
    menu.setAttribute('label', label);
    menu.setAttribute('heading', '');
    menu.items = items;

    const trigger = document.createElement('ol-button');
    trigger.setAttribute('slot', 'trigger');
    trigger.setAttribute('size', 'small');
    trigger.setAttribute('variant', 'ghost');
    trigger.textContent = label;
    menu.append(trigger);

    menu.addEventListener('ol-menu-popover-select', (/** @type {CustomEvent<{value: string}>} */ event) => {
        window.open(event.detail.value, '_blank');
        // Opening a URL doesn't make it the menu's current item.
        menu.value = '';
    });
    return menu;
}

/**
 * Drop handlers define patterns for how certain drops should be handled.
 * Currently there's no way to match based on what's being dropped, only
 * where.
 */
SelectionManager.DROP_HANDLERS = [
    /** Dropping books from one author to another */
    {
        path: /\/authors\/OL\d+A.*/,
        message: _('Move to this author'),
        async ondrop(data) {
            // eslint-disable-next-line no-console
            console.log('move', data);
            window.ILE.setStatusText(_('Working...'));
            try {
                const { total, failed } = await move_to_author(data.items, data.from, location.pathname.match(/OL\d+A/)[0]);
                if (failed) {
                    window.ILE.setStatusText(fmt(_('Something went wrong: %(failed)s/%(total)s failed to save.'), { failed, total }));
                } else {
                    window.ILE.setStatusText(fmt(_('Completed! %(total)s/%(total)s saved.'), { total }));
                }
            } catch (e) {
                window.ILE.setStatusText(_('Errored!'));
                throw e;
            }
        }
    },
    /** Dropping editions from one work to another */
    {
        path: /(\/works\/OL\d+W.*|\/books\/OL\d+M.*)/,
        message: _('Move to this work'),
        async ondrop(data) {
            // eslint-disable-next-line no-console
            console.log('move', data);
            window.ILE.setStatusText(_('Working...'));
            try {
                let workOlid = location.pathname.match(/OL\d+W/)?.[0];
                if (!workOlid) {
                    const ed = await fetch(`/books/${location.pathname.match(/OL\d+M/)[0]}.json`).then(r => r.json());
                    workOlid = ed.works[0].key.match(/OL\d+W/)[0];
                }
                const { total, failed } = await move_to_work(data.items, data.from, workOlid);
                if (failed) {
                    window.ILE.setStatusText(fmt(_('Something went wrong: %(failed)s/%(total)s failed to save.'), { failed, total }));
                } else {
                    window.ILE.setStatusText(fmt(_('Completed! %(total)s/%(total)s saved.'), { total }));
                }
            } catch (e) {
                window.ILE.setStatusText(_('Errored!'));
                throw e;
            }
        }
    }
];

SelectionManager.TYPES = [
    {
        singular: 'work',
        label: count => fmt(ngettext('%(count)s work', '%(count)s works', count), { count }),
        regex: /OL\d+W/,
        image: olid => {
            const imgOlid = olid.split(':').pop();
            if (imgOlid.slice(-1) === 'M')
                return `https://covers.openlibrary.org/b/olid/${imgOlid}-M.jpg?default=https://openlibrary.org/static/images/icons/avatar_book-lg.png`;
            return `https://covers.openlibrary.org/w/olid/${imgOlid}-M.jpg?default=https://openlibrary.org/static/images/icons/avatar_book-lg.png`;
        }
    },
    {
        singular: 'edition',
        label: count => fmt(ngettext('%(count)s edition', '%(count)s editions', count), { count }),
        regex: /OL\d+M/,
        image: olid => `https://covers.openlibrary.org/b/olid/${olid}-M.jpg?default=https://openlibrary.org/static/images/icons/avatar_book-lg.png`
    },
    {
        singular: 'author',
        label: count => fmt(ngettext('%(count)s author', '%(count)s authors', count), { count }),
        regex: /OL\d+A/,
        image: olid => `https://covers.openlibrary.org/a/olid/${olid}-M.jpg?default=https://openlibrary.org/static/images/icons/avatar_author-lg.png`
    }
];

/**
 * Selection Providers define what is selectable on a page. E.g. the path regex
 * determines the url to apply the selection provider to.
 */
SelectionManager.SELECTION_PROVIDERS = [
    /**
     * This selection provider makes books in search results selectable.
     */
    {
        path: /(\/authors\/OL\d+A.*|\/search)$/,
        selector: '.searchResultItem',
        /**
         * @param {Element} el
         * @return {import('../ol.js').WorkOLID}
         **/
        data: el => {
            const parts = el
                .querySelector('.booktitle a[href]')
                ?.getAttribute('href')
                ?.match(/OL\d+[WM]/g);
            return parts?.length > 1 && parts[0] !== parts[1] ? parts.join(':') : parts?.[0];
        }
    },
    /**
     * This selection provider makes editions in the editions table selectable.
     */
    {
        path: /(\/works\/OL\d+W.*|\/books\/OL\d+M.*)/,
        selector: EDITION_CELL_SELECTOR,
        /**
         * @param {Element} el
         * @return {import('../ol.js').EditionOLID}
         **/
        data: el =>
            el
                .querySelector('.cover a[href]')
                ?.getAttribute('href')
                ?.match(/OL\d+M/)?.[0]
    },
    /**
     * This selection provider makes author names on the books page selectable.
     */
    {
        path: /(\/works\/OL\d+W.*|\/books\/OL\d+M.*)/,
        selector: 'a[href^="/authors/OL"]',
        addHandle: true,
        /**
         * @param {HTMLAnchorElement} el
         * @return {import('../ol.js').AuthorOLID}
         **/
        data: el => el.getAttribute('href')?.match(/OL\d+A/)?.[0]
    },
    /**
     * This selection provider makes work on the books page selectable.
     */
    {
        path: /(\/works\/OL\d+W.*|\/books\/OL\d+M.*)/,
        selector: '.work-line a[href^="/works/OL"]',
        addHandle: true,
        /**
         * @param {HTMLAnchorElement} el
         * @return {import('../ol.js').WorkOLID}
         **/
        data: el => el.getAttribute('href')?.match(/OL\d+W/)?.[0]
    },
    /**
     * This selection provider makes authors selectable on search result pages
     */
    {
        path: /^(\/search\/authors)$/,
        selector: '.searchResultItem',
        data: el =>
            el
                .querySelector('a[href]')
                ?.getAttribute('href')
                ?.match(/OL\d+A/)?.[0]
    }
];

/**
 * Actions get enabled when a certain selections are made.
 */
SelectionManager.ACTIONS = [
    {
        applies_to_type: ['work', 'edition'],
        requires_type: ['work'],
        multiple_only: false,
        command: 'tag-works',
        label: _('Tag Works')
    },
    {
        name: 'Add to...',
        label: _('Add to...'),
        options: [
            {
                applies_to_type: ['work', 'edition', 'author'],
                requires_type: [],
                label: _('New user list'),
                href: olids => `/account/lists/add?seeds=${olids.join(',')}`
            },
            {
                applies_to_type: ['work', 'edition', 'author'],
                requires_type: [],
                label: _('New community list'),
                href: olids => `/lists/add?seeds=${olids.join(',')}`
            },
            {
                applies_to_type: ['work'],
                requires_type: ['work'],
                label: _('New series'),
                href: olids => `/series/add?seeds=${olids.join(',')}`
            }
        ]
    },
    {
        applies_to_type: ['work', 'edition'],
        requires_type: ['work'],
        multiple_only: true,
        name: 'Merge Works...',
        label: _('Merge Works...'),
        href: olids => `/works/merge?records=${olids.join(',')}`,
        // The merge page loads every record in one query.json request, whose URL
        // gets too long past about 50 works (#10010), so don't link to a page that fails.
        max_items: 50,
        over_max_message: (max, count) =>
            fmt(_('Merging is limited to %(max)s works at a time, and %(count)s are selected. Deselect some works first.'), { max, count })
    },
    /* Uncomment this when edition merging is available.
    {
        applies_to_type: ['edition'],
        requires_type: ['edition'],
        multiple_only: true,
        name: 'Merge Editions...',
        href: olids => `/works/merge?records=${olids.join(',')}`,
    },
    */
    {
        applies_to_type: ['author'],
        requires_type: ['author'],
        multiple_only: true,
        name: 'Merge Authors...',
        label: _('Merge Authors...'),
        href: olids => `/authors/merge?records=${olids.join(',')}`
    }
];
