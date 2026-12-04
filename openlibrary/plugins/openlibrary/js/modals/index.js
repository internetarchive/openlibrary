// oxlint-disable-next-line no-restricted-imports -- Existing consumer tracked in #14831.
import $ from 'jquery';
import { olConfirm } from '../../../../components/lit/alert-dialog.js';
import { showToast } from '../../../../components/lit/toast.js';
import { _ } from '../i18n.js';
import '../../../../../static/css/components/metadata-form.css';

async function postNote(workOlid, formData) {
    const response = await fetch(`/works/${workOlid}/notes.json`, {
        method: 'POST',
        body: formData,
        redirect: 'error'
    });
    if (!response.ok) {
        throw new Error(`Notes request failed: ${response.status}`);
    }
}

/**
 * Wires up the book notes dialog. One dialog per page (NotesModalDialog.html),
 * one trigger link per sidebar (desktop and mobile), so every link opens it.
 *
 * @param {NodeList} modalLinks Notes trigger links on the page.
 */
export function initNotesModal(modalLinks) {
    const dialog = document.querySelector('.js-notes-modal');
    if (!dialog) {
        return;
    }

    const form = dialog.querySelector('.book-notes-form');
    const textarea = form.querySelector('.notes-modal-textarea');
    const deleteButton = dialog.querySelector('.js-notes-modal-delete');
    const saveButton = dialog.querySelector('.js-notes-modal-save');

    /**
     * The sidebar link is rendered with the note's state baked in (see
     * databarWork.html), so a save or delete has to move both copies of it --
     * desktop and mobile -- or they stay stale until the next page load.
     */
    function setNoteIndicator(hasNote) {
        modalLinks.forEach(link => {
            link.classList.toggle('icon-link--has-note', hasNote);
            const use = link.querySelector('svg use');
            if (use) {
                const [sprite] = use.getAttribute('href').split('#');
                use.setAttribute('href', `${sprite}#icon-sticky-note${hasNote ? '-text' : ''}`);
            }
        });
    }

    // Which request is in flight, if any: 'save' | 'delete' | null.
    let pending = null;

    /**
     * Save needs text in the field, and neither button may fire while the
     * other's request is in flight: both post to the same endpoint, so the
     * delete could land before the save it was meant to follow.
     */
    function syncButtons() {
        saveButton.loading = pending === 'save';
        deleteButton.loading = pending === 'delete';
        saveButton.disabled = pending === 'delete' || !textarea.value.trim();
        deleteButton.disabled = pending === 'save';
    }

    function postModalNote(formData) {
        const workOlid = formData.get('work_id');
        formData.delete('work_id');
        return postNote(workOlid, formData);
    }

    async function saveNote() {
        // Guards the function itself rather than trusting the button's state:
        // ol-button blocks a real pointer while loading, but the listener is on
        // the host, so a synthetic or keyboard-driven click still arrives here.
        if (pending || !textarea.value.trim()) {
            return;
        }
        pending = 'save';
        syncButtons();
        try {
            await postModalNote(new FormData(form));
            dialog.open = false;
            deleteButton.classList.remove('hidden');
            setNoteIndicator(true);
        } catch {
            // Leave the dialog open so the patron does not lose the note.
            showToast(_('Could not save your note. Please try again.'), { type: 'error' });
        } finally {
            pending = null;
            syncButtons();
        }
    }

    // The endpoint removes the note when no `notes` field is sent.
    async function deleteNote() {
        if (pending) {
            return;
        }
        const formData = new FormData(form);
        formData.delete('notes');
        pending = 'delete';
        syncButtons();
        try {
            await postModalNote(formData);
            // Close like a save does: the note this was opened to edit is gone.
            // The reset still happens, for the next time it opens.
            dialog.open = false;
            textarea.value = '';
            deleteButton.classList.add('hidden');
            setNoteIndicator(false);
        } catch {
            showToast(_('Could not delete your note. Please try again.'), { type: 'error' });
        } finally {
            pending = null;
            syncButtons();
        }
    }

    // The dialog is rendered once and reused, so the button state is set now and
    // kept in step with the field rather than assumed on each open.
    textarea.addEventListener('input', syncButtons);
    syncButtons();

    modalLinks.forEach(link => {
        link.addEventListener('click', () => {
            dialog.open = true;
        });
    });

    saveButton.addEventListener('click', saveNote);

    deleteButton.addEventListener('click', async () => {
        const confirmed = await olConfirm({
            title: _('Delete this note?'),
            message: _('This cannot be undone.'),
            confirmLabel: _('Delete Note'),
            labelClose: _('Close'),
            destructive: true
        });
        if (confirmed) {
            await deleteNote();
        }
    });
}

