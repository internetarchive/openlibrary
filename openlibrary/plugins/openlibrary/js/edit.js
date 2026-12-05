// oxlint-disable-next-line no-restricted-imports -- Existing consumer tracked in #14831.
import $ from 'jquery';
import { _, fmt } from './i18n.js';
import { init as initAutocomplete } from './autocomplete';
import { RecentValueStore } from './recent-values.js';
import { initRepeater } from './repeat.js';
import { isValidURL } from './nonjquery_utils.js';
import { trimInputValues } from './utils.js';

// render_* globals are provided by the edit edition, author-autocomplete and
// edit about templates; they are declared for oxlint in .oxlintrc.json.

function showRepeatError(error, field, message) {
    error.textContent = message;
    error.hidden = false;
    field.focus();
    return false;
}

/**
 * This is needed because jQuery has no forEach equivalent that works with jQuery elements instead of DOM elements
 * @param selector - css selector used by jQuery
 * @returns {*[]} - array of jQuery elements
 */
function getJqueryElements(selector) {
    const queryResult = $(selector);
    const jQueryElementArray = [];
    for (let i = 0; i < queryResult.length; i++) {
        jQueryElementArray.push(queryResult.eq(i));
    }
    return jQueryElementArray;
}

export function initRoleValidation() {
    const roles = document.getElementById('roles');
    const error = roles.querySelector('#role-errors');
    const role = roles.querySelector('#select-role');
    const name = roles.querySelector('#role-name');

    initRepeater(roles, {
        fieldPrefix: 'edition--contributors',
        validate(data) {
            if (data.role === '' || data.role === '---') {
                return showRepeatError(error, role, _('Please select a role.'));
            }
            if (data.name === '') {
                return showRepeatError(error, name, fmt(_('You need to give this %(role)s a name.'), { role: data.role }));
            }
            error.hidden = true;
            role.value = '';
            name.value = '';
            return true;
        }
    });
}

export function initClassificationValidation() {
    const classifications = document.getElementById('classifications');
    const error = classifications.querySelector('#classification-errors');
    const name = classifications.querySelector('#select-classification');
    const value = classifications.querySelector('#classification-value');

    value.addEventListener('keydown', event => {
        if (event.key === 'Enter') {
            event.preventDefault();
            classifications.querySelector('.repeat-add').click();
        }
    });

    initRepeater(classifications, {
        fieldPrefix: 'edition--classifications',
        validate(data) {
            if (data.name === '' || data.name === '---') {
                return showRepeatError(error, name, _('Please select a classification.'));
            }
            const option = name.selectedOptions[0];
            if (data.value === '') {
                return showRepeatError(error, value, fmt(_('You need to give a value to %(name)s.'), { name: option.textContent }));
            }
            data.label = option.dataset.fullLabel || option.textContent;
            error.hidden = true;
            name.value = '';
            value.value = '';
            return true;
        }
    });
}

export function initLanguageMultiInputAutocomplete() {
    initAutocomplete();
    $(function () {
        getJqueryElements('.multi-input-autocomplete--language').forEach(jqueryElement => {
            jqueryElement.setup_multi_input_autocomplete(
                render_language_field,
                {
                    endpoint: '/languages/_autocomplete',
                    sortable: true,
                    recent_store: new RecentValueStore('languages')
                },
                {
                    max: 6,
                    formatItem: render_language_autocomplete_item
                }
            );
        });
    });
}

export function initWorksMultiInputAutocomplete() {
    initAutocomplete();
    $(function () {
        getJqueryElements('.multi-input-autocomplete--works').forEach(jqueryElement => {
            /* Values in the html passed from Python code */
            const dataConfig = JSON.parse(jqueryElement[0].dataset.config || '{}');
            jqueryElement.setup_multi_input_autocomplete(
                render_work_field,
                {
                    endpoint: '/works/_autocomplete',
                    addnew: dataConfig['addnew'] || false,
                    new_name: _('-- Move to a new work'),
                    allow_empty: dataConfig['allow_empty'] || false
                },
                {
                    minChars: 2,
                    max: 11,
                    matchSubset: false,
                    autoFill: true,
                    formatItem: render_work_autocomplete_item
                }
            );
        });
    });

    // Show the new work options checkboxes only if "New work" selected
    $('input[name="works--0"]').on('autocompleteselect', function (_event, ui) {
        $('.new-work-options').toggle(ui.item.key === '__new__');
    });
}

