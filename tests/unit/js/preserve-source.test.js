import { afterEach, beforeEach, describe, expect, test } from 'vitest';
import { createEditor } from '../../../openlibrary/components/lit/editor-core.js';
import { getMarkdown, loadMarkdown } from '../../../openlibrary/components/lit/preserve-source.js';
import nebulaAwardsRevision56 from '../../browser/fixtures/nebula-awards-r56.md?raw';
import wikiPageBodies from './fixtures/wiki-page-bodies.json';

let editor;
let element;

beforeEach(() => {
    element = document.createElement('div');
    document.body.appendChild(element);
    editor = createEditor({
        element,
        content: '',
        placeholder: '',
        enableCode: true,
        transformCopiedText: true,
        sourceBlockLabel: 'Source',
        onUpdate() {},
        onTransaction() {}
    });
});

afterEach(() => {
    editor.destroy();
    element.remove();
});

const savedPages = [
    {
        key: '/collections/nebula-awards',
        revision: 56,
        source: 'https://openlibrary.org/collections/nebula-awards.json?v=56',
        // The saved revision ends without a newline; the Markdown fixture has a final newline.
        body: nebulaAwardsRevision56.replace(/\n$/, '')
    },
    ...wikiPageBodies
];

describe('saved wiki page round trips', () => {
    test.each(savedPages)('$key revision $revision preserves its exact Markdown', ({ body }) => {
        const original = body.replace(/\r\n/g, '\n');
        const baseline = loadMarkdown(editor, original);

        expect(getMarkdown(editor, baseline)).toBe(original);
    });
});

describe('Markdown block preservation', () => {
    test('editing one paragraph retains unrelated block text and gaps', () => {
        const original = '\n\n__Keep this__\n\n\nEdit this.\n\n<h2 id="section">Section</h2>\n \n';
        const baseline = loadMarkdown(editor, original);
        const position = editor.state.doc.firstChild.nodeSize + 1;

        editor.view.dispatch(editor.state.tr.insertText('Updated: ', position));

        expect(getMarkdown(editor, baseline)).toBe(original.replace('Edit this.', 'Updated: Edit this.'));
    });

    test('deleting a block keeps the exact source of its remaining neighbours', () => {
        const original = '__First__\n\n\nRemove this.\n\n*Last*\n';
        const baseline = loadMarkdown(editor, original);
        const from = editor.state.doc.firstChild.nodeSize;
        const to = from + editor.state.doc.child(1).nodeSize;

        editor.view.dispatch(editor.state.tr.delete(from, to));

        expect(getMarkdown(editor, baseline)).toBe('__First__\n\n\n*Last*\n');
        editor.commands.undo();
        expect(getMarkdown(editor, baseline)).toBe(original);
    });

    test('undo restores the original delimiters of an edited bold block', () => {
        const original = '__Important__\n\nOther paragraph.';
        const baseline = loadMarkdown(editor, original);

        editor.view.dispatch(editor.state.tr.insertText('!', 2));
        expect(getMarkdown(editor, baseline)).toBe('**I!mportant**\n\nOther paragraph.');

        editor.commands.undo();

        expect(getMarkdown(editor, baseline)).toBe(original);
    });

    test('only the edited nested list receives normalized indentation', () => {
        const original = '- First\n  - Child\n    - Grandchild\n\nUnrelated paragraph.\n\n* Second\n  * Child';
        const baseline = loadMarkdown(editor, original);
        expect(editor.state.doc.firstChild.type.name).toBe('bulletList');
        expect(editor.state.doc.child(2).type.name).toBe('bulletList');
        const firstText = editor.state.doc.firstChild.firstChild.firstChild;
        expect(firstText.textContent).toBe('First');

        editor.view.dispatch(editor.state.tr.insertText('Updated: ', 3));

        expect(getMarkdown(editor, baseline)).toBe('- Updated: First\n    - Child\n        - Grandchild\n\nUnrelated paragraph.\n\n* Second\n  * Child');
    });

    test.each([
        ['trailing definitions', '[Open Library][ol]\n\n  [ol]: https://openlibrary.org "Open Library"\n'],
        ['leading definitions', '[ol]: https://openlibrary.org\n\n[Open Library][ol]'],
        ['inter-block definitions', '[Open Library][ol]\n\n[ol]: https://openlibrary.org\n\nOther paragraph.'],
        ['definitions only', '[ol]: https://openlibrary.org\n  [ia]: https://archive.org\n']
    ])('preserves reference links and %s exactly', (_, original) => {
        const baseline = loadMarkdown(editor, original);

        expect(getMarkdown(editor, baseline)).toBe(original);
    });

    test('keeps an unescaped carousel macro in a protected source block', () => {
        const original = "{{QueryCarousel('first_publish_year:[2019 TO 2028]')}}";
        const baseline = loadMarkdown(editor, original);

        expect(editor.state.doc.firstChild.type.name).toBe('htmlBlock');
        expect(editor.state.doc.firstChild.attrs.content).toBe(original);
        expect(getMarkdown(editor, baseline)).toBe(original);
    });

    test.each([0, 1])('deleting and undoing equivalent bold block %i restores both original representations', index => {
        const original = '__Same__\n\n**Same**\n\nFollowing text.';
        const baseline = loadMarkdown(editor, original);
        expect(editor.state.doc.child(0).eq(editor.state.doc.child(1))).toBe(true);
        const from = index === 0 ? 0 : editor.state.doc.firstChild.nodeSize;
        const to = from + editor.state.doc.child(index).nodeSize;

        editor.view.dispatch(editor.state.tr.delete(from, to));

        expect(getMarkdown(editor, baseline)).toBe(index === 0 ? '**Same**\n\nFollowing text.' : '__Same__\n\nFollowing text.');
        editor.commands.undo();
        expect(getMarkdown(editor, baseline)).toBe(original);
    });

    test('editing a block to match another block preserves the untouched representation', () => {
        const original = '**One**\n\n__Two__';
        const baseline = loadMarkdown(editor, original);

        editor.view.dispatch(editor.state.tr.insertText('Two', 1, 4));
        expect(editor.state.doc.child(0).eq(editor.state.doc.child(1))).toBe(true);

        expect(getMarkdown(editor, baseline)).toBe('**Two**\n\n__Two__');
        editor.commands.undo();
        expect(getMarkdown(editor, baseline)).toBe(original);
    });

    test('reordering equivalent blocks preserves each original representation and undo restores their order', () => {
        const original = '__Same__\n\nSeparator.\n\n**Same**\n\nFollowing text.';
        const baseline = loadMarkdown(editor, original);
        const { doc } = editor.state;
        const first = doc.child(0);
        const second = doc.child(2);
        expect(first.eq(second)).toBe(true);

        editor.view.dispatch(editor.state.tr.replaceWith(0, doc.content.size, [second, first, doc.child(1), doc.child(3)]));

        expect(getMarkdown(editor, baseline)).toBe('**Same**\n\n__Same__\n\nSeparator.\n\nFollowing text.');
        editor.commands.undo();
        expect(getMarkdown(editor, baseline)).toBe(original);
    });

    test.each([
        ['empty document', ''],
        ['spaces only', '   '],
        ['tabs and blank lines only', '\n\t\n  \n'],
        ['leading, inter-block and trailing whitespace', '\n \nFirst paragraph.  \n\n\n\t\n__Second__\n  \n\n']
    ])('preserves %s exactly on a round trip', (_, original) => {
        const baseline = loadMarkdown(editor, original);

        expect(getMarkdown(editor, baseline)).toBe(original);
    });
});
