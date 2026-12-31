/**
 * Browser-mode tests for form validation and Markdown source preservation.
 * The target is hidden, so the editor stands in for the browser's own report;
 * only a real browser runs interactive validation on submit and shows whether
 * focus actually lands in Tiptap's contenteditable.
 */
import { expect, test, vi } from 'vitest';
import { page, userEvent } from 'vitest/browser';
import { render } from 'vitest-browser-lit';
import { html, nothing } from 'lit';
import '../../openlibrary/components/lit/OLMarkdownEditor.js';
import nebulaAwardsRevision56 from './fixtures/nebula-awards-r56.md?raw';

/**
 * @param {Object} [options]
 * @param {boolean} [options.required] - Whether the target carries `required`.
 * @param {string} [options.value] - Markdown the target starts with.
 * @param {unknown} [options.before] - Controls placed ahead of the editor in the form.
 * @param {unknown} [options.after] - Controls placed after it.
 * @param {boolean} [options.preserveSource] - Enables Markdown source preservation.
 */
async function renderForm({ required = true, value = '', before = nothing, after = nothing, preserveSource = false } = {}) {
    const onSubmit = vi.fn(e => e.preventDefault());
    render(html`
        <form @submit=${onSubmit}>
            ${before}
            <textarea id="body" name="body" ?required=${required} .value=${value}></textarea>
            <ol-markdown-editor
                target-id="body"
                ?preserve-source=${preserveSource}
                ?enable-html-block=${preserveSource}
                ?enable-code=${preserveSource}
            ></ol-markdown-editor>
            ${after}
            <button type="submit">Save</button>
        </form>
    `);

    const el = document.querySelector('ol-markdown-editor');
    // Tiptap loads lazily in firstUpdated, and the invalid listener goes on with it.
    await expect.poll(() => el.editor).toBeTruthy();

    return {
        el,
        onSubmit,
        form: document.querySelector('form'),
        target: document.getElementById('body'),
        save: page.getByRole('button', { name: 'Save', exact: true })
    };
}

const message = el => el.shadowRoot.querySelector('.validation-message');
const sourceTextarea = el => el.shadowRoot.querySelector('.source-textarea');

async function focusEditor(el) {
    el.editor.commands.focus();
    await expect.poll(() => el.editor.isFocused).toBe(true);
}

async function openSourceView(el) {
    await userEvent.click(page.getByRole('button', { name: 'View source' }));
    await el.updateComplete;
    await expect.poll(() => el.shadowRoot.activeElement).toBe(sourceTextarea(el));
}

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
    expect(el.editor.view.dom.hasAttribute('aria-describedby')).toBe(false);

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

test('clearing a body that was already saved blocks submit, as on the edit form', async () => {
    const { el, onSubmit, target, save } = await renderForm({ value: '**Fantasy** books' });

    el.editor.commands.clearContent(true);
    expect(target.value).toBe('');

    await userEvent.click(save);
    await el.updateComplete;

    expect(onSubmit).not.toHaveBeenCalled();
    expect(message(el)).not.toBeNull();
});

test('a body of only spaces or blank lines counts as empty', async () => {
    const { el, onSubmit, target, save } = await renderForm();
    const onChange = vi.fn();
    el.addEventListener('ol-markdown-editor-change', e => onChange(e.detail.value));

    await focusEditor(el);
    await userEvent.keyboard('   {Enter}{Enter}  ');

    expect(el.editor.getText()).toMatch(/^\s+$/);
    expect(target.value).toBe('');
    expect(onChange).toHaveBeenLastCalledWith('');

    await userEvent.click(save);
    await el.updateComplete;

    expect(onSubmit).not.toHaveBeenCalled();
    expect(message(el)).not.toBeNull();
});

test('spaces around real text are kept', async () => {
    const { el, target } = await renderForm();

    await openSourceView(el);
    await userEvent.keyboard('  a  ');

    expect(target.value).toBe('  a  ');
});

test('in source view, the source textarea takes focus and the invalid state', async () => {
    const { el, save } = await renderForm();

    await userEvent.click(page.getByRole('button', { name: 'View source' }));
    await el.updateComplete;
    await userEvent.click(save);
    await el.updateComplete;

    const source = sourceTextarea(el);
    await expect.poll(() => el.shadowRoot.activeElement).toBe(source);
    expect(source.getAttribute('aria-invalid')).toBe('true');
    expect(source.getAttribute('aria-describedby')).toBe('validation-message');
    expect(message(el)).not.toBeNull();
});

