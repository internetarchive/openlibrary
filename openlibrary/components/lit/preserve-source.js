import { DOMParser, Fragment } from '@tiptap/pm/model';

// Nested lists: tiptap indents 2 spaces per level, OLMarkdown needs 4.
const fixLists = s => s.replace(/^( {2,})([*+-]|\d+\.) /gm, (_, sp, mark) => `${' '.repeat(Math.round(sp.length / 2) * 4)}${mark} `);
const serialize = (editor, node) => fixLists(editor.storage.markdown.serializer.serialize(Fragment.from(node)));
const macros = s => s.match(/\{\{.*?\}\}/gs) || [];

function render(md, src, env = {}) {
    const el = document.createElement('div');
    el.innerHTML = md.render(src, env);
    return el.innerHTML.replace(/\s+/g, ' ').replace(/> </g, '><').trim();
}

/** Split markdown into top-level blocks, each with its exact text and the gap after it. */
function splitBlocks(md, src, env) {
    const lines = src.split('\n');
    const groups = [];
    let depth = 0;
    for (const token of md.parse(src, env)) {
        if (depth === 0) groups.push({ tokens: [], map: token.map });
        groups.at(-1).tokens.push(token);
        depth += token.nesting;
    }
    if (!groups.length) return { head: src, blocks: [] };
    const blocks = [];
    groups.forEach(({ tokens, map }, i) => {
        const next = groups[i + 1]?.map[0];
        const full = lines.slice(map[0], next).join('\n') + (next === undefined ? '' : '\n');
        const text = lines.slice(map[0], map[1]).join('\n').trimEnd();
        const rest = full.slice(text.length);
        if (!rest.trim()) {
            blocks.push({ tokens, text, gap: rest });
            return;
        }
        // Link definitions ("[1]: http...") produce no tokens, so they end up in the gap.
        const lead = rest.match(/^\s*\n/)?.[0] ?? '';
        const defs = rest.slice(lead.length).trimEnd();
        blocks.push({ tokens, text, gap: lead }, { tokens: null, text: defs, gap: rest.slice(lead.length + defs.length) });
    });
    return {
        head: lines
            .slice(0, groups[0].map[0])
            .map(l => `${l}\n`)
            .join(''),
        blocks
    };
}

/** The editor node for a block, or null if editing it visually would change how it displays. */
function toVisualNode(editor, { tokens, text }, env) {
    // The site displays indented text as normal text, but markdown-it reads it as code.
    if (!tokens || tokens[0].type === 'code_block') return null;
    const { parser } = editor.storage.markdown;
    const el = document.createElement('div');
    el.innerHTML = parser.md.renderer.render(tokens, parser.md.options, env);
    parser.normalizeDOM(el, {});
    const { content } = DOMParser.fromSchema(editor.schema).parse(el);
    if (content.childCount !== 1) return null;
    const node = content.firstChild;
    if (node.type.name === 'htmlBlock') return node;
    const out = serialize(editor, node);
    const survives = render(parser.md, out) === render(parser.md, text, env) && macros(text).every(m => out.includes(m));
    return survives ? node : null;
}

/** Load markdown into the editor. Pass the returned baseline to getMarkdown(). */
export function loadMarkdown(editor, src) {
    const env = {};
    const { head, blocks } = splitBlocks(editor.storage.markdown.parser.md, src, env);
    const entries = blocks.map((block, index) => ({
        index,
        text: block.text,
        gap: block.gap,
        node: toVisualNode(editor, block, env) ?? editor.schema.nodes.htmlBlock.create({ content: block.text })
    }));
    const { state, view } = editor;
    const tr = state.tr.setMeta('addToHistory', false).setMeta('preventUpdate', true);
    view.dispatch(
        entries.length
            ? tr.replaceWith(
                  0,
                  state.doc.content.size,
                  entries.map(e => e.node)
              )
            : tr.delete(0, state.doc.content.size)
    );
    return { head, entries, byNode: new Map(entries.map(e => [e.node, e])) };
}

/** Markdown for the current document, reusing the original text of every unedited block. */
export function getMarkdown(editor, { head, entries, byNode }) {
    const nodes = [...editor.state.doc.content.content];
    // StarterKit keeps an empty paragraph at the end to type into.
    while (nodes.length && nodes.at(-1).type.name === 'paragraph' && !nodes.at(-1).childCount) nodes.pop();

    // Reserve identity matches so an earlier equivalent node cannot consume an untouched block's source.
    const reserved = new Set(nodes.map(node => byNode.get(node)).filter(Boolean));
    const used = new Set();
    let cursor = 0;
    const blocks = nodes.map(node => {
        let entry = byNode.get(node);
        // Undo rebuilds a node that is equal to the original but not the same object.
        if (!entry || used.has(entry)) entry = entries.find(e => e.index >= cursor && !used.has(e) && !reserved.has(e) && e.node.eq(node));
        if (!entry) return { text: serialize(editor, node) };
        used.add(entry);
        cursor = entry.index + 1;
        return entry;
    });

    return blocks.reduce((out, block, i) => {
        const next = blocks[i + 1];
        if (!next) return out + block.text + (block === entries.at(-1) ? block.gap : '');
        const gap = block.gap || entries[next.index - 1]?.gap || '';
        // A single newline only separates blocks that were already neighbours.
        const keep = next.index === block.index + 1 || /\n\s*\n/.test(gap);
        return out + block.text + (keep ? gap : '\n\n');
    }, head);
}
