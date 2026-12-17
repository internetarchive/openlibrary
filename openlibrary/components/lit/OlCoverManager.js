import { LitElement, html, css, nothing } from 'lit';
import { repeat } from 'lit/directives/repeat.js';

import './OLButton.js';
import './OlIcon.js';
import { menuRow } from './control-styles.js';
import { trackEvent } from '../../plugins/openlibrary/js/ol.analytics.js';
import { _, lookup, ngettext } from '../../plugins/openlibrary/js/i18n.js';
import { showToast } from './toast.js';

/** Strings that read the same for a book's covers and an author's photos. */
const SHARED_STRINGS = {
    reasonHeading: _('Why are you replacing it?'),
    reasonWrong: _('Wrong cover'),
    reasonBetter: _('Better image'),
    reasonNotFront: _('Not the front cover'),
    reasonOther: _('Something else'),
    reasonNoteLabel: _('What’s wrong with the current cover?'),
    reasonChoose: _('Choose a reason'),
    images: _('Images'),
    upload: _('Upload'),
    uploadImage: _('Upload an image'),
    dropImage: _('Drop an image'),
    paste: _('Paste image'),
    pasteShortcut: _('or paste with %(shortcut)s'),
    errorClipboard: _('No image found on your clipboard.'),
    dropHere: _('Drop to upload'),
    current: _('Current'),
    sourceArchive: _('Internet Archive'),
    sourceWikidata: _('Wikimedia Commons'),
    sourceAmazon: _('Amazon'),
    kindCover: _('Cover'),
    kindTitlePage: _('Title page'),
    kindPhoto: _('Photo'),
    uploadedBy: _('Uploaded by %(name)s'),
    uploadedByShort: _('By %(name)s'),
    titleYou: _('Your upload'),
    detailSize: _('%(width)s × %(height)s px'),
    detailId: _('Image %(id)s'),
    remove: _('Remove'),
    removeLabel: _('Remove %(name)s'),
    undo: _('Undo'),
    undoLabel: _('Keep %(name)s'),
    errorTooMany: _('You can add up to %(max)s images at a time.'),
    // Functions of count; the plural form is picked by the page language's rules.
    statusAdd: count => ngettext('%(count)s new image will be added.', '%(count)s new images will be added.', count),
    statusRemove: count => ngettext('%(count)s image will be removed.', '%(count)s images will be removed.', count),
    cancel: _('Cancel'),
    save: _('Save'),
    loading: _('Loading images…'),
    errorLoad: _('The images couldn’t be loaded.'),
    retry: _('Try again'),
    errorType: _('Choose a JPG, GIF, PNG or WebP image.'),
    errorSize: _('Images must be 10 MB or smaller.'),
    errorTotalSize: _('New images can add up to 40 MB per save. Save these first, then add more.'),
    errorUpload: _('One of the images you added isn’t a JPG, GIF, PNG or WebP file.'),
    errorSave: _('Your changes couldn’t be saved. Try again.'),
    errorOffline: _('The connection dropped before your changes were saved. Check your connection and try again.'),
    errorBusy: _('Too many requests right now. Wait a minute, then try again.'),
    errorImageServer: _('The image server didn’t respond, so nothing was saved. Wait a few minutes and try again.'),
    errorUnavailable: _('Open Library didn’t respond. Wait a few minutes and try again.'),
    errorServer: _('Something went wrong on our side. Try again. If it keeps happening, please report it.'),
    errorSignedOut: _('You’ve been signed out. Sign in again, then save.'),
    errorGone: _('This record no longer exists. It may have been merged. Reload the page.'),
    errorNotAllowed: _('Your account can’t change images right now.'),
    errorBlocked: _('Our security filter blocked this save. Trying again won’t help, so please report it and include the details.'),
    copyDetails: _('Copy details'),
    detailsCopied: _('Details copied'),
    detailsShown: _('The details are shown below the message. Select them to copy.')
};

/** The strings that name the image: a book has covers, an author has photos. */
export const COVER_STRINGS = {
    ...SHARED_STRINGS,
    titleAdd: _('Add a cover'),
    titleChange: _('Change the cover'),
    currentHeading: _('Current cover'),
    newHeading: _('New cover'),
    pickLabelCurrent: _('%(name)s (current cover)'),
    titleUpload: _('Uploaded cover'),
    sourceEdition: _('Cover of an edition'),
    emptyHeading: _('Drop a cover image here'),
    emptyHint: _('A photo or scan of the front cover.'),
    scanNotSaved: _('The book page shows this scan, but it isn’t saved as the cover yet.'),
    smallImage: _('This image is small and may look blurry. Covers look best at least 500 px tall.'),
    statusNoCover: _('The book will have no cover.'),
    errorChanged: _('This book was changed while you were working on it. Reload the page and try again.'),
    guidelines: _('Cover guidelines'),
    saved: _('Cover updated'),
    scope: _('For this edition only: %(edition)s'),
    scopeBare: _('For this edition only'),
    next: _('Next'),
    back: _('Back'),
    confirmHeading: _('Is this the cover of this edition?'),
    confirmSave: _('Yes, save'),
    factTitle: _('Title'),
    factAuthors: count => ngettext('Author', 'Authors', count),
    factPublisher: _('Publisher'),
    factPublished: _('Published'),
    factFormat: _('Format'),
    factLanguage: _('Language')
};

export const PHOTO_STRINGS = {
    ...SHARED_STRINGS,
    titleAdd: _('Add a photo'),
    titleChange: _('Change the photo'),
    currentHeading: _('Current photo'),
    newHeading: _('New photo'),
    pickLabelCurrent: _('%(name)s (current photo)'),
    titleUpload: _('Uploaded photo'),
    emptyHeading: _('Drop a photo here'),
    emptyHint: '',
    smallImage: _('This image is small and may look blurry. Photos look best at least 500 px tall.'),
    statusNoCover: _('The author will have no photo.'),
    errorChanged: _('This author was changed while you were working on it. Reload the page and try again.'),
    guidelines: _('Image guidelines'),
    saved: _('Photo updated')
};

/** Why a cover is being replaced; the values match REPLACE_REASONS in plugins/upstream/covers.py. */
const REASONS = [
    { value: 'wrong', label: 'reasonWrong' },
    { value: 'better', label: 'reasonBetter' },
    { value: 'not_front', label: 'reasonNotFront' },
    { value: 'other', label: 'reasonOther' }
];

/** Matomo category for the dialog's funnel: Open, then Save (with its source and reason) or Close unsaved. */
const ANALYTICS = 'CoverManager';

const ACCEPT = '.jpg,.jpeg,.gif,.png,.webp,image/jpeg,image/gif,image/png,image/webp';
const IMAGE_TYPES = new Set(['image/jpeg', 'image/gif', 'image/png', 'image/webp']);
const MAX_BYTES = 10 * 1024 * 1024;
// Match MAX_UPLOADS and MAX_TOTAL_BYTES in openlibrary/fastapi/covers.py; every new file goes in the one Save request,
// which the proxy caps at 50 MB.
const MAX_UPLOADS = 10;
const MAX_TOTAL_BYTES = 40 * 1024 * 1024;
const NOTE_MAX = 200;
// How long the skeleton waits on suggestion thumbnails; one that answers later still joins the list.
const CHECK_WAIT_MS = 1500;
const CAN_READ_CLIPBOARD = typeof navigator !== 'undefined' && typeof navigator.clipboard?.read === 'function';
const PASTE_SHORTCUT = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘V' : 'Ctrl+V';
// The coverstore's L size fits in 500 × 500, so an image shorter than that is shown scaled up.
const MIN_LONG_SIDE = 500;

/**
 * The message for a failed save, and whether it asks the user to report it with the copied details.
 * Open Library answers in JSON; an error without it was sent by the proxy or the firewall in front.
 * @param {{ status?: number, fromApp?: boolean, network?: boolean }} failure - `network` when no response arrived.
 * @returns {{ key: string, report: boolean }}
 */
