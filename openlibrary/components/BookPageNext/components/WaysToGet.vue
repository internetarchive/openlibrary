<script setup>
import { computed, inject } from 'vue';

import { canOpen, coverUrl, formatNumber, isReadable, languageName, openHref, publicDomainDate, workHref } from '../book.js';
import { DEMO_ES } from '../fixtures.js';
import { F, LIVE, S } from '../strings.js';
import EditionAccess from './EditionAccess.vue';
import NotifyMe from './NotifyMe.vue';
import ProvTag from './ProvTag.vue';

const store = inject('bookPage');
const book = computed(() => store.book);
const edition = computed(() => store.edition);
const canRead = computed(() => !!edition.value && isReadable(edition.value));
const num = n => formatNumber(n, store.uiLang);

const opened = computed(() => store.showsOpened);
const picked = computed(() => store.pickedEdition !== null);
const routed = computed(() => !picked.value && store.routedEdition !== null);
// The demo books carry hand-written Spanish for the language-routing story.
const authoredRoute = computed(() => book.value.route[store.readerMarc] || null);
const spanishDemo = computed(() => !!authoredRoute.value && store.readerMarc === 'spa');

const label = computed(() => {
    if (opened.value) return '';
    if (picked.value) return S.yourEdition;
    if (routed.value) return spanishDemo.value ? DEMO_ES.edition : S.languageEdition;
    return edition.value?.lang === store.readerMarc ? S.bestEdition : '';
});

const why = computed(() => {
    if (opened.value) return '';
    if (picked.value) return S.whyPicked;
    if (routed.value) return S.whyLanguage;
    return book.value.bestWhy;
});

function titleOf(e) {
    if (e.publisher && e.year) return F.editionTitle(e.publisher, e.year);
    return e.publisher || (e.year ? String(e.year) : e.title);
}

const better = computed(() => {
    const e = store.betterEdition;
    if (!e) return null;
    return {
        title: titleOf(e),
        href: workHref(`/books/${e.key}`, { demo: book.value.demo }),
        why: LIVE.bestWhy(true, e.avail)
    };
});

const meta = computed(() => {
    const e = edition.value;
    return [e.langName, e.format, e.pages ? F.pages(e.pages, num(e.pages)) : '', e.editionName].filter(Boolean).join(' · ');
});

const publicDomain = computed(() => {
    if (!edition.value || canOpen(edition.value)) return null;
    const date = publicDomainDate(book.value, edition.value);
    return date && new Intl.DateTimeFormat(store.uiLang, { dateStyle: 'long', timeZone: 'UTC' }).format(date);
});

const route = computed(() => {
    const code = store.readerMarc;
    const best = store.editions[book.value.best];
    if (code === 'eng' || !best || best.lang === code || (opened.value && edition.value.lang === code)) return null;
    const language = languageName(code, store.uiLang);
    const inLanguage = store.editions.filter(e => e.lang === code);
    const readable = inLanguage.filter(isReadable).length;
    const hasReadable = store.routedEdition !== null;
    const authored = authoredRoute.value;
    return {
        text: authored
            ? authored.banner
            : inLanguage.length
              ? F.routeBanner(language, inLanguage.length, num(inLanguage.length), num(readable))
              : F.routeNone(language),
        alt: authored?.alt || '',
        hasReadable,
        cta: spanishDemo.value ? DEMO_ES.seeEditions : F.routeCta(language),
        notify: authored?.cta || S.notify
    };
});

const listen = computed(() => {
    const l = book.value.listen;
    // The main button already plays an audio edition, and only archive.org's own reader reads aloud.
    if (!l || edition.value?.avail === 'listen' || (!l.href && edition.value?.partner)) return null;
    return { ...l, href: l.href || (canRead.value ? `${openHref(edition.value, { demo: book.value.demo })}&_autoReadAloud=show` : null) };
});

const library = computed(() => (book.value.libs.length ? book.value.libs[store.library % book.value.libs.length] : null));

