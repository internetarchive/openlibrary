import { buildFailuresCsv, initGoodreadsImport, toCsvField } from '../../../openlibrary/plugins/openlibrary/js/goodreads_import.js';

const respond = (...results) => new Response(JSON.stringify({ results }));
const success = (row_id, warnings = []) => ({ row_id, status: 'success', warnings });

function mount(rows, { withoutIsbn = true } = {}) {
    const table = `
        <form id="import-form" action="/account/import/process/goodreads">
            <button class="import-submit" type="submit"></button>
            <button class="cancel-button hidden" type="button">Cancel</button>
            <a id="go-to-log-btn" class="hidden" href="/account/books">Go to My Books</a>
            <table class="import-table">
                <thead><tr>
                    <th class="toggle-all"><input type="checkbox"></th><th>ISBN</th><th>Title</th>
                    <th class="import-status hidden">Status</th><th class="status-reason hidden">Reason</th>
                </tr></thead>
                <tbody>${rows
                    .map(
                        ({ isbn, isbn13 = '', shelves = 'read', rating = '', date = '', title = 'A title' }) => `
                    <tr data-rowid="${isbn}" data-isbn="${isbn}" data-isbn13="${isbn13}" data-shelves="${shelves}" data-rating="${rating}" data-date-read="${date}">
                        <td><input class="add-book" type="checkbox" checked></td><td>${isbn}</td><td>${title}</td>
                        <td class="import-status hidden"></td><td class="status-reason hidden"></td>
                    </tr>`
                    )
                    .join('')}</tbody>
            </table>
        </form>`;
    document.body.innerHTML = `
        <div class="import-summary" role="status">
            <p class="import-summary-text hidden"></p>
            <button class="download-failures hidden" type="button">Download</button>
        </div>
        ${rows.length ? table : ''}
        ${
            withoutIsbn
                ? `<table class="import-table import-table--missing-isbns">
                    <thead><tr><th>ISBN</th><th>Title</th><th>Action</th></tr></thead>
                    <tbody><tr><td></td><td>No ISBN here</td><td><a href="/search">Search OL</a></td></tr></tbody>
                </table>`
                : ''
        }`;
    initGoodreadsImport();
    return document.querySelector('.import-submit');
}

const summaryText = () => document.querySelector('.import-summary-text');
const download = () => document.querySelector('.download-failures');
const finished = () => vi.waitFor(() => expect(summaryText().classList.contains('hidden')).toBe(false));
const sentBooks = call => JSON.parse(call[1].body).books;

afterEach(() => {
    vi.unstubAllGlobals();
    document.body.replaceChildren();
});

test('sends only the checked books, in one request, and finishes after it settles', async () => {
    const pending = Promise.withResolvers();
    const request = vi.fn().mockReturnValueOnce(pending.promise);
    vi.stubGlobal('fetch', request);
    const submit = mount([{ isbn: '111', isbn13: '9781', shelves: 'read, my-shelf', rating: '4', date: '2025/03/09' }, { isbn: '222' }]);
    expect(submit.textContent).toBe('Import 2 Books');
    document.querySelector('th.toggle-all input').click();
    expect(submit.disabled).toBe(true);
    document.querySelector('.add-book').click();
    expect(submit.textContent).toBe('Import 1 Book');
    submit.click();

    expect(request).toHaveBeenCalledTimes(1);
    expect(request.mock.calls[0][0]).toContain('/account/import/process/goodreads');
    expect(sentBooks(request.mock.calls[0])).toEqual([
        { row_id: '111', isbn: '111', isbn13: '9781', shelves: ['read', 'my-shelf'], rating: '4', date_read: '2025/03/09' }
    ]);
    expect(submit.disabled).toBe(true);
    expect(document.querySelector('.success-imported')).toBeNull();
    pending.resolve(respond(success('111')));
    await finished();
    expect(document.querySelector('.success-imported').textContent).toBe('Imported');
    expect(document.getElementById('go-to-log-btn').classList.contains('hidden')).toBe(false);
});

