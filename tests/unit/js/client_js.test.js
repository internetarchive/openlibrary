afterEach(() => {
    // Test files in a worker share this document.
    document.documentElement.classList.remove('client-js');
});

test('loading the script marks the page as having JS', async () => {
    document.documentElement.classList.remove('client-js');

    await import('../../../openlibrary/plugins/openlibrary/js/client_js.js');

    expect(document.documentElement.classList.contains('client-js')).toBe(true);
});