test('in source view, typing clears the message and the form then submits', async () => {
    const { el, onSubmit, target, save } = await renderForm();

    await openSourceView(el);
    await userEvent.click(save);
    await expect.poll(() => el.shadowRoot.activeElement).toBe(sourceTextarea(el));
    await userEvent.keyboard('## Heading');
    await el.updateComplete;

    expect(message(el)).toBeNull();
    expect(sourceTextarea(el).hasAttribute('aria-invalid')).toBe(false);

    await userEvent.click(save);
    expect(onSubmit).toHaveBeenCalledOnce();
    expect(target.value).toBe('## Heading');
});

test('in source view, a body of only spaces or blank lines counts as empty', async () => {
    const { el, onSubmit, target, save } = await renderForm();

    await openSourceView(el);
    await userEvent.keyboard('  {Enter}  ');

    expect(sourceTextarea(el).value).toBe('  \n  ');
    expect(target.value).toBe('');

    await userEvent.click(save);
    await el.updateComplete;

    expect(onSubmit).not.toHaveBeenCalled();
    expect(message(el)).not.toBeNull();
});

test('spaces typed in source view do not survive the switch back to formatted view', async () => {
    const { el, target } = await renderForm();

    await openSourceView(el);
    await userEvent.keyboard('   ');
    await userEvent.click(page.getByRole('button', { name: 'View formatted' }));
    await el.updateComplete;

    expect(target.value).toBe('');
    expect(target.validity.valueMissing).toBe(true);
});

test('the invalid state follows the patron between formatted and source view', async () => {
    const { el, save } = await renderForm();

    await userEvent.click(save);
    await expect.poll(() => el.editor.isFocused).toBe(true);
    await openSourceView(el);

    expect(message(el)).not.toBeNull();
    expect(sourceTextarea(el).getAttribute('aria-invalid')).toBe('true');
    expect(sourceTextarea(el).getAttribute('aria-describedby')).toBe('validation-message');

    await userEvent.click(page.getByRole('button', { name: 'View formatted' }));
    await el.updateComplete;

    expect(message(el)).not.toBeNull();
    expect(el.editor.view.dom.getAttribute('aria-invalid')).toBe('true');
});

test('an optional target submits empty with no message', async () => {
    const { el, onSubmit, save } = await renderForm({ required: false });

    await userEvent.click(save);
    await el.updateComplete;

    expect(onSubmit).toHaveBeenCalledOnce();
    expect(message(el)).toBeNull();
    expect(el.editor.view.dom.hasAttribute('aria-required')).toBe(false);
});

test('a required target marks the editor and the source textarea as required', async () => {
    const { el } = await renderForm();

    expect(el.editor.view.dom.getAttribute('aria-required')).toBe('true');

    await openSourceView(el);
    expect(sourceTextarea(el).getAttribute('aria-required')).toBe('true');
});

test('an earlier invalid field keeps focus, and the editor still shows its message', async () => {
    const { el, onSubmit, save } = await renderForm({
        before: html`<input id="name" name="name" aria-label="Name" required />`
    });

    await userEvent.click(save);
    await el.updateComplete;

    expect(onSubmit).not.toHaveBeenCalled();
    expect(message(el)).not.toBeNull();
    // The editor's focus is deferred, so give a stolen focus time to show up.
    await new Promise(resolve => setTimeout(resolve, 150));
    expect(document.activeElement).toBe(document.getElementById('name'));
    expect(el.editor.isFocused).toBe(false);
});

test('once the earlier field is filled in, the next submit focuses the editor', async () => {
    const { el, save } = await renderForm({
        before: html`<input id="name" name="name" aria-label="Name" required />`
    });

    await userEvent.click(save);
    await userEvent.fill(page.getByLabelText('Name'), 'Fantasy');
    await userEvent.click(save);

    await expect.poll(() => el.editor.isFocused).toBe(true);
});

test('a later invalid field does not take focus from the editor', async () => {
    const { el, save } = await renderForm({
        after: html`<select name="tag_type" aria-label="Type" required>
            <option value=""></option>
        </select>`
    });

    await userEvent.click(save);

    await expect.poll(() => el.editor.isFocused).toBe(true);
    await new Promise(resolve => setTimeout(resolve, 150));
    expect(document.activeElement).toBe(el);
});

test('in source view, a later invalid field does not take focus from the source textarea', async () => {
    const { el, save } = await renderForm({
        after: html`<select name="tag_type" aria-label="Type" required>
            <option value=""></option>
        </select>`
    });

    await openSourceView(el);
    await userEvent.click(save);

    await expect.poll(() => el.shadowRoot.activeElement).toBe(sourceTextarea(el));
    await new Promise(resolve => setTimeout(resolve, 150));
    expect(document.activeElement).toBe(el);
    expect(el.shadowRoot.activeElement).toBe(sourceTextarea(el));
});