export function saveErrorMessage({ status, fromApp, network }) {
    if (network) return { key: 'errorOffline', report: false };
    if (status === 460 || (status === 403 && !fromApp)) return { key: 'errorBlocked', report: true };
    const keys = {
        400: 'errorChanged',
        401: 'errorSignedOut',
        403: 'errorNotAllowed',
        404: 'errorGone',
        413: 'errorTotalSize',
        415: 'errorUpload',
        429: 'errorBusy',
        500: 'errorServer',
        502: fromApp ? 'errorImageServer' : 'errorUnavailable',
        503: 'errorUnavailable',
        504: 'errorUnavailable'
    };
    const key = keys[status] ?? 'errorSave';
    return { key, report: key === 'errorServer' || key === 'errorSave' };
}

/**
 * What a user pastes into a bug report. Left in English: it is read by the people fixing the problem.
 * @param {{ status?: number, fromApp?: boolean, detail?: string, message?: string }} failure - No `status` for an error in the page itself.
 * @param {string} url - The address the save was sent to.
 * @param {Array<{ file: File, width?: number, height?: number }>} uploads
 */
export function saveErrorDetails(failure, url, uploads) {
    let origin = 'from Open Library';
    if (!failure.status) origin = `in the page: ${failure.message}`;
    else if (saveErrorMessage(failure).key === 'errorBlocked') origin = 'blocked before reaching Open Library';
    // An unhandled exception in the app also answers in plain text, so this can't say which side sent it.
    else if (!failure.fromApp) origin = 'not a JSON reply';
    const images = uploads.map(({ file, width, height }) => {
        const size = file.size >= 1024 * 1024 ? `${(file.size / 1024 / 1024).toFixed(1)} MB` : `${Math.round(file.size / 1024)} KB`;
        return [file.type.split('/')[1]?.toUpperCase() ?? '?', size, width ? `${width} × ${height} px` : ''].filter(Boolean).join(', ');
    });
    return [
        `Error ${failure.status ?? '(none)'} (${origin})`,
        `POST ${url}`,
        failure.detail ? `Server said: ${failure.detail}` : '',
        images.length ? `New images: ${images.join('; ')}` : 'New images: none',
        `Time: ${new Date().toISOString()}`,
        `Browser: ${navigator.userAgent}`
    ]
        .filter(Boolean)
        .join('\n');
}

/** An image's pixel size, read from the browser, or null when it can't be decoded. */
function imageSize(url) {
    return new Promise(resolve => {
        const img = new Image();
        img.onload = () => resolve(img.naturalWidth ? { width: img.naturalWidth, height: img.naturalHeight } : null);
        img.onerror = () => resolve(null);
        img.src = url;
    });
}

/**
 * Picks and manages the images for a book, work, or author: every image
 * attached to it, plus suggestions that are always listed (Internet Archive
 * scans, Amazon's cover for the ISBN, a Wikidata photo, a work's edition covers).
 *
 * Two slots sit side by side at the same size: the current image, and the one
 * Save will put in its place, beside a list of every image to pick from. Until
 * something is picked the New slot is the drop target. A record with no image
 * and nothing to suggest shows one wide drop zone instead. On an edition, the line under the title names it, and
 * making a new image its cover (an upload or a suggestion) leads to a second step (Next) that shows it beside the
 * edition's details and asks whether it is this edition's cover. When a book's own cover is being replaced, the
 * footer beside the final button asks why; answering is not required. Adding a spare image or removing an
 * old one never asks. New images are added by drop, paste, or
 * file picker; any attached image can be removed from the record, the current
 * one too, which leaves the record with no image. Nothing is saved, and no new
 * file leaves the browser, until Save.
 *
 * Lives inside an `<ol-dialog>`: it loads when the dialog opens, titles the
 * dialog for adding or changing, listens for pasted images while open, and
 * closes the dialog on Save or Cancel.
 *
 * @element ol-cover-manager
 *
 * @prop {String} docKey - The record whose images are managed, e.g. `/books/OL1M`.
 *     Attribute: `doc-key`.
 * @prop {String} guidelinesUrl - Link shown in the footer. Attribute: `guidelines-url`.
 *
 * @fires ol-cover-manager-save - The cover was saved. detail: { coverId: Number|null }, null when the record has no image left
 */
export class OlCoverManager extends LitElement {
    static properties = {
        docKey: { type: String, attribute: 'doc-key' },
        guidelinesUrl: { type: String, attribute: 'guidelines-url' },
        _data: { state: true },
        _loadState: { state: true },
        _reason: { state: true },
        _reasonNote: { state: true },
        _selected: { state: true },
        _removed: { state: true },
        _added: { state: true },
        _hidden: { state: true },
        _checked: { state: true },
        _saving: { state: true },
        _step: { state: true },
        _dragging: { state: true },
        _error: { state: true },
        // A failed save's bug-report text, offered by "Copy details"; shown in place when the clipboard refuses it.
        _errorDetails: { state: true },
        _showErrorDetails: { state: true },
        _detailsCopied: { state: true },
        _fileError: { state: true }
    };

