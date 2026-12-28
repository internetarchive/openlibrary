import {
    renderAuthorItem,
    renderAuthorPreview,
    renderLanguageItem,
    renderSeriesItem,
    renderSubjectItem,
    renderWorkItem,
    renderWorkPreview
} from '../../../openlibrary/plugins/openlibrary/js/autocomplete-items.js';
import { LazyThingPreview } from '../../../openlibrary/plugins/openlibrary/js/lazy-thing-preview.js';

const WORK = {
    key: '/works/OL1W',
    title: 'Dune',
    full_title: 'Dune: Book One',
    cover_i: 12,
    first_publish_year: 1965,
    author_name: ['Frank Herbert', 'Another Author'],
    edition_count: 3
};
const AUTHOR = { key: '/authors/OL1A', name: 'Frank Herbert', birth_date: '1920', work_count: 2, works: ['Dune'], subjects: ['Deserts', 'Ecology'] };

function render(html) {
    document.body.innerHTML = html;
    return document.body.firstElementChild;
}

const text = html => render(html).textContent.replace(/\s+/g, ' ').trim();

afterEach(() => {
    document.body.replaceChildren();
    delete window.OL_I18N;
    delete window.OL_I18N_PLURALS;
    delete window.OL_I18N_PLURAL_RULE;
});

test('shows a work with its cover, year, authors and edition count', () => {
    expect(text(renderWorkPreview(WORK))).toBe('/works/OL1W Dune: Book One (1965) by Frank Herbert, Another Author • 3 editions');
    const image = document.querySelector('img');
    expect(image.alt).toBe('Cover of: Dune');
    expect(image.src).toBe('https://covers.openlibrary.org/b/id/12-M.jpg');
});

test('leaves out what a work does not have', () => {
    expect(text(renderWorkPreview({ key: '/works/OL2W', title: 'X', full_title: 'X', edition_count: 1 }))).toBe('/works/OL2W X • 1 edition');
    expect(document.querySelector('img')).toBeNull();
});

test('shows an author with dates, books and subjects', () => {
    expect(text(renderAuthorPreview(AUTHOR))).toBe('/authors/OL1A Frank Herbert (1920– ) 2 books including Dune Subjects: Deserts, Ecology');
    // Author search returns top_work and leaves out the subjects.
    expect(text(renderAuthorPreview({ key: 'k', name: 'N', work_count: 1, top_work: 'Only' }))).toBe('k N 1 book titled Only');
    expect(text(renderAuthorPreview({ key: 'k', name: 'N', work_count: 0, works: [], subjects: [] }))).toBe('k N No books associated with N');
});

test('offers to create a new record', () => {
    const item = { key: '__new__', name: 'Ann' };
    expect(text(renderAuthorItem(item))).toBe('Create a new record for Ann');
    expect(document.body.firstElementChild.title).toBe('Add a new author');
    expect(text(renderSeriesItem(item))).toBe('Create a new record for Ann');
    expect(document.body.firstElementChild.title).toBe('Add a new series');
    expect(text(renderWorkItem({ key: '__new__', name: '-- Move to a new work' }))).toBe('-- Move to a new work');
});

test('escapes record values', () => {
    const name = '"><img src=x onerror=alert(1)>';
    const work = { ...WORK, cover_i: 1, title: name, full_title: name, author_name: [name] };
    const author = { ...AUTHOR, name, works: [name], subjects: [name] };
    const records = [renderLanguageItem, renderSubjectItem, renderSeriesItem, renderAuthorItem].map(item => item({ key: name, name }));
    for (const html of [...records, renderAuthorPreview(author), renderAuthorItem({ key: '__new__', name }), renderWorkPreview(work)]) {
        render(html);
        expect(document.querySelector('[onerror]')).toBeNull();
        expect(document.body.children).toHaveLength(1);
    }
});

test('shows the page language, with its own plural forms', () => {
    window.OL_I18N = { 'Select this work': 'Seleccionar "esta" obra', 'by %(name)s': 'por %(name)s', 'Select this language': 'Seleccionar este idioma' };
    window.OL_I18N_PLURALS = { '%(count)s edition': ['%(count)s edición', '%(count)s ediciones'] };
    window.OL_I18N_PLURAL_RULE = n => Number(n !== 1);
    expect(text(renderWorkPreview(WORK))).toContain('por Frank Herbert, Another Author • 3 ediciones');
    expect(document.body.firstElementChild.title).toBe('Seleccionar "esta" obra');
    expect(text(renderWorkPreview({ ...WORK, edition_count: 1 }))).toContain('1 edición');
    expect(render(renderLanguageItem({ name: 'French' })).title).toBe('Seleccionar este idioma');
});

test('fills lazy previews of works, editions and authors', async () => {
    document.body.innerHTML = ['/works/OL1W', '/books/OL1M', '/authors/OL1A']
        .map(key => `<div class="lazy-thing-preview" data-key="${key}">${key}</div>`)
        .join('');
    const edition = { key: '/books/OL1M', title: 'Dune (paperback)' };
    vi.stubGlobal(
        'fetch',
        vi.fn(async url => ({
            json: async () => ({
                docs: url.startsWith('/search/authors.json')
                    ? [{ key: 'OL1A', type: 'author', name: 'Frank Herbert', work_count: 2, top_work: 'Dune' }]
                    : [{ ...WORK, type: 'work', editions: { docs: url.includes('edition_key') ? [edition] : [] } }]
            })
        }))
    );
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const previews = new LazyThingPreview();
    previews.queue = [...document.querySelectorAll('.lazy-thing-preview')].map(el => el.dataset.key);
    await previews.render();
    // The book count is blank unless author search is asked for it.
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining('work_count'));
    vi.unstubAllGlobals();
    const [work, book, author] = document.querySelectorAll('.lazy-thing-preview');
    expect(work.querySelector('.title').textContent).toBe('Dune');
    expect(book.querySelector('.title').textContent).toBe('Dune (paperback)');
    expect(book.querySelector('.edition_count').textContent).toBe('3 editions');
    expect(author.querySelector('.books').textContent).toBe('2 books');
});
