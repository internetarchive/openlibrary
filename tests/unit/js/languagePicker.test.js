import { withoutLangParam } from '../../../openlibrary/plugins/openlibrary/js/ol.js';

describe('withoutLangParam', () => {
    it('drops lang and keeps the rest of the URL', () => {
        expect(withoutLangParam('https://openlibrary.org/search?lang=es&q=two+words&language=eng#top')).toBe(
            'https://openlibrary.org/search?q=two+words&language=eng#top'
        );
    });

    it('returns a URL without lang untouched, so the caller reloads it', () => {
        const href = 'https://openlibrary.org/search?q=two%20words&flag&language=eng#top';

        expect(withoutLangParam(href)).toBe(href);
    });
});
