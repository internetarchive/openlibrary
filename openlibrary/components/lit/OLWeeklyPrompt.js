import { LitElement, html, css, nothing } from 'lit';
import './OlBookCover.js';
import './OlShelfButton.js';
import './OlIcon.js';
import './OlDialog.js';
import './OlMenuPopover.js';
import './OlToggle.js';
import './OlSelectPopover.js';
import './OLButton.js';

/** Languages offered in the nomination filter, as ISO 639-2/B codes. */
const LANGUAGES = [
    { value: 'eng', label: 'English' },
    { value: 'fre', label: 'French' },
    { value: 'spa', label: 'Spanish' },
    { value: 'ger', label: 'German' }
];

/** ebook_access values a patron can read now (borrowable or better); drives the
 *  "readable only" filter and the Read/Borrow vs. Learn-more CTA. */
const READABLE_ACCESS = new Set(['public', 'borrowable']);

/**
 * OLWeeklyPrompt - Weekly staff-curated book prompt widget.
 *
 * A single card for the current prompt, modeled on TheBestBookOn.com: an overline
 * label and a top-right pager that swaps the card in place between weekly prompts,
 * the prompt question (links through to the prompt's own page), the submitter, a
 * short description, and a controls block — the pulse marker and stats
 * (books/participants/votes) and topic tags on one line, a "Readable only" toggle
 * and language filter on the next. Below that, a row of the top nominated books
 * (each cover carries the shelf-action badge, a gold/silver/bronze rank medal, and
 * a Read/Borrow/Learn-more CTA keyed on its ebook access), then a Bluesky-style
 * bottom action bar: follow (heart) and nominate (book-plus) at the left, share and
 * an overflow menu (hide/report) flexed right.
 *
 * The "Readable only" toggle and language filter narrow the shown nominations; the
 * rank medals and book count always reflect the titles actually shown, so the
 * ranking is for the whole prompt or for readable titles only, as selected.
 *
 * Data is passed server-side via attributes — the component does no fetching. Pass
 * either a single prompt via the flat `prompt-*` attributes, or several via
 * `prompts-json` (an array, newest first) to enable in-place pager browsing.
 *
 * @element ol-weekly-prompt
 *
 * @prop {String} promptsJson - JSON array of prompt objects (newest first), each
 *     `{title, overline, description, tags[], nominations[], totalVotes,
 *     totalVoters, followers, following, nominated, submitter:{name,avatar}, url}`.
 *     Takes precedence over the flat `prompt-*` attributes. Attribute: `prompts-json`
 * @prop {String} promptTitle - Single-prompt fallback: the prompt question. Attribute: `prompt-title`
 * @prop {String} promptDesc - Single-prompt fallback: overline label. Attribute: `prompt-desc`
 * @prop {String} promptDescription - Single-prompt fallback: framing line. Attribute: `prompt-description`
 * @prop {String} promptTagsJson - Single-prompt fallback: JSON array of tags. Attribute: `prompt-tags-json`
 * @prop {String} nominationsJson - Single-prompt fallback: JSON array of `{title, authors, coverUrl, workKey, editionKey, ebookAccess, lang}` (`ebookAccess` is the solr ebook_access value; `lang` is an ISO 639-2/B code). Attribute: `nominations-json`
 * @prop {Number} totalVoters - Single-prompt fallback: distinct voters. Attribute: `total-voters`
 * @prop {Number} totalVotes - Single-prompt fallback: total votes. Attribute: `total-votes`
 * @prop {Number} followers - Single-prompt fallback: follower count
 * @prop {Boolean} following - Single-prompt fallback: whether the patron follows
 * @prop {Boolean} nominated - Single-prompt fallback: whether the patron has nominated
 * @prop {String} submitterName - Single-prompt fallback: who created the prompt. Attribute: `submitter-name`
 * @prop {String} submitterAvatar - Single-prompt fallback: submitter avatar URL. Attribute: `submitter-avatar`
 * @prop {String} promptUrl - Single-prompt fallback: the prompt's own page (title links here). Attribute: `prompt-url`
 * @prop {String} userKey - Signed-in patron's key ("/people/name"), or "" when anonymous. Attribute: `user-key`
 * @prop {String} username - Signed-in patron's username, or "" when anonymous
 *
 * @fires ol-weekly-prompt-nominate - The nominate action was activated. detail: { username }
 * @fires ol-weekly-prompt-follow - The follow heart was toggled. detail: { following }
 * @fires ol-weekly-prompt-share - The share action was activated. detail: { url }
 * @fires ol-weekly-prompt-hide - The overflow "Hide prompt" item was chosen. detail: { url }
 * @fires ol-weekly-prompt-report - The overflow "Report prompt" item was chosen. detail: { url }
 */
