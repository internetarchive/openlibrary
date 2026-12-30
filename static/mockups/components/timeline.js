// <mk-timeline>: items as dots along a horizontal time axis, pannable (drag, sideways scroll) and
// zoomable (trackpad pinch, ctrl+wheel, touch pinch) around the pointer. Items are little book
// spines lying on their sides (called dots below) that fall onto the axis and pile up on each other,
// re-settling as the zoom changes. A few items with images are shown above, each joined to its
// dot by a hairline routed like a subway map: up, a 45° bend, then up into the image. Which ones is
// a fixed random choice that follows the view: zooming in makes room for more, zooming out or
// panning drops the ones that no longer fit. Dots of items with images are drawn in the accent
// colour (or whatever colorBy says); hovering one shows its image above it, over the others if they're in the way. Behind
// the dots, a faded bar per year shows how many items fall in it (per few years, when zoomed out
// too far for a year to show). Items with an end are drawn as labelled bars from time to end
// instead, packed into rows at the bottom of their lane.
//
// Knows nothing about books: set `items` to TimelineItem[], optionally `colorBy` to a function
// giving each item's CSS colour, and `highlight` to a predicate to fade the rest out (and keep
// their images from being shown). The view-years attribute sets how many years a view centred on
// a pinned item starts out showing. The no-year-bars attribute hides the per-year count bars. Styling hooks are CSS custom properties on the element:
// --mk-timeline-ink, --mk-timeline-dot, --mk-timeline-accent.

/**
 * @typedef {object} TimelineItem
 * @property {string} key - unique; also seeds the item's jitter, so it lands in the same spot
 * @property {number} time - fractional year, e.g. 1984.5 for early July 1984
 * @property {number} [span] - years the time could be off by: the dot lands somewhere in
 *   [time, time + span), e.g. 1 for a bare year, so a year's items don't stack into a column
 * @property {string} [label] - shown on hover and as the image's alt text
 * @property {string} [image] - URL of a picture worth showing (a cover)
 * @property {string} [href]
 * @property {boolean} [pinned] - always show its image, right above it, when it's in view
 * @property {number} [lane] - which lane its dot is in, 0 (the default) at the top
 * @property {number} [end] - makes it a bar from time to end, labelled with its label, rather than a dot
 * @property {boolean} [ongoing] - for a bar: it hasn't ended, so its end is drawn as an arrowhead
 * @property {'above'|'below'} [row] - which row its image goes in; 'below' adds one under the axis
 */

const HEIGHT = 420;
const AXIS_Y = HEIGHT - 32;
const BAND_TOP = AXIS_Y - 118; // dots live between here and the axis
const IMAGE_TOP = 10;
const IMAGE_W = 100;
const IMAGE_H = 150;
const IMAGE_GAP = 8;
// Items can be split into lanes, stacked upwards from the axis: the bottom lane's dots pile up on
// the axis, and each lane above piles up on a line just over the tallest pile of the one below.
// The top lane can be up to UPPER_LANE_H high, the others LOWER_LANE_H, though none reaches above
// MIN_LANE_TOP, which leaves room for the hairlines' sideways runs under the images.
const LOWER_LANE_H = 80;
const UPPER_LANE_H = 100;
const LANE_PAD = 6;
const MIN_LANE_TOP = IMAGE_TOP + IMAGE_H + 40;
// Items with row 'below' have their images in a row under the axis labels instead, with the
// hairlines running sideways between BELOW_LEVELS and BELOW_IMAGE_TOP
const BELOW_LEVELS = AXIS_Y + 30;
const BELOW_IMAGE_TOP = BELOW_LEVELS + 50;
const BELOW_HEIGHT = BELOW_IMAGE_TOP + IMAGE_H + 10;
// Picks may be this much closer than an image's width: their images get shifted apart, and
// the hairlines bend to reach them
const PICK_CROWDING = 0.25 * IMAGE_W;
const DOT_W = 3;
const DOT_H = 9; // a book's spine, standing on a shelf
const DOT_GAP = 1; // between piled-up dots
const DOT_RADIUS = 1;
const BAR_H = 16;
const BAR_GAP = 3;
const MIN_TICK_PX = 70;
const MAX_PX_PER_YEAR = 6000; // a month is 500px: month ticks stay a couple to a screen
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/**
 * Three stable pseudo-random numbers in [0, 1) for a string.
 * @param {string} s
 */
function hashPair(s) {
    let h1 = 0x811c9dc5;
    let h2 = 0x9e3779b9;
    let h3 = 0x27d4eb2f;
    for (let i = 0; i < s.length; i++) {
        h1 = Math.imul(h1 ^ s.charCodeAt(i), 16777619);
        h2 = Math.imul(h2 ^ s.charCodeAt(i), 2246822519);
        h3 = Math.imul(h3 ^ s.charCodeAt(i), 3266489917);
    }
    return [h1, h2, h3].map(h => (h >>> 0) / 2 ** 32);
}

/**
 * The tick spacing in years for a zoom level, and how to label a tick.
 * @param {number} pxPerYear
 * @returns {{step: number, format: (t: number, isFirst: boolean) => string}}
 */
function chooseTicks(pxPerYear) {
    const months = [1, 3, 6].map(m => m / 12);
    const years = [1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000];
    // Months by name; the year at each January, and on the first tick so it's always on screen
    const formatMonth = (t, isFirst) => {
        const year = Math.floor(t + 1e-6);
        const month = Math.round((t - year) * 12) % 12;
        if (month === 0) return String(year);
        return isFirst ? `${MONTHS[month]} ${year}` : MONTHS[month];
    };
    for (const step of months) if (step * pxPerYear >= MIN_TICK_PX) return { step, format: formatMonth };
    for (const step of years) if (step * pxPerYear >= MIN_TICK_PX) return { step, format: t => String(Math.round(t)) };
    return { step: 1000, format: t => String(Math.round(t)) };
}

