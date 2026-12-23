import { LitElement, css, html, nothing } from 'lit';
import { ifDefined } from 'lit/directives/if-defined.js';
import { _, fmt } from '../../plugins/openlibrary/js/i18n.js';
import { isWorkKey, orphanedEditionKey } from '../../plugins/openlibrary/js/book-state.js';
import { buildPartialsUrl } from '../../plugins/openlibrary/js/utils.js';
import { focusRing, pressable } from './control-styles.js';
import { redirectToLogin } from './utils/books-api.js';
import './OLButton.js';
import './OlBookCover.js';
import './OlIcon.js';
import './OlShelfButton.js';

const COVERS_BASE = 'https://covers.openlibrary.org/b/id';
const FALLBACK_AVATAR = '/static/images/icons/avatar_author-lg.png';

function safeHref(url) {
    if (!url || typeof url !== 'string') return '';
    // WHATWG URL strips control whitespace and treats backslashes as slashes on special schemes.
    if (/[\t\r\n\\]/.test(url)) return '';
    if (url.startsWith('/') && !url.startsWith('//')) return url;
    try {
        const { protocol } = new URL(url);
        return protocol === 'http:' || protocol === 'https:' ? url : '';
    } catch {
        return '';
    }
}

const TIME_UNITS = [
    ['year', 31536000],
    ['month', 2592000],
    ['week', 604800],
    ['day', 86400],
    ['hour', 3600],
    ['minute', 60]
];

const locale = document.documentElement.lang || 'en';
const relativeTimeShort = new Intl.RelativeTimeFormat(locale, {
    numeric: 'auto',
    style: 'narrow'
});
const relativeTimeLong = new Intl.RelativeTimeFormat(locale, {
    numeric: 'auto',
    style: 'long'
});

function formatRelativeParts(iso) {
    if (!iso) return null;
    const timestamp = new Date(iso).getTime();
    if (Number.isNaN(timestamp)) return null;
    const seconds = Math.max(0, (Date.now() - timestamp) / 1000);
    for (const [unit, size] of TIME_UNITS) {
        if (seconds >= size) {
            const amount = Math.floor(seconds / size);
            return {
                short: relativeTimeShort.format(-amount, unit),
                long: relativeTimeLong.format(-amount, unit)
            };
        }
    }
    return {
        short: relativeTimeShort.format(0, 'second'),
        long: relativeTimeLong.format(0, 'second')
    };
}

/**
 * Social activity feed web component for Open Library.
 *
 * Renders community activity (shelving, reading actions) in a responsive Showcase row
 * preview consuming `/trending/now.json` or internal activity feeds.
 *
 * @element ol-social-feed
 *
 * @prop {String} apiUrl - Endpoint to fetch feed JSON from. Default: "/trending/now.json"
 * @prop {Number} limit - Number of items to display per page. Default: 3
 * @prop {Boolean} controls - Display refresh and pagination controls. Default: true
 * @prop {String} viewerUsername - Current logged-in user handle
 * @prop {Number} refreshInterval - Auto-refresh interval in seconds (0 disables). Default: 60
 * @prop {String} heading - Optional panel heading title
 * @prop {String} headingHref - Optional link for heading
 *
 * @slot panel-action - Optional action rendered beside the panel heading when `heading` is set
 *
 * @fires ol-social-feed-load - Fired after each successful feed fetch. detail: { count: Number }
 */
export class OlSocialFeed extends LitElement {
    static properties = {
        apiUrl: { type: String, attribute: 'api-url' },
        limit: { type: Number },
        controls: { type: Boolean },
        viewerUsername: { type: String, attribute: 'viewer-username' },
        refreshInterval: { type: Number, attribute: 'refresh-interval' },
        heading: { type: String },
        headingHref: { type: String, attribute: 'heading-href' },
        _items: { state: true },
        _loading: { state: true },
        _error: { state: true },
        _following: { state: true },
        _shelfStates: { state: true },
        _pendingWorks: { state: true },
        _page: { state: true },
        _hasMore: { state: true },
        _busy: { state: true }
    };

