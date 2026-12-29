import { renderExcludedWorks, renderWorksList } from '../../../openlibrary/plugins/openlibrary/js/readinglog_stats.js';

const WORKS = [
    {
        key: '/works/OL1W',
        title: 'Dune',
        subtitle: 'Book <One>',
        first_publish_year: 1965,
        authors: [
            { key: '/authors/OL1A', name: 'Frank Herbert' },
            { key: '/authors/OL2A', name: 'Another Author' }
        ]
    },
    { key: '/works/OL2W', title: 'Undated', first_publish_year: null, authors: [{ key: '/authors/OL1A', name: 'Frank Herbert' }] }
];

const text = el => el.textContent.replace(/\s+/g, ' ').trim();

afterEach(() => {
    document.body.replaceChildren();
    delete window.OL_I18N;
});

test('lists works with their year and linked authors', () => {
    document.body.innerHTML = renderWorksList(WORKS);
    expect([...document.querySelectorAll('li')].map(text)).toEqual([
        'Dune: Book <One> (1965) by Frank Herbert, Another Author',
        'Undated (????) by Frank Herbert'
    ]);
    expect(document.querySelector('span').title).toBe('First published in 1965');
    expect([...document.querySelectorAll('li:first-child a')].map(a => a.getAttribute('href'))).toEqual(['/works/OL1W', '/authors/OL1A', '/authors/OL2A']);
});

test('translates the byline and year', () => {
    window.OL_I18N = { 'by %(name)s': 'por %(name)s', 'First published in %(year)s': 'Publicado por primera vez en %(year)s' };
    document.body.innerHTML = renderWorksList(WORKS);
    expect(text(document.querySelector('li'))).toContain('por Frank Herbert');
    expect(document.querySelector('span').title).toBe('Publicado por primera vez en 1965');
});

test('counts the excluded works, and shows nothing when there are none', () => {
    expect(renderExcludedWorks([], 5)).toBe('');
    document.body.innerHTML = renderExcludedWorks(WORKS, 5);
    expect(text(document.querySelector('summary'))).toBe('2 works excluded due to missing data');
    expect(document.querySelector('meter').getAttribute('value')).toBe('3');
    expect(document.querySelectorAll('.works-list li')).toHaveLength(2);
});
