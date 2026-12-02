// oxlint-disable-next-line no-restricted-imports -- Existing consumer tracked in #14831.
import $ from 'jquery';
import { _, fmt } from './i18n.js';
// jquery plugins to provide author, language, and subject autocompletes.
import './jquery-ui-autocomplete'; // widget + autocomplete + mouse
import './jquery-ui-sortable'; // drag-to-reorder of the dropdown
// oxlint-disable-next-line no-restricted-imports -- this makes drag-to-reorder work on touch devices
import 'jquery-ui-touch-punch';

/**
 * Port of code in vendor/js/jquery-autocomplete removed in e91119b
 * @param {string} value
 * @param {string} term to highlight in value, its assumed these are plain text or safe HTML.
 * @return {string}
 */
export function highlight(value, term) {
    return value.replace(
        new RegExp(`(?![^&;]+;)(?!<[^<>]*)(${term.replace(/([\^$()[]\{\}\*\.\+\?\|\\])/gi, '$1')})(?![^<>]*>)(?![^&;]+;)`, 'gi'),
        '<strong>$1</strong>'
    );
}

/**
 * Map an OpenLibrary API response to a jquery autocomplete data structure.
 *
 * @param {array} results
 * @param {function} labelFormatter
 * @param {string} [addNewFieldTerm] when passed a new item at the end of the list for
 *  creating a new entry will be added
 * @return {array} of modified results that are compatible with the jquery autocomplete search suggestions
 */
export const mapApiResultsToAutocompleteSuggestions = (results, labelFormatter, addNewFieldTerm) => {
    const mapAPIResultToSuggestedItem = r => ({
        key: r.key,
        label: labelFormatter(r),
        value: r.name,
        ...(r.recent ? { recent: true } : {})
    });

    // When no results if callback is defined, append a create new entry
    if (addNewFieldTerm) {
        results.push({
            name: addNewFieldTerm,
            key: '__new__',
            value: addNewFieldTerm
        });
    }
    return results.map(mapAPIResultToSuggestedItem);
};

/**
 * Add the value of every row of a multi-input autocomplete whose key changed
 * since the page loaded to a store of recent values. Each row holds its
 * original key in `data-recent-initial`; rows added on the page have none.
 * @param {HTMLElement} container - the `.multi-input-autocomplete` element
 * @param {import('./recent-values.js').RecentValueStore} store
 */
export function addChangedRowsToRecentValues(container, store) {
    container.querySelectorAll('.mia__input').forEach(row => {
        const key = row.querySelector('.ac-input__value')?.value;
        const name = row.querySelector('.ac-input__visible')?.value.trim();
        if (key && name && key !== (row.dataset.recentInitial || '')) {
            store.addRecentValue({ key, name });
            row.dataset.recentInitial = key;
        }
    });
}

/**
 * Block the enclosing form's submit while a row has text typed in but nothing picked
 * from the suggestions (an empty hidden key), and show `message` on that row instead.
 * @param {HTMLElement} container - the .multi-input-autocomplete element
 * @param {string} message - error shown on the row's visible input
 */
export function requirePickOnSubmit(container, message) {
    const form = container.closest('form');
    if (!form) {
        return;
    }
    // The browser checks validity before the submit event, so a message left set
    // would block the next save without this check re-running.
    container.addEventListener('input', clearUnpickedMessage);
    container.addEventListener('focusout', clearUnpickedMessage);
    form.addEventListener('submit', event => {
        const row = findUnpickedRow(container);
        if (row) {
            event.preventDefault();
            showUnpickedMessage(row.querySelector('.ac-input__visible'), message);
        }
    });
}

/**
 * Find the first row with a value typed into any of its fields but no key picked.
 * @param {HTMLElement} container - the .multi-input-autocomplete element
 * @returns {HTMLElement|undefined} the row's .ac-input element
 */
function findUnpickedRow(container) {
    return [...container.querySelectorAll('.ac-input')].find(row => {
        const hasText = [...row.querySelectorAll('input:not([type="hidden"])')].some(input => input.value.trim());
        return hasText && !row.querySelector('.ac-input__value').value.trim();
    });
}

/**
 * Clear the unpicked-row message from the row the event happened in.
 * @param {Event} event - an input or focusout event from inside the container
 */
function clearUnpickedMessage(event) {
    event.target.closest('.ac-input')?.querySelector('.ac-input__visible').setCustomValidity('');
}

