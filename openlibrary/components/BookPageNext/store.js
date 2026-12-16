/**
 * The state every section of the page shares: which book is showing, the
 * reader's language, the edition they picked, and the open tab.
 */
import { computed, reactive } from 'vue';

import { trackEvent } from '../../plugins/openlibrary/js/ol.analytics.js';
import { setRating, SHELF, SHELF_EVENT, trackError } from '../lit/utils/books-api.js';
import { accessFor, editionForReader, isReadable, marcLanguage, opensNow, pickBestEdition } from './book.js';
import { DEMOS } from './fixtures.js';
import { fetchActions, fetchLists, fetchReading, loadLiveBook } from './live.js';

export function createStore({ workKey, editionKey, uiLang, demo, catalogLabels = {}, printDisabled = false }) {
    const store = reactive({
        workKey,
        uiLang: uiLang || 'en',
        // Whether the reader qualifies for print-disabled access. Nobody else is told about it.
        printDisabled,
        // Names and links for identifiers, classifications and record sources, from the server's config.
        catalogLabels,
        // Which demo fixture is showing; null shows the page's own book from the live catalog.
        demoId: DEMOS[demo] ? demo : null,
        liveBook: null,
        loading: false,
        failed: false,
        // The ribbon's reader-language switch: 'en' or 'es'.
        lang: (uiLang || 'en').startsWith('es') ? 'es' : 'en',
        tab: 'details',
        // The ribbon's switch for the tags that say where each piece of content comes from. Sample content is always tagged.
        showSources: false,
        // The ribbon's switch for the "Notify me" buttons, which save nothing yet.
        showNotify: false,
        // The ribbon's switch for the tinted card behind the edition on offer.
        tintOffer: true,
        // Per-book choices, keyed by book id so switching demos keeps them apart.
        myEdition: {},
        owned: {},
        // The reader's shelf, rating and finish date, keyed by work key; absent until loaded.
        reading: {},
        notified: {},
        // What the reader can do with each edition, keyed by edition key; absent until loaded.
        actions: {},
        // Reader lists that hold the book, keyed by work key; absent until loaded.
        lists: {},
        library: 0,
        filter: { lang: 'all', trait: 'all', decade: null, selected: null, view: 'timeline' }
    });

    store.book = computed(() => (store.demoId ? DEMOS[store.demoId] : store.liveBook));
    store.editions = computed(() => (store.book?.editions.list || []).map(e => editionForReader(e, printDisabled)));
    store.readerMarc = computed(() => (store.lang === 'es' ? 'spa' : marcLanguage(store.uiLang.startsWith('es') ? 'en' : store.uiLang)));

    /** A readable edition in the reader's language, when the default edition is in another one. */
    store.routedEdition = computed(() => {
        const inLanguage = store.editions.filter(e => e.lang === store.readerMarc && isReadable(e));
        const best = store.editions[store.book?.best];
        if (!inLanguage.length || best?.lang === store.readerMarc) return null;
        return pickBestEdition(inLanguage, store.readerMarc);
    });

    store.pickedEdition = computed(() => store.myEdition[store.book?.id] ?? null);

    /** The edition whose own page this is; null on a work's page. */
    store.openedEdition = computed(() => store.book?.opened ?? null);

    /** The edition the "ways to get this book" panel offers. */
    store.edition = computed(() => {
        if (!store.book) return null;
        const idx = store.pickedEdition ?? store.openedEdition ?? store.routedEdition ?? store.book.best;
        return idx === null ? null : store.editions[idx] || null;
    });

    store.showsOpened = computed(() => !!store.edition && store.edition.idx === store.openedEdition);

    /** One in the reader's language that they can read now, when the edition they opened can't be. */
    store.betterEdition = computed(() => {
        if (!store.showsOpened) return null;
        if (opensNow(accessFor(store.edition, store.actions[store.edition.key], { demo: store.book.demo }))) return null;
        const best = store.editions[store.routedEdition ?? store.book.best];
        return best && best.idx !== store.openedEdition && best.lang === store.readerMarc && isReadable(best) ? best : null;
    });

    /** The work's own cover can be of any edition, in any language, so it only stands in for a missing one. */
    store.cover = computed(() => store.edition?.cover || store.book?.cover || null);

    /** The work can be filed under its title in any language, so the edition's own title comes first, as with the cover. */
    store.title = computed(() => store.edition?.title || store.book?.title || '');

    /** The work's title, when it says something the edition's doesn't; empty otherwise. */
    store.workTitle = computed(() => {
        const title = store.book?.title || '';
        const same = title.localeCompare(store.title, undefined, { sensitivity: 'base', ignorePunctuation: true }) === 0;
        return same ? '' : title;
    });

    store.loadActions = async key => {
        if (store.book.demo || store.actions[key]) return;
        try {
            store.actions[key] = await fetchActions(key);
        } catch {
            // The catalog's availability stands in, and the parts only the server knows are left out.
        }
    };

    store.resetFilter = (changes = {}) => {
        Object.assign(store.filter, { lang: 'all', trait: 'all', decade: null, selected: null }, changes);
    };

    store.showEditions = (changes = null) => {
        if (changes) store.resetFilter(changes);
        store.tab = 'editions';
    };

    store.toggle = (map, id) => {
        store[map][id] = !store[map][id];
    };

    // book-state.js applies these for shelf buttons in the document, but can't see into this shadow root.
    store.loadReading = async key => {
        if (store.reading[key]) return;
        try {
            store.reading[key] = await fetchReading(key);
        } catch {
            // The button stays pending: saving toggles, so acting on an unknown shelf could undo a save.
        }
    };

    store.setReading = ({ key, shelf, rating }) => {
        const checkIn = shelf === null ? { readDate: null, eventId: null } : {};
        store.reading[key] = { ...store.reading[key], shelf, rating, ...checkIn };
    };

    /** @param {number|null} rating - null clears it. Rejects, with the old rating back, when the save fails. */
    store.rate = async rating => {
        const key = store.book.workKey;
        const before = store.reading[key];
        if (!before || before.saving) return;
        // The server moves a rated book to Already Read, unless the reader is reading it or gave up on it.
        const moves = !!rating && (!before.shelf || before.shelf === SHELF.WANT_TO_READ);
        store.reading[key] = { ...before, rating, shelf: moves ? SHELF.ALREADY_READ : before.shelf, saving: true };
        try {
            await setRating(key, rating, { editionKey: store.edition && `/books/${store.edition.key}` });
            store.reading[key].saving = false;
            trackEvent('StarRating', rating ? 'BookRated' : 'RatingCleared');
            if (moves) trackEvent('ReadingLog', SHELF_EVENT[SHELF.ALREADY_READ], 'rating');
        } catch (error) {
            store.reading[key] = before;
            trackError('rating', error);
            throw error;
        }
    };

    store.setCheckIn = ({ key, date, eventId }) => {
        store.reading[key] = { ...store.reading[key], readDate: date, eventId };
    };

    /** Lists may hold the book under its work or under the edition the page is showing. */
    store.seeds = computed(() => [store.book?.workKey, store.edition && `/books/${store.edition.key}`].filter(Boolean));

    store.loadLists = async () => {
        const { workKey: key, demo: isDemo } = store.book;
        if (store.lists[key]) return;
        try {
            store.lists[key] = await fetchLists(store.seeds, { demo: isDemo });
        } catch {
            // The section is left out.
        }
    };

    store.showDemo = async id => {
        store.demoId = id;
        store.resetFilter();
        if (id === null && !store.liveBook && !store.loading) await store.loadLive();
    };

    store.loadLive = async () => {
        store.loading = true;
        store.failed = false;
        try {
            store.liveBook = await loadLiveBook({ workKey, editionKey, uiLang: store.uiLang, partners: catalogLabels.partners, printDisabled });
        } catch {
            store.failed = true;
        } finally {
            store.loading = false;
        }
    };

    return store;
}