const STYLE = `
:host {
    display: block; position: relative; height: ${HEIGHT}px; overflow: hidden;
    user-select: none; -webkit-user-select: none; touch-action: pan-y; cursor: grab;
    --ink: var(--mk-timeline-ink, #3d3d42);
    --dot: var(--mk-timeline-dot, rgba(61, 61, 66, .55));
    --accent: var(--mk-timeline-accent, #b0413e);
}
:host([dragging]) { cursor: grabbing; }
canvas, svg, .images { position: absolute; inset: 0; width: 100%; height: 100%; }
svg, .images { pointer-events: none; }
.images img { opacity: 0; transition: opacity .2s; }
.images a.ready img { opacity: 1; }
/* A cover-shaped placeholder while the image loads */
.images a:not(.ready)::before {
    content: ''; position: absolute; inset: 0; border-radius: 2px;
    border: 1px dashed var(--line, var(--accent));
    background: color-mix(in srgb, var(--line, var(--accent)) 10%, transparent);
    animation: tombstone 1.2s ease-in-out infinite alternate;
}
@keyframes tombstone { from { opacity: .35; } to { opacity: .8; } }
path { fill: none; stroke: var(--line, var(--accent)); stroke-width: .8; stroke-linejoin: round; }
.images a {
    position: absolute; top: ${IMAGE_TOP}px; width: ${IMAGE_W}px; height: ${IMAGE_H}px; pointer-events: auto;
    display: flex; align-items: flex-end; justify-content: center;
}
.images img {
    max-width: 100%; max-height: 100%; border-radius: 2px; background: #eee;
    box-shadow: 0 1px 2px rgba(0, 0, 0, .2), 0 3px 10px rgba(0, 0, 0, .12);
}
.images a:hover img, .images a.active img { outline: 1.5px solid var(--line, var(--accent)); outline-offset: 1px; }
.images a.below { align-items: flex-start; }
/* A shown image whose dot is hovered gets a sheen sweeping across it once: a band of the
   mask, so it follows the image's own shape */
.images a.active img {
    -webkit-mask-image: linear-gradient(110deg, #000 38%, rgba(0, 0, 0, .3) 50%, #000 62%);
    mask-image: linear-gradient(110deg, #000 38%, rgba(0, 0, 0, .3) 50%, #000 62%);
    -webkit-mask-size: 300% 100%;
    mask-size: 300% 100%;
    animation: sheen .45s ease-out both;
}
@keyframes sheen {
    from { -webkit-mask-position: 100% 0; mask-position: 100% 0; }
    to { -webkit-mask-position: 0 0; mask-position: 0 0; }
}
/* The mask clips the image's own outline, so outline the link's rendering instead */
.images a.active {
    filter: drop-shadow(1.5px 0 0 var(--line)) drop-shadow(-1.5px 0 0 var(--line))
        drop-shadow(0 1.5px 0 var(--line)) drop-shadow(0 -1.5px 0 var(--line));
}
.images a.active img { outline: none; }
.images a.hover { z-index: 2; pointer-events: none; }
.images a.hover img { box-shadow: 0 2px 4px rgba(0, 0, 0, .25), 0 8px 24px rgba(0, 0, 0, .25); }
.tip {
    position: absolute; pointer-events: none; transform: translate(-50%, -100%); margin-top: -10px;
    padding: 4px 8px; border-radius: 6px; background: rgba(30, 30, 34, .9); color: #fff;
    font: 12px/1.3 system-ui, sans-serif; white-space: nowrap; max-width: 280px; overflow: hidden; text-overflow: ellipsis;
}
.tip[hidden] { display: none; }
`;

class MkTimeline extends HTMLElement {
    constructor() {
        super();
        const root = this.attachShadow({ mode: 'open' });
        root.innerHTML = `<style>${STYLE}</style>
            <canvas></canvas>
            <svg aria-hidden="true"></svg>
            <div class="images"></div>
            <div class="tip" hidden></div>`;
        this._canvas = root.querySelector('canvas');
        this._svg = root.querySelector('svg');
        this._images = root.querySelector('.images');
        this._tip = root.querySelector('.tip');
        /**
         * Sorted by t. y is where the dot is drawn, easing towards targetY, its resting place in
         * the pile; drop orders the fall; priority decides which items get their image shown.
         * @type {{item: TimelineItem, t: number, y: number, targetY: number, drop: number, priority: number}[]}
         */
        this._points = [];
        this._start = 0; // the year at the left edge
        this._pxPerYear = 1;
        this._width = 0;
        this._height = HEIGHT;
        this._fitted = false;
        /** @type {typeof this._points} */
        this._picked = [];
        /** Shown picks' elements by item key, kept across frames so images don't reload */
        /** @type {Map<string, {a: HTMLAnchorElement, g: SVGGElement}>} */
        this._pickEls = new Map();
        /** @type {(typeof this._points)[number] | null} */
        this._hovered = null;
        /** @type {Map<number, {x: number, y: number}>} */
        this._pointers = new Map();
        this._onResize = new ResizeObserver(() => this._resize());
    }

    connectedCallback() {
        this._onResize.observe(this);
        this._listen();
    }

    disconnectedCallback() {
        this._onResize.disconnect();
    }