export function initSeedsMultiInputAutocomplete() {
    initAutocomplete();
    $(function () {
        getJqueryElements('.multi-input-autocomplete--seeds').forEach(jqueryElement => {
            /* Values in the html passed from Python code */
            jqueryElement.setup_multi_input_autocomplete(
                render_seed_field,
                {
                    endpoint: '/works/_autocomplete',
                    addnew: false,
                    allow_empty: true,
                    sortable: true
                },
                {
                    minChars: 2,
                    max: 11,
                    matchSubset: false,
                    autoFill: true,
                    formatItem: render_lazy_work_preview
                }
            );
        });
    });
}

export function initAuthorMultiInputAutocomplete() {
    initAutocomplete();
    getJqueryElements('.multi-input-autocomplete--author').forEach(jqueryElement => {
        /* Values in the html passed from Python code */
        const dataConfig = JSON.parse(jqueryElement[0].dataset.config);
        jqueryElement.setup_multi_input_autocomplete(
            render_author.bind(null, dataConfig.name_path, dataConfig.dict_path, false),
            {
                endpoint: '/authors/_autocomplete',
                // Don't render "Create new author" if searching by key
                addnew: query => !/OL\d+A/i.test(query),
                require_pick_message: _('Please choose an author from the suggestions, or choose "Create a new record for" to add it.'),
                sortable: true
            },
            {
                minChars: 2,
                max: 11,
                matchSubset: false,
                autoFill: true,
                formatItem: render_author_autocomplete_item
            }
        );
    });
}

export function initSeriesMultiInputAutocomplete() {
    initAutocomplete();
    getJqueryElements('.multi-input-autocomplete--series').forEach(jqueryElement => {
        /* Values in the html passed from Python code */
        const dataConfig = JSON.parse(jqueryElement[0].dataset.config);
        jqueryElement.setup_multi_input_autocomplete(
            render_series.bind(null, dataConfig.name_path, dataConfig.dict_path, false),
            {
                endpoint: '/series/_autocomplete',
                // Don't render "Create new series" if searching by key
                addnew: query => !/OL\d+L/i.test(query),
                require_pick_message: _('Please choose a series from the suggestions, or choose "Create a new record for" to add it.'),
                sortable: true,
                recent_store: new RecentValueStore('series')
            },
            {
                minChars: 2,
                max: 11,
                matchSubset: false,
                autoFill: true,
                formatItem: render_series_autocomplete_item
            }
        );
    });
}

export function initSubjectsAutocomplete() {
    initAutocomplete();
    getJqueryElements('.csv-autocomplete--subjects').forEach(jqueryElement => {
        const dataConfig = JSON.parse(jqueryElement[0].dataset.config);
        jqueryElement.setup_csv_autocomplete(
            'textarea',
            {
                endpoint: `/subjects_autocomplete?type=${dataConfig.facet}`,
                addnew: false
            },
            {
                formatItem: render_subject_autocomplete_item
            }
        );
    });

    /* Resize textarea to fit on input */
    $('.csv-autocomplete--subjects textarea').on('input', function () {
        this.style.height = 'auto';
        this.style.height = `${this.scrollHeight + 5}px`;
    });
}

export function initEditRow() {
    document.querySelector('#add_row_button').addEventListener('click', () => add_row('website'));
}

/**
 * Adds another input box below the last when adding multiple websites to user profile.
 * @param string name - when prefixed with clone_ should match an element identifier in the page. e.g. if name would refer to clone_website
 */
function add_row(name) {
    const inputBoxes = document.querySelectorAll(`#clone_${name} input`);
    const inputBox = document.createElement('input');
    inputBox.name = `${name}#${inputBoxes.length}`;
    inputBox.type = 'url';
    inputBox.placeholder = 'https://...';
    inputBoxes[inputBoxes.length - 1].after(inputBox);
}

