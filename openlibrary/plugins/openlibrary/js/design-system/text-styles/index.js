/**
 * The text-style audit at /developers/design/text-styles.
 *
 * Loads each page under audit in a same-origin iframe, reads every piece of
 * visible text off it, and lists the distinct styles that text is set in,
 * largest first. Because the pages are live, the list reflects the reader's
 * own session and data and the CSS as it is built right now.
 */
import { html, nothing, render } from 'lit';

import { luminanceFromCssColor } from '../contrast.js';
import { Cascade } from './cascade.js';
import { DEFAULT_SPLIT, PROPERTIES, aliasChain, arrange, formatValue, groupStyles, isNotable, rampBySize, summarize, tokensWithValue } from './model.js';
import { collectText, familyRenders, probeTokens, readTokens, textRects } from './scan.js';

const PAGES_KEY = 'ol-design-text-style-pages';
const VIEWPORTS = [
    { width: 1280, label: 'Desktop' },
    { width: 768, label: 'Tablet' },
    { width: 390, label: 'Phone' }
];
// Page colours are CSS custom properties, --ds-type-page-1 to -N, set in page-design.css.
const PAGE_COLORS = 10;
// Enough to name the rules behind a style without replaying the cascade for hundreds of elements.
const EXPLAINED_PER_STYLE = 24;
const SCANS_AT_ONCE = 3;
const SVG_NS = 'http://www.w3.org/2000/svg';
// Drawn inside the audited page, which need not carry this page's tokens.
const HIGHLIGHT = 'rgb(230 0 122)';
const HIGHLIGHT_FILL = 'rgb(230 0 122 / 0.12)';
const VEIL = 'rgb(255 255 255 / 0.55)';
const STATUS_WORDS = { token: 'design token', derived: 'derived from a token', none: 'no token' };

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function readStored(key) {
    try {
        return JSON.parse(localStorage.getItem(key));
    } catch {
        return null;
    }
}

function writeStored(key, value) {
    try {
        if (value === null) localStorage.removeItem(key);
        else localStorage.setItem(key, JSON.stringify(value));
    } catch {
        // The page list just doesn't persist.
    }
}

/** Resolves once the document has gone `quiet` ms without a DOM change, or after `limit` ms. */
function settle(doc, quiet = 600, limit = 6000) {
    return new Promise(resolve => {
        let timer;
        const done = () => {
            observer.disconnect();
            clearTimeout(timer);
            clearTimeout(cap);
            resolve();
        };
        const observer = new MutationObserver(() => {
            clearTimeout(timer);
            timer = setTimeout(done, quiet);
        });
        observer.observe(doc.documentElement, { childList: true, subtree: true });
        timer = setTimeout(done, quiet);
        const cap = setTimeout(done, limit);
    });
}

/**
 * Resolves once the frame's page has loaded, or `grace` ms after its DOM was
 * ready: text can be read without waiting on a slow image.
 */
function frameReady(frame, grace = 5000, limit = 45000) {
    return new Promise((resolve, reject) => {
        const started = Date.now();
        let readyAt = null;
        const timer = setInterval(() => {
            const doc = frame.contentDocument;
            const ready = doc && doc.location.href !== 'about:blank' && doc.readyState !== 'loading';
            if (ready) readyAt ??= Date.now();
            const waited = Date.now() - started;
            if (!(ready && (doc.readyState === 'complete' || Date.now() - readyAt > grace)) && waited < limit) return;
            clearInterval(timer);
            if (ready) resolve();
            else reject(new Error('timed out'));
        }, 100);
    });
}

