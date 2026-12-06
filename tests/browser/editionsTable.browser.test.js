import { afterEach, expect, test } from 'vitest';
import { page } from 'vitest/browser';
import '../../openlibrary/components/lit/OlPagination.js';
import { initEditionsTable } from '../../openlibrary/plugins/openlibrary/js/editions-table/index.js';
import { IntegratedLibrarianEnvironment } from '../../openlibrary/plugins/openlibrary/js/ile/index.js';
import SelectionManager from '../../openlibrary/plugins/openlibrary/js/ile/utils/SelectionManager/SelectionManager.js';

const lengthKey = 'editions-table.resultsLength';

function renderTable(count = 8) {
    const titles = ['Armas, gérmenes y acero', 'Guns, Germs, and Steel', 'Métal', 'Paper', 'A Work', 'Another Work', 'Another Book', 'Final Book'];
    document.body.innerHTML = `<main id="test-body-mobile">
        <div id="editions-controls" hidden>
            <label><select><option value="3">3</option><option value="10">10</option><option value="-1">All</option></select></label>
            <label>Search: <input type="search"></label>
        </div>
        <table id="editions" class="editions-table--progressively-enhanced">
            <thead><tr><th scope="col"><button type="button" disabled>Edition</button></th><th scope="col"><button type="button" disabled>Availability</button></th></tr></thead>
            <tbody>${titles
                .slice(0, count)
                .map(
                    (title, index) => `
                <tr id="edition-${index + 1}">
                    <td class="book" data-sort="${index}" data-isbns="${index === 0 ? '1234567890 0-851-23456-7 9780123456789' : ''}">
                        <div class="cover"><a href="/books/OL${index + 1}M">Cover</a></div>
                        <div class="title"><a href="/books/OL${index + 1}M">${title}</a></div>
                        <span class="published">Publisher</span>
                    </td>
                    <td data-sort="${String(count - (index === 1 ? 0 : index)).padStart(2, '0')}">Learn More</td>
                </tr>`
                )
                .join('')}</tbody>
        </table>
        <output id="editions-info" hidden></output>
        <div id="editions-pagination" hidden><ol-pagination></ol-pagination></div>
    </main>`;
}

function visibleIds() {
    return Array.from(document.querySelectorAll('#editions tbody tr[id]'), row => row.id);
}

afterEach(() => {
    document.body.replaceChildren();
    document.body.classList.remove('ile-toolbar-open');
    localStorage.removeItem(lengthKey);
    sessionStorage.removeItem('ile-items');
    delete window.ILE;
});

test('sorts both columns, searches titles and secondary ISBNs, and remembers the display length', async () => {
    renderTable();
    initEditionsTable();
    initEditionsTable();
    const edition = page.getByRole('columnheader', { name: 'Edition' });
    const availability = page.getByRole('columnheader', { name: 'Availability' });
    await expect.element(availability).toHaveAttribute('aria-sort', 'ascending');
    expect(visibleIds()).toEqual(['edition-8', 'edition-7', 'edition-6']);
    await availability.getByRole('button').click();
    await expect.element(availability).toHaveAttribute('aria-sort', 'descending');
    expect(visibleIds()).toEqual(['edition-1', 'edition-2', 'edition-3']);
    await edition.getByRole('button').click();
    await expect.element(edition).toHaveAttribute('aria-sort', 'ascending');
    await expect.element(availability).not.toHaveAttribute('aria-sort');
    await edition.getByRole('button').click();
    expect(visibleIds()).toEqual(['edition-8', 'edition-7', 'edition-6']);

    const search = page.getByRole('searchbox');
    for (const query of ['gérmenes', 'GERMENES', 'ge\u0301rmenes', '0851234567', '0-851-23456-7', '9780123456789']) {
        await search.fill(query);
        expect(visibleIds()).toEqual(['edition-1']);
    }
    await search.fill('guns');
    expect(visibleIds()).toEqual(['edition-2']);
    await search.fill('no results');
    await expect.element(page.getByText('No matching records found')).toBeVisible();
    await search.fill('');

    await page.getByRole('combobox').selectOptions('10');
    expect(visibleIds()).toHaveLength(8);
    expect(localStorage.getItem(lengthKey)).toBe('10');
    renderTable();
    initEditionsTable();
    expect(visibleIds()).toHaveLength(8);
    await expect.element(page.getByRole('combobox')).toHaveValue('10');
    await edition.getByRole('button').click();
    await edition.getByRole('button').click();
    await availability.getByRole('button').click();
    expect(visibleIds().slice(-2)).toEqual(['edition-2', 'edition-1']);
});

test('retains librarian selections across pages and filter changes', async () => {
    renderTable();
    initEditionsTable();
    const ile = new IntegratedLibrarianEnvironment();
    ile.selectionManager = new SelectionManager(ile, '/works/OL1W');
    window.ILE = ile;
    ile.init();

    await page.elementLocator(document.querySelector('#edition-8 .published')).click();
    const pager = document.querySelector('ol-pagination');
    await page.elementLocator(pager).getByText('2', { exact: true }).click();
    await page.elementLocator(document.querySelector('#edition-5 .published')).click();
    expect(ile.selectionManager.selectedItems.edition).toEqual(['OL8M', 'OL5M']);

    await page.getByRole('searchbox').fill('final');
    expect(document.querySelector('#edition-8 .book').draggable).toBe(true);
    await page.getByRole('searchbox').fill('');
    await page.elementLocator(pager).getByText('2', { exact: true }).click();
    expect(document.querySelector('#edition-5 .book').draggable).toBe(true);
});

test('offers sorting alone on a three-edition work', async () => {
    renderTable(3);
    initEditionsTable();
    await expect.element(page.getByRole('searchbox', { includeHidden: true })).not.toBeVisible();
    await expect.element(page.elementLocator(document.getElementById('editions-pagination'))).not.toBeVisible();
    await page.getByRole('button', { name: 'Edition' }).click();
    expect(visibleIds()).toEqual(['edition-1', 'edition-2', 'edition-3']);
});
