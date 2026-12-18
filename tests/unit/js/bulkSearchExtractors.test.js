import { BulkSearchState } from '../../../openlibrary/components/BulkSearch/utils/classes.js';

const BY_PATTERN = 'Pattern: Title %(by)s Author';

function firstLabel(catalog) {
    window.OL_I18N = catalog;
    return new BulkSearchState().extractors[0].label;
}

afterEach(() => {
    delete window.OL_I18N;
});

describe('"Title by Author" extractor label', () => {
    test('reads "by" in English', () => {
        expect(firstLabel({})).toBe('Pattern: Title by Author');
    });

    // The pattern matches the English word "by", so a translation can't replace it
    test('keeps the English "by" in a translation', () => {
        expect(firstLabel({ [BY_PATTERN]: 'Muster: Titel %(by)s Autor' })).toBe('Muster: Titel by Autor');
    });
});
