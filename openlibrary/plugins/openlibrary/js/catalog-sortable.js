// oxlint-disable-next-line no-restricted-imports -- Touch drag is still tracked separately in #14831.
import $ from 'jquery';
import './jquery-ui-sortable';
// oxlint-disable-next-line no-restricted-imports -- Keeps touch drag working until the reorder migration.
import 'jquery-ui-touch-punch';

export function initCatalogSortable(container, update) {
    $(container).sortable({
        handle: '.mia__reorder',
        items: '.mia__input',
        update,
        cancel: '.mia__move, .mia__remove'
    });
}