export class OLWeeklyPrompt extends LitElement {
    static properties = {
        promptsJson: { type: String, attribute: 'prompts-json' },
        promptTitle: { type: String, attribute: 'prompt-title' },
        promptDesc: { type: String, attribute: 'prompt-desc' },
        promptDescription: { type: String, attribute: 'prompt-description' },
        promptTagsJson: { type: String, attribute: 'prompt-tags-json' },
        nominationsJson: { type: String, attribute: 'nominations-json' },
        totalVoters: { type: Number, attribute: 'total-voters' },
        totalVotes: { type: Number, attribute: 'total-votes' },
        followers: { type: Number },
        following: { type: Boolean },
        nominated: { type: Boolean },
        submitterName: { type: String, attribute: 'submitter-name' },
        submitterAvatar: { type: String, attribute: 'submitter-avatar' },
        promptUrl: { type: String, attribute: 'prompt-url' },
        userKey: { type: String, attribute: 'user-key' },
        username: { type: String },
        _prompts: { state: true },
        _index: { state: true },
        _modalOpen: { state: true },
        _readableOnly: { state: true },
        _langs: { state: true }
    };

    static styles = css`
        :host {
            display: block;
        }

        /* ── Card ─────────────────────────────────────────── */
        .card {
            position: relative;
            background: var(--color-surface);
            border: 1px solid var(--color-border-subtle);
            border-radius: var(--border-radius-card);
            padding: var(--spacing-inset-lg, 24px);
            display: flex;
            flex-direction: column;
            gap: var(--spacing-stack-sm, 12px);
        }

        /* ── Top bar: overline (left) + pager (right) ─────── */
        .topbar {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: var(--spacing-inline-md, 12px);
        }

        /* ── Prompt pager: ‹ 1 / 3 › ──────────────────────── */
        .pager {
            flex: 0 0 auto;
            display: inline-flex;
            align-items: center;
            gap: var(--spacing-inline-xs, 4px);
            color: var(--color-text-muted);
            font-size: var(--font-size-label-small, 0.8125rem);
            font-variant-numeric: tabular-nums;
        }

        .pager__count {
            min-width: 3.5ch;
            text-align: center;
        }

        .pager__btn {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            width: 28px;
            height: 28px;
            border: none;
            background: none;
            cursor: pointer;
            border-radius: var(--border-radius-circle, 999px);
            color: var(--color-text-secondary);
        }

        .pager__btn[disabled] {
            color: var(--color-border-subtle);
            cursor: default;
        }

        .pager__btn:focus-visible {
            outline: 2px solid var(--color-focus-ring);
            outline-offset: 2px;
        }

        @media (hover: hover) and (pointer: fine) {
            .pager__btn:not([disabled]):hover {
                background: var(--color-hover-overlay);
                color: var(--color-text-heading);
            }
        }

        /* ── Header: overline + title + submitter + description + tags ── */
        .head {
            display: flex;
            flex-direction: column;
            gap: var(--spacing-stack-2xs, 4px);
        }

        .overline {
            margin: 0;
            min-width: 0;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
            font-size: var(--font-size-overline);
            font-weight: var(--font-weight-overline);
            letter-spacing: var(--letter-spacing-overline);
            text-transform: var(--text-transform-overline);
            color: var(--color-text-secondary);
        }

        .title-link {
            text-decoration: none;
            color: inherit;
            width: fit-content;
        }

        .prompt-title {
            margin: 0;
            font-size: var(--font-size-title-large);
            font-weight: var(--font-weight-heading);
            line-height: var(--line-height-heading, 1.25);
            color: var(--color-text-heading);
            text-wrap: balance;
        }

        @media (hover: hover) and (pointer: fine) {
            .title-link:hover .prompt-title {
                text-decoration: underline;
                text-underline-offset: 2px;
            }
        }

        /* ── Submitter (avatar + by X) ────────────────────── */
        .by {
            display: inline-flex;
            align-items: center;
            gap: var(--spacing-inline-sm, 8px);
            margin: var(--spacing-stack-3xs, 2px) 0 0;
            font-size: var(--font-size-body-small, 0.875rem);
            color: var(--color-text-secondary);
        }

        .by__link {
            color: var(--color-text-heading);
            text-decoration: none;
            font-weight: var(--font-weight-medium);
        }

        @media (hover: hover) and (pointer: fine) {
            .by__link:hover {
                text-decoration: underline;
            }
        }

        .avatar {
            position: relative;
            width: 24px;
            height: 24px;
            flex: 0 0 auto;
            border-radius: var(--border-radius-circle, 999px);
            display: inline-flex;
            align-items: center;
            justify-content: center;
            overflow: hidden;
            background: var(--color-primary-subtle, #e8eef7);
            color: var(--color-primary);
            font-size: var(--font-size-label-small, 0.75rem);
            font-weight: var(--font-weight-semibold);
            text-transform: uppercase;
        }

        /* The real avatar sits over the initial; if it 403s/fails to load it is
           removed, revealing the initial underneath. */
        .avatar img {
            position: absolute;
            inset: 0;
            width: 100%;
            height: 100%;
            object-fit: cover;
        }

        .description {
            margin: var(--spacing-stack-3xs, 2px) 0 0;
            font-size: var(--font-size-body-medium, 1rem);
            line-height: var(--line-height-body, 1.5);
            color: var(--color-text-secondary);
            max-width: 60ch;
        }

        .meta {
            list-style: none;
            margin: 0;
            padding: 0;
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: var(--spacing-inline-xs, 6px);
        }

        /* Tags share the stats group's box model so the two line up at the same
           height. They carry the card (pulse) background, not a raised control
           fill, so they read as passive labels rather than actionable controls. */
        .tag {
            display: inline-flex;
            align-items: center;
            padding: var(--spacing-inset-2xs, 5px) var(--spacing-inset-sm, 10px);
            font-size: var(--font-size-body-small, 0.875rem);
            color: var(--color-text-secondary);
            background: var(--color-surface);
            border: 1px solid var(--color-border-subtle);
            border-radius: var(--border-radius-button, 8px);
        }

        /* ── Controls: row 1 = pulse + stats + tags, row 2 = filters ── */
        .controls {
            margin: var(--spacing-stack-sm, 12px) 0 0;
            display: flex;
            flex-direction: column;
            gap: var(--spacing-stack-xs, 8px);
        }

        .controls__row {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: var(--spacing-inline-md, 12px) var(--spacing-inline-lg, 16px);
        }

        /* Pulse marker + stats group. The marker is a non-interactive label
           sitting just left of the stats, like GitHub's "Pulse" heading. */
        .pulse-group {
            display: inline-flex;
            align-items: center;
            gap: var(--spacing-inline-sm, 8px);
        }

        .pulse {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            color: var(--color-text-tertiary, var(--color-text-secondary));
        }

        /* Stats read as a grouped, bordered pill (like the segmented control),
           with the three figures divided by hairlines. */
        .stats {
            list-style: none;
            margin: 0;
            padding: 0;
            display: inline-flex;
            align-items: stretch;
            border: 1px solid var(--color-border-subtle);
            border-radius: var(--border-radius-button, 8px);
            background: var(--color-surface);
            overflow: hidden;
        }

        .stat {
            display: inline-flex;
            align-items: center;
            gap: var(--spacing-inline-xs, 6px);
            padding: var(--spacing-inset-2xs, 5px) var(--spacing-inset-sm, 10px);
            font-size: var(--font-size-body-small, 0.875rem);
            color: var(--color-text-secondary);
            font-variant-numeric: tabular-nums;
        }

        .stat + .stat {
            border-inline-start: 1px solid var(--color-border-subtle);
        }

        .stat ol-icon {
            color: var(--color-text-tertiary, var(--color-text-secondary));
        }

        /* ── Nominations row ──────────────────────────────── */
        .noms {
            list-style: none;
            margin: 0;
            /* right/bottom room for the medal that straddles each cover's
               bottom-right corner; overflow-x:auto clips vertical overflow too,
               so pad rather than clip */
            padding: 0 14px 4px 0;
            display: flex;
            align-items: flex-start;
            gap: var(--spacing-inline-lg, 28px);
            overflow-x: auto;
            scroll-snap-type: x proximity;
            scrollbar-width: none;
        }

        .noms::-webkit-scrollbar {
            display: none;
        }

        .nom {
            flex: 0 0 auto;
            width: 112px;
            scroll-snap-align: start;
            display: flex;
            flex-direction: column;
        }

        /* Reading CTA under each cover. The top margin clears the rank medal,
           which straddles the cover's bottom edge. */
        .nom-cta {
            margin-top: var(--spacing-stack-md, 16px);
        }

        .cover-wrap {
            position: relative;
        }

        ol-book-cover {
            width: 112px;
        }

        /* Trailing "nominate a book" tile: an empty cover with a +. */
        .nom-add {
            width: 112px;
            aspect-ratio: 2 / 3;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            gap: var(--spacing-stack-2xs, 6px);
            border: 1px solid var(--color-primary);
            border-radius: var(--border-radius-thumbnail, 2px);
            background: none;
            cursor: pointer;
            color: var(--color-primary);
            font-size: var(--font-size-label-small, 0.8125rem);
            font-weight: var(--font-weight-semibold);
        }

        .nom-add:focus-visible {
            outline: 2px solid var(--color-focus-ring);
            outline-offset: 2px;
        }

        @media (hover: hover) and (pointer: fine) {
            .nom-add:hover {
                background: var(--color-primary-subtle, #e8eef7);
            }
        }

        /* Gold / silver / bronze rank medal, centered on the cover's
           lower-right corner so it straddles the edge (TBBO pattern). */
        .medal {
            position: absolute;
            bottom: 0;
            inset-inline-end: 0;
            transform: translate(35%, 35%);
            width: 24px;
            height: 24px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: var(--font-size-label-small, 0.8125rem);
            font-weight: var(--font-weight-bold);
            color: #fff;
            border: 1.5px solid rgba(255, 255, 255, 0.9);
            box-shadow: var(--box-shadow-sm, 0 1px 3px rgba(0, 0, 0, 0.35));
        }

        /* Medal colors are decorative (gold/silver/bronze) with no semantic token. */
        .medal[data-rank='1'] {
            background: #c8991f;
        }
        .medal[data-rank='2'] {
            background: #8d9499;
        }
        .medal[data-rank='3'] {
            background: #b0703a;
        }

        /* ── Bottom action bar (follow · nominate · share · more) ── */
        .actions {
            display: flex;
            align-items: center;
            gap: var(--spacing-inline-xs, 4px);
            margin-top: var(--spacing-stack-xs, 6px);
        }

        .actions__spacer {
            flex: 1 1 auto;
        }

        .action {
            display: inline-flex;
            align-items: center;
            gap: var(--spacing-inline-xs, 6px);
            border: none;
            background: none;
            cursor: pointer;
            padding: var(--spacing-inset-xs, 6px) var(--spacing-inset-sm, 8px);
            border-radius: var(--border-radius-button, 8px);
            color: var(--color-text-secondary);
            font-size: var(--font-size-label-small, 0.8125rem);
            font-variant-numeric: tabular-nums;
        }

        .action:focus-visible {
            outline: 2px solid var(--color-focus-ring);
            outline-offset: 2px;
        }

        .action--heart[aria-pressed='true'] {
            color: var(--color-destructive, #c0392b);
        }

        .action--nominate.action--on {
            color: var(--color-primary);
        }

        @media (hover: hover) and (pointer: fine) {
            .action:hover {
                background: var(--color-hover-overlay);
                color: var(--color-text-heading);
            }
            .action--heart:hover {
                color: var(--color-destructive, #c0392b);
            }
        }

        /* ── Nominate modal body ──────────────────────────── */
        .modal-prompt {
            margin: 0 0 var(--spacing-stack-md, 16px);
            font-size: var(--font-size-body-medium, 1rem);
            color: var(--color-text-secondary);
        }

        .modal-prompt strong {
            color: var(--color-text-heading);
            font-weight: var(--font-weight-semibold);
        }

        .modal-search {
            display: flex;
            align-items: center;
            gap: var(--spacing-inline-sm, 8px);
            border: 1px solid var(--color-border);
            border-radius: var(--border-radius-input, 8px);
            padding: 0 var(--spacing-inline-md, 12px);
        }

        .modal-search ol-icon {
            color: var(--color-icon-muted);
            flex: 0 0 auto;
        }

        .modal-search input {
            flex: 1;
            border: none;
            outline: none;
            background: transparent;
            /* 16px dodges iOS Safari auto-zoom on focus (see design.md#mobile). */
            font-size: 16px;
            padding: var(--spacing-inset-sm, 12px) 0;
            color: var(--color-text);
        }

        .modal-hint {
            margin: var(--spacing-stack-md, 16px) 0 0;
            color: var(--color-text-muted);
            font-size: var(--font-size-body-small, 0.875rem);
        }

        /* ── Mobile ───────────────────────────────────────── */
        /* --width-breakpoint-tablet */
        @media (max-width: 767px) {
            .card {
                padding: var(--spacing-inset-md, 16px);
            }
        }
    `;

