/**
 * Finds the CSS declaration that gives an element one of its text properties:
 * the rule, the stylesheet it is in, and whether the element inherited it.
 *
 * The browser does not expose which declaration won, so this replays the
 * cascade over the page's own stylesheets: importance, then inline over rules,
 * then specificity, then source order. It does not model `@layer`, which the
 * site's CSS does not use.
 */
import { flatParent } from './scan.js';

const FONT_LONGHANDS = new Set(['font-family', 'font-size', 'font-weight', 'font-style', 'line-height']);

// Elements the browser's own stylesheet styles, per property: where no site
// rule sets the property on one of these, the value is the browser's, not an
// inherited one.
const FORM_CONTROLS = ['BUTTON', 'INPUT', 'SELECT', 'TEXTAREA'];
const HEADINGS = ['H1', 'H2', 'H3', 'H4', 'H5', 'H6'];
const MONOSPACE = ['CODE', 'PRE', 'KBD', 'SAMP', 'TT'];
const BROWSER_STYLED = {
    'font-family': new Set([...FORM_CONTROLS, ...MONOSPACE]),
    'font-size': new Set([...FORM_CONTROLS, ...HEADINGS, ...MONOSPACE, 'SMALL', 'SUB', 'SUP']),
    'font-weight': new Set([...FORM_CONTROLS, ...HEADINGS, 'B', 'STRONG', 'TH']),
    'font-style': new Set([...FORM_CONTROLS, 'I', 'EM', 'CITE', 'VAR', 'DFN', 'ADDRESS']),
    'line-height': new Set(FORM_CONTROLS),
    'letter-spacing': new Set(FORM_CONTROLS),
    'text-transform': new Set(FORM_CONTROLS),
    color: new Set([...FORM_CONTROLS, 'A', 'MARK'])
};

/** Splits on commas that are not inside parentheses, brackets or strings. */
export function splitSelectorList(text) {
    const parts = [];
    let depth = 0;
    let quote = null;
    let start = 0;
    for (let i = 0; i < text.length; i++) {
        const ch = text[i];
        if (quote) {
            if (ch === '\\') i++;
            else if (ch === quote) quote = null;
        } else if (ch === '"' || ch === "'") quote = ch;
        else if (ch === '(' || ch === '[') depth++;
        else if (ch === ')' || ch === ']') depth--;
        else if (ch === ',' && depth === 0) {
            parts.push(text.slice(start, i).trim());
            start = i + 1;
        }
    }
    parts.push(text.slice(start).trim());
    return parts.filter(Boolean);
}

/** The text between the parenthesis at `open` and its match, and the index just past it. */
function readParens(text, open) {
    let depth = 0;
    for (let i = open; i < text.length; i++) {
        if (text[i] === '(') depth++;
        else if (text[i] === ')' && --depth === 0) return [text.slice(open + 1, i), i + 1];
    }
    return [text.slice(open + 1), text.length];
}

const maxSpecificity = list =>
    splitSelectorList(list)
        .map(specificity)
        .reduce((best, s) => (compare(s, best) > 0 ? s : best), [0, 0, 0]);

const IDENT = /^(?:[\w-]|\P{ASCII}|\\.)*/u;

/** Orders two [ids, classes, elements] specificities. */
export function compare(a, b) {
    return a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
}

/**
 * The specificity of one complex selector, as [ids, classes, elements].
 * @param {string} selector - A single selector, not a comma-separated list.
 */