    /** @param {TimelineItem[]} items */
    set items(items) {
        this._height = items.some(item => item.row === 'below') ? BELOW_HEIGHT : HEIGHT;
        this.style.height = `${this._height}px`;
        /** @type {number[]} lane numbers, top first */
        this._laneIds = [...new Set(items.map(item => item.lane || 0))].sort((a, b) => a - b);
        /** Items with an end, as bars; y is the bar's centre, set by _layoutDots */
        /** @type {{item: TimelineItem, y: number}[]} */
        this._bars = items.filter(item => item.end != null).map(item => ({ item, y: AXIS_Y }));
        /** @type {Map<number, {base: number, top: number}>} each lane's band, set by _layoutDots */
        this._laneBounds = new Map();
        // The lines between lanes, top first: where they go (set by _layoutDots), and where they're
        // drawn, easing there
        /** @type {number[]} */
        this._sepTargets = [];
        /** @type {number[]} */
        this._sepYs = [];
        this._points = items
            .filter(item => item.end == null)
            .map(item => {
                const [u1, u2, u3] = hashPair(item.key);
                // Dots start scattered at random heights and fall from there, lowest first
                const y = AXIS_Y - 7 - u2 * (AXIS_Y - 7 - BAND_TOP);
                return { item, t: item.time + u1 * (item.span || 0), y, targetY: y, drop: u2, priority: u3 };
            })
            .sort((a, b) => a.t - b.t);
        this._layoutPx = 0;
        /** @type {Map<number, number>} items per calendar year */
        this._yearCounts = new Map();
        for (const p of this._points) {
            const year = Math.floor(p.t);
            this._yearCounts.set(year, (this._yearCounts.get(year) || 0) + 1);
        }
        this._bins = new Map();
        this._fitted = false;
        this._resize();
    }

    get items() {
        return [...this._points.map(p => p.item), ...this._bars.map(b => b.item)];
    }

    /**
     * Each dot's colour; by default the accent colour for items with an image, else --dot.
     * @param {((item: TimelineItem) => string) | null} fn
     */
    set colorBy(fn) {
        this._colorBy = fn;
        this._draw();
    }

    /** @returns {(item: TimelineItem) => string} the colour each dot is drawn in */
    get colorBy() {
        // The default depends on CSS, so it's the one last drawn with
        return this._colorBy || this._colorOf;
    }

    /**
     * Fade out every item this returns false for, and show images only of the rest; null for all.
     * @param {((item: TimelineItem) => boolean) | null} fn
     */
    set highlight(fn) {
        this._highlight = fn;
        this._draw();
    }

    /**
     * Zoom and pan so every item is in view; with a pinned item, centred on it (zoomed out no
     * further than zooming allows, so items far to one side may be out of view), and zoomed in to
     * show just the view-years attribute's years if it's set.
     */
    fit() {
        if (!this._points.length || !this._width) return;
        const first = this._points[0].t;
        const last = this._points[this._points.length - 1].t;
        const pad = 24;
        const fitPx = (this._width - 2 * pad) / Math.max(last - first, 1);
        const pinned = this._points.find(p => p.item.pinned);
        if (pinned) {
            const reach = Math.max(pinned.t - first, last - pinned.t, 0.5);
            const viewYears = Number(this.getAttribute('view-years'));
            this._pxPerYear =
                viewYears > 0
                    ? Math.min(MAX_PX_PER_YEAR, Math.max(fitPx * 0.6, this._width / viewYears))
                    : Math.max(fitPx * 0.6, Math.min(fitPx, (this._width / 2 - pad) / reach));
            this._start = pinned.t - this._width / 2 / this._pxPerYear;
        } else {
            this._pxPerYear = fitPx;
            this._start = first - pad / this._pxPerYear;
        }
        this._fitted = true;
        this._draw();
    }

    _resize() {
        const width = this.clientWidth;
        if (!width) return;
        this._width = width;
        const dpr = window.devicePixelRatio || 1;
        this._canvas.width = Math.round(width * dpr);
        this._canvas.height = Math.round(this._height * dpr);
        this._svg.setAttribute('viewBox', `0 0 ${width} ${this._height}`);
        if (!this._fitted) this.fit();
        else this._draw();
    }

    /**
     * The band an item's dot piles up in: from base up to top.
     * @param {TimelineItem} item
     * @returns {{base: number, top: number}}
     */
    _lane(item) {
        return this._laneBounds.get(item.lane || 0) || { base: AXIS_Y, top: BAND_TOP };
    }

    /** The y the topmost lane reaches up to. */
    _lanesTop() {
        return this._laneBounds.get(this._laneIds[0])?.top ?? BAND_TOP;
    }

    /** @param {number} t */
    _x(t) {
        return (t - this._start) * this._pxPerYear;
    }

