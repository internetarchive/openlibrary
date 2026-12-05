import { initSolrEditionsToggle } from '../../../openlibrary/plugins/openlibrary/js/solr-editions-toggle';

describe('initSolrEditionsToggle', () => {
    afterEach(() => {
        document.body.innerHTML = '';
        document.cookie = 'SOLR_EDITIONS=; expires=Thu, 01 Jan 1970 00:00:00 GMT';
    });

    const render = () => {
        document.body.innerHTML = '<label data-solr-editions-toggle><input type="checkbox"></label>';
        return document.querySelector('[data-solr-editions-toggle]');
    };

    test('remembers the choice in the SOLR_EDITIONS cookie and reloads', () => {
        const toggle = render();
        const reload = vi.fn();
        initSolrEditionsToggle(toggle, reload);

        const checkbox = toggle.querySelector('input');
        checkbox.checked = true;
        checkbox.dispatchEvent(new Event('change'));

        expect(document.cookie).toContain('SOLR_EDITIONS=true');
        expect(reload).toHaveBeenCalledTimes(1);
    });

    test('records turning it off', () => {
        const toggle = render();
        initSolrEditionsToggle(toggle, vi.fn());

        const checkbox = toggle.querySelector('input');
        checkbox.checked = false;
        checkbox.dispatchEvent(new Event('change'));

        expect(document.cookie).toContain('SOLR_EDITIONS=false');
    });

    test('ignores a toggle without a checkbox', () => {
        document.body.innerHTML = '<label data-solr-editions-toggle></label>';

        expect(() => initSolrEditionsToggle(document.querySelector('[data-solr-editions-toggle]'), vi.fn())).not.toThrow();
    });
});
