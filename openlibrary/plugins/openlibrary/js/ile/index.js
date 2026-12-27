// @ts-check
import { createElementFromMarkup } from '../utils.js';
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
        this.toolbar = createElementFromMarkup(`
            <div id="ile-toolbar" hidden>
                <div id="ile-selections">
                    <div id="ile-drag-status">
                        <div class="text"></div>
                        <div class="images"><ul></ul></div>
                    </div>
                    <div id="ile-selection-actions"></div>
                </div>
                <div id="ile-drag-actions"></div>
                <div id="ile-hidden-forms"></div>
            </div>`);
        this.selectionActions = this.toolbar.querySelector('#ile-selection-actions');
        this.dragStatus = this.toolbar.querySelector('#ile-drag-status');
        this.statusText = this.dragStatus.querySelector('.text');
        this.dragImages = this.dragStatus.querySelector('.images');
        this.statusImages = this.dragImages.querySelector('ul');
        this.actions = this.toolbar.querySelector('#ile-drag-actions');
        this.hiddenForms = this.toolbar.querySelector('#ile-hidden-forms');
        this.bulkTagger = null;
    }

    init() {
        // Add the ILE toolbar to bottom of screen
        document.body.append(this.toolbar);

        // Ready bulk tagger:
        this.createBulkTagger();

        this.selectionManager.init();
    }

    /** @param {string} text */
    setStatusText(text) {
        this.statusText.textContent = text;
        this.toolbar.hidden = text.length === 0;
        // Lets the bottom-center toast stack lift itself clear of the toolbar.
        document.body.classList.toggle('ile-toolbar-open', text.length > 0);
    }

    /**
     * Resets the status bar.
     */
    reset() {
        for (const elem of document.querySelectorAll('.ile-selected')) {
            // A link left draggable prevents text selection on its label.
            this.selectionManager.setElementSelectionAttributes(elem, false);
        }
        this.setStatusText('');
        this.selectionActions.replaceChildren();
        this.statusImages.replaceChildren();
        this.actions.replaceChildren();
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
        const bulkTaggerElem = /** @type {HTMLFormElement} */ (createElementFromMarkup(renderBulkTagger()));
        this.hiddenForms.append(bulkTaggerElem);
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
