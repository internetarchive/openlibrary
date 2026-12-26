afterEach(() => {
    // Test files in a worker share this document.
    document.documentElement.classList.remove('client-js');
});

test('loading the script marks the page as having JS', async () => {
    document.documentElement.classList.remove('client-js');

    await import('../../../openlibrary/plugins/openlibrary/js/client_js.js');

    expect(document.documentElement.classList.contains('client-js')).toBe(true);
});

test('a deferred stylesheet applies to all media once it loads', async () => {
    await import('../../../openlibrary/plugins/openlibrary/js/client_js.js');
    const link = document.createElement('link');
    link.setAttribute('media', 'print');
    link.setAttribute('data-ol-deferred-css', '');
    const other = document.createElement('link');
    other.setAttribute('media', 'print');
    document.head.append(link, other);

    link.dispatchEvent(new Event('load'));
    other.dispatchEvent(new Event('load'));

    expect(link.media).toBe('all');
    expect(other.media).toBe('print');
    link.remove();
    other.remove();
});
