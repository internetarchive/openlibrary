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
    const listsById = new Map();
    for (const list of document.querySelectorAll('.observations-list')) {
        if (!listsById.has(list.id)) listsById.set(list.id, []);
        listsById.get(list.id).push(list);
    }
    for (const [id, lists] of listsById) {
        initObservationLists(id, lists);
    }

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

function initObservationLists(id, lists) {
    const endpoint = `/works/OL${id.split('-')[0]}W/observations`;
    const views = lists.map(list => ({
        list,
        button: list.closest('.observation-view')?.querySelector('.delete-observations-button')
    }));
    let revision = 0;
    let deleting = false;

    async function update(method) {
        if (deleting) return;
        deleting = method === 'DELETE';
        const request = ++revision;
        for (const { list, button } of views) {
            list.setAttribute('aria-busy', 'true');
            if (button) button.disabled = deleting;
        }

        try {
            const headers = { Accept: 'application/json', 'X-Requested-With': 'XMLHttpRequest' };
            if (deleting) headers['Content-Type'] = 'application/json';
            const response = await fetch(endpoint, { method, headers });
            if (!response.ok) throw new Error(`Reviews request failed: ${response.status}`);
            const data = await response.json();
            const observations = deleting ? {} : data;
            if (request !== revision) return;
            for (const { list, button } of views) {
                renderObservations(list, button, observations);
            }
        } catch {
            if (request === revision) {
                showToast(_('Something went wrong. Please try again.'), { type: 'error' });
            }
        } finally {
            if (request === revision) {
                deleting = false;
                for (const { list, button } of views) {
                    list.removeAttribute('aria-busy');
                    if (button) button.disabled = false;
                }
            }
        }
    }

    for (const { list, button } of views) {
        list.addEventListener('contentReload', () => update('GET'));
        button?.addEventListener('click', () => update('DELETE'));
    }
}

function renderObservations(list, button, observations) {
    // The response has the English names; the page has their translations.
    const labels = JSON.parse(list.closest('[data-observation-labels]')?.dataset.observationLabels ?? '{}');
    const items = document.createDocumentFragment();
    for (const [category, values] of Object.entries(observations)) {
        if (!values.length) continue;
        const item = document.createElement('li');
        const label = document.createElement('span');
        label.className = 'observation-category';
        label.textContent = `${labels[category] ?? category}:`;
        item.append(label, ` ${values.map(value => labels[value] ?? value).join(', ')}`);
        items.append(item);
    }
    const empty = !items.firstChild;
    if (empty) {
        const item = document.createElement('li');
        item.textContent = _('No observations for this work.');
        items.append(item);
    }
    list.replaceChildren(items);
    list.classList.toggle('no-content', empty);
    if (button) {
        button.parentElement.classList.toggle('no-content', empty);
        button.parentElement.classList.toggle('observation-buttons', !empty);
        button.classList.toggle('hidden', empty);
    }
}
