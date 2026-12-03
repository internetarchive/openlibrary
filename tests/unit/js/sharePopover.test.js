import { showToast } from '../../../openlibrary/components/lit/toast.js';
import initAnalytics from '../../../openlibrary/plugins/openlibrary/js/ol.analytics.js';
import { initSharePopover } from '../../../openlibrary/plugins/openlibrary/js/share-popover.js';

vi.mock('../../../openlibrary/components/lit/toast.js', () => ({ showToast: vi.fn() }));

describe('Share popover actions', () => {
    const embedCode = '<iframe src="/books/OL1M/widget"></iframe>';
    const writeText = vi.fn();
    const promptForEmbed = vi.fn();
    const sendPing = vi.fn();
    let closeActivePopover;
    let closeOtherPopover;

    beforeAll(() => {
        Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
        vi.stubGlobal('$', undefined);
        vi.stubGlobal('jQuery', undefined);
        vi.stubGlobal('archive_analytics', {
            set_up_event_tracking: vi.fn(),
            get_data_packets: () => [],
            send_pageview: vi.fn(),
            send_ping: sendPing
        });
        initAnalytics();
        initSharePopover();
        initSharePopover();
    });

    beforeEach(() => {
        vi.stubGlobal('_paq', []);
        vi.stubGlobal('prompt', promptForEmbed);
        document.body.innerHTML = `
            <ol-popover class="share-popover">
                <button class="share-popover__link copy-url-btn" data-ol-link-track="Share|CopyURL"><svg><use></use></svg></button>
                <button class="share-popover__link embed-work-btn" data-ol-link-track="Share|Embed" data-embed-code='${embedCode}'><svg></svg></button>
                <a class="share-popover__link" data-ol-link-track="Share|Facebook" href="https://example.com/" target="_blank"><svg></svg></a>
                <a class="share-popover__link" data-ol-link-track="Share|QRCode" href="/qrcode" target="_blank"><svg></svg></a>
            </ol-popover>
            <ol-popover class="share-popover"></ol-popover>
            <button class="share-popover__link copy-url-btn"></button>
        `;
        const [active, other] = document.querySelectorAll('ol-popover');
        closeActivePopover = vi.fn();
        closeOtherPopover = vi.fn();
        Object.defineProperty(active, 'open', { set: closeActivePopover });
        Object.defineProperty(other, 'open', { set: closeOtherPopover });
    });

    afterEach(() => {
        vi.clearAllMocks();
        document.body.innerHTML = '';
    });

    afterAll(() => {
        delete navigator.clipboard;
        vi.unstubAllGlobals();
    });

    function click(selector) {
        const clickEvent = new MouseEvent('click', { bubbles: true, cancelable: true });
        document.querySelector(selector).dispatchEvent(clickEvent);
        return clickEvent;
    }

    function expectOneCloseAndTrack(action) {
        expect(closeActivePopover).toHaveBeenCalledExactlyOnceWith(false);
        expect(closeOtherPopover).not.toHaveBeenCalled();
        expect(window._paq).toEqual([['trackEvent', 'Share', action]]);
        expect(sendPing).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ ec: 'Share', ea: action }));
    }

    test('copies the current URL, shows a toast, and closes after the clipboard write', async () => {
        writeText.mockResolvedValueOnce();
        const event = click('.share-popover .copy-url-btn use');

        expect(event.defaultPrevented).toBe(true);
        expect(writeText).toHaveBeenCalledExactlyOnceWith(window.location.href);
        expect(closeActivePopover).not.toHaveBeenCalled();
        await Promise.resolve();
        expect(showToast).toHaveBeenCalledExactlyOnceWith('URL copied to clipboard', { type: 'success' });
        expectOneCloseAndTrack('CopyURL');
    });

    test('still closes if the clipboard write fails and omits the success toast', async () => {
        writeText.mockRejectedValueOnce(new Error('Clipboard denied'));

        click('.share-popover .copy-url-btn use');

        await Promise.resolve();
        expect(showToast).not.toHaveBeenCalled();
        expectOneCloseAndTrack('CopyURL');
    });

    test('shows the embed prompt and closes', () => {
        const event = click('.embed-work-btn svg');

        expect(event.defaultPrevented).toBe(true);
        expect(promptForEmbed).toHaveBeenCalledExactlyOnceWith('Copy embed code to clipboard:', embedCode);
        expectOneCloseAndTrack('Embed');
    });

    test.each(['Facebook', 'QRCode'])('closes while allowing the %s link to open normally', action => {
        const event = click(`[data-ol-link-track="Share|${action}"] svg`);

        expect(event.defaultPrevented).toBe(false);
        expectOneCloseAndTrack(action);
    });

    test('ignores actions outside a share popover', () => {
        const event = click('body > button');

        expect(event.defaultPrevented).toBe(false);
        expect(writeText).not.toHaveBeenCalled();
        expect(closeActivePopover).not.toHaveBeenCalled();
        expect(closeOtherPopover).not.toHaveBeenCalled();
    });
});