    _listen() {
        if (this._listening) return;
        this._listening = true;
        this.addEventListener('wheel', e => this.handleWheel(e), { passive: false });

        // Safari's own pinch events
        let lastScale = 1;
        this.addEventListener('gesturestart', e => {
            e.preventDefault();
            lastScale = 1;
        });
        this.addEventListener('gesturechange', e => {
            e.preventDefault();
            const { left } = this.getBoundingClientRect();
            this._zoom(/** @type {any} */ (e).scale / lastScale, /** @type {any} */ (e).clientX - left);
            lastScale = /** @type {any} */ (e).scale;
        });

        let dragged = false;
        this.addEventListener('pointerdown', e => {
            if (e.button !== 0 || e.composedPath().some(n => n instanceof HTMLAnchorElement)) return;
            this.setPointerCapture(e.pointerId);
            this._pointers.set(e.pointerId, { x: e.offsetX, y: e.offsetY });
            dragged = false;
        });
        this.addEventListener('pointermove', e => {
            const prev = this._pointers.get(e.pointerId);
            if (!prev) {
                this._hover(e.offsetX, e.offsetY);
                return;
            }
            const others = [...this._pointers].filter(([id]) => id !== e.pointerId).map(([, p]) => p);
            if (others.length === 1) {
                // Two-finger pinch: scale by the change in finger spread, around their midpoint
                const other = others[0];
                const before = Math.hypot(prev.x - other.x, prev.y - other.y);
                const after = Math.hypot(e.offsetX - other.x, e.offsetY - other.y);
                if (before > 0) this._zoom(after / before, (e.offsetX + other.x) / 2);
            } else if (Math.abs(e.offsetX - prev.x) > 0) {
                if (!dragged && Math.abs(e.offsetX - prev.x) < 3) return;
                dragged = true;
                this.setAttribute('dragging', '');
                this._pan(e.offsetX - prev.x);
            }
            this._pointers.set(e.pointerId, { x: e.offsetX, y: e.offsetY });
        });
        const release = e => {
            this._pointers.delete(e.pointerId);
            if (!this._pointers.size) this.removeAttribute('dragging');
        };
        this.addEventListener('pointerup', e => {
            release(e);
            if (!dragged && this._hovered?.item.href) {
                if (e.metaKey || e.ctrlKey) window.open(this._hovered.item.href, '_blank');
                else window.location.href = this._hovered.item.href;
            }
        });
        this.addEventListener('pointercancel', release);
        this.addEventListener('pointerleave', () => this._hover(-1, -1));
    }