test('reports warnings and failures per book, and lets the patron retry only the failed ones', async () => {
    const request = vi
        .fn()
        .mockResolvedValueOnce(
            respond(success('111', ['Failed to add rating', 'Failed to set the read date']), {
                row_id: '222',
                status: 'error',
                reason: 'Book not found in Open Library'
            })
        )
        .mockResolvedValueOnce(respond(success('222')));
    vi.stubGlobal('fetch', request);
    const submit = mount([{ isbn: '111' }, { isbn: '222' }]);
    submit.click();
    await finished();

    const rows = [...document.querySelectorAll('#import-form tbody tr')];
    expect(rows[0].querySelector('.success-imported').textContent).toBe('Imported');
    expect(rows[0].classList.contains('import-failure')).toBe(false);
    expect(rows[0].querySelector('.warning-imported').textContent).toBe('Warning: Failed to add rating, Failed to set the read date');
    expect(rows[1].classList.contains('import-failure')).toBe(true);
    expect(rows[1].querySelector('.error-imported').textContent).toBe('Error');
    expect(rows[1].textContent).toContain('Book not found in Open Library');
    expect(rows[0].querySelector('input').disabled).toBe(true);
    expect(submit.textContent).toBe('Import 1 Book');

    submit.click();
    await vi.waitFor(() => expect(summaryText().textContent).toBe('2 imported, 1 could not be imported'));
    expect(sentBooks(request.mock.calls[1]).map(book => book.row_id)).toEqual(['222']);
    expect(submit.disabled).toBe(true);
});

test('sends books in batches of 20, and a failed batch does not stop the next one', async () => {
    const request = vi
        .fn()
        .mockResolvedValueOnce(new Response(null, { status: 500 }))
        .mockResolvedValueOnce(respond(success('20')));
    vi.stubGlobal('fetch', request);
    mount(Array.from({ length: 21 }, (_, index) => ({ isbn: String(index) }))).click();
    await finished();

    expect(request.mock.calls.map(call => sentBooks(call).length)).toEqual([20, 1]);
    expect(document.querySelectorAll('tr.import-failure')).toHaveLength(20);
    expect(document.querySelector('tr.import-failure').textContent).toContain('Something went wrong. Try again.');
    expect(document.querySelector('[data-rowid="20"]').classList.contains('import-success')).toBe(true);
});

test('keeps the summary status region on the page and fills it in when the import ends', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(respond(success('111'))));
    const submit = mount([{ isbn: '111' }]);
    // Screen readers only announce changes to a live region that was already on the page
    expect(document.querySelector('.import-summary').getAttribute('role')).toBe('status');
    expect(summaryText().classList.contains('hidden')).toBe(true);
    expect(summaryText().textContent).toBe('');
    submit.click();

    await finished();
    expect(summaryText().textContent).toBe('1 imported, 1 could not be imported');
    expect(download().classList.contains('hidden')).toBe(false);
});

test('leaves the download hidden when every book was imported', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(respond(success('111'))));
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

test('builds the CSV from the table columns and the failure reason', async () => {
    vi.stubGlobal(
        'fetch',
        vi.fn().mockResolvedValueOnce(respond({ row_id: '111', status: 'error', reason: 'Book not found in Open Library' }, success('222')))
    );
    mount([
        { isbn: '111', title: 'A "quoted", title' },
        { isbn: '222', title: 'Imported fine' }
    ]).click();
    await finished();

    const missing = document.querySelector('.import-table--missing-isbns');
    expect(buildFailuresCsv(document.querySelector('.import-table'), missing)).toBe(
        ['ISBN,Title,Reason', '111,"A ""quoted"", title",Book not found in Open Library', ',No ISBN here,No ISBN'].join('\r\n')
    );
    expect(buildFailuresCsv(null, missing)).toBe(['ISBN,Title,Reason', ',No ISBN here,No ISBN'].join('\r\n'));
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
