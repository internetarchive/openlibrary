// Genres the catalogue spells many ways, for "Similar to this": a work's subjects and genre tags
// naming the same genre collapse into one feature, named by its key here, that matches works under
// any of its spellings. Subjects are matched after normalizeSubject (services/similar.js), which
// ignores case and drops "fiction" and "general" parts ("FICTION / Horror", "Horror--Fiction" and
// "Fiction, horror, general" are all "horror"), so only spellings it can't reduce need listing;
// every spelling listed is also searched by its own subject_key, so list the common ones anyway.
// Genre tags are /tags/OL162T–OL182T; LCC and Dewey classes stop above genre level, so none is listed.

/**
 * @typedef {object} GenreAliases
 * @property {string[]} [queries] - search clauses for the genre, which also identify a feature
 *   with exactly that query, e.g. a genre tag's "genre_key:OL179T"
 * @property {string[]} subjects - spellings of the genre as a subject
 */

/** @type {Record<string, GenreAliases>} */
export const GENRE_ALIASES = {
    'Science fiction': {
        queries: ['genre_key:OL179T'],
        subjects: [
            'Science fiction',
            'Science-fiction',
            'Sci-Fi',
            'Fiction, science fiction, general',
            'FICTION / Science Fiction / General',
            'Fiction - Science Fiction',
            'American science fiction',
            'English science fiction',
            'Science fiction, American'
        ]
    },
    Fantasy: {
        queries: ['genre_key:OL169T'],
        subjects: [
            'Fantasy',
            'Fantasy fiction',
            'Fantastic fiction',
            'Fiction, fantasy, general',
            'FICTION / Fantasy / General',
            'Fantasy - General',
            'Fantasy & Magic',
            'JUVENILE FICTION / Fantasy & Magic',
            'English fantasy fiction',
            'American fantasy fiction'
        ]
    },
    Romance: {
        queries: ['genre_key:OL177T'],
        subjects: ['Romance', 'Romance fiction', 'Love stories', 'Fiction, romance, general', 'FICTION / Romance / General', 'English romance fiction']
    },
    'Mystery & detective': {
        queries: ['genre_key:OL175T'],
        subjects: [
            'Detective and mystery stories',
            'Mystery and detective stories',
            'Detective and mystery fiction',
            'Mystery',
            'Mystery fiction',
            'Detective fiction',
            'Mystery & Detective',
            'Fiction, mystery & detective, general',
            'FICTION / Mystery & Detective / General',
            'English detective and mystery stories',
            'American detective and mystery stories'
        ]
    },
    'Thrillers & suspense': {
        queries: ['genre_key:OL180T'],
        subjects: [
            'Thrillers',
            'Thriller',
            'Thrillers (Fiction)',
            'Suspense',
            'Suspense fiction',
            'Suspense & Thriller',
            'Fiction, thrillers',
            'Fiction, thrillers, general',
            'Fiction, thrillers, suspense',
            'Fiction, suspense',
            'FICTION / Thrillers',
            'FICTION / Thrillers / General',
            'FICTION / Thrillers / Suspense',
            'FICTION / Suspense'
        ]
    },
    Horror: {
        queries: ['genre_key:OL171T'],
        subjects: [
            'Horror',
            'Horror fiction',
            'Horror tales',
            'Horror stories',
            'Fiction, horror',
            'FICTION / Horror',
            'Fiction - Horror',
            'Horror - General',
            'American horror tales',
            'English horror tales'
        ]
    },
    'Historical fiction': {
        queries: ['genre_key:OL170T'],
        subjects: [
            'Historical fiction',
            'Fiction, historical',
            'Fiction, historical, general',
            'FICTION / Historical',
            'FICTION / Historical / General',
            'Historical - General'
        ]
    },
    'Action & adventure': {
        // the Action and Adventure tags
        queries: ['genre_key:OL163T', 'genre_key:OL164T'],
        subjects: [
            'Adventure stories',
            'Adventure fiction',
            'Adventure and adventurers, fiction',
            'Action and adventure fiction',
            'Action & Adventure',
            'Fiction, action & adventure',
            'FICTION / Action & Adventure',
            'JUVENILE FICTION / Action & Adventure / General',
            'English adventure stories'
        ]
    },
    Westerns: {
        queries: ['genre_key:OL182T'],
        subjects: ['Western stories', 'Western', 'Westerns', 'Western fiction', 'Fiction, westerns', 'FICTION / Westerns']
    },
    Humor: {
        // the Humor and Comedy tags
        queries: ['genre_key:OL172T', 'genre_key:OL165T'],
        subjects: [
            'Humorous stories',
            'Humorous fiction',
            'Humor',
            'Humorous',
            'Fiction, humorous',
            'Fiction, humorous, general',
            'FICTION / Humorous / General',
            'English humorous stories'
        ]
    },
    Satire: {
        queries: ['genre_key:OL178T'],
        subjects: ['Satire', 'Fiction, satire', 'FICTION / Satire']
    },
    'Crime fiction': {
        queries: ['genre_key:OL166T'],
        subjects: ['Crime fiction', 'Fiction, crime', 'Crime, fiction', 'FICTION / Crime']
    },
    'Literary fiction': {
        queries: ['genre_key:OL174T'],
        subjects: ['Literary fiction', 'Fiction, literary', 'FICTION / Literary']
    },
    Erotica: {
        queries: ['genre_key:OL168T'],
        subjects: ['Erotica', 'Erotic fiction', 'Erotic stories', 'Fiction, erotica', 'FICTION / Erotica / General']
    }
};