    constructor() {
        super();
        this.apiUrl = '/trending/now.json';
        this.limit = 3;
        this.controls = true;
        this.viewerUsername = '';
        this.refreshInterval = 60;
        this.heading = '';
        this.headingHref = '';
        this._items = [];
        this._loading = true;
        this._error = false;
        this._following = new Set();
        this._shelfStates = new Map();
        this._pendingWorks = new Set();
        this._page = 1;
        this._hasMore = false;
        this._busy = false;
        this._timer = null;
        this._loadGeneration = 0;
        this._loadController = null;
        this._followsLoaded = false;
        this._followsPromise = null;
        this._readingStateGen = 0;
        this._handleBookStateChange = e => this._onBookStateChange(e);
        this._handleBookCheckIn = e => this._onBookCheckIn(e);
    }

    willUpdate(changed) {
        if (changed.has('viewerUsername') && this.hasUpdated) {
            this._followsLoaded = false;
            this._followsPromise = null;
            this._following = new Set();
            this._shelfStates = new Map();
            this._pendingWorks = new Set();
            this._readingStateGen++;
            if (this.viewerUsername && this.isConnected) {
                this._loadFollows();
                this._loadReadingStates(this._items);
            }
        }
    }

    connectedCallback() {
        super.connectedCallback();
        document.addEventListener('ol-book-state-change', this._handleBookStateChange);
        document.addEventListener('ol-book-check-in', this._handleBookCheckIn);
        this._load();
        this._startTimer();
    }

    disconnectedCallback() {
        super.disconnectedCallback();
        this._stopTimer();
        this._loadController?.abort();
        this._loadController = null;
        document.removeEventListener('ol-book-state-change', this._handleBookStateChange);
        document.removeEventListener('ol-book-check-in', this._handleBookCheckIn);
    }

    _startTimer() {
        this._stopTimer();
        if (!this.refreshInterval) return;
        this._timer = setInterval(() => this._load({ background: true }), this.refreshInterval * 1000);
    }

    _stopTimer() {
        if (this._timer) {
            clearInterval(this._timer);
            this._timer = null;
        }
    }

    async _loadFollows() {
        if (!this.viewerUsername || this._followsLoaded) return;
        if (this._followsPromise) return this._followsPromise;
        const username = this.viewerUsername;
        this._followsPromise = (async () => {
            try {
                const res = await fetch(`/people/${encodeURIComponent(username)}/follows.json`, {
                    headers: { Accept: 'application/json' },
                    credentials: 'same-origin',
                    redirect: 'manual'
                });
                if (!res.ok) return;
                const entries = await res.json();
                if (this.viewerUsername !== username || !Array.isArray(entries)) return;
                const next = new Set(this._following);
                for (const entry of entries) {
                    if (entry?.publisher && !entry.disabled) next.add(entry.publisher);
                }
                this._following = next;
                this._followsLoaded = true;
            } catch {
                // Keep optimistic/feed-derived follow state when follows endpoint is unavailable.
            } finally {
                this._followsPromise = null;
            }
        })();
        return this._followsPromise;
    }

    _seedFollowing(data, items) {
        const next = new Set(this._following);
        let changed = false;
        if (Array.isArray(data?.following)) {
            for (const username of data.following) {
                if (username && !next.has(username)) {
                    next.add(username);
                    changed = true;
                }
            }
        }
        for (const item of items) {
            if (!item?.username) continue;
            if (item.following === true && !next.has(item.username)) {
                next.add(item.username);
                changed = true;
            } else if (item.following === false && next.has(item.username)) {
                next.delete(item.username);
                changed = true;
            }
        }
        if (changed) this._following = next;
    }

