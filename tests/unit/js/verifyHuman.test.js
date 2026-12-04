import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { initVerifyHuman } from '../../../openlibrary/plugins/openlibrary/js/verify-human.js';

describe('initVerifyHuman', () => {
    let button;
    let error;
    let goTo;

    beforeEach(() => {
        document.body.innerHTML = `
            <button id="verify-human-btn" type="button" data-next="/works/OL1W?mode=all">Verify you are human</button>
            <p id="verify-human-error" hidden>Verification failed. Please try again.</p>`;
        button = document.getElementById('verify-human-btn');
        error = document.getElementById('verify-human-error');
        goTo = vi.fn();
        initVerifyHuman(button, error, goTo);
    });

    afterEach(() => {
        vi.unstubAllGlobals();
    });

    test('posts the challenge and goes to the next path once verified', async () => {
        const fetch = vi.fn().mockResolvedValue({ ok: true });
        vi.stubGlobal('fetch', fetch);
        error.hidden = false;

        button.click();

        expect(button.disabled).toBe(true);
        expect(button.textContent).toBe('Verifying...');
        expect(error.hidden).toBe(true);
        await vi.waitFor(() => expect(goTo).toHaveBeenCalledWith('/works/OL1W?mode=all'));
        expect(fetch).toHaveBeenCalledWith('/verify_human', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' }
        });
    });

    test.each([
        ['the server refuses', () => Promise.resolve({ ok: false })],
        ['the request fails', () => Promise.reject(new TypeError('Failed to fetch'))]
    ])('shows the error and restores the button when %s', async (_case, fetch) => {
        vi.stubGlobal('fetch', vi.fn(fetch));

        button.click();

        await vi.waitFor(() => expect(error.hidden).toBe(false));
        expect(button.disabled).toBe(false);
        expect(button.textContent).toBe('Verify you are human');
        expect(goTo).not.toHaveBeenCalled();
    });
});
