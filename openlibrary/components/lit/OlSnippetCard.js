import { LitElement, css, html, nothing } from 'lit';
import { _ } from '../../plugins/openlibrary/js/i18n.js';
import './OLButton.js';
import './OlIcon.js';

/**
 * A shared snippet: the highlighted book page, linked to where it was shared
 * from, with a bar under it naming the book.
 *
 * The bar appears once `book-href` is set, so a card can render its page
 * first and gain the book when a lookup resolves it. The book's cover rises
 * out of the bar over the bottom of the page image.
 *
 * Shelving is the `actions` slot's business, not the card's: put an
 * <ol-shelf-button> there. Slotted, it stays in the page's DOM, where
 * book-state.js finds and hydrates it.
 *
 * @element ol-snippet-card
 *
 * @prop {String} src - The highlighted page image URL
 * @prop {String} href - Where the snippet was shared from; the image links there, in a new tab
 * @prop {String} bookTitle - The book's title, also the image's alt text. Named `book-title`
 *     because a `title` attribute would draw a native tooltip over the whole card
 * @prop {String} bookHref - The book's page. Setting it shows the bar
 * @prop {String} coverSrc - The book's cover image URL; empty leaves a blank cover
 * @prop {Array<{name: String, href: String}>} authors - The book's authors, each linked when
 *     it has an href. Settable as a JSON attribute or property
 * @prop {Boolean} deletable - Shows a delete control over the image's top-left corner
 *
 * @slot actions - The bar's trailing control, e.g. an <ol-shelf-button>
 *
 * @fires ol-snippet-card-delete - The delete control was clicked. The card does not remove
 *     itself; the listener confirms and deletes. detail: {}
 */
export class OlSnippetCard extends LitElement {
    static properties = {
        src: { type: String },
        href: { type: String },
        bookTitle: { type: String, attribute: 'book-title' },
        bookHref: { type: String, attribute: 'book-href' },
        coverSrc: { type: String, attribute: 'cover-src' },
        authors: { type: Array },
        deletable: { type: Boolean, reflect: true }
    };

    static styles = css`
        :host {
            display: block;
            font-family: var(--font-family-body);
        }

        *,
        *::before,
        *::after {
            box-sizing: border-box;
        }

        .card {
            position: relative;
            display: flex;
            flex-direction: column;
            overflow: hidden;
            background-color: var(--color-surface-raised);
            border: 1px solid var(--color-border-subtle);
            border-radius: var(--border-radius-lg);
        }

        @media (hover: hover) and (pointer: fine) {
            .card:hover {
                border-color: var(--color-border-hover);
            }
        }

        .delete {
            position: absolute;
            top: var(--spacing-stack-xs);
            left: var(--spacing-stack-xs);
        }

        .image-link {
            display: block;
        }

        .image {
            display: block;
            width: 100%;
            height: auto;
            /* A fixed 1.91:1 (link-preview) box keeps a grid from reflowing as
               images load; contain shows images of other ratios uncropped. */
            aspect-ratio: 1.91 / 1;
            object-fit: contain;
            background-color: var(--color-surface-sunken);
        }

        /* Cover | title + authors | actions. The bar is only about as tall as
           its text; the cover is taller and rises out of it over the bottom of
           the page image. The drop-shadow outlines the bar and the cover as
           one shape. */
        .bar {
            --cover-height: 84px;
            --cover-frame: 3px;
            /* How far the cover rises above the bar, and the radius of the
               curves that join its frame to the bar's top edge. */
            --cover-rise: 34px;
            --cover-fillet: 2px;
            display: flex;
            align-items: center;
            gap: var(--spacing-inline-md);
            padding: var(--spacing-stack-sm) var(--spacing-inline-md);
            background-color: var(--color-surface-raised);
            filter: drop-shadow(0 0 1px color-mix(in srgb, var(--ink-overlay) 45%, transparent));
        }

        /* Fixed height, natural width. The negative margin lifts the cover a
           fixed distance above the bar's top edge, so the fillets always meet it. */
        .cover {
            position: relative;
            flex: none;
            align-self: flex-start;
            display: block;
            height: var(--cover-height);
            margin-top: calc(-1 * (var(--cover-rise) + var(--spacing-stack-sm)));
            background-color: var(--color-surface-sunken);
            /* Card-coloured, so the cover reads as cut out of the bar. */
            border: var(--cover-frame) solid var(--color-surface-raised);
            border-radius: 7px;
        }

        /* Concave curves joining the frame's sides to the bar's top edge.
           Positioned from the padding box, so offsets account for the frame.
           Each is 1px larger than the curve, overlapping the frame and the bar
           so no seam shows. */
        .cover::before,
        .cover::after {
            content: '';
            position: absolute;
            top: calc(var(--cover-rise) - var(--cover-frame) - var(--cover-fillet));
            width: calc(var(--cover-fillet) + 1px);
            height: calc(var(--cover-fillet) + 1px);
            pointer-events: none;
        }

        .cover::before {
            left: calc(-1 * (var(--cover-frame) + var(--cover-fillet)));
            background: radial-gradient(circle at 0 0, transparent var(--cover-fillet), var(--color-surface-raised) calc(var(--cover-fillet) + 0.5px));
        }

        .cover::after {
            right: calc(-1 * (var(--cover-frame) + var(--cover-fillet)));
            background: radial-gradient(circle at 100% 0, transparent var(--cover-fillet), var(--color-surface-raised) calc(var(--cover-fillet) + 0.5px));
        }

        /* No cover image: a placeholder of a typical cover's shape. */
        .cover--blank {
            aspect-ratio: 2 / 3;
        }

        .cover img {
            display: block;
            height: 100%;
            width: auto;
            /* Keeps an unusually wide cover from crowding out the title. */
            max-width: calc(var(--cover-height) * 1.25);
            object-fit: cover;
            border-radius: calc(7px - var(--cover-frame));
        }

        .meta {
            flex: 1;
            min-width: 0;
            font-size: var(--font-size-body-medium);
            line-height: var(--line-height-meta);
        }

        .title {
            display: -webkit-box;
            -webkit-line-clamp: 2;
            -webkit-box-orient: vertical;
            overflow: hidden;
            font-weight: 600;
            color: var(--color-text);
            text-decoration: none;
        }

        .authors {
            overflow: hidden;
            white-space: nowrap;
            text-overflow: ellipsis;
            font-size: 13px;
            color: var(--color-text-muted);
        }

        .authors a {
            color: inherit;
            text-decoration: none;
        }

        .title:hover,
        .authors a:hover {
            text-decoration: underline;
        }

        ::slotted([slot='actions']) {
            flex: none;
        }
    `;

