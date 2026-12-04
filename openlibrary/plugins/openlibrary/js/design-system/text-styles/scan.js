/**
 * Reads the text styles off a rendered document: every element that directly
 * holds visible text, the style it is drawn in, and which design token, if
 * any, each property's value comes from.
 */

/** The parent that styles inherit from: the slot for slotted content, the host at a shadow root. */
export function flatParent(el) {
    if (el.assignedSlot) return el.assignedSlot;
    if (el.parentElement) return el.parentElement;
    const root = el.getRootNode();
    return root && root.host ? root.host : null;
}

export function primaryFamily(stack) {
    return stack.split(',')[0].replace(/["']/g, '').trim();
}

const round = (value, places) => Math.round(value * 10 ** places) / 10 ** places;

/** The style values a row is keyed on, with line height and tracking relative to the font size. */
export function readValues(cs) {
    const size = parseFloat(cs.fontSize);
    return {
        stack: cs.fontFamily,
        family: primaryFamily(cs.fontFamily),
        size: round(size, 2),
        weight: Number(cs.fontWeight),
        italic: cs.fontStyle !== 'normal',
        lh: cs.lineHeight === 'normal' ? 'normal' : round(parseFloat(cs.lineHeight) / size, 2),
        ls: cs.letterSpacing === 'normal' ? 0 : round(parseFloat(cs.letterSpacing) / size, 3),
        case: cs.textTransform,
        color: cs.color
    };
}

const SKIPPED_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'TITLE', 'DESC', 'DEFS', 'HEAD', 'OPTION', 'OPTGROUP', 'IFRAME']);
const TEXTLESS_INPUTS = new Set(['hidden', 'checkbox', 'radio', 'file', 'range', 'color', 'image']);

function describe(el) {
    const root = el.getRootNode();
    if (el.tagName === 'SLOT' && root.host) return `${describe(root.host)} label`;
    let name = el.tagName.toLowerCase();
    if (el.id && !/\d{3,}/.test(el.id)) name += `#${el.id}`;
    const classes = [...el.classList].slice(0, 3);
    if (classes.length) name += `.${classes.join('.')}`;
    return name;
}

function describePath(el) {
    const parts = [];
    for (let cur = flatParent(el); cur && parts.length < 3 && cur.tagName !== 'BODY'; cur = flatParent(cur)) {
        if (cur.tagName !== 'SLOT') parts.unshift(describe(cur));
    }
    return parts.join(' › ');
}

/** Site chrome repeats on every page, so it is told apart from the page's own content. */
function regionOf(el) {
    for (let cur = el; cur; cur = flatParent(cur)) {
        if (cur.tagName === 'MAIN') return 'main';
        if (cur.tagName === 'FOOTER') return 'chrome';
        if (cur.tagName === 'HEADER' && cur.classList.contains('header-bar')) return 'chrome';
        if (cur.id === 'donato' || cur.id === 'topNotice') return 'chrome';
    }
    return 'main';
}

function isShown(el, win) {
    // A display: contents element (a slot) has no box, so its nearest boxed ancestor answers for it.
    let boxed = el;
    while (boxed && win.getComputedStyle(boxed).display === 'contents') boxed = flatParent(boxed);
    if (!boxed || !boxed.checkVisibility({ opacityProperty: true, visibilityProperty: true, contentVisibilityAuto: true })) return false;
    // Visually-hidden text is clipped to a pixel rather than hidden.
    for (let cur = el, depth = 0; cur && depth < 4; cur = flatParent(cur), depth++) {
        const cs = win.getComputedStyle(cur);
        if (cs.overflow === 'visible' && cs.clip === 'auto' && cs.clipPath === 'none') continue;
        const box = cur.getBoundingClientRect();
        if (box.width <= 2 || box.height <= 2) return false;
    }
    return true;
}