export function specificity(selector) {
    const spec = [0, 0, 0];
    const add = other => other.forEach((n, i) => (spec[i] += n));
    let i = 0;
    while (i < selector.length) {
        const ch = selector[i];
        if (ch === '#' || ch === '.') {
            spec[ch === '#' ? 0 : 1]++;
            i += 1 + IDENT.exec(selector.slice(i + 1))[0].length;
        } else if (ch === '[') {
            spec[1]++;
            i = selector.indexOf(']', i) + 1 || selector.length;
        } else if (ch === ':') {
            const isElement = selector[i + 1] === ':';
            const name = /^[\w-]+/.exec(selector.slice(i + (isElement ? 2 : 1)))?.[0] ?? '';
            i += name.length + (isElement ? 2 : 1);
            let args = null;
            if (selector[i] === '(') [args, i] = readParens(selector, i);
            if (name === 'where') continue;
            if (['is', 'not', 'has', 'matches'].includes(name)) add(maxSpecificity(args || ''));
            else if (name === 'slotted') add([0, 0, 1].map((n, k) => n + maxSpecificity(args || '')[k]));
            else if (name === 'host') add([0, 1, 0].map((n, k) => n + (args ? maxSpecificity(args)[k] : 0)));
            else if (isElement || ['before', 'after', 'first-line', 'first-letter'].includes(name)) spec[2]++;
            else {
                spec[1]++;
                // :nth-child(2n of .selected) also counts its selector list.
                const of = args && /\sof\s(.+)$/.exec(args);
                if (of) add(maxSpecificity(of[1]));
            }
        } else if (/[a-zA-Z]/.test(ch)) {
            spec[2]++;
            i += /^[\w-]+/.exec(selector.slice(i))[0].length;
        } else {
            i++;
        }
    }
    return spec;
}

function sheetLabel(sheet, root) {
    if (sheet.href) return sheet.href.split('/').pop().split('?')[0];
    if (root.host) return `<${root.host.tagName.toLowerCase()}> styles`;
    return 'inline <style>';
}

function applies(rule, win) {
    if (rule.media) return win.matchMedia(rule.media.mediaText).matches;
    if (rule.constructor.name === 'CSSSupportsRule') return win.CSS.supports(rule.conditionText);
    return true;
}

/**
 * Every style rule that applies in a document or shadow root right now,
 * indexed by the properties it declares.
 * @returns {Map<string, {selectors: {text: string, spec: number[]}[], style: CSSStyleDeclaration, order: number, sheet: string}[]>}
 */
function indexRules(root, win) {
    const index = new Map();
    let order = 0;
    const visit = (rules, sheet, parentSelector) => {
        for (const rule of rules) {
            if (rule.selectorText) {
                // A nested rule's selector is relative to its parent's.
                const text = parentSelector
                    ? splitSelectorList(rule.selectorText)
                          .map(part => (part.includes('&') ? part.replaceAll('&', `:is(${parentSelector})`) : `:is(${parentSelector}) ${part}`))
                          .join(', ')
                    : rule.selectorText;
                const entry = {
                    selectors: splitSelectorList(text).map(part => ({ text: part, spec: specificity(part) })),
                    style: rule.style,
                    order: order++,
                    sheet
                };
                for (const property of rule.style) {
                    if (!index.has(property)) index.set(property, []);
                    index.get(property).push(entry);
                }
                if (rule.cssRules?.length) visit(rule.cssRules, sheet, text);
            } else if (rule.cssRules && applies(rule, win)) {
                visit(rule.cssRules, sheet, parentSelector);
            }
        }
    };
    for (const sheet of [...root.styleSheets, ...(root.adoptedStyleSheets || [])]) {
        let rules;
        try {
            rules = sheet.cssRules;
        } catch {
            // A cross-origin stylesheet keeps its rules to itself.
            continue;
        }
        if (!sheet.disabled && (!sheet.media.mediaText || win.matchMedia(sheet.media.mediaText).matches)) visit(rules, sheetLabel(sheet, root), '');
    }
    return index;
}

const matches = (el, selector) => {
    try {
        return el.matches(selector);
    } catch {
        return false;
    }
};

/** Whether a selector from a shadow root's stylesheet picks out the root's host. */
function matchesHost(host, selector) {
    const match = /^:host(?:\((.+)\))?$/.exec(selector);
    return !!match && (!match[1] || matches(host, match[1]));
}

/** Whether a `::slotted()` selector from the slot's shadow root picks out a slotted element. */
function matchesSlotted(el, selector) {
    const match = /^(.*)::slotted\((.+)\)$/.exec(selector);
    return !!match && matches(el, match[2]) && (!match[1] || matches(el.assignedSlot, match[1]));
}

