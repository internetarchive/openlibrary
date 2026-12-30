import initSentry from './sentry';
import initAnalytics, { trackEvent } from './ol.analytics';
import init from './ol.js';
import initServiceWorker from './service-worker-init.js';
import './experiments.js';
import '../../../../static/css/js-all.css';
import { initPendingActionBanner, queueAction } from './utils';
import { initRecentValues } from './recent-values-boot.js';

// Global listener for login intent buttons
document.addEventListener(
    'click',
    function (e) {
        const btn = e.target.closest('.js-login-intent');
        if (btn) {
            const action = btn.dataset.action;
            const title = btn.dataset.title;
            const type = btn.dataset.type || 'item';
            const targetUrl = btn.dataset.resumeurl || window.location.pathname + window.location.search;
            if (action && title) {
                queueAction(action, title, targetUrl, type);
            }
            if (btn.tagName !== 'A') {
                e.preventDefault();
                e.stopImmediatePropagation();
                e.stopPropagation();
                window.location.href = `/account/login?redirect=${encodeURIComponent(targetUrl)}`;
            }
        }
    },
    true
);

initSentry();

// Init the service worker first since it does caching
initServiceWorker();

// This to the best of our knowledge needs to be run synchronously,
// because it sends the initial pageview to analytics.
initAnalytics();