    async _loadReadingStates(items) {
        const username = this.viewerUsername;
        if (!username || !items?.length) return;
        const olids = [
            ...new Set(
                items
                    .map(item => item.work?.key)
                    .filter(key => key && !orphanedEditionKey(key) && isWorkKey(key))
                    .map(key => key.split('/').pop())
            )
        ].filter(id => !this._shelfStates.has(id));
        if (!olids.length) return;

        const gen = this._readingStateGen;
        const pending = new Set(this._pendingWorks);
        for (const id of olids) pending.add(id);
        this._pendingWorks = pending;

        try {
            const res = await fetch(String(buildPartialsUrl('ReadingState', { work_ids: olids.join(',') })), {
                credentials: 'same-origin'
            });
            if (!res.ok) return;
            const data = await res.json();
            if (this.viewerUsername !== username || gen !== this._readingStateGen || !data?.works) return;
            const next = new Map(this._shelfStates);
            for (const id of olids) {
                if (id in data.works) next.set(id, data.works[id]);
            }
            this._shelfStates = next;
        } catch {
            // Keep button interactive with default state when ReadingState is unavailable.
        } finally {
            if (gen === this._readingStateGen) {
                const cleared = new Set(this._pendingWorks);
                for (const id of olids) cleared.delete(id);
                this._pendingWorks = cleared;
            }
        }
    }

    _onBookStateChange(e) {
        const { key, shelf, rating } = e.detail || {};
        const id = key?.split('/').pop();
        if (!id) return;
        const prev = this._shelfStates.get(id) || {};
        const nextShelf = shelf ?? null;
        const next = new Map(this._shelfStates);
        next.set(id, {
            shelf: nextShelf,
            rating: rating ?? null,
            read_date: nextShelf === null ? null : (prev.read_date ?? null),
            event_id: nextShelf === null ? null : (prev.event_id ?? null)
        });
        this._shelfStates = next;
    }

    _onBookCheckIn(e) {
        const { key, date, eventId } = e.detail || {};
        const id = key?.split('/').pop();
        if (!id) return;
        const prev = this._shelfStates.get(id) || {};
        const next = new Map(this._shelfStates);
        next.set(id, {
            ...prev,
            read_date: date ?? null,
            event_id: eventId ?? null
        });
        this._shelfStates = next;
    }

    async _load({ background = false } = {}) {
        const gen = ++this._loadGeneration;
        this._loadController?.abort();
        const controller = new AbortController();
        this._loadController = controller;
        if (!background) this._loading = true;
        const sep = this.apiUrl.includes('?') ? '&' : '?';
        const url = `${this.apiUrl}${sep}limit=${this.limit}&page=${this._page}`;
        try {
            const followsTask = this._loadFollows();
            const response = await fetch(url, {
                headers: { Accept: 'application/json' },
                signal: controller.signal
            });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const data = await response.json();
            if (gen !== this._loadGeneration) return;
            let items = data.activity || [];
            if (!items.length && Array.isArray(data.works) && data.works.length) {
                items = data.works.map(work => {
                    const authorKey = Array.isArray(work.author_key) ? work.author_key[0] : work.author_key;
                    return {
                        type: 'shelf_change',
                        synthetic: true,
                        username: _('community'),
                        avatar_url: FALLBACK_AVATAR,
                        created: null,
                        label: _('shelved recently'),
                        shelf_url: '/trending/now',
                        work: {
                            key: work.key,
                            title: work.title,
                            author: (Array.isArray(work.author_name) ? work.author_name[0] : work.author_name) || '',
                            author_key: authorKey ? (authorKey.startsWith('/authors/') ? authorKey : `/authors/${authorKey}`) : '',
                            cover_id: work.cover_i,
                            first_publish_year: work.first_publish_year,
                            ebook_access: work.ebook_access
                        }
                    };
                });
            }
            await followsTask;
            if (gen !== this._loadGeneration) return;
            this._seedFollowing(data, items);
            this._items = items;
            this._hasMore = items.length >= this.limit;
            this._error = false;
            this._loadReadingStates(items);
            this.dispatchEvent(
                new CustomEvent('ol-social-feed-load', {
                    detail: { count: items.length },
                    bubbles: true,
                    composed: true
                })
            );
        } catch (err) {
            if (err?.name === 'AbortError' || gen !== this._loadGeneration) return;
            if (!background) this._error = true;
        } finally {
            if (gen === this._loadGeneration) this._loading = false;
        }
    }

    async _refresh() {
        if (this._busy) return;
        this._busy = true;
        try {
            await this._load({ background: true });
        } finally {
            this._busy = false;
        }
    }