export function addNotesPageButtonListeners(list) {
    list.addEventListener('click', async event => {
        const button = event.target.closest('.update-note-link-button, .delete-note-button');
        if (!button || button.disabled) return;

        event.preventDefault();
        const deleting = button.classList.contains('delete-note-button');
        if (deleting && !window.confirm(_('Really delete this book note?'))) return;

        const note = button.closest('.book-note');
        const { workId, editionId } = note.dataset;
        const formData = new FormData();
        if (editionId !== '-1') {
            formData.append('edition_id', `OL${editionId}M`);
        }
        if (!deleting) {
            formData.append('notes', note.querySelector('textarea').value);
        }

        const buttons = note.querySelectorAll('.note-page-buttons button');
        buttons.forEach(action => {
            action.disabled = true;
        });
        try {
            await postNote(`OL${workId}W`, formData);
            if (deleting) {
                const row = note.closest('.notes-list-item');
                const group = row.closest('.main-list-item');
                row.remove();
                if (!group.querySelector('.notes-list-item')) {
                    group.remove();
                }
                if (!list.querySelector('.main-list-item')) {
                    list.textContent = _('No notes found.');
                }
                showToast(_('Note deleted.'), { type: 'success' });
            } else {
                showToast(_('Update successful!'), { type: 'success' });
            }
        } catch {
            showToast(deleting ? _('Could not delete your note. Please try again.') : _('Could not save your note. Please try again.'), { type: 'error' });
        } finally {
            buttons.forEach(action => {
                action.disabled = false;
            });
        }
    });
}

/**
 * Initializes a collection of observations modals.
 *
 * Opens each modal's <ol-dialog> when its link is clicked, and reloads the
 * observations list a modal points at once it closes.
 *
 * @param {NodeListOf<HTMLElement>} modalLinks  A collection of observations modal links.
 */
export function initObservationsModal(modalLinks) {
    addObservationReloadListeners($('.observations-list'));
    addDeleteObservationsListeners($('.delete-observations-button'));

    for (const link of modalLinks) {
        // Look inside the macro's wrapper, not by id: book pages render the
        // link twice (desktop and mobile) with the same dialog id.
        const dialog = link.closest('.observations-modal')?.querySelector('ol-dialog');
        if (!dialog) continue;
        link.addEventListener('click', () => {
            dialog.open = true;
        });

        const { reloadId } = dialog.dataset;
        if (!reloadId) continue;
        dialog.addEventListener('ol-after-close', event => {
            // Ignore closes bubbling up from dialogs nested inside this one.
            if (event.target !== dialog) return;
            document.getElementById(reloadId)?.dispatchEvent(new CustomEvent('contentReload'));
        });
    }
}

/**
 * Adds listeners to all observation lists on a page.
 *
 * Observation lists are found in the aggregate observations
 * view, and display all observations that were submitted for
 * a work. If new observations are submitted, an 'observationReload'
 * event is fired, triggering an update of the observations list.
 *
 * @param {JQuery} $observationLists All of the observations lists on a page
 */
function addObservationReloadListeners($observationLists) {
    $observationLists.each(function (_i, list) {
        $(list).on('contentReload', function () {
            const $list = $(this);
            const $buttonsDiv = $list.siblings('div').first();
            const id = $list.attr('id');
            const workOlid = `OL${id.split('-')[0]}W`;

            $list.empty();
            $list.append(`
                <li class="throbber-li">
                    <div class="throbber"><h3>${_('Updating observations')}</h3></div>
                </li>
            `);

            $.ajax({
                type: 'GET',
                url: `/works/${workOlid}/observations`,
                dataType: 'json'
            }).done(function (data) {
                let listItems = '';
                for (const [category, values] of Object.entries(data)) {
                    let observations = values.join(', ');
                    observations = observations.charAt(0).toUpperCase() + observations.slice(1);

                    listItems += `
                    <li>
                        <span class="observation-category">${category.charAt(0).toUpperCase() + category.slice(1)}:</span> ${observations}
                    </li>
                `;
                }

                $list.empty();

                if (listItems.length === 0) {
                    listItems = `
                    <li>
                        ${_('No observations for this work.')}
                    </li>
                `;
                    $list.addClass('no-content');
                    $buttonsDiv.removeClass('observation-buttons');
                    $buttonsDiv.addClass('no-content');
                    $buttonsDiv.children().first().addClass('hidden');
                } else {
                    $list.removeClass('no-content');
                    $buttonsDiv.removeClass('no-content');
                    $buttonsDiv.addClass('observation-buttons');
                    $buttonsDiv.children().first().removeClass('hidden');
                }

                $list.append(listItems);
            });
        });
    });
}

/**
 * Deletes all of a work's observations and refreshes observations view.
 *
 * Delete observation buttons are only available on the aggregate
 * observations view, beneath a list of previously submitted observations.
 * Clicking the delete button will delete all of the observations for a
 * work and update the view.
 *
 * @param {JQuery} $deleteButtons All observation delete buttons found on a page.
 */
function addDeleteObservationsListeners($deleteButtons) {
    $deleteButtons.each(function (_i, deleteButton) {
        const $button = $(deleteButton);

        $button.on('click', function () {
            const workOlid = `OL${$button.prop('id').split('-')[0]}W`;

            $.ajax({
                url: `/works/${workOlid}/observations`,
                type: 'DELETE',
                contentType: 'application/json',
                success: function () {
                    // Remove observations in view
                    const $observationsView = $button.closest('.observation-view');
                    const $list = $observationsView.find('ul');

                    $list.empty();
                    $list.append(`
                        <li>
                            ${_('No observations for this work.')}
                        </li>
                    `);
                    $list.addClass('no-content');

                    $button.parent().removeClass('observation-buttons');
                    $button.parent().addClass('no-content');
                    $button.addClass('hidden');
                }
            });
        });
    });
}
