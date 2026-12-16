/**
 * Tests for <ol-options-popover>'s focus(): its focusable is the light-DOM
 * trigger, so a caller focusing the control (a form, a drawer opening on it)
 * has to land on the trigger rather than on a host that takes no focus.
 */

import { setupComponentEnv } from '../../../openlibrary/components/test-utils/a11y.js';
import '../../../openlibrary/components/lit/OLButton.js';
import '../../../openlibrary/components/lit/OlOptionsPopover.js';

setupComponentEnv();

/** Mount a popover and let Lit render its shadow root and default trigger. */
async function mount() {
    const el = document.createElement('ol-options-popover');
    el.label = 'Choose a language';
    el.items = [{ value: 'eng', label: 'English' }];
    document.body.appendChild(el);
    await el.updateComplete;
    return el;
}

afterEach(() => {
    document.body.innerHTML = '';
});

test('focus() lands on the default trigger', async () => {
    const el = await mount();
    const trigger = el.querySelector('[slot="trigger"]');
    await trigger.updateComplete;

    el.focus();

    expect(document.activeElement).toBe(trigger);
});

test('focus() lands on a consumer-supplied trigger', async () => {
    const el = document.createElement('ol-options-popover');
    const button = document.createElement('button');
    button.setAttribute('slot', 'trigger');
    button.textContent = 'Language';
    el.appendChild(button);
    document.body.appendChild(el);
    await el.updateComplete;

    el.focus();

    expect(document.activeElement).toBe(button);
});