/** The boxes an element's own text occupies, in viewport coordinates. */
export function textRects(el) {
    if (el.matches('input, textarea, select')) return [el.getBoundingClientRect()];
    const doc = el.ownerDocument;
    const nodes = el.tagName === 'SLOT' ? el.assignedNodes() : [...el.childNodes].filter(node => !node.assignedSlot);
    const rects = [];
    for (const node of nodes) {
        if (node.nodeType !== Node.TEXT_NODE || !node.nodeValue.trim()) continue;
        const range = doc.createRange();
        range.selectNodeContents(node);
        for (const rect of range.getClientRects()) {
            if (rect.width > 0 && rect.height > 0) rects.push(rect);
        }
    }
    return rects;
}

/**
 * Every element in the document that directly holds visible text.
 * @returns {{el: Element, text: string, kind: 'text'|'field'|'placeholder', desc: string, path: string, region: 'main'|'chrome'}[]}
 */
export function collectText(doc) {
    const win = doc.defaultView;
    const found = [];
    const offCanvas = rects => rects.every(rect => rect.bottom + win.scrollY <= 0 || rect.right + win.scrollX <= 0);

    const record = (el, text, kind) => {
        const clean = text.replace(/\s+/g, ' ').trim();
        if (!clean) return;
        const rects = textRects(el);
        if (!rects.length || offCanvas(rects) || !isShown(el, win)) return;
        found.push({ el, text: clean.slice(0, 140), kind, desc: describe(el), path: describePath(el), region: regionOf(el) });
    };

    const visit = el => {
        if (SKIPPED_TAGS.has(el.tagName.toUpperCase()) || el.hasAttribute('data-ds-type-overlay')) return;
        if (el.matches('input, textarea, select')) {
            if (TEXTLESS_INPUTS.has((el.getAttribute('type') || 'text').toLowerCase())) return;
            if (el.tagName === 'SELECT') record(el, el.selectedOptions[0] ? el.selectedOptions[0].textContent : '', 'field');
            else record(el, el.value || el.placeholder || '', el.value ? 'field' : 'placeholder');
            return;
        }
        // Text placed straight inside a custom element is drawn through its slot, so the slot carries the style.
        const owners = new Map();
        for (const node of el.childNodes) {
            if (node.nodeType !== Node.TEXT_NODE || !node.nodeValue.trim()) continue;
            const owner = node.assignedSlot || el;
            owners.set(owner, `${owners.get(owner) || ''} ${node.nodeValue}`);
        }
        for (const [owner, text] of owners) record(owner, text, 'text');
        if (el.shadowRoot) for (const child of el.shadowRoot.children) visit(child);
        for (const child of el.children) visit(child);
    };
    visit(doc.body);
    return found;
}

