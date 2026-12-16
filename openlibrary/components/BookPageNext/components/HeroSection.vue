<script setup>
import { computed, inject, watch } from 'vue';

import { coverUrl, formatNumber } from '../book.js';
import { F, S } from '../strings.js';
import ProvTag from './ProvTag.vue';
import TagRow from './TagRow.vue';

const store = inject('bookPage');
const book = computed(() => store.book);
const reading = computed(() => store.reading[book.value.workKey]);
const userKey = document.body.dataset.userKey || null;

watch(
    () => book.value.workKey,
    workKey => {
        if (userKey) store.loadReading(workKey);
    },
    { immediate: true }
);
const num = n => formatNumber(n, store.uiLang);

const authorHref = computed(() =>
    book.value.authorKey ? `/authors/${book.value.authorKey}` : `/search?q=${encodeURIComponent(`author:"${book.value.author}"`)}`
);

/** Smaller reader counts make a book look unloved, so they are left out. */
const MIN_READERS = 20;

const counts = computed(() => {
    const c = book.value.counts;
    if (!c) return [];
    return [
        { n: c.want, words: F.wantCount },
        { n: c.reading, words: F.readingCount },
        { n: c.read, words: F.readCount }
    ]
        .filter(({ n }) => n >= MIN_READERS)
        .map(({ n, words }) => ({ ...words(n), value: num(n) }));
});

const facts = computed(() => {
    const b = book.value;
    const facts = [];
    if (b.level?.lexile) facts.push({ k: S.factLevel, v: `${b.level.lexile}L`, sub: S.factLexile });
    if (b.level?.time) facts.push({ k: S.factTime, v: b.level.time, sub: b.level.timeNote });
    if (b.pages) facts.push({ k: S.factLength, v: F.pages(b.pages, num(b.pages)), sub: S.factMedian });
    if (b.editions.total) facts.push({ k: S.factEditions, v: num(b.editions.total), sub: F.inLanguages(b.editions.nlang, num(b.editions.nlang)) });
    return facts;
});

const subjectHref = name => `/subjects/${encodeURIComponent(name.toLowerCase().replace(/[\s,/]+/g, '_'))}`;
</script>

<template>
    <div class="bpn-hero__aside">
        <img v-if="store.cover" class="bpn-cover bpn-hero__cover" :src="coverUrl(store.cover, 'L')" :alt="F.coverAlt(book.title)" />
        <ol-shelf-button
            variant="split"
            :work-key="book.workKey"
            :edition-key="store.edition?.key"
            :book-title="book.title"
            :user-key="userKey"
            :pending.attr="userKey && !reading ? '' : null"
            :shelf.attr="reading?.shelf"
            :rating.attr="reading?.rating"
            :read-date="reading?.readDate"
            :event-id="reading?.eventId"
            @ol-book-state-change="store.setReading($event.detail)"
            @ol-book-check-in="store.setCheckIn($event.detail)"
        />
        <ol-button full-width @click="store.toggle('owned', book.id)">
            <!-- A slot of the ol-button element, which v-slot cannot target. -->
            <!-- eslint-disable-next-line vue/no-deprecated-slot-attribute -->
            <ol-icon slot="icon-start" :name="store.owned[book.id] ? 'check' : 'house'" />
            {{ store.owned[book.id] ? S.youOwn : S.iOwn }}
        </ol-button>
        <p v-if="store.owned[book.id]" class="bpn-sub">{{ S.ownNote }}</p>
        <ol-book-lists v-if="userKey" :seed-keys="JSON.stringify(store.seeds)" />
    </div>

    <div class="bpn-hero">
        <div class="bpn-hero__identity">
            <div v-if="book.kindLine || book.series.length" class="bpn-hero__kind">
                <span v-if="book.kindLine" class="bpn-overline">{{ book.kindLine }}</span>
                <button v-for="s in book.series" :key="s.name" class="bpn-series" @click="store.tab = 'more'">
                    {{ F.seriesPlace(s.name, s.pos, s.total && num(s.total)) }}
                </button>
            </div>

            <div>
                <h1 class="bpn-hero__title">{{ book.title }}</h1>
                <p v-if="book.author" class="bpn-hero__byline">
                    {{ F.byAuthor.before }}<a :href="authorHref">{{ book.author }}</a>{{ F.byAuthor.after }}
                    <span class="bpn-hero__dates">
                        <template v-if="book.authorYears">({{ book.authorYears }})</template>
                        <template v-if="book.year"> · {{ F.firstPublished(book.year) }}</template>
                    </span>
                </p>
            </div>

            <div v-if="book.rating || counts.length" class="bpn-hero__social">
                <span v-if="book.rating" class="bpn-hero__rating">
                    <span class="bpn-stars" role="img" :aria-label="F.rated(book.rating.avg)">
                        <span class="bpn-stars__row">
                            <ol-icon v-for="n in 5" :key="n" name="star" size="sm" filled />
                        </span>
                        <span class="bpn-stars__row bpn-stars__row--on" :style="{ width: `${(book.rating.avg / 5) * 100}%` }">
                            <ol-icon v-for="n in 5" :key="n" name="star" size="sm" filled />
                        </span>
                    </span>
                    <strong>{{ book.rating.avg.toFixed(2) }}</strong>
                    <span class="bpn-hero__muted">{{ F.fromRatings(book.rating.count, num(book.rating.count)) }}</span>
                    <ProvTag kind="catalog" />
                </span>
                <span v-if="counts.length" class="bpn-hero__counts">
                    <span v-for="(c, i) in counts" :key="i"> {{ c.before }}<strong>{{ c.value }}</strong>{{ c.after }} </span>
                    <ProvTag v-if="!book.rating" kind="catalog" />
                </span>
            </div>
        </div>

        <div v-if="book.summary" class="bpn-hero__summary">
            <ol-read-more v-if="book.summary.text.length > 700" background-color="var(--color-surface-sunken)" :more-text="S.showMore" :less-text="S.showLess">
                <p class="bpn-hero__lede">{{ book.summary.text }}</p>
            </ol-read-more>
            <p v-else class="bpn-hero__lede">{{ book.summary.text }}</p>
            <div v-if="book.summary.tag === 'sample' || store.showSources" class="bpn-hero__note">
                <ProvTag :kind="book.summary.tag" />
                <span class="bpn-sub">{{ book.summary.tag === 'sample' ? S.summarySample : S.summaryCatalog }}</span>
            </div>
        </div>

        <div v-if="book.badges.length || book.tagGroups.length" class="bpn-hero__tags">
            <TagRow v-if="book.badges.length" :label="S.awards" :items="book.badges" icon="star" />
            <TagRow
                v-for="group in book.tagGroups"
                :key="group.label"
                :label="group.label"
                :items="group.items"
                :href-for="book.tagsTag === 'catalog' ? subjectHref : null"
            />
            <div v-if="book.tagGroups.length && store.showSources" class="bpn-hero__note">
                <ProvTag :kind="book.tagsTag" />
            </div>
        </div>

        <dl v-if="facts.length" class="bpn-facts">
            <div v-for="fact in facts" :key="fact.k" class="bpn-facts__item">
                <dt class="bpn-overline">{{ fact.k }}</dt>
                <dd class="bpn-figure">{{ fact.v }}</dd>
                <dd class="bpn-sub">{{ fact.sub }}</dd>
            </div>
        </dl>
    </div>
