/**
 * The loading skeleton for a "Browse the stacks" shelf, in the shape of home/genre_shelf.html.jinja.
 * Shared by browse-stacks-boot.js, which draws the first one before paint, and browse-stacks.js.
 */

/**
 * @param {DocumentFragment|undefined} template - the `.browse-stacks__loading` template's content
 * @param {HTMLElement} tile - the tile whose shelf is loading; its data-shelf holds the names to show
 * @returns {DocumentFragment}
 */
export function shelfSkeleton(template, tile) {
    const fragment = template ? template.cloneNode(true) : document.createDocumentFragment();
    const [genreRow, subgenreRow] = fragment.querySelectorAll('.carousel-skeleton');
    if (!genreRow) return fragment;
    const data = JSON.parse(tile.dataset.shelf);
    const entitle = (row, name) => {
        row.querySelector('.carousel-skeleton__title').textContent = name;
    };
    fragment.querySelector('.genre-shelf').dataset.genre = tile.dataset.genre;
    fragment.querySelector('.genre-shelf__title').textContent = data.name;
    const jump = fragment.querySelector('.genre-shelf__jump');
    if (data.subgenres.length) {
        jump.append(...data.subgenres.map(name => Object.assign(document.createElement('span'), { textContent: name })));
    } else {
        jump.remove();
    }
    entitle(genreRow, data.title);
    data.subgenres.forEach(name => {
        const row = subgenreRow.cloneNode(true);
        entitle(row, name);
        subgenreRow.before(row);
    });
    subgenreRow.remove();
    return fragment;
}
