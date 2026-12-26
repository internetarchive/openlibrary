import { afterEach, expect, test, vi } from 'vitest';

afterEach(() => {
    delete window.OL_I18N;
    vi.resetModules();
});

async function loadFieldLabel(translations) {
    window.OL_I18N = translations;
    vi.resetModules();
    return (await import('../../../openlibrary/components/MergeUI/utils.js')).fieldLabel;
}

test('translates every field of a joined header', async () => {
    const fieldLabel = await loadFieldLabel({ key: 'clave', title: 'título' });
    expect(fieldLabel('key|title')).toBe('clave, título');
});

test('translates the tag fields a work can have', async () => {
    const fieldLabel = await loadFieldLabel({ series: 'serie', 'literary forms': 'formas literarias', genres: 'géneros', subgenres: 'subgéneros' });
    expect(['series', 'literary_forms', 'genres', 'subgenres'].map(fieldLabel)).toEqual(['serie', 'formas literarias', 'géneros', 'subgéneros']);
});

test('shows an unknown field by its own name', async () => {
    const fieldLabel = await loadFieldLabel({});
    expect(fieldLabel('some_new_field')).toBe('some new field');
});