    /**
     * Zoom (trackpad pinch, ctrl+wheel) or pan (sideways scroll) for a wheel event. Public so a
     * page can pass on wheel events from nearby controls, e.g. so pinching over a legend that's
     * being hovered zooms the timeline. Zooms around the pointer's x, clamped to the timeline.
     * @param {WheelEvent} e - from a listener added with {passive: false}
     */
    handleWheel(e) {
        if (e.ctrlKey) {
            // Trackpad pinches arrive as ctrl+wheel
            e.preventDefault();
            const anchorX = Math.min(this._width, Math.max(0, e.clientX - this.getBoundingClientRect().left));
            // Trackpads send many small deltas, mouse wheels a few big ones: cap each step
            this._zoom(Math.exp(-Math.max(-25, Math.min(25, e.deltaY)) * 0.01), anchorX);
        } else if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) {
            e.preventDefault();
            this._pan(-(e.shiftKey && !e.deltaX ? e.deltaY : e.deltaX));
        }
        // Plain vertical scrolling is left to the page
    }

    /**
     * @param {number} factor - >1 zooms in
     * @param {number} anchorX - px from the left edge that stays put
     */
    _zoom(factor, anchorX) {
        const fitPx = this._points.length > 1 ? (this._width - 48) / Math.max(this._points[this._points.length - 1].t - this._points[0].t, 1) : 1;
        const anchorT = this._start + anchorX / this._pxPerYear;
        this._pxPerYear = Math.min(MAX_PX_PER_YEAR, Math.max(fitPx * 0.6, this._pxPerYear * factor));
        this._start = anchorT - anchorX / this._pxPerYear;
        this._clamp();
        this._move();
    }

    /** @param {number} dx - px to move the content right */
    _pan(dx) {
        this._start -= dx / this._pxPerYear;
        this._clamp();
        this._move();
    }

    /** Keep at least half the view over the items. */
    _clamp() {
        if (!this._points.length) return;
        const viewYears = this._width / this._pxPerYear;
        const first = this._points[0].t;
        const last = this._points[this._points.length - 1].t;
        this._start = Math.min(last - viewYears / 2, Math.max(first - viewYears / 2, this._start));
    }

    _move() {
        this._hover(-1, -1);
        this._draw();
    }

    /**
     * Which items with images to show at the current view: in fixed random priority order, each
     * one not too close to a higher-priority one already taken. So a view always shows the same
     * ones, zooming in mostly just adds more, and panning swaps them only at the edges. Any room
     * left in the row then goes to the next in priority order wherever they are, so the row is
     * full whenever enough items have images; their hairlines travel further to reach them.
     * @param {'above'|'below'} row
     */
    _choosePicks(row) {
        const sep = IMAGE_W - PICK_CROWDING;
        const candidates = this._points
            .filter(p => {
                const x = this._x(p.t);
                return (
                    p.item.image &&
                    (p.item.row || 'above') === row &&
                    !this._failed?.has(p.item.key) &&
                    x >= 0 &&
                    x <= this._width &&
                    (!this._highlight || this._highlight(p.item))
                );
            })
            .sort((a, b) => Number(!!b.item.pinned) - Number(!!a.item.pinned) || b.priority - a.priority);
        // How many fit side by side. A pinned image stays above its dot, so then each side of it
        // has its own room
        const pinned = candidates[0]?.item.pinned ? candidates[0] : null;
        const per = IMAGE_W + IMAGE_GAP;
        const room = pinned
            ? (() => {
                  const x = this._slotPinned(pinned);
                  const half = IMAGE_W / 2 + IMAGE_GAP;
                  return { left: Math.floor((x - half - 4) / per), right: Math.floor((this._width - 4 - x - half) / per) };
              })()
            : { left: Math.floor((this._width - 8) / per), right: 0 };
        const counts = { left: 0, right: 0 };
        /** @param {(typeof this._points)[number]} p */
        const sideOf = p => (pinned && p.t > pinned.t ? 'right' : 'left');
        const picked = pinned ? [pinned] : [];
        /** @param {(typeof this._points)[number]} p */
        const take = p => {
            const side = sideOf(p);
            if (counts[side] >= room[side]) return;
            counts[side]++;
            picked.push(p);
        };
        // Spaced out first, in priority order, then any room left goes to the next in priority
        for (const p of candidates) {
            if (p === pinned) continue;
            const x = this._x(p.t);
            if (picked.every(q => Math.abs(this._x(q.t) - x) >= sep)) take(p);
        }
        const taken = new Set(picked);
        for (const p of candidates) {
            if (!taken.has(p)) take(p);
        }
        return picked.sort((a, b) => a.t - b.t);
    }

    /** Place the picks' images in their rows and route their hairlines. */
    _drawPicks() {
        const keep = new Set();
        this._picked = [];
        for (const row of /** @type {const} */ (['above', 'below'])) {
            const picked = this._choosePicks(row);
            this._picked.push(...picked);
            this._drawRow(picked, row, keep);
        }
        for (const [key, els] of this._pickEls) {
            if (keep.has(key)) continue;
            els.a.remove();
            els.g.remove();
            this._pickEls.delete(key);
        }
    }

    /**
     * @param {typeof this._points} picked - sorted by t
     * @param {'above'|'below'} row
     * @param {Set<string>} keep - collects the keys of the items shown
     */
    _drawRow(picked, row, keep) {
        const minSep = IMAGE_W + IMAGE_GAP;
        const half = IMAGE_W / 2 + 4;

        // Each image goes above its dot, pushed sideways just enough not to overlap its neighbours;
        // keeping the order means no two hairlines cross
        const slots = picked.map(p => this._x(p.t));
        const pi = picked.findIndex(p => p.item.pinned);
        if (pi >= 0) {
            // The pinned image stays put above its dot; each side packs away from it
            slots[pi] = this._slotPinned(picked[pi]);
            for (let i = pi + 1; i < slots.length; i++) slots[i] = Math.max(slots[i], slots[i - 1] + minSep);
            for (let i = slots.length - 1; i > pi; i--) {
                slots[i] = Math.max(slots[i - 1] + minSep, Math.min(slots[i], i + 1 < slots.length ? slots[i + 1] - minSep : Infinity, this._width - half));
            }
            for (let i = pi - 1; i >= 0; i--) slots[i] = Math.min(slots[i], slots[i + 1] - minSep);
            for (let i = 0; i < pi; i++) slots[i] = Math.min(slots[i + 1] - minSep, Math.max(slots[i], i ? slots[i - 1] + minSep : half));
        } else {
            for (let i = 1; i < slots.length; i++) slots[i] = Math.max(slots[i], slots[i - 1] + minSep);
            for (let i = slots.length - 1; i >= 0; i--) {
                slots[i] = Math.min(slots[i], i + 1 < slots.length ? slots[i + 1] - minSep : Infinity, this._width - half);
            }
            for (let i = 0; i < slots.length; i++) slots[i] = Math.max(slots[i], i ? slots[i - 1] + minSep : half);
        }

        const levels = this._assignLevels(picked, slots, row);
        picked.forEach((p, i) => {
            const key = p.item.key;
            keep.add(key);
            let els = this._pickEls.get(key);
            if (!els) {
                els = this._createPickEls(p);
                this._pickEls.set(key, els);
            }
            this._placePick(els, p, slots[i], levels[i]);
            els.a.classList.toggle('active', p === this._hovered);
        });
    }

    /**
     * Where a pinned item's image goes: right above its dot, kept inside the view.
     * @param {(typeof this._points)[number]} p
     */
    _slotPinned(p) {
        const half = IMAGE_W / 2 + 4;
        return Math.min(this._width - half, Math.max(half, this._x(p.t)));
    }

    /**
     * Show the hovered dot's image, if it has one and it isn't already shown: right above the dot,
     * over any shown images in the way.
     */
    _drawHoverPick() {
        const p = this._hovered;
        const wanted = p?.item.image && !this._picked.includes(p) && !this._failed?.has(p.item.key) ? p : null;
        if (this._hoverPick && this._hoverPick.p !== wanted) {
            this._hoverPick.a.remove();
            this._hoverPick.g.remove();
            this._hoverPick = null;
        }
        if (!wanted) return;
        if (!this._hoverPick) {
            this._hoverPick = { p: wanted, ...this._createPickEls(wanted) };
            this._hoverPick.a.classList.add('hover');
        }
        const half = IMAGE_W / 2 + 4;
        const level = wanted.item.row === 'below' ? BELOW_LEVELS : this._lanesTop() - 8;
        this._placePick(this._hoverPick, wanted, Math.min(this._width - half, Math.max(half, this._x(wanted.t))), level);
    }

    /**
     * The height of each hairline's sideways run. Lines heading the same way get their own heights,
     * nested so none crosses another: heading left, the one ending furthest left runs lowest;
     * heading right, the one ending furthest right does. (Lines heading opposite ways never share
     * a stretch, since picks and slots are in the same order.) Below the axis it's mirrored: the
     * one ending furthest out runs highest, nearest the dots.
     * @param {(typeof this._points)} picked - sorted by t
     * @param {number[]} slots - each pick's image centre
     * @param {'above'|'below'} row
     * @returns {number[]} a y per pick
     */
    _assignLevels(picked, slots, row) {
        // near: the level closest to the dots; far: closest to the images
        const [near, far] = row === 'below' ? [BELOW_LEVELS, BELOW_IMAGE_TOP - 14] : [this._lanesTop() - 8, IMAGE_TOP + IMAGE_H + 14];
        const dirY = Math.sign(far - near);
        const levels = picked.map(() => (near + far) / 2);
        const left = [];
        const right = [];
        picked.forEach((p, i) => {
            const dx = slots[i] - this._x(p.t);
            if (dx < -1) left.push(i);
            else if (dx > 1) right.push(i);
        });
        left.sort((a, b) => slots[a] - slots[b]);
        right.sort((a, b) => slots[b] - slots[a]);
        for (const group of [left, right]) {
            const step = Math.min(4, Math.abs(far - near) / Math.max(1, group.length));
            group.forEach((i, k) => {
                levels[i] = near + dirY * k * step;
            });
        }
        return levels;
    }

    /**
     * Put a pick's image at slot (its centre's x) and route its hairline there from the dot: up (or
     * down, to the row below) to its level, sideways with 45° corners, then on into the image.
     * @param {{a: HTMLAnchorElement, g: SVGGElement}} els
     * @param {(typeof this._points)[number]} p
     * @param {number} slot
     * @param {number} level - y of the sideways run
     */
    _placePick(els, p, slot, level) {
        const below = p.item.row === 'below';
        // up: -1 heading to the row above, 1 to the row below
        const up = below ? 1 : -1;
        const imageTop = below ? BELOW_IMAGE_TOP : IMAGE_TOP;
        const imageEdge = below ? imageTop : imageTop + IMAGE_H;
        const x = this._x(p.t);
        const dx = slot - x;
        const corner = Math.min(8, Math.abs(dx) / 2);
        const dir = Math.sign(dx);
        const from = p.y + up * (DOT_H / 2);
        const start = below ? Math.max(from, level - corner) : Math.min(from, level + corner);
        const d =
            Math.abs(dx) < 1
                ? `M${x},${from} V${imageEdge}`
                : `M${x},${from} V${start} L${x + dir * corner},${level} H${slot - dir * corner} L${slot},${level + up * corner} V${imageEdge}`;
        els.g.firstElementChild.setAttribute('d', d);
        els.a.style.left = `${slot - IMAGE_W / 2}px`;
        els.a.style.top = `${imageTop}px`;
        els.a.classList.toggle('below', below);
        // Hairline and outline take the dot's colour
        const color = this._colorOf(p.item);
        els.g.style.setProperty('--line', color);
        els.a.style.setProperty('--line', color);
    }

    /**
     * Elements for a newly shown image and its hairline. They fade in once the image loads (a
     * hairline to nothing looks broken); an image that fails is never shown again.
     * @param {(typeof this._points)[number]} p
     * @returns {{a: HTMLAnchorElement, g: SVGGElement}}
     */
    _createPickEls(p) {
        const svgNS = 'http://www.w3.org/2000/svg';
        const g = document.createElementNS(svgNS, 'g');
        g.append(document.createElementNS(svgNS, 'path'));
        const a = document.createElement('a');
        if (p.item.href) a.href = p.item.href;
        a.title = p.item.label || '';
        const img = document.createElement('img');
        img.alt = p.item.label || '';
        img.onload = () => a.classList.add('ready');
        img.onerror = () => {
            (this._failed ??= new Set()).add(p.item.key);
            this._draw();
        };
        img.src = p.item.image;
        a.append(img);
        this._svg.append(g);
        this._images.append(a);
        return { a, g };
    }

    /**
     * Show the label of the dot nearest the pointer, if one is close enough.
     * @param {number} x
     * @param {number} y
     */
    _hover(x, y) {
        /** @type {any} */
        let best = this._bars.find(b => Math.abs(b.y - y) <= BAR_H / 2 && x >= this._x(b.item.time) && x <= this._x(b.item.end)) || null;
        let bestD = 64; // within 8px
        for (const p of best ? [] : this._points) {
            const dx = this._x(p.t) - x;
            if (dx < -8) continue;
            if (dx > 8) break;
            const d = dx * dx + (p.y - y) ** 2;
            if (d < bestD) {
                bestD = d;
                best = p;
            }
        }
        if (best === this._hovered) return;
        this._hovered = best;
        this._tip.hidden = !best?.item.label;
        if (best?.item.label) {
            this._tip.textContent = best.item.label;
            const tipX = best.item.end != null ? x : this._x(best.t);
            this._tip.style.left = `${Math.min(this._width - 80, Math.max(80, tipX))}px`;
            this._tip.style.top = `${best.item.end != null ? best.y - BAR_H / 2 : best.y}px`;
        }
        this.style.cursor = best?.item.href ? 'pointer' : '';
        this._draw();
    }

    /**
     * Item counts per bar: per year, or per few years once a year is too narrow to see.
     * @returns {{years: number, counts: Map<number, number>, max: number}}
     */
    _binCounts() {
        const years = [1, 2, 5, 10, 25, 50, 100].find(n => n * this._pxPerYear >= 6) || 100;
        this._bins ??= new Map();
        if (!this._bins.has(years)) {
            const counts = new Map();
            for (const [year, count] of this._yearCounts || []) {
                const bin = Math.floor(year / years) * years;
                counts.set(bin, (counts.get(bin) || 0) + count);
            }
            this._bins.set(years, { years, counts, max: Math.max(1, ...counts.values()) });
        }
        return this._bins.get(years);
    }

    /**
     * Where each dot comes to rest at the current zoom: dropped one at a time onto the axis, it
     * lands at the lowest height clear of every dot already there, so they stack like bricks. Panning doesn't change it.
     * A pile taller than the band spills its extra dots into it at random heights, over the rest.
     */
    _layoutDots() {
        const d = DOT_W + DOT_GAP;
        const step = DOT_H + DOT_GAP;
        // Bottom lane first, so each lane's tallest pile is known before the one above piles up on it
        const byLane = Map.groupBy(this._points, p => p.item.lane || 0);
        const barsByLane = Map.groupBy(this._bars, b => b.item.lane || 0);
        this._sepTargets = [];
        let base = AXIS_Y;
        for (let i = this._laneIds.length - 1; i >= 0; i--) {
            const lane = this._laneIds[i];
            // Bars first, each in the lowest row where it overlaps none (in px, so a label has room)
            /** @type {number[]} each row's rightmost end */
            const rowEnds = [];
            for (const b of (barsByLane.get(lane) || []).sort((a, c) => a.item.time - c.item.time)) {
                const x0 = b.item.time * this._pxPerYear;
                let row = rowEnds.findIndex(end => end + 4 <= x0);
                if (row < 0) row = rowEnds.push(0) - 1;
                rowEnds[row] = b.item.end * this._pxPerYear;
                b.y = base - BAR_GAP - BAR_H / 2 - row * (BAR_H + BAR_GAP);
            }
            const barsH = rowEnds.length * (BAR_H + BAR_GAP);
            base -= barsH;
            const cap = this._laneIds.length === 1 ? AXIS_Y - BAND_TOP : i === 0 ? UPPER_LANE_H : LOWER_LANE_H;
            const top = Math.max(MIN_LANE_TOP, base - cap);
            this._laneBounds.set(lane, { base, top });
            const maxH = base - 7 - top;
            /** @type {Map<number, {x: number, h: number}[]>} landed dots by d-wide column */
            const landed = new Map();
            let tallest = 0;
            for (const p of (byLane.get(lane) || []).sort((a, b) => a.drop - b.drop)) {
                const x = p.t * this._pxPerYear;
                const column = Math.floor(x / d);
                // Heights where this dot would overlap a landed one
                const blocked = [];
                for (let c = column - 1; c <= column + 1; c++) {
                    for (const q of landed.get(c) || []) {
                        if (Math.abs(q.x - x) >= d) continue;
                        blocked.push([q.h - step, q.h + step]);
                    }
                }
                blocked.sort((a, b) => a[0] - b[0]);
                let h = 0;
                for (const [lo, hi] of blocked) {
                    if (lo >= h) break;
                    if (hi > h) h = hi;
                }
                if (h > maxH) {
                    h = ((p.drop * 9973) % 1) * maxH;
                } else {
                    if (!landed.has(column)) landed.set(column, []);
                    landed.get(column).push({ x, h });
                    tallest = Math.max(tallest, h);
                }
                p.targetY = base - DOT_H / 2 - 2 - h;
            }
            if (i > 0) {
                const dotsH = byLane.has(lane) ? tallest + DOT_H + 2 : 0;
                base = Math.max(MIN_LANE_TOP + 10, base - dotsH - LANE_PAD);
                this._sepTargets.unshift(base);
            }
        }
    }

    /**
     * Move every dot a step towards its resting place.
     * @returns {boolean} whether any is still moving
     */
    _stepDots() {
        if (this._layoutPx !== this._pxPerYear) {
            this._layoutDots();
            this._layoutPx = this._pxPerYear;
        }
        let moving = false;
        this._sepYs = this._sepTargets.map((target, i) => {
            const y = this._sepYs[i] ?? target;
            if (Math.abs(target - y) < 0.3) return target;
            moving = true;
            return y + (target - y) * 0.2;
        });
        for (const p of this._points) {
            const dy = p.targetY - p.y;
            if (Math.abs(dy) < 0.3) {
                p.y = p.targetY;
            } else {
                p.y += dy * 0.2;
                moving = true;
            }
        }
        return moving;
    }

    /** Redraw on the next frame, and keep going while dots are still falling. */
    _draw() {
        if (this._frame) return;
        this._frame = requestAnimationFrame(() => {
            this._frame = 0;
            const moving = this._stepDots();
            this._render();
            if (moving) this._draw();
        });
    }

    _render() {
        const ctx = this._canvas.getContext('2d');
        if (!ctx || !this._width) return;
        const dpr = window.devicePixelRatio || 1;
        const style = getComputedStyle(this);
        const ink = style.getPropertyValue('--ink').trim();
        const dot = style.getPropertyValue('--dot').trim();
        const accent = style.getPropertyValue('--accent').trim();
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, this._width, this._height);

        // The future, greyed out
        const now = new Date();
        const nowX = this._x(now.getFullYear() + (now.getMonth() + now.getDate() / 31) / 12);
        if (nowX < this._width) {
            ctx.fillStyle = ink;
            ctx.globalAlpha = 0.06;
            ctx.fillRect(Math.max(0, nowX), 0, this._width - Math.max(0, nowX), this._height);
            ctx.globalAlpha = 1;
        }

        // A ruler at each new year, or at each tick once ticks are years apart
        const { step, format } = chooseTicks(this._pxPerYear);
        const span = Math.max(1, step);
        const end = this._start + this._width / this._pxPerYear;
        ctx.strokeStyle = ink;
        ctx.globalAlpha = 0.1;
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (let t = Math.ceil(this._start / span) * span; t <= end; t += span) {
            const x = Math.round(this._x(t)) + 0.5;
            ctx.moveTo(x, 0);
            ctx.lineTo(x, AXIS_Y);
        }
        ctx.stroke();
        ctx.globalAlpha = 1;

        // Axis and ticks
        ctx.strokeStyle = ink;
        ctx.globalAlpha = 0.35;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(0, AXIS_Y + 0.5);
        ctx.lineTo(this._width, AXIS_Y + 0.5);
        ctx.stroke();
        // Lines between lanes
        ctx.globalAlpha = 0.15;
        ctx.beginPath();
        for (const y of this._sepYs) {
            ctx.moveTo(0, Math.round(y) + 0.5);
            ctx.lineTo(this._width, Math.round(y) + 0.5);
        }
        ctx.stroke();
        ctx.globalAlpha = 0.35;
        ctx.font = '12px system-ui, sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'top';
        ctx.fillStyle = ink;
        const firstTick = Math.ceil(this._start / step) * step;
        for (let t = firstTick; t <= end; t += step) {
            const x = Math.round(this._x(t)) + 0.5;
            ctx.globalAlpha = 0.35;
            ctx.beginPath();
            ctx.moveTo(x, AXIS_Y);
            ctx.lineTo(x, AXIS_Y + 5);
            ctx.stroke();
            ctx.globalAlpha = 0.75;
            ctx.fillText(format(t, t === firstTick), x, AXIS_Y + 9);
        }
        ctx.globalAlpha = 1;

        // A bar per year, on a log scale: reprints pile up in recent years (hundreds a year
        // against a handful), which would flatten the rest
        ctx.fillStyle = ink;
        ctx.globalAlpha = 0.08;
        const { years, counts, max } = this._binCounts();
        const barTop = BAND_TOP - 10;
        for (const [bin, count] of this.hasAttribute('no-year-bars') ? [] : counts) {
            const x0 = this._x(bin);
            const x1 = this._x(bin + years);
            if (x1 < 0 || x0 > this._width) continue;
            const h = ((AXIS_Y - barTop) * Math.log1p(count)) / Math.log1p(max);
            ctx.fillRect(x0, AXIS_Y - h, x1 - x0 - 1, h);
        }
        ctx.globalAlpha = 1;

        // Dots, only those in view, batched by colour
        const colorOf = this._colorBy || (item => (item.image ? accent : dot));
        this._colorOf = colorOf;
        /** @type {Map<string, Path2D>} by colour, then faded ones prefixed with "~" */
        const paths = new Map();
        for (const p of this._points) {
            const x = this._x(p.t);
            if (x < -DOT_W) continue;
            if (x > this._width + DOT_W) break;
            const faded = this._highlight && !this._highlight(p.item);
            const group = `${faded ? '~' : ''}${colorOf(p.item)}`;
            if (!paths.has(group)) paths.set(group, new Path2D());
            paths.get(group).roundRect(x - DOT_W / 2, p.y - DOT_H / 2, DOT_W, DOT_H, DOT_RADIUS);
        }
        for (const [group, path] of paths) {
            const faded = group.startsWith('~');
            ctx.globalAlpha = faded ? 0.12 : 0.75;
            ctx.fillStyle = faded ? group.slice(1) : group;
            ctx.fill(path);
        }
        ctx.globalAlpha = 1;
        this._drawBars(ctx, colorOf);

        this._drawPicks();
        this._drawHoverPick();
        const highlighted = [...this._picked];
        if (this._hovered) highlighted.push(this._hovered);
        for (const p of highlighted) {
            if (p.item.end != null) continue;
            ctx.fillStyle = colorOf(p.item);
            ctx.beginPath();
            ctx.roundRect(this._x(p.t) - DOT_W / 2 - 0.5, p.y - DOT_H / 2 - 0.5, DOT_W + 1, DOT_H + 1, DOT_RADIUS + 0.3);
            ctx.fill();
        }
    }

    /**
     * Bars, labelled inside; a label sticks to the left edge while its bar starts off-screen.
     * @param {CanvasRenderingContext2D} ctx
     * @param {(item: TimelineItem) => string} colorOf
     */
    _drawBars(ctx, colorOf) {
        ctx.font = '11px system-ui, sans-serif';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        for (const b of this._bars) {
            const x0 = this._x(b.item.time);
            const x1 = Math.max(x0 + 2, this._x(b.item.end));
            if (x1 < 0 || x0 > this._width) continue;
            const faded = this._highlight && !this._highlight(b.item);
            const color = colorOf(b.item);
            const hovered = this._hovered === b;
            const top = b.y - BAR_H / 2 + 0.5;
            const bottom = b.y + BAR_H / 2 - 0.5;
            ctx.beginPath();
            if (b.item.ongoing) {
                // Rounded on the left, a ">" point on the right
                const tip = Math.max(x0 + 6, x1 - 0.5);
                const shoulder = Math.max(x0 + 4, tip - BAR_H / 2);
                ctx.moveTo(shoulder, top);
                ctx.lineTo(tip, b.y);
                ctx.lineTo(shoulder, bottom);
                ctx.arcTo(x0 + 0.5, bottom, x0 + 0.5, top, 4);
                ctx.arcTo(x0 + 0.5, top, shoulder, top, 4);
                ctx.closePath();
            } else {
                ctx.roundRect(x0 + 0.5, top, x1 - x0 - 1, BAR_H - 1, 4);
            }
            ctx.fillStyle = color;
            ctx.globalAlpha = faded ? 0.04 : hovered ? 0.3 : 0.16;
            ctx.fill();
            ctx.strokeStyle = color;
            ctx.globalAlpha = faded ? 0.12 : 0.7;
            ctx.stroke();
            if (b.item.label) {
                ctx.save();
                ctx.beginPath();
                ctx.rect(x0, b.y - BAR_H / 2, x1 - x0, BAR_H);
                ctx.clip();
                ctx.fillStyle = color;
                ctx.globalAlpha = faded ? 0.2 : 1;
                ctx.fillText(b.item.label, Math.max(x0, 0) + 6, b.y + 0.5);
                ctx.restore();
            }
        }
        ctx.globalAlpha = 1;
    }
}

customElements.define('mk-timeline', MkTimeline);
