/**
 * Loaded by home/browse_stacks.html.jinja as a synchronous classic script at the end of the
 * section, so it runs before the rail's first paint. The server sends the tiles in a fixed order
 * and they are shuffled here; the open shelf's skeleton is drawn so nothing shifts when the bundle loads, and
 * its fetch starts early. browse-stacks.js picks that fetch up from `shelf.prefetch`.
 */
import { shelfSkeleton } from './browse-stacks-skeleton.js';

// The rail's first page at its widest, which is above the fold.
const EAGER_TILES = 8;

/**
 * @param {HTMLElement} root - `.browse-stacks` section
 * @param {string} search - the page's query string; ?stack= opens that stack, ?lang= is passed on
 * @param {() => number} random
 */
export function bootBrowseStacks(root, search = location.search, random = Math.random) {
    const rail = root.querySelector('.browse-stacks__rail');
    const tiles = Array.from(rail.querySelectorAll('.browse-stacks__tile'));
    const pinned = tiles.filter(tile => tile.hasAttribute('data-pinned'));
    const rest = tiles.filter(tile => !tile.hasAttribute('data-pinned'));
    for (let i = rest.length - 1; i > 0; i--) {
        const j = Math.floor(random() * (i + 1));
        [rest[i], rest[j]] = [rest[j], rest[i]];
    }
    const params = new URLSearchParams(search);
    const requested = tiles.find(tile => tile.dataset.genre === params.get('stack'));
    if (requested && rest.indexOf(requested) > 0) {
        rest.splice(rest.indexOf(requested), 1);
        rest.unshift(requested);
    }
    const ordered = pinned.concat(rest);
    ordered.forEach((tile, index) => {
        rail.append(tile);
        if (index < EAGER_TILES) {
            tile.querySelectorAll('img').forEach(img => img.setAttribute('loading', 'eager'));
        }
    });

    const template = root.querySelector('.browse-stacks__loading');
    const shelf = root.querySelector('.browse-stacks__shelf');
    if (!ordered.length || !template) return;
    const open = requested || ordered[0];
    const query = new URLSearchParams({ genre: open.dataset.genre });
    const lang = params.get('lang');
    if (lang) query.set('lang', lang);
    shelf.prefetch = { slug: open.dataset.genre, response: fetch(`/partials/HomeGenre.json?${query}`) };
    shelf.prefetch.response.catch(() => {});
    shelf.append(shelfSkeleton(template.content, open));
    shelf.hidden = false;
}

const root = document.currentScript?.closest('.browse-stacks');
if (root) {
    bootBrowseStacks(root);
}