const shopQuery = computed(() => encodeURIComponent(edition.value?.isbn || `${store.title} ${book.value.author}`));
// The server's links carry the Archive's affiliate codes. Plain searches stand in until they load, and for the demo books.
const shopLinks = computed(() => store.actions[edition.value?.key]?.shops);
const shops = computed(() => [
    { name: 'Bookshop.org', href: shopLinks.value?.['bookshop-org'] || `https://bookshop.org/search?keywords=${shopQuery.value}` },
    { name: 'Better World Books', href: shopLinks.value?.betterworldbooks || `https://www.betterworldbooks.com/search/results?q=${shopQuery.value}` },
    { name: 'Amazon', href: shopLinks.value?.amazon || `https://www.amazon.com/s?k=${shopQuery.value}` }
]);
const worldcatHref = computed(() => `https://search.worldcat.org/search?q=${shopQuery.value}`);

function showLanguage(code) {
    store.showEditions({ lang: store.editions.some(e => e.lang === code) ? code : 'all' });
}
</script>

<template>
    <aside class="bpn-get" :aria-label="S.waysToGet">
        <h2 class="bpn-get__heading">{{ S.waysToGet }}</h2>

        <div v-if="route" class="bpn-get__route">
            <ol-icon name="globe" />
            <div class="bpn-get__routebody">
                <span :lang="spanishDemo ? 'es' : null">{{ route.text }}</span>
                <div class="bpn-get__routeactions">
                    <ol-button v-if="route.hasReadable" size="small" @click="store.showEditions({ lang: store.readerMarc })">
                        <span :lang="spanishDemo ? 'es' : null">{{ route.cta }}</span>
                    </ol-button>
                    <NotifyMe v-else :label="route.notify" />
                    <span v-if="route.alt" class="bpn-sub">{{ route.alt }}</span>
                </div>
            </div>
        </div>

        <p v-if="!edition" class="bpn-sub">{{ S.noEditions }}</p>
        <div v-else class="bpn-get__main" :class="{ 'bpn-get__main--tinted': store.tintOffer }">
            <div class="bpn-get__edition">
                <!-- The hero shows this same cover. -->
                <img v-if="edition.cover && !opened" class="bpn-cover bpn-get__cover" :src="coverUrl(edition.cover)" alt="" />
                <div>
                    <div v-if="label" class="bpn-overline bpn-get__label">{{ label }}</div>
                    <div class="bpn-get__title">{{ titleOf(edition) }}</div>
                    <div class="bpn-meta">{{ meta }}</div>
                </div>
            </div>
            <p class="bpn-meta">{{ why }} <button class="bpn-link" @click="store.showEditions()">{{ S.changeEdition }}</button></p>
            <EditionAccess :edition="edition" large />
            <div v-if="better" class="bpn-get__better">
                <div class="bpn-overline bpn-get__label">{{ S.bestEdition }}</div>
                <a :href="better.href">{{ better.title }}</a>
                <div v-if="better.why" class="bpn-meta">{{ better.why }}</div>
            </div>
            <div v-if="publicDomain" class="bpn-get__domain">
                <div class="bpn-get__title"><ol-icon name="calendar" size="sm" /> {{ F.publicDomain(publicDomain) }}</div>
                <p class="bpn-meta">{{ F.publicDomainWhy(book.year) }}</p>
                <NotifyMe :note="S.publicDomainNotify" />
            </div>
            <NotifyMe v-else-if="!canOpen(edition)" :note="S.notifyOffNote" />
        </div>

        <div class="bpn-get__routes">
            <div v-if="listen" class="bpn-get__row">
                <span class="bpn-get__icon"><ol-icon name="headphones" /></span>
                <span class="bpn-get__title">{{ listen.title }}</span>
                <ol-button v-if="listen.href" size="small" :href="listen.href">{{ listen.action }}</ol-button>
                <div class="bpn-get__detail bpn-meta">{{ listen.detail }} <ProvTag :kind="listen.tag" /></div>
            </div>

            <div v-if="library" class="bpn-get__row">
                <span class="bpn-get__icon"><ol-icon name="landmark" /></span>
                <span class="bpn-get__title">{{ library.name }}</span>
                <ol-button size="small" @click="store.library += 1">{{ S.changeLibrary }}</ol-button>
                <div class="bpn-get__detail bpn-meta">{{ library.detail }} <ProvTag kind="sample" /></div>
            </div>
            <div v-else class="bpn-get__row">
                <span class="bpn-get__icon"><ol-icon name="landmark" /></span>
                <span class="bpn-get__title">{{ S.findInLibrary }}</span>
                <ol-button size="small" :href="worldcatHref">{{ S.searchAction }}</ol-button>
                <div class="bpn-get__detail bpn-meta">{{ S.findInLibraryDetail }}</div>
            </div>

            <div v-if="!store.owned[book.id]" class="bpn-get__row">
                <span class="bpn-get__icon"><ol-icon name="store" /></span>
                <span class="bpn-get__title">{{ S.buy }}</span>
                <div class="bpn-get__detail bpn-get__links">
                    <a v-for="shop in shops" :key="shop.name" :href="shop.href">{{ shop.name }}</a>
                </div>
                <p v-if="shopLinks" class="bpn-get__detail bpn-sub">
                    {{ S.commission.before }}<a href="/help/faq/about#selling">{{ S.commission.link }}</a>{{ S.commission.after }}
                </p>
            </div>

            <div v-if="book.langs.length" class="bpn-get__row">
                <span class="bpn-get__icon"><ol-icon name="globe" /></span>
                <span class="bpn-get__title">{{ S.otherLanguages }}</span>
                <div class="bpn-get__detail bpn-get__links">
                    <button v-for="l in book.langs" :key="l.code" class="bpn-link" @click="showLanguage(l.code)">
                        {{ l.name }} <span class="bpn-meta">{{ num(l.count) }}</span>
                    </button>
                    <span v-if="book.moreLangs" class="bpn-meta">{{ F.andMore(book.moreLangs, num(book.moreLangs)) }}</span>
                    <ProvTag kind="catalog" />
                </div>
            </div>
        </div>
    </aside>