test('a submit from the top of a long form scrolls the message into view', async () => {
    const { el, form } = await renderForm({
        before: html`<div style="height: ${window.innerHeight - 60}px"></div>`
    });
    expect(el.getBoundingClientRect().bottom).toBeGreaterThan(window.innerHeight);

    form.requestSubmit();

    await expect.poll(() => message(el)?.getBoundingClientRect().bottom).toBeLessThanOrEqual(window.innerHeight);
    expect(message(el).getBoundingClientRect().top).toBeGreaterThanOrEqual(0);
});

test('a custom validity message on the target is shown as written', async () => {
    const { el, onSubmit, target, save } = await renderForm({ value: 'Too short' });
    target.setCustomValidity('Write at least two sentences.');

    await userEvent.click(save);
    await el.updateComplete;

    expect(onSubmit).not.toHaveBeenCalled();
    expect(message(el).textContent).toBe('Write at least two sentences.');
});

test('a removed editor hands the report back to the browser', async () => {
    const { el, target } = await renderForm();
    const onInvalid = vi.fn();
    target.addEventListener('invalid', e => onInvalid(e.defaultPrevented));

    el.remove();
    target.checkValidity();

    expect(target.style.display).toBe('');
    expect(onInvalid).toHaveBeenCalledExactlyOnceWith(false);
});

const wikiMacro = "{{QueryCarousel('first_publish_year:[2019 TO 2028]')}}";
const wikiMarkdown = [
    'An introduction.',
    '',
    '__Important information__',
    '',
    '<h2>Related Collections</h2>',
    '',
    '[Hugo Awards](/collections/hugo-awards)',
    '',
    wikiMacro
].join('\n');

test('saving an untouched wiki body preserves its original Markdown', async () => {
    const { el, form, target, onSubmit, save } = await renderForm({ value: wikiMarkdown, preserveSource: true });

    await focusEditor(el);
    await userEvent.click(save);

    expect(onSubmit).toHaveBeenCalledOnce();
    expect(target.value).toBe(wikiMarkdown);
    expect(new FormData(form).get('body')).toBe(wikiMarkdown);
});

test('editing a wiki paragraph preserves untouched Markdown blocks', async () => {
    const { el, target } = await renderForm({ value: wikiMarkdown, preserveSource: true });

    await focusEditor(el);
    el.editor.commands.setTextSelection(1);
    await userEvent.keyboard('Updated: ');

    expect(target.value).toBe(wikiMarkdown.replace('An introduction.', 'Updated: An introduction.'));
});

test('editing a wiki paragraph preserves the original indentation of untouched nested lists', async () => {
    const value = 'An introduction.\n\n- Parent\n  - Child\n    - Grandchild';
    const { el, target } = await renderForm({ value, preserveSource: true });
    expect(el.editor.view.dom.querySelector('ul ul ul')).not.toBeNull();

    await focusEditor(el);
    el.editor.commands.setTextSelection(1);
    await userEvent.keyboard('Updated: ');

    expect(target.value).toBe(value.replace('An introduction.', 'Updated: An introduction.'));
});

test('undo restores the original wiki Markdown', async () => {
    const { el, target } = await renderForm({ value: wikiMarkdown, preserveSource: true });

    await focusEditor(el);
    el.editor.commands.setTextSelection(1);
    await userEvent.keyboard('Updated: ');
    expect(target.value).toBe(wikiMarkdown.replace('An introduction.', 'Updated: An introduction.'));

    el.editor.commands.undo();

    expect(target.value).toBe(wikiMarkdown);
});

test('deleting a wiki block preserves the remaining blocks and undo restores it', async () => {
    const { el, target } = await renderForm({ value: wikiMarkdown, preserveSource: true });

    await focusEditor(el);
    const from = el.editor.state.doc.firstChild.nodeSize;
    const to = from + el.editor.state.doc.child(1).nodeSize;
    el.editor.commands.deleteRange({ from, to });

    expect(target.value).toBe(wikiMarkdown.replace('__Important information__\n\n', ''));

    el.editor.commands.undo();

    expect(target.value).toBe(wikiMarkdown);
});

test('editing a protected wiki source block preserves the other blocks', async () => {
    const { el, target, onSubmit, save } = await renderForm({ value: wikiMarkdown, preserveSource: true });
    const source = Array.from(el.shadowRoot.querySelectorAll('.html-block__source')).find(textarea => textarea.value === wikiMacro);
    expect(source).toBeTruthy();
    expect(source.closest('.html-block').querySelector('.html-block__label').textContent).toBe('</> Source');

    const updatedMacro = wikiMacro.replace('2028', '2029');
    await userEvent.fill(source, updatedMacro);
    await userEvent.click(save);

    expect(onSubmit).toHaveBeenCalledOnce();
    expect(target.value).toBe(wikiMarkdown.replace(wikiMacro, updatedMacro));
});

