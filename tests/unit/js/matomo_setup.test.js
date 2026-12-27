import { beforeEach, describe, expect, test } from 'vitest';
import { setUpMatomo } from '../../../openlibrary/plugins/openlibrary/js/matomo_setup.js';

const CONTAINER = 'https://apollo.archive.org/js/container_7cLc1b4U.js';

describe('setUpMatomo', () => {
    let win;

    beforeEach(() => {
        win = {};
        document.head.innerHTML = '<script src="/first.js"></script>';
        document.cookie = 'ol_activation=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
    });

    test('sets the days-registered dimension first', () => {
        setUpMatomo('d90+', win);
        expect(win._paq[0]).toEqual(['setCustomDimension', 1, 'd90+']);
    });

    test('keeps commands already queued', () => {
        win._paq = [['trackEvent', 'Earlier', 'Event']];
        setUpMatomo('visitor', win);
        expect(win._paq[0]).toEqual(['trackEvent', 'Earlier', 'Event']);
        expect(win._paq[1]).toEqual(['setCustomDimension', 1, 'visitor']);
    });

    test('tracks an activation once, then clears its cookie', () => {
        document.cookie = 'ol_activation=1; path=/';
        setUpMatomo('d0', win);
        expect(win._paq).toContainEqual(['trackEvent', 'Account', 'ActivationSuccess']);
        expect(document.cookie).not.toMatch(/ol_activation=1/);

        const again = {};
        setUpMatomo('d0', again);
        expect(again._paq).not.toContainEqual(['trackEvent', 'Account', 'ActivationSuccess']);
    });

    test('tracks no activation without the cookie', () => {
        setUpMatomo('visitor', win);
        expect(win._paq).not.toContainEqual(['trackEvent', 'Account', 'ActivationSuccess']);
    });

    test('starts Tag Manager and loads its container before the first script', () => {
        setUpMatomo('visitor', win);
        expect(win._mtm).toEqual([{ 'mtm.startTime': expect.any(Number), event: 'mtm.Start' }]);
        const first = document.getElementsByTagName('script')[0];
        expect(first.src).toBe(CONTAINER);
        expect(first.async).toBe(true);
    });
});