/**
 * Show `message` on the input, first switching to its <ol-tabs> panel if that is
 * hidden, since the browser can't show the message on a hidden field.
 * @param {HTMLInputElement} input - the row's visible input
 * @param {string} message - error to show
 * @returns {Promise<void>}
 */
async function showUnpickedMessage(input, message) {
    const panel = input.closest('ol-tabs > [id]');
    const tabs = panel?.parentElement;
    if (tabs && tabs.selected !== panel.id) {
        tabs.selected = panel.id;
        await tabs.updateComplete;
    }
    input.setCustomValidity(message);
    input.reportValidity();
}

export function init() {
    /**
     * Some extra options for when creating an autocomplete input field
     * @typedef {Object} OpenLibraryAutocompleteOptions
     * @property {string} endpoint - url to hit for autocomplete results
     * @property{(boolean|Function)} [addnew] - when (or whether) to display a "Create new record"
     *     element in the autocomplete list. The function takes the query and should return a boolean.
     *     a boolean.
     * @property{string} [new_name] - name to display when __new__ selected. Defaults to the query
     * @property {boolean} [allow_empty] - whether to allow empty list. Only applies to multi-select
     * @property {string} [require_pick_message] - when set, saving the form is blocked while a row
     *     has text typed in but no suggestion picked, and this message is shown on that row.
     *     Only applies to multi-select.
     * @property {boolean} [sortable=false]
     * @property {import('./recent-values.js').RecentValueStore} [recent_store] - offer its values
     *     when the input is focused empty, and add the values saved with the form to it
     */

    /**
     * @private
     * @param{HTMLInputElement} _this - input element that will become autocompleting.
     * @param{OpenLibraryAutocompleteOptions} ol_ac_opts
     * @param{Object} ac_opts - options passed to $.autocomplete; see that.
     * @param {Function} ac_opts.formatItem - optional item formatter. Returns a string of HTML for rendering as an item.
     * @param {Function} ac_opts.termPreprocessor - optional hook for processing the search term before doing the search
     */
    function setup_autocomplete(_this, ol_ac_opts, ac_opts) {
        const default_ac_opts = {
            minChars: 2,
            autoFill: true,
            formatItem: item => item.name,
            /**
             * Adds the ac_over class to the selected autocomplete item
             *
             * @param {Event} _event (unused)
             * @param {Object} ui containing item key
             */
            focus: function (_event, ui) {
                const $list = $(_this).data('list');
                if ($list) {
                    $list
                        .find('li')
                        .removeClass('ac_over')
                        .filter((index, el) => $(el).data('ui-autocomplete-item')?.key === ui.item.key)
                        .addClass('ac_over');
                }
                return ac_opts.autoFill;
            },
            select: function (_event, ui) {
                const item = ui.item;
                const $this = $(this);
                $this.closest('.ac-input').find('.ac-input__value').val(item.key);
                const $preview = $this.closest('.ac-input').find('.ac-input__preview');
                if ($preview.length) {
                    $preview.html(item.label);
                }
                setTimeout(function () {
                    $this.addClass('accept');
                }, 0);
            },
            mustMatch: true,
            formatMatch: function (item) {
                return item.name;
            },
            termPreprocessor: function (term) {
                return term;
            }
        };

        $.widget('custom.autocompleteHTML', $.ui.autocomplete, {
            _create() {
                this._super();
                // Headings are not pickable.
                this.widget().menu('option', 'items', '> :not(.ac_heading)');
            },
            _renderMenu($ul, items) {
                $ul.addClass('ac_results').attr('id', this.ulRef);
                if (items.some(item => item.recent)) {
                    $('<li class="ac_heading" role="presentation">').text(_('Recently used')).appendTo($ul);
                }
                items.forEach(item => {
                    $('<li>').data('ui-autocomplete-item', item).attr('aria-label', item.value).html(item.label).appendTo($ul);
                });
                // store list so we can add ac_over hover effect in `focus` event
                $(_this).data('list', $ul);
            }
        });
        const options = $.extend(default_ac_opts, ac_opts);
        const recentStore = ol_ac_opts.recent_store;
        if (recentStore) {
            // An empty input searches too, to show the recent values.
            options.minLength = 0;
        }
        options.source = function (q, response) {
            const term = options.termPreprocessor(q.term);
            const params = {
                q: term,
                limit: options.max
            };
            if (location.search.indexOf('lang=') !== -1) {
                params.lang = new URLSearchParams(location.search).get('lang');
            }
            if (recentStore && term === '') {
                const values = recentStore.getRecentValues().map(({ key, name }) => ({ key, name, recent: true }));
                response(mapApiResultsToAutocompleteSuggestions(values, options.formatItem));
                return;
            }
            if (params.q.length < options.minChars) {
                // Typing has started: close the recent values.
                if (recentStore) response([]);
                return;
            }
            return $.ajax({
                url: ol_ac_opts.endpoint,
                data: params
            }).then(results => {
                response(
                    mapApiResultsToAutocompleteSuggestions(
                        results,
                        r => highlight(options.formatItem(r), term),
                        ol_ac_opts.addnew === true || (ol_ac_opts.addnew && ol_ac_opts.addnew(term)) ? ol_ac_opts.new_name || term : null
                    )
                );
            });
        };
        $(_this)
            .autocompleteHTML(options)
            .on('keypress', function () {
                $(this).removeClass('accept').removeClass('reject');
            });
        if (recentStore) {
            $(_this).on('focus', function () {
                if (!this.value) {
                    $(this).autocompleteHTML('search', '');
                }
            });
        }
    }

    /**
     * @this HTMLElement - the element that contains the different inputs.
     * Expects an html structure like:
     * <div class="multi-input-autocomplete">
     *   <div class="ac-input mia__input">
     *      <div class="mia__reorder">≡</div>
     *      <input class="ac-input__visible" type="text" name="fake_name--0" value="Author 1" />
     *      <input class="ac-input__value" type="hidden" name="author--0" value="/authors/OL1234A" />
     *      <a class="mia__remove" href="javascript:;">[x]</a>
     *   </div>
     *  ...
     * < /div>
     * @param {Function} input_renderer - ((index, item) -> html_string) render the ith .input.
     * @param {OpenLibraryAutocompleteOptions} ol_ac_opts
     * @param {Object} ac_opts - options given to override defaults of $.autocomplete; see that.
     */
    $.fn.setup_multi_input_autocomplete = function (input_renderer, ol_ac_opts, ac_opts) {
        /** @type {JQuery<HTMLElement>} */
        const container = $(this);

        // first let's init any pre-existing inputs
        container.find('.ac-input__visible').each(function () {
            setup_autocomplete(this, ol_ac_opts, ac_opts);
        });
        const allow_empty = ol_ac_opts.allow_empty;

        // Only rows the patron changed become recent: re-saving a book shouldn't
        // make its old values recent.
        const recentStore = ol_ac_opts.recent_store;
        if (recentStore) {
            container.find('.mia__input').each(function () {
                this.dataset.recentInitial = $(this).find('.ac-input__value').val() || '';
            });
            container.closest('form').on('submit', function (event) {
                if (event.originalEvent?.submitter?.name === '_delete') return;
                addChangedRowsToRecentValues(container[0], recentStore);
            });
        }

        function update_visible() {
            if (allow_empty || container.find('.mia__input').length > 1) {
                container.find('.mia__remove').show();
            } else {
                container.find('.mia__remove').hide();
            }
        }

        function update_indices() {
            container.find('.mia__input').each(function (index) {
                $(this)
                    .find('.mia__index')
                    .each(function () {
                        $(this).text(
                            $(this)
                                .text()
                                .replace(/\d+/, index + 1)
                        );
                    });
                $(this)
                    .find('[name]')
                    .each(function () {
                        // this won't behave nicely with nested numeric things, if that ever happens
                        if ($(this).attr('name').match(/\d+/)?.length > 1) {
                            throw new Error('nested numeric names not supported');
                        }
                        $(this).attr('name', $(this).attr('name').replace(/\d+/, index));
                        if ($(this).attr('id')) {
                            $(this).attr('id', $(this).attr('id').replace(/\d+/, index));
                        }
                    });
            });
        }

        update_visible();

        if (ol_ac_opts.require_pick_message) {
            requirePickOnSubmit(container[0], ol_ac_opts.require_pick_message);
        }

        if (ol_ac_opts.sortable) {
            container.sortable({
                handle: '.mia__reorder',
                items: '.mia__input',
                update: update_indices,
                cancel: '.mia__move, .mia__remove'
            });
        }

        container.on('click', '.mia__remove', function () {
            if (allow_empty || container.find('.mia__input').length > 1) {
                $(this).closest('.mia__input').remove();
                update_visible();
                update_indices();
            }
        });

        // Add move button functionality
        container.on('click', '.mia__move', function (event) {
            event.preventDefault();
            const $currentItem = $(this).closest('.mia__input');
            const $allItems = container.find('.mia__input');
            const currentIndex = $allItems.index($currentItem);
            const currentPosition = currentIndex + 1; // 1-based position for user display
            const totalItems = $allItems.length;

            // Create a clear message showing current position
            const message = fmt(_('Enter the new position (1-%(total)s):'), { total: totalItems });

            const userInput = prompt(message);

            // Handle cancellation
            if (userInput === null) {
                return;
            }

            const newPosition = parseFloat(userInput.trim());

            // Validate the input
            if (isNaN(newPosition) || newPosition < 1 || newPosition > totalItems) {
                alert(fmt(_('Please enter a valid number between 1 and %(total)s.'), { total: totalItems }));
                return;
            }

            // Check if it's the same position
            if (newPosition === currentPosition) {
                alert(_('Item is already at that position.'));
                return;
            }

            // Perform the move
            const newIndex = newPosition - 1; // Convert to 0-based index

            if (newIndex < currentIndex) {
                $currentItem.insertBefore($allItems.eq(newIndex));
            } else {
                $currentItem.insertAfter($allItems.eq(newIndex));
            }

            // Update indices after move
            update_indices();
        });

        container.on('click', '.mia__add', function (event) {
            event.preventDefault();

            const next_index = container.find('.mia__input').length;
            const new_input = $(input_renderer(next_index, { key: '', name: '' }));
            new_input.insertBefore(container.find('.mia__add'));
            setup_autocomplete(new_input.find('.ac-input__visible')[0], ol_ac_opts, ac_opts);
            update_visible();
        });
    };

    /**
     * @this HTMLElement - the element that contains the input.
     * @param {string} autocomplete_selector - selector to find the input element use for autocomplete.
     * @param {OpenLibraryAutocompleteOptions} ol_ac_opts
     * @param {Object} ac_opts - options given to override defaults of $.autocomplete; see that.
     */
    $.fn.setup_csv_autocomplete = function (autocomplete_selector, ol_ac_opts, ac_opts) {
        const container = $(this);
        const dataConfig = JSON.parse(container[0].dataset.config);

        /**
         * Converts a csv string to an array of strings
         *
         * Eg
         * - "a, b, c" -> ["a", "b", "c"]
         * - 'a, "b, b", c' -> ["a", "b, b", "c"]
         * @param {string} val
         * @returns {string[]}
         */
        function splitField(val) {
            const m = val.match(/("[^"]+"|[^,"]+)/g);
            if (!m) {
                throw new Error('Invalid CSV');
            }

            return m.map(s => s.trim().replace(/^"(.*)"$/, '$1')).filter(s => s);
        }

        function joinField(vals) {
            const escaped = vals.map(val => (val.includes(',') ? `"${val}"` : val));
            return escaped.join(', ');
        }

        const default_ac_opts = {
            minChars: 2,
            max: 25,
            matchSubset: false,
            autoFill: false,
            position: { my: 'right top', at: 'right bottom' },
            termPreprocessor: function (subject_string) {
                const terms = splitField(subject_string);
                if (terms.length !== dataConfig.data.length) {
                    return terms.pop();
                }
                $('ul.ui-autocomplete').hide();
                return '';
            },
            select: function (event, ui) {
                const terms = splitField(this.value);
                terms.splice(terms.length - 1, 1, ui.item.value);
                this.value = `${joinField(terms)}, `;
                dataConfig.data.push(ui.item.value);
                container[0].dataset.config = JSON.stringify(dataConfig);
                $(this).trigger('input');
                return false;
            },
            response: function (event, ui) {
                /* Remove any entries already on the list */
                const terms = splitField(this.value);
                ui.content.splice(0, ui.content.length, ...ui.content.filter(record => !terms.includes(record.value)));
            }
        };

        container.find(autocomplete_selector).each(function () {
            const options = $.extend(default_ac_opts, ac_opts);
            setup_autocomplete(this, ol_ac_opts, options);
        });
    };
}
