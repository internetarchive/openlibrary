// oxlint-disable-next-line no-restricted-imports -- Existing consumer tracked in #14831.
import $ from 'jquery';
import { _, fmt } from './i18n.js';
import { initCsvAutocomplete, initMultiInputAutocomplete } from './autocomplete.js';
import { RecentValueStore } from './recent-values.js';
import { init as initJqueryRepeat } from './jquery.repeat';
import { isValidURL } from './nonjquery_utils.js';
import { trimInputValues } from './utils.js';

// render_* globals are provided by the edit edition, author-autocomplete and
// edit about templates; they are declared for oxlint in .oxlintrc.json.

function error(errordiv, input, message) {
    $(errordiv).show().html(message);
    $(input).trigger('focus');
    return false;
}

function update_len() {
    const len = $('#excerpts-excerpt').val().length;
    let color;
    if (len > 2000) {
        color = '#e44028';
    } else {
        color = 'gray';
    }
    $('#excerpts-excerpt-len')
        .html(2000 - len)
        .css('color', color);
}

/**
 * Gets length of 'textid' section and limit textid value length to input 'limit'
 *
 * @param {String} textid  text section id name
 * @param {Number} limit   character number limit
 * @return {boolean} is character number below or equal to limit
 */
function limitChars(textid, limit) {
    const text = $(`#${textid}`).val();
    const textlength = text.length;
    if (textlength > limit) {
        $(`#${textid}`).val(text.slice(0, limit));
        return false;
    }
    return true;
}

export function initRoleValidation() {
    initJqueryRepeat();
    $('#roles').repeat({
        vars: { prefix: 'edition--' },
        validate: function (data) {
            if (data.role === '' || data.role === '---') {
                return error('#role-errors', '#select-role', _('Please select a role.'));
            }
            if (data.name === '') {
                return error('#role-errors', '#role-name', fmt(_('You need to give this %(role)s a name.'), { role: data.role }));
            }
            $('#role-errors').hide();
            $('#select-role, #role-name').val('');
            return true;
        }
    });
}

export function initClassificationValidation() {
    initJqueryRepeat();
    // Prevent form submission on Enter for classification fields
    $('#classification-value').on('keydown', function (e) {
        if (e.key === 'Enter') {
            e.preventDefault();
            $('#classifications .repeat-add').trigger('click');
            return false;
        }
    });

    $('#classifications').repeat({
        vars: { prefix: 'edition--' },
        validate: function (data) {
            if (data.name === '' || data.name === '---') {
                return error('#classification-errors', '#select-classification', _('Please select a classification.'));
            }
            if (data.value === '') {
                const label = $('#select-classification').find(`option[value='${data.name}']`).html();
                return error('#classification-errors', '#classification-value', fmt(_('You need to give a value to %(name)s.'), { name: label }));
            }
            $('#classification-errors').hide();
            $('#select-classification, #classification-value').val('');
            return true;
        }
    });
}

export function initLanguageMultiInputAutocomplete() {
    document.querySelectorAll('.multi-input-autocomplete--language').forEach(container => {
        initMultiInputAutocomplete(container, render_language_field, {
            endpoint: '/languages/_autocomplete',
            max: 6,
            formatItem: render_language_autocomplete_item,
            sortable: true,
            recentStore: new RecentValueStore('languages')
        });
    });
}

export function initAuthorMultiInputAutocomplete() {
    document.querySelectorAll('.multi-input-autocomplete--author').forEach(container => {
        const config = JSON.parse(container.dataset.config);
        initMultiInputAutocomplete(container, render_author.bind(null, config.name_path, config.dict_path, false), {
            endpoint: '/authors/_autocomplete',
            max: 11,
            formatItem: render_author_autocomplete_item,
            // Don't offer to create an author when searching by key.
            addNew: query => !/OL\d+A/i.test(query),
            requirePickMessage: _('Please choose an author from the suggestions, or choose "Create a new record for" to add it.'),
            sortable: true
        });
    });
}

export function initSeriesMultiInputAutocomplete() {
    document.querySelectorAll('.multi-input-autocomplete--series').forEach(container => {
        const config = JSON.parse(container.dataset.config);
        initMultiInputAutocomplete(container, render_series.bind(null, config.name_path, config.dict_path, false), {
            endpoint: '/series/_autocomplete',
            max: 11,
            formatItem: render_series_autocomplete_item,
            addNew: query => !/OL\d+L/i.test(query),
            requirePickMessage: _('Please choose a series from the suggestions, or choose "Create a new record for" to add it.'),
            sortable: true,
            recentStore: new RecentValueStore('series')
        });
    });
}