export function initEditExcerpts() {
    const excerpts = document.getElementById('excerpts');
    const error = excerpts.querySelector('#excerpts-errors');
    const excerpt = excerpts.querySelector('#excerpts-excerpt');
    const counter = excerpts.querySelector('#excerpts-excerpt-len');
    const title = excerpts.querySelector('#excerpts-so-far');
    const limit = 2000;

    initRepeater(excerpts, {
        fieldPrefix: 'work--excerpts',
        validate(data) {
            if (!data.excerpt) {
                return showRepeatError(error, excerpt, _('Please provide an excerpt.'));
            }
            if (data.excerpt.length > limit) {
                return showRepeatError(error, excerpt, _('That excerpt is too long.'));
            }
            error.hidden = true;
            excerpt.value = '';
            return true;
        },
        render(row, { pages }) {
            if (!pages) return;
            const pageNumber = row.querySelector('[data-excerpt-page]');
            pageNumber.textContent = fmt(_('From page %(pages)s.'), { pages });
            pageNumber.hidden = false;
        }
    });

    const addExcerpt = excerpts.querySelector('#repeat-exc');
    excerpts.querySelectorAll('#excerpts-pages, #excerpts-excerpt').forEach(input => {
        input.addEventListener('blur', () => addExcerpt.classList.add('darkgreen'));
    });

    const updateLength = () => {
        const length = excerpt.value.length;
        counter.textContent = limit - length;
        counter.style.color = length > limit ? '#e44028' : 'gray';
    };
    const updateTitle = () => {
        title.hidden = !excerpts.querySelector('#excerpts-display .repeat-item');
    };
    excerpt.addEventListener('keyup', () => {
        if (excerpt.value.length > limit) excerpt.value = excerpt.value.slice(0, limit);
        updateLength();
    });
    excerpts.addEventListener('repeat-add', updateLength);
    excerpts.addEventListener('repeat-add', updateTitle);
    excerpts.addEventListener('repeat-remove', updateTitle);
    updateLength();
    updateTitle();
}

export function initEditLinks() {
    const links = document.getElementById('links');
    const error = document.getElementById('link-errors');
    const label = links.querySelector('#link-label');
    const url = links.querySelector('#link-url');

    initRepeater(links, {
        fieldPrefix: `${links.dataset.prefix}links`,
        validate(data) {
            if (!data.title) {
                return showRepeatError(error, label, _('Please provide a label.'));
            }
            if (!data.url) {
                return showRepeatError(error, url, _('Please provide a URL.'));
            }
            if (!isValidURL(data.url)) {
                return showRepeatError(error, url, _('Please enter a valid URL.'));
            }
            error.hidden = true;
            label.value = '';
            url.value = '';
            return true;
        },
        render(row, data) {
            row.querySelector('a[data-repeat-text="title"]').setAttribute('href', data.url);
        }
    });
}

/**
 * Initializes edit page.
 *
 * Assumes presence of elements with id:
 *    - '#contentHead'
 *
 * A `#tab/field` hash deep-links into the form: <ol-tabs> selects the tab
 * itself, and this focuses the field with id `tab-field`.
 */
export async function initEdit() {
    trimInputValues('.olform input');

    const translation = document.getElementById('translated-from');
    if (translation) {
        const blocks = translation.querySelectorAll('.transYes');
        const syncTranslation = () => {
            const selected = translation.querySelector('input[name="edition--translation"]:checked');
            blocks.forEach(block => {
                block.hidden = selected?.value !== 'yes';
            });
        };
        translation.addEventListener('change', event => {
            if (event.target.name === 'edition--translation') syncTranslation();
        });
        syncTranslation();
    }

    const [tab, field] = document.location.hash.slice(1).split('/');
    const input = field && document.getElementById(`${tab}-${field}`);
    if (!input) return;
    // The field can only take focus once <ol-tabs> has shown its panel.
    await customElements.whenDefined('ol-tabs');
    input.focus();
    // scroll such that top of the content is visible
    document.getElementById('contentHead')?.scrollIntoView();
}

/**
 * @param {NodeList<HTMLElement>} elems
 */
export function initRecordDeletion(elems) {
    for (const elem of elems) {
        elem.addEventListener('click', event => {
            event.preventDefault();
            const form = elem.form;
            const commentInput = document.querySelector('input[name=_comment]');
            form.appendChild(commentInput);
            // pass elem as submitter so its name/value pair is included in the submission
            form.requestSubmit(elem);
        });
    }
}
