<script setup>
import { computed, inject } from 'vue';

import { coverUrl, formatNumber, isReadable, languageName, readerHref } from '../book.js';
import { DEMO_ES } from '../fixtures.js';
import { F, S } from '../strings.js';
import ProvTag from './ProvTag.vue';

const store = inject('bookPage');
const book = computed(() => store.book);
const edition = computed(() => store.edition);
const canRead = computed(() => !!edition.value && isReadable(edition.value));
const num = n => formatNumber(n, store.uiLang);

const picked = computed(() => store.pickedEdition !== null);
const routed = computed(() => !picked.value && store.routedEdition !== null);
// The demo books carry hand-written Spanish for the language-routing story.
const authoredRoute = computed(() => book.value.route[store.readerMarc] || null);
const spanishDemo = computed(() => !!authoredRoute.value && store.readerMarc === 'spa');

const label = computed(() => {
    if (picked.value) return S.yourEdition;
    if (routed.value) return spanishDemo.value ? DEMO_ES.edition : S.languageEdition;
    return S.bestEdition;
});

const why = computed(() => {
    if (picked.value) return S.whyPicked;
    if (routed.value) return S.whyLanguage;
    return book.value.bestWhy;
});

const title = computed(() => {
    const e = edition.value;
    if (e.publisher && e.year) return F.editionTitle(e.publisher, e.year);
    return e.publisher || (e.year ? String(e.year) : e.title);
});

const meta = computed(() => {
    const e = edition.value;
    return [e.langName, e.format, e.pages ? F.pages(e.pages, num(e.pages)) : '', e.editionName].filter(Boolean).join(' · ');
});

const cannotWhy = computed(() => ({ pd: S.cannotPd, wait: S.cannotWait, none: S.cannotNone })[edition.value.avail]);
const notified = computed(() => !!store.notified[book.value.id]);

const route = computed(() => {
    const code = store.readerMarc;
    const best = store.editions[book.value.best];
    if (code === 'eng' || !best || best.lang === code) return null;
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
        cta: hasReadable
            ? spanishDemo.value
                ? DEMO_ES.seeEditions
                : F.routeCta(language)
            : notified.value
              ? spanishDemo.value
                  ? DEMO_ES.notified
                  : S.notifyOn
              : authored?.cta || S.notify
    };
});

const listen = computed(() => {
    const l = book.value.listen;
    if (!l) return null;
    return { ...l, href: l.href || (canRead.value ? readerHref(edition.value.ocaid) : null) };
});

const library = computed(() => (book.value.libs.length ? book.value.libs[store.library % book.value.libs.length] : null));

const shopQuery = computed(() => encodeURIComponent(edition.value?.isbn || `${book.value.title} ${book.value.author}`));
const shops = computed(() => [
    { name: 'Bookshop.org', href: `https://bookshop.org/search?keywords=${shopQuery.value}` },
    { name: 'Better World Books', href: `https://www.betterworldbooks.com/search/results?q=${shopQuery.value}` },
    { name: 'Amazon', href: `https://www.amazon.com/s?k=${shopQuery.value}` }
]);
const worldcatHref = computed(() => `https://search.worldcat.org/search?q=${shopQuery.value}`);

function showLanguage(code) {
    store.showEditions({ lang: store.editions.some(e => e.lang === code) ? code : 'all' });
}
</script>