</template>

<style>
.bpn-hero__aside {
    display: flex;
    flex: none;
    width: clamp(180px, 17vw, 216px);
    flex-direction: column;
    gap: var(--spacing-sm);
}

.bpn-hero__cover {
    width: 100%;
    height: auto;
    min-height: 120px;
    margin-block-end: var(--spacing-xs);
}

.bpn-hero {
    display: flex;
    flex: 999 1 320px;
    flex-direction: column;
    gap: var(--spacing-2xl);
    min-width: 0;
}

.bpn-hero__identity {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-md);
}

.bpn-hero__kind {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-2xs) var(--spacing-xs);
    margin-block-end: calc(var(--spacing-2xs) - var(--spacing-md));
}

.bpn-hero__kind .bpn-overline {
    margin-inline-end: var(--spacing-2xs);
}

.bpn-series {
    max-width: 100%;
    padding: var(--spacing-3xs) var(--spacing-sm);
    border: 0;
    border-radius: var(--border-radius-badge);
    background: color-mix(in srgb, var(--ink-overlay) 9%, transparent);
    font-family: var(--font-family-button);
    font-size: var(--font-size-label-large);
    font-weight: var(--font-weight-medium);
    line-height: var(--line-height-snug);
    color: var(--color-text);
    text-align: start;
    overflow-wrap: anywhere;
    cursor: pointer;
}

@media (hover: hover) and (pointer: fine) {
    .bpn-series:hover {
        background: color-mix(in srgb, var(--ink-overlay) 14%, transparent);
    }
}

.bpn .bpn-hero__title {
    font-family: var(--font-family-title);
    font-size: var(--font-size-headline-large);
    font-weight: var(--font-weight-semibold);
    line-height: var(--line-height-display);
    color: var(--color-text-heading);
    text-wrap: balance;
}

.bpn-hero__byline {
    margin-block-start: var(--spacing-2xs);
    font-size: var(--font-size-body-large);
}

.bpn-hero__dates,
.bpn-hero__counts,
.bpn-hero__muted {
    color: var(--color-text-secondary);
}

.bpn-hero__social,
.bpn-hero__counts {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-xs) var(--spacing-xl);
}

.bpn-hero__social strong {
    font-weight: var(--font-weight-medium);
    color: var(--color-text-heading);
}

.bpn-hero__rating {
    display: inline-flex;
    align-items: center;
    gap: var(--spacing-sm);
}

.bpn-stars {
    position: relative;
    display: inline-flex;
    color: var(--color-neutral-object);
}

.bpn-stars__row {
    display: inline-flex;
}

.bpn-stars__row--on {
    position: absolute;
    inset-block: 0;
    inset-inline-start: 0;
    overflow: hidden;
    color: var(--color-warning-object);
}

.bpn-hero__summary,
.bpn-hero__tags {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-sm);
}

.bpn-hero__lede {
    max-width: 64ch;
    font-size: var(--font-size-body-medium);
    line-height: var(--line-height-normal);
    white-space: pre-line;
    text-wrap: pretty;
}

.bpn-hero__note {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-sm);
}

.bpn .bpn-facts {
    display: flex;
    flex-wrap: wrap;
    gap: var(--spacing-md) var(--spacing-xl);
    margin: 0;
    padding-block: var(--spacing-md);
    border-block: var(--border-divider);
}

.bpn-facts__item {
    display: flex;
    flex: 1 1 auto;
    flex-direction: column;
    gap: var(--spacing-3xs);
}

.bpn-facts .bpn-figure {
    font-size: var(--font-size-title-medium);
    white-space: nowrap;
}

/* Too narrow for four across, so pair them up and keep the columns aligned. */
@media (max-width: 1100px) {
    .bpn .bpn-facts {
        display: grid;
        grid-template-columns: 1fr 1fr;
    }
}

.bpn-facts__item dd {
    margin: 0;
}
</style>
