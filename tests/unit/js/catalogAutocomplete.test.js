import {
    initAuthorMultiInputAutocomplete,
    initLanguageMultiInputAutocomplete,
    initSeedsMultiInputAutocomplete,
    initSeriesMultiInputAutocomplete,
    initSubjectsAutocomplete,
    initWorksMultiInputAutocomplete
} from '../../../openlibrary/plugins/openlibrary/js/edit.js';

function row(name, key, value = '', recordKey = '') {
    return `<div class="ac-input mia__input">
        <input class="ac-input__visible" name="${name}" value="${value}">
        <input type="hidden" class="ac-input__value" name="${key}" value="${recordKey}">
        <div class="ac-input__preview"></div>
        <button type="button" class="mia__remove">Remove</button>
    </div>`;
}

function mount(consumer, markup, config = {}, adjacent = '') {
    document.body.innerHTML = `<form>
        <div class="multi-input-autocomplete--${consumer}" data-config='${JSON.stringify(config)}'>${markup}</div>
        ${adjacent}
    </form>`;
    return document.querySelector('form');
}

function results(...records) {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => records });
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
}

async function type(input, value) {
    input.focus();
    input.value = value;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    await vi.advanceTimersByTimeAsync(300);
}

function press(input, key) {
    const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true });
    input.dispatchEvent(event);
    return event;
}

function options() {
    return [...document.querySelectorAll('[role="option"]')];
}

beforeEach(() => {
    vi.useFakeTimers();
    const render = item => `<span class="preview">${item.name}</span>`;
    for (const name of [
        'render_language_autocomplete_item',
        'render_author_autocomplete_item',
        'render_series_autocomplete_item',
        'render_work_autocomplete_item',
        'render_lazy_work_preview',
        'render_subject_autocomplete_item'
    ]) {
        vi.stubGlobal(name, render);
    }
    for (const name of ['render_language_field', 'render_author', 'render_series', 'render_work_field']) {
        vi.stubGlobal(name, () => '');
    }
});

