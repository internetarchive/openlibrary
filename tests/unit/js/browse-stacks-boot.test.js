/**
 * The script home/browse_stacks.html.jinja loads before first paint.
 */
import { bootBrowseStacks } from '../../../openlibrary/plugins/openlibrary/js/browse-stacks-boot.js';

const GENRES = ['featured', 'fantasy', 'romance', 'mystery', 'history', 'poetry', 'science', 'art', 'travel', 'cooking'];

/** The markup browse_stacks.html.jinja renders, with one cover per tile. */
function mount() {
    const tiles = GENRES.map((slug, index) => {
        const shelf = JSON.stringify({ name: slug, title: `Trending in ${slug}`, subgenres: index === 1 ? ['Epic', 'Urban'] : [] });
        return `<button class="browse-stacks__tile" data-genre="${slug}" ${index === 0 ? 'data-pinned' : ''}
                    data-shelf='${shelf}'><img loading="lazy"></button>`;
    });
    document.body.innerHTML = `
        <section class="browse-stacks">
            <ol-carousel class="browse-stacks__rail" id="browse-stacks-rail">${tiles.join('')}</ol-carousel>
            <template class="browse-stacks__loading">
                <div class="genre-shelf">
                    <h2 class="genre-shelf__title"></h2>
                    <div class="genre-shelf__jump"></div>
                    <div class="carousel-skeleton"><span class="carousel-skeleton__title"></span></div>
                    <div class="carousel-skeleton"><span class="carousel-skeleton__title"></span></div>
                </div>
            </template>
            <div class="browse-stacks__shelf" hidden></div>
        </section>`;
    return document.querySelector('.browse-stacks');
}

const order = () => Array.from(document.querySelectorAll('.browse-stacks__tile'), tile => tile.dataset.genre);
// Math.random() returning just under 1 leaves a Fisher-Yates shuffle in its original order.
const noShuffle = () => 0.999;

describe('bootBrowseStacks', () => {
    beforeEach(() => {
        globalThis.fetch = vi.fn(() => Promise.resolve(new Response('{}')));
    });

    test('the pinned stack stays first while the rest are shuffled', () => {
        const root = mount();

        bootBrowseStacks(root, '', () => 0);

        expect(order()[0]).toBe('featured');
        expect(order().slice(1)).not.toEqual(GENRES.slice(1));
        expect(order().toSorted()).toEqual(GENRES.toSorted());
    });

    test('the stack in ?stack= moves to just after the pinned one, and is the one opened', () => {
        const root = mount();

        bootBrowseStacks(root, '?stack=mystery', noShuffle);

        expect(order().slice(0, 2)).toEqual(['featured', 'mystery']);
        expect(root.querySelector('.genre-shelf').dataset.genre).toBe('mystery');
    });

    test('only the first page of tiles loads its covers eagerly', () => {
        const root = mount();

        bootBrowseStacks(root, '', noShuffle);

        const loading = Array.from(root.querySelectorAll('.browse-stacks__tile img'), img => img.getAttribute('loading'));
        expect(loading).toEqual([...Array(8).fill('eager'), 'lazy', 'lazy']);
    });

    test('the open shelf is fetched early, in the page language, for browse-stacks.js to pick up', () => {
        const root = mount();

        bootBrowseStacks(root, '?lang=fr', noShuffle);

        expect(fetch).toHaveBeenCalledWith('/partials/HomeGenre.json?genre=featured&lang=fr');
        expect(root.querySelector('.browse-stacks__shelf').prefetch.slug).toBe('featured');
    });

    test("the open shelf's skeleton is drawn, with a row and a jump link per subgenre", () => {
        const root = mount();

        bootBrowseStacks(root, '?stack=fantasy', noShuffle);

        const shelf = root.querySelector('.browse-stacks__shelf');
        expect(shelf.hidden).toBe(false);
        expect(shelf.querySelector('.genre-shelf__title').textContent).toBe('fantasy');
        expect(Array.from(shelf.querySelectorAll('.carousel-skeleton__title'), title => title.textContent)).toEqual(['Trending in fantasy', 'Epic', 'Urban']);
        expect(Array.from(shelf.querySelectorAll('.genre-shelf__jump span'), span => span.textContent)).toEqual(['Epic', 'Urban']);
    });

    test('a shelf with no subgenres has no jump links', () => {
        const root = mount();

        bootBrowseStacks(root, '', noShuffle);

        expect(root.querySelector('.genre-shelf__jump')).toBeNull();
    });
});
