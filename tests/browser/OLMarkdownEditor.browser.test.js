/**
 * Browser-mode tests for how <ol-markdown-editor> reports a `required` target.
 * The target is hidden, so the editor stands in for the browser's own report;
 * only a real browser runs interactive validation on submit and shows whether
 * focus actually lands in Tiptap's contenteditable.
 */
import { expect, test, vi } from 'vitest';
import { page, userEvent } from 'vitest/browser';
import { render } from 'vitest-browser-lit';
import { html } from 'lit';
import '../../openlibrary/components/lit/OLMarkdownEditor.js';

async function renderForm({ required = true } = {}) {
    const onSubmit = vi.fn(e => e.preventDefault());
    render(html`
        <form @submit=${onSubmit}>
            <textarea id="body" name="body" ?required=${required}></textarea>
            <ol-markdown-editor target-id="body"></ol-markdown-editor>
            <button type="submit">Save</button>
        </form>
    `);

    const el = document.querySelector('ol-markdown-editor');
    // Tiptap loads lazily in firstUpdated, and the invalid listener goes on with it.
    await expect.poll(() => el.editor).toBeTruthy();

    return {
        el,
        onSubmit,
        target: document.getElementById('body'),
        save: page.getByRole('button', { name: 'Save', exact: true })
    };
}

const message = el => el.shadowRoot.querySelector('.validation-message');

test('an empty required body blocks submit, shows the message inline, and focuses the editor', async () => {
    const { el, onSubmit, target, save } = await renderForm();

    await userEvent.click(save);
    await el.updateComplete;

    expect(onSubmit).not.toHaveBeenCalled();
    expect(target.validationMessage).not.toBe('');
    expect(message(el).textContent).toBe(target.validationMessage);
    await expect.poll(() => el.editor.isFocused).toBe(true);

    const contenteditable = el.editor.view.dom;
    expect(contenteditable.getAttribute('aria-invalid')).toBe('true');
    expect(contenteditable.getAttribute('aria-describedby')).toBe('validation-message');
    expect(el.shadowRoot.getElementById('validation-message')).toBe(message(el));
});

test('typing clears the message, and the form then submits', async () => {
    const { el, onSubmit, target, save } = await renderForm();

    await userEvent.click(save);
    await expect.poll(() => el.editor.isFocused).toBe(true);
    await userEvent.keyboard('Hello');
    await el.updateComplete;

    expect(message(el)).toBeNull();
    expect(el.editor.view.dom.hasAttribute('aria-invalid')).toBe(false);

    await userEvent.click(save);
    expect(onSubmit).toHaveBeenCalledOnce();
    expect(target.value).toBe('Hello');
});

test('a body typed and then deleted still counts as empty', async () => {
    const { el, onSubmit, target, save } = await renderForm();

    await userEvent.click(save);
    await expect.poll(() => el.editor.isFocused).toBe(true);
    await userEvent.keyboard('a{Backspace}');

    expect(target.value).toBe('');

    await userEvent.click(save);
    await el.updateComplete;

    expect(onSubmit).not.toHaveBeenCalled();
    expect(message(el)).not.toBeNull();
});

test('in source view, the source textarea takes focus and the invalid state', async () => {
    const { el, save } = await renderForm();

    await userEvent.click(page.getByRole('button', { name: 'View source' }));
    await el.updateComplete;
    await userEvent.click(save);
    await el.updateComplete;

    const source = el.shadowRoot.querySelector('.source-textarea');
    expect(el.shadowRoot.activeElement).toBe(source);
    expect(source.getAttribute('aria-invalid')).toBe('true');
    expect(source.getAttribute('aria-describedby')).toBe('validation-message');
    expect(message(el)).not.toBeNull();
});

test('an optional target submits empty with no message', async () => {
    const { el, onSubmit, save } = await renderForm({ required: false });

    await userEvent.click(save);
    await el.updateComplete;

    expect(onSubmit).toHaveBeenCalledOnce();
    expect(message(el)).toBeNull();
});
