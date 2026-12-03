import { expect, test } from 'vitest';
import { cdp } from 'vitest/browser';
import { initOfflineBanner } from '../../openlibrary/plugins/openlibrary/js/offline-banner.js';
import '../../static/css/tokens/motion.css';
import '../../static/css/tokens/spacing.css';
import '../../static/css/base/helpers-common.css';

test('the offline banner expands and collapses instantly with reduced motion', async () => {
    const session = cdp();
    await session.send('Emulation.setEmulatedMedia', {
        features: [{ name: 'prefers-reduced-motion', value: 'reduce' }]
    });

    const banner = document.createElement('div');
    banner.id = 'offline-info';
    banner.className = 'offline-banner';
    banner.innerHTML = "<div class='offline-banner__body'><p class='offline-banner__text'>It looks like you're offline.</p></div>";
    document.body.append(banner);
    try {
        expect(getComputedStyle(banner).transitionProperty).toBe('none');
        expect(banner.offsetHeight).toBe(0);

        initOfflineBanner();
        window.dispatchEvent(new Event('offline'));
        await expect.poll(() => banner.offsetHeight).toBeGreaterThan(0);
        expect(getComputedStyle(banner).visibility).toBe('visible');
        expect(banner.offsetHeight).toBe(banner.firstElementChild.offsetHeight);

        banner.classList.remove('is-visible');
        expect(getComputedStyle(banner).visibility).toBe('hidden');
        expect(banner.offsetHeight).toBe(0);
    } finally {
        banner.remove();
        await session.send('Emulation.setEmulatedMedia', { features: [] });
    }
});
