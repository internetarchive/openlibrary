import { validate, initImportsCallout } from '../../../openlibrary/plugins/openlibrary/js/imports-portal.js';

// Mirrors the compact Book Record (import) spec that build_playground()
// emits in imports_portal.py.
const spec = {
    mode: 'schema',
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

    test('a null for a typed field is caught', () => {
        const patch = valid();
        patch.subtitle = null;
        expect(messages(validate(patch, spec))).toContain('Field subtitle should be string.');
    });
});

const editSpec = {
    mode: 'edit',
    targets: ['work', 'edition', 'author'],
    verbs: ['set', 'add', 'remove', 'unset']
};

const validEdit = () => ({
    work: '/works/OL123W',
    based_on: 2,
    set: { title: 'The Wind in the Willows' }
});

describe('validate (edit IR envelope)', () => {
    test('a well-formed edit envelope has no problems', () => {
        expect(validate(validEdit(), editSpec)).toEqual([]);
    });

    test('a missing target key is reported', () => {
        const patch = validEdit();
        delete patch.work;
        expect(messages(validate(patch, editSpec))).toContain('Name the record to edit with one of: work, edition, author.');
    });

    test('two target keys are rejected', () => {
        const patch = validEdit();
        patch.edition = '/books/OL1M';
        expect(messages(validate(patch, editSpec))).toContain('Name only one record (work, edition were all given).');
    });

    test('based_on may be a digit string', () => {
        const patch = validEdit();
        patch.based_on = '2';
        expect(validate(patch, editSpec)).toEqual([]);
    });

    test('a non-integer based_on is reported', () => {
        const patch = validEdit();
        patch.based_on = 1.5;
        expect(messages(validate(patch, editSpec))).toContain('based_on must be a non-negative integer revision.');
    });

    test('an add-only edit needs no based_on', () => {
        const patch = { work: '/works/OL123W', add: { subjects: ['fiction'] } };
        expect(validate(patch, editSpec)).toEqual([]);
    });

    test('set without based_on is reported', () => {
        const patch = { work: '/works/OL123W', set: { title: 'T' } };
        expect(messages(validate(patch, editSpec))).toContain('based_on is required for set/unset — the revision your edit is based on.');
    });

    test('no verbs is reported', () => {
        const patch = validEdit();
        delete patch.set;
        expect(messages(validate(patch, editSpec))).toContain('Include at least one verb: set, add, remove, unset.');
    });

    test('a verb that is not an object is reported', () => {
        const patch = validEdit();
        patch.add = ['subjects'];
        expect(messages(validate(patch, editSpec))).toContain('add must be an object mapping fields to values.');
    });

    test('an unknown key is reported', () => {
        const patch = validEdit();
        patch.bogus = 1;
        expect(messages(validate(patch, editSpec))).toContain('Unknown key: bogus');
    });
});

describe('validate (json structural mode)', () => {
    test('a parsed object yields only a note, no errors', () => {
        const problems = validate({ anything: true }, { mode: 'json' });
        expect(problems.every(p => p.severity !== 'error')).toBe(true);
        expect(problems).toHaveLength(1);
    });

    test('a non-object is still rejected', () => {
        expect(messages(validate([], { mode: 'json' }))).toEqual(['A Patch must be a JSON object.']);
    });
});