    constructor() {
        super();
        this.src = '';
        this.href = '';
        this.bookTitle = '';
        this.bookHref = '';
        this.coverSrc = '';
        this.authors = [];
        this.deletable = false;
    }

    _onDelete() {
        this.dispatchEvent(new CustomEvent('ol-snippet-card-delete', { detail: {}, bubbles: true, composed: true }));
    }

    _renderAuthors() {
        if (!this.authors?.length) return nothing;
        return html`<div class="authors">
            ${this.authors.map(
                (author, i) => html`${i ? ', ' : ''}${author.href ? html`<a href=${author.href}>${author.name}</a>` : html`<span>${author.name}</span>`}`
            )}
        </div>`;
    }

    _renderBar() {
        if (!this.bookHref) return nothing;
        return html`<div class="bar">
            <a class="cover ${this.coverSrc ? '' : 'cover--blank'}" href=${this.bookHref} tabindex="-1" aria-hidden="true"
                >${this.coverSrc ? html`<img src=${this.coverSrc} alt="" loading="lazy" />` : nothing}</a
            >
            <div class="meta">
                <a class="title" href=${this.bookHref}>${this.bookTitle || _('Untitled')}</a>
                ${this._renderAuthors()}
            </div>
            <slot name="actions"></slot>
        </div>`;
    }

    render() {
        const alt = this.bookTitle || _('A highlighted snippet from a book');
        return html`<article class="card">
            <a class="image-link" href=${this.href} target="_blank" rel="noopener noreferrer"
                ><img class="image" src=${this.src} alt=${alt} loading="lazy"
            /></a>
            ${this._renderBar()}
            ${
                this.deletable
                    ? html`<ol-button
                          class="delete"
                          shape="circle"
                          size="small"
                          tone="danger"
                          elevation="floating"
                          aria-label=${_('Delete snippet')}
                          @click=${this._onDelete}
                          ><ol-icon name="x" size="sm"></ol-icon
                      ></ol-button>`
                    : nothing
            }
        </article>`;
    }
}

customElements.define('ol-snippet-card', OlSnippetCard);
