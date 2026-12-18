import { afterEach, expect, test, vi } from 'vitest';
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
    vi.restoreAllMocks();
    document.body.replaceChildren();
    document.body.classList.remove('ile-toolbar-open');
    localStorage.removeItem(lengthKey);
    sessionStorage.removeItem('ile-items');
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

function renderLazyTable() {
    document.body.innerHTML = `<main id="test-body-mobile">
        <div id="editions-controls" hidden>
            <label><select><option value="3">3</option><option value="10">10</option></select></label>
            <label>Search: <input type="search"></label>
        </div>
        <table id="editions" class="editions-table--progressively-enhanced"
            data-work-key="/works/OL1W" data-ebooks-only="true" data-total-count="8" data-selected-edition="/books/OL1M" data-lazy="true">
            <thead><tr><th scope="col"><button type="button" disabled>Edition</button></th><th scope="col"><button type="button" disabled>Availability</button></th></tr></thead>
            <tbody>
                ${[1, 2, 3, 4]
                    .map(
                        n => `
                <tr id="edition-${n}">
                    <td class="book" data-sort="0${n}" data-isbns="">
                        <div class="cover"><a href="/books/OL${n}M">Cover</a></div>
                        <div class="title"><a href="/books/OL${n}M">Initial ${n}</a></div>
                        <span class="published">Publisher</span>
                    </td>
                    <td data-sort="0${n}">Learn More</td>
                </tr>`
                    )
                    .join('')}
            </tbody>
        </table>
        <output id="editions-info" hidden></output>
        <div id="editions-pagination" hidden><ol-pagination></ol-pagination></div>
    </main>`;
}

