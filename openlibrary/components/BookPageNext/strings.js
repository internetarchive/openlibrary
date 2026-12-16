/**
 * Every interface string of the book page prototype. The demo books' own content
 * (summaries, chapter notes, sample reviews) lives in the fixtures and is English only.
 */
import { _, fmt, ngettext } from '../../plugins/openlibrary/js/i18n.js';

/** The text either side of one placeholder, for a sentence that wraps a link or a bold figure. */
function around(template, name) {
    const [before, after = ''] = template.split(`%(${name})s`);
    return { before, after };
}

export const TAGS = {
    catalog: _('Catalog'),
    text: _('From the text'),
    sample: _('Sample')
};

export const TRAITS = {
    'Large print': _('Large print'),
    Illustrated: _('Illustrated'),
    Annotated: _('Annotated'),
    Abridged: _('Abridged'),
    Audiobook: _('Audiobook'),
    'Anniversary edition': _('Anniversary edition'),
    'First edition': _('First edition')
};

export const AVAIL = {
    read: _('Read free'),
    borrow: _('Borrow'),
    wait: _('On loan'),
    pd: _('Print-disabled access only'),
    none: _('Catalog record only')
};

export const AVAIL_SHORT = {
    read: _('Read free'),
    borrow: _('Borrow'),
    wait: _('On loan'),
    pd: _('Restricted'),
    none: _('Not scanned')
};

export const ACCESS = {
    public: _('Read free'),
    borrowable: _('Borrow'),
    printdisabled: _('Not yet readable'),
    no_ebook: _('Not scanned')
};