afterEach(() => {
    document.activeElement?.blur?.();
    document.body.replaceChildren();
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

test.each(['languages', 'translated_from'])('submits the language key for %s', async field => {
    const key = `edition--${field}--0--key`;
    const form = mount('language', row(`${field}--0`, key));
    const fetchMock = results({ name: 'French', key: '/languages/fre' });
    initLanguageMultiInputAutocomplete();
    const input = form.querySelector('.ac-input__visible');
    await type(input, 'fre');
    expect(fetchMock.mock.calls[0][0].pathname).toBe('/languages/_autocomplete');
    expect(fetchMock.mock.calls[0][0].searchParams.get('limit')).toBe('6');
    press(input, 'ArrowDown');
    expect(press(input, 'Tab').defaultPrevented).toBe(false);
    expect(new FormData(form).get(key)).toBe('/languages/fre');
});

test('blocks saving a language whose text was edited without picking a suggestion', async () => {
    const form = mount('language', row('languages--0', 'edition--languages--0--key', 'English', '/languages/eng'));
    results();
    initLanguageMultiInputAutocomplete();
    const input = form.querySelector('.ac-input__visible');
    await type(input, 'Englis');
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(false);
    await type(input, 'English');
    expect(new FormData(form).get('edition--languages--0--key')).toBe('/languages/eng');
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(true);
});

test('does not block saving for unpicked text in a hidden translated-from block', async () => {
    const form = mount('language', row('translated_from--0', 'edition--translated_from--0--key'));
    form.querySelector('.multi-input-autocomplete--language').hidden = true;
    results();
    initLanguageMultiInputAutocomplete();
    await type(form.querySelector('.ac-input__visible'), 'Fren');
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(true);
});

test.each([
    ['author_names', 'authors'],
    ['authors', 'work--authors']
])('submits existing and new author values for %s', async (namePath, dictPath) => {
    const name = `${namePath}--0`;
    const key = `${dictPath}--0--author--key`;
    const form = mount('author', row(name, key), { name_path: namePath, dict_path: dictPath });
    results({ key: '/authors/OL1A', name: 'Jane Austen' });
    initAuthorMultiInputAutocomplete();
    const input = form.querySelector('.ac-input__visible');

    await type(input, 'OL1A');
    expect(options()).toHaveLength(1);
    options()[0].click();
    expect(new FormData(form).get(key)).toBe('/authors/OL1A');

    await type(input, 'New Author');
    expect(new FormData(form).get(key)).toBe('');
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(false);
    options().at(-1).click();
    const fields = new FormData(form);
    expect(fields.get(name)).toBe('New Author');
    expect(fields.get(key)).toBe('__new__');
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(true);
});

test('submits a new series and its position', async () => {
    const name = 'series--0';
    const key = 'work--series--0--series--key';
    const position = 'work--series--0--position';
    const form = mount('series', row(name, key).replace('</div>\n        <button', `</div><input name="${position}" value="3">\n        <button`), {
        name_path: 'series',
        dict_path: 'work--series'
    });
    results();
    initSeriesMultiInputAutocomplete();
    const input = form.querySelector('.ac-input__visible');
    await type(input, 'New Series');
    press(input, 'ArrowDown');
    press(input, 'Enter');
    const fields = new FormData(form);
    expect([fields.get(name), fields.get(key), fields.get(position)]).toEqual(['New Series', '__new__', '3']);
});

test('changes the parent work and copy options only when a suggestion is selected', async () => {
    const key = 'edition--works--0--key';
    const form = mount(
        'works',
        row('works--0', key, 'OL1W', '/works/OL1W'),
        { addnew: true },
        '<div class="new-work-options" style="display:none"><input type="checkbox" checked name="new_work_options--copy_authors" value="yes"></div>'
    );
    results({ key: '/works/OL2W', name: 'Another Work' });
    initWorksMultiInputAutocomplete();
    const input = form.querySelector('.ac-input__visible');
    const copy = form.querySelector('.new-work-options');
    await type(input, 'another');
    expect(new FormData(form).get(key)).toBe('/works/OL1W');
    options().at(-1).click();
    expect(new FormData(form).get(key)).toBe('__new__');
    expect(new FormData(form).get('new_work_options--copy_authors')).toBe('yes');
    expect(copy.style.display).toBe('');

    await type(input, 'another');
    options()[0].click();
    expect(copy.style.display).toBe('none');
    expect(new FormData(form).get(key)).toBe('/works/OL2W');
});

test('adds and removes a seed with its selected preview and key', async () => {
    const key = 'seeds--0--key';
    const form = mount('seeds', '<button type="button" class="mia__add">Add</button>');
    vi.stubGlobal('render_seed_field', index => row(`seed_names--${index}`, `seeds--${index}--key`));
    results({ key: '/works/OL4W', name: 'A Work' });
    initSeedsMultiInputAutocomplete();
    form.querySelector('.mia__add').click();
    const input = form.querySelector('.ac-input__visible');
    await type(input, 'work');
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(false);
    options()[0].click();
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(true);
    expect(form.querySelector('.ac-input__preview .preview').textContent).toBe('A Work');
    expect(new FormData(form).get(key)).toBe('/works/OL4W');
    form.querySelector('.mia__remove').click();
    expect(new FormData(form).has(key)).toBe(false);
});

test.each(['subject', 'person', 'place', 'time'])('keeps quoted commas and deduplicates CSV values for %s', async facet => {
    document.body.innerHTML = `<form><div class="csv-autocomplete--subjects" data-config='{"facet":"${facet}"}'>
        <textarea name="work--${facet}"></textarea>
    </div></form>`;
    const fetchMock = results({ name: 'Carroll, Lewis' }, { name: 'Charles, Prince' });
    initSubjectsAutocomplete();
    const input = document.querySelector('textarea');
    await type(input, '"Carroll, Lewis", "Carroll, Lewis", Char');
    const url = fetchMock.mock.calls[0][0];
    expect(url.searchParams.get('type')).toBe(facet);
    expect(url.searchParams.get('q')).toBe('Char');
    expect(options()).toHaveLength(1);
    press(input, 'ArrowDown');
    press(input, 'Enter');
    expect(new FormData(input.form).get(`work--${facet}`)).toBe('"Carroll, Lewis", "Charles, Prince", ');
});
