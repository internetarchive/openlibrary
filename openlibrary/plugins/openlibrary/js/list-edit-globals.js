/**
 * Renderers for the list edit page. The Templetor page generated these with
 * `$jsdef`; the Jinja page uses this module, which also serves the client-side
 * additions made by the seed autocomplete.
 */
import { _, fmt } from './i18n.js';

function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]);
}

function seedPreview(key) {
    if (!key) return '';
    if (key.startsWith('/works/') || key.startsWith('/books/')) {
        return `<div class="lazy-thing-preview" data-key="${esc(key)}" data-render-fn="render_lazy_work_preview"></div>`;
    }
    if (key.startsWith('/authors/')) {
        return `<div class="lazy-thing-preview" data-key="${esc(key)}" data-render-fn="render_lazy_author_preview"></div>`;
    }
    return esc(key);
}

function renderSeedField(i, seed) {
    const key = seed?.key || '';
    return `<li class="mia__input ac-input">
        <div class="seed--controls">
            <div class="mia__reorder mia__index">≡ #${i + 1}</div>
            <button class="mia__move" type="button">${_('Move...')}</button>
            <button class="mia__remove" type="button">${_('Remove')}</button>
        </div>
        <div class="mia__main">
            <input class="ac-input__value" name="seeds--${i}--thing--key" type="hidden" value="${esc(key)}" />
            <input class="ac-input__visible" value="${esc(key.split('/').pop())}" placeholder="${_('Search for a book')}" ${key ? 'type="hidden"' : ''} />
            <div class="ac-input__preview">${seedPreview(key)}</div>
            <div class="floating-label le__position">
                <span class="floating-label__text">${_('Position (optional), e.g. 1, 2, 1-7')}</span>
                <input class="floating-label__input" name="seeds--${i}--position" placeholder="${_('Position (optional), e.g. 1, 2, 1-7')}" value="${esc(seed?.position || '')}" />
            </div>
            <div class="floating-label le__notes">
                <span class="floating-label__text">${_('Notes (optional)')}</span>
                <textarea class="floating-label__input" name="seeds--${i}--notes" placeholder="${_('Notes (optional)')}">${esc(seed?.notes || '')}</textarea>
            </div>
        </div>
    </li>`;
}

function renderLazyWorkPreview(work) {
    const author = (work.author_name || []).join(', ');
    const editionCount = work.edition_count === 1 ? _('1 edition') : `${work.edition_count} ${_('editions')}`;
    return `<div class="ac_work" title="${_('Select this work')}">
        <div class="cover">${work.cover_i ? `<img src="https://covers.openlibrary.org/b/id/${work.cover_i}-M.jpg" alt="${fmt(_('Cover of: %(title)s'), { title: esc(work.title) })}" loading="lazy" />` : ''}</div>
        <div class="olid">${esc(work.key)}</div>
        <span class="name">
            <span class="title">${esc(work.full_title)}</span>
            ${work.first_publish_year ? `<span class="first_publish_year">(${work.first_publish_year})</span>` : ''}
        </span>
        <span class="byline">${author ? `${_('by')} <span class="authors">${esc(author)}</span>` : ''}</span>
        &bull;
        <span class="edition_count">${editionCount}</span>
        <div class="clear"></div>
    </div>`;
}

function renderLazyAuthorPreview(item) {
    const topWork = item.top_work || item.works?.[0] || '';
    const dates = item.birth_date || item.death_date ? ` (${item.birth_date || ' '}&ndash;${item.death_date || ' '})` : '';
    const books = item.work_count === 1 ? _('1 book') : `${item.work_count} ${_('books')}`;
    return `<div class="ac_author" title="${_('Select this author')}">
        <div class="olid">${esc(item.key)}</div>
        <span class="name">${esc(item.name)}${dates}</span>
        ${item.work_count === 0 ? `<span class="work">${fmt(_('No books associated with %(name)s'), { name: esc(item.name) })}</span>` : `<span class="books">${books}</span><span class="work">${item.work_count === 1 ? _('titled') : _('including')} <i>${esc(topWork)}</i></span>`}
        ${item.work_count && item.subjects ? `<span class="subject">${_('Subjects:')} ${esc(item.subjects.join(', '))}</span>` : ''}
    </div>`;
}

globalThis.render_seed_field = renderSeedField;
globalThis.render_lazy_work_preview = renderLazyWorkPreview;
globalThis.render_lazy_author_preview = renderLazyAuthorPreview;
