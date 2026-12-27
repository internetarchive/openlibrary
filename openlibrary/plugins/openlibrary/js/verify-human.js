/**
 * The /verify_human challenge: the button posts to /verify_human, which sets the
 * verification cookie, then the page moves on to the button's `data-next` path.
 */

import { _ } from './i18n.js';

/**
 * @param {HTMLButtonElement} button
 * @param {HTMLElement} error shown when verification fails
 * @param {(url: string) => void} [goTo] opens `url` once verified
 */
export function initVerifyHuman(button, error, goTo = url => window.location.replace(url)) {
    const label = button.textContent;

    button.addEventListener('click', async () => {
        button.disabled = true;
        button.textContent = _('Verifying...');
        error.hidden = true;

        try {
            const response = await fetch('/verify_human', {
                method: 'POST',
                credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' }
            });
            if (response.ok) {
                goTo(button.dataset.next);
                return;
            }
        } catch {
            // A network failure is reported like a rejected verification.
        }
        button.disabled = false;
        button.textContent = label;
        error.hidden = false;
    });
}
