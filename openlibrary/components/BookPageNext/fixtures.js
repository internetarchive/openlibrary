/**
 * The three demo books. Catalog facts (editions, covers, ratings, availability)
 * are a snapshot of openlibrary.org; everything tagged "sample" was written by
 * hand, and the Pride and Prejudice figures tagged "text" were computed from the
 * public-domain text.
 */
import dune from './fixtures/dune.json';
import pride from './fixtures/pride.json';
import silent from './fixtures/silent.json';

export const DEMOS = { pride, dune, silent };
export const DEMO_ORDER = ['pride', 'dune', 'silent'];

/** The demo to show on a book page for one of the demo works, if it is one. */
export function demoForWork(workKey) {
    return DEMO_ORDER.find(id => DEMOS[id].workKey === workKey) || null;
}

/** Spanish labels for the demo's language routing, shown when the ribbon is switched to Español. */
export const DEMO_ES = {
    edition: 'Edición en español',
    seeEditions: 'Ver las ediciones en español',
    notified: 'Te avisaremos'
};
