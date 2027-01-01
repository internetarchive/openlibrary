import {
    initAuthorMultiInputAutocomplete,
    initLanguageMultiInputAutocomplete,
    initSeedsMultiInputAutocomplete,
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
});

afterEach(() => {
    document.activeElement?.blur?.();
    document.body.replaceChildren();
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

test('submits the language key', async () => {
    const key = 'edition--languages--0--key';
    const form = mount('language', row('languages--0', key));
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

test('submits existing and new author values', async () => {
    const name = 'author_names--0';
    const key = 'authors--0--author--key';
    const form = mount('author', row(name, key), { dict_path: 'authors' });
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

test('moves a row to the entered position and renumbers the fields', () => {
    const rows = ['A', 'B', 'C']
        .map((name, i) =>
            row(`authors--${i}`, `work--authors--${i}--author--key`, name, `/authors/OL${i}A`).replace(
                '</div>',
                '<button type="button" class="mia__move">Move</button></div>'
            )
        )
        .join('');
    const form = mount('author', rows, { dict_path: 'work--authors' });
    vi.stubGlobal('prompt', () => '1');
    initAuthorMultiInputAutocomplete();
    form.querySelectorAll('.mia__move')[2].click();
    expect([...new FormData(form)].filter(([name]) => name.startsWith('authors--'))).toEqual([
        ['authors--0', 'C'],
        ['authors--1', 'A'],
        ['authors--2', 'B']
    ]);
    expect(new FormData(form).get('work--authors--0--author--key')).toBe('/authors/OL2A');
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
    const form = mount(
        'seeds',
        `<button type="button" class="mia__add">Add</button>
        <template class="mia__template">${row('seed_names--0', 'seeds--0--key')}</template>`
    );
    results({ key: '/works/OL4W', name: 'A Work', full_title: 'A Work' });
    initSeedsMultiInputAutocomplete();
    form.querySelector('.mia__add').click();
    const input = form.querySelector('.ac-input__visible');
    await type(input, 'work');
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(false);
    options()[0].click();
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(true);
    expect(form.querySelector('.ac-input__preview .title').textContent).toBe('A Work');
    expect(new FormData(form).get(key)).toBe('/works/OL4W');
    form.querySelector('.mia__remove').click();
    expect(new FormData(form).has(key)).toBe(false);
});

test('numbers each added row after the ones before it', () => {
    const blank = row('languages--0', 'edition--languages--0--key');
    const form = mount(
        'language',
        `${row('languages--0', 'edition--languages--0--key', 'English', '/languages/eng')}
        <a class="mia__add">Add</a>
        <template class="mia__template">${blank}</template>`
    );
    initLanguageMultiInputAutocomplete();
    form.querySelector('.mia__add').click();
    form.querySelector('.mia__add').click();
    expect([...new FormData(form)]).toEqual([
        ['languages--0', 'English'],
        ['edition--languages--0--key', '/languages/eng'],
        ['languages--1', ''],
        ['edition--languages--1--key', ''],
        ['languages--2', ''],
        ['edition--languages--2--key', '']
    ]);
});

test('keeps quoted commas and deduplicates CSV values', async () => {
    const facet = 'place';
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

test('selects a language whose typed value exactly matches a suggestion', async () => {
    const key = 'edition--languages--0--key';
    const form = mount('language', row('languages--0', key));
    results({ name: 'English', key: '/languages/eng' });
    initLanguageMultiInputAutocomplete();
    const input = form.querySelector('.ac-input__visible');
    await type(input, 'English');
    expect(new FormData(form).get(key)).toBe('/languages/eng');
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(true);
});

test('does not select a language when the typed value only partly matches', async () => {
    const key = 'edition--languages--0--key';
    const form = mount('language', row('languages--0', key));
    results({ name: 'English', key: '/languages/eng' });
    initLanguageMultiInputAutocomplete();
    const input = form.querySelector('.ac-input__visible');
    await type(input, 'Engl');
    expect(new FormData(form).get(key)).toBe('');
    expect(form.dispatchEvent(new Event('submit', { cancelable: true }))).toBe(false);
});
