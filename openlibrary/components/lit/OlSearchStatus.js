import { LitElement, html, css, nothing } from 'lit';
import './OlIcon.js';
import { _, fmt } from '../../plugins/openlibrary/js/i18n.js';

const POLL_MS = 60 * 1000;
const UNITS = [
    ['day', 86400],
    ['hour', 3600],
    ['minute', 60]
];

/**
 * How up to date search is: which edits it has, and how many are still waiting.
 *
 * The server renders it with the values `/search/status.json` returned, so it is
 * right on first paint; with `live` it fetches that endpoint again every minute
 * while the tab is visible. Times show in the reader's own time zone.
 *
 * The `notice` variant renders nothing unless search is behind or stopped, so a
 * page can include it unconditionally and it disappears once search catches up.
 *
 * @element ol-search-status
 *
 * @prop {"section" | "notice"} variant - Default: "section". "section" is the full
 *     summary for /status; "notice" is one line for the top of search results.
 * @prop {"ok" | "behind" | "stalled" | "unknown"} state - Default: "unknown"
 * @prop {String} upToDateThrough - ISO time: every edit made before it is in search
 * @prop {Number} transactionsLeft - Saved edits search hasn't taken in yet
 * @prop {String} updaterLastSeen - ISO time the search updater last saved its progress
 * @prop {String} catchUpAt - ISO time search should catch up, at its recent pace. Shown only while behind
 * @prop {Boolean} live - Refresh from /search/status.json every minute
 *
 * @example
 * <ol-search-status variant="notice" state="behind" up-to-date-through="2026-12-09T07:13:00Z"
 *     transactions-left="134214" updater-last-seen="2026-12-10T00:15:40Z" live></ol-search-status>
 */
export class OlSearchStatus extends LitElement {
    static properties = {
        variant: { type: String, reflect: true },
        state: { type: String, reflect: true },
        upToDateThrough: { type: String, attribute: 'up-to-date-through' },
        transactionsLeft: { type: Number, attribute: 'transactions-left' },
        updaterLastSeen: { type: String, attribute: 'updater-last-seen' },
        catchUpAt: { type: String, attribute: 'catch-up-at' },
        live: { type: Boolean }
    };

    static styles = css`
        :host {
            display: block;
            font-size: var(--font-size-body-medium);
            line-height: var(--line-height-body);
            color: var(--color-text);
        }

        :host([hidden]),
        :host([variant='notice']:not([state='behind']):not([state='stalled'])) {
            display: none;
        }

        p,
        dl,
        dd {
            margin: 0;
        }

        .badge {
            display: inline-flex;
            align-items: center;
            gap: var(--spacing-inline-sm);
            padding: var(--spacing-3xs) var(--spacing-inline-md);
            border: 1px solid var(--color-border-subtle);
            border-radius: var(--border-radius-badge);
            background: var(--color-surface-sunken);
            font-size: var(--font-size-body-small);
            font-weight: var(--font-weight-medium);
            line-height: var(--line-height-meta);
            color: var(--color-text-secondary);
            white-space: nowrap;
        }

        .badge::before {
            content: '';
            width: 8px;
            aspect-ratio: 1;
            border-radius: var(--border-radius-pill);
            background: var(--color-neutral-object);
        }

        :host([state='ok']) .badge {
            border-color: var(--color-success-border);
            background: var(--color-success-bg);
            color: var(--color-success-fg);
        }

        :host([state='ok']) .badge::before {
            background: var(--color-success-object);
        }

        :host([state='behind']) .badge {
            border-color: var(--color-warning-border);
            background: var(--color-warning-bg);
            color: var(--color-warning-fg);
        }

        :host([state='behind']) .badge::before {
            background: var(--color-warning-object);
        }

        :host([state='stalled']) .badge {
            border-color: var(--color-error-border);
            background: var(--color-error-bg);
            color: var(--color-error-fg);
        }

        :host([state='stalled']) .badge::before {
            background: var(--color-error-object);
        }

        .section {
            display: grid;
            gap: var(--spacing-stack-sm);
            justify-items: start;
        }

        .headline {
            font-size: var(--font-size-body-large);
            text-wrap: pretty;
        }

        .summary {
            color: var(--color-text-secondary);
        }

        .facts {
            display: grid;
            grid-template-columns: minmax(7rem, max-content) minmax(0, 1fr);
            gap: var(--spacing-stack-xs) var(--spacing-inline-xl);
            margin-block-start: var(--spacing-stack-xs);
        }

        .facts dt {
            color: var(--color-text-secondary);
        }

        .notice {
            display: flex;
            align-items: flex-start;
            gap: var(--spacing-inline-md);
            padding: var(--spacing-inset-sm) var(--spacing-inset-md);
            border: 1px solid var(--color-warning-border);
            border-radius: var(--border-radius-card);
            background: var(--color-warning-bg);
            color: var(--color-text);
        }

        .notice ol-icon {
            flex: none;
            margin-block-start: var(--spacing-3xs);
            color: var(--color-warning-fg);
        }

        .notice a {
            color: var(--color-link);
        }
    `;

