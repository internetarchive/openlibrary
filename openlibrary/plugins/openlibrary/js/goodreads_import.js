// oxlint-disable-next-line no-restricted-imports -- Existing consumer tracked in #14831.
import $ from 'jquery';
import { _, fmt, ngettext } from './i18n.js';

const importLabel = count => fmt(ngettext('Import %(count)s Book', 'Import %(count)s Books', count), { count });
export function initGoodreadsImport() {
    let count, prevPromise;

    $(document).on('click', 'th.toggle-all input', function () {
        const checked = $(this).prop('checked');
        $('input.add-book').each(function () {
            $(this).prop('checked', checked);
            if (checked) {
                $(this).attr('checked', 'checked');
            } else {
                $(this).removeAttr('checked');
            }
        });
        const l = $('.add-book[checked*="checked"]').length;
        $('.import-submit').attr('value', importLabel(l));
    });

    $(document).on('click', 'input.add-book', function () {
        if ($(this).prop('checked')) {
            $(this).attr('checked', 'checked');
        } else {
            $(this).removeAttr('checked');
        }
        const l = $('.add-book[checked*="checked"]').length;
        $('.import-submit').attr('value', importLabel(l));
    });

    //updates the progress bar based on the book count
    function func1(value) {
        const l = $('.add-book[checked*="checked"]').length;
        const elem = document.getElementById('myBar');
        elem.style.width = `${value * (100 / l)}%`;
        elem.textContent = fmt(ngettext('%(count)s Book', '%(count)s Books', value), { count: value });
        if (value * (100 / l) >= 100) {
            elem.innerHTML = '';
            $('#myBar').append($('<a href="/account/books" style="color:white"></a>').text(_('Go to your Reading Log')));
            $('.cancel-button').addClass('hidden');
        }
    }

    $('.import-submit').on('click', function () {
        $('#myProgress').removeClass('hidden');
        $('.cancel-button').removeClass('hidden');
        $('input.import-submit').addClass('hidden');
        $('th.import-status').removeClass('hidden');
        $('th.status-reason').removeClass('hidden');
        const shelves = { read: 3, 'currently-reading': 2, 'to-read': 1 };
        count = 0;
        prevPromise = Promise.resolve();
        $('input.add-book').each(function () {
            const input = $(this),
                checked = input.prop('checked');
            const value = JSON.parse(input.val().replace(/'/g, '"'));
            const shelf = value['Exclusive Shelf'];
            let shelf_id = 0;
            const hasFailure = function () {
                return $(`[isbn=${value['ISBN']}]`).hasClass('import-failure');
            };
            const fail = function (reason) {
                if (!hasFailure()) {
                    const element = $(`[isbn=${value['ISBN']}]`);
                    element.append($('<td class="error-imported"></td>').text(_('Error')), $('<td class="error-imported"></td>').text(reason));
                    element.removeClass('selected');
                    element.addClass('import-failure');
                }
            };

            if (!checked) {
                func1(++count);
                return;
            }

            if (shelves[shelf]) {
                shelf_id = shelves[shelf];
            }

            //used 'return' instead of 'return false' because the loop was being exited entirely
            if (shelf_id === 0) {
                fail(_('Custom shelves are not supported'));
                func1(++count);
                return;
            }

            prevPromise = prevPromise
                .then(function () {
                    // prevPromise changes in each iteration
                    $(`[isbn=${value['ISBN']}]`).addClass('selected');
                    return getWork(value['ISBN']); // return a new Promise
                })
                .then(function (data) {
                    const obj = JSON.parse(data);
                    $.ajax({
                        url: `${obj['works'][0].key}/bookshelves.json`,
                        type: 'POST',
                        data: {
                            dont_remove: true,
                            edition_id: obj['key'],
                            bookshelf_id: shelf_id
                        },
                        dataType: 'json'
                    })
                        .fail(function () {
                            fail(_('Failed to add book to reading log'));
                        })
                        .done(function () {
                            if (value['My Rating'] !== '0') {
                                return $.ajax({
                                    url: `${obj['works'][0].key}/ratings.json`,
                                    type: 'POST',
                                    data: {
                                        rating: parseInt(value['My Rating'], 10),
                                        edition_id: obj['key'],
                                        bookshelf_id: shelf_id
                                    },
                                    dataType: 'json',
                                    fail: function () {
                                        fail(_('Failed to add rating'));
                                    }
                                });
                            }
                        })
                        .then(function () {
                            if (value['Date Read'] !== '') {
                                const date_read = value['Date Read'].split('/'); // Format: "YYYY/MM/DD"
                                return $.ajax({
                                    url: `${obj['works'][0].key}/check-ins`,
                                    type: 'POST',
                                    data: JSON.stringify({
                                        edition_key: obj['key'],
                                        event_type: 3, // BookshelfEvent.FINISH
                                        year: parseInt(date_read[0], 10),
                                        month: parseInt(date_read[1], 10),
                                        day: parseInt(date_read[2], 10)
                                    }),
                                    dataType: 'json',
                                    contentType: 'application/json',
                                    beforeSend: function (xhr) {
                                        xhr.setRequestHeader('Content-Type', 'application/json');
                                        xhr.setRequestHeader('Accept', 'application/json');
                                    },
                                    fail: function () {
                                        fail(_('Failed to set the read date'));
                                    }
                                });
                            }
                        });
                    if (!hasFailure()) {
                        $(`[isbn=${value['ISBN']}]`).append($('<td class="success-imported"></td>').text(_('Imported')));
                        $(`[isbn=${value['ISBN']}]`).removeClass('selected');
                    }
                    func1(++count);
                })
                .catch(function () {
                    fail(_('Book not in collection'));
                    func1(++count);
                });
        });

        $('td.books-wo-isbn').each(function () {
            $(this).removeClass('hidden');
        });
    });

    function getWork(isbn) {
        return new Promise(function (resolve, reject) {
            const request = new XMLHttpRequest();

            request.open('GET', `/isbn/${isbn}.json`);
            request.onload = function () {
                if (request.status === 200) {
                    resolve(request.response); // we get the data here, so resolve the Promise
                } else {
                    reject(Error(request.statusText)); // if status is not 200 OK, reject.
                }
            };

            request.onerror = function () {
                reject(Error('Error fetching data.')); // error occurred, so reject the Promise
            };

            request.send(); // send the request
        });
    }
}

/**
 * The "express interest" buttons for imports Open Library doesn't support yet:
 * the click is tracked, and this thanks the patron.
 * @param {NodeListOf<HTMLButtonElement>} buttons
 */
export function initExpressInterest(buttons) {
    for (const button of buttons) {
        button.addEventListener('click', () => alert(_('Interest recorded, thank you!')));
    }
}
