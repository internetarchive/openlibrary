import { buildFailuresCsv, initGoodreadsImport, toCsvField } from '../../../openlibrary/plugins/openlibrary/js/goodreads_import.js';

const lookup = () => new Response(JSON.stringify({ key: '/books/OL1M', works: [{ key: '/works/OL2W' }] }));
const ok = () => new Response('{}');

function mount(rows, { withoutIsbn = true } = {}) {
    document.body.innerHTML = `
        <div id="myProgress" class="hidden"><div id="myBar"></div></div>
        <button class="cancel-button hidden" type="button">Cancel</button>
        <input class="import-submit" type="submit">
        <div class="import-summary" role="status">
            <p class="import-summary-text hidden"></p>
            <button class="download-failures hidden" type="button">Download</button>
        </div>
        <table class="import-table">
            <thead><tr><th class="toggle-all"><input type="checkbox"></th><th class="import-status hidden">Status</th></tr></thead>
            <tbody>${rows
                .map(
                    ({ isbn, shelf = 'read', rating = '', date = '' }) => `
                <tr><td><input class="add-book" type="checkbox" checked data-isbn="${isbn}" data-shelf="${shelf}" data-rating="${rating}" data-read-date="${date}"></td></tr>
            `
                )
                .join('')}${withoutIsbn ? '<tr><td class="books-wo-isbn hidden">No ISBN</td></tr>' : ''}</tbody>
        </table>`;
    initGoodreadsImport();
    return document.querySelector('.import-submit');
}

afterEach(() => {
    vi.unstubAllGlobals();
    document.body.replaceChildren();
});

test('counts only checked rows and finishes after the final write settles', async () => {
    const readDate = Promise.withResolvers();
    const request = vi.fn().mockResolvedValueOnce(lookup()).mockResolvedValueOnce(ok()).mockResolvedValueOnce(ok()).mockReturnValueOnce(readDate.promise);
    vi.stubGlobal('fetch', request);
    const submit = mount([{ isbn: '111', rating: '4', date: '2025/03/09' }, { isbn: '222' }]);
    document.querySelector('th.toggle-all input').click();
    expect(submit.disabled).toBe(true);
    document.querySelector('.add-book').click();
    expect(submit.value).toBe('Import 1 Book');
    submit.click();

    await vi.waitFor(() => expect(request).toHaveBeenCalledTimes(4));
    expect(request.mock.calls[0][0]).toBe('/isbn/111.json');
    expect(Object.fromEntries(request.mock.calls[1][1].body)).toEqual({ bookshelf_id: '3', dont_remove: 'true', edition_id: '/books/OL1M' });
    expect(Object.fromEntries(request.mock.calls[2][1].body)).toEqual({ bookshelf_id: '3', edition_id: '/books/OL1M', rating: '4' });
    expect(JSON.parse(request.mock.calls[3][1].body)).toEqual({ edition_key: '/books/OL1M', event_type: 3, year: 2025, month: 3, day: 9 });
    expect(document.querySelector('.success-imported')).toBeNull();
    expect(document.getElementById('myBar').style.width).toBe('');
    readDate.resolve(ok());
    await vi.waitFor(() => expect(document.querySelector('.success-imported').textContent).toBe('Imported'));
    expect(document.getElementById('myBar').style.width).toBe('100%');
    expect(document.querySelector('#myBar a').getAttribute('href')).toBe('/account/books');
});

test('reports partial failures, custom shelves, and missing ISBN without stopping the import', async () => {
    const failed = () => new Response(null, { status: 500 });
    const request = vi
        .fn()
        .mockResolvedValueOnce(lookup())
        .mockResolvedValueOnce(ok())
        .mockResolvedValueOnce(failed())
        .mockResolvedValueOnce(failed())
        .mockResolvedValueOnce(lookup())
        .mockResolvedValueOnce(ok());
    vi.stubGlobal('fetch', request);
    const submit = mount([{ isbn: '111', rating: '5', date: '2025/03/09' }, { isbn: '222', shelf: 'custom' }, { isbn: '' }, { isbn: '444', shelf: 'to-read' }]);
    submit.click();

    await vi.waitFor(() => expect(document.querySelector('#myBar a')).not.toBeNull());
    const rows = [...document.querySelectorAll('tbody tr')];
    expect(rows[0].querySelector('.success-imported').textContent).toBe('Imported');
    expect(rows[0].classList.contains('import-failure')).toBe(false);
    expect(rows[0].querySelector('.warning-imported').textContent).toBe('Warning: Failed to add rating, Failed to set the read date');
    expect(rows[1].textContent).toContain('Custom shelves are not supported');
    expect(rows[1].querySelector('.error-imported').textContent).toBe('Error');
    expect(rows[2].textContent).toContain('No ISBN');
    expect(rows[3].textContent).toContain('Imported');
    expect(rows[4].querySelector('.books-wo-isbn').classList.contains('hidden')).toBe(false);
    expect(request).toHaveBeenCalledTimes(6);
});