function initPage() {
    // Page-view analytics events a page declares in a JSON block:
    // <script type="application/json" id="page-view-events">[["Category", "Action"]]</script>
    const pageViewEvents = document.getElementById('page-view-events');
    if (pageViewEvents) {
        try {
            for (const [category, action, label] of JSON.parse(pageViewEvents.textContent)) {
                trackEvent(category, action, label);
            }
        } catch (error) {
            // eslint-disable-next-line no-console
            console.warn('Failed to send page-view analytics events:', error);
        }
    }

    // Open Library Tasks pages (/tasks)
    if (document.querySelector('[data-contribute-list], [data-contribute-landing], [data-contribute-task], [data-contribute-done], [data-contribute-admin]')) {
        import('./contribute').then(module => module.init());
    }

    // Empty fields a reader can fill in from the book page
    if (document.querySelector('[data-book-fill-drawer]')) {
        import('./book-fill').then(module => module.init());
    }

    // A many-tags field as chips: Tasks and the book edit page (forms/tag_chips.html.jinja)
    if (document.querySelector('[data-many-choice]')) {
        import('./tag-chips').then(module => module.init());
    }

    // Form rows that hide on another field's answer (the edit page's genres under nonfiction)
    if (document.querySelector('[data-hide-when]')) {
        import('./hide-when').then(module => module.init());
    }

    // Links that open another ol-tabs panel at a field (the edit page's work tags summary on the edition tab)
    if (document.querySelector('a[data-tab-link]')) {
        import('./tab-link').then(module => module.init());
    }

    // hide all images in .no-img
    document.querySelectorAll('.no-img img').forEach(image => {
        image.style.display = 'none';
    });

    init();

    initRecentValues();

    const edition = document.getElementById('addWork');
    const autocompleteAuthor = document.querySelector('.multi-input-autocomplete--author');
    const autocompleteSeries = document.querySelector('.multi-input-autocomplete--series');
    const autocompleteLanguage = document.querySelector('.multi-input-autocomplete--language');
    const autocompleteWorks = document.querySelector('.multi-input-autocomplete--works');
    const autocompleteSeeds = document.querySelector('.multi-input-autocomplete--seeds');
    const autocompleteSubjects = document.querySelector('.csv-autocomplete--subjects');
    const addRowButton = document.getElementById('add_row_button');
    const roles = document.querySelector('#roles');
    const classifications = document.querySelector('#classifications');
    const excerpts = document.getElementById('excerpts');
    const links = document.getElementById('links');
    const deleteRecordButtons = document.querySelectorAll('.delete-record');

    // conditionally load for user edit page
    if (
        edition ||
        autocompleteAuthor ||
        autocompleteSeries ||
        autocompleteLanguage ||
        autocompleteWorks ||
        autocompleteSeeds ||
        autocompleteSubjects ||
        addRowButton ||
        roles ||
        classifications ||
        excerpts ||
        links ||
        deleteRecordButtons.length
    ) {
        import('./edit').then(module => {
            if (edition) {
                module.initEdit();
            }
            if (addRowButton) {
                module.initEditRow();
            }
            if (excerpts) {
                module.initEditExcerpts();
            }
            if (links) {
                module.initEditLinks();
            }
            if (autocompleteAuthor) {
                module.initAuthorMultiInputAutocomplete();
            }
            if (autocompleteSeries) {
                module.initSeriesMultiInputAutocomplete();
            }
            if (roles) {
                module.initRoleValidation();
            }
            if (classifications) {
                module.initClassificationValidation();
            }
            if (autocompleteLanguage) {
                module.initLanguageMultiInputAutocomplete();
            }
            if (autocompleteWorks) {
                module.initWorksMultiInputAutocomplete();
            }
            if (autocompleteSubjects) {
                module.initSubjectsAutocomplete();
            }
            if (autocompleteSeeds) {
                module.initSeedsMultiInputAutocomplete();
            }
            if (deleteRecordButtons.length) {
                module.initRecordDeletion(deleteRecordButtons);
            }
        });
    }

    // conditionally load for author merge page
    if (document.querySelector('#author-merge-page')) {
        import('./merge').then(module => module.initAuthorMergePage());
    }

    // conditionally load for type changing input
    const typeChanger = document.getElementById('type.key');
    if (typeChanger) {
        import('./type_changer.js').then(module => module.initTypeChanger(typeChanger));
    }

    // conditionally load validation and submission js for registration form
    if (document.querySelector('form[name=signup]')) {
        import('./signup.js').then(module => module.initSignupForm());
    }

    // conditionally load submission js for login form
    const loginForm = document.querySelector('form[name=login]');
    if (loginForm) {
        import('./signup.js').then(module => module.initLoginForm(loginForm));
    }

    // Book page subject rows collapse to one line with a "+N" chip
    const subjectLists = document.querySelectorAll('.subject-row__chips');
    if (subjectLists.length) {
        import('./subject-rows.js').then(module => module.initSubjectRows(subjectLists));
    }

    // conditionally load file dropzone for CSV import (Goodreads, etc.)
    if (document.getElementById('csv-dropzone')) {
        import('./file-dropzone.js').then(module => module.initFileDropzone());
    }

    // conditionally loads Goodreads import based on class in the page
    if (document.getElementsByClassName('import-table').length) {
        import('./goodreads_import.js').then(module => module.initGoodreadsImport());
    }
    const interestButtons = document.querySelectorAll('.express-interest-btn');
    if (interestButtons.length) {
        import('./goodreads_import.js').then(module => module.initExpressInterest(interestButtons));
    }
    const seriesEnumerateButton = document.querySelector('#list-edit .series-enumerate');
    if (seriesEnumerateButton) {
        import('./series-enumerate.js').then(module => module.initSeriesEnumerate(seriesEnumerateButton));
    }

    const listResults = document.getElementById('listResults');
    if (listResults) {
        import('./lists/ListViewBody.js').then(module => module.initListDeletion(listResults));
    }

    // Snippets feed page (/snippets)
    const snippetsGrid = document.querySelector('.js-snippets');
    if (snippetsGrid) {
        import('./snippets').then(module => module.initSnippets(snippetsGrid));
    }

    // Carousels rendered with the page (home/welcome.html.jinja, account/mybooks.html); lazy rows are set up by lazy-carousel.js.
    const nativeCarousels = document.querySelectorAll('ol-carousel[data-config]');
    if (nativeCarousels.length) {
        import('./carousel/native.js').then(module => module.initNativeCarousels(nativeCarousels));
    }
    if (document.getElementById('chartPubHistory')) {
        import('./publishing_history').then(module => module.init());
    }

    const importsChart = document.getElementById('books-added-per-day');
    if (importsChart) {
        import('./imports_chart').then(module => module.init(importsChart));
    }

    const recentChangesChart = document.querySelector('.recentchanges-chart');
    if (recentChangesChart) {
        import('./recentchanges_chart').then(module => module.init(recentChangesChart));
    }

    const tasksStats = document.querySelector('.tasks-stats');
    if (tasksStats) {
        import('./tasks_stats').then(module => module.init(tasksStats));
    }

    const readingLogCharts = document.querySelector('.readinglog-charts');
    if (readingLogCharts) {
        const readingLogConfig = JSON.parse(readingLogCharts.dataset.config);
        import('./readinglog_stats').then(module => module.init(readingLogConfig));
    }

    if (document.querySelector('.lazy-thing-preview')) {
        import('./lazy-thing-preview').then(module => new module.LazyThingPreview().init());
    }

    // Disable data export buttons on form submit
    const patronImportForms = document.querySelectorAll('.patron-export-form');
    if (patronImportForms.length) {
        import('./patron_exports').then(module => module.initPatronExportForms(patronImportForms));
    }

    const observationModalLinks = document.querySelectorAll('.observations-modal-link');
    const notesModalLinks = document.querySelectorAll('.notes-modal-link');
    const notesList = document.querySelector('.note-page-buttons')?.closest('.list-container');
    if (observationModalLinks.length || notesModalLinks.length || notesList) {
        import('./modals').then(module => {
            if (observationModalLinks.length) {
                module.initObservationsModal(observationModalLinks);
            }
            if (notesModalLinks.length) {
                module.initNotesModal(notesModalLinks);
            }
            if (notesList) {
                module.addNotesPageButtonListeners(notesList);
            }
        });
    }

    if (document.querySelector('ol-popover.share-popover')) {
        import('./share-popover.js').then(module => module.initSharePopover());
    }

    if (document.getElementsByClassName('manageCovers').length) {
        import('./covers').then(module => module.initCoversChange());
    }

    if (document.getElementById('addbook')) {
        import('./add-book').then(module => module.initAddBookImport());
    }

    if (document.getElementById('autofill-dev-credentials')) {
        document.getElementById('username').value = 'openlibrary@example.com';
        document.getElementById('password').value = 'admin123';
        document.getElementById('remember').checked = true;
    }
    const anonymizationButton = document.querySelector('.account-anonymization-button');
    const adminLinks = document.getElementById('adminLinks');
    const confirmButtons = document.querySelectorAll('.do-confirm');
    const newAccountsForm = document.querySelector('.new-accounts__form');
    if (adminLinks || anonymizationButton || confirmButtons.length || newAccountsForm) {
        import('./admin').then(module => {
            if (adminLinks) {
                module.initAdmin();
            }
            if (anonymizationButton) {
                module.initAnonymizationButton(anonymizationButton);
            }
            if (confirmButtons.length) {
                module.initConfirmationButtons(confirmButtons);
            }
            if (newAccountsForm) {
                module.initNewAccountsReview(newAccountsForm);
            }
        });
    }

    if (window.matchMedia('(display-mode: standalone)').matches) {
        import('./offline-banner').then(module => module.initOfflineBanner());
    }

    const searchFacets = document.getElementById('searchFacets');
    if (searchFacets) {
        import('./search').then(module => module.initSearchFacets(searchFacets));
    }

    const subjectPublishingHistory = document.getElementById('subjectPublishingHistory');
    if (subjectPublishingHistory) {
        import('./subjects').then(module => module.initPublishingHistory(subjectPublishingHistory));
    }

    const subjectRelatedFacets = document.getElementById('subjectRelatedFacets');
    if (subjectRelatedFacets) {
        import('./subjects').then(module => module.initRelatedSubjects(subjectRelatedFacets));
    }

    const searchFilterBar = document.querySelector('.search-filter-row');
    if (searchFilterBar) {
        import('./SearchFilterBar').then(module => module.initSearchFilterBar(searchFilterBar));
    }

    const solrEditionsToggle = document.querySelector('[data-solr-editions-toggle]');
    if (solrEditionsToggle) {
        import('./solr-editions-toggle').then(module => module.initSolrEditionsToggle(solrEditionsToggle));
    }

    // Page-local availability toggles (author pages, reading log). Unlike the
    // search filter bar above, these don't share state across pages.
    const resultsFilterToggles = document.querySelectorAll('.results-filter-toggle');
    if (resultsFilterToggles.length) {
        import('./results-filter-toggle').then(module => module.initResultsFilterToggles(resultsFilterToggles));
    }

    const designSystem = document.querySelector('[data-ds-root]');
    if (designSystem) {
        import('./design-system').then(module => module.initDesignSystem(designSystem));
    }

    const cookbookBuilder = document.querySelector('[data-cookbook-builder]');
    if (cookbookBuilder) {
        import('./design-system/cookbook').then(module => module.initCookbookBuilder(cookbookBuilder));
    }

    // Author-suggestion avatars request photos with ?default=false, so a missing
    // photo 404s; hide the broken <img> to reveal the placeholder icon behind it
    // (mirrors the header search modal's _onAvatarError).
    for (const img of document.querySelectorAll('.search-author-suggestion .sas-avatar__photo')) {
        if (img.complete && img.naturalWidth === 0) {
            img.hidden = true;
        } else {
            img.addEventListener(
                'error',
                () => {
                    img.hidden = true;
                },
                { once: true }
            );
        }
    }

    // Conditionally load Integrated Librarian Environment
    if (document.getElementsByClassName('show-librarian-tools').length) {
        import('./ile')
            .then(module => module.init())
            .then(() => {
                // book page subject editing
                // Handle pencil clicks
                document.querySelectorAll('.edit-subject-btn').forEach(btn => {
                    btn.addEventListener('click', e => {
                        e.preventDefault();
                        const workOlid = btn.dataset.workOlid;
                        if (!window.ILE.selectionManager.selectedItems.work.includes(workOlid)) {
                            window.ILE.selectionManager.addSelectedItem(workOlid);
                            window.ILE.selectionManager.updateToolbar();
                        }
                        window.ILE.updateAndShowBulkTagger([workOlid], true);
                    });
                });
            });
    }
    // conditionally load functionality based on what's in the page
    if (document.getElementsByClassName('editions-table--progressively-enhanced').length) {
        import('./editions-table').then(module => module.initEditionsTable());
    }

    // Shelf buttons: hydrate the ones the server rendered without state and keep every copy of a book in step.
    if (document.querySelector('ol-shelf-button, .lazy-carousel, .browse-stacks')) {
        import('./book-state').then(module => module.initBookState());
    }

    // TODO: Make these selectors a consistent interface
    if (document.querySelector('.dialog--open, #bookPreview')) {
        import('./dialog').then(module => module.initDialogs());
    }

    const citationCopyButton = document.querySelector('[data-wikipedia-citation-copy]');
    if (citationCopyButton) {
        import('./wikipedia-citation').then(module => module.initWikipediaCitation());
    }

    const nativeDialogs = document.querySelectorAll('.native-dialog');
    const dialogTriggers = document.querySelectorAll('[data-dialog-trigger]');
    if (nativeDialogs.length || dialogTriggers.length) {
        import('./native-dialog').then(module => {
            module.initDialogs(nativeDialogs);
            module.initDialogTriggers(dialogTriggers);
        });
    }

    // Borrow buttons built from Solr, on the page or in carousels still to load: check whether every copy is out.
    if (document.querySelector('template[data-ol-load-availability], .lazy-carousel, .lazy-carousel-loaded, .browse-stacks')) {
        import('./load-availability').then(module => module.initLoadAvailability());
    }
    // The book page's button for a signed-in reader: show their own loan or place in line instead.
    if (document.querySelector('template[data-ol-my-loan]')) {
        import('./my-loan').then(module => module.initMyLoan());
    }

    const downloadOptions = document.querySelector('[data-ol-download-options]');
    if (downloadOptions) {
        import('./download-options').then(module => module.initDownloadOptions(downloadOptions));
    }

    const goalSubmitButtons = document.querySelectorAll('.reading-goal-submit-button');
    if (goalSubmitButtons.length) {
        import('./reading-goals').then(module => module.initGoalSubmitButtons(goalSubmitButtons));
    }

    document.querySelectorAll('.type-help-toggle').forEach(toggle => {
        const help = document.getElementById(toggle.getAttribute('aria-controls'));
        if (!help) return;

        toggle.addEventListener('click', () => {
            help.hidden = !help.hidden;
            toggle.setAttribute('aria-expanded', String(!help.hidden));
        });
    });

    if (document.querySelector('.header-dropdown > details')) {
        import('./header-dropdowns').then(module => module.initHeaderDropdowns());
    }

    // Header hamburger menu:
    const hamburgerTrigger = document.querySelector('.hamburger-trigger');
    const hamburgerDrawer = document.getElementById('hamburger-drawer');
    if (hamburgerTrigger && hamburgerDrawer) {
        import('./hamburger-drawer').then(module => module.initHamburgerDrawer(hamburgerTrigger, hamburgerDrawer));
    }

    const myBooksMenus = document.querySelectorAll('.mybooks-menu, .mobile-sidebar-panel');
    if (myBooksMenus.length) {
        import('./mybooks-sidebar').then(module => module.initMyBooksSidebar(myBooksMenus));
    }

    // Browse menu: send one analytics event each time the popover opens
    // (pointer or keyboard), so we can measure open-rate and click-through.
    // Scoped to the browse popover on purpose rather than a global
    // ol-popover-open listener — other popovers can opt into tracking with
    // their own wiring once we know how we want to measure them. The
    // "category|action|label" string is set server-side per surface (desktop
    // vs. mobile tray) in browse_popover.html.jinja.
    document.querySelectorAll('.browse-popover[data-ol-open-track]').forEach(popover => {
        popover.addEventListener('ol-popover-open', () => {
            const ping = popover.getAttribute('data-ol-open-track').split('|');
            window.archive_analytics?.ol_send_event_ping?.({
                category: ping[0],
                action: ping[1],
                label: ping[2]
            });
        });
    });

    // Prevent default star rating behavior:
    const ratingForms = document.querySelectorAll('.star-rating-form');
    if (ratingForms.length) {
        import('./star-ratings').then(module => module.initRatingHandlers(ratingForms));
    }

    // Book page navbar initialization:
    const navbarWrappers = document.querySelectorAll('.nav-bar-wrapper');
    if (navbarWrappers.length) {
        // Add JS for book page navbar:
        import('./edition-nav-bar').then(module => {
            module.initNavbars(navbarWrappers);
        });
        // Add sticky title component animations to desktop views:
        import('./compact-title').then(module => {
            const compactTitle = document.querySelector('.compact-title');
            const desktopNavbar = [...navbarWrappers].find(elem => elem.classList.contains('desktop-only'));
            module.initCompactTitle(desktopNavbar, compactTitle);
        });
    }

    // Add functionality for librarian merge request table:
    const librarianQueue = document.querySelector('.librarian-queue-wrapper');

    if (librarianQueue) {
        import('./merge-request-table').then(module => {
            module.initLibrarianQueue(librarianQueue);
        });
    }

    // Add functionality to the team page for filtering members:
    const teamCards = document.querySelector('.teamCards_container');
    if (teamCards) {
        import('./team').then(module => {
            module.initTeamFilter();
        });
    }

    // Add new providers in edit edition view:
    const addProviderRowLink = document.querySelector('#add-new-provider-row');
    if (addProviderRowLink) {
        import('./add_provider').then(module => module.initAddProviderRowLink(addProviderRowLink));
    }

    // Allow banner announcements to be dismissed by logged-in users:
    const banners = document.querySelectorAll('.page-banner--dismissable');
    if (banners.length) {
        import('./banner').then(module => module.initDismissibleBanners(banners));
    }

    // Persist <ol-banner> dismissals (the component itself is persistence-agnostic):
    if (document.querySelector('ol-banner[dismiss-id], ol-banner[dismissible]')) {
        import('./banner').then(module => module.initOlBannerDismissals());
    }

    const pendingActionBanner = document.getElementById('pending-action-container');
    if (pendingActionBanner) {
        initPendingActionBanner(pendingActionBanner);
    }

    const returnForms = document.querySelectorAll('.return-form');
    if (returnForms.length) {
        import('./return-form').then(module => module.initReturnForms(returnForms));
    }

    const crumbs = document.querySelectorAll('.crumb select');
    if (crumbs.length) {
        import('./breadcrumb_select').then(module => module.initBreadcrumbSelect(crumbs));
    }

    const verifyHumanButton = document.getElementById('verify-human-btn');
    if (verifyHumanButton) {
        import('./verify-human').then(module => module.initVerifyHuman(verifyHumanButton, document.getElementById('verify-human-error')));
    }

    const interstitial = document.querySelector('.interstitial');
    if (interstitial) {
        import('./interstitial').then(module => module.initInterstitial(interstitial));
    }

    const providerBorrowLinks = document.querySelectorAll('a.cta-btn--borrow[data-ol-provider]');
    if (providerBorrowLinks.length) {
        import('./provider_borrow_popup').then(module => module.initProviderBorrowPopup(providerBorrowLinks));
    }

    const leaveWaitlistLinks = document.querySelectorAll('a.leave');
    if (leaveWaitlistLinks.length && document.getElementById('leave-waitinglist-dialog')) {
        import('./waitlist').then(module => module.initLeaveWaitlist(leaveWaitlistLinks));
    }

    const thirdPartyLoginsIframe = document.getElementById('ia-third-party-logins');
    if (thirdPartyLoginsIframe) {
        import('./ia_thirdparty_logins').then(module => module.initMessageEventListener(thirdPartyLoginsIframe));
    }

    // Password visibility toggle:
    const passwordVisibilityToggle = document.querySelector('.password-visibility-toggle');
    if (passwordVisibilityToggle) {
        import('./password-toggle').then(module => module.initPasswordToggling(passwordVisibilityToggle));
    }

    // Affiliate link prices:
    const affiliateLinksSection = document.querySelectorAll('.affiliate-links-section[data-isbn]');
    if (affiliateLinksSection.length) {
        import('./affiliate-links').then(module => module.initAffiliateLinks(affiliateLinksSection));
    }

    // Fulltext search box:
    const fulltextSearchSuggestion = document.querySelector('#fulltext-search-suggestion');
    if (fulltextSearchSuggestion) {
        import('./fulltext-search-suggestion').then(module => module.initFulltextSearchSuggestion(fulltextSearchSuggestion));
    }

    // Go back redirect:
    const backLinks = document.querySelectorAll('.go-back-link');
    if (backLinks.length) {
        import('./go-back-links').then(module => module.initGoBackLinks(backLinks));
    }

    // "Contact Us" mailto links: pre-fill page URL and browser details
    const contactLinks = document.querySelectorAll('a[data-contact-link]');
    if (contactLinks.length) {
        import('./contact-link').then(module => module.initContactLinks(contactLinks));
    }

    // Lazy-load book page lists section
    const listSection = document.querySelector('.lists-section');
    if (listSection) {
        import('./book-page-lists').then(module => module.initListsSection(listSection));
    }

    // Initialize follow forms lazily
    const followForms = document.querySelectorAll('.follow-form');
    if (followForms.length) {
        import('./following').then(module => module.initAsyncFollowing(followForms));
    }

    // Home page "Browse the stacks" genre tiles
    const browseStacks = document.querySelector('.browse-stacks');
    if (browseStacks) {
        import('./browse-stacks').then(module => module.initBrowseStacks(browseStacks));
    }

    // Home page: a signed-in reader's loans, holds and Want to Read row
    const homeMemberSlot = document.querySelector('.home-member-slot');
    if (homeMemberSlot) {
        import('./home-member').then(module => module.initHomeMember(homeMemberSlot));
    }

    // Home page librarian call-out: /tasks can be slow to start painting.
    const librarianCta = document.querySelector('.librarian-card__cta');
    if (librarianCta) {
        librarianCta.addEventListener('click', e => {
            if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
            librarianCta.loading = true;
        });
        window.addEventListener('pageshow', () => (librarianCta.loading = false));
    }

    // Generalized carousel lazy-loading
    const lazyCarousels = document.querySelectorAll('.lazy-carousel');
    if (lazyCarousels.length) {
        import('./lazy-carousel').then(module => module.initLazyCarousel(lazyCarousels));
    }

    // Librarian Dashboard
    const librarianDashboard = document.querySelector('.librarian-dashboard');
    if (librarianDashboard) {
        import('./librarian-dashboard').then(module => module.initLibrarianDashboard(librarianDashboard));
    }

    // List books
    if (document.querySelector('.list-books')) {
        import('./list_books').then(module => module.ListBooks.init());
    }

    // Sort options popovers (results toolbars); a page can have more than one, e.g. a filter beside the sort
    const sortOptions = document.querySelectorAll('.sort-options');
    if (sortOptions.length) {
        import('./sort_options').then(module => sortOptions.forEach(menu => module.initSortOptions(menu)));
    }

    // Stats page login counts
    const monthlyLoginStats = document.querySelector('.monthly-login-counts');
    if (monthlyLoginStats) {
        import('./stats').then(module => module.initUniqueLoginCounts(monthlyLoginStats));
    }

    // History page comparison (the footer box in lib/history.html reuses the id on a div)
    const pageHistory = document.querySelector('table#pageHistory');
    if (pageHistory) {
        import('./history').then(module => module.initHistory(pageHistory));
    }
}

// Keep page initialization asynchronous when the DOM is already ready.
const schedulePageInit = () => setTimeout(initPage, 0);
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', schedulePageInit, { once: true });
} else {
    schedulePageInit();
}