export const S = {
    loading: _('Loading the book…'),
    loadError: _('This book could not be loaded.'),

    prototype: _('Prototype'),
    showing: _('Showing'),
    thisBook: _('This book'),
    readerLanguage: _('Reader language'),
    provenance: _('Show where each piece comes from'),
    backToCurrent: _('Back to the current page'),

    iOwn: _('I own this'),
    youOwn: _('You own this'),
    ownNote: _('On your shelf at home. We will stop suggesting where to buy it.'),
    summarySample: _('Summary generated from the text.'),
    summaryCatalog: _('Description from the catalog record.'),
    tagsSample: _('Tags voted on by readers, seeded from the text.'),
    showMore: _('Show more'),
    showLess: _('Show less'),

    factLevel: _('Reading level'),
    factLexile: _('Lexile'),
    factTime: _('Time to read'),
    factLength: _('Length'),
    factMedian: _('median edition'),
    factEditions: _('Editions'),

    waysToGet: _('Ways to get this book'),
    yourEdition: _('Your chosen edition'),
    languageEdition: _('Edition in your language'),
    bestEdition: _('Best edition for you'),
    whyPicked: _('You picked this edition.'),
    whyLanguage: _('Matched to your browser language.'),
    changeEdition: _('Change edition'),
    readFree: _('Read free'),
    borrow: _('Borrow'),
    readSub: _('Public domain. No account and no waitlist.'),
    borrowSub: _('Free with an Open Library account. One-hour loan, renewable.'),
    cannotPd: _('This book has been scanned, but for now it is open only to readers with print disabilities.'),
    cannotWait: _('Every copy of this edition is on loan right now.'),
    cannotNone: _('This edition is in the catalog but has not been scanned.'),
    noEditions: _('No editions of this book are in the catalog yet.'),
    notify: _('Notify me when readable'),
    notifyOn: _('We will email you'),
    notifyOnNote: _('You are on the list. One email, the day a copy opens up. Select again to cancel.'),
    notifyOffNote: _('One email when a copy can be borrowed or the book enters the public domain.'),
    changeLibrary: _('Change'),
    findInLibrary: _('Find in a library'),
    findInLibraryDetail: _('See nearby copies on WorldCat.'),
    searchAction: _('Search'),
    buy: _('Buy a copy'),
    otherLanguages: _('Other languages'),

    forMe: _('Is it for me?'),
    howItBegins: _('How it begins'),
    lockedNote: _(
        'For books in copyright the page shows the opening sentence only. The rest of the first page appears here for public-domain books, and once you have the book on loan.'
    ),
    firstSentenceNote: _('The highlighted line is the first sentence.'),
    levelHeading: _('Reading level and difficulty'),
    lexileMeasure: _('Lexile measure'),
    fleschKincaid: _('Flesch-Kincaid'),
    scaleEarly: _('Early reader'),
    scaleMiddle: _('Middle grades'),
    scaleAdult: _('Adult'),
    scaleScholarly: _('Scholarly'),
    likeIt: _('Will you like it?'),
    goodFit: _('A good fit if'),
    beReady: _('Be ready for'),
    pulse: _('Reader pulse'),
    pulseSub: _('Readers logging this book each quarter, 2019 to 2026'),

    sections: _('Sections'),
    tabInside: _('Inside the book'),
    tabEditions: _('Editions'),
    tabReception: _('Reception'),
    tabMore: _('More like this'),

    searchInside: _('Search inside'),
    searchInsideSub: _('See where a word or phrase falls across the whole book'),
    searchLabel: _('Search inside this book'),
    searchPlaceholder: _('A word, a name, a phrase'),
    tryLabel: _('Try'),
    searching: _('Searching…'),
    searchFailed: _('The search could not be completed.'),
    searchRestricted: _('This scan belongs to the lending library, so its text can only be searched in the reader.'),
    searchInReader: _('Search this book in the reader'),
    searchPrompt: _('Type a word or phrase to see where it appears.'),
    searchNoScan: _('No edition of this book has searchable text yet.'),
    axisStart: _('Start of the book'),
    axisEnd: _('End of the book'),
    firstFive: _('Showing the first 5. Select a bar to see that part of the book.'),
    onePart: _('Showing one part of the book.'),
    showAll: _('Show all'),
    openInReader: _('Open in the reader'),

    contents: _('Contents'),
    contentsSummaries: _('Contents and chapter summaries'),
    hideSpoilers: _('Hide summaries past my place'),
    hidden: _('Hidden until you get here.'),
    youAreHere: _('You are here'),

    mostOftenWith: _('Most often with'),
    selectTies: _('Select anyone to see their ties.'),

    selectDecade: _('Select a decade, then an edition.'),
    chartNote: _('Bar heights use a square-root scale so early decades stay visible. Darker bars have an edition in the selection below.'),
    readableHere: _('Readable here'),
    handPicked: _('Hand-picked for this prototype from the catalog.'),
    clearFilters: _('Clear filters'),
    view: _('View'),
    timeline: _('Timeline'),
    table: _('Table'),
    noMatches: _('No editions match those filters.'),
    colYear: _('Year'),
    colTitle: _('Title'),
    colPublisher: _('Publisher'),
    colLanguage: _('Language'),
    colFormat: _('Format'),
    colPages: _('Pages'),
    colAccess: _('Access'),
    notRecorded: _('Not recorded'),
    undated: _('Undated'),
    inYourLanguage: _('In your language'),
    scannedYes: _('Scanned, with searchable text'),
    scannedNo: _('Not scanned yet'),
    readableNow: _('Readable now'),
    onLoanNow: _('On loan right now'),
    pdOnly: _('Print-disabled access only'),
    libraryOnly: _('Find it in a library'),
    yes: _('Yes'),
    no: _('No'),
    readThis: _('Read this edition'),
    borrowThis: _('Borrow this edition'),
    editionRecord: _('Open the edition record'),
    makeMine: _('Make this my edition'),
    isMine: _('Shown at the top of the page'),
    mineNote: _('Your edition drives the main button at the top of the page.'),

    honours: _('Awards and bestseller history'),
    honoursNote: _(
        'Written from memory for this prototype. In production these come from Wikidata and bestseller archives, and each would link to its source.'
    ),
    readerRatings: _('Reader ratings'),
    critics: _('What critics said'),
    quotes: _('Most-quoted passages'),

    readsLike: _('Reads like'),
    readsLikeSub: _(
        'Matched on voice, pace and subject, not just shelf category. Covers, ratings and availability are catalog data; the reasons are a sample.'
    ),
    seeSeries: _('See the series'),
    onLists: _("On readers' lists"),
    onListsSub: _('Lists that readers made with this book on them, newest changes first.'),
    adaptations: _('Adaptations and retellings'),
    adaptationsNote: _('Written from memory for this prototype. In production these come from Wikidata.')
};

