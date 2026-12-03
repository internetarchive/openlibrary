import { initOfflineBanner } from '../../../openlibrary/plugins/openlibrary/js/offline-banner.js';

describe('offline banner', () => {
    afterEach(() => {
        vi.useRealTimers();
        vi.unstubAllGlobals();
        document.body.replaceChildren();
    });

    test('tolerates pages without the banner', () => {
        expect(() => initOfflineBanner()).not.toThrow();
        window.dispatchEvent(new Event('offline'));
    });

    test('shows for five seconds from the latest offline event', () => {
        vi.useFakeTimers();
        vi.stubGlobal(
            'ResizeObserver',
            class {
                observe() {}
            }
        );
        document.body.innerHTML = '<div id="offline-info"><div class="offline-banner__body"></div></div>';
        const banner = document.getElementById('offline-info');
        const isVisible = () => banner.classList.contains('is-visible');
        initOfflineBanner();

        expect(isVisible()).toBe(false);
        window.dispatchEvent(new Event('offline'));
        expect(isVisible()).toBe(true);

        vi.advanceTimersByTime(4000);
        window.dispatchEvent(new Event('offline'));
        window.dispatchEvent(new Event('offline'));
        expect(vi.getTimerCount()).toBe(1);
        vi.advanceTimersByTime(4999);
        expect(isVisible()).toBe(true);
        vi.advanceTimersByTime(1);
        expect(isVisible()).toBe(false);

        window.dispatchEvent(new Event('offline'));
        expect(isVisible()).toBe(true);
        vi.advanceTimersByTime(5000);
        expect(isVisible()).toBe(false);
    });
});
