/**
 * Unit and accessibility tests for <ol-social-feed>:
 * - Renders feed activity items (actor handle, verb, book cover, title, accessible time)
 * - Follow button state, toggle, and error rollback
 * - Showcase controls (paging, refresh, end-of-feed state)
 * - Empty, error, and axe-core accessibility compliance
 */
import { checkA11y, cleanup, setupComponentEnv } from '../../../openlibrary/components/test-utils/a11y.js';
import '../../../openlibrary/components/lit/OlSocialFeed.js';

const MOCK_ACTIVITY = [
    {
        type: 'shelf_change',
        username: 'ada_reader',
        patron_url: '/people/ada_reader',
        avatar_url: '/people/ada_reader/avatar',
        created: new Date(Date.now() - 3600 * 1000).toISOString(),
        label: 'added to Want to Read',
        shelf_url: '/people/ada_reader/books/want-to-read',
        work: {
            key: '/works/OL123W',
            title: 'Dune',
            author: 'Frank Herbert',
            cover_id: 101010
        }
    },
    {
        type: 'shelf_change',
        username: 'mek_reader',
        patron_url: '/people/mek_reader',
        avatar_url: '/people/mek_reader/avatar',
        created: new Date(Date.now() - 7200 * 1000).toISOString(),
        label: 'is Currently Reading',
        shelf_url: '/people/mek_reader/books/currently-reading',
        work: {
            key: '/works/OL456W',
            title: 'Foundation',
            author: 'Isaac Asimov',
            cover_id: 202020
        }
    }
];

beforeEach(() => {
    setupComponentEnv();
    globalThis.ResizeObserver ??= class {
        observe() {}
        disconnect() {}
    };
    globalThis.fetch = vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
            scope: 'public',
            following: false,
            page: 1,
            activity: MOCK_ACTIVITY
        })
    });
});

afterEach(() => {
    document.body.innerHTML = '';
    delete window.OL_I18N;
    vi.restoreAllMocks();
});

async function mount(attrs = {}) {
    const el = document.createElement('ol-social-feed');
    Object.assign(el, attrs);
    document.body.appendChild(el);
    await el.updateComplete;
    // Allow any async _load() promise to resolve and re-render
    await new Promise(resolve => setTimeout(resolve, 10));
    await el.updateComplete;
    for (const child of el.shadowRoot?.querySelectorAll('*') ?? []) {
        if (child.updateComplete) await child.updateComplete;
    }
    return el;
}

const q = (el, selector) => el.renderRoot.querySelector(selector);
const qAll = (el, selector) => el.renderRoot.querySelectorAll(selector);