    constructor() {
        super();
        this.promptsJson = '';
        this.promptTitle = '';
        this.promptDesc = '';
        this.promptDescription = '';
        this.promptTagsJson = '[]';
        this.nominationsJson = '[]';
        this.totalVoters = 0;
        this.totalVotes = 0;
        this.followers = 0;
        this.following = false;
        this.nominated = false;
        this.submitterName = '';
        this.submitterAvatar = '';
        this.promptUrl = '';
        this.userKey = '';
        this.username = '';
        this._prompts = [];
        this._index = 0;
        this._modalOpen = false;
        this._readableOnly = false;
        this._langs = [];
    }

    _parse(json, fallback) {
        try {
            return JSON.parse(json);
        } catch {
            return fallback;
        }
    }

    /** Rebuild the prompt list only when its source inputs change, so a follow/
     *  nominate mutation to `_prompts` isn't clobbered on the next render. */
    willUpdate(changed) {
        const sources = [
            'promptsJson',
            'promptTitle',
            'promptDesc',
            'promptDescription',
            'promptTagsJson',
            'nominationsJson',
            'totalVoters',
            'totalVotes',
            'followers',
            'following',
            'nominated',
            'submitterName',
            'submitterAvatar',
            'promptUrl'
        ];
        if (!this._prompts.length || sources.some(k => changed.has(k))) {
            this._prompts = this._buildPrompts();
            if (this._index > this._prompts.length - 1) this._index = 0;
        }
    }

