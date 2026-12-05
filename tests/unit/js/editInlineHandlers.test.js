import { initEdit, initEditExcerpts } from '../../../openlibrary/plugins/openlibrary/js/edit.js';

afterEach(() => {
    document.body.replaceChildren();
});

test.each(['no', 'yes'])('syncs both translation blocks when %s is selected on load', async initial => {
    document.body.innerHTML = `
        <form class="olform">
            <div id="translated-from">
                <input type="radio" name="edition--translation" value="no" ${initial === 'no' ? 'checked' : ''}>
                <input type="radio" name="edition--translation" value="yes" ${initial === 'yes' ? 'checked' : ''}>
                <div class="transYes"><input name="edition--translation_of" value="Original title"></div>
                <div class="transYes"><input name="edition--translated_from--0--key" value="/languages/eng"></div>
            </div>
        </form>`;
    await initEdit();

    const form = document.querySelector('form');
    const blocks = [...form.querySelectorAll('.transYes')];
    const expectVisibility = hidden => {
        expect(blocks.map(block => block.hidden)).toEqual([hidden, hidden]);
    };
    expectVisibility(initial === 'no');

    form.querySelector('[value="yes"]').click();
    expectVisibility(false);
    form.querySelector('[value="no"]').click();
    expectVisibility(true);

    const fields = new FormData(form);
    expect(fields.get('edition--translation_of')).toBe('Original title');
    expect(fields.get('edition--translated_from--0--key')).toBe('/languages/eng');
});

test('highlights Add when either excerpt field loses focus', () => {
    document.body.innerHTML = `
        <div id="excerpts">
            <div id="excerpts-form">
                <input id="excerpts-pages">
                <textarea id="excerpts-excerpt"></textarea>
                <input type="button" id="repeat-exc">
            </div>
            <div id="excerpts-display"><div class="repeat-item" id="excerpts-template"></div></div>
        </div>`;
    initEditExcerpts();

    const add = document.getElementById('repeat-exc');
    expect(add.classList.contains('darkgreen')).toBe(false);

    for (const id of ['excerpts-pages', 'excerpts-excerpt']) {
        const field = document.getElementById(id);
        field.focus();
        field.blur();
        expect(add.classList.contains('darkgreen')).toBe(true);
        add.classList.remove('darkgreen');
    }
});
