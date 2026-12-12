/**
 * Browser-mode tests for <ol-search-status>: what each variant shows for a state,
 * and the live refresh from /search/status.json.
 */
import { afterEach, expect, test, vi } from 'vitest';
import '../../openlibrary/components/lit/OlSearchStatus.js';

const BEHIND = {
    state: 'behind',
    up_to_date_through: '2026-12-09T07:13:00Z',
    lag_seconds: 61000,
    transactions_left: 134214,
    updater_last_seen: '2026-12-10T00:15:40Z'
};

afterEach(() => {
    document.querySelectorAll('ol-search-status').forEach(el => el.remove());
    vi.restoreAllMocks();
    vi.useRealTimers();
});

async function mount(attrs) {
    const el = document.createElement('ol-search-status');
    for (const [name, value] of Object.entries(attrs)) el.setAttribute(name, value);
    document.body.append(el);
    await el.updateComplete;
    return el;
}

function text(el) {
    return el.shadowRoot.textContent.replace(/\s+/g, ' ').trim();
}

test('the notice says search is behind, with a link to the details', async () => {
    const el = await mount({ variant: 'notice', state: 'behind', 'up-to-date-through': BEHIND.up_to_date_through });

    expect(text(el)).toContain('Search is running behind.');
    expect(el.shadowRoot.querySelector('a').getAttribute('href')).toBe('/status');
    expect(el.checkVisibility()).toBe(true);
});

test('the notice says when search should catch up', async () => {
    const catchUpAt = new Date(Date.now() + 2 * 3600 * 1000).toISOString();
    const el = await mount({ variant: 'notice', state: 'behind', 'up-to-date-through': BEHIND.up_to_date_through, 'catch-up-at': catchUpAt });

    expect(text(el)).toContain('At this pace, search will catch up in 2 hours.');
});

test('the notice shows nothing while search is up to date', async () => {
    const el = await mount({ variant: 'notice', state: 'ok', 'up-to-date-through': '2026-12-10T00:13:00Z' });

    expect(text(el)).toBe('');
    expect(el.checkVisibility()).toBe(false);
});

test('the section lists how many edits are waiting', async () => {
    const el = await mount({
        state: 'behind',
        'up-to-date-through': BEHIND.up_to_date_through,
        'transactions-left': '134214',
        'updater-last-seen': BEHIND.updater_last_seen
    });

    expect(text(el)).toContain('Behind');
    expect(text(el)).toContain('Search has every edit made before');
    expect(text(el)).toContain((134214).toLocaleString());
});

test('live refreshes every minute, and the notice goes away once search catches up', async () => {
    vi.useFakeTimers();
    const fetch = vi.spyOn(window, 'fetch').mockResolvedValue(new Response(JSON.stringify({ ...BEHIND, state: 'ok' })));
    const el = await mount({ variant: 'notice', state: 'behind', 'up-to-date-through': BEHIND.up_to_date_through, live: '' });
    expect(text(el)).toContain('Search is running behind.');

    await vi.advanceTimersByTimeAsync(60 * 1000);
    // The response is read after the tick; poll for it on real timers.
    vi.useRealTimers();

    expect(fetch).toHaveBeenCalledWith('/search/status.json');
    await expect.poll(() => el.getAttribute('state')).toBe('ok');
    await el.updateComplete;
    expect(text(el)).toBe('');
});