describe('validate (operation envelopes)', () => {
    test('a valid delete passes', () => {
        expect(validate({ op: 'delete', keys: ['/works/OL1W', '/books/OL1M'] }, { mode: 'delete' })).toEqual([]);
    });

    test('a delete with no keys is reported', () => {
        expect(messages(validate({ op: 'delete', keys: [] }, { mode: 'delete' }))).toContain('A delete Patch needs a non-empty "keys" array of record keys.');
    });

    test('a delete key with a bad prefix is reported', () => {
        const msgs = messages(validate({ op: 'delete', keys: ['/tags/OL1T'] }, { mode: 'delete' }));
        expect(msgs.some(m => /a delete key must be a \/works\//.test(m))).toBe(true);
    });

    test('a valid create-raw passes', () => {
        expect(validate({ op: 'create-raw', entity: 'author', record: { name: 'Kenneth Grahame' } }, { mode: 'create-raw' })).toEqual([]);
    });

    test('a create-raw with an unknown entity is reported', () => {
        expect(messages(validate({ op: 'create-raw', entity: 'subject', record: {} }, { mode: 'create-raw' }))).toContain(
            'create-raw.entity must be one of: work, edition, author.'
        );
    });

    test('a valid create-relational passes', () => {
        const patch = { op: 'create-relational', work: { title: 'A Work' }, authors: [{ name: 'Jane Doe' }] };
        expect(validate(patch, { mode: 'create-relational' })).toEqual([]);
    });

    test('a create-relational with a bare work points to create-raw', () => {
        const msgs = messages(validate({ op: 'create-relational', work: { title: 'A Work' } }, { mode: 'create-relational' }));
        expect(msgs.some(m => /create-raw/.test(m))).toBe(true);
    });

    test('a create-relational edition carrying authors or works is reported', () => {
        const authorsOnEdition = validate(
            { op: 'create-relational', work: { title: 'W' }, editions: [{ title: 'W', authors: [{ name: 'X' }] }] },
            { mode: 'create-relational' }
        );
        expect(messages(authorsOnEdition)).toContain('Authorship is on the work, not the edition — omit edition "authors".');
        const worksOnEdition = validate(
            { op: 'create-relational', work: { title: 'W' }, editions: [{ title: 'W', works: [{ key: '/works/OL1W' }] }] },
            { mode: 'create-relational' }
        );
        expect(messages(worksOnEdition)).toContain('Editions link to the new work automatically — omit "works".');
    });

    test('a valid merge passes', () => {
        const patch = { merge: { type: 'author', master: '/authors/OL1A', duplicates: ['/authors/OL2A'] } };
        expect(validate(patch, { mode: 'merge' })).toEqual([]);
    });

    test('a merge with a bad type and empty duplicates is reported', () => {
        const msgs = messages(validate({ merge: { type: 'nope', master: '/authors/OL1A', duplicates: [] } }, { mode: 'merge' }));
        expect(msgs).toContain('merge.type must be one of: author, work, edition, subject.');
        expect(msgs).toContain('merge.duplicates must be a non-empty array of record keys.');
    });

    test('a valid move passes for both directions', () => {
        expect(validate({ move: { editions: ['/books/OL1M'], to_work: '/works/OL2W' } }, { mode: 'move' })).toEqual([]);
        expect(validate({ move: { works: ['/works/OL1W'], to_author: '/authors/OL2A' } }, { mode: 'move' })).toEqual([]);
    });

    test('moving editions without to_work is reported', () => {
        expect(messages(validate({ move: { editions: ['/books/OL1M'] } }, { mode: 'move' }))).toContain('Moving editions needs to_work (a work key).');
    });

    test('a preview contract adds a may-change note on success', () => {
        const problems = validate({ op: 'delete', keys: ['/works/OL1W'] }, { mode: 'delete', preview: true, title: 'Delete a record' });
        expect(problems.every(p => p.severity !== 'error')).toBe(true);
        expect(problems.some(p => p.severity === 'note' && /not yet ratified/.test(p.message))).toBe(true);
    });
});

describe('initImportsCallout', () => {
    function build() {
        const details = document.createElement('details');
        details.className = 'imports-callout';
        details.open = true;
        const summary = document.createElement('summary');
        const link = document.createElement('a');
        link.href = 'https://example.com/pr';
        link.target = '_blank';
        summary.append(link);
        const body = document.createElement('div');
        body.className = 'imports-callout__body';
        details.append(summary, body);
        document.body.append(details);
        initImportsCallout(details);
        return { details, summary, body, link };
    }

    test('a click in the open body collapses the callout', () => {
        const { details, body } = build();
        body.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        expect(details.open).toBe(false);
    });

    test('a body click while already closed does not reopen it', () => {
        const { details, body } = build();
        details.open = false;
        body.dispatchEvent(new MouseEvent('click', { bubbles: true }));
        expect(details.open).toBe(false);
    });

    test('clicking an external link navigates without toggling the callout', () => {
        const { details, link } = build();
        const open = vi.spyOn(window, 'open').mockImplementation(() => null);
        const event = new MouseEvent('click', { bubbles: true, cancelable: true });
        link.dispatchEvent(event);
        expect(event.defaultPrevented).toBe(true); // native toggle suppressed
        expect(open).toHaveBeenCalledWith('https://example.com/pr', '_blank', 'noopener');
        expect(details.open).toBe(true); // unchanged by the link click
        open.mockRestore();
    });

    test('an in-page #section link is left native', () => {
        const { body, link } = build();
        link.setAttribute('href', '#operations');
        body.append(link);
        const open = vi.spyOn(window, 'open').mockImplementation(() => null);
        const event = new MouseEvent('click', { bubbles: true, cancelable: true });
        link.dispatchEvent(event);
        expect(event.defaultPrevented).toBe(false); // browser handles the scroll
        expect(open).not.toHaveBeenCalled();
        open.mockRestore();
    });
});
