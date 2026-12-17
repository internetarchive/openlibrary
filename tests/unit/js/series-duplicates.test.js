import { describe, expect, test, vi } from 'vitest';

import {
    chosenWorks,
    fillTemplate,
    renderOverlap,
    renderRowHints,
    renderSimilar,
    renderSimilarNote,
    seriesFacts
} from '../../../openlibrary/plugins/openlibrary/js/series-duplicates.js';

/** A series as /series/similar.json returns it. */
function series(overrides = {}) {
    return {
        key: '/series/OL1L',
        name: 'Harry Potter',
        work_count: 7,
        authors: ['J. K. Rowling'],
        works: [{ key: '/works/OL1W', title: 'Philosopher’s Stone', position: '1', cover_id: null }],
        matched_title: null,
        shared: [],
        ...overrides
    };
}

/** The form's book rows, one per work key ('' for a row with no book chosen). */
function rows(keys) {
    const items = document.createElement('ol');
    items.innerHTML = keys
        .map(
            key => `
            <li class="mia__input">
                <input class="ac-input__value" value="${key}">
                <div class="ac-input__preview"><div class="ol-item__text"></div></div>
            </li>`
        )
        .join('');
    return items;
}

describe('fillTemplate', () => {
    test('puts an element where its placeholder is, wherever the translation moves it', () => {
        const link = document.createElement('a');
        link.textContent = 'Dune';
        const holder = document.createElement('p');
        holder.append(fillTemplate('%(series)s enthält %(count)s davon', { series: link, count: 2 }));
        expect(holder.innerHTML).toBe('<a>Dune</a> enthält 2 davon');
    });

    test('inserts text as text, not markup', () => {
        const holder = document.createElement('p');
        holder.append(fillTemplate('In %(series)s', { series: '<b>x</b>' }));
        expect(holder.querySelector('b')).toBeNull();
    });
});

describe('seriesFacts', () => {
    test('counts the books, names the authors and the first book', () => {
        expect(seriesFacts(series())).toBe('7 books · J. K. Rowling · Starts with Philosopher’s Stone');
    });

    test('says which book matched when the series name did not', () => {
        const facts = seriesFacts(series({ work_count: 1, authors: [], matched_title: 'A Game of Thrones' }));
        expect(facts).toBe('1 book · Includes A Game of Thrones');
    });

    test('an empty series says so', () => {
        expect(seriesFacts(series({ work_count: 0, authors: [], works: [] }))).toBe('No books yet');
    });
});

const keep = (overrides = {}) => ({ name: 'Harry Potter', isNew: true, onKeep: () => {}, ...overrides });

describe('renderSimilar', () => {
    test('makes each series one link that opens in a new tab, with its name as text', () => {
        const panel = document.createElement('div');
        renderSimilar(panel, [series(), series({ key: '/series/OL2L', name: '<i>Dune</i>' })], keep());
        const links = [...panel.querySelectorAll('a')];
        expect(links.map(a => [a.getAttribute('href'), a.target])).toEqual([
            ['/series/OL1L', '_blank'],
            ['/series/OL2L', '_blank']
        ]);
        expect(links[1].querySelector('.ol-combobox__label').textContent).toBe('<i>Dune</i>');
        expect(links[0].querySelector('.ol-combobox__meta').textContent).toContain('7 books');
    });

    test('shows the first cover the series has, and keeps the slot without one', () => {
        const panel = document.createElement('div');
        const works = [
            { key: '/works/OL1W', title: 'One', position: '1', cover_id: null },
            { key: '/works/OL2W', title: 'Two', position: '2', cover_id: 42 }
        ];
        renderSimilar(panel, [series({ works }), series({ works: [] })], keep());
        const [withCover, without] = panel.querySelectorAll('.ol-combobox__thumb');
        expect(withCover.getAttribute('src')).toBe('https://covers.openlibrary.org/b/id/42-S.jpg');
        expect(without.tagName).toBe('SPAN');
    });

    test('replaces what it listed before', () => {
        const panel = document.createElement('div');
        renderSimilar(panel, [series(), series()], keep());
        renderSimilar(panel, [series()], keep());
        expect(panel.querySelectorAll('a')).toHaveLength(1);
        expect(panel.querySelectorAll('button')).toHaveLength(1);
    });

    test('ends with a way to keep the typed name, worded for a new series or a renamed one', () => {
        const panel = document.createElement('div');
        const onKeep = vi.fn();
        renderSimilar(panel, [series()], keep({ name: 'Dune', onKeep }));
        const button = panel.querySelector('button');
        expect(button.type).toBe('button');
        expect(button.textContent).toBe('Keep “Dune” as a new series');
        button.click();
        expect(onKeep).toHaveBeenCalledOnce();

        renderSimilar(panel, [series()], keep({ name: 'Dune', isNew: false }));
        expect(panel.querySelector('button').textContent).toBe('Keep the name “Dune”');
    });
});

