/**
 * Browser-mode tests for the one-time code login dialog. Codes are typed as
 * real key presses, which is what <ia-otp-form> listens for.
 */
import { afterEach, expect, test, vi } from 'vitest';
import { page, userEvent } from 'vitest/browser';
import '../../openlibrary/components/lit/OpenLibraryOTP.js';

const ISSUE = '/account/login/otp/issue';
const REDEEM = '/account/login/otp/redeem';

afterEach(() => {
    document.querySelector('ol-otp-login')?.remove();
    vi.restoreAllMocks();
});

/** Opens the dialog, asks for a code, and returns the fetch spy. The server rejects every code. */
async function openCodeStep() {
    const fetchSpy = vi.spyOn(window, 'fetch').mockImplementation(async url => Response.json(url === ISSUE ? { success: true } : { error: 'otp_mismatch' }));
    document.body.append(document.createElement('ol-otp-login'));

    await userEvent.click(page.getByRole('button', { name: 'Sign in with a one-time code' }));
    await userEvent.fill(page.getByLabelText('Email'), 'patron@example.com');
    await userEvent.click(page.getByRole('button', { name: 'Send me a code' }));
    await expect.element(page.getByText('We sent a code to patron@example.com.')).toBeVisible();
    return fetchSpy;
}

async function typeCode(code) {
    await userEvent.click(page.getByRole('textbox').first());
    await userEvent.keyboard(code);
}

function redeemedCodes(fetchSpy) {
    return fetchSpy.mock.calls.filter(([url]) => url === REDEEM).map(([, options]) => options.body.get('otp'));
}

test('redeems a code with letters in uppercase', async () => {
    const fetchSpy = await openCodeStep();
    await typeCode('k7wq3x');
    await expect.poll(() => redeemedCodes(fetchSpy)).toEqual(['K7WQ3X']);
});

test('redeems a code with only digits', async () => {
    const fetchSpy = await openCodeStep();
    await typeCode('123456');
    await expect.poll(() => redeemedCodes(fetchSpy)).toEqual(['123456']);
});

test('takes another code after one is rejected', async () => {
    const fetchSpy = await openCodeStep();
    await typeCode('bbbbbb');
    await expect.element(page.getByText('The code entered is invalid or expired')).toBeVisible();
    await typeCode('k7wq3x');
    await expect.poll(() => redeemedCodes(fetchSpy)).toEqual(['BBBBBB', 'K7WQ3X']);
});