    async _turnTo(page) {
        if (page < 1 || this._busy) return;
        this._page = page;
        this._busy = true;
        try {
            await this._load();
        } finally {
            this._busy = false;
        }
        this._startTimer();
    }

    async _toggleFollow(username) {
        if (!this.viewerUsername) {
            redirectToLogin({ action: _('Follow'), title: username, type: 'patron' });
            return;
        }
        const wasFollowing = this._following.has(username);
        const next = new Set(this._following);
        if (wasFollowing) next.delete(username);
        else next.add(username);
        this._following = next;

        const followsUrl = `/people/${encodeURIComponent(this.viewerUsername)}/follows.json`;
        const body = new FormData();
        body.append('publisher', username);
        body.append('state', wasFollowing ? '1' : '0');
        body.append('redir_url', followsUrl);

        try {
            const response = await fetch(followsUrl, {
                method: 'POST',
                body,
                credentials: 'same-origin'
            });
            const landed = response.url ? new URL(response.url, 'https://openlibrary.org').pathname : '';
            if (!response.ok || (landed && landed !== followsUrl)) throw new Error('follow failed');
        } catch {
            const reverted = new Set(this._following);
            if (wasFollowing) reverted.add(username);
            else reverted.delete(username);
            this._following = reverted;
        }
    }

    _onTouchEnd(e) {
        if (this._touchX === undefined) return;
        const dx = e.changedTouches[0].clientX - this._touchX;
        this._touchX = undefined;
        if (dx < -60 && this._hasMore) this._turnTo(this._page + 1);
        else if (dx > 60 && this._page > 1) this._turnTo(this._page - 1);
    }

    _renderControls() {
        if (!this.controls) return nothing;
        // Showcase is a fixed 3-card-across strip: paging replaces the row in place
        // rather than appending cards vertically so embedding surfaces do not grow.
        return html`<nav class="controls" aria-label=${_('Activity pagination')}>
            <button
                class="ctl ctl--refresh pressable focus-ring"
                type="button"
                ?disabled=${this._busy}
                @click=${() => this._refresh()}
                aria-label=${_('Refresh activity')}
            >
                <ol-icon name="redo" size="sm"></ol-icon>
            </button>
            <button
                class="ctl ctl--prev pressable focus-ring"
                type="button"
                ?disabled=${this._page <= 1 || this._busy}
                @click=${() => this._turnTo(this._page - 1)}
                aria-label=${_('Newer activity')}
            >
                <ol-icon class="ctl__arrow" name="chevron-left" size="sm"></ol-icon> <span class="ctl__text">${_('Newer')}</span>
            </button>
            <button
                class="ctl ctl--next pressable focus-ring"
                type="button"
                ?disabled=${!this._hasMore || this._busy}
                @click=${() => this._turnTo(this._page + 1)}
                aria-label=${_('Older activity')}
            >
                <span class="ctl__text">${_('Older')}</span> <ol-icon class="ctl__arrow" name="chevron-right" size="sm"></ol-icon>
            </button>
        </nav>`;
    }

    _renderByline(work) {
        if (!work.author) return _('Unknown author');
        const plain = fmt(_('by %(name)s'), { name: work.author });
        const authorHref = safeHref(work.author_key);
        if (!authorHref) return plain;
        const template = _('by %(link_start)s%(name)s%(link_end)s');
        const linkStart = '%(link_start)s';
        const linkEnd = '%(link_end)s';
        const start = template.indexOf(linkStart);
        const end = start === -1 ? -1 : template.indexOf(linkEnd, start + linkStart.length);
        if (start === -1 || end === -1) return plain;
        const beforeText = fmt(template.slice(0, start), { name: work.author });
        const insideText = fmt(template.slice(start + linkStart.length, end), { name: work.author });
        const afterText = fmt(template.slice(end + linkEnd.length), { name: work.author });
        if (!insideText.trim()) return plain;
        return html`${beforeText}<a class="focus-ring" href=${authorHref}>${insideText}</a>${afterText}`;
    }