    _buildPrompts() {
        const arr = this._parse(this.promptsJson, []);
        if (Array.isArray(arr) && arr.length) return arr.map(p => this._normalize(p));
        return [
            this._normalize({
                title: this.promptTitle,
                overline: this.promptDesc,
                description: this.promptDescription,
                tags: this._parse(this.promptTagsJson, []),
                nominations: this._parse(this.nominationsJson, []),
                totalVotes: this.totalVotes,
                totalVoters: this.totalVoters,
                followers: this.followers,
                following: this.following,
                nominated: this.nominated,
                submitter: { name: this.submitterName, avatar: this.submitterAvatar },
                url: this.promptUrl
            })
        ];
    }

    _normalize(p) {
        return {
            title: p.title || '',
            overline: p.overline || '',
            description: p.description || '',
            tags: Array.isArray(p.tags) ? p.tags : [],
            nominations: Array.isArray(p.nominations) ? p.nominations : [],
            totalVotes: Number(p.totalVotes) || 0,
            totalVoters: Number(p.totalVoters) || 0,
            followers: Number(p.followers) || 0,
            following: Boolean(p.following),
            nominated: Boolean(p.nominated),
            submitter: p.submitter || {},
            url: p.url || ''
        };
    }

    get _current() {
        return this._prompts[this._index] || {};
    }