    static styles = [
        menuRow,
        css`
            :host {
                display: block;
                font-family: var(--font-family-body);
                color: var(--color-text);
                text-align: start;
            }

            /* minmax(0, …): a long caption must not widen the column past the dialog. */
            .layout {
                display: grid;
                grid-template-columns: minmax(0, 1fr);
                gap: var(--spacing-xl);
            }

            /* --width-breakpoint-tablet */
            @media (min-width: 768px) {
                .layout {
                    grid-template-columns: minmax(260px, 2fr) minmax(0, 3fr);
                    align-items: start;
                }

                /* The two slots stay put while a long list scrolls past them. */
                .compare {
                    position: sticky;
                    top: 0;
                }
            }

            .overline {
                margin: 0 0 var(--spacing-sm);
                color: var(--color-text-secondary);
                font-size: var(--font-size-overline);
                font-weight: var(--font-weight-overline);
                letter-spacing: var(--letter-spacing-overline);
                text-transform: var(--text-transform-overline);
            }

            /* Current and New, always two equal columns, so the side never changes shape on a pick.
               A record with no image yet has only the New slot, in the first column. */
            .pair {
                display: grid;
                grid-template-columns: repeat(2, minmax(0, 1fr));
                gap: var(--spacing-lg);
                align-items: start;
            }

            .slot {
                min-width: 0;
            }

            .slot-frame {
                position: relative;
            }

            /* Both at the column's width: the comparison is two images at one size. */
            .slot-frame img {
                display: block;
                width: 100%;
                height: auto;
                border-radius: var(--border-radius-thumbnail);
                box-shadow: var(--box-shadow-cover);
            }

            /* The empty New slot marks where a drop lands and holds the Upload button. */
            .slot-empty {
                display: flex;
                flex-direction: column;
                align-items: center;
                justify-content: center;
                gap: var(--spacing-sm);
                width: 100%;
                aspect-ratio: 2 / 3;
                padding: var(--spacing-sm);
                border: var(--border-width-thick) dashed var(--color-border);
                border-radius: var(--border-radius-card);
                color: var(--color-text-secondary);
                font-size: var(--font-size-body-small);
                line-height: var(--line-height-meta);
                text-align: center;
                box-sizing: border-box;
            }

            .slot-empty p {
                margin: 0;
            }

            /* Shown over the New slot while a file is dragged anywhere over the dialog. */
            .drop-target {
                position: absolute;
                inset: 0;
                display: grid;
                place-items: center;
                padding: var(--spacing-sm);
                border: var(--border-width-thick) dashed var(--color-primary);
                border-radius: var(--border-radius-card);
                background: color-mix(in srgb, var(--color-primary-subtle) 92%, transparent);
                color: var(--color-primary);
                font-size: var(--font-size-body-medium);
                font-weight: var(--font-weight-medium);
                text-align: center;
                pointer-events: none;
            }

            .caption {
                display: flex;
                flex-direction: column;
                gap: var(--spacing-3xs);
                min-width: 0;
                margin-top: var(--spacing-sm);
                font-size: var(--font-size-body-small);
                line-height: var(--line-height-meta);
            }

            .title-short {
                display: none;
            }

            @media (max-width: 767px) {
                .title-long {
                    display: none;
                }

                .title-short {
                    display: inline;
                }
            }

            .caption .title {
                font-weight: var(--font-weight-medium);
                overflow-wrap: anywhere;
            }

            /* A slot is narrow: its details stack as lines rather than run on with dots. */
            .caption .meta {
                flex-direction: column;
                align-items: flex-start;
                gap: var(--spacing-3xs);
            }

            /* The list side: a heading, then one row per image. */
            .list-head {
                margin-bottom: var(--spacing-xs);
            }

            .list-head .overline {
                margin: 0;
            }

            .options {
                margin: 0;
                padding: 0;
                list-style: none;
            }

            .row {
                position: relative;
            }

            /* Repeated rows are split by the lightest rule, not boxed; the selected pill drops the rules around it. */
            .row + .row::before {
                content: '';
                position: absolute;
                inset-block-start: 0;
                inset-inline: var(--spacing-sm);
                border-top: var(--border-width-thin) solid var(--color-border-extra-subtle);
            }

            .row:has(:checked)::before,
            .row:has(:checked) + .row::before {
                display: none;
            }

            /* A menu row, flush with the column rather than inset in a panel. */
            .option {
                gap: var(--spacing-md);
                margin-inline: 0;
                padding: var(--spacing-sm);
                user-select: none;
            }

            /* The row wears the focus ring, not the radio inside it. */
            .option input:focus-visible {
                outline: none;
            }

            .option:has(:focus-visible) {
                outline: var(--focus-width) solid var(--color-focus-ring);
                outline-offset: -2px;
            }

            .option:has(:disabled) {
                background: none;
                cursor: default;
            }

            /* Room for Remove / Undo, which sits over the row's end. */
            .row.removable .option {
                padding-inline-end: calc(var(--spacing-md) + 64px);
            }

            .thumb {
                position: relative;
                flex: none;
                display: grid;
                place-items: center;
                width: 36px;
                height: 54px;
            }

            .thumb img {
                display: block;
                max-width: 100%;
                max-height: 100%;
                object-fit: contain;
                border-radius: var(--border-radius-thumbnail);
                box-shadow: var(--box-shadow-cover);
            }

            .removed .thumb img {
                opacity: 0.3;
            }

            .text {
                display: flex;
                flex-direction: column;
                gap: var(--spacing-3xs);
                min-width: 0;
            }

            .option .title {
                min-width: 0;
                overflow: hidden;
                font-size: var(--font-size-body-medium);
                line-height: var(--line-height-meta);
                white-space: nowrap;
                text-overflow: ellipsis;
            }

            .meta {
                display: flex;
                flex-wrap: wrap;
                align-items: center;
                gap: var(--spacing-xs);
                color: var(--color-text-secondary);
                font-size: var(--font-size-body-small);
                font-weight: var(--font-weight-regular);
                line-height: var(--line-height-meta);
            }

            /* A date or a size wraps as a whole, never "434 × 685" on one line and "px" on the next. */
            .meta .detail {
                white-space: nowrap;
            }

            /* Marks the record's current image in the list. */
            /* Above the title, so a long uploader name keeps the row's full width. */
            .tag {
                align-self: flex-start;
                padding: 0 var(--spacing-xs);
                border: var(--border-width-thin) solid var(--color-info-border);
                border-radius: var(--border-radius-badge);
                background: var(--color-info-bg);
                color: var(--color-info-fg);
                font-size: var(--font-size-label-small);
                font-weight: var(--font-weight-medium);
                line-height: var(--line-height-meta);
            }

            /* The selected row is already --color-primary-subtle, the tag's own fill. */
            .option:has(:checked) .tag {
                background: var(--color-info-bg-hover);
            }

            .option .meta > .detail + .detail::before {
                content: '·' / '';
                margin-inline-end: var(--spacing-xs);
            }

            /* Remove / Undo and the footer's reason link: quiet text links. */
            .text-action {
                padding: 0;
                border: 0;
                background: none;
                color: var(--color-link);
                font: inherit;
                text-decoration: underline;
                text-underline-offset: 2px;
                cursor: pointer;
            }

            .row .text-action {
                position: absolute;
                top: 50%;
                inset-inline-end: var(--spacing-md);
                transform: translateY(-50%);
                color: var(--color-text-secondary);
                font-size: var(--font-size-body-small);
            }

            .row .text-action.danger {
                color: var(--color-error-fg);
            }

            .text-action:focus-visible {
                outline: var(--focus-width) solid var(--color-focus-ring);
                outline-offset: 2px;
                border-radius: var(--border-radius-sm);
            }

            /* Touch gets a Paste button and its own hint; a mouse has Cmd/Ctrl+V and drag and drop. */
            .hint-pointer {
                display: none;
            }

            @media (hover: hover) and (pointer: fine) {
                .hint-touch,
                .paste {
                    display: none;
                }

                .hint-pointer {
                    display: revert;
                }

                .option:has(:disabled):hover {
                    background: none;
                }

                .text-action:hover {
                    text-decoration-thickness: 2px;
                }

                .row .text-action:not(.danger):hover {
                    color: var(--color-text);
                }

                /* One quiet Remove on the row under the pointer, not a red link on every row. */
                .row .text-action.danger {
                    opacity: 0;
                    color: var(--color-text-secondary);
                }

                .row:hover .text-action.danger,
                .row:focus-within .text-action.danger {
                    opacity: 1;
                }

                .row .text-action.danger:hover {
                    color: var(--color-error-fg);
                }
            }

            .slot-note {
                margin: var(--spacing-sm) 0 0;
                color: var(--color-text-secondary);
                font-size: var(--font-size-body-small);
                line-height: var(--line-height-meta);
            }

            .slot-note.error,
            .empty-hint.error {
                align-items: flex-start;
            }

            .error ol-icon {
                flex: none;
                margin-top: 1px;
            }

            .error {
                display: flex;
                align-items: center;
                gap: var(--spacing-xs);
                color: var(--color-error-fg);
                font-size: var(--font-size-body-small);
            }

            .footer {
                position: sticky;
                bottom: calc(-1 * var(--ol-dialog-padding, 0px));
                display: flex;
                flex-wrap: wrap;
                align-items: center;
                justify-content: space-between;
                gap: var(--spacing-md);
                margin: var(--spacing-xl) calc(-1 * var(--ol-dialog-padding, 0px)) calc(-1 * var(--ol-dialog-padding, 0px));
                padding: var(--spacing-lg) var(--ol-dialog-padding, 0px);
                border-top: var(--border-divider);
                background: var(--color-surface);
            }

            /* The footer's start: the replace question when it applies, then status or an error. */
            .footer-start {
                flex: 1 1 260px;
                display: flex;
                flex-direction: column;
                gap: var(--spacing-xs);
                min-width: 0;
            }

            .reason {
                display: flex;
                flex-wrap: wrap;
                align-items: center;
                gap: var(--spacing-xs) var(--spacing-sm);
            }

            .reason label {
                color: var(--color-text-secondary);
                font-size: var(--font-size-body-small);
                line-height: var(--line-height-meta);
            }

            .reason select,
            .reason input {
                min-width: 0;
                min-height: var(--control-height-small);
                padding: 0 var(--spacing-sm);
                border: var(--border-input);
                border-color: var(--color-input-border);
                border-radius: var(--border-radius-input);
                background-color: var(--color-surface);
                color: var(--color-text);
                font: inherit;
                font-size: var(--font-size-body-small);
                box-sizing: border-box;
            }

            @media (hover: hover) and (pointer: fine) {
                .reason :is(select, input):hover {
                    border-color: var(--color-border);
                }
            }

            .reason input {
                flex: 1 1 180px;
            }

            .reason :is(select, input):focus-visible {
                border-color: var(--color-border-focused);
                outline: var(--focus-width) solid var(--color-focus-ring);
                outline-offset: 0;
            }

            /* On a phone the question takes its own line above the buttons, at body-large (16px) so iOS doesn't zoom on focus. */
            @media (max-width: 767px) {
                .reason label {
                    flex-basis: 100%;
                }

                .reason select,
                .reason input {
                    min-height: var(--control-height-medium);
                    font-size: var(--font-size-body-large);
                }

                .reason input {
                    flex: 1 1 100%;
                }
            }

            .status {
                margin: 0;
                color: var(--color-text-secondary);
                font-size: var(--font-size-body-small);
                line-height: var(--line-height-body);
            }

            .status.error {
                align-items: flex-start;
                color: var(--color-error-fg);
            }

            .status .text-action {
                font-size: inherit;
            }

            .error-details {
                margin: var(--spacing-xs) 0 0;
                color: var(--color-text-secondary);
                font-family: var(--font-family-code);
                font-size: var(--font-size-body-small);
                line-height: var(--line-height-code);
                white-space: pre-wrap;
                overflow-wrap: anywhere;
                user-select: all;
            }

            .actions {
                display: flex;
                flex-wrap: wrap;
                align-items: center;
                justify-content: flex-end;
                gap: var(--spacing-sm) var(--spacing-lg);
                margin-inline-start: auto;
            }

            .actions a {
                color: var(--color-link);
                font-size: var(--font-size-body-small);
            }

            .buttons {
                display: flex;
                gap: var(--spacing-sm);
            }

            .scope {
                margin: calc(-1 * var(--spacing-sm)) 0 var(--spacing-xl);
                color: var(--color-text-secondary);
                font-size: var(--font-size-body-medium);
                line-height: var(--line-height-body);
            }

            .confirm {
                display: grid;
                grid-template-columns: minmax(0, 1fr);
                gap: var(--spacing-xl);
            }

            /* --width-breakpoint-tablet */
            @media (min-width: 768px) {
                .confirm {
                    grid-template-columns: 240px minmax(0, 1fr);
                    align-items: start;
                }
            }

            .confirm-cover img {
                display: block;
                width: 100%;
                max-width: 240px;
                height: auto;
                border-radius: var(--border-radius-thumbnail);
                box-shadow: var(--box-shadow-cover);
            }

            @media (max-width: 767px) {
                .confirm-cover img {
                    max-width: 160px;
                }
            }

            .confirm-heading {
                margin: 0 0 var(--spacing-md);
                color: var(--color-text-heading);
                font-size: var(--font-size-title-medium);
                font-weight: var(--font-weight-medium);
                line-height: var(--line-height-title);
                text-wrap: balance;
            }

            .confirm-heading:focus {
                outline: none;
            }

            .facts {
                margin: 0;
                font-size: var(--font-size-body-medium);
                line-height: var(--line-height-meta);
            }

            .fact {
                display: grid;
                grid-template-columns: 7em minmax(0, 1fr);
                gap: var(--spacing-md);
                padding-block: var(--spacing-sm);
                border-top: var(--border-width-thin) solid var(--color-border-extra-subtle);
            }

            .fact dt {
                color: var(--color-text-secondary);
            }

            .fact dd {
                margin: 0;
                font-weight: var(--font-weight-medium);
                overflow-wrap: anywhere;
            }

            .skeleton {
                background: var(--color-skeleton);
                animation: pulse var(--duration-slower) var(--ease-in-out-cubic) infinite alternate;
            }

            .skeleton-line {
                width: 40%;
                height: 12px;
                margin-bottom: var(--spacing-sm);
                border-radius: var(--border-radius-sm);
            }

            .skeleton-slot {
                aspect-ratio: 2 / 3;
                border-radius: var(--border-radius-thumbnail);
            }

            .skeleton-row {
                height: 70px;
                margin-bottom: var(--spacing-xs);
                border-radius: var(--border-radius-menu-row);
            }

            /* Drop, choose or paste: everything a record with no image can do, across the whole dialog. */
            .empty {
                display: flex;
                flex-direction: column;
                align-items: center;
                justify-content: center;
                gap: var(--spacing-sm);
                min-height: 320px;
                padding: var(--spacing-2xl) var(--spacing-lg);
                border: var(--border-width-thick) dashed var(--color-border);
                border-radius: var(--border-radius-card);
                color: var(--color-text-secondary);
                text-align: center;
                box-sizing: border-box;
            }

            .empty.dragging {
                border-color: var(--color-primary);
                background: var(--color-primary-subtle);
                color: var(--color-primary);
            }

            .empty p {
                margin: 0;
            }

            .empty-heading {
                color: var(--color-text);
                font-size: var(--font-size-title-medium);
                font-weight: var(--font-weight-medium);
            }

            .empty.dragging .empty-heading {
                color: var(--color-primary);
            }

            .empty-hint {
                max-width: 32em;
                font-size: var(--font-size-body-medium);
                line-height: var(--line-height-body);
                text-wrap: balance;
            }

            .empty .buttons {
                margin-top: var(--spacing-xs);
            }

            .empty-shortcut {
                font-size: var(--font-size-body-small);
            }

            .small-image {
                display: flex;
                align-items: flex-start;
                gap: var(--spacing-xs);
                margin: var(--spacing-sm) 0 0;
                padding: var(--spacing-xs) var(--spacing-sm);
                border-radius: var(--border-radius-card);
                background: var(--color-warning-bg);
                color: var(--color-warning-fg);
                font-size: var(--font-size-body-small);
                line-height: var(--line-height-meta);
            }

            .small-image ol-icon {
                flex: none;
                margin-top: 1px;
            }

            .load-error {
                display: grid;
                justify-items: center;
                gap: var(--spacing-md);
                padding: var(--spacing-3xl) var(--spacing-lg);
                text-align: center;
            }

            .load-error ol-icon {
                color: var(--color-error-fg);
            }

            .load-error p {
                margin: 0;
                font-size: var(--font-size-body-medium);
            }

            @keyframes pulse {
                to {
                    opacity: 0.5;
                }
            }

            @media (prefers-reduced-motion: reduce) {
                .skeleton {
                    animation: none;
                }
            }

            .visually-hidden {
                position: absolute;
                width: 1px;
                height: 1px;
                overflow: hidden;
                clip-path: inset(50%);
                white-space: nowrap;
            }
        `
    ];

