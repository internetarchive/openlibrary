import { beforeAll, beforeEach, expect, test } from 'vitest';
import { page, userEvent } from 'vitest/browser';
import { initHeaderDropdowns } from '../../openlibrary/plugins/openlibrary/js/header-dropdowns.js';

beforeAll(() => {
    document.body.insertAdjacentHTML(
        'beforeend',
        `<button type="button">Previous control</button>
        <div class="header-dropdown">
            <details>
                <summary>Language</summary>
                <a href="#english">English</a>
                <a href="#french">French</a>
            </details>
        </div>
        <button type="button">Next control</button>
        <p>Outside the menu</p>`
    );
    initHeaderDropdowns();
});

beforeEach(() => {
    document.querySelector('.header-dropdown > details').open = false;
});

const menu = page.getByText('Language', { exact: true });
const english = page.getByText('English', { exact: true });
const french = page.getByText('French', { exact: true });

test('Escape closes the dropdown and returns focus to its summary', async () => {
    await menu.click();
    await userEvent.keyboard('{Tab}');
    await expect.element(english).toHaveFocus();

    await userEvent.keyboard('{Escape}');
    await expect.element(french).not.toBeVisible();
    await expect.element(menu).toHaveFocus();
});

test('Tab stays in the open menu until focus moves outside', async () => {
    await menu.click();
    await userEvent.keyboard('{Tab}{Tab}');
    await expect.element(french).toHaveFocus();

    await userEvent.keyboard('{Tab}');
    await expect.element(page.getByRole('button', { name: 'Next control' })).toHaveFocus();
    await expect.element(english).not.toBeVisible();
});

test('Shift+Tab closes the dropdown when focus moves before its summary', async () => {
    await menu.click();
    await userEvent.keyboard('{Shift>}{Tab}{/Shift}');
    await expect.element(page.getByRole('button', { name: 'Previous control' })).toHaveFocus();
    await expect.element(english).not.toBeVisible();
});

test('a click outside the dropdown closes it without requiring a focus target', async () => {
    await menu.click();
    await expect.element(english).toBeVisible();

    await page.getByText('Outside the menu').click();
    await expect.element(english).not.toBeVisible();
});
