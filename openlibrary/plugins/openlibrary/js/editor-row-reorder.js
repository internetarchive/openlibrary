const DRAG_THRESHOLD = 5;
const SCROLL_EDGE = 56;
const SCROLL_STEP = 14;

/** The longest transition-duration on an element, in ms; 0 when it has none (reduced motion). */
function transitionMs(element) {
    const durations = getComputedStyle(element)
        .transitionDuration.split(',')
        .map(value => parseFloat(value) * (value.trim().endsWith('ms') ? 1 : 1000));
    return Math.max(0, ...durations.filter(Number.isFinite));
}

/** Runs `done` once `element`'s transition ends, straight away when there is none. */
function afterTransition(element, done) {
    const ms = transitionMs(element);
    if (!ms) {
        done();
        return;
    }
    let called = false;
    const finish = () => {
        if (called) return;
        called = true;
        element.removeEventListener('transitionend', onEnd);
        done();
    };
    const onEnd = event => {
        if (event.target === element) finish();
    };
    element.addEventListener('transitionend', onEnd);
    // Backgrounded tabs can drop transitionend.
    setTimeout(finish, ms + 50);
}

/**
 * Lets rows be dragged by their `.mia__reorder` handle. The grabbed row lifts and follows
 * the pointer while the others slide aside to show where it will land.
 * @param {HTMLElement} container
 * @param {() => HTMLElement[]} getRows
 * @param {() => void} updateIndices - called once a row has moved
 */
export function initEditorRowReorder(container, getRows, updateIndices) {
    let drag;
    let frame;
    let settling;

    /** The page-space layout of every row, taken before anything moves. */
    function measure(row) {
        const rows = getRows();
        const boxes = rows.map(other => {
            const { top, height } = other.getBoundingClientRect();
            return { row: other, top: top + window.scrollY, height };
        });
        const origin = rows.indexOf(row);
        const neighbour = boxes[origin + 1] ?? boxes[origin - 1];
        const own = boxes[origin];
        const gap = neighbour ? Math.max(0, neighbour.top > own.top ? neighbour.top - own.top - own.height : own.top - neighbour.top - neighbour.height) : 0;
        return { boxes, origin, own, pitch: own.height + gap, others: boxes.filter(box => box.row !== row) };
    }

    /** Moves the grabbed row under the pointer and the others out of its way. */
    function render() {
        const { own, others, origin, pitch, row } = drag;
        const offset = drag.y + window.scrollY - drag.startPageY;
        row.style.transform = `translateY(${offset}px)`;
        const centre = own.top + own.height / 2 + offset;
        drag.target = others.filter(box => box.top + box.height / 2 < centre).length;
        others.forEach((box, index) => {
            const wasAbove = index < origin;
            let shift = 0;
            if (wasAbove && index >= drag.target) shift = pitch;
            if (!wasAbove && index < drag.target) shift = -pitch;
            box.row.style.transform = shift ? `translateY(${shift}px)` : '';
        });
    }

    function updateDrag() {
        frame = undefined;
        const { top, bottom } = container.getBoundingClientRect();
        let step = 0;
        if (drag.y < SCROLL_EDGE && top < 0) step = -SCROLL_STEP;
        if (drag.y > window.innerHeight - SCROLL_EDGE && bottom > window.innerHeight) step = SCROLL_STEP;
        const previousScroll = window.scrollY;
        if (step) window.scrollBy({ top: step, behavior: 'instant' });
        render();
        if (window.scrollY !== previousScroll) frame = requestAnimationFrame(updateDrag);
    }

    function start() {
        Object.assign(drag, measure(drag.row), { started: true, target: undefined });
        drag.target = drag.origin;
        container.classList.add('mia__sorting');
        drag.row.classList.add('mia__dragging');
    }

    /** Drops the row into its slot, then eases it from where it was let go. */
    function finish(commit) {
        if (!drag) return;
        cancelAnimationFrame(frame);
        frame = undefined;
        const { row, pointerId, started, others, target, origin } = drag;
        drag = undefined;
        if (container.hasPointerCapture(pointerId)) container.releasePointerCapture(pointerId);
        document.removeEventListener('keydown', cancelOnEscape);
        if (!started) return;

        const moves = commit && target !== origin && container.contains(row);
        const before = row.getBoundingClientRect().top;
        container.classList.remove('mia__sorting');
        getRows().forEach(other => {
            other.style.transform = '';
        });
        if (moves) {
            const next = others[target]?.row;
            if (next) next.before(row);
            else others[others.length - 1].row.after(row);
        }
        // Without transitions the rows above sit where they did, so the row can start from
        // where it was dropped and ease into the slot the move left it in.
        const after = row.getBoundingClientRect().top;
        row.style.transform = `translateY(${before - after}px)`;
        row.getBoundingClientRect();
        row.classList.add('mia__settling');
        row.style.transform = '';
        settling = row;
        afterTransition(row, () => {
            row.classList.remove('mia__settling', 'mia__dragging');
            if (settling === row) settling = undefined;
        });
        if (moves) updateIndices();
    }

    function cancelOnEscape(event) {
        if (event.key !== 'Escape') return;
        event.preventDefault();
        finish(false);
    }

    container.addEventListener('pointerdown', event => {
        if (drag || settling || !event.isPrimary || event.button !== 0) return;
        const row = event.target.closest('.mia__reorder')?.closest('.mia__input');
        if (!row) return;
        event.preventDefault();
        const y = event.clientY;
        drag = { row, pointerId: event.pointerId, startY: y, startPageY: y + window.scrollY, y, started: false };
        container.setPointerCapture(event.pointerId);
        document.addEventListener('keydown', cancelOnEscape);
    });

    container.addEventListener('pointermove', event => {
        if (event.pointerId !== drag?.pointerId) return;
        drag.y = event.clientY;
        if (!drag.started) {
            if (Math.abs(drag.y - drag.startY) < DRAG_THRESHOLD) return;
            start();
        }
        if (frame === undefined) frame = requestAnimationFrame(updateDrag);
    });

    container.addEventListener('pointerup', event => {
        if (event.pointerId !== drag?.pointerId) return;
        if (drag.started) {
            drag.y = event.clientY;
            render();
        }
        finish(true);
    });

    function cancel(event) {
        if (event.pointerId === drag?.pointerId) finish(false);
    }

    container.addEventListener('pointercancel', cancel);
    container.addEventListener('lostpointercapture', cancel);
}