    /** The current prompt's nominations under the active readable/language
     *  filters. Medals rank over this list, so the ranking is always for the
     *  titles actually shown (whole prompt vs. readable-only). */
    get _visibleNoms() {
        let noms = this._current.nominations || [];
        if (this._readableOnly) noms = noms.filter(n => READABLE_ACCESS.has(n.ebookAccess));
        if (this._langs.length) noms = noms.filter(n => this._langs.includes(n.lang));
        return noms;
    }

    _prev() {
        if (this._index > 0) this._index -= 1;
    }

    _next() {
        if (this._index < this._prompts.length - 1) this._index += 1;
    }

    _onReadableToggle(e) {
        this._readableOnly = e.detail.checked;
    }

    _onLangChange(e) {
        this._langs = e.detail.selected || [];
    }

    /** Trigger label for the language filter: the field name when nothing is
     *  picked, the one language at one, "Language (n)" beyond that. */
    _langLabel() {
        const n = this._langs.length;
        if (!n) return 'Language';
        if (n === 1) return LANGUAGES.find(l => l.value === this._langs[0])?.label ?? this._langs[0];
        return `Language (${n})`;
    }

    _onMoreSelect(e) {
        const detail = { url: this._shareUrl };
        // Literal event names (not a template) so the Custom Elements Manifest
        // analyzer can resolve them for the design-page API table.
        if (e.detail?.value === 'hide') {
            this.dispatchEvent(new CustomEvent('ol-weekly-prompt-hide', { bubbles: true, composed: true, detail }));
        } else if (e.detail?.value === 'report') {
            this.dispatchEvent(new CustomEvent('ol-weekly-prompt-report', { bubbles: true, composed: true, detail }));
        }
    }