test('lazily fetches pages, search queries, and sorts from Solr while retaining selections', async () => {
    renderLazyTable();

    const fetchMock = vi.spyOn(window, 'fetch').mockImplementation(async url => {
        const parsed = new URL(String(url));
        const q = parsed.searchParams.get('q') ?? '';
        const offset = Number(parsed.searchParams.get('offset') ?? '0');
        const sort = parsed.searchParams.get('sort');
        if (q === 'fail') {
            return new Response('unavailable', { status: 503 });
        }
        if (q === 'spanish') {
            return new Response(
                JSON.stringify({
                    rows: `<tr id="edition-7"><td class="book" data-sort="01"><div class="cover"><a href="/books/OL7M">Cover</a></div><div class="title"><a href="/books/OL7M">Spanish Match</a></div><span class="published">Salamandra</span></td><td data-sort="bbbb">Read</td></tr>`,
                    num_found: 1
                }),
                { status: 200, headers: { 'Content-Type': 'application/json' } }
            );
        }
        const ids = sort === 'old' ? [8, 7, 6] : [offset + 1, offset + 2, offset + 3].filter(n => n <= 8);
        return new Response(
            JSON.stringify({
                rows: ids
                    .map(
                        n =>
                            `<tr id="edition-${n}"><td class="book" data-sort="0${n}"><div class="cover"><a href="/books/OL${n}M">Cover</a></div><div class="title"><a href="/books/OL${n}M">Fetched ${n}</a></div><span class="published">Publisher</span></td><td data-sort="bbbb">Read</td></tr>`
                    )
                    .join(''),
                num_found: 8
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
    });

    initEditionsTable();
    const ile = new IntegratedLibrarianEnvironment();
    ile.selectionManager = new SelectionManager(ile, '/works/OL1W');
    ile.init();

    // Initial render serves SSR rows without firing a fetch request
    expect(fetchMock).not.toHaveBeenCalled();
    expect(visibleIds()).toEqual(['edition-1', 'edition-2', 'edition-3']);
    await expect.element(page.getByText('Showing 1 to 3 of 8 entries')).toBeVisible();

    await page.elementLocator(document.querySelector('#edition-2 .published')).click();
    expect(ile.selectionManager.selectedItems.edition).toEqual(['OL2M']);

    // Page turn fetches offset=3 from WorkEditionsTable partial and keeps SelectionManager wired
    const pager = document.querySelector('ol-pagination');
    await page.elementLocator(pager).getByText('2', { exact: true }).click();
    await expect.poll(() => visibleIds()).toEqual(['edition-4', 'edition-5', 'edition-6']);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const page2Url = new URL(String(fetchMock.mock.calls[0][0]));
    expect(page2Url.pathname).toBe('/partials/WorkEditionsTable.json');
    expect(page2Url.searchParams.get('work_id')).toBe('OL1W');
    expect(page2Url.searchParams.get('offset')).toBe('3');
    expect(page2Url.searchParams.get('limit')).toBe('3');
    expect(page2Url.searchParams.get('ebooks_only')).toBe('true');
    expect(page2Url.searchParams.get('selected_edition')).toBe('OL1M');

    await page.elementLocator(document.querySelector('#edition-5 .published')).click();
    expect(ile.selectionManager.selectedItems.edition).toEqual(['OL2M', 'OL5M']);

    // Column sort queries Solr sort=new then sort=old
    const editionHeader = page.getByRole('columnheader', { name: 'Edition' }).getByRole('button');
    await editionHeader.click();
    await expect.poll(() => fetchMock.mock.calls.length).toBe(2);
    expect(new URL(String(fetchMock.mock.calls[1][0])).searchParams.get('sort')).toBe('new');
    await editionHeader.click();
    await expect.poll(() => visibleIds()).toEqual(['edition-8', 'edition-7', 'edition-6']);
    expect(new URL(String(fetchMock.mock.calls[2][0])).searchParams.get('sort')).toBe('old');

    // Debounced Solr search + filtered summary
    await page.getByRole('searchbox').fill('spanish');
    await expect.poll(() => visibleIds()).toEqual(['edition-7']);
    await expect.element(page.getByText('Showing 1 to 1 of 1 entries (filtered from 8 total entries)')).toBeVisible();
    expect(document.querySelector('#edition-7 .book').draggable).toBe(false);

    // Server failure displays clean error row without crashing
    await page.getByRole('searchbox').fill('fail');
    await expect.element(page.getByText('Failed to load editions. Please try again.')).toBeVisible();
});

test('aborts in-flight fetch when clearing search box so stale response cannot overwrite local rows', async () => {
    renderLazyTable();

    let resolveFetch;
    let capturedSignal;
    const fetchMock = vi.spyOn(window, 'fetch').mockImplementation(
        (_url, init) =>
            new Promise(resolve => {
                resolveFetch = resolve;
                capturedSignal = init?.signal;
            })
    );

    initEditionsTable();
    const search = page.getByRole('searchbox');
    await search.fill('spanish');
    await expect.poll(() => fetchMock.mock.calls.length).toBe(1);
    expect(capturedSignal.aborted).toBe(false);
    await expect.element(page.elementLocator(document.getElementById('editions'))).toHaveAttribute('aria-busy', 'true');

    await search.fill('');
    expect(capturedSignal.aborted).toBe(true);
    expect(visibleIds()).toEqual(['edition-1', 'edition-2', 'edition-3']);
    await expect.element(page.elementLocator(document.getElementById('editions'))).not.toHaveAttribute('aria-busy');

    // Resolve with a stale response (even ignoring AbortSignal) to ensure it never overwrites cleared rows.
    resolveFetch(
        new Response(
            JSON.stringify({
                rows: `<tr id="edition-7"><td class="book" data-sort="01"><div class="cover"><a href="/books/OL7M">Cover</a></div><div class="title"><a href="/books/OL7M">Stale Spanish Match</a></div><span class="published">Salamandra</span></td><td data-sort="bbbb">Read</td></tr>`,
                num_found: 1
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
    );
    await new Promise(resolve => setTimeout(resolve, 20));
    expect(visibleIds()).toEqual(['edition-1', 'edition-2', 'edition-3']);
    await expect.element(page.getByText('Showing 1 to 3 of 8 entries')).toBeVisible();
});