test('switching a wiki body between visual and source views preserves its Markdown', async () => {
    const { el, target } = await renderForm({ value: wikiMarkdown, preserveSource: true });

    await openSourceView(el);
    expect(sourceTextarea(el).value).toBe(wikiMarkdown);

    await userEvent.click(page.getByRole('button', { name: 'View formatted' }));
    await el.updateComplete;
    expect(target.value).toBe(wikiMarkdown);
    expect(el.editor.view.dom.querySelector('strong').textContent).toBe('Important information');

    await openSourceView(el);
    expect(sourceTextarea(el).value).toBe(wikiMarkdown);
});

test('visual edits preserve the new wiki source after switching back from source view', async () => {
    const { el, target } = await renderForm({ value: wikiMarkdown, preserveSource: true });
    const editedSource = wikiMarkdown.replace('__Important information__', '__Updated source information__');

    await openSourceView(el);
    await userEvent.fill(sourceTextarea(el), editedSource);
    expect(target.value).toBe(editedSource);

    await userEvent.click(page.getByRole('button', { name: 'View formatted' }));
    await el.updateComplete;
    expect(el.editor.view.dom.querySelector('strong').textContent).toBe('Updated source information');

    await focusEditor(el);
    el.editor.commands.setTextSelection(1);
    await userEvent.keyboard('Updated: ');

    expect(target.value).toBe(editedSource.replace('An introduction.', 'Updated: An introduction.'));
});

test('copying the Nebula Awards wiki body and pasting into source view preserves its HTML blocks, links and macros', async () => {
    // The fixture adds one final newline to the otherwise exact revision 56 body.
    const original = nebulaAwardsRevision56.replace(/\n$/, '');
    const htmlBlocks = original.match(/^<[^>\n]+>.*$/gm);
    const links = original.match(/\[[^\]]+\]\([^)]+\)/g);
    const macros = original.match(/\{\{QueryCarousel\([\s\S]*?\)\}\}/g);
    expect(original.match(/<h2\b[^>]*>.*?<\/h2>/g)).toHaveLength(11);
    expect(htmlBlocks).toHaveLength(15);
    expect(links).toHaveLength(12);
    expect(macros).toHaveLength(9);

    const { el, target } = await renderForm({ value: original, preserveSource: true });

    await focusEditor(el);
    el.editor.commands.setTextSelection(1);
    const onCopy = vi.fn();
    el.editor.view.dom.addEventListener('copy', onCopy);
    await userEvent.keyboard('{Control>}a{/Control}{Control>}c{/Control}');
    expect(onCopy).toHaveBeenCalledOnce();

    await openSourceView(el);
    const onPaste = vi.fn();
    sourceTextarea(el).addEventListener('paste', event => onPaste(event.clipboardData.getData('text/plain')));
    await userEvent.keyboard('{Control>}a{/Control}{Control>}v{/Control}');

    const pasted = sourceTextarea(el).value;
    expect(onPaste).toHaveBeenCalledExactlyOnceWith(pasted);
    expect(target.value).toBe(pasted);
    expect(pasted.match(/^<[^>\n]+>.*$/gm)).toEqual(htmlBlocks);
    expect(pasted.match(/\[[^\]]+\]\([^)]+\)/g)).toEqual(links);
    expect(pasted.match(/\{\{QueryCarousel\([\s\S]*?\)\}\}/g)).toEqual(macros);
    expect(pasted.replace(/\s+/g, ' ').trim()).toBe(original.replace(/\s+/g, ' ').trim());
});

test('regular editors retain the original Markdown serialization and list indentation', async () => {
    const { el, target } = await renderForm({ value: 'An introduction.\n\n__Important information__\n\n- Parent\n    - Child' });

    await focusEditor(el);
    el.editor.commands.setTextSelection(1);
    await userEvent.keyboard('Updated: ');

    expect(target.value).toBe('Updated: An introduction.\n\n**Important information**\n\n- Parent\n    - Child');
    expect(el._sourceBaseline).toBeNull();
    expect(el.editor.extensionManager.extensions.find(extension => extension.name === 'htmlBlock').options.label).toBe('HTML');
});

test('regular editors continue to copy formatted content as plain text', async () => {
    const { el, target } = await renderForm({ value: '**Hello** world' });

    await focusEditor(el);
    el.editor.commands.setTextSelection(1);
    const onCopy = vi.fn();
    el.editor.view.dom.addEventListener('copy', onCopy);
    await userEvent.keyboard('{Control>}a{/Control}{Control>}c{/Control}');
    expect(onCopy).toHaveBeenCalledOnce();

    await openSourceView(el);
    const onPaste = vi.fn();
    sourceTextarea(el).addEventListener('paste', event => onPaste(event.clipboardData.getData('text/plain')));
    await userEvent.keyboard('{Control>}a{/Control}{Control>}v{/Control}');

    expect(onPaste).toHaveBeenCalledExactlyOnceWith('Hello world');
    expect(target.value).toBe('Hello world');
});