    _renderCard(item) {
        const work = item.work || {};
        const following = this._following.has(item.username);
        const isViewer = item.username === this.viewerUsername;
        const canFollow = !isViewer && !item.synthetic && Boolean(item.username);
        const coverSrc = work.cover_id ? `${COVERS_BASE}/${work.cover_id}-M.jpg` : '';
        const workHref = safeHref(work.key);
        const patronHref = item.synthetic ? '' : safeHref(item.patron_url);
        const shelfHref = safeHref(item.shelf_url);
        const bookTitle = work.title || _('Untitled');
        const profileLabel = fmt(_("%(username)s's profile"), { username: item.username });
        const followAriaLabel = following
            ? fmt(_('Following %(username)s'), { username: item.username })
            : fmt(_('Follow %(username)s'), { username: item.username });
        const when = formatRelativeParts(item.created);
        const viewerKey = this.viewerUsername ? `/people/${this.viewerUsername}` : '';
        const orphan = orphanedEditionKey(work.key);
        const actionKey = orphan || (workHref ? work.key : '');
        const workId = actionKey ? actionKey.split('/').pop() : '';
        const shelfState = workId ? this._shelfStates.get(workId) : null;
        const avatarImg = html`<img
            class="avatar"
            src=${safeHref(item.avatar_url) || FALLBACK_AVATAR}
            alt=""
            loading="lazy"
            @error=${e => {
                e.target.src = FALLBACK_AVATAR;
            }}
        />`;

        return html`<article class="card" data-type=${item.type || 'shelf_change'}>
            <div class="head">
                ${
                    !patronHref
                        ? html`<span class="gutter">${avatarImg}</span>`
                        : html`<a class="gutter focus-ring" href=${patronHref} aria-label=${profileLabel}>${avatarImg}</a>`
                }
                ${
                    canFollow
                        ? html`<ol-button
                              class="follow"
                              variant="primary"
                              size="small"
                              ?selected=${following}
                              aria-label=${followAriaLabel}
                              @click=${() => this._toggleFollow(item.username)}
                          >
                              ${following ? _('Following') : _('Follow')}
                          </ol-button>`
                        : nothing
                }
                <p class="sentence">
                    ${
                        !patronHref
                            ? html`<span class="handle">${item.username}</span>`
                            : html`<a class="handle focus-ring" href=${patronHref}>${item.username}</a>`
                    }
                    ${shelfHref ? html`<a class="verb focus-ring" href=${shelfHref}>${item.label}</a>` : html`<span class="verb">${item.label}</span>`}
                </p>
                ${
                    when
                        ? html`<time class="when" datetime=${ifDefined(item.created || undefined)} title=${when.long} aria-label=${when.long}
                              >${when.short}</time
                          >`
                        : nothing
                }
            </div>

            <div class="content">
                <ol-book-cover
                    class="cover"
                    size="small"
                    src=${coverSrc}
                    book-title=${work.title || ''}
                    authors=${work.author || ''}
                    year=${work.first_publish_year ? String(work.first_publish_year) : ''}
                    href=${workHref}
                ></ol-book-cover>
                <div class="body">
                    ${workHref ? html`<a class="title focus-ring" href=${workHref}>${bookTitle}</a>` : html`<span class="title">${bookTitle}</span>`}
                    <span class="byline">${this._renderByline(work)}</span>
                    ${
                        actionKey
                            ? html`<div class="actions">
                                  <ol-shelf-button
                                      work-key=${actionKey}
                                      book-title=${work.title || ''}
                                      user-key=${viewerKey}
                                      .shelf=${shelfState?.shelf ?? null}
                                      .rating=${shelfState?.rating ?? null}
                                      .readDate=${shelfState?.read_date ?? null}
                                      .eventId=${shelfState?.event_id ?? null}
                                      ?lists-only=${Boolean(orphan)}
                                      ?pending=${Boolean(workId && this._pendingWorks.has(workId))}
                                  ></ol-shelf-button>
                              </div>`
                            : nothing
                    }
                </div>
            </div>
        </article>`;
    }