export const F = {
    coverAlt: title => fmt(_('Cover of %(title)s'), { title }),
    byAuthor: around(_('by %(author)s'), 'author'),
    firstPublished: year => fmt(_('first published %(year)s'), { year }),
    seriesPosition: (position, total) => (total ? fmt(_('Book %(position)s of %(total)s'), { position, total }) : fmt(_('Book %(position)s'), { position })),
    rated: rating => fmt(_('Rated %(rating)s out of 5'), { rating }),
    fromRatings: (n, count) => fmt(ngettext('from %(count)s rating', 'from %(count)s ratings', n), { count }),
    ratings: (n, count) => fmt(ngettext('%(count)s rating', '%(count)s ratings', n), { count }),
    wantCount: n => around(ngettext('%(count)s wants to read', '%(count)s want to read', n), 'count'),
    readingCount: n => around(ngettext('%(count)s reading now', '%(count)s reading now', n), 'count'),
    readCount: n => around(ngettext('%(count)s has read', '%(count)s have read', n), 'count'),
    pages: (n, count) => fmt(ngettext('%(count)s page', '%(count)s pages', n), { count }),
    inLanguages: (n, count) => fmt(ngettext('in %(count)s language', 'in %(count)s languages', n), { count }),
    plusMore: (n, count) => fmt(ngettext('+%(count)s more', '+%(count)s more', n), { count }),
    andMore: (n, count) => fmt(ngettext('and %(count)s more', 'and %(count)s more', n), { count }),
    editionTitle: (publisher, year) => fmt(_('%(publisher)s, %(year)s'), { publisher, year }),
    routeBanner: (language, n, count, readable) =>
        fmt(
            ngettext(
                'Your browser is set to %(language)s. %(count)s edition in %(language)s is listed here; readable now: %(readable)s.',
                'Your browser is set to %(language)s. %(count)s editions in %(language)s are listed here; readable now: %(readable)s.',
                n
            ),
            { language, count, readable }
        ),
    routeNone: language => fmt(_('Your browser is set to %(language)s. No edition in %(language)s is listed here yet.'), { language }),
    routeCta: language => fmt(_('See the editions in %(language)s'), { language }),
    grade: grade => fmt(_('Grade %(grade)s'), { grade }),
    timeToRead: time => fmt(_('%(time)s to read'), { time }),
    pulseChart: trend => fmt(_('Line chart of readers per quarter. %(trend)s'), { trend }),
    searchingScan: (year, publisher) => fmt(_('Searching the %(year)s %(publisher)s scan.'), { year, publisher }),
    matches: (n, count, query) => fmt(ngettext('%(count)s match for “%(query)s”', '%(count)s matches for “%(query)s”', n), { count, query }),
    noMatch: query => fmt(_('No matches for “%(query)s”. Try a different spelling or a shorter phrase.'), { query }),
    bucketTip: (n, from, to) =>
        fmt(ngettext('%(count)s match on scan pages %(from)s to %(to)s', '%(count)s matches on scan pages %(from)s to %(to)s', n), { count: n, from, to }),
    scanPage: page => fmt(_('Scan page %(page)s'), { page }),
    minutes: n => fmt(ngettext('%(count)s min', '%(count)s min', n), { count: n }),
    chapter: number => fmt(_('Chapter %(number)s'), { number }),
    mentions: (name, n) => fmt(ngettext('%(name)s: %(count)s mention', '%(name)s: %(count)s mentions', n), { name, count: n }),
    editionsHeading: (count, languages, year) => fmt(_('%(count)s editions in %(languages)s languages since %(year)s'), { count, languages, year }),
    editionsHeadingNoYear: (count, languages) => fmt(_('%(count)s editions in %(languages)s languages'), { count, languages }),
    scannedCount: count => fmt(_('%(count)s have been scanned.'), { count }),
    decade: decade => fmt(_('%(decade)ss'), { decade }),
    decadeEditions: (decade, n, count) => fmt(ngettext('%(decade)ss: %(count)s edition', '%(decade)ss: %(count)s editions', n), { decade, count }),
    shown: (shown, total) => fmt(_('%(shown)s of %(total)s shown.'), { shown, total }),
    editionCoverAlt: year => fmt(_('Cover of the %(year)s edition'), { year }),
    inLanguage: language => fmt(_('In %(language)s'), { language }),
    stars: n => fmt(ngettext('%(count)s star', '%(count)s stars', n), { count: n }),
    nextUp: title => fmt(_('Next up: %(title)s.'), { title }),
    books: (n, count) => fmt(ngettext('%(count)s book', '%(count)s books', n), { count }),
    listBy: owner => fmt(_('by %(owner)s'), { owner }),
    allLists: (n, count) => fmt(ngettext('See all %(count)s list', 'See all %(count)s lists', n), { count }),
    moreBy: author => fmt(_('More by %(author)s'), { author }),
    ratedShort: rating => fmt(_('Rated %(rating)s'), { rating })
};

