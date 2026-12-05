import { initEditExcerpts, initEditLinks, initRoleValidation } from '../../../openlibrary/plugins/openlibrary/js/edit.js';
import { contributorsSample, excerptsSample, linksSample } from './html-test-data.js';

beforeEach(() => {
    vi.stubGlobal('$', undefined);
    vi.stubGlobal('jQuery', undefined);
});

afterEach(() => {
    vi.unstubAllGlobals();
});

test('validates contributors and keeps row IDs unique after removal', () => {
    document.body.innerHTML = `<form>${contributorsSample}</form>`;
    initRoleValidation();
    const form = document.querySelector('form');
    const role = document.getElementById('select-role');
    const name = document.getElementById('role-name');
    const error = document.getElementById('role-errors');
    const add = document.querySelector('#roles .repeat-add');
    const added = vi.fn();
    const removed = vi.fn();
    form.addEventListener('repeat-add', added);
    form.addEventListener('repeat-remove', removed);

    add.click();
    expect(error.textContent).toBe('Please select a role.');
    expect(document.activeElement).toBe(role);
    role.value = 'Editor';
    add.click();
    expect(error.textContent).toBe('You need to give this Editor a name.');
    expect(document.activeElement).toBe(name);
    expect(added).not.toHaveBeenCalled();

    name.value = ' First Editor ';
    add.click();
    expect(error.hidden).toBe(true);
    expect(added).toHaveBeenCalledTimes(1);
    const row = document.getElementById('roles--4');
    expect(row.querySelector('[data-repeat-text="name"]').textContent).toBe('First Editor');
    expect(new FormData(form).get('edition--contributors--4--role')).toBe('Editor');
    row.querySelector('.repeat-remove').click();
    expect(removed).toHaveBeenCalledTimes(1);

    role.value = 'Editor';
    name.value = 'Next Editor';
    add.click();
    expect(added).toHaveBeenCalledTimes(2);
    const ids = [...form.querySelectorAll('[id]')].map(element => element.id);
    expect(new Set(ids).size).toBe(ids.length);
    const fields = new FormData(form);
    expect(fields.get('edition--contributors--3--name')).toBe('Existing Editor');
    expect(fields.has('edition--contributors--4--name')).toBe(false);
    expect(fields.get('edition--contributors--5--name')).toBe('Next Editor');
});

test('updates the excerpt count and submits the new row with its attribution', () => {
    document.body.innerHTML = `<form>${excerptsSample}</form>`;
    initEditExcerpts();
    const excerpt = document.getElementById('excerpts-excerpt');
    const counter = document.getElementById('excerpts-excerpt-len');
    const title = document.getElementById('excerpts-so-far');
    const add = document.getElementById('repeat-exc');
    const error = document.getElementById('excerpts-errors');
    const form = document.querySelector('form');

    expect(title.hidden).toBe(true);
    add.click();
    expect(error.textContent).toBe('Please provide an excerpt.');
    excerpt.value = 'a'.repeat(2001);
    add.click();
    expect(error.textContent).toBe('That excerpt is too long.');
    excerpt.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true }));
    expect(excerpt.value).toHaveLength(2000);
    expect(counter.textContent).toBe('0');

    excerpt.value = 'A short excerpt';
    document.getElementById('excerpts-pages').value = ' xi ';
    document.getElementById('excerpts-comment').value = ' A note ';
    add.click();

    expect(title.hidden).toBe(false);
    expect(counter.textContent).toBe('2000');
    const row = document.getElementById('excerpts--0');
    expect(row.querySelector('[data-excerpt-page]').textContent).toBe('From page xi.');
    const fields = new FormData(form);
    expect(fields.get('work--excerpts--0--excerpt')).toBe('A short excerpt');
    expect(fields.get('work--excerpts--0--pages')).toBe('xi');
    expect(fields.get('work--excerpts--0--comment')).toBe('A note');
    expect(fields.get('work--excerpts--0--author--key')).toBe('/people/editor');

    row.querySelector('.repeat-remove').click();
    expect(title.hidden).toBe(true);
    expect(new FormData(form).has('work--excerpts--0--excerpt')).toBe(false);
});

test.each(['work', 'author'])('validates and submits links under the %s prefix', prefix => {
    document.body.innerHTML = `<form>${linksSample(prefix)}</form>`;
    initEditLinks();
    const label = document.getElementById('link-label');
    const url = document.getElementById('link-url');
    const error = document.getElementById('link-errors');
    const add = document.querySelector('#links .repeat-add');
    const form = document.querySelector('form');

    add.click();
    expect(error.textContent).toBe('Please provide a label.');
    expect(document.activeElement).toBe(label);
    label.value = ' Review & notes ';
    add.click();
    expect(error.textContent).toBe('Please provide a URL.');
    url.value = 'not-a-url';
    add.click();
    expect(error.textContent).toBe('Please enter a valid URL.');
    expect(document.activeElement).toBe(url);

    url.value = 'https://example.org/reviews?a=1&b=2';
    add.click();
    expect(error.hidden).toBe(true);
    const row = document.getElementById('links--0');
    const link = row.querySelector('a[data-repeat-text="title"]');
    expect(link.textContent).toBe('Review & notes');
    expect(link.getAttribute('href')).toBe('https://example.org/reviews?a=1&b=2');
    const fields = new FormData(form);
    expect(fields.get(`${prefix}--links--0--title`)).toBe('Review & notes');
    expect(fields.get(`${prefix}--links--0--url`)).toBe('https://example.org/reviews?a=1&b=2');

    row.querySelector('.repeat-remove').click();
    expect(new FormData(form).has(`${prefix}--links--0--title`)).toBe(false);
});