    render() {
        let inner;
        if (this._loading) {
            inner = html`<div class="state" aria-busy="true">${_('Loading activity…')}</div>`;
        } else if (this._error) {
            inner = html`<div class="state">
                <p class="state__message">${_('Could not load the activity feed.')}</p>
                <ol-button variant="ghost" @click=${() => this._load()}>${_('Retry')}</ol-button>
            </div>`;
        } else if (!this._items.length && this._page > 1) {
            inner = html`
                <div class="state" aria-live="polite">${_('No more activity.')}</div>
                ${this._renderControls()}
            `;
        } else if (!this._items.length) {
            inner = html`<div class="state">${_('No recent activity yet. Follow other readers and their updates will show up here.')}</div>`;
        } else {
            inner = html`
                <div
                    class="feed feed--showcase"
                    aria-live="polite"
                    aria-busy=${this._busy}
                    @touchstart=${e => (this._touchX = e.changedTouches[0].clientX)}
                    @touchend=${e => this._onTouchEnd(e)}
                >
                    ${this._items.map(item => html`<div class="slot">${this._renderCard(item)}</div>`)}
                </div>
                ${this._renderControls()}
            `;
        }

        const headingHref = safeHref(this.headingHref);
        if (!this.heading) return inner;
        return html`<section class="panel">
            <header class="panel__head">
                <h2>${headingHref ? html`<a class="focus-ring" href=${headingHref}>${this.heading}</a>` : this.heading}</h2>
                <slot name="panel-action"></slot>
            </header>
            ${inner}
        </section>`;
    }