    constructor() {
        super();
        this.variant = 'section';
        this.state = 'unknown';
        this.upToDateThrough = '';
        this.transactionsLeft = 0;
        this.updaterLastSeen = '';
        this.catchUpAt = '';
        this.live = false;
    }

    connectedCallback() {
        super.connectedCallback();
        if (this.live) {
            this._timer = setInterval(() => this._refresh(), POLL_MS);
        }
    }

    disconnectedCallback() {
        super.disconnectedCallback();
        clearInterval(this._timer);
    }

    async _refresh() {
        if (document.hidden) return;
        try {
            const response = await fetch('/search/status.json');
            if (response.ok) {
                const status = await response.json();
                this.state = status.state;
                this.upToDateThrough = status.up_to_date_through;
                this.transactionsLeft = status.transactions_left;
                this.updaterLastSeen = status.updater_last_seen;
                this.catchUpAt = status.catch_up_at;
            }
        } catch {
            // A missed refresh keeps the last values; the next tick tries again.
        }
        // Re-render even when nothing changed, so "2 minutes ago" keeps counting.
        this.requestUpdate();
    }

    get _lang() {
        return document.documentElement.lang || undefined;
    }

    _time(iso) {
        return new Intl.DateTimeFormat(this._lang, {
            month: 'long',
            day: 'numeric',
            hour: 'numeric',
            minute: '2-digit',
            timeZoneName: 'short'
        }).format(new Date(iso));
    }

    _ago(iso) {
        const seconds = Math.round((new Date(iso) - Date.now()) / 1000);
        const format = new Intl.RelativeTimeFormat(this._lang, { numeric: 'auto' });
        for (const [unit, size] of UNITS) {
            if (Math.abs(seconds) >= size) return format.format(Math.round(seconds / size), unit);
        }
        return format.format(seconds, 'second');
    }

    _catchUp() {
        return this.catchUpAt ? fmt(_('At this pace, search will catch up %(time)s.'), { time: this._ago(this.catchUpAt) }) : '';
    }

    _renderNotice() {
        const time = this._time(this.upToDateThrough);
        const text =
            this.state === 'stalled'
                ? fmt(_('Search has stopped taking in changes. Changes made after %(time)s may not show up yet.'), { time })
                : fmt(_('Search is running behind. Changes made after %(time)s may not show up yet.'), { time });
        return html`<p class="notice" role="status">
            <ol-icon name="clock" size="sm"></ol-icon>
            <span>${text} ${this._catchUp()} <a href="/status">${_('Details')}</a></span>
        </p>`;
    }

    _renderSection() {
        const labels = {
            ok: [_('Up to date'), _('New edits show up in search within minutes.')],
            behind: [_('Behind'), _("Edits made since then don't show up in search yet. They will once search catches up.")],
            stalled: [_('Stopped'), _("Search hasn't taken in any edits for a while. Edits made since then don't show up in search yet.")],
            unknown: [_('Unknown'), _("This server can't tell how up to date search is.")]
        };
        const [label, summary] = labels[this.state];
        // Only the badge is live: the facts change every minute as the clock moves.
        return html`<div class="section">
            <span class="badge" aria-live="polite">${label}</span>
            ${
                this.upToDateThrough
                    ? html`<p class="headline">${fmt(_('Search has every edit made before %(time)s.'), { time: this._time(this.upToDateThrough) })}</p>`
                    : nothing
            }
            <p class="summary">${summary} ${this._catchUp()}</p>
            ${
                this.upToDateThrough
                    ? html`<dl class="facts">
                          <dt>${_('Newest edit in search')}</dt>
                          <dd>${this._ago(this.upToDateThrough)}</dd>
                          <dt>${_('Edits waiting')}</dt>
                          <dd>${this.transactionsLeft.toLocaleString(this._lang)}</dd>
                          <dt>${_('Last update')}</dt>
                          <dd>${this._ago(this.updaterLastSeen)}</dd>
                      </dl>`
                    : nothing
            }
        </div>`;
    }

    render() {
        if (this.variant === 'notice') {
            return this.state === 'behind' || this.state === 'stalled' ? this._renderNotice() : nothing;
        }
        return this._renderSection();
    }
}

customElements.define('ol-search-status', OlSearchStatus);
