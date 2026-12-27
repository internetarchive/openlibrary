import { initDownloadOptions } from '../../../openlibrary/plugins/openlibrary/js/download-options';

// The parts of ia_download_options.html the module reads.
function mount() {
    document.body.innerHTML = `
        <div data-ol-download-options="foo">
            <ul>
                <li data-format="pdf"><a href="https://archive.org/download/foo/foo.pdf">PDF</a></li>
                <li data-format="txt"><a href="https://archive.org/download/foo/foo_djvu.txt">Plain text</a></li>
                <li data-format="epub" hidden><a>ePub</a></li>
            </ul>
        </div>`;
    return document.querySelector('[data-ol-download-options]');
}

const item = format => document.querySelector(`li[data-format="${format}"]`);
const respond = (body, ok = true) => {
    global.fetch = vi.fn(() => Promise.resolve({ ok, json: () => Promise.resolve(body) }));
};

describe('initDownloadOptions', () => {
    it('shows the formats the item has and hides the rest', async () => {
        respond({
            restricted: false,
            formats: { pdf: 'https://archive.org/download/foo/other.pdf', txt: null, epub: 'https://archive.org/download/foo/foo.epub' }
        });
        await initDownloadOptions(mount());
        expect(fetch).toHaveBeenCalledWith('/download_options/ia/foo.json');
        expect(item('pdf').querySelector('a').href).toBe('https://archive.org/download/foo/other.pdf');
        expect(item('txt').hidden).toBe(true);
        expect(item('epub').hidden).toBe(false);
    });

    it('removes the section for a restricted item', async () => {
        respond({ restricted: true, formats: {} });
        await initDownloadOptions(mount());
        expect(document.querySelector('[data-ol-download-options]')).toBeNull();
    });

    it('keeps the guessed links when the lookup fails', async () => {
        respond({}, false);
        await initDownloadOptions(mount());
        expect(item('pdf').hidden).toBe(false);
        expect(item('txt').hidden).toBe(false);
    });
});