    constructor() {
        super();
        this.docKey = '';
        this.guidelinesUrl = '/help/faq/editing#picture';
        this._data = null;
        this._loadState = 'idle';
        this._reason = null;
        this._reasonNote = '';
        this._selected = null;
        this._removed = new Set();
        this._added = [];
        this._hidden = new Set();
        this._checked = new Set();
        this._saving = false;
        this._step = 'pick';
        this._dragging = false;
        this._error = '';
        this._errorDetails = '';
        this._showErrorDetails = false;
        this._detailsCopied = false;
        this._fileError = '';
        this._dragDepth = 0;
        this._localCount = 0;
        this._dialog = null;
        this._onOpen = () => this.load();
        this._onClosed = e => {
            if (e.detail?.returnValue !== 'saved') this._trackClose();
            this._reset();
        };
        this._onPaste = e => this._handlePaste(e);
    }

    connectedCallback() {
        super.connectedCallback();
        this._dialog = this.closest('ol-dialog');
        if (this._dialog) {
            this._dialog.addEventListener('ol-open', this._onOpen);
            this._dialog.addEventListener('ol-after-close', this._onClosed);
            if (this._dialog.open) this.load();
        } else {
            this.load();
        }
        document.addEventListener('paste', this._onPaste);
        // The whole dialog body takes drops, not just the list: people aim at the cover.
        this.addEventListener('dragenter', this._onDragEnter);
        this.addEventListener('dragover', this._onDragOver);
        this.addEventListener('dragleave', this._onDragLeave);
        this.addEventListener('drop', this._onDrop);
    }

