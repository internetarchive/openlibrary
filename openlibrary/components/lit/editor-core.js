/**
 * Heavy Tiptap/ProseMirror dependencies, loaded lazily by OLMarkdownEditor.
 * This module is code-split by Vite into its own chunk.
 */
import { Editor } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import { Markdown } from 'tiptap-markdown';
import Placeholder from '@tiptap/extension-placeholder';
import Image from '@tiptap/extension-image';
import { HtmlBlock } from './html-block.js';
import { OLHardBreak } from './hard-break.js';

/**
 * Creates a configured Tiptap editor instance.
 * @param {Object} options
 * @param {HTMLElement} options.element - DOM element to mount the editor into
 * @param {string} options.content - Initial markdown content
 * @param {string} options.placeholder - Placeholder text when editor is empty
 * @param {Function} options.onUpdate - Called on every content change
 * @param {Function} options.onTransaction - Called on every transaction (for re-renders)
 * @param {boolean} [options.enableCode] - Enable inline code and fenced code blocks
 * @param {boolean} [options.transformCopiedText] - Transform copied text to markdown when pasting
 * @param {string} [options.sourceBlockLabel] - Label shown on the HTML/source block's header (default: 'HTML')
 * @returns {Editor}
 */
export function createEditor({
    element,
    content,
    placeholder,
    onUpdate,
    onTransaction,
    enableCode = false,
    transformCopiedText = false,
    sourceBlockLabel = 'HTML'
}) {
    return new Editor({
        element,
        extensions: [
            StarterKit.configure({
                heading: { levels: [1, 2, 3, 4] },
                codeBlock: enableCode ? undefined : false,
                code: enableCode ? undefined : false,
                link: { openOnClick: false, autolink: true },
                strike: false,
                // Replaced with OLHardBreak below so hard breaks serialize to
                // OLMarkdown's dialect (a bare newline, not CommonMark "\").
                hardBreak: false
            }),
            OLHardBreak,
            Markdown.configure({
                breaks: true,
                linkify: true,
                transformCopiedText
            }),
            Image.configure({
                inline: true,
                allowBase64: false
            }),
            HtmlBlock.configure({ label: sourceBlockLabel }),
            Placeholder.configure({ placeholder })
        ],
        content,
        onUpdate,
        onTransaction
    });
}
