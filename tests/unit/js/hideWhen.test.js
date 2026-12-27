import { initHideWhen } from '../../../openlibrary/plugins/openlibrary/js/hide-when.js';

function render(checkedValue) {
    document.body.innerHTML = `
        <form>
            ${['fiction', 'nonfiction', '']
                .map(value => `<input type="radio" name="work--literary_forms" value="${value}"${value === checkedValue ? ' checked' : ''}>`)
                .join('')}
            <fieldset data-hide-when="work--literary_forms" data-hide-value="nonfiction">
                <input type="hidden" name="work--genres" value="/tags/OL1T">
            </fieldset>
        </form>`;
    const row = document.querySelector('fieldset');
    initHideWhen(row);
    return row;
}

function pick(value) {
    const radio = document.querySelector(`input[value="${value}"]`);
    radio.checked = true;
    radio.dispatchEvent(new Event('change', { bubbles: true }));
}

describe('initHideWhen', () => {
    test('shows the row when another value is checked', () => {
        const row = render('fiction');
        expect(row.hidden).toBe(false);
        expect(row.disabled).toBe(false);
    });

    test('hides and disables the row when the matching value is checked on load', () => {
        const row = render('nonfiction');
        expect(row.hidden).toBe(true);
        expect(row.disabled).toBe(true);
    });

    test('shows the row when nothing is checked', () => {
        expect(render(null).hidden).toBe(false);
    });

    test('follows the radio group as it changes', () => {
        const row = render('fiction');
        pick('nonfiction');
        expect(row.hidden).toBe(true);
        expect(row.disabled).toBe(true);
        pick('');
        expect(row.hidden).toBe(false);
        expect(row.disabled).toBe(false);
    });

    test('a disabled row posts none of its inputs', () => {
        render('nonfiction');
        expect(new FormData(document.querySelector('form')).getAll('work--genres')).toEqual([]);
    });
});
