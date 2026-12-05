const DRAG_THRESHOLD = 5;
const SCROLL_EDGE = 56;
const SCROLL_STEP = 14;

export function initEditorRowReorder(container, getRows, updateIndices) {
    let drag;
    let frame;

    function clearMarker() {
        drag.marker?.classList.remove('mia__drop-before', 'mia__drop-after');
    }

    function showDropPosition() {
        const rows = getRows().filter(row => row !== drag.row);
        const next = rows.find(row => {
            const { top, height } = row.getBoundingClientRect();
            return drag.y < top + height / 2;
        });
        const marker = next || rows[rows.length - 1];
        if (marker === drag.marker && next === drag.next) return;
        clearMarker();
        drag.next = next;
        drag.marker = marker;
        marker?.classList.add(next ? 'mia__drop-before' : 'mia__drop-after');
    }

    function updateDrag() {
        frame = undefined;
        const { top, bottom } = container.getBoundingClientRect();
        let step = 0;
        if (drag.y < SCROLL_EDGE && top < 0) step = -SCROLL_STEP;
        if (drag.y > window.innerHeight - SCROLL_EDGE && bottom > window.innerHeight) step = SCROLL_STEP;
        const previousScroll = window.scrollY;
        if (step) window.scrollBy({ top: step, behavior: 'instant' });
        showDropPosition();
        if (window.scrollY !== previousScroll) frame = requestAnimationFrame(updateDrag);
    }

    function finish(commit) {
        if (!drag) return;
        cancelAnimationFrame(frame);
        frame = undefined;
        clearMarker();
        const { row, marker, next, pointerId } = drag;
        drag = undefined;
        row.classList.remove('mia__dragging');
        if (container.hasPointerCapture(pointerId)) container.releasePointerCapture(pointerId);
        document.removeEventListener('keydown', cancelOnEscape);
        if (!commit || !marker || !container.contains(row) || !container.contains(marker)) return;
        const rows = getRows();
        const offset = next ? 1 : -1;
        if (rows.indexOf(row) + offset === rows.indexOf(marker)) return;
        if (next) marker.before(row);
        else marker.after(row);
        updateIndices();
    }

    function cancelOnEscape(event) {
        if (event.key !== 'Escape') return;
        event.preventDefault();
        finish(false);
    }

    container.addEventListener('pointerdown', event => {
        if (drag || !event.isPrimary || event.button !== 0) return;
        const row = event.target.closest('.mia__reorder')?.closest('.mia__input');
        if (!row || getRows().length < 2) return;
        event.preventDefault();
        const y = event.clientY;
        drag = { row, pointerId: event.pointerId, startY: y, y, started: false };
        container.setPointerCapture(event.pointerId);
        document.addEventListener('keydown', cancelOnEscape);
    });

    container.addEventListener('pointermove', event => {
        if (event.pointerId !== drag?.pointerId) return;
        drag.y = event.clientY;
        if (!drag.started) {
            if (Math.abs(drag.y - drag.startY) < DRAG_THRESHOLD) return;
            drag.started = true;
            drag.row.classList.add('mia__dragging');
        }
        if (frame === undefined) frame = requestAnimationFrame(updateDrag);
    });

    container.addEventListener('pointerup', event => {
        if (event.pointerId !== drag?.pointerId) return;
        if (drag.started) {
            drag.y = event.clientY;
            showDropPosition();
        }
        finish(drag.started);
    });

    function cancel(event) {
        if (event.pointerId === drag?.pointerId) finish(false);
    }

    container.addEventListener('pointercancel', cancel);
    container.addEventListener('lostpointercapture', cancel);
}