test('reports an error when the shelf write fails', async () => {
    const request = vi
        .fn()
        .mockResolvedValueOnce(lookup())
        .mockResolvedValueOnce(new Response(null, { status: 500 }));
    vi.stubGlobal('fetch', request);
    mount([{ isbn: '111', rating: '5', date: '2025/03/09' }]).click();

    await vi.waitFor(() => expect(document.querySelector('#myBar a')).not.toBeNull());
    const row = document.querySelector('tbody tr');
    expect(row.querySelector('.error-imported').textContent).toBe('Error');
    expect(row.textContent).toContain('Failed to add book to reading log');
    expect(row.classList.contains('import-failure')).toBe(true);
    expect(request).toHaveBeenCalledTimes(2);
});

const summaryText = () => document.querySelector('.import-summary-text');
const download = () => document.querySelector('.download-failures');

test('keeps the summary status region on the page and fills it in when the import ends', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(lookup()).mockResolvedValueOnce(ok()));
    const submit = mount([{ isbn: '111' }]);
    // Screen readers only announce changes to a live region that was already on the page
    expect(document.querySelector('.import-summary').getAttribute('role')).toBe('status');
    expect(summaryText().classList.contains('hidden')).toBe(true);
    expect(summaryText().textContent).toBe('');
    submit.click();

    await vi.waitFor(() => expect(summaryText().classList.contains('hidden')).toBe(false));
    expect(summaryText().textContent).toBe('1 imported, 1 could not be imported');
    expect(download().classList.contains('hidden')).toBe(false);
});

test('leaves the download hidden when every book was imported', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(lookup()).mockResolvedValueOnce(ok()));
    mount([{ isbn: '111' }], { withoutIsbn: false }).click();

    await vi.waitFor(() => expect(summaryText().textContent).toBe('1 imported, 0 could not be imported'));
    expect(download().classList.contains('hidden')).toBe(true);
});

test('sums up straight away when no book in the file has an ISBN', () => {
    mount([]);
    expect(summaryText().textContent).toBe('0 imported, 1 could not be imported');
    expect(download().classList.contains('hidden')).toBe(false);
});

test('downloads the failed rows as a CSV with a byte order mark', async () => {
    let blob;
    vi.stubGlobal('URL', {
        createObjectURL: b => {
            blob = b;
            return 'blob:failures';
        },
        revokeObjectURL: vi.fn()
    });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
        expect(this.download).toBe('goodreads-import-failures.csv');
        expect(this.getAttribute('href')).toBe('blob:failures');
    });
    mount([]);
    download().click();

    expect(click).toHaveBeenCalledTimes(1);
    // blob.text() would strip the mark while decoding, so read the raw UTF-8 bytes
    expect([...new Uint8Array(await blob.arrayBuffer()).slice(0, 3)]).toEqual([0xef, 0xbb, 0xbf]);
    click.mockRestore();
});

test('builds the CSV from the table columns and the failure reason', () => {
    document.body.innerHTML = `
        <table class="import-table">
            <thead><tr><th></th><th>ISBN</th><th>Title</th><th>Status</th><th>Reason</th></tr></thead>
            <tbody>
                <tr class="import-failure"><td><input></td><td>111</td><td>A "quoted", title</td><td>Error</td><td>Failed to add rating</td></tr>
                <tr><td><input></td><td>222</td><td>Imported fine</td><td>Imported</td><td></td></tr>
                <tr><td></td><td></td><td>No ISBN here</td><td class="books-wo-isbn">Error</td><td class="books-wo-isbn">No ISBN</td></tr>
            </tbody>
        </table>`;

    expect(buildFailuresCsv(document.querySelector('.import-table'))).toBe(
        ['ISBN,Title,Reason', '111,"A ""quoted"", title",Failed to add rating', ',No ISBN here,No ISBN'].join('\r\n')
    );
});

test('quotes a CSV field only when it needs it', () => {
    expect(toCsvField('plain')).toBe('plain');
    expect(toCsvField('a, b')).toBe('"a, b"');
    expect(toCsvField('say "hi"')).toBe('"say ""hi"""');
    expect(toCsvField('two\nlines')).toBe('"two\nlines"');
});

test('keeps a CSV field from being read as a spreadsheet formula', () => {
    expect(toCsvField('=HYPERLINK("http://example.com")')).toBe('"\'=HYPERLINK(""http://example.com"")"');
    expect(toCsvField('+1')).toBe("'+1");
    expect(toCsvField('-1')).toBe("'-1");
    expect(toCsvField('@SUM(A1)')).toBe("'@SUM(A1)");
    expect(toCsvField('Book = Movie')).toBe('Book = Movie');
});