function declared(style, property) {
    const value = style.getPropertyValue(property).trim();
    if (value) return { value, important: style.getPropertyPriority(property) === 'important' };
    // A shorthand holding var() leaves its longhands empty until substitution.
    if (FONT_LONGHANDS.has(property) && style.getPropertyValue('font')) {
        return { value: `font: ${style.getPropertyValue('font').trim()}`, important: style.getPropertyPriority('font') === 'important' };
    }
    return null;
}

export class Cascade {
    /** @param {Document} doc */
    constructor(doc) {
        this.doc = doc;
        this.win = doc.defaultView;
        this.indexes = new WeakMap();
        this.memo = new WeakMap();
    }

    rulesFor(root, property) {
        if (!this.indexes.has(root)) this.indexes.set(root, indexRules(root, this.win));
        return this.indexes.get(root).get(property) || [];
    }

    /** The winning declaration of `property` among those set on `el` itself, or null. */
    own(el, property) {
        const candidates = [];
        const consider = (entry, selector, rank) => {
            const found = declared(entry.style, property);
            if (found) candidates.push({ ...found, rank, spec: selector.spec, order: entry.order, selector: selector.text, sheet: entry.sheet });
        };
        // Rules from the element's own tree outrank those a shadow root applies to its host or slotted content.
        for (const entry of this.rulesFor(el.getRootNode(), property)) {
            const selector = entry.selectors.filter(candidate => matches(el, candidate.text)).sort((a, b) => compare(b.spec, a.spec))[0];
            if (selector) consider(entry, selector, 1);
        }
        if (el.shadowRoot) {
            for (const entry of this.rulesFor(el.shadowRoot, property)) {
                const selector = entry.selectors.find(candidate => matchesHost(el, candidate.text));
                if (selector) consider(entry, selector, 0);
            }
        }
        if (el.assignedSlot) {
            for (const entry of this.rulesFor(el.assignedSlot.getRootNode(), property)) {
                const selector = entry.selectors.find(candidate => matchesSlotted(el, candidate.text));
                if (selector) consider(entry, selector, 0);
            }
        }
        const inline = el.style ? declared(el.style, property) : null;
        if (inline) candidates.push({ ...inline, rank: 2, spec: [0, 0, 0], order: 0, selector: 'style attribute', sheet: '' });
        if (!candidates.length) return null;
        return candidates.reduce((best, c) =>
            (Number(c.important) - Number(best.important) || c.rank - best.rank || compare(c.spec, best.spec) || c.order - best.order) > 0 ? c : best
        );
    }

    /**
     * Where an element's value for `property` is declared.
     * @param {Element} el
     * @param {string} property - A CSS property or custom property name.
     * @returns {{value: string, selector: string, sheet: string, inherited: boolean}|{browser: true, tag: string|null}}
     *   `browser` when no site CSS sets it: the browser's stylesheet for `tag`, or the property's initial value.
     */
    source(el, property) {
        if (!this.memo.has(el)) this.memo.set(el, new Map());
        const memo = this.memo.get(el);
        if (!memo.has(property)) memo.set(property, this.find(el, property));
        return memo.get(property);
    }

    find(el, property) {
        const own = this.own(el, property);
        if (own && !['inherit', 'unset'].includes(own.value)) return { value: own.value, selector: own.selector, sheet: own.sheet, inherited: false };
        if (!own && BROWSER_STYLED[property]?.has(el.tagName)) return { browser: true, tag: el.tagName.toLowerCase() };
        const parent = flatParent(el);
        if (!parent) return { browser: true, tag: null };
        const found = this.source(parent, property);
        return found.browser ? found : { ...found, inherited: true };
    }

    /**
     * Follows `var()` references through custom properties set near the element,
     * stopping at a design token or a plain value.
     * @param {Element} el
     * @param {string} value - A declared value.
     * @param {Set<string>} tokenNames
     * @returns {string[]} Each value the chain passes through after the first.
     */
    follow(el, value, tokenNames) {
        const chain = [];
        let current = value;
        for (let hop = 0; hop < 6; hop++) {
            const name = /var\(\s*(--[\w-]+)/.exec(current)?.[1];
            if (!name || tokenNames.has(name)) break;
            const next = this.source(el, name);
            if (next.browser) break;
            chain.push(next.value);
            current = next.value;
        }
        return chain;
    }
}