describe('renderSimilarNote', () => {
    test('counts the series and reopens the panel when pressed', () => {
        const note = document.createElement('p');
        const reopen = vi.fn();
        renderSimilarNote(note, 4, reopen);
        const button = note.querySelector('button');
        expect(button.type).toBe('button');
        expect(button.textContent).toBe('4 existing series have a similar name');
        button.click();
        expect(reopen).toHaveBeenCalledOnce();
    });
});

describe('renderRowHints', () => {
    const matches = [
        series({ shared: [{ key: '/works/OL1W', title: 'One', position: '1' }] }),
        series({ key: '/series/OL2L', name: 'Wizarding World', shared: [{ key: '/works/OL1W', title: 'One', position: '' }] })
    ];

    test('names every series a book is in, with its position when it has one', () => {
        const items = rows(['/works/OL1W', '/works/OL2W', '']);
        renderRowHints(items, matches);
        const hints = [...items.querySelectorAll('.list-edit__in-series')];
        expect(hints.map(hint => hint.hidden)).toEqual([false, true, true]);
        expect([...hints[0].children].map(line => line.textContent)).toEqual(['Already in Harry Potter, position 1', 'Already in Wizarding World']);
        expect(hints[0].querySelector('a').getAttribute('href')).toBe('/series/OL1L');
    });

    test('clears a hint once its book is gone', () => {
        const items = rows(['/works/OL1W']);
        renderRowHints(items, matches);
        renderRowHints(items, []);
        const hint = items.querySelector('.list-edit__in-series');
        expect(hint.hidden).toBe(true);
        expect(hint.textContent).toBe('');
    });
});

describe('renderOverlap', () => {
    const shared = n => Array.from({ length: n }, (_, i) => ({ key: `/works/OL${i}W`, title: '', position: '' }));

    test('warns about a series holding two or more of the books', () => {
        const banner = document.createElement('div');
        banner.hidden = true;
        renderOverlap(banner, [series({ shared: shared(2) }), series({ key: '/series/OL2L', shared: shared(1) })]);
        expect(banner.hidden).toBe(false);
        expect(banner.children).toHaveLength(1);
        expect(banner.textContent).toBe('2 of these books are already in Harry Potter.');
        const link = banner.querySelector('a');
        expect(link.getAttribute('href')).toBe('/series/OL1L');
        expect(link.target).toBe('_blank');
    });

    test('stays hidden for a series holding one', () => {
        const banner = document.createElement('div');
        renderOverlap(banner, [series({ shared: shared(1) })]);
        expect(banner.hidden).toBe(true);
    });
});

describe('chosenWorks', () => {
    test('is the distinct works chosen, without empty rows or other kinds of seed', () => {
        const items = rows(['/works/OL2W', '', '/authors/OL1A', '/works/OL1W', '/works/OL2W']);
        expect(chosenWorks(items)).toEqual(['OL1W', 'OL2W']);
    });
});
