/**
 * Unit tests for <ol-snippet-card>: the linked page image, the book bar that
 * appears once the book is known, the actions slot, and the delete control.
 */
import '../../../openlibrary/components/lit/OlSnippetCard.js';

async function mount(props = {}, inner = '') {
    const el = document.createElement('ol-snippet-card');
    Object.assign(el, { src: '/cdn/snippets/42', href: 'https://archive.org/details/x/page/3', ...props });
    el.innerHTML = inner;
    document.body.appendChild(el);
    await el.updateComplete;
    return el;
}

const q = (el, selector) => el.renderRoot.querySelector(selector);

afterEach(() => {
    document.body.innerHTML = '';
});

describe('ol-snippet-card image', () => {
    test('links the page image to where the snippet was shared, in a new tab', async () => {
        const el = await mount();
        const link = q(el, '.image-link');
        expect(link.getAttribute('href')).toBe('https://archive.org/details/x/page/3');
        expect(link.getAttribute('target')).toBe('_blank');
        expect(link.getAttribute('rel')).toBe('noopener noreferrer');
        const img = q(el, '.image');
        expect(img.getAttribute('src')).toBe('/cdn/snippets/42');
        expect(img.getAttribute('loading')).toBe('lazy');
    });

    test('the image is named for its book once that is known, generically until then', async () => {
        const el = await mount();
        expect(q(el, '.image').getAttribute('alt')).toBe('A highlighted snippet from a book');

        el.bookTitle = 'Anna Karenina';
        await el.updateComplete;
        expect(q(el, '.image').getAttribute('alt')).toBe('Anna Karenina');
    });
});

describe('ol-snippet-card bar', () => {
    test('no bar until the book is known', async () => {
        const el = await mount({ bookTitle: 'Anna Karenina' });
        expect(q(el, '.bar')).toBeNull();
    });

    test('names the book, with its cover, both linked to the book', async () => {
        const el = await mount({ bookTitle: 'Anna Karenina', bookHref: '/books/OL1M/Anna_Karenina', coverSrc: '/b/id/1-M.jpg' });
        const title = q(el, '.title');
        expect(title.textContent).toBe('Anna Karenina');
        expect(title.getAttribute('href')).toBe('/books/OL1M/Anna_Karenina');
        const cover = q(el, '.cover');
        expect(cover.getAttribute('href')).toBe('/books/OL1M/Anna_Karenina');
        // The title link goes to the same place, so the cover is skipped by keyboard and AT.
        expect(cover.getAttribute('tabindex')).toBe('-1');
        expect(cover.getAttribute('aria-hidden')).toBe('true');
        expect(cover.querySelector('img').getAttribute('src')).toBe('/b/id/1-M.jpg');
    });

    test('a book without a cover image keeps a blank cover', async () => {
        const el = await mount({ bookTitle: 'Anna Karenina', bookHref: '/books/OL1M' });
        expect(q(el, '.cover').classList.contains('cover--blank')).toBe(true);
        expect(q(el, '.cover img')).toBeNull();
    });

    test('an untitled book still gets a named title link', async () => {
        const el = await mount({ bookHref: '/books/OL1M/untitled' });
        expect(q(el, '.title').textContent).toBe('Untitled');
    });

    test('lists the authors, linking those with a page', async () => {
        const el = await mount({
            bookHref: '/books/OL1M',
            authors: [
                { name: 'Jane Austen', href: '/authors/OL1A/Jane_Austen' },
                { name: 'Anonymous', href: '' }
            ]
        });
        const authors = q(el, '.authors');
        expect(authors.textContent.replace(/\s+/g, ' ').trim()).toBe('Jane Austen, Anonymous');
        expect([...authors.querySelectorAll('a')].map(a => a.getAttribute('href'))).toEqual(['/authors/OL1A/Jane_Austen']);
    });

    test('no authors, no authors line', async () => {
        const el = await mount({ bookHref: '/books/OL1M' });
        expect(q(el, '.authors')).toBeNull();
    });

    test('the bar has an actions slot for the shelf button', async () => {
        const el = await mount({ bookHref: '/books/OL1M' }, '<ol-shelf-button slot="actions"></ol-shelf-button>');
        const slot = q(el, '.bar slot[name="actions"]');
        expect(slot.assignedElements().map(e => e.tagName)).toEqual(['OL-SHELF-BUTTON']);
    });
});

describe('ol-snippet-card delete', () => {
    test('no delete control unless deletable', async () => {
        const el = await mount();
        expect(q(el, '.delete')).toBeNull();
    });

    test('the delete control is named, and fires a composed event without removing the card', async () => {
        const el = await mount({ deletable: true });
        const onDelete = vi.fn();
        document.body.addEventListener('ol-snippet-card-delete', onDelete);

        const button = q(el, '.delete');
        expect(button.getAttribute('aria-label')).toBe('Delete snippet');
        button.click();

        expect(onDelete).toHaveBeenCalledTimes(1);
        expect(onDelete.mock.calls[0][0].target).toBe(el);
        expect(el.isConnected).toBe(true);
        document.body.removeEventListener('ol-snippet-card-delete', onDelete);
    });
});
