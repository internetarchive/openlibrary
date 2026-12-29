/**
 * HTML for the records that catalog autocompletes suggest, and for the previews
 * of picked works and authors. Each function returns an HTML string with the
 * record's values escaped.
 */
import { _, fmt, ngettext } from './i18n.js';
import { escapeHtml } from './utils.js';

export function renderLanguageItem(language) {
    const title = escapeHtml(_('Select this language'));
    return `<div class="ac_language" title="${title}"><span class="name">${escapeHtml(language.name)}</span></div>`;
}

export function renderSubjectItem(subject) {
    const title = escapeHtml(_('Select this subject'));
    return `<div class="ac_subject" title="${title}"><span class="name">${escapeHtml(subject.name)}</span></div>`;
}

export function renderAuthorItem(author) {
    return author.key === '__new__' ? renderNewRecordItem(author.name, _('Add a new author')) : renderAuthorPreview(author);
}

export function renderSeriesItem(series) {
    if (series.key === '__new__') return renderNewRecordItem(series.name, _('Add a new series'));
    return `<div class="ac_work">
        <div class="olid">${escapeHtml(series.key)}</div>
        <div>${escapeHtml(series.name)}</div>
    </div>`;
}

export function renderWorkItem(work) {
    if (work.key !== '__new__') return renderWorkPreview(work);
    // The name is the "Move to a new work" label, already translated.
    return `<div class="ac_work ac_addnew"><span class="action">${escapeHtml(work.name)}</span></div>`;
}

function renderNewRecordItem(name, title) {
    const action = escapeHtml(_('Create a new record for'));
    return `<div class="ac_author ac_addnew" title="${escapeHtml(title)}">
        <span class="action">${action} </span>
        <span class="name">${escapeHtml(name)}</span>
    </div>`;
}

export function renderWorkPreview(work) {
    const title = escapeHtml(_('Select this work'));
    const coverAlt = escapeHtml(fmt(_('Cover of: %(title)s'), { title: work.title }));
    const cover = work.cover_i ? `<img src="https://covers.openlibrary.org/b/id/${escapeHtml(work.cover_i)}-M.jpg" alt="${coverAlt}" loading="lazy">` : '';
    const year = work.first_publish_year ? `<span class="first_publish_year">(${escapeHtml(work.first_publish_year)})</span>` : '';
    const authors = `<span class="authors">${escapeHtml(work.author_name?.join(', '))}</span>`;
    const byline = work.author_name ? fmt(escapeHtml(_('by %(name)s')), { name: authors }) : '';
    const editions = fmt(ngettext('%(count)s edition', '%(count)s editions', work.edition_count), { count: work.edition_count });
    return `<div class="ac_work" title="${title}">
        <div class="cover">${cover}</div>
        <div class="olid">${escapeHtml(work.key)}</div>
        <span class="name">
            <span class="title">${escapeHtml(work.full_title)}</span>
            ${year}
        </span>
        <span class="byline">${byline}</span>
        &bull;
        <span class="edition_count">${escapeHtml(editions)}</span>
        <div class="clear"></div>
    </div>`;
}

export function renderAuthorPreview(author) {
    const title = escapeHtml(_('Select this author'));
    const dates = author.birth_date || author.death_date ? `(${escapeHtml(author.birth_date || ' ')}&ndash;${escapeHtml(author.death_date || ' ')})` : '';
    const subjects = fmt(_('Subjects: %(subjects)s'), { subjects: author.subjects?.join(', ') });
    return `<div class="ac_author" title="${title}">
        <div class="olid">${escapeHtml(author.key)}</div>
        <span class="name">${escapeHtml(author.name)} ${dates}</span>
        ${renderAuthorWorks(author)}
        ${author.work_count && author.subjects?.length ? `<span class="subject">${escapeHtml(subjects)}</span>` : ''}
    </div>`;
}

function renderAuthorWorks({ name, work_count: count, top_work: topWork, works }) {
    if (!count) {
        const none = fmt(_('No books associated with %(name)s'), { name });
        return `<span class="work">${escapeHtml(none)}</span>`;
    }
    const books = fmt(ngettext('%(count)s book', '%(count)s books', count), { count });
    // The autocomplete endpoint returns the top work as `works`, and author search as `top_work`.
    const topwork = escapeHtml(topWork || works?.[0]);
    const example = count === 1 ? fmt(_('titled <i>%(topwork)s</i>'), { topwork }) : fmt(_('including <i>%(topwork)s</i>'), { topwork });
    return `<span class="books">${escapeHtml(books)}</span>
        <span class="work">${example}</span>`;
}