describe('ol-social-feed rendering', () => {
    test('renders cards for each activity item', async () => {
        const el = await mount({ apiUrl: '/api/internal/activity/feed.json' });
        const cards = qAll(el, '.card');
        expect(cards.length).toBe(2);

        const firstCard = cards[0];
        expect(firstCard.querySelector('.handle').textContent.trim()).toBe('ada_reader');
        expect(firstCard.querySelector('.verb').textContent.trim()).toBe('added to Want to Read');
        expect(firstCard.querySelector('.title').textContent.trim()).toBe('Dune');
        expect(firstCard.querySelector('.byline').textContent).toContain('Frank Herbert');

        const cover = firstCard.querySelector('ol-book-cover.cover');
        expect(cover).not.toBeNull();
        expect(cover.getAttribute('src')).toBe('https://covers.openlibrary.org/b/id/101010-M.jpg');
        expect(cover.getAttribute('book-title')).toBe('Dune');
        expect(cover.getAttribute('authors')).toBe('Frank Herbert');
        expect(cover.getAttribute('href')).toBe('/works/OL123W');
        expect(cover.getAttribute('size')).toBe('small');

        const coverImg = cover.shadowRoot.querySelector('img');
        expect(coverImg.getAttribute('src')).toBe('https://covers.openlibrary.org/b/id/101010-M.jpg');
        expect(coverImg.getAttribute('alt')).toContain('Dune');
        expect(firstCard.querySelector('.gutter').getAttribute('aria-label')).toBe("ada_reader's profile");

        const shelfBtn = firstCard.querySelector('.actions ol-shelf-button');
        expect(shelfBtn).not.toBeNull();
        expect(shelfBtn.getAttribute('work-key')).toBe('/works/OL123W');

        const timeEl = firstCard.querySelector('time.when');
        expect(timeEl.getAttribute('datetime')).toBe(MOCK_ACTIVITY[0].created);
        expect(timeEl.textContent.trim()).toMatch(/1h ago/);
        expect(timeEl.getAttribute('title')).toMatch(/hour/);
        expect(timeEl.getAttribute('aria-label')).toBe(timeEl.getAttribute('title'));
    });

    test('follow button initializes in unfollowed state and toggles on click', async () => {
        const el = await mount({ viewerUsername: 'current_patron' });
        const followBtn = q(el, '.follow');
        const sentence = q(el, '.sentence');
        expect(Boolean(followBtn.compareDocumentPosition(sentence) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
        expect(followBtn.hasAttribute('selected')).toBe(false);
        expect(followBtn.getAttribute('aria-label')).toBe('Follow ada_reader');
        expect(followBtn.textContent.trim()).toBe('Follow');

        followBtn.click();
        await el.updateComplete;

        expect(followBtn.hasAttribute('selected')).toBe(true);
        expect(followBtn.getAttribute('aria-label')).toBe('Following ada_reader');
        expect(followBtn.textContent.trim()).toBe('Following');
    });

    test('seeds initial follow state from follows.json and feed payload', async () => {
        globalThis.fetch = vi.fn().mockImplementation(async url => {
            if (String(url).includes('/follows.json')) {
                return {
                    ok: true,
                    json: async () => [{ publisher: 'ada_reader', disabled: false }]
                };
            }
            return {
                ok: true,
                json: async () => ({
                    scope: 'public',
                    following: [],
                    page: 1,
                    activity: [MOCK_ACTIVITY[0], { ...MOCK_ACTIVITY[1], following: true }]
                })
            };
        });

        const el = await mount({ viewerUsername: 'current_patron' });
        const followCalls = globalThis.fetch.mock.calls.filter(([url]) => String(url).includes('/follows.json'));
        expect(followCalls.length).toBe(1);
        const followBtns = qAll(el, '.follow');
        expect(followBtns.length).toBe(2);
        expect(followBtns[0].hasAttribute('selected')).toBe(true);
        expect(followBtns[0].textContent.trim()).toBe('Following');
        expect(followBtns[1].hasAttribute('selected')).toBe(true);
        expect(followBtns[1].textContent.trim()).toBe('Following');

        el.viewerUsername = 'other_patron';
        await el.updateComplete;
        await new Promise(resolve => setTimeout(resolve, 10));
        await el.updateComplete;
        const followCallsAfter = globalThis.fetch.mock.calls.filter(([url]) => String(url).includes('/follows.json'));
        expect(followCallsAfter.length).toBe(2);
        expect(String(followCallsAfter[1][0])).toContain('/people/other_patron/follows.json');
    });

    test('showcase variant renders paging controls and handles page navigation', async () => {
        globalThis.fetch = vi.fn().mockResolvedValue({
            ok: true,
            json: async () => ({
                scope: 'public',
                following: false,
                page: 1,
                activity: [
                    ...MOCK_ACTIVITY,
                    {
                        type: 'shelf_change',
                        username: 'third_reader',
                        patron_url: '/people/third_reader',
                        avatar_url: '/people/third_reader/avatar',
                        created: new Date().toISOString(),
                        label: 'shelved recently',
                        work: { key: '/works/OL789W', title: 'Neuromancer', author: 'William Gibson' }
                    }
                ]
            })
        });

        const el = await mount({ controls: true });
        const controls = q(el, '.controls');
        expect(controls).not.toBeNull();

        const refreshBtn = q(el, '.ctl--refresh');
        expect(refreshBtn.querySelector('ol-icon').getAttribute('name')).toBe('redo');

        const prevBtn = q(el, '.ctl--prev');
        expect(prevBtn).not.toBeNull();
        expect(prevBtn.querySelector('ol-icon').getAttribute('name')).toBe('chevron-left');
        expect(prevBtn.textContent).toContain('Newer');
        expect(prevBtn.disabled).toBe(true);

        const olderBtn = q(el, '.ctl--next');
        expect(olderBtn).not.toBeNull();
        expect(olderBtn.querySelector('ol-icon').getAttribute('name')).toBe('chevron-right');
        expect(olderBtn.textContent).toContain('Older');
        expect(olderBtn.disabled).toBe(false);

        olderBtn.click();
        await el.updateComplete;
        expect(el._page).toBe(2);
    });

    test('renders empty state message when activity is empty', async () => {
        globalThis.fetch = vi.fn().mockResolvedValue({
            ok: true,
            json: async () => ({
                scope: 'public',
                following: false,
                page: 1,
                activity: []
            })
        });

        const el = await mount();
        const state = q(el, '.state');
        expect(state).not.toBeNull();
        expect(state.textContent).toContain('No recent activity yet');
    });

    test('gracefully renders works from trending/now.json format', async () => {
        globalThis.fetch = vi.fn().mockResolvedValue({
            ok: true,
            json: async () => ({
                query: '/trending/now',
                works: [
                    {
                        key: '/works/OL999W',
                        title: 'Trending Masterpiece',
                        author_name: ['Great Author'],
                        author_key: ['OL999A'],
                        cover_i: 99999
                    }
                ]
            })
        });

        const el = await mount({ apiUrl: '/trending/now.json' });
        const cards = qAll(el, '.card');
        expect(cards.length).toBe(1);
        expect(cards[0].querySelector('.title').textContent.trim()).toBe('Trending Masterpiece');
        expect(cards[0].querySelector('.byline').textContent.trim()).toBe('by Great Author');
        expect(cards[0].querySelector('.byline a').getAttribute('href')).toBe('/authors/OL999A');
        expect(cards[0].querySelector('.byline a').classList.contains('focus-ring')).toBe(true);
        expect(cards[0].querySelector('.handle').textContent.trim()).toBe('community');
        expect(cards[0].querySelector('a.handle')).toBeNull();
        expect(cards[0].querySelector('a.gutter')).toBeNull();
        expect(cards[0].querySelector('.follow')).toBeNull();
        expect(cards[0].querySelector('ol-book-cover.cover').getAttribute('href')).toBe('/works/OL999W');
        expect(cards[0].querySelector('.actions ol-shelf-button').getAttribute('work-key')).toBe('/works/OL999W');
    });

    test('handles empty author arrays in trending/now.json and avoids empty byline links', async () => {
        window.OL_I18N = {
            'by %(link_start)s%(name)s%(link_end)s': 'par %(name)s'
        };
        globalThis.fetch = vi.fn().mockResolvedValue({
            ok: true,
            json: async () => ({
                query: '/trending/now',
                works: [
                    {
                        key: '/works/OL100W',
                        title: 'No Author Metadata',
                        author_name: [],
                        author_key: []
                    },
                    {
                        key: '/works/OL200W',
                        title: 'Missing Marker Translation',
                        author_name: ['Ada Lovelace'],
                        author_key: ['/authors/OL200A']
                    }
                ]
            })
        });

        const el = await mount({ apiUrl: '/trending/now.json' });
        const cards = qAll(el, '.card');
        expect(cards[0].querySelector('.byline').textContent.trim()).toBe('Unknown author');
        expect(cards[0].querySelector('.byline a')).toBeNull();
        expect(cards[1].querySelector('.byline').textContent.trim()).toBe('by Ada Lovelace');
        expect(cards[1].querySelector('.byline a')).toBeNull();
    });

    test('hydrates shelf button state from ReadingState and syncs on book state change', async () => {
        globalThis.fetch = vi.fn().mockImplementation(async url => {
            const u = String(url);
            if (u.includes('ReadingState')) {
                return {
                    ok: true,
                    json: async () => ({
                        works: {
                            OL123W: { shelf: 1, rating: 4, read_date: '2026-02-01', event_id: 42 },
                            OL456W: null
                        }
                    })
                };
            }
            if (u.includes('/follows.json')) {
                return { ok: true, json: async () => [] };
            }
            return {
                ok: true,
                json: async () => ({
                    scope: 'public',
                    following: false,
                    page: 1,
                    activity: MOCK_ACTIVITY
                })
            };
        });

        const el = await mount({ viewerUsername: 'current_patron' });
        const shelfBtn = qAll(el, 'ol-shelf-button')[0];
        expect(shelfBtn.getAttribute('user-key')).toBe('/people/current_patron');
        expect(shelfBtn.shelf).toBe(1);
        expect(shelfBtn.rating).toBe(4);
        expect(shelfBtn.readDate).toBe('2026-02-01');
        expect(shelfBtn.eventId).toBe(42);
        expect(shelfBtn.pending).toBe(false);

        document.dispatchEvent(
            new CustomEvent('ol-book-state-change', {
                detail: { key: '/works/OL123W', shelf: null, rating: 4 }
            })
        );
        await el.updateComplete;
        expect(shelfBtn.shelf).toBeNull();
        expect(shelfBtn.readDate).toBeNull();
        expect(shelfBtn.eventId).toBeNull();
    });

    test('ignores stale responses when a newer feed load supersedes an older one', async () => {
        const requests = [];
        globalThis.fetch = vi.fn(
            (url, init) =>
                new Promise((resolve, reject) => {
                    requests.push({ url: String(url), init, resolve, reject });
                })
        );

        const el = document.createElement('ol-social-feed');
        el.refreshInterval = 0;
        document.body.appendChild(el);
        await el.updateComplete;

        const first = requests[0];
        el._page = 2;
        const secondLoad = el._load();
        const second = requests[1];
        expect(first.init.signal.aborted).toBe(true);

        second.resolve({
            ok: true,
            json: async () => ({
                page: 2,
                activity: [
                    {
                        ...MOCK_ACTIVITY[1],
                        work: { key: '/works/OL999W', title: 'Newer Page Book', author: 'Author B' }
                    }
                ]
            })
        });
        await secondLoad;

        first.resolve({
            ok: true,
            json: async () => ({
                page: 1,
                activity: [MOCK_ACTIVITY[0]]
            })
        });
        await new Promise(resolve => setTimeout(resolve, 10));
        await el.updateComplete;

        expect(el._items.length).toBe(1);
        expect(el._items[0].work.title).toBe('Newer Page Book');
    });

    test('renders error state with retry button when fetch fails', async () => {
        globalThis.fetch = vi.fn().mockRejectedValue(new Error('Network error'));

        const el = await mount();
        const state = q(el, '.state');
        expect(state).not.toBeNull();
        expect(state.textContent).toContain('Could not load the activity feed.');
        expect(q(el, '.state ol-button').textContent.trim()).toBe('Retry');
    });

    test('reverts follow state when follow request fails', async () => {
        const el = await mount({ viewerUsername: 'current_patron' });
        globalThis.fetch = vi.fn().mockResolvedValue({ ok: false, status: 500 });

        const followBtn = q(el, '.follow');
        followBtn.click();
        await el.updateComplete;
        await new Promise(resolve => setTimeout(resolve, 10));
        await el.updateComplete;

        expect(followBtn.hasAttribute('selected')).toBe(false);
        expect(followBtn.getAttribute('aria-label')).toBe('Follow ada_reader');
        expect(followBtn.textContent.trim()).toBe('Follow');
    });

    test('reverts follow state when follow POST redirects to login', async () => {
        const el = await mount({ viewerUsername: 'current_patron' });
        globalThis.fetch = vi.fn().mockResolvedValue({
            ok: true,
            status: 200,
            redirected: true,
            url: 'https://openlibrary.org/account/login?redir_url=%2Fpeople%2Fcurrent_patron%2Ffollows.json'
        });

        const followBtn = q(el, '.follow');
        followBtn.click();
        await el.updateComplete;
        await new Promise(resolve => setTimeout(resolve, 10));
        await el.updateComplete;

        const [, init] = globalThis.fetch.mock.calls[0];
        expect(init.redirect).toBeUndefined();
        expect(init.body.get('redir_url')).toBe('/people/current_patron/follows.json');
        expect(followBtn.hasAttribute('selected')).toBe(false);
        expect(followBtn.textContent.trim()).toBe('Follow');
    });

    test('omits links for unsafe href schemes and control-char bypasses', async () => {
        globalThis.fetch = vi.fn().mockResolvedValue({
            ok: true,
            json: async () => ({
                scope: 'public',
                page: 1,
                activity: [
                    {
                        type: 'shelf_change',
                        username: 'reader',
                        patron_url: '/\t\\evil.com',
                        avatar_url: 'javascript:alert(0)',
                        label: 'shelved recently',
                        shelf_url: '//evil.example/shelf',
                        work: {
                            key: 'java\tscript:alert(2)',
                            title: 'Safe Display Only',
                            author: 'Someone',
                            author_key: '/\r\n\\evil.com'
                        }
                    }
                ]
            })
        });

        const el = await mount();
        const card = q(el, '.card');
        expect(card.querySelector('a')).toBeNull();
        expect(card.querySelector('ol-book-cover').getAttribute('href')).toBe('');
        expect(card.querySelector('img.avatar').getAttribute('src')).toBe('/static/images/icons/avatar_author-lg.png');
    });

    test('swipe left advances to next page and swipe right returns to previous page', async () => {
        globalThis.fetch = vi.fn().mockResolvedValue({
            ok: true,
            json: async () => ({
                scope: 'public',
                following: false,
                page: 1,
                activity: [
                    ...MOCK_ACTIVITY,
                    {
                        type: 'shelf_change',
                        username: 'third_reader',
                        patron_url: '/people/third_reader',
                        avatar_url: '/people/third_reader/avatar',
                        created: new Date().toISOString(),
                        label: 'shelved recently',
                        work: { key: '/works/OL789W', title: 'Neuromancer', author: 'William Gibson' }
                    }
                ]
            })
        });

        const el = await mount({ controls: true });
        expect(el._page).toBe(1);

        const feedEl = q(el, '.feed--showcase');
        const dispatchTouch = (type, clientX) => {
            const event = new Event(type);
            event.changedTouches = [{ clientX }];
            feedEl.dispatchEvent(event);
        };

        dispatchTouch('touchstart', 200);
        dispatchTouch('touchend', 100);
        await new Promise(resolve => setTimeout(resolve, 10));
        await el.updateComplete;
        expect(el._page).toBe(2);

        dispatchTouch('touchstart', 100);
        dispatchTouch('touchend', 200);
        await new Promise(resolve => setTimeout(resolve, 10));
        await el.updateComplete;
        expect(el._page).toBe(1);
    });

    test('renders end-of-feed copy when paging past the last page', async () => {
        const el = await mount({ controls: true });
        globalThis.fetch = vi.fn().mockResolvedValue({
            ok: true,
            json: async () => ({ scope: 'public', following: false, page: 2, activity: [] })
        });

        await el._turnTo(2);
        await el.updateComplete;

        expect(q(el, '.state').textContent).toContain('No more activity.');
        expect(q(el, '.controls')).not.toBeNull();
    });

    test('has no accessibility violations across feed, signed-in, empty, and error states', async () => {
        await mount({ heading: 'Community activity', headingHref: '/trending/now' });
        expect(await checkA11y()).toHaveNoViolations();

        cleanup();
        await mount({ heading: 'Community activity', headingHref: '/trending/now', viewerUsername: 'current_patron' });
        expect(await checkA11y()).toHaveNoViolations();

        cleanup();
        globalThis.fetch = vi.fn().mockResolvedValue({
            ok: true,
            json: async () => ({ scope: 'public', following: false, page: 1, activity: [] })
        });
        await mount();
        expect(await checkA11y()).toHaveNoViolations();

        cleanup();
        globalThis.fetch = vi.fn().mockRejectedValue(new Error('Network error'));
        await mount();
        expect(await checkA11y()).toHaveNoViolations();
    });
});
