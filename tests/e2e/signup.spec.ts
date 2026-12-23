import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { collectConsoleErrors } from './helpers';

const MAILPIT_URL = process.env.OL_MAILPIT_URL || `http://localhost:${process.env.MOCKSERVICES_PORT || 8025}`;

/** Opens the form and waits for its scripts: submitted before they load, it has no reCAPTCHA token and is refused. */
async function openSignup(page: Page) {
    await page.goto('/account/create');
    await page.waitForFunction(() => 'submitCreateAccountForm' in window && 'grecaptcha' in window);
}

test.describe('Signup', () => {
    test.beforeEach(async ({ request, baseURL }) => {
        // Only the dev stack captures the email; anywhere else this would create a real account.
        test.skip(!/localhost|127\.0\.0\.1/.test(baseURL ?? ''), 'Signup is only tested against a local stack');
        const ready = await request.get(`${MAILPIT_URL}/readyz`).then(
            r => r.ok(),
            () => false
        );
        test.skip(!ready, `Mailpit is not reachable at ${MAILPIT_URL}`);
    });

    test('a new patron signs up, verifies by email and lands on their own My Books', async ({ page, request }) => {
        const username = `e2e${Date.now()}`;
        const email = `${username}@example.com`;
        const errors = collectConsoleErrors(page);

        await openSignup(page);
        await page.fill('#emailAddr', email);
        await page.fill('#username', username);
        await page.fill('#password', 'readbooks1');
        await page.click('#signup');
        await expect(page.locator('#contentBody')).toContainText(email);

        const search = await request.get(`${MAILPIT_URL}/api/v1/search`, { params: { query: `to:${email}` } });
        const { messages } = await search.json();
        const message = await (await request.get(`${MAILPIT_URL}/api/v1/message/${messages[0].ID}`)).json();
        const token = message.Text.match(/\/account\/verify\?t=(\S+)/)[1];

        await page.goto(`/account/verify?t=${token}`);
        await page.waitForURL(`**/people/${username}/books`);
        expect(errors()).toHaveLength(0);
    });

    test('a rejected reCAPTCHA keeps the visitor on the signup form', async ({ page }) => {
        const username = `e2e${Date.now()}`;
        await openSignup(page);
        await page.getByLabel('Fake reCAPTCHA result').selectOption('reject');
        await page.fill('#emailAddr', `${username}@example.com`);
        await page.fill('#username', username);
        await page.fill('#password', 'readbooks1');
        const answer = page.waitForResponse(r => r.request().method() === 'POST' && r.url().endsWith('/account/create'));
        await page.click('#signup');
        await answer;
        await expect(page.locator('#signup')).toBeVisible();
    });
});