const bareFamily = family => family.replace(/["']/g, '').trim();

/**
 * Gives an audited page the webfonts this page loads, for any family it does
 * not define itself, so its text is drawn in the fonts its CSS names even
 * where its own bundle does not import them.
 */
function shareFonts(doc) {
    const defined = new Set([...doc.fonts].map(face => bareFamily(face.family)));
    const faces = [];
    for (const sheet of document.styleSheets) {
        for (const rule of sheet.cssRules) {
            if (rule.constructor.name === 'CSSFontFaceRule' && !defined.has(bareFamily(rule.style.getPropertyValue('font-family')))) faces.push(rule.cssText);
        }
    }
    if (!faces.length) return;
    const style = doc.createElement('style');
    style.textContent = faces.join('\n');
    doc.head.append(style);
}

/** Scrolls the page end to end so sections that load on approach have loaded. */
async function scrollThrough(win) {
    const height = win.document.documentElement.scrollHeight;
    for (let y = 0; y < height; y += win.innerHeight * 0.8) {
        win.scrollTo({ top: y, behavior: 'instant' });
        await sleep(100);
    }
    win.scrollTo({ top: 0, behavior: 'instant' });
}

class TextStyleAudit {
    constructor(root) {
        this.root = root;
        this.defaults = JSON.parse(root.dataset.pages);
        this.viewport = VIEWPORTS[0].width;
        this.split = { ...DEFAULT_SPLIT };
        this.showTokens = true;
        this.view = { tokens: 'all', sort: 'largest', query: '' };
        this.hidden = new Set();
        this.selected = null;
        this.tab = null;
        this.cursor = 0;
        this.explained = new Map();
        this.tokens = [];
        this.rows = [];
        this.run = 0;
        this.editing = false;
        this.setPages(readStored(PAGES_KEY) || this.defaults.map(page => page.path));
    }

    /** The header and footer repeat on every page, so they are counted once, as a group of their own. */
    get chrome() {
        return this.pages.length;
    }

    get groups() {
        return [...this.pages, { label: 'Header and footer', path: '', color: 0 }];
    }

    setPages(paths) {
        const labels = new Map(this.defaults.map(page => [page.path, page.label]));
        const own = new URL(location.href).pathname;
        const clean = [...new Set(paths.map(path => path.trim()))].filter(path => /^\/(?!\/)/.test(path) && path !== own);
        this.pages = clean.map((path, index) => ({
            index,
            path,
            label: labels.get(path) || path,
            color: (index % PAGE_COLORS) + 1,
            status: 'waiting',
            occurrences: [],
            frame: null,
            cascade: null
        }));
        this.chromeSource = null;
        this.hidden.clear();
        this.selected = null;
        this.rows = [];
    }

    start() {
        this.root.replaceChildren();
        this.update();
        this.stage = this.root.querySelector('[data-ds-type-stage]');
        new ResizeObserver(() => this.fitFrames()).observe(this.stage);
        this.scanAll();
    }

    async scanAll() {
        const run = ++this.run;
        this.stage.replaceChildren();
        for (const page of this.pages) {
            page.status = 'waiting';
            page.occurrences = [];
            page.frame = document.createElement('iframe');
            page.frame.className = 'ds-type__frame';
            page.frame.title = `${page.label} (${page.path})`;
            this.stage.append(page.frame);
        }
        this.fitFrames();
        this.showFrame(0);
        const queue = [...this.pages];
        const worker = async () => {
            while (queue.length && run === this.run) await this.scanPage(queue.shift(), run);
        };
        await Promise.all(Array.from({ length: SCANS_AT_ONCE }, worker));
    }

    async scanPage(page, run = this.run) {
        page.status = 'scanning';
        page.occurrences = [];
        this.regroup();
        try {
            page.frame.src = page.path;
            await frameReady(page.frame);
            const doc = page.frame.contentDocument;
            shareFonts(doc);
            await settle(doc);
            await scrollThrough(page.frame.contentWindow);
            await settle(doc, 500, 4000);
            await doc.fonts.ready;
            if (run !== this.run) return;
            this.collect(page);
            page.status = 'done';
        } catch (error) {
            page.status = 'failed';
            page.error = error.message;
        }
        this.regroup();
    }

    /** Reads the page as it stands, without reloading it: after opening a menu in the preview, say. */
    collect(page) {
        const doc = page.frame.contentDocument;
        this.clearHighlights(page);
        const found = collectText(doc);
        const tokens = readTokens(doc);
        const probed = probeTokens(
            doc,
            tokens,
            found.map(item => item.el)
        );
        const renders = new Map();
        const drawn = family => {
            if (!renders.has(family)) renders.set(family, familyRenders(doc, family));
            return renders.get(family);
        };
        if (this.chromeSource === null && found.some(item => item.region === 'chrome')) this.chromeSource = page.index;
        page.occurrences = [];
        found.forEach((item, i) => {
            const chrome = item.region === 'chrome';
            if (chrome && this.chromeSource !== page.index) return;
            const { values, tokens: sources } = probed[i];
            page.occurrences.push(
                Object.assign(item, { frame: page.index, page: chrome ? this.chrome : page.index, values, tokens: sources, fallback: !drawn(values.family) })
            );
        });
        page.cascade = new Cascade(doc);
        if (tokens.length) this.tokens = tokens;
    }

    regroup() {
        const occurrences = this.pages.flatMap(page => page.occurrences).filter(occurrence => !this.hidden.has(occurrence.page));
        this.rows = groupStyles(occurrences, this.split);
        this.explained.clear();
        if (this.selected && !this.rows.some(row => row.key === this.selected)) this.selected = null;
        this.update();
        this.highlight();
    }

    /** Sizes every frame to the audited viewport width and scales it to fit the preview pane. */
    fitFrames() {
        const { width, height } = this.stage.getBoundingClientRect();
        if (!width) return;
        const scale = Math.min(1, width / this.viewport);
        for (const page of this.pages) {
            if (!page.frame) continue;
            page.frame.style.width = `${this.viewport}px`;
            page.frame.style.height = `${height / scale}px`;
            page.frame.style.transform = `scale(${scale})`;
            page.frame.style.insetInlineStart = `${(width - this.viewport * scale) / 2}px`;
        }
    }

    showFrame(index) {
        this.frame = index;
        for (const page of this.pages) page.frame?.classList.toggle('ds-type__frame--shown', page.index === index);
    }

    clearHighlights(page) {
        page.frame?.contentDocument?.querySelector('[data-ds-type-overlay]')?.remove();
    }

    /** The selected style's uses on the page in the preview, top to bottom. */
    shownOccurrences() {
        const row = this.rows.find(candidate => candidate.key === this.selected);
        if (!row || this.tab === null) return [];
        const top = occurrence => occurrence.el.getBoundingClientRect().top;
        return row.occurrences.filter(occurrence => occurrence.page === this.tab && occurrence.el.isConnected).sort((a, b) => top(a) - top(b));
    }

    /** Dims the previewed page and outlines each use of the selected style on it. */
    highlight() {
        for (const page of this.pages) this.clearHighlights(page);
        const occurrences = this.shownOccurrences();
        if (!occurrences.length) return;
        const frame = this.pages[occurrences[0].frame].frame;
        const doc = frame.contentDocument;
        const win = frame.contentWindow;
        const width = doc.documentElement.scrollWidth;
        const height = doc.documentElement.scrollHeight;
        const boxes = occurrences.map(occurrence => {
            const rects = textRects(occurrence.el);
            if (!rects.length) return null;
            const left = Math.min(...rects.map(rect => rect.left)) + win.scrollX - 3;
            const top = Math.min(...rects.map(rect => rect.top)) + win.scrollY - 3;
            return {
                x: left,
                y: top,
                width: Math.max(...rects.map(rect => rect.right)) + win.scrollX + 3 - left,
                height: Math.max(...rects.map(rect => rect.bottom)) + win.scrollY + 3 - top
            };
        });
        const svg = doc.createElementNS(SVG_NS, 'svg');
        svg.setAttribute('data-ds-type-overlay', '');
        svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
        svg.setAttribute('style', `position:absolute;top:0;left:0;width:${width}px;height:${height}px;pointer-events:none;z-index:2147483647`);
        const rect = (box, attributes) => {
            const el = doc.createElementNS(SVG_NS, 'rect');
            for (const [name, value] of Object.entries({ ...box, rx: 3, ...attributes })) el.setAttribute(name, value);
            return el;
        };
        const mask = doc.createElementNS(SVG_NS, 'mask');
        mask.id = 'ds-type-cutouts';
        mask.append(rect({ x: 0, y: 0, width, height }, { rx: 0, fill: 'white' }));
        const outlines = [];
        boxes.forEach((box, i) => {
            if (!box) return;
            mask.append(rect(box, { fill: 'black' }));
            const current = i === this.cursor;
            outlines.push(rect(box, { fill: current ? HIGHLIGHT_FILL : 'none', stroke: HIGHLIGHT, 'stroke-width': current ? 4 : 2 }));
        });
        svg.append(mask, rect({ x: 0, y: 0, width, height }, { rx: 0, fill: VEIL, mask: 'url(#ds-type-cutouts)' }), ...outlines);
        doc.documentElement.append(svg);
        const target = boxes[this.cursor] || boxes.find(Boolean);
        if (target) win.scrollTo({ top: Math.max(0, target.y - win.innerHeight / 3), behavior: 'instant' });
    }

    select(row) {
        if (this.selected === row.key) {
            this.selected = null;
            this.tab = null;
        } else {
            this.selected = row.key;
            this.tab = row.pages[0][0];
            this.cursor = 0;
            this.showFrame(this.tab === this.chrome ? this.chromeSource : this.tab);
            // Naming the rules replays the cascade, which is too slow to hold up the click.
            if (!this.explained.has(row.key)) setTimeout(() => this.explain(row), 30);
        }
        this.update();
        this.highlight();
    }

    showTab(group) {
        if (this.selected) this.tab = group;
        this.cursor = 0;
        this.showFrame(group === this.chrome ? this.chromeSource : group);
        this.update();
        this.highlight();
    }

    step(by) {
        const count = this.shownOccurrences().length;
        if (!count) return;
        this.cursor = (this.cursor + by + count) % count;
        this.update();
        this.highlight();
    }

    /** For each property of a style, the declarations that set it, most common first. */
    explain(row) {
        const tokenNames = new Set(this.tokens.map(token => token.name));
        const sample = row.occurrences.filter(occurrence => occurrence.el.isConnected).slice(0, EXPLAINED_PER_STYLE);
        const byProperty = {};
        for (const property of PROPERTIES) {
            const found = new Map();
            for (const occurrence of sample) {
                const cascade = this.pages[occurrence.frame].cascade;
                const source = cascade.source(occurrence.el, property.css);
                const entry = source.browser
                    ? { value: source.tag ? `browser default for <${source.tag}>` : 'not set', selector: '', sheet: '', inherited: false, chain: [] }
                    : { ...source, chain: cascade.follow(occurrence.el, source.value, tokenNames) };
                const key = [entry.value, entry.selector, entry.sheet, entry.inherited].join('|');
                if (!found.has(key)) found.set(key, { ...entry, count: 0 });
                found.get(key).count++;
            }
            byProperty[property.id] = [...found.values()].sort((a, b) => b.count - a.count);
        }
        this.explained.set(row.key, { byProperty, sampled: sample.length });
        this.update();
    }

    update() {
        render(this.template(), this.root);
    }

    pageStyle(group) {
        const color = this.groups[group].color;
        return `--ds-type-page: var(--ds-type-page-${color})`;
    }

    specimenStyle(row) {
        const { values } = row.sample;
        // A page that never loads the webfont draws the next font in the stack, so the specimen does too.
        const stack = row.sample.fallback ? values.stack.split(',').slice(1).join(',') || values.stack : values.stack;
        const lineHeight = this.split.lh ? values.lh : 1.3;
        let style = `font-family:${stack};font-size:${values.size}px;font-weight:${values.weight};font-style:${values.italic ? 'italic' : 'normal'};line-height:${lineHeight};letter-spacing:${values.ls}em;text-transform:${values.case};`;
        if (this.split.color) style += `color:${values.color};`;
        return style;
    }

    specimen(row) {
        const onDark = this.split.color && luminanceFromCssColor(row.sample.values.color) > 0.6;
        return html`<span class="ds-type-row__specimen ${onDark ? 'ds-type-row__specimen--inverse' : ''}" style=${this.specimenStyle(row)}
            >${row.sample.text}</span
        >`;
    }

    valueList(row, id) {
        const values = row.values[id];
        if (values.length === 1) return formatValue(id, values[0][0]);
        const numbers = values.map(([value]) => value).filter(value => typeof value === 'number');
        if (numbers.length === values.length) return `${formatValue(id, Math.min(...numbers))} to ${formatValue(id, Math.max(...numbers))}`;
        return `${values.length} values`;
    }

    spec(row) {
        const extras = [];
        if (row.values.italic.some(([value]) => value)) extras.push('italic');
        if (row.values.ls.some(([value]) => value !== 0)) extras.push(this.valueList(row, 'ls'));
        if (row.values.case.some(([value]) => value !== 'none')) extras.push(this.valueList(row, 'case'));
        if (!this.split.color && row.values.color.length > 1) extras.push(`${row.values.color.length} colours`);
        return html`
            <span class="ds-type-row__spec">
                <b>${this.valueList(row, 'family')} ${this.valueList(row, 'weight')}</b> · ${row.size}px /
                ${this.valueList(row, 'lh')}${extras.map(extra => html` · ${extra}`)}
                ${this.split.color ? html` · <span class="ds-type-swatch" style="background:${row.values.color[0][0]}"></span> ${row.values.color[0][0]}` : nothing}
                ${row.fallback ? html` · <span class="ds-type-row__warning" title="The page's CSS bundle does not load this webfont, so the text is drawn in the next font in the stack.">system fallback ${row.fallback === row.occurrences.length ? 'everywhere' : `on ${row.fallback} of ${row.occurrences.length}`}</span>` : nothing}
            </span>
        `;
    }

    tokenChips(row) {
        return PROPERTIES.filter(property => (property.id !== 'color' || this.split.color) && isNotable(row, property.id)).map(property => {
            const sources = row.sources[property.id];
            const title = sources.map(source => `${source.label} (${STATUS_WORDS[source.status]}, ${source.count})`).join('; ');
            return html`<span class="ds-type-token ds-type-token--${sources[0].status}" title=${title}
                ><span class="ds-type-token__property">${property.label.toLowerCase()}</span
                >${sources[0].label.replace(/^--/, '')}${sources.length > 1 ? html` <span class="ds-type-token__more">+${sources.length - 1}</span>` : nothing}</span
            >`;
        });
    }

    rowTemplate(row) {
        const open = row.key === this.selected;
        let at = 0;
        const stops = row.pages.map(([group, count]) => {
            const from = at;
            at += (count / row.occurrences.length) * 100;
            return `var(--ds-type-page-${this.groups[group].color}) ${from.toFixed(1)}% ${at.toFixed(1)}%`;
        });
        return html`
            <li class="ds-type-row ${open ? 'ds-type-row--open' : ''}" style="--ds-type-mix: linear-gradient(to bottom, ${stops.join(', ')})">
                <button type="button" class="ds-type-row__button" aria-expanded=${open} @click=${() => this.select(row)}>
                    ${this.specimen(row)}
                    <span class="ds-type-row__uses"><b>${row.occurrences.length}</b> ${row.occurrences.length === 1 ? 'use' : 'uses'}</span>
                    <span class="ds-type-row__meta">
                        ${this.spec(row)}
                        ${row.pages.map(([group, count]) => html`<span class="ds-type-page" style=${this.pageStyle(group)} title="${this.groups[group].label}: ${count} uses">${this.groups[group].label} ${count}</span>`)}
                        ${row.near.length ? html`<span class="ds-type-row__near" title="Styles that differ from this one in a single property: the first candidates to merge.">${row.near.length} near-${row.near.length === 1 ? 'duplicate' : 'duplicates'}</span>` : nothing}
                    </span>
                    ${this.showTokens ? html`<span class="ds-type-row__tokens">${this.tokenChips(row)}</span>` : nothing}
                </button>
                ${open ? this.detail(row) : nothing}
            </li>
        `;
    }

    detail(row) {
        const explained = this.explained.get(row.key);
        return html`
            <div class="ds-type-detail">
                <div class="ds-table-wrap">
                    <table class="ds-table ds-type-detail__table">
                        <thead>
                            <tr>
                                <th>Property</th>
                                <th>Value</th>
                                <th>Token</th>
                                <th>Set by${explained && explained.sampled < row.occurrences.length ? ` (first ${explained.sampled} uses)` : ''}</th>
                            </tr>
                        </thead>
                        <tbody>
                            ${PROPERTIES.map(
                                property => html`
                                    <tr>
                                        <td>${property.label}</td>
                                        <td>
                                            ${row.values[property.id].map(([value, count]) => html`<div>${formatValue(property.id, value)}${row.values[property.id].length > 1 ? html` <span class="ds-table__muted">×${count}</span>` : nothing}</div>`)}
                                        </td>
                                        <td>${row.sources[property.id].map(source => this.sourceTemplate(row, property.id, source))}</td>
                                        <td>
                                            ${explained ? explained.byProperty[property.id].slice(0, 4).map(entry => this.declarationTemplate(entry)) : html`<span class="ds-table__muted">Finding the rule…</span>`}
                                        </td>
                                    </tr>
                                `
                            )}
                        </tbody>
                    </table>
                </div>
                ${
                    row.near.length
                        ? html`
                              <h3 class="ds-type-detail__heading">One property away</h3>
                              <ul class="ds-type-near">
                                  ${[...row.near]
                                      .sort((a, b) => b[0].occurrences.length - a[0].occurrences.length)
                                      .map(
                                          ([other, property]) => html`
                                              <li>
                                                  <button type="button" class="ds-type-near__button" @click=${() => this.select(other)}>
                                                      ${this.specimen(other)}
                                                      <span class="ds-type-near__difference"
                                                          >${property.label.toLowerCase()} ${formatValue(property.id, other.values[property.id][0][0])} instead
                                                          of ${formatValue(property.id, row.values[property.id][0][0])} · ${other.occurrences.length} uses</span
                                                      >
                                                  </button>
                                              </li>
                                          `
                                      )}
                              </ul>
                          `
                        : nothing
                }
            </div>
        `;
    }

    sourceTemplate(row, id, source) {
        const alias = source.status === 'token' ? aliasChain(source.label, this.tokens) : [];
        const same = source.status === 'none' && row.values[id].length === 1 ? tokensWithValue(id, row.values[id][0][0], this.tokens) : [];
        return html`
            <div class="ds-type-source">
                <span class="ds-type-token ds-type-token--${source.status}">${source.status === 'token' ? source.label : STATUS_WORDS[source.status]}</span>
                ${row.sources[id].length > 1 ? html`<span class="ds-table__muted">×${source.count}</span>` : nothing}
                ${alias.length ? html`<span class="ds-table__muted">= ${alias.join(' = ')}</span>` : nothing}
                ${same.length ? html`<span class="ds-table__muted">same value as ${same.join(', ')}</span>` : nothing}
            </div>
        `;
    }

    declarationTemplate(entry) {
        return html`
            <div class="ds-type-source">
                <code>${entry.value}</code>
                ${entry.chain.map(value => html`<span class="ds-table__muted">→</span> <code>${value}</code>`)}
                ${entry.selector ? html`<span class="ds-table__muted">${entry.inherited ? 'inherited from' : 'on'}</span> <code>${entry.selector.length > 80 ? `${entry.selector.slice(0, 78)}…` : entry.selector}</code>` : nothing}
                ${entry.sheet ? html`<span class="ds-table__muted">${entry.sheet}</span>` : nothing}
            </div>
        `;
    }

    summaryTemplate(ramp) {
        const summary = summarize(this.rows, ramp);
        const facts = [
            [summary.styles, 'text styles'],
            [
                summary.sizes.length,
                summary.offRamp ? html`font sizes, <span class="ds-type-row__warning">${summary.offRamp} off the ramp</span>` : 'font sizes'
            ],
            [summary.weights, 'weights'],
            [summary.families, 'families'],
            [summary.lineHeights, 'line heights'],
            [`${Math.round(summary.tokenShare * 100)}%`, 'of family, size, weight and line-height values come from a token']
        ];
        return html`
            <dl class="ds-type__facts">
                ${facts.map(
                    ([figure, label]) => html`
                        <div>
                            <dt>${label}</dt>
                            <dd>${figure}</dd>
                        </div>
                    `
                )}
            </dl>
            <nav class="ds-type__ramp" aria-label="Font sizes in use">
                ${summary.sizes.map(([size, count]) => html`<a class="ds-type__ramp-step ${ramp.has(size) ? '' : 'ds-type__ramp-step--off'}" href="#ds-type-size-${String(size).replace('.', '-')}" title=${ramp.has(size) ? ramp.get(size).join(', ') : 'Not on the size ramp'} @click=${() => this.setView({ sort: this.view.sort === 'used' ? 'largest' : this.view.sort })}><b>${size}px</b> ×${count}</a>`)}
            </nav>
        `;
    }

    setView(change) {
        Object.assign(this.view, change);
        this.update();
    }

    toggleGroup(group, shown) {
        if (shown) this.hidden.delete(group);
        else this.hidden.add(group);
        this.regroup();
    }

    setViewport(width) {
        this.viewport = Number(width);
        this.selected = null;
        this.chromeSource = null;
        this.update();
        this.scanAll();
    }

    applyPages(text) {
        const paths = text.split('\n').filter(line => line.trim());
        this.setPages(paths);
        writeStored(
            PAGES_KEY,
            this.pages.map(page => page.path)
        );
        this.editing = false;
        this.update();
        this.scanAll();
    }

    submitPages(event) {
        event.preventDefault();
        this.applyPages(new FormData(event.target).get('pages'));
    }

    toggleEditing() {
        this.editing = !this.editing;
        this.update();
    }

    setSplit(id, on) {
        this.split[id] = on;
        this.regroup();
    }

    setShowTokens(on) {
        this.showTokens = on;
        this.update();
    }

    rescan(page) {
        this.collect(page);
        this.regroup();
    }

    resetPages() {
        writeStored(PAGES_KEY, null);
        this.applyPages(this.defaults.map(page => page.path).join('\n'));
    }

    controlsTemplate() {
        const stylesIn = group => this.rows.filter(row => row.pages.some(([page]) => page === group)).length;
        const groupChip = (group, index) => {
            const status = group.status && group.status !== 'done' ? group.status : null;
            const shown = !this.hidden.has(index);
            return html`<ol-chip
                variant="neutral"
                size="small"
                ?selected=${shown}
                count=${status || (shown ? stylesIn(index) : 'off')}
                @ol-chip-select=${event => this.toggleGroup(index, event.detail.selected)}
                ><span class="ds-type-dot" style=${this.pageStyle(index)}></span>${group.label}</ol-chip
            >`;
        };
        return html`
            <div class="ds-type__controls">
                <div class="ds-type__control">
                    <span class="ds-type__label">Pages</span>
                    <ol-chip-group>${this.groups.map(groupChip)}</ol-chip-group>
                    <ol-button size="small" variant="ghost" @click=${() => this.toggleEditing()}>Edit pages</ol-button>
                    <ol-segmented-control
                        size="small"
                        accessible-label="Viewport width"
                        .value=${String(this.viewport)}
                        @ol-segmented-control-change=${event => this.setViewport(event.detail.value)}
                    >
                        ${VIEWPORTS.map(viewport => html`<ol-segment value=${viewport.width}>${viewport.label} ${viewport.width}</ol-segment>`)}
                    </ol-segmented-control>
                </div>
                ${
                    this.editing
                        ? html`
                              <form class="ds-type__pages-form" @submit=${event => this.submitPages(event)}>
                                  <label class="ds-type__label" for="ds-type-pages"
                                      >Paths to scan, one per line. They load as you, so sign in first to audit the signed-in pages.</label
                                  >
                                  <textarea
                                      id="ds-type-pages"
                                      name="pages"
                                      class="ds-type__textarea"
                                      rows="8"
                                      spellcheck="false"
                                      .value=${this.pages.map(page => page.path).join('\n')}
                                  ></textarea>
                                  <div class="ds-type__control">
                                      <ol-button type="submit" variant="primary" size="small">Scan these pages</ol-button>
                                      <ol-button size="small" @click=${() => this.resetPages()}>Reset to the default pages</ol-button>
                                  </div>
                              </form>
                          `
                        : nothing
                }
                <div class="ds-type__control">
                    <span class="ds-type__label">A style is a unique</span>
                    ${PROPERTIES.map(property => html`<ol-toggle variant="button" size="small" label=${property.label} ?checked=${property.id === 'size' || this.split[property.id]} ?disabled=${property.id === 'size'} @ol-toggle-change=${event => this.setSplit(property.id, event.detail.checked)}></ol-toggle>`)}
                </div>
                <div class="ds-type__control">
                    <ol-toggle
                        label="Show tokens"
                        ?checked=${this.showTokens}
                        @ol-toggle-change=${event => this.setShowTokens(event.detail.checked)}
                    ></ol-toggle>
                    <ol-segmented-control
                        size="small"
                        accessible-label="Filter by token use"
                        .value=${this.view.tokens}
                        @ol-segmented-control-change=${event => this.setView({ tokens: event.detail.value })}
                    >
                        <ol-segment value="all">All styles</ol-segment>
                        <ol-segment value="off">Has off-token values</ol-segment>
                        <ol-segment value="on">Fully on tokens</ol-segment>
                    </ol-segmented-control>
                    <ol-segmented-control
                        size="small"
                        accessible-label="Sort"
                        .value=${this.view.sort}
                        @ol-segmented-control-change=${event => this.setView({ sort: event.detail.value })}
                    >
                        <ol-segment value="largest">Largest first</ol-segment>
                        <ol-segment value="smallest">Smallest first</ol-segment>
                        <ol-segment value="used">Most used</ol-segment>
                    </ol-segmented-control>
                    <input
                        class="ds-type__search"
                        type="search"
                        placeholder="Filter by text, selector, token or family"
                        aria-label="Filter styles"
                        .value=${this.view.query}
                        @input=${event => this.setView({ query: event.target.value })}
                    />
                </div>
            </div>
        `;
    }

    listTemplate(ramp) {
        const shown = arrange(this.rows, this.view);
        const pending = this.pages.filter(page => page.status === 'waiting' || page.status === 'scanning');
        const scanning = pending.length > 0;
        const failed = this.pages.filter(page => page.status === 'failed');
        const sectioned = this.view.sort !== 'used';
        const parts = [];
        let size = null;
        let group = [];
        const flush = () => {
            if (!group.length) return;
            const rows = group;
            const uses = rows.reduce((total, row) => total + row.occurrences.length, 0);
            parts.push(html`
                ${
                    sectioned
                        ? html`
                              <h2 class="ds-type-size" id="ds-type-size-${String(rows[0].size).replace('.', '-')}">
                                  ${rows[0].size}px
                                  ${
                                      ramp.has(rows[0].size)
                                          ? html`<span class="ds-type-size__ramp"
                                                >${ramp
                                                    .get(rows[0].size)
                                                    .map(name => name.replace('--font-size-', ''))
                                                    .join(' · ')}</span
                                            >`
                                          : html`<span class="ds-type-row__warning">not on the size ramp</span>`
                                  }
                                  <span class="ds-type-size__count">${rows.length} ${rows.length === 1 ? 'style' : 'styles'} · ${uses} uses</span>
                              </h2>
                          `
                        : nothing
                }
                <ul class="ds-type-rows">
                    ${rows.map(row => this.rowTemplate(row))}
                </ul>
            `);
            group = [];
        };
        for (const row of shown) {
            if (sectioned && row.size !== size) flush();
            size = row.size;
            group.push(row);
        }
        flush();
        return html`
            <p class="ds-type__status" role="status">
                ${scanning ? `Reading the pages: ${this.pages.length - pending.length} of ${this.pages.length} done…` : `${shown.length} of ${this.rows.length} styles`}
                ${failed.map(page => html` <span class="ds-type-row__warning">${page.path} did not load (${page.error}).</span>`)}
            </p>
            ${parts} ${!shown.length && !scanning ? html`<p class="ds-type__empty">No styles match. Clear the filter or turn a page back on.</p>` : nothing}
        `;
    }

    previewTemplate() {
        const row = this.rows.find(candidate => candidate.key === this.selected);
        const occurrences = this.shownOccurrences();
        const current = occurrences[this.cursor];
        const page = this.pages[this.frame];
        const tabs = row ? row.pages : this.pages.map(candidate => [candidate.index, null]);
        const active = row ? this.tab : this.frame;
        return html`
            <aside class="ds-type__preview" aria-label="Live preview">
                <div class="ds-type__tabs">
                    ${tabs.map(([group, count]) => html`<ol-chip size="small" variant="neutral" ?selected=${group === active} count=${count ?? nothing} @ol-chip-select=${() => this.showTab(group)}><span class="ds-type-dot" style=${this.pageStyle(group)}></span>${this.groups[group].label}</ol-chip>`)}
                </div>
                <div class="ds-type__stepper">
                    ${
                        row && occurrences.length
                            ? html`
                                  <ol-button size="small" shape="icon" aria-label="Previous use" @click=${() => this.step(-1)}
                                      ><ol-icon name="chevron-left" size="sm"></ol-icon
                                  ></ol-button>
                                  <span class="ds-type__position">${this.cursor + 1} of ${occurrences.length}</span>
                                  <ol-button size="small" shape="icon" aria-label="Next use" @click=${() => this.step(1)}
                                      ><ol-icon name="chevron-right" size="sm"></ol-icon
                                  ></ol-button>
                                  <code class="ds-type__where" title=${current.path}>${current.desc}</code>
                              `
                            : html`<span class="ds-type__position">${row ? 'No longer on the page' : 'Select a style to see where it is used'}</span>`
                    }
                    ${page?.status === 'done' ? html`<ol-button size="small" variant="ghost" title="Read the page again as it now stands, without reloading it: open a menu in the preview first to include its text." @click=${() => this.rescan(page)}>Rescan</ol-button>` : nothing}
                    ${page ? html`<a class="ds-type__open" href=${page.path} target="_blank" rel="noopener">Open</a>` : nothing}
                </div>
                <div class="ds-type__stage" data-ds-type-stage></div>
            </aside>
        `;
    }

    template() {
        const ramp = rampBySize(this.tokens);
        return html`
            ${this.controlsTemplate()} ${this.summaryTemplate(ramp)}
            <div class="ds-type__panes">
                <div class="ds-type__list">${this.listTemplate(ramp)}</div>
                ${this.previewTemplate()}
            </div>
        `;
    }
}

export function initTextStyles(root) {
    new TextStyleAudit(root).start();
}