    _openModal() {
        this._modalOpen = true;
        this.dispatchEvent(
            new CustomEvent('ol-weekly-prompt-nominate', {
                bubbles: true,
                composed: true,
                detail: { username: this.username }
            })
        );
    }

    _toggleFollow() {
        const cur = this._current;
        const following = !cur.following;
        const updated = { ...cur, following, followers: cur.followers + (following ? 1 : -1) };
        this._prompts = this._prompts.map(p => (p === cur ? updated : p));
        this.dispatchEvent(
            new CustomEvent('ol-weekly-prompt-follow', {
                bubbles: true,
                composed: true,
                detail: { following }
            })
        );
    }

    get _shareUrl() {
        const raw = this._current.url || '';
        return raw ? new URL(raw, location.href).href : location.href;
    }

    async _onShareSelect(e) {
        if (e.detail?.value !== 'copy') return;
        const url = this._shareUrl;
        this.dispatchEvent(
            new CustomEvent('ol-weekly-prompt-share', {
                bubbles: true,
                composed: true,
                detail: { url }
            })
        );
        if (navigator.clipboard) {
            try {
                await navigator.clipboard.writeText(url);
            } catch {
                // Clipboard blocked; the dispatched event lets the host handle it.
            }
        }
    }

    _renderPager() {
        const total = this._prompts.length;
        if (total <= 1) return nothing;
        const atNewest = this._index === 0;
        const atOldest = this._index === total - 1;
        return html`
            <nav class="pager" aria-label="Browse weekly prompts">
                <button class="pager__btn" ?disabled=${atNewest} aria-label="Newer prompt" @click=${this._prev}>
                    <ol-icon name="chevron-left" size="sm"></ol-icon>
                </button>
                <span class="pager__count">${this._index + 1} / ${total}</span>
                <button class="pager__btn" ?disabled=${atOldest} aria-label="Older prompt" @click=${this._next}>
                    <ol-icon name="chevron-right" size="sm"></ol-icon>
                </button>
            </nav>
        `;
    }