/** The Details tab. */
export const D = {
    tab: _('Details'),
    loadError: _('The details of this edition could not be loaded.'),
    thisEdition: _('This edition'),
    history: _('History'),
    edit: _('Edit'),
    allEditions: _('All editions'),
    allEditionsSub: _('Recorded for the book as a whole.'),
    publication: _('Publication'),
    physical: _('The Physical Object'),
    classifications: _('Classifications'),
    editionIds: _('Edition Identifiers'),
    workIds: _('Work Identifiers'),
    workId: _('Work ID'),
    notes: _('Edition Notes'),
    sources: _('Source records'),
    viewRecord: _('record'),
    links: _('External Links'),
    excerpts: _('Excerpts'),
    languages: _('Language'),
    originalLanguages: _('Original languages'),
    subtitle: _('Subtitle'),
    editionName: _('Edition name'),
    published: _('Publish Date'),
    publisher: _('Publisher'),
    publishedIn: _('Published in'),
    language: _('Language'),
    byStatement: _('By statement'),
    contributors: _('Contributors'),
    series: _('Series'),
    volume: _('Volume'),
    otherTitles: _('Other Titles'),
    copyright: _('Copyright Date'),
    translationOf: _('Translation Of'),
    translatedFrom: _('Translated From'),
    format: _('Format'),
    pages: _('Number of pages'),
    pagination: _('Pagination'),
    dimensions: _('Dimensions'),
    weight: _('Weight'),
    page: page => fmt(_('Page %(page)s'), { page })
};

/** Strings the live catalog adapter writes into the book object. */
export const LIVE = {
    unknownLanguage: _('Language not recorded'),
    subjects: _('Subjects'),
    people: _('People'),
    places: _('Places'),
    times: _('Times'),
    page: page => fmt(_('Page %(page)s'), { page }),
    contentsNote: year => fmt(_('From the catalog record of the %(year)s edition.'), { year }),
    aboutHours: n => fmt(ngettext('About %(count)s hour', 'About %(count)s hours', n), { count: n }),
    fromPages: pages => fmt(_('Estimated from %(pages)s pages'), { pages }),
    openedEdition: _('This is the edition you opened.'),
    bestWhy: (inLanguage, avail) => {
        if (avail === 'read') return inLanguage ? _('In your language and free to read now.') : _('Free to read now.');
        if (avail === 'borrow') return inLanguage ? _('In your language and free to borrow now.') : _('Free to borrow now.');
        return inLanguage ? _('The closest match in your language. It cannot be read here yet.') : _('No edition can be read here yet.');
    },
    listenFree: _('Listen free'),
    librivoxDetail: _('A LibriVox volunteer recording.'),
    play: _('Play'),
    readAloud: _('Listen to this edition'),
    readAloudDetail: _('Read aloud by an automated voice.'),
    readAloudAction: _('Listen'),
    firstSentenceSource: _('First sentence, from the catalog record'),
    editionSample: (shown, total) => fmt(_('Decade counts and filters cover the first %(shown)s of %(total)s catalog records.'), { shown, total }),
    editionAll: _('Decade counts come from every catalog record for this work.')
};