    static styles = [
        pressable,
        focusRing,
        css`
            *,
            *::before,
            *::after {
                box-sizing: border-box;
            }

            :host {
                box-sizing: border-box;
                display: block;
                font-family: inherit;
                color: var(--color-text);
            }

            a {
                color: inherit;
            }

            .panel {
                border: var(--border-card);
                border-radius: var(--border-radius-card);
                background: var(--color-surface-sunken);
                padding: var(--spacing-inset-md) var(--spacing-inset-lg);
            }

            .panel__head {
                display: flex;
                align-items: baseline;
                justify-content: space-between;
                gap: var(--spacing-inline-lg);
                margin-block-end: var(--spacing-stack-md);
            }

            .panel__head h2 {
                margin: 0;
                font-size: var(--font-size-overline);
                font-weight: var(--font-weight-overline);
                letter-spacing: var(--letter-spacing-overline);
                text-transform: var(--text-transform-overline);
                color: var(--color-text-heading);
            }

            .panel__head a {
                text-decoration: none;
            }

            .state {
                padding: var(--spacing-inset-xl);
                text-align: center;
                color: var(--color-text-muted);
            }

            .state__message {
                margin: 0;
                margin-block-end: var(--spacing-stack-sm);
            }

            .feed--showcase {
                display: grid;
                grid-template-columns: repeat(3, minmax(0, 1fr));
                gap: var(--spacing-inline-xl);
                align-items: stretch;
                margin-block-end: var(--spacing-stack-lg);
            }

            .slot {
                display: flex;
                flex-direction: column;
                min-width: 0;
            }

            .card {
                display: flex;
                flex-direction: column;
                gap: var(--spacing-stack-sm);
                min-width: 0;
                background: var(--color-surface-raised);
                border: var(--border-card);
                border-radius: var(--border-radius-card);
                padding: var(--spacing-inset-md) var(--spacing-inset-lg);
                height: 100%;
                flex: 1;
            }

            .head {
                display: grid;
                grid-template-columns: auto 1fr auto;
                grid-template-areas:
                    'gutter . follow'
                    'sentence sentence when';
                row-gap: var(--spacing-stack-xs);
                column-gap: var(--spacing-inline-md);
                align-items: center;
            }

            .gutter {
                grid-area: gutter;
                display: flex;
                flex-shrink: 0;
                border-radius: var(--border-radius-avatar);
            }

            .avatar {
                width: 32px;
                height: 32px;
                border-radius: var(--border-radius-avatar);
                object-fit: cover;
                background: var(--color-surface-sunken);
            }

            .sentence {
                grid-area: sentence;
                margin: 0;
                min-width: 0;
                display: flex;
                flex-wrap: wrap;
                gap: var(--spacing-inline-sm);
                align-items: baseline;
                font-size: var(--font-size-body-medium);
            }

            .handle {
                max-width: 100%;
                font-weight: var(--font-weight-semibold);
                text-decoration: none;
                white-space: nowrap;
                overflow: hidden;
                text-overflow: ellipsis;
            }

            .verb {
                color: var(--color-link);
                text-decoration: none;
            }

            .when {
                grid-area: when;
                color: var(--color-text-muted);
                font-size: var(--font-size-body-small);
                align-self: baseline;
                white-space: nowrap;
            }

            .follow {
                grid-area: follow;
                justify-self: end;
            }

            .content {
                display: flex;
                gap: var(--spacing-inline-lg);
                min-width: 0;
                flex: 1;
                border-block-start: var(--border-divider);
                padding-block-start: var(--spacing-inset-sm);
            }

            .cover {
                flex-shrink: 0;
                width: 62px;
                align-self: flex-start;
            }

            .body {
                min-width: 0;
                display: flex;
                flex-direction: column;
                gap: var(--spacing-stack-xs);
                flex: 1;
            }

            .title {
                font-weight: var(--font-weight-semibold);
                line-height: var(--line-height-heading);
                text-decoration: none;
                font-size: var(--font-size-title-medium);
                color: var(--color-text-heading);
                overflow: hidden;
                display: -webkit-box;
                -webkit-line-clamp: 2;
                -webkit-box-orient: vertical;
            }

            .byline {
                font-size: var(--font-size-body-small);
                color: var(--color-text-muted);
                white-space: nowrap;
                overflow: hidden;
                text-overflow: ellipsis;
            }

            .byline a {
                text-decoration: none;
            }

            .actions {
                display: flex;
                flex-wrap: wrap;
                gap: var(--spacing-inline-sm);
                margin-block-start: auto;
                padding-block-start: var(--spacing-inset-xs);
            }

            .actions ol-shelf-button {
                flex: 1;
                min-width: 0;
            }

            .controls {
                display: flex;
                justify-content: flex-end;
                align-items: center;
                gap: var(--spacing-inline-md);
                padding-block-start: var(--spacing-inset-xs);
            }

            .ctl {
                font-family: var(--font-family-button);
                font-size: var(--font-size-label-large);
                font-weight: var(--font-weight-button);
                display: inline-flex;
                align-items: center;
                justify-content: center;
                gap: var(--spacing-icon-gap);
                min-height: var(--control-height-medium);
                padding: 0 var(--spacing-inset-md);
                border: var(--border-width-control) solid var(--color-control-border);
                border-radius: var(--border-radius-pill);
                background: var(--color-control-bg);
                color: inherit;
                cursor: pointer;
                user-select: none;
                transition: transform var(--duration-press);
            }

            .ctl--refresh {
                min-width: var(--control-height-medium);
                padding: 0;
                --_press-scale: var(--press-scale-compact);
            }

            :host(:dir(rtl)) .ctl__arrow {
                transform: scaleX(-1);
            }

            @media (hover: hover) and (pointer: fine) {
                .panel__head a:hover,
                a.handle:hover,
                a.verb:hover,
                .title:hover,
                .byline a:hover {
                    text-decoration: underline;
                }
                .ctl:hover:not(:disabled) {
                    background: var(--color-control-hover);
                    border-color: var(--color-border-hover);
                    color: var(--color-primary);
                }
            }

            @media (prefers-reduced-motion: reduce) {
                .ctl {
                    transition: none;
                }
                .pressable:not(:disabled):active {
                    transform: none;
                }
            }

            .ctl:disabled {
                color: var(--color-disabled-fg);
                cursor: not-allowed;
                border-color: var(--color-border-subtle);
                background: var(--color-surface-sunken);
            }

            /* --width-breakpoint-tablet */
            @media (max-width: 767px) {
                .feed--showcase {
                    grid-template-columns: 1fr;
                    margin-block-end: var(--spacing-stack-md);
                }
                .feed--showcase .card {
                    height: auto;
                }
                .feed--showcase .content {
                    flex: 0 1 auto;
                }
                .controls {
                    justify-content: stretch;
                }
                .ctl--prev,
                .ctl--next {
                    flex: 1;
                    justify-content: center;
                }
            }
        `
    ];
}

customElements.define('ol-social-feed', OlSocialFeed);
