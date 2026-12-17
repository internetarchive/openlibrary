import { enumeratePositions, initSeriesEnumerate } from '../../../openlibrary/plugins/openlibrary/js/series-enumerate.js';

describe('enumeratePositions', () => {
    test('numbers rows 1..N in order', () => {
        const rows = [
            { hasBook: true, position: '' },
            { hasBook: true, position: '' },
            { hasBook: true, position: '' }
        ];
        expect(enumeratePositions(rows)).toEqual({ positions: ['1', '2', '3'], overwritten: 0 });
    });

    test('skips rows without a book, keeping their value', () => {
        const rows = [
            { hasBook: true, position: '' },
            { hasBook: false, position: '' },
            { hasBook: true, position: '' }
        ];
        expect(enumeratePositions(rows).positions).toEqual(['1', '', '2']);
    });

    test('counts only non-empty positions that change', () => {
        const rows = [
            { hasBook: true, position: '1' },
            { hasBook: true, position: '1-7' },
            { hasBook: true, position: ' ' },
            { hasBook: true, position: '2.5' }
        ];
        expect(enumeratePositions(rows)).toEqual({ positions: ['1', '2', '3', '4'], overwritten: 2 });
    });

    test('handles an empty list', () => {
        expect(enumeratePositions([])).toEqual({ positions: [], overwritten: 0 });
    });
});

describe('initSeriesEnumerate', () => {
    function row(key, position) {
        return `
            <li class="mia__input">
                <input class="ac-input__value" type="hidden" value="${key}">
                <input name="seeds--0--position" value="${position}">
            </li>`;
    }

    function render(rows) {
        document.body.innerHTML = `
            <form id="list-edit">
                <div><button type="button" class="series-enumerate"></button></div>
                <ol class="list-edit__items">${rows.join('')}</ol>
            </form>`;
        const button = document.querySelector('.series-enumerate');
        initSeriesEnumerate(button);
        return button;
    }

    const positions = () => [...document.querySelectorAll('input[name$="--position"]')].map(i => i.value);

    afterEach(() => {
        document.body.innerHTML = '';
        vi.restoreAllMocks();
    });

    test('fills empty positions without asking', () => {
        const confirm = vi.spyOn(window, 'confirm');
        render([row('/works/OL1W', ''), row('', ''), row('/works/OL2W', '')]).click();
        expect(confirm).not.toHaveBeenCalled();
        expect(positions()).toEqual(['1', '', '2']);
    });

    test('asks before replacing existing positions, and replaces them if confirmed', () => {
        const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
        render([row('/works/OL1W', '3'), row('/works/OL2W', '')]).click();
        expect(confirm).toHaveBeenCalledOnce();
        expect(positions()).toEqual(['1', '2']);
    });

    test('leaves positions alone if the replacement is cancelled', () => {
        vi.spyOn(window, 'confirm').mockReturnValue(false);
        render([row('/works/OL1W', '3'), row('/works/OL2W', '')]).click();
        expect(positions()).toEqual(['3', '']);
    });
});
