import { initSeriesPositions, nextPosition, renumberedPositions } from '../../../openlibrary/plugins/openlibrary/js/series-positions.js';

describe('nextPosition', () => {
    test('starts at 1', () => {
        expect(nextPosition([])).toBe('1');
        expect(nextPosition(['', ' '])).toBe('1');
    });

    test('goes one past the highest whole number, whatever else is there', () => {
        expect(nextPosition(['1', '3', '2'])).toBe('4');
        expect(nextPosition(['0.5', '1', '1-7'])).toBe('2');
    });

    test('stays blank when no position is a whole number', () => {
        expect(nextPosition(['1-7', 'A'])).toBe('');
    });
});

describe('renumberedPositions', () => {
    test('renumbers a reordered 1 to n run in the order shown', () => {
        expect(renumberedPositions(['2', '1', '3'])).toEqual(['1', '2', '3']);
    });

    test('leaves any other numbering alone', () => {
        expect(renumberedPositions(['1', '3'])).toBeNull();
        expect(renumberedPositions(['1', '1.5', '2'])).toBeNull();
        expect(renumberedPositions(['1', ''])).toBeNull();
        expect(renumberedPositions(['1', '1'])).toBeNull();
    });
});

describe('initSeriesPositions', () => {
    function render(rows) {
        document.body.innerHTML = `<ol class="list-edit__items">${rows
            .map(
                ([key, position]) => `
                <li class="mia__input">
                    <input class="ac-input__value" value="${key}">
                    <input class="ac-input__visible">
                    <input name="seeds--0--position" value="${position}">
                </li>`
            )
            .join('')}</ol>`;
        const items = document.querySelector('ol');
        initSeriesPositions(items);
        return items;
    }

    const positions = () => [...document.querySelectorAll('input[name$="--position"]')].map(input => input.value);

    function choose(row, key) {
        row.querySelector('.ac-input__value').value = key;
        row.querySelector('.ac-input__visible').dispatchEvent(new CustomEvent('ol-autocomplete-select', { bubbles: true }));
    }

    test('gives a chosen book the next position', () => {
        const items = render([
            ['/works/OL1W', '1'],
            ['', '']
        ]);
        choose(items.children[1], '/works/OL2W');
        expect(positions()).toEqual(['1', '2']);
    });

    test('keeps a position the row already has', () => {
        const items = render([
            ['/works/OL1W', '1'],
            ['/works/OL2W', '7']
        ]);
        choose(items.children[1], '/works/OL3W');
        expect(positions()).toEqual(['1', '7']);
    });

    test('renumbers books numbered 1 to n after a move', () => {
        const items = render([
            ['/works/OL1W', '1'],
            ['/works/OL2W', '2'],
            ['', '']
        ]);
        items.prepend(items.children[1]);
        items.dispatchEvent(new CustomEvent('mia-reorder'));
        expect(positions()).toEqual(['1', '2', '']);
        expect(items.children[0].querySelector('.ac-input__value').value).toBe('/works/OL2W');
    });

    test('leaves hand-written positions alone after a move', () => {
        const items = render([
            ['/works/OL1W', '1'],
            ['/works/OL2W', '1.5']
        ]);
        items.prepend(items.children[1]);
        items.dispatchEvent(new CustomEvent('mia-reorder'));
        expect(positions()).toEqual(['1.5', '1']);
    });
});

describe('initSeriesPositions on a new series', () => {
    function render(rows, options) {
        document.body.innerHTML = `<ol>${rows
            .map(
                ([key, position]) => `
                <li class="mia__input">
                    <input class="ac-input__value" value="${key}">
                    <input name="seeds--0--position" value="${position}">
                </li>`
            )
            .join('')}</ol>`;
        initSeriesPositions(document.querySelector('ol'), options);
    }

    const positions = () => [...document.querySelectorAll('input[name$="--position"]')].map(input => input.value);

    test('numbers the books it opens with', () => {
        render(
            [
                ['/works/OL1W', ''],
                ['/works/OL2W', ''],
                ['', '']
            ],
            { isNew: true }
        );
        expect(positions()).toEqual(['1', '2', '']);
    });

    test('leaves them alone when any already has a position', () => {
        render(
            [
                ['/works/OL1W', '3'],
                ['/works/OL2W', '']
            ],
            { isNew: true }
        );
        expect(positions()).toEqual(['3', '']);
    });

    test('never numbers an existing series', () => {
        render([['/works/OL1W', '']]);
        expect(positions()).toEqual(['']);
    });
});