    _renderSubmitter() {
        const { name, avatar } = this._current.submitter || {};
        if (!name) return nothing;
        const initial = name.trim().charAt(0);
        const src = avatar || `/people/${name}/avatar`;
        return html`
            <p class="by">
                <span class="avatar" aria-hidden="true">
                    ${initial}
                    <img src="${src}" alt="" @error=${e => e.target.remove()} />
                </span>
                <span>by <a class="by__link" href="/people/${name}">${name}</a></span>
            </p>
        `;
    }

    _renderBooks() {
        const noms = this._visibleNoms;
        return html`
            <ul class="noms" aria-label="Nominated books">
                ${noms.map((nom, i) => this._renderNomination(nom, i))}
                <li class="nom">
                    <button class="nom-add" @click=${this._openModal} aria-label="Nominate a book">
                        <ol-icon name="plus" size="lg"></ol-icon>
                        Nominate
                    </button>
                </li>
            </ul>
        `;
    }

    /** The reading CTA for a nomination, by ebook access. Mirrors the site's
     *  LoanStatus macro: a readable title leads with Read/Borrow, everything
     *  else points at its page with a secondary "Learn more". */
    _cta(nom) {
        const href = nom.workKey || (nom.editionKey ? `/books/${nom.editionKey}` : '');
        switch (nom.ebookAccess) {
            case 'public':
                return { label: 'Read', variant: 'primary', href };
            case 'borrowable':
                return { label: 'Borrow', variant: 'primary', href };
            default:
                return { label: 'Learn more', variant: 'secondary', href };
        }
    }

    _renderNomination(nom, i) {
        const rank = i + 1;
        const cta = this._cta(nom);
        return html`
            <li class="nom">
                <div class="cover-wrap">
                    <ol-book-cover src="${nom.coverUrl || ''}" book-title="${nom.title || ''}" authors="${nom.authors || ''}" href="${nom.workKey || ''}">
                        <ol-shelf-button
                            slot="overlay"
                            variant="icon"
                            user-key="${this.userKey}"
                            work-key="${nom.workKey || ''}"
                            edition-key="${nom.editionKey || ''}"
                            book-title="${nom.title || ''}"
                        ></ol-shelf-button>
                    </ol-book-cover>
                    ${rank <= 3 ? html` <span class="medal" data-rank="${rank}" aria-label="Rank ${rank}">${rank}</span> ` : nothing}
                </div>
                <ol-button class="nom-cta" size="small" full-width variant="${cta.variant}" href="${cta.href}">${cta.label}</ol-button>
            </li>
        `;
    }

    _stats() {
        const cur = this._current;
        const books = this._visibleNoms.length;
        const stats = [];
        if (books) stats.push({ icon: 'library-big', count: books, label: books === 1 ? 'book' : 'books' });
        if (cur.totalVoters) stats.push({ icon: 'users', count: cur.totalVoters, label: cur.totalVoters === 1 ? 'participant' : 'participants' });
        if (cur.totalVotes) stats.push({ icon: 'thumbs-up', count: cur.totalVotes, label: cur.totalVotes === 1 ? 'vote' : 'votes' });
        return stats;
    }

    _renderStats() {
        const stats = this._stats();
        if (!stats.length) return nothing;
        return html`
            <ul class="stats" aria-label="Prompt activity">
                ${stats.map(
                    s => html`<li class="stat" title="${s.count} ${s.label}"><ol-icon name="${s.icon}" size="sm"></ol-icon><span>${s.count}</span></li>`
                )}
            </ul>
        `;
    }

    /** Row 1: the pulse marker, stats group and topic tags (all the same height).
     *  Row 2: the readable/language filters that drive the ranking. */
    _renderControls() {
        const cur = this._current;
        const tags = cur.tags || [];
        const stats = this._renderStats();
        return html`
            <div class="controls">
                <div class="controls__row">
                    ${
                        stats === nothing
                            ? nothing
                            : html`<div class="pulse-group">
                                  <span class="pulse" title="Prompt activity" aria-hidden="true">
                                      <ol-icon name="activity" size="sm"></ol-icon>
                                  </span>
                                  ${stats}
                              </div>`
                    }
                    ${
                        tags.length
                            ? html`<ul class="meta">
                                  ${tags.map(t => html`<li class="tag">${t}</li>`)}
                              </ul>`
                            : nothing
                    }
                </div>
                <div class="controls__row">
                    <ol-toggle
                        variant="button"
                        size="small"
                        label="Readable only"
                        ?checked=${this._readableOnly}
                        @ol-toggle-change=${this._onReadableToggle}
                    ></ol-toggle>
                    <ol-select-popover
                        label="Language"
                        unselected-heading="LANGUAGES"
                        .items=${LANGUAGES}
                        .selected=${this._langs}
                        @ol-select-popover-change=${this._onLangChange}
                    >
                        <ol-button slot="trigger" size="small" variant="secondary" ?selected=${this._langs.length > 0}> ${this._langLabel()} </ol-button>
                    </ol-select-popover>
                </div>
            </div>
        `;
    }

