import {
    SURFACES,
    initSearchFilterBar,
    selectionFor,
    stickyFilterParams,
    syncSessionStorageFromUrl
} from '../../../openlibrary/plugins/openlibrary/js/SearchFilterBar';
import { SS_AVAILABILITY_KEY, SS_LANGUAGES_KEY } from '../../../openlibrary/plugins/openlibrary/js/search-modal/constants';

const MULTI = { singleLanguage: false };
const SINGLE = { singleLanguage: true };

describe('selectionFor', () => {
    test('leaves a multi-select surface untouched', () => {
        expect(selectionFor(MULTI, ['fre', 'ger'], 'ger')).toEqual(['fre', 'ger']);
    });

    test('keeps only the language just picked on a single-select surface', () => {
        expect(selectionFor(SINGLE, ['fre', 'ger'], 'ger')).toEqual(['ger']);
    });

    test('deselecting clears the filter rather than reviving the old value', () => {
        expect(selectionFor(SINGLE, [], null)).toEqual([]);
    });

    test('truncates a seeded selection from a hand-edited URL', () => {
        expect(selectionFor(SINGLE, ['fre', 'ger'])).toEqual(['fre']);
    });

    test('a single selection passes through unchanged', () => {
        expect(selectionFor(SINGLE, ['fre'], 'fre')).toEqual(['fre']);
    });
});

describe('sticky filter round-trip', () => {
    const CATALOG = SURFACES['/search'];
    const INSIDE = SURFACES['/search/inside'];

    const store = (availability, languages) => {
        sessionStorage.setItem(SS_AVAILABILITY_KEY, availability);
        sessionStorage.setItem(SS_LANGUAGES_KEY, JSON.stringify(languages));
    };
    const storedAvailability = () => sessionStorage.getItem(SS_AVAILABILITY_KEY);
    const storedLanguages = () => JSON.parse(sessionStorage.getItem(SS_LANGUAGES_KEY));
    const q = search => new URLSearchParams(search);

    beforeEach(() => {
        sessionStorage.clear();
    });

    describe('syncSessionStorageFromUrl', () => {
        test('/search/inside keeps an availability its URL cannot express', () => {
            // readable=true is all /search/inside can write; don't broaden 'open' to it.
            store('open', []);
            syncSessionStorageFromUrl(INSIDE, q('q=dracula&readable=true'));
            expect(storedAvailability()).toBe('open');
        });

        test('/search/inside still records the toggle being turned off', () => {
            store('open', []);
            syncSessionStorageFromUrl(INSIDE, q('q=dracula'));
            expect(storedAvailability()).toBe('all');
        });

        test('/search records a genuine availability change', () => {
            store('open', []);
            syncSessionStorageFromUrl(CATALOG, q('q=dracula&has_fulltext=true'));
            expect(storedAvailability()).toBe('readable');
        });

        test('/search leaves an availability that round-trips alone', () => {
            store('open', []);
            syncSessionStorageFromUrl(CATALOG, q('q=dracula&public_scan=true'));
            expect(storedAvailability()).toBe('open');
        });

        test('/search/inside keeps the language its URL had to drop', () => {
            store('all', ['eng', 'fre']);
            syncSessionStorageFromUrl(INSIDE, q('q=whale&language=eng'));
            expect(storedLanguages()).toEqual(['eng', 'fre']);
        });

        test('/search/inside records a language actually picked there', () => {
            store('all', ['eng', 'fre']);
            syncSessionStorageFromUrl(INSIDE, q('q=whale&language=ger'));
            expect(storedLanguages()).toEqual(['ger']);
        });

        test('/search mirrors the sidebar language facet', () => {
            store('all', ['eng']);
            syncSessionStorageFromUrl(CATALOG, q('q=whale&language=fre'));
            expect(storedLanguages()).toEqual(['fre']);
        });

        test('clearing every filter clears both stored values', () => {
            store('readable', ['eng']);
            syncSessionStorageFromUrl(CATALOG, q('q=whale'));
            expect(storedAvailability()).toBe('all');
            expect(storedLanguages()).toEqual([]);
        });
    });

    describe('stickyFilterParams', () => {
        test('/search/inside applies only the language it can honor', () => {
            store('all', ['eng', 'fre']);
            expect(stickyFilterParams(INSIDE, q('q=whale')).getAll('language')).toEqual(['eng']);
        });

        test('/search applies every stored language', () => {
            store('all', ['eng', 'fre']);
            expect(stickyFilterParams(CATALOG, q('q=whale')).getAll('language')).toEqual(['eng', 'fre']);
        });

        test('/search/inside collapses a finer availability onto readable', () => {
            store('open', []);
            expect(stickyFilterParams(INSIDE, q('q=whale')).get('readable')).toBe('true');
        });

        test('stands aside when the URL already carries a filter', () => {
            store('readable', []);
            expect(stickyFilterParams(CATALOG, q('q=whale&has_fulltext=true'))).toBeNull();
        });

        test('stands aside when nothing non-default is stored', () => {
            store('all', []);
            expect(stickyFilterParams(CATALOG, q('q=whale'))).toBeNull();
        });
    });

    test('a pass through /search/inside leaves the /search filters intact', () => {
        store('open', ['eng', 'fre']);
        // Page-load order: sticky filters rewrite the URL, then it's mirrored back.
        syncSessionStorageFromUrl(INSIDE, stickyFilterParams(INSIDE, q('q=dracula')));
        expect(storedAvailability()).toBe('open');
        expect(storedLanguages()).toEqual(['eng', 'fre']);
    });
});

test('the language list still loads when the query is too short for the server to count', async () => {
    sessionStorage.clear();
    history.replaceState({}, '', '/search?q=Li');
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    vi.stubGlobal(
        'fetch',
        vi.fn(async url =>
            url.startsWith('/search/facets.json') ? { ok: false, status: 422 } : { ok: true, json: async () => [{ marc_code: 'vie', name: 'Vietnamese' }] }
        )
    );
    const bar = document.createElement('div');
    const popover = document.createElement('ol-select-popover');
    popover.show = vi.fn();
    bar.append(popover);
    initSearchFilterBar(bar);

    popover.dispatchEvent(new CustomEvent('ol-select-popover-request-open', { cancelable: true, detail: { focusFirst: false } }));

    await vi.waitFor(() => expect(popover.items).toEqual([{ value: 'vie', label: 'Vietnamese' }]));
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    history.replaceState({}, '', '/');
});