export function initWorksMultiInputAutocomplete() {
    document.querySelectorAll('.multi-input-autocomplete--works').forEach(container => {
        const config = JSON.parse(container.dataset.config || '{}');
        initMultiInputAutocomplete(container, render_work_field, {
            endpoint: '/works/_autocomplete',
            max: 11,
            formatItem: render_work_autocomplete_item,
            addNew: config.addnew,
            newName: _('-- Move to a new work'),
            allowEmpty: config.allow_empty,
            // Only an explicit selection changes the edition's parent work.
            preserveKey: true
        });
        const copyOptions = container.nextElementSibling;
        container.addEventListener('ol-autocomplete-select', event => {
            if (event.target.name === 'works--0' && copyOptions?.matches('.new-work-options')) {
                copyOptions.style.display = event.detail.isNew ? '' : 'none';
            }
        });
    });
}

export function initSeedsMultiInputAutocomplete() {
    document.querySelectorAll('.multi-input-autocomplete--seeds').forEach(container => {
        initMultiInputAutocomplete(container, render_seed_field, {
            endpoint: '/works/_autocomplete',
            max: 11,
            formatItem: render_lazy_work_preview,
            allowEmpty: true,
            sortable: true
        });
    });
}

export function initSubjectsAutocomplete() {
    document.querySelectorAll('.csv-autocomplete--subjects').forEach(container => {
        const { facet } = JSON.parse(container.dataset.config);
        const input = container.querySelector('textarea');
        initCsvAutocomplete(input, `/subjects_autocomplete?type=${facet}`, render_subject_autocomplete_item);
        input.addEventListener('input', () => {
            input.style.height = 'auto';
            input.style.height = `${input.scrollHeight + 5}px`;
        });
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

function show_hide_title() {
    if ($('#excerpts-display .repeat-item').length > 1) {
        $('#excerpts-so-far').show();
    } else {
        $('#excerpts-so-far').hide();
    }
}

export function initEditExcerpts() {
    initJqueryRepeat();
    $('#excerpts').repeat({
        vars: {
            prefix: 'work--excerpts'
        },
        validate: function (data) {
            if (!data.excerpt) {
                return error('#excerpts-errors', '#excerpts-excerpt', _('Please provide an excerpt.'));
            }
            if (data.excerpt.length > 2000) {
                return error('#excerpts-errors', '#excerpts-excerpt', _('That excerpt is too long.'));
            }
            $('#excerpts-errors').hide();
            $('#excerpts-excerpt').val('');
            return true;
        }
    });

    const addExcerpt = document.getElementById('repeat-exc');
    document.querySelectorAll('#excerpts-pages, #excerpts-excerpt').forEach(input => {
        input.addEventListener('blur', () => addExcerpt?.classList.add('darkgreen'));
    });

    // update length on every keystroke
    $('#excerpts-excerpt').on('keyup', function () {
        limitChars('excerpts-excerpt', 2000);
        update_len();
    });

    // update length on add.
    $('#excerpts').on('repeat-add', update_len).on('repeat-add', show_hide_title).on('repeat-remove', show_hide_title);

    // update length on load
    update_len();
    show_hide_title();
}

/**
 * Initializes links element on edit page.
 *
 * Assumes presence of elements with id:
 *    - '#links' and 'data-prefix' attribute
 *    - '#link-label'
 *    - '#link-url'
 *    - '#link-errors'
 */
export function initEditLinks() {
    initJqueryRepeat();
    $('#links').repeat({
        vars: {
            prefix: $('#links').data('prefix')
        },
        validate: function (data) {
            const url = data.url.trim();

            if (data.title.trim() === '') {
                $('#link-errors').html(_('Please provide a label.'));
                $('#link-errors').removeClass('hidden');
                $('#link-label').trigger('focus');
                return false;
            }
            if (url === '') {
                $('#link-errors').html(_('Please provide a URL.'));
                $('#link-errors').removeClass('hidden');
                $('#link-url').trigger('focus');
                return false;
            }
            if (!isValidURL(url)) {
                $('#link-errors').html(_('Please enter a valid URL.'));
                $('#link-errors').removeClass('hidden');
                $('#link-url').trigger('focus');
                return false;
            }
            $('#link-errors').addClass('hidden');
            $('#link-label, #link-url').val('');
            return true;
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