    disconnectedCallback() {
        super.disconnectedCallback();
        this.removeEventListener('dragenter', this._onDragEnter);
        this.removeEventListener('dragover', this._onDragOver);
        this.removeEventListener('dragleave', this._onDragLeave);
        this.removeEventListener('drop', this._onDrop);
        this._dialog?.removeEventListener('ol-open', this._onOpen);
        this._dialog?.removeEventListener('ol-after-close', this._onClosed);
        document.removeEventListener('paste', this._onPaste);
        this._reset();
    }

    get _isAuthor() {
        return this.docKey.startsWith('/authors/');
    }

    _t(key, vars) {
        return lookup(this._isAuthor ? PHOTO_STRINGS : COVER_STRINGS, key, vars);
    }

    get _endpoint() {
        return this._isAuthor ? `${this.docKey}/photos` : `${this.docKey}/covers`;
    }

    /** Fetch the record's images and start a fresh session. */
    async load() {
        if (!this.docKey) return;
        this._reset();
        this._loadState = 'loading';
        try {
            const response = await fetch(`${this._endpoint}.json`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
            if (!response.ok) throw new Error(response.statusText);
            const data = await response.json();
            this._data = data;
            this._selected = data.current ?? data.suggested ?? null;
            if (this._dialog) this._dialog.label = this._t(data.current ? 'titleChange' : 'titleAdd');
            await this._checkSuggestions(data);
            if (this._data !== data) return;
            this._loadState = 'ready';
            trackEvent(ANALYTICS, 'Open', this._openKind);
        } catch {
            this._loadState = 'error';
        }
    }

    /** A suggestion's image may not exist (no Amazon cover, no title page), so it isn't listed until its thumbnail loads.
        Every scan has a cover page, so that one is listed at once. */
    _needsCheck(item) {
        return Boolean(item.suggestion) && item.kind !== 'archive_cover' && item.id !== this._data?.current;
    }

    /** Loads suggestion thumbnails behind the skeleton, so a missing one never flashes into the list and out again. */
    async _checkSuggestions(data) {
        const checks = data.items
            .filter(item => this._needsCheck(item))
            .map(item =>
                new Promise(resolve => {
                    const img = new Image();
                    // Amazon answers a 1x1 GIF when it has no cover for the ISBN.
                    img.onload = () => {
                        // Amazon's thumbnail is the file a save copies in, so its size is the cover's.
                        if (item.kind === 'amazon') Object.assign(item, { width: img.naturalWidth, height: img.naturalHeight });
                        resolve(img.naturalWidth >= 10);
                    };
                    img.onerror = () => resolve(false);
                    img.src = item.thumb;
                }).then(ok => {
                    if (ok && this._data === data) this._checked = new Set(this._checked).add(item.id);
                })
            );
        await Promise.race([Promise.all(checks), new Promise(resolve => setTimeout(resolve, CHECK_WAIT_MS))]);
    }

    /** What the dialog opened on: a photo, a cover to change, a scan shown in place of a cover, or nothing. */
    get _openKind() {
        if (this._isAuthor) return 'photo';
        if (this._hasOwnImage) return 'change';
        return this._isFallback ? 'fallback' : 'add';
    }

    /** Where the saved cover came from: a suggestion's kind, a fresh upload and how it was added, another attached image, no change of cover, or none left. */
    _saveSource(selected) {
        if (!selected) return 'none';
        if (selected.kind !== 'upload') return selected.kind;
        if (selected.session) return `upload-${selected.via}`;
        return selected.id === this._data.current ? 'unchanged' : 'existing';
    }

    /** Closed without saving: untouched, stopped at the question, or left other changes unsaved. */
    _trackClose() {
        if (this._loadState !== 'ready') return;
        let label = 'unsaved';
        if (!this._isDirty) label = 'untouched';
        else if (this._step === 'confirm') label = 'confirm-pending';
        else if (this._needsReason && !this._reasonComplete) label = 'reason-pending';
        trackEvent(ANALYTICS, 'Close', label);
    }

    _reset() {
        for (const item of this._added) {
            if (item.objectUrl) URL.revokeObjectURL(item.objectUrl);
        }
        this._added = [];
        this._removed = new Set();
        this._hidden = new Set();
        this._checked = new Set();
        this._reason = null;
        this._reasonNote = '';
        this._error = '';
        this._errorDetails = '';
        this._showErrorDetails = false;
        this._detailsCopied = false;
        this._fileError = '';
        this._saving = false;
        this._step = 'pick';
        this._dragging = false;
        this._dragDepth = 0;
    }

    get _hasOwnImage() {
        return Boolean(this._data?.current);
    }

    /** The record has no image of its own, and the page shows a scan in its place. */
    get _isFallback() {
        return Boolean(this._data?.suggested);
    }

    /** Replacing a book's own cover asks why, as an optional question; adding a first cover or changing an author photo doesn't. */
    get _needsReason() {
        return this._hasOwnImage && !this._isAuthor && this._selected !== null && this._selected !== this._data.current;
    }

    /**
     * Making a new image an edition's cover (an upload, or a suggestion not yet on the record) asks, on a second step,
     * whether it is this edition's. Picking an image the record already has, or removing one, doesn't.
     */
    get _needsConfirm() {
        if (!this._data?.edition || this._selected === null || this._selected === this._data.current) return false;
        const picked = this._items.find(item => item.id === this._selected);
        return Boolean(picked) && !picked.image_id;
    }

    async _toConfirm() {
        if (!this._canSave) return;
        this._error = '';
        this._step = 'confirm';
        await this.updateComplete;
        this.shadowRoot.querySelector('.confirm-heading')?.focus();
    }

    async _backToPick() {
        trackEvent(ANALYTICS, 'Back');
        this._error = '';
        this._step = 'pick';
        await this.updateComplete;
        this.shadowRoot.querySelector('.footer ol-button[variant="primary"]')?.focus();
    }

    get _reasonComplete() {
        return Boolean(this._reason) && (this._reason !== 'other' || this._reasonNote.trim() !== '');
    }

    /** Session uploads first, after the suggestions; then what the record already has. */
    get _items() {
        const items = this._data?.items ?? [];
        const suggested = items.filter(item => item.kind !== 'upload');
        const uploads = items.filter(item => item.kind === 'upload');
        return [...suggested, ...this._added, ...uploads].filter(item => !this._hidden.has(item.id) && (!this._needsCheck(item) || this._checked.has(item.id)));
    }

    get _removedIds() {
        return (this._data?.items ?? []).filter(item => item.image_id && this._removed.has(item.id)).map(item => item.image_id);
    }

    get _isDirty() {
        return Boolean(this._data) && (this._selected !== this._data.current || this._removedIds.length > 0 || this._added.length > 0);
    }

    get _canSave() {
        return this._isDirty;
    }

    _isOpen() {
        return this._dialog ? this._dialog.open : this.isConnected;
    }

    _accepting() {
        return this._loadState === 'ready' && this._step === 'pick';
    }

    async _setReason(value) {
        this._reason = value;
        await this.updateComplete;
        if (value === 'other') this.shadowRoot.querySelector('.reason .note')?.focus();
    }

    _openPicker() {
        this.shadowRoot.querySelector('input[type="file"]')?.click();
    }

    _onFileInput(e) {
        this._addFiles([...e.target.files], 'picker');
        e.target.value = '';
    }

    /** Touch devices have no paste shortcut, so the Paste button reads the clipboard directly. */
    async _pasteFromClipboard() {
        this._fileError = '';
        const files = [];
        try {
            for (const item of await navigator.clipboard.read()) {
                const type = item.types.find(t => IMAGE_TYPES.has(t));
                if (type) files.push(new File([await item.getType(type)], 'pasted', { type }));
            }
        } catch {
            // Permission denied or nothing readable: same message as an empty clipboard.
        }
        if (files.length) this._addFiles(files, 'paste-button');
        else this._fileError = this._t('errorClipboard');
    }

    _handlePaste(e) {
        if (!this._isOpen() || !this._accepting()) return;
        const files = [...(e.clipboardData?.files ?? [])].filter(file => file.type.startsWith('image/'));
        if (!files.length) return;
        e.preventDefault();
        this._addFiles(files, 'paste');
    }

    _hasFiles(e) {
        return [...(e.dataTransfer?.types ?? [])].includes('Files');
    }

    _onDragEnter(e) {
        if (!this._hasFiles(e) || !this._accepting()) return;
        e.preventDefault();
        this._dragDepth += 1;
        this._dragging = true;
    }

    _onDragOver(e) {
        if (!this._hasFiles(e) || !this._accepting()) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = 'copy';
    }

    _onDragLeave(e) {
        if (!this._hasFiles(e)) return;
        this._dragDepth = Math.max(0, this._dragDepth - 1);
        if (this._dragDepth === 0) this._dragging = false;
    }

    _onDrop(e) {
        if (!this._hasFiles(e) || !this._accepting()) return;
        e.preventDefault();
        this._dragDepth = 0;
        this._dragging = false;
        this._addFiles([...e.dataTransfer.files], 'drop');
    }

    /** @param {'picker' | 'drop' | 'paste' | 'paste-button'} via - How the files arrived; a save reports it. */
    _addFiles(files, via = 'picker') {
        this._fileError = '';
        for (const file of files) {
            if (!IMAGE_TYPES.has(file.type)) {
                this._fileError = this._t('errorType');
                continue;
            }
            if (file.size > MAX_BYTES) {
                this._fileError = this._t('errorSize');
                continue;
            }
            if (this._added.length >= MAX_UPLOADS) {
                this._fileError = this._t('errorTooMany', { max: MAX_UPLOADS });
                break;
            }
            if (this._added.reduce((total, item) => total + item.file.size, file.size) > MAX_TOTAL_BYTES) {
                this._fileError = this._t('errorTotalSize');
                break;
            }
            this._addLocal(file, via);
        }
    }

    /** A new file stays in the browser until Save sends it, so closing the dialog leaves nothing in the coverstore. */
    _addLocal(file, via) {
        this._localCount += 1;
        const objectUrl = URL.createObjectURL(file);
        const item = { id: `local:${this._localCount}`, kind: 'upload', session: true, via, file, thumb: objectUrl, preview: objectUrl, objectUrl };
        const selectedBefore = this._selected;
        this._added = [item, ...this._added];
        this._selected = item.id;
        imageSize(objectUrl).then(size => {
            if (!this._added.includes(item)) return;
            if (size) {
                this._added = this._added.map(added => (added === item ? { ...item, ...size } : added));
                return;
            }
            // The browser can't decode it, so the server wouldn't take it either.
            URL.revokeObjectURL(objectUrl);
            this._added = this._added.filter(added => added !== item);
            if (this._selected === item.id) this._selected = selectedBefore;
            this._fileError = this._t('errorType');
        });
    }

    _select(item) {
        if (this._removed.has(item.id)) return;
        this._selected = item.id;
    }

    /** A new file is dropped outright; an attached image is marked, so Undo can keep it. */
    _remove(item) {
        if (item.session) {
            URL.revokeObjectURL(item.objectUrl);
            this._added = this._added.filter(added => added.id !== item.id);
        } else {
            this._removed = new Set(this._removed).add(item.id);
        }
        if (this._selected === item.id) this._selected = this._fallbackSelection();
    }

    _undoRemove(item) {
        const removed = new Set(this._removed);
        removed.delete(item.id);
        this._removed = removed;
        if (this._selected === null) this._selected = this._fallbackSelection();
    }

    /** After the picked image is removed: the current cover (or the suggested scan) if it stays, else the first image left, else none (no cover). */
    _fallbackSelection() {
        const left = this._items.filter(item => !this._removed.has(item.id));
        const current = left.find(item => item.id === (this._data.current ?? this._data.suggested));
        return (current ?? left.find(item => item.image_id || item.session))?.id ?? null;
    }

    _hide(item) {
        // A scan page that doesn't exist (many items have no title page) 404s; drop its row.
        // Only suggestions not copied in yet: an image with an id is on the record and must stay removable.
        if (item.kind === 'upload' || item.image_id || item.id === this._selected) return;
        this._hidden = new Set(this._hidden).add(item.id);
    }

    async _save() {
        const selected = this._items.find(item => item.id === this._selected);
        if (!this._canSave || this._saving || (this._selected !== null && !selected)) return;
        this._saving = true;
        this._error = '';
        this._errorDetails = '';
        this._showErrorDetails = false;
        this._detailsCopied = false;
        const uploads = this._added;
        const url = `${this._endpoint}.json`;
        // A new file is picked by its place among the files sent, an image the record has by id, a suggestion by name.
        // With no selection the first image left becomes the cover, if there is one.
        let selection = {};
        if (selected?.session) selection = { upload: uploads.indexOf(selected) };
        else if (selected?.image_id) selection = { image_id: selected.image_id };
        else if (selected) selection = { suggestion: selected.suggestion };
        // The reason is optional; a note only goes with "Something else".
        const asked = this._needsReason;
        const note = this._reason === 'other' ? this._reasonNote.trim() : '';
        const reason = asked && this._reason ? { reason: this._reason, ...(note ? { reason_note: note } : {}) } : {};
        try {
            const body = new FormData();
            for (const [name, value] of Object.entries({ ...selection, ...reason })) body.append(name, value);
            for (const id of this._removedIds) body.append('removed', id);
            // Send a neutral name: the firewall rejects some real ones (apostrophes, #13286), and the server only checks the extension.
            for (const { file } of uploads) body.append('files', file, `image.${file.type === 'image/jpeg' ? 'jpg' : file.type.split('/')[1]}`);
            const response = await fetch(url, {
                method: 'POST',
                credentials: 'same-origin',
                headers: { Accept: 'application/json' },
                body
            }).catch(error => {
                throw Object.assign(error, { network: true });
            });
            if (!response.ok) {
                const fromApp = Boolean(response.headers?.get('content-type')?.includes('application/json'));
                const detail = fromApp ? (await response.json().catch(() => null))?.detail : undefined;
                throw Object.assign(new Error(response.statusText), {
                    status: response.status,
                    fromApp,
                    detail: typeof detail === 'string' ? detail : detail && JSON.stringify(detail)
                });
            }
            const { cover_id: coverId } = await response.json();
            trackEvent(ANALYTICS, 'Save', this._saveSource(selected));
            // The question is optional, so count how often it is skipped.
            if (asked) trackEvent(ANALYTICS, 'Reason', reason.reason ?? 'skipped');
            this.dispatchEvent(
                new CustomEvent('ol-cover-manager-save', {
                    detail: { coverId },
                    bubbles: true,
                    composed: true
                })
            );
            this._dialog?.close('saved');
            showToast(this._t('saved'), { type: 'success' });
        } catch (e) {
            // The label tells firewall blocks ("403-proxy", "460-proxy") from the app's own errors.
            let label = e.network ? 'network' : 'page';
            if (e.status) label = `${e.status}${e.fromApp ? '' : '-proxy'}`;
            trackEvent(ANALYTICS, 'SaveError', label);
            const { key, report } = saveErrorMessage(e);
            this._error = this._t(key);
            if (report) this._errorDetails = saveErrorDetails(e, url, uploads);
        } finally {
            this._saving = false;
        }
    }

    _cancel() {
        if (this._dialog) this._dialog.close();
        else this.load();
    }

    /**
     * The title says where the image came from. `details` (date, size) show under Current and New, where two images are compared;
     * `row` is the one line in the list that tells similar images apart, so size, which only matters side by side, stays out of it.
     */
    _describe(item) {
        switch (item.kind) {
            case 'archive_cover':
                return { title: this._t('sourceArchive'), kind: this._t('kindCover'), details: [], row: [this._t('kindCover')] };
            case 'archive_title':
                return { title: this._t('sourceArchive'), kind: this._t('kindTitlePage'), details: [], row: [this._t('kindTitlePage')] };
            case 'amazon': {
                const size = this._size(item);
                return { title: this._t('sourceAmazon'), details: [size].filter(Boolean), row: [size].filter(Boolean) };
            }
            case 'wikidata':
                return { title: this._t('sourceWikidata'), kind: this._t('kindPhoto'), details: [], row: [] };
            case 'edition':
                return { title: this._t('sourceEdition'), details: item.details ?? [], row: item.details ?? [] };
            default: {
                const size = this._size(item);
                if (item.session) return { title: this._t('titleYou'), details: [size].filter(Boolean), row: [size].filter(Boolean) };
                const uploader = item.added_by?.name;
                // With no uploader or size on file, the id still tells two images apart.
                const details = [size || (uploader ? '' : this._t('detailId', { id: item.image_id }))].filter(Boolean);
                return {
                    title: uploader ? this._t('uploadedBy', { name: uploader }) : this._t('titleUpload'),
                    shortTitle: uploader ? this._t('uploadedByShort', { name: uploader }) : '',
                    details,
                    row: details
                };
            }
        }
    }

    /** "1,080 × 1,645 px", or '' when the size isn't known. */
    _size(item) {
        if (!item.width || !item.height) return '';
        const number = new Intl.NumberFormat(document.documentElement.lang || 'en');
        return this._t('detailSize', { width: number.format(item.width), height: number.format(item.height) });
    }

    _name({ title, kind, details }) {
        return [title, kind, ...details].filter(Boolean).join(', ');
    }

    _renderMeta({ details }) {
        if (!details.length) return nothing;
        return html`<span class="meta">${details.map(d => html`<span class="detail">${d}</span>`)}</span>`;
    }

    /** The image picked to be the cover: the selection, or the current cover while a selection is settling. */
    get _shown() {
        const items = this._items;
        return items.find(item => item.id === this._selected) ?? items.find(item => item.id === this._data?.current);
    }

    _renderCaption(item) {
        const description = this._describe(item);
        return html`<div class="caption"><span class="title">${this._renderTitle(description)}</span>${this._renderMeta(description)}</div>`;
    }

    /** The title, with a shorter wording swapped in on a phone when there is one. */
    _renderTitle({ title, shortTitle }) {
        if (!shortTitle) return title;
        return html`<span class="title-long">${title}</span><span class="title-short">${shortTitle}</span>`;
    }

    /** Current and New at one size. The New slot is empty, and the way to upload, until something is picked. */
    _renderCompare(current, picked) {
        return html`<section class="compare">
            <div class="pair">
                ${
                    current
                        ? html`<div class="slot current">
                              <h3 class="overline">${this._t('currentHeading')}</h3>
                              <div class="slot-frame"><img src=${current.preview ?? current.thumb} alt="" /></div>
                              ${this._renderCaption(current)}
                          </div>`
                        : nothing
                }
                <div class="slot new">
                    <h3 class="overline">${this._t('newHeading')}</h3>
                    <div class="slot-frame">
                        ${
                            picked
                                ? html`<img src=${picked.preview ?? picked.thumb} alt="" />`
                                : html`<div class="slot-empty">
                                      <p class="hint-pointer">${this._t('dropImage')}<br />${this._t('pasteShortcut', { shortcut: PASTE_SHORTCUT })}</p>
                                      <ol-button variant="secondary" size="small" @click=${this._openPicker}>
                                          <ol-icon slot="icon-start" name="upload"></ol-icon>${this._t('upload')}
                                      </ol-button>
                                      ${this._renderPasteButton('small')}
                                  </div>`
                        }
                        ${this._dragging ? html`<div class="drop-target">${this._t('dropHere')}</div>` : nothing}
                    </div>
                    ${picked ? this._renderCaption(picked) : nothing}
                    ${
                        picked && this._isSmall(picked)
                            ? html`<p class="small-image"><ol-icon name="triangle-alert" size="sm"></ol-icon><span>${this._t('smallImage')}</span></p>`
                            : nothing
                    }
                    ${this._renderSlotNote(picked)}
                </div>
            </div>
        </section>`;
    }

    /** Under the New slot: why the last file was turned away (the size and format limits show only then), or that the suggested scan isn't saved yet. */
    _renderSlotNote(picked) {
        if (!this._fileError) {
            return picked && picked.id === this._data.suggested ? html`<p class="slot-note">${this._t('scanNotSaved')}</p>` : nothing;
        }
        return html`<p class="slot-note error" role="alert"><ol-icon name="triangle-alert" size="sm"></ol-icon>${this._fileError}</p>`;
    }

    /** Touch has no paste shortcut, so it gets a button that reads the clipboard. */
    _renderPasteButton(size) {
        if (!CAN_READ_CLIPBOARD) return nothing;
        return html`<ol-button class="paste" variant="secondary" size=${size ?? 'medium'} @click=${this._pasteFromClipboard}>${this._t('paste')}</ol-button>`;
    }

    /** Why the book's own cover is being replaced: a select in the footer, beside Save. "Something else" opens a short note. */
    _renderReason() {
        const noteLabel = this._t('reasonNoteLabel');
        return html`<div class="reason">
            <label for="reason">${this._t('reasonHeading')}</label>
            <select id="reason" @change=${e => this._setReason(e.target.value || null)}>
                <option value="" ?selected=${!this._reason}>${this._t('reasonChoose')}</option>
                ${REASONS.map(({ value, label }) => html`<option value=${value} ?selected=${this._reason === value}>${this._t(label)}</option>`)}
            </select>
            ${
                this._reason === 'other'
                    ? html`<input
                          class="note"
                          type="text"
                          maxlength=${NOTE_MAX}
                          aria-label=${noteLabel}
                          placeholder=${noteLabel}
                          .value=${this._reasonNote}
                          @input=${e => (this._reasonNote = e.target.value)}
                          @keydown=${e => e.key === 'Enter' && this._save()}
                      />`
                    : nothing
            }
        </div>`;
    }

    /** A known size whose long side is under what the book page shows. */
    _isSmall(item) {
        return Boolean(item.width && item.height) && Math.max(item.width, item.height) < MIN_LONG_SIDE;
    }

    /** One row: a radio, the thumbnail, where the image came from, and Remove or Undo at the end. */
    _renderRow(item) {
        const description = this._describe(item);
        const name = this._name(description);
        const selected = item.id === this._selected;
        const isCurrent = item.id === this._data.current;
        const removed = this._removed.has(item.id);
        // Any attached image or new file can go, the current cover too; suggestions not yet copied in stay listed.
        const canRemove = Boolean(item.image_id || item.session);
        const label = isCurrent ? this._t('pickLabelCurrent', { name }) : name;

        return html`<li class="row ${removed ? 'removed' : ''} ${canRemove || removed ? 'removable' : ''}">
            <label class="option menu-row">
                <input type="radio" name="image" aria-label=${label} .checked=${selected} ?disabled=${removed} @change=${() => this._select(item)} />
                <span class="thumb">
                    <img src=${item.thumb} alt="" loading="lazy" @error=${() => this._hide(item)} />
                </span>
                <span class="text" aria-hidden="true">
                    ${isCurrent ? html`<span class="tag">${this._t('current')}</span>` : nothing}
                    <span class="title" title=${description.title}>${this._renderTitle(description)}</span>
                    ${this._renderMeta({ details: description.row })}
                </span>
            </label>
            ${
                // One button for both, so the focused node survives the swap.
                canRemove || removed
                    ? html`<button
                          type="button"
                          class="text-action ${removed ? '' : 'danger'}"
                          aria-label=${this._t(removed ? 'undoLabel' : 'removeLabel', { name })}
                          @click=${() => (removed ? this._undoRemove(item) : this._remove(item))}
                      >
                          ${this._t(removed ? 'undo' : 'remove')}
                      </button>`
                    : nothing
            }
        </li>`;
    }

    _renderList() {
        return html`<div class="panel">
            <div class="list-head"><h3 class="overline" id="images-heading">${this._t('images')}</h3></div>
            <div role="radiogroup" aria-labelledby="images-heading">
                <ul class="options">
                    ${repeat(
                        this._items,
                        item => item.id,
                        item => this._renderRow(item)
                    )}
                </ul>
            </div>
        </div>`;
    }

    _renderStatus() {
        if (!this._isDirty) return '';
        const parts = [];
        const newUploads = this._added.filter(item => item.id !== this._selected).length;
        if (newUploads) parts.push(this._t('statusAdd', { count: newUploads }));
        const removed = this._removedIds.length;
        if (removed) parts.push(this._t('statusRemove', { count: removed }));
        if (this._selected === null) parts.push(this._t('statusNoCover'));
        return parts.join(' ');
    }

    /**
     * Errors sit in the footer, beside the button that caused them, where the sticky footer can't cover them.
     * With nothing to pick yet (`empty`), the footer has no Save: the empty state's own button is the one action.
     */
    _renderFooter(empty = false) {
        let status;
        if (this._error) {
            // The alert holds only the message: inside it, the button's label change would re-read the whole error.
            status = html`<p class="status error">
                    <ol-icon name="triangle-alert" size="sm"></ol-icon>
                    <span
                        ><span role="alert">${this._error}</span> ${
                            this._errorDetails
                                ? html`<button type="button" class="text-action" @click=${this._copyErrorDetails}>
                                      ${this._t(this._detailsCopied ? 'detailsCopied' : 'copyDetails')}
                                  </button>`
                                : nothing
                        }</span
                    >
                </p>
                ${this._errorDetails ? html`<span class="visually-hidden" role="status">${this._detailsAnnouncement()}</span>` : nothing}
                ${this._showErrorDetails ? html`<pre class="error-details">${this._errorDetails}</pre>` : nothing}`;
        } else status = html`<p class="status" aria-live="polite">${empty ? nothing : this._renderStatus()}</p>`;
        const confirming = this._step === 'confirm';
        let primary = nothing;
        if (confirming) {
            primary = html`<ol-button variant="primary" ?loading=${this._saving} @click=${this._save}>${this._t('confirmSave')}</ol-button>`;
        } else if (!empty && this._needsConfirm) {
            primary = html`<ol-button variant="primary" @click=${this._toConfirm}>${this._t('next')}</ol-button>`;
        } else if (!empty) {
            primary = html`<ol-button variant="primary" ?disabled=${!this._canSave} ?loading=${this._saving} @click=${this._save}
                >${this._t('save')}</ol-button
            >`;
        }
        return html`<div class="footer">
            <div class="footer-start">${this._needsReason && (confirming || !this._needsConfirm) ? this._renderReason() : nothing} ${status}</div>
            <div class="actions">
                <a href=${this.guidelinesUrl} target="_blank" rel="noopener">${this._t('guidelines')}</a>
                <div class="buttons">
                    ${
                        confirming
                            ? html`<ol-button variant="secondary" @click=${this._backToPick}>${this._t('back')}</ol-button>`
                            : html`<ol-button variant="secondary" @click=${this._cancel}>${this._t('cancel')}</ol-button>`
                    }
                    ${primary}
                </div>
            </div>
        </div>`;
    }

    /** Under the dialog's title: which edition the cover is for, by what tells it apart from the work's others. */
    _renderScope() {
        const edition = this._data?.edition;
        if (!edition) return nothing;
        const line = [edition.publishers.join(', '), edition.year, edition.format].filter(Boolean).join(' · ');
        return html`<p class="scope">${line ? this._t('scope', { edition: line }) : this._t('scopeBare')}</p>`;
    }

    /** The second step for an edition: the picked cover, large, beside the edition it is for. */
    _renderConfirm(picked) {
        const edition = this._data.edition;
        const facts = [
            [this._t('factTitle'), edition.title],
            [this._t('factAuthors', { count: edition.authors.length }), edition.authors.join(', ')],
            [this._t('factPublisher'), edition.publishers.join(', ')],
            [this._t('factPublished'), edition.year],
            [this._t('factFormat'), edition.format],
            [this._t('factLanguage'), edition.languages.join(', ')]
        ].filter(([, value]) => value);
        return html`<div class="confirm">
            <div class="confirm-cover"><img src=${picked.preview ?? picked.thumb} alt="" /></div>
            <div class="confirm-body">
                <h3 class="confirm-heading" tabindex="-1">${this._t('confirmHeading')}</h3>
                <dl class="facts">
                    ${facts.map(
                        ([label, value]) =>
                            html`<div class="fact">
                                <dt>${label}</dt>
                                <dd>${value}</dd>
                            </div>`
                    )}
                </dl>
            </div>
        </div>`;
    }

    /** Read out by the status region: the link's new label and the details block appear without moving focus. */
    _detailsAnnouncement() {
        if (this._detailsCopied) return this._t('detailsCopied');
        return this._showErrorDetails ? this._t('detailsShown') : '';
    }

    /**
     * Confirmed on the link itself: a toast would sit under the modal dialog.
     * Without clipboard access (an insecure origin, a denied permission) the details are shown for the user to select.
     */
    async _copyErrorDetails() {
        try {
            await navigator.clipboard.writeText(this._errorDetails);
            this._detailsCopied = true;
        } catch {
            this._showErrorDetails = true;
        }
    }

    /** A record with no image and nothing to suggest: one wide drop zone in place of the slots and the list. */
    _renderEmpty() {
        return html`<div class="empty ${this._dragging ? 'dragging' : ''}">
            <ol-icon name="image" size="lg"></ol-icon>
            <p class="empty-heading">${this._t('emptyHeading')}</p>
            ${
                this._fileError
                    ? html`<p class="empty-hint error" role="alert"><ol-icon name="triangle-alert" size="sm"></ol-icon>${this._fileError}</p>`
                    : this._t('emptyHint') && html`<p class="empty-hint">${this._t('emptyHint')}</p>`
            }
            <div class="buttons">
                <ol-button variant="primary" @click=${this._openPicker}><ol-icon slot="icon-start" name="upload"></ol-icon>${this._t('uploadImage')}</ol-button>
                ${this._renderPasteButton()}
            </div>
            <p class="empty-shortcut hint-pointer">${this._t('pasteShortcut', { shortcut: PASTE_SHORTCUT })}</p>
        </div>`;
    }

    render() {
        if (this._loadState === 'error') {
            return html`<div class="load-error" role="alert">
                <ol-icon name="triangle-alert"></ol-icon>
                <p>${this._t('errorLoad')}</p>
                <div class="buttons">
                    <ol-button variant="secondary" @click=${this._cancel}>${this._t('cancel')}</ol-button>
                    <ol-button variant="primary" @click=${() => this.load()}>${this._t('retry')}</ol-button>
                </div>
            </div>`;
        }

        // Shaped like the loaded dialog (two slots, then a few rows), so nothing jumps when it arrives.
        if (this._loadState !== 'ready') {
            return html`<div class="layout loading" aria-busy="true" aria-label=${this._t('loading')}>
                <div class="pair">
                    ${[0, 1].map(
                        () =>
                            html`<div>
                                <div class="skeleton skeleton-line"></div>
                                <div class="skeleton skeleton-slot"></div>
                            </div>`
                    )}
                </div>
                <div class="panel">
                    <div class="skeleton skeleton-line"></div>
                    ${[0, 1, 2, 3].map(() => html`<div class="skeleton skeleton-row"></div>`)}
                </div>
            </div>`;
        }

        const input = html`<input
            class="visually-hidden"
            type="file"
            accept=${ACCEPT}
            multiple
            tabindex="-1"
            aria-hidden="true"
            @change=${this._onFileInput}
        />`;
        const items = this._items;
        if (!items.length) return html`${this._renderScope()} ${this._renderEmpty()} ${input} ${this._renderFooter(true)}`;

        const shown = this._shown;
        const current = items.find(item => item.id === this._data.current);
        const picked = shown && shown !== current ? shown : null;
        if (this._step === 'confirm' && picked) return html`${this._renderConfirm(picked)} ${this._renderFooter()}`;
        return html`
            ${this._renderScope()}
            <div class="layout">${this._renderCompare(current, picked)} ${this._renderList()}</div>
            ${input} ${this._renderFooter()}
        `;
    }
}

customElements.define('ol-cover-manager', OlCoverManager);