const TOKEN_PREFIXES = [
    ['--font-family-', 'family'],
    ['--font-size-', 'size'],
    ['--font-weight-', 'weight'],
    ['--line-height-', 'lh'],
    ['--letter-spacing-', 'ls'],
    ['--text-transform-', 'case']
];
const COLOR_VALUE = /^(#|rgb|hsl|hwb|lab|lch|oklab|oklch|color\()/;

function tokenKind(name, value) {
    for (const [prefix, kind] of TOKEN_PREFIXES) {
        if (name.startsWith(prefix)) return kind;
    }
    return COLOR_VALUE.test(value) ? 'color' : null;
}

function* styleRules(rules) {
    for (const rule of rules) {
        if (rule.selectorText) yield rule;
        else if (rule.cssRules) yield* styleRules(rule.cssRules);
    }
}

/**
 * The design tokens a text style can draw on, read from the document's own
 * token stylesheet so the list never drifts from the CSS.
 * @returns {{name: string, kind: string, raw: string, value: string}[]}
 */
export function readTokens(doc) {
    const resolved = doc.defaultView.getComputedStyle(doc.documentElement);
    const tokens = new Map();
    for (const sheet of doc.styleSheets) {
        if (!sheet.href || !/\/tokens[^/]*\.css/.test(sheet.href)) continue;
        for (const rule of styleRules(sheet.cssRules)) {
            if (rule.selectorText !== ':root') continue;
            for (const name of rule.style) {
                if (!name.startsWith('--') || tokens.has(name)) continue;
                const value = resolved.getPropertyValue(name).trim();
                const kind = tokenKind(name, value);
                if (kind) tokens.set(name, { name, kind, raw: rule.style.getPropertyValue(name).trim(), value });
            }
        }
    }
    return [...tokens.values()];
}

// Valid text-transform keywords nothing on the site uses, to stand in for a token's real value.
const CASE_MARKERS = ['full-size-kana', 'full-width'];

/**
 * A stand-in value for a token that no stylesheet would write by hand. While
 * it is in place, any text whose computed style shows the marker is drawing
 * that property from the token.
 * @param {number} index - The token's position among tokens of its kind.
 * @returns {string|null} Null for a token whose value has no usable stand-in.
 */
export function markerFor(token, index) {
    switch (token.kind) {
        case 'size':
            return /^[\d.]+px$/.test(token.value) ? `${(parseFloat(token.value) + (index + 1) * 0.01).toFixed(2)}px` : null;
        case 'weight':
            return String(901 + index);
        case 'family':
            return `"ol-token-${index}", ${token.value}`;
        case 'lh':
            return /^[\d.]+$/.test(token.value) ? (3 + index * 0.02).toFixed(2) : null;
        case 'ls':
            return /^-?[\d.]+em$/.test(token.value) ? `${(0.3 + index * 0.01).toFixed(2)}em` : null;
        case 'case':
            return CASE_MARKERS[index] || null;
        case 'color':
            return `rgb(${1 + Math.floor(index / 200)}, ${1 + (index % 200)}, 251)`;
        default:
            return null;
    }
}

const close = (a, b, tolerance) => Math.abs(a - b) <= tolerance;

/**
 * Which token one property's value comes from, given the style as rendered
 * and the style with markers in place.
 *
 * A value the markers did not move does not depend on a token. One that moved
 * to exactly a marker is that token's value, provided the rendered value was
 * the token's own: `bolder` on top of a token weight moves with the token too,
 * but is not the token. Anything else that moved is derived from a token
 * (an em size under a token-sized parent, a calc()).
 *
 * @param {string} kind
 * @param {object} base - readValues() of the style as rendered, plus `sizePx`.
 * @param {object} marked - The same read with markers in place.
 * @param {{token: object, marker: string}[]} markers - The markers of this kind.
 * @returns {{token: string}|{derived: true}|null}
 */
export function decode(kind, base, marked, markers) {
    const pick = (matchesMarker, wasTokenValue) => {
        const hit = markers.find(({ marker }) => matchesMarker(marker));
        return hit && wasTokenValue(hit.token) ? { token: hit.token.name } : { derived: true };
    };
    switch (kind) {
        case 'size':
            if (close(base.sizePx, marked.sizePx, 0.0005)) return null;
            return pick(
                marker => close(parseFloat(marker), marked.sizePx, 0.002),
                token => close(parseFloat(token.value), base.sizePx, 0.002)
            );
        case 'weight':
            if (base.weight === marked.weight) return null;
            return pick(
                marker => Number(marker) === marked.weight,
                token => Number(token.value) === base.weight
            );
        case 'family':
            if (base.stack === marked.stack) return null;
            return pick(
                marker => primaryFamily(marker) === marked.family,
                () => true
            );
        case 'lh':
        case 'ls': {
            const before = kind === 'lh' ? base.lhRatio : base.lsRatio;
            const after = kind === 'lh' ? marked.lhRatio : marked.lsRatio;
            if (before === null || after === null || close(before, after, 0.003)) return null;
            return pick(
                marker => close(parseFloat(marker), after, 0.006),
                token => close(parseFloat(token.value), before, 0.006)
            );
        }
        case 'case':
            if (base.case === marked.case) return null;
            return pick(
                marker => marker === marked.case,
                token => token.value === base.case
            );
        case 'color':
            if (base.color === marked.color) return null;
            return pick(
                marker => marker === marked.color,
                () => true
            );
        default:
            return null;
    }
}

function readRaw(cs) {
    const sizePx = parseFloat(cs.fontSize);
    return {
        ...readValues(cs),
        sizePx,
        lhRatio: cs.lineHeight === 'normal' ? null : parseFloat(cs.lineHeight) / sizePx,
        lsRatio: cs.letterSpacing === 'normal' ? null : parseFloat(cs.letterSpacing) / sizePx
    };
}

const FREEZE_CSS = '*, *::before, *::after { transition: none !important; }';

/** Stops transitions in the document and the given shadow roots, so a changed token shows in computed style at once. */
function freezeTransitions(doc, shadowRoots) {
    const style = doc.createElement('style');
    style.textContent = FREEZE_CSS;
    doc.head.append(style);
    const sheet = new doc.defaultView.CSSStyleSheet();
    sheet.replaceSync(FREEZE_CSS);
    for (const root of shadowRoots) root.adoptedStyleSheets = [...root.adoptedStyleSheets, sheet];
    return () => {
        style.remove();
        for (const root of shadowRoots) root.adoptedStyleSheets = root.adoptedStyleSheets.filter(adopted => adopted !== sheet);
    };
}

// Kinds marked together must not disturb each other's read: line height and
// tracking are read relative to the font size, so size is marked on its own.
const PASSES = [['size'], ['weight', 'family', 'case', 'color'], ['lh', 'ls']];

/**
 * The token behind each property of each element, found by putting a marker
 * value on every token and reading what the element's computed style becomes.
 * Unlike matching by value, this tells apart tokens that share a value and a
 * token from the same number written by hand.
 *
 * Marks, reads and restores within one task, so nothing is painted in between.
 *
 * @param {Document} doc
 * @param {object[]} tokens - From readTokens().
 * @param {Element[]} elements
 * @returns {{values: object, tokens: Object<string, {token: string}|{derived: true}|null>}[]} One entry per element.
 */
export function probeTokens(doc, tokens, elements) {
    const win = doc.defaultView;
    const root = doc.documentElement;
    const base = elements.map(el => readRaw(win.getComputedStyle(el)));
    const results = base.map(values => ({ values, tokens: {} }));

    const markersByKind = new Map();
    for (const token of tokens) {
        const list = markersByKind.get(token.kind) || [];
        const marker = markerFor(token, list.length);
        if (marker) list.push({ token, marker });
        markersByKind.set(token.kind, list);
    }

    const shadowRoots = new Set(elements.map(el => el.getRootNode()).filter(node => node !== doc));
    const unfreeze = freezeTransitions(doc, shadowRoots);
    for (const kinds of PASSES) {
        const active = kinds.flatMap(kind => markersByKind.get(kind) || []);
        const previous = active.map(({ token }) => [token.name, root.style.getPropertyValue(token.name), root.style.getPropertyPriority(token.name)]);
        for (const { token, marker } of active) root.style.setProperty(token.name, marker);
        elements.forEach((el, i) => {
            const marked = readRaw(win.getComputedStyle(el));
            for (const kind of kinds) results[i].tokens[kind] = decode(kind, base[i], marked, markersByKind.get(kind) || []);
        });
        for (const [name, value, priority] of previous) {
            if (value) root.style.setProperty(name, value, priority);
            else root.style.removeProperty(name);
        }
    }
    // Settle the restored values while transitions are still off, or every colour would animate back.
    win.getComputedStyle(root).getPropertyValue('color');
    unfreeze();
    return results;
}

const GENERIC_FAMILIES = new Set([
    'serif',
    'sans-serif',
    'monospace',
    'cursive',
    'fantasy',
    'system-ui',
    'ui-serif',
    'ui-sans-serif',
    'ui-monospace',
    'ui-rounded',
    'math',
    'emoji',
    '-apple-system',
    'blinkmacsystemfont'
]);

/**
 * Whether a named font actually draws in this document: installed, or a
 * webfont the page has loaded. A page whose bundle does not import a webfont
 * names it in the stack all the same, and its text falls through to the next font.
 */
export function familyRenders(doc, family) {
    if (GENERIC_FAMILIES.has(family.toLowerCase())) return true;
    const context = doc.createElement('canvas').getContext('2d');
    const width = stack => {
        context.font = `72px ${stack}`;
        return context.measureText('mmmmmmmmmmlli 0123').width;
    };
    return ['monospace', 'serif'].some(generic => width(`"${family}", ${generic}`) !== width(generic));
}
