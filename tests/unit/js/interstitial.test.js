import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { initInterstitial } from '../../../openlibrary/plugins/openlibrary/js/interstitial.js';

describe('initInterstitial', () => {
    let goTo;

    function render(wait) {
        document.body.innerHTML = `
            <div class="interstitial" data-url="https://example.org/book" data-wait="${wait}">
                <p>In <span id="timer">${wait}</span> seconds</p>
                <a href="#" class="close-window">Cancel</a>
            </div>`;
        const elem = document.querySelector('.interstitial');
        initInterstitial(elem, goTo);
        return elem;
    }

    beforeEach(() => {
        vi.useFakeTimers();
        goTo = vi.fn();
    });

    afterEach(() => {
        vi.useRealTimers();
        vi.restoreAllMocks();
    });

    test('counts down each second, then opens the URL once', () => {
        const elem = render(3);
        const timer = elem.querySelector('#timer');

        vi.advanceTimersByTime(1000);
        expect(timer.textContent).toBe('2');
        vi.advanceTimersByTime(1000);
        expect(timer.textContent).toBe('1');
        expect(goTo).not.toHaveBeenCalled();

        vi.advanceTimersByTime(1000);
        expect(goTo).toHaveBeenCalledWith('https://example.org/book');

        vi.advanceTimersByTime(5000);
        expect(goTo).toHaveBeenCalledTimes(1);
    });

    test('opens the URL after one tick when there is no wait', () => {
        render(0);

        vi.advanceTimersByTime(1000);

        expect(goTo).toHaveBeenCalledTimes(1);
    });

    test('Cancel closes the window', () => {
        const close = vi.spyOn(window, 'close').mockImplementation(() => {});
        const elem = render(5);

        elem.querySelector('.close-window').click();

        expect(close).toHaveBeenCalled();
    });
});
