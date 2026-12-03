import { cdp } from '@vitest/browser/context';
import { expect, test } from 'vitest';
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
    banner.innerHTML = "<div><p>It looks like you're offline.</p></div>";
    document.body.append(banner);
    try {
        expect(getComputedStyle(banner).transitionProperty).toBe('none');
        expect(banner.offsetHeight).toBe(0);

        banner.classList.add('is-visible');
        expect(getComputedStyle(banner).visibility).toBe('visible');
        expect(banner.offsetHeight).toBeGreaterThan(0);

        banner.classList.remove('is-visible');
        expect(getComputedStyle(banner).visibility).toBe('hidden');
        expect(banner.offsetHeight).toBe(0);
    } finally {
        banner.remove();
        await session.send('Emulation.setEmulatedMedia', { features: [] });
    }
});