    /** Bottom action bar (Bluesky-style): follow + nominate at the left,
     *  share + overflow menu flexed right. */
    _renderActions() {
        const cur = this._current;
        return html`
            <div class="actions">
                <button
                    class="action action--heart"
                    aria-pressed="${cur.following ? 'true' : 'false'}"
                    aria-label="${cur.following ? 'Unfollow this prompt' : 'Follow this prompt'}"
                    @click=${this._toggleFollow}
                >
                    <ol-icon name="${cur.following ? 'heart-filled' : 'heart'}" size="md"></ol-icon>
                    ${cur.followers ? html`<span>${cur.followers}</span>` : nothing}
                </button>
                <button
                    class="action action--nominate ${cur.nominated ? 'action--on' : ''}"
                    aria-haspopup="dialog"
                    aria-label="${cur.nominated ? 'You nominated a book — nominate another' : 'Nominate a book'}"
                    @click=${this._openModal}
                >
                    <ol-icon name="book-plus" size="md"></ol-icon>
                    <span>Nominate</span>
                </button>

                <span class="actions__spacer"></span>

                <ol-menu-popover label="Share" .items=${[{ value: 'copy', label: 'Copy link to prompt' }]} @ol-menu-popover-select=${this._onShareSelect}>
                    <button slot="trigger" class="action" aria-label="Share this prompt">
                        <ol-icon name="share" size="md"></ol-icon>
                    </button>
                </ol-menu-popover>
                <ol-menu-popover
                    label="More"
                    .items=${[
                        { value: 'hide', label: 'Hide prompt' },
                        { value: 'report', label: 'Report prompt' }
                    ]}
                    @ol-menu-popover-select=${this._onMoreSelect}
                >
                    <button slot="trigger" class="action" aria-label="More actions">
                        <ol-icon name="ellipsis" size="md"></ol-icon>
                    </button>
                </ol-menu-popover>
            </div>
        `;
    }

    render() {
        const cur = this._current;
        return html`
            <div class="card">
                <div class="topbar">${cur.overline ? html`<p class="overline">${cur.overline}</p>` : html`<span></span>`} ${this._renderPager()}</div>

                <div class="head">
                    ${
                        cur.url
                            ? html`<a class="title-link" href="${cur.url}"><h3 class="prompt-title">${cur.title}</h3></a>`
                            : html`<h3 class="prompt-title">${cur.title}</h3>`
                    }
                    ${cur.description ? html`<p class="description">${cur.description}</p>` : nothing} ${this._renderSubmitter()} ${this._renderControls()}
                </div>

                ${this._renderBooks()} ${this._renderActions()}
            </div>

            <ol-dialog
                label="Nominate a book"
                width="large"
                placement="top"
                fullscreen-on-mobile
                ?open=${this._modalOpen}
                @ol-close=${() => {
                    this._modalOpen = false;
                }}
            >
                <p class="modal-prompt">Nominate a book for <strong>${cur.title}</strong></p>
                <div class="modal-search">
                    <ol-icon name="search" size="md"></ol-icon>
                    <input type="search" placeholder="Search for a book to nominate…" aria-label="Search for a book to nominate" />
                </div>
                <p class="modal-hint">Search Open Library, pick the edition you mean, and add it to this week's prompt.</p>
            </ol-dialog>
        `;
    }
}

customElements.define('ol-weekly-prompt', OLWeeklyPrompt);