<template>
    <aside class="bpn-get" :aria-label="S.waysToGet">
        <h2>{{ S.waysToGet }}</h2>

        <div v-if="route" class="bpn-get__route">
            <ol-icon name="globe" />
            <div class="bpn-get__routebody">
                <span :lang="spanishDemo ? 'es' : null">{{ route.text }}</span>
                <div class="bpn-get__routeactions">
                    <ol-button v-if="route.hasReadable" size="small" @click="store.showEditions({ lang: store.readerMarc })">
                        <span :lang="spanishDemo ? 'es' : null">{{ route.cta }}</span>
                    </ol-button>
                    <ol-toggle
                        v-else
                        variant="button"
                        size="small"
                        :label="route.cta"
                        :checked="notified || null"
                        @ol-toggle-change="store.notified[book.id] = $event.detail.checked"
                    />
                    <span v-if="route.alt" class="bpn-sub">{{ route.alt }}</span>
                </div>
            </div>
        </div>

        <p v-if="!edition" class="bpn-sub">{{ S.noEditions }}</p>
        <div v-else class="bpn-get__main">
            <div class="bpn-get__edition">
                <img v-if="edition.cover" class="bpn-cover bpn-get__cover" :src="coverUrl(edition.cover, 'S')" alt="" />
                <div>
                    <div class="bpn-overline bpn-get__label">{{ label }}</div>
                    <div class="bpn-get__title">{{ title }}</div>
                    <div class="bpn-sub">{{ meta }}</div>
                </div>
            </div>
            <p class="bpn-get__why">{{ why }} <button class="bpn-link" @click="store.showEditions()">{{ S.changeEdition }}</button></p>
            <template v-if="canRead">
                <ol-button variant="primary" size="large" full-width :href="readerHref(edition.ocaid)">
                    <!-- A slot of the ol-button element, which v-slot cannot target. -->
                    <!-- eslint-disable-next-line vue/no-deprecated-slot-attribute -->
                    <ol-icon slot="icon-start" name="book-open" />
                    {{ edition.avail === 'read' ? S.readFree : S.borrow }}
                </ol-button>
                <span class="bpn-sub bpn-get__center">{{ edition.avail === 'read' ? S.readSub : S.borrowSub }}</span>
            </template>
            <template v-else>
                <p class="bpn-get__why">{{ cannotWhy }}</p>
                <ol-toggle
                    variant="button"
                    :label="notified ? S.notifyOn : S.notify"
                    :checked="notified || null"
                    @ol-toggle-change="store.notified[book.id] = $event.detail.checked"
                />
                <span class="bpn-sub bpn-get__center" :class="{ 'bpn-get__ok': notified }">{{ notified ? S.notifyOnNote : S.notifyOffNote }}</span>
            </template>
        </div>

        <div class="bpn-get__routes">
            <div v-if="listen" class="bpn-get__row">
                <span class="bpn-get__icon"><ol-icon name="headphones" /></span>
                <div class="bpn-get__rowbody">
                    <div class="bpn-get__rowhead">
                        <span class="bpn-get__title">{{ listen.title }}</span>
                        <ProvTag :kind="listen.tag" />
                    </div>
                    <div class="bpn-sub">{{ listen.detail }}</div>
                </div>
                <ol-button v-if="listen.href" :href="listen.href">{{ listen.action }}</ol-button>
            </div>

            <div v-if="library" class="bpn-get__row">
                <span class="bpn-get__icon"><ol-icon name="landmark" /></span>
                <div class="bpn-get__rowbody">
                    <div class="bpn-get__rowhead">
                        <span class="bpn-get__title">{{ library.name }}</span>
                        <ProvTag kind="sample" />
                    </div>
                    <div class="bpn-sub">{{ library.detail }}</div>
                </div>
                <ol-button @click="store.library += 1">{{ S.changeLibrary }}</ol-button>
            </div>
            <div v-else class="bpn-get__row">
                <span class="bpn-get__icon"><ol-icon name="landmark" /></span>
                <div class="bpn-get__rowbody">
                    <span class="bpn-get__title">{{ S.findInLibrary }}</span>
                    <div class="bpn-sub">{{ S.findInLibraryDetail }}</div>
                </div>
                <ol-button :href="worldcatHref">{{ S.searchAction }}</ol-button>
            </div>

            <div v-if="!store.owned[book.id]" class="bpn-get__row">
                <span class="bpn-get__icon"><ol-icon name="store" /></span>
                <div class="bpn-get__rowbody">
                    <span class="bpn-get__title">{{ S.buy }}</span>
                    <div class="bpn-get__links">
                        <a v-for="shop in shops" :key="shop.name" :href="shop.href">{{ shop.name }}</a>
                    </div>
                </div>
            </div>

            <div v-if="book.langs.length" class="bpn-get__row">
                <span class="bpn-get__icon"><ol-icon name="globe" /></span>
                <div class="bpn-get__rowbody">
                    <div class="bpn-get__rowhead">
                        <span class="bpn-get__title">{{ S.otherLanguages }}</span>
                        <ProvTag kind="catalog" />
                    </div>
                    <div class="bpn-get__links">
                        <button v-for="l in book.langs" :key="l.code" class="bpn-link" @click="showLanguage(l.code)">
                            {{ l.name }} <span class="bpn-sub">{{ num(l.count) }}</span>
                        </button>
                        <span v-if="book.moreLangs" class="bpn-sub">{{ F.andMore(book.moreLangs, num(book.moreLangs)) }}</span>
                    </div>
                </div>
            </div>
        </div>
    </aside>
</template>

<style>
.bpn-get {
    display: flex;
    flex: 1 1 320px;
    flex-direction: column;
    gap: var(--spacing-md);
    max-width: 400px;
    padding: var(--spacing-xl);
    border: var(--border-card);
    border-radius: var(--border-radius-card);
    background: var(--color-surface);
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

.bpn-get__why {
    color: var(--color-text-secondary);
}

.bpn-get__center {
    text-align: center;
}

.bpn .bpn-get__ok {
    color: var(--color-success-fg);
}

.bpn-get__row {
    display: flex;
    align-items: flex-start;
    gap: var(--spacing-md);
    padding-block: var(--spacing-md);
    border-block-start: var(--border-divider);
}

.bpn-get__row:last-child {
    padding-block-end: 0;
}

.bpn-get__icon {
    display: flex;
    flex: none;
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

.bpn-get__rowhead {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-sm);
}

.bpn-get__links {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: var(--spacing-3xs) var(--spacing-md);
}
</style>
