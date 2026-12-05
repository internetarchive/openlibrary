import { validate } from '../../../openlibrary/plugins/openlibrary/js/imports-portal.js';

// Mirrors the compact Book Record (import) spec that build_playground_spec()
// emits in imports_portal.py.
const spec = {
    required: ['title', 'source_records', 'authors', 'publishers', 'publish_date'],
    additionalProperties: false,
    fields: {
        title: 'string',
        subtitle: 'string',
        source_records: 'array',
        authors: 'array',
        publishers: 'array',
        publish_date: 'string',
        isbn_13: 'array',
        number_of_pages: 'number'
    }
};

const valid = () => ({
    title: 'The Wind in the Willows',
    source_records: ['bookspace:9781234567897'],
    authors: [{ name: 'Kenneth Grahame' }],
    publishers: ['Methuen'],
    publish_date: '1908'
});

const messages = problems => problems.map(p => p.message);

describe('validate', () => {
    test('a complete Patch has no problems', () => {
        expect(validate(valid(), spec)).toEqual([]);
    });

    test('a non-object Patch is rejected', () => {
        expect(messages(validate([], spec))).toEqual(['A Patch must be a JSON object.']);
        expect(messages(validate('x', spec))).toEqual(['A Patch must be a JSON object.']);
        expect(messages(validate(null, spec))).toEqual(['A Patch must be a JSON object.']);
    });

    test('a missing required field is reported', () => {
        const patch = valid();
        delete patch.publishers;
        expect(messages(validate(patch, spec))).toContain('Missing required field: publishers');
    });

    test('an empty array does not satisfy a required field', () => {
        const patch = valid();
        patch.authors = [];
        expect(messages(validate(patch, spec))).toContain('Missing required field: authors');
    });

    test('an empty string does not satisfy a required field', () => {
        const patch = valid();
        patch.title = '';
        expect(messages(validate(patch, spec))).toContain('Missing required field: title');
    });

    test('an unknown field is rejected when additionalProperties is false', () => {
        const patch = valid();
        patch.bogus = 1;
        expect(messages(validate(patch, spec))).toContain('Unknown field: bogus');
    });

    test('an unknown field is allowed when additionalProperties is true', () => {
        const patch = valid();
        patch.bogus = 1;
        expect(validate(patch, { ...spec, additionalProperties: true })).toEqual([]);
    });

    test('a field of the wrong coarse type is reported', () => {
        const patch = valid();
        patch.title = 123;
        patch.number_of_pages = 'lots';
        const msgs = messages(validate(patch, spec));
        expect(msgs).toContain('Field title should be string.');
        expect(msgs).toContain('Field number_of_pages should be number.');
    });

    test('a null value is not type-checked', () => {
        const patch = valid();
        patch.subtitle = null;
        expect(validate(patch, spec)).toEqual([]);
    });
});
