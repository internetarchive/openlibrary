import { initMultiInputAutocomplete } from '../../../openlibrary/plugins/openlibrary/js/autocomplete.js';

function renderRow(index, key) {
    return `<div class="mia__input ac-input">
        <span class="mia__reorder mia__index">≡ #${index + 1}</span>
        <label for="author-v2-${index}">Name</label>
        <input class="ac-input__visible" name="author2--${index}" id="author-v2-${index}">
        <input type="hidden" name="authors--${index}--author--key" class="ac-input__value" value="${key}">
        <button class="mia__move" type="button">Move...</button>
    </div>`;
}

function mount() {
    document.body.innerHTML = `<form><div id="rows">${renderRow(0, 'A')}${renderRow(1, 'B')}${renderRow(2, 'C')}
        <button class="mia__add" type="button">Add</button>
    </div></form>`;
    const form = document.querySelector('form');
    const container = document.getElementById('rows');
    const rows = () => [...container.querySelectorAll('.mia__input')];
    container.setPointerCapture = vi.fn();
    container.hasPointerCapture = () => true;
    container.releasePointerCapture = vi.fn();
    for (const [index, row] of rows().entries()) {
        row.getBoundingClientRect = () => ({ top: 100 + index * 45, height: 40 });
    }
    initMultiInputAutocomplete(container, index => renderRow(index, 'D'), { sortable: true });
    return { container, rows, form, keys: () => [...new FormData(form)].filter(([name]) => name.endsWith('--key')) };
}

function pointer(target, type, y, pointerType = 'touch', pointerId = 1) {
    target.dispatchEvent(new PointerEvent(type, { bubbles: true, clientY: y, pointerType, pointerId, isPrimary: true, cancelable: true }));
}

afterEach(() => {
    vi.unstubAllGlobals();
    document.body.replaceChildren();
});

test('commits touch order on release and renumbers fields, IDs and labels together', () => {
    const { container, rows, keys } = mount();
    const [first] = rows();
    pointer(first.querySelector('.mia__reorder'), 'pointerdown', 115);
    expect(container.setPointerCapture).toHaveBeenCalledWith(1);
    pointer(container, 'pointermove', 230);
    expect(first.classList.contains('mia__dragging')).toBe(true);
    expect(keys().map(([, key]) => key)).toEqual(['A', 'B', 'C']);
    pointer(container, 'pointerup', 230);
    expect(container.releasePointerCapture).toHaveBeenCalledWith(1);
    expect(keys()).toEqual([
        ['authors--0--author--key', 'B'],
        ['authors--1--author--key', 'C'],
        ['authors--2--author--key', 'A']
    ]);
    expect(first.querySelector('.mia__index').textContent).toBe('≡ #3');
    expect(first.classList.contains('mia__dragging')).toBe(false);
    for (const [index, row] of rows().entries()) {
        const input = row.querySelector('.ac-input__visible');
        expect(input.name).toBe(`author2--${index}`);
        expect(input.id).toBe(`author-v2-${index}`);
        expect(row.querySelector('label').control).toBe(input);
    }
});

test.each(['pointercancel', 'lostpointercapture'])('rolls back a drag on %s', type => {
    const { container, rows, keys } = mount();
    const row = rows()[2];
    pointer(row.querySelector('.mia__reorder'), 'pointerdown', 201);
    pointer(container, 'pointermove', 100);
    pointer(container, type, 100);
    expect(keys().map(([, key]) => key)).toEqual(['A', 'B', 'C']);
    expect(container.querySelector('.mia__dragging, .mia__drop-before, .mia__drop-after')).toBeNull();
});

test('mouse reordering works on a newly added row, with dragging limited to the handles', () => {
    const { container, rows, keys } = mount();
    container.querySelector('.mia__add').click();
    const newRow = rows()[3];
    pointer(newRow.querySelector('input'), 'pointerdown', 250, 'mouse');
    expect(container.setPointerCapture).not.toHaveBeenCalled();
    pointer(newRow.querySelector('.mia__reorder'), 'pointerdown', 250, 'mouse');
    pointer(container, 'pointermove', 96, 'mouse');
    pointer(container, 'pointerup', 96, 'mouse');
    expect(keys().map(([, key]) => key)).toEqual(['D', 'A', 'B', 'C']);
});

test('scrolls immediately near the bottom edge while dragging through a long editor', () => {
    const { container, rows } = mount();
    container.getBoundingClientRect = () => ({ top: 100, bottom: innerHeight + 350 });
    let updateDrag;
    vi.stubGlobal('requestAnimationFrame', callback => {
        updateDrag = callback;
        return 1;
    });
    const scrollBy = vi.spyOn(window, 'scrollBy').mockImplementation(() => {});
    try {
        pointer(rows()[0].querySelector('.mia__reorder'), 'pointerdown', 115);
        pointer(container, 'pointermove', innerHeight - 12);
        updateDrag();
        expect(scrollBy).toHaveBeenCalledWith({ top: 14, behavior: 'instant' });
        pointer(container, 'pointercancel', innerHeight - 12);
    } finally {
        scrollBy.mockRestore();
    }
});

test('a click-sized movement leaves the order in place', () => {
    const { container, rows, keys } = mount();
    pointer(rows()[0].querySelector('.mia__reorder'), 'pointerdown', 115);
    pointer(container, 'pointermove', 118);
    pointer(container, 'pointerup', 118);
    expect(keys().map(([, key]) => key)).toEqual(['A', 'B', 'C']);
});

test('Move keeps focus and uses the same form numbering', () => {
    const { rows, keys } = mount();
    vi.stubGlobal('prompt', vi.fn().mockReturnValue('1'));
    const button = rows()[2].querySelector('.mia__move');
    button.focus();
    button.click();
    expect(keys().map(([, key]) => key)).toEqual(['C', 'A', 'B']);
    expect(document.activeElement).toBe(button);
    expect(rows()[0].querySelector('label').htmlFor).toBe('author-v2-0');
});
