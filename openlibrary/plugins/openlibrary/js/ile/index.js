// @ts-check
// oxlint-disable-next-line no-restricted-imports -- Existing consumer tracked in #14831.
import $ from 'jquery';
import SelectionManager from './utils/SelectionManager/SelectionManager.js';
import { renderBulkTagger } from '../bulk-tagger/index.js';
import { BulkTagger } from '../bulk-tagger/BulkTagger.js';

export function init() {
    const ile = new IntegratedLibrarianEnvironment();
    // @ts-ignore
    window.ILE = ile;
    ile.init();
}

export class IntegratedLibrarianEnvironment {
    constructor() {
        this.selectionManager = new SelectionManager(this);
        /** This is the main ILE toolbar. Should be moved to a Vue component. */
        this.$toolbar = $(
            `
            <div id="ile-toolbar">
                <div id="ile-selections">
                    <div id="ile-drag-status">
                        <div class="text"></div>
                        <div class="images"><ul></ul></div>
                    </div>
                    <div id="ile-selection-actions"></div>
                </div>
                <div id="ile-drag-actions"></div>
                <div id="ile-hidden-forms"></div>
            </div>`.trim()
        );
        this.$selectionActions = this.$toolbar.find('#ile-selection-actions');
        this.$statusText = this.$toolbar.find('.text');
        this.$statusImages = this.$toolbar.find('.images ul');
        this.$actions = this.$toolbar.find('#ile-drag-actions');
        this.$hiddenForms = this.$toolbar.find('#ile-hidden-forms');
        this.bulkTagger = null;
    }

    init() {
        // Add the ILE toolbar to bottom of screen
        $(document.body).append(this.$toolbar.hide());

        // Ready bulk tagger:
        this.createBulkTagger();

        this.selectionManager.init();
    }

    /** @param {string} text */
    setStatusText(text) {
        this.$statusText.text(text);
        this.$toolbar.toggle(text.length > 0);
        // Lets the bottom-center toast stack lift itself clear of the toolbar.
        document.body.classList.toggle('ile-toolbar-open', text.length > 0);
    }

    /**
     * Resets the status bar.
     */
    reset() {
        for (const elem of $('.ile-selected')) {
            // Not just the class: selecting an element also sets draggable and
            // binds drag listeners, and a still-draggable link starts a native
            // drag instead of a text selection. Dropping only the class left
            // author names unselectable after "Clear Selections".
            this.selectionManager.setElementSelectionAttributes(elem, false);
        }
        this.setStatusText('');
        this.$selectionActions.empty();
        this.$statusImages.empty();
        this.$actions.empty();
    }

    /**
     * Clears all items selected in SelectionManager.
     *
     * This indirectly calls `IntegratedLibrarianEnvironment.reset()`.
     */
    clearAndReset() {
        this.selectionManager.clearSelectedItems();
    }

    /**
     * Creates a new Bulk Tagger component and attaches it to the DOM.
     *
     * Sets the value of `IntegratedLibrarianEnvironment.bulkTagger`
     */
    createBulkTagger() {
        const target = this.$hiddenForms[0];
        target.innerHTML += renderBulkTagger();
        const bulkTaggerElem = document.querySelector('.bulk-tagging-form');
        // @ts-ignore
        this.bulkTagger = new BulkTagger(bulkTaggerElem);
        this.bulkTagger.initialize();
    }

    /**
     * Updates the Bulk Tagger with the selected works, then displays the tagger.
     *
     * @param {Array<String>} workIds
     * @param {boolean} isBookPageEdit `true` if the bulk tagger is opened on a /books or /works page
     */
    updateAndShowBulkTagger(workIds, isBookPageEdit = false) {
        if (this.bulkTagger) {
            this.bulkTagger.isBookPageEdit = isBookPageEdit;
            this.bulkTagger.updateWorks(workIds);
            this.bulkTagger.showTaggingMenu();
        }
    }
}
