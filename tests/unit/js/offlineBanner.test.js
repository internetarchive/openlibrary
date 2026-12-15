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
        const message = "It looks like you're offline.";
        document.body.innerHTML = `
            <div id="offline-status" role="status"></div>
            <div id="offline-info"><div class="offline-banner__body">${message}</div></div>`;
        const status = document.getElementById('offline-status');
        const banner = document.getElementById('offline-info');
        const isVisible = () => banner.classList.contains('is-visible');
        initOfflineBanner();

        expect(isVisible()).toBe(false);
        expect(status.textContent).toBe('');
        window.dispatchEvent(new Event('offline'));
        expect(isVisible()).toBe(true);
        expect(status.textContent).toBe(message);

        vi.advanceTimersByTime(4000);
        window.dispatchEvent(new Event('offline'));
        window.dispatchEvent(new Event('offline'));
        expect(vi.getTimerCount()).toBe(1);
        vi.advanceTimersByTime(4999);
        expect(isVisible()).toBe(true);
        expect(status.textContent).toBe(message);
        vi.advanceTimersByTime(1);
        expect(isVisible()).toBe(false);
        expect(status.textContent).toBe('');

        window.dispatchEvent(new Event('offline'));
        expect(isVisible()).toBe(true);
        expect(status.textContent).toBe(message);
        vi.advanceTimersByTime(5000);
        expect(isVisible()).toBe(false);
        expect(status.textContent).toBe('');
    });
});
