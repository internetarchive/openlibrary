import { initSolrEditionsToggle } from '../../../openlibrary/plugins/openlibrary/js/solr-editions-toggle';

describe('initSolrEditionsToggle', () => {
    afterEach(() => {
        document.body.innerHTML = '';
        document.cookie = 'SOLR_EDITIONS=; expires=Thu, 01 Jan 1970 00:00:00 GMT';
    });

    const render = () => {
        document.body.innerHTML = '<label><input type="checkbox" data-solr-editions-toggle></label>';
        return document.querySelector('[data-solr-editions-toggle]');
    };

    test('remembers the choice in the SOLR_EDITIONS cookie and reloads', () => {
        const checkbox = render();
        const reload = vi.fn();
        initSolrEditionsToggle(checkbox, reload);

        checkbox.checked = true;
        checkbox.dispatchEvent(new Event('change'));

        expect(document.cookie).toContain('SOLR_EDITIONS=true');
        expect(reload).toHaveBeenCalledTimes(1);
    });

    test('records turning it off', () => {
        const checkbox = render();
        initSolrEditionsToggle(checkbox, vi.fn());

        checkbox.checked = false;
        checkbox.dispatchEvent(new Event('change'));

        expect(document.cookie).toContain('SOLR_EDITIONS=false');
    });
});