</template>

<style>
.bpn-get {
    display: flex;
    flex: 1 1 clamp(320px, 29vw, 360px);
    flex-direction: column;
    gap: var(--spacing-md);
    max-width: 400px;
    padding: var(--spacing-xl);
    border: var(--border-card);
    border-radius: var(--border-radius-card);
    background: var(--color-surface);
}

/* A card title, so it matches the h3s in the other cards, not the section headings. */
.bpn .bpn-get__heading {
    font-family: var(--font-family-heading);
    font-size: var(--font-size-title-medium);
    font-weight: var(--font-weight-medium);
}

.bpn-get__route {
    display: flex;
    gap: var(--spacing-sm);
    padding: var(--spacing-md);
    border: 1px solid var(--color-warning-border);
    border-radius: var(--border-radius-notification);
    background: var(--color-warning-bg);
    color: var(--color-text);
}

.bpn-get__routebody {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-sm);
    min-width: 0;
}

.bpn-get__routeactions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-sm) var(--spacing-md);
}

.bpn-get__main {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-md);
}

.bpn-get__main--tinted {
    padding: var(--spacing-lg);
    border-radius: var(--border-radius-card);
    background: var(--color-primary-subtle);
}

.bpn-get__edition {
    display: flex;
    align-items: flex-start;
    gap: var(--spacing-md);
}

.bpn-get__cover {
    flex: none;
    width: 50px;
    height: 75px;
}

.bpn .bpn-get__label {
    color: var(--color-link);
}

.bpn-get__title {
    font-weight: var(--font-weight-medium);
    color: var(--color-text-heading);
}

.bpn-get__better,
.bpn-get__domain {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-xs);
    padding-block-start: var(--spacing-md);
    border-block-start: var(--border-divider);
}

.bpn-get__row {
    display: grid;
    grid-template-columns: auto 1fr auto;
    align-items: center;
    column-gap: var(--spacing-md);
    padding-block: var(--spacing-md);
    border-block-start: var(--border-divider);
}

/* Keeps the button from setting the height of the title line. */
.bpn-get__row > ol-button {
    margin-block: calc(-1 * var(--spacing-xs));
}

.bpn-get__row:last-child {
    padding-block-end: 0;
}

.bpn-get__detail {
    grid-column: 2 / -1;
    margin-block-start: var(--spacing-2xs);
}

.bpn-get__icon {
    display: flex;
    grid-row: 1 / span 2;
    align-self: start;
    align-items: center;
    justify-content: center;
    width: var(--control-height-large);
    height: var(--control-height-large);
    border-radius: var(--border-radius-button);
    background: var(--color-surface-sunken);
    color: var(--color-text-secondary);
}

.bpn-get__rowbody {
    flex: 1;
    min-width: 0;
}

.bpn-get__links {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: var(--spacing-3xs) var(--spacing-md);
}
</style>
