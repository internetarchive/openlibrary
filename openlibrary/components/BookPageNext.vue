<script setup>
import { computed, onMounted, provide, watch } from 'vue';

import { formatNumber, TOGGLE_PARAM } from './BookPageNext/book.js';
import CastTab from './BookPageNext/components/CastTab.vue';
import DetailsTab from './BookPageNext/components/DetailsTab.vue';
import EditionsTab from './BookPageNext/components/EditionsTab.vue';
import ForMe from './BookPageNext/components/ForMe.vue';
import HeroSection from './BookPageNext/components/HeroSection.vue';
import InsideTab from './BookPageNext/components/InsideTab.vue';
import MoreTab from './BookPageNext/components/MoreTab.vue';
import ProvTag from './BookPageNext/components/ProvTag.vue';
import ReceptionTab from './BookPageNext/components/ReceptionTab.vue';
import WaysToGet from './BookPageNext/components/WaysToGet.vue';
import { DEMO_ORDER, DEMOS } from './BookPageNext/fixtures.js';
import { createStore } from './BookPageNext/store.js';
import { D, S } from './BookPageNext/strings.js';

const props = defineProps({
    /** The page's work, e.g. "/works/OL66554W". */
    workKey: { type: String, default: '' },
    /** The edition the page was opened on, e.g. "/books/OL1M"; empty on a work page. */
    editionKey: { type: String, default: '' },
    /** The page's interface language, e.g. "es". */
    lang: { type: String, default: 'en' },
    /** Show one of the demo books ("pride", "dune", "silent") instead of the page's own. */
    demo: { type: String, default: '' },
    /** "1" for a reader who qualifies for print-disabled access. */
    printDisabled: { type: String, default: '' },
    /** Names and links for identifiers, classifications and record sources, as URL-encoded JSON. */
    catalogLabels: { type: String, default: '' }
});

// The component dev server has no page around it, so it reads the same values from its URL.
const query = new URLSearchParams(location.search);
const store = createStore({
    workKey: props.workKey || query.get('work') || '',
    editionKey: props.editionKey,
    uiLang: props.lang,
    printDisabled: !!props.printDisabled,
    catalogLabels: props.catalogLabels ? JSON.parse(decodeURIComponent(props.catalogLabels)) : {},
    demo: props.demo || query.get('demo') || (props.workKey || query.get('work') ? '' : 'pride')
});
provide('bookPage', store);

const showPrototypeBar = ['localhost', '127.0.0.1'].includes(location.hostname);

const book = computed(() => store.book);

const tabs = computed(() => {
    const b = book.value;
    if (!b) return [];
    return [
        { id: 'details', label: D.tab, show: b.editions.list.length > 0 },
        { id: 'inside', label: S.tabInside, show: true },
        { id: 'cast', label: b.cast?.tabLabel, show: !!b.cast },
        {
            id: 'editions',
            label: S.tabEditions,
            count: b.editions.total && formatNumber(b.editions.total, store.uiLang),
            show: b.editions.list.length > 0
        },
        { id: 'reception', label: S.tabReception, show: !!(b.rating?.dist || b.honours || b.reviews || b.quotes) },
        {
            id: 'more',
            label: S.tabMore,
            show: !!(b.series.length || b.recs.items.length || store.lists[b.workKey]?.items.length || b.adaptations)
        }
    ].filter(tab => tab.show);
});

const tab = computed(() => (tabs.value.some(t => t.id === store.tab) ? store.tab : tabs.value[0]?.id));

const demoOptions = [...(store.workKey ? [{ id: 'live', label: S.thisBook }] : []), ...DEMO_ORDER.map(id => ({ id, label: DEMOS[id].title }))];

function onDemoChange(event) {
    store.showDemo(event.detail.value === 'live' ? null : event.detail.value);
}

const currentPageHref = computed(() => {
    const url = new URL(location.href);
    url.searchParams.delete(TOGGLE_PARAM);
    url.searchParams.delete('demo');
    return url.pathname + url.search;
});

function onTabKey(event) {
    const ids = tabs.value.map(t => t.id);
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    store.tab = ids[(ids.indexOf(tab.value) + step + ids.length) % ids.length];
    event.currentTarget.querySelector(`[data-tab="${store.tab}"]`)?.focus();
}

watch(book, loaded => loaded && store.loadLists(), { immediate: true });

onMounted(() => {
    if (!store.demoId && store.workKey) store.loadLive();
});
</script>

<template>
    <div class="bpn">
        <div v-if="showPrototypeBar" class="bpn-ribbon">
            <span class="bpn-ribbon__name">{{ S.prototype }}</span>
            <div class="bpn-ribbon__group">
                <span>{{ S.showing }}</span>
                <ol-segmented-control size="small" :value="store.demoId || 'live'" :accessible-label="S.showing" @ol-segmented-control-change="onDemoChange">
                    <ol-segment v-for="option in demoOptions" :key="option.id" :value="option.id">{{ option.label }}</ol-segment>
                </ol-segmented-control>
            </div>
            <div class="bpn-ribbon__group">
                <span>{{ S.readerLanguage }}</span>
                <ol-segmented-control
                    size="small"
                    :value="store.lang"
                    :accessible-label="S.readerLanguage"
                    @ol-segmented-control-change="store.lang = $event.detail.value"
                >
                    <ol-segment value="en">English</ol-segment>
                    <ol-segment value="es">Español</ol-segment>
                </ol-segmented-control>
            </div>
            <div class="bpn-ribbon__group bpn-ribbon__group--end">
                <ol-toggle
                    size="small"
                    :label="S.provenance"
                    :checked="store.showSources || null"
                    @ol-toggle-change="store.showSources = $event.detail.checked"
                />
                <ol-toggle
                    size="small"
                    :label="S.notifySwitch"
                    :checked="store.showNotify || null"
                    @ol-toggle-change="store.showNotify = $event.detail.checked"
                />
                <ol-toggle size="small" :label="S.tintSwitch" :checked="store.tintOffer || null" @ol-toggle-change="store.tintOffer = $event.detail.checked" />
                <template v-if="store.showSources">
                    <ProvTag kind="catalog" />
                    <ProvTag kind="text" />
                    <ProvTag kind="sample" />
                </template>
                <a v-if="store.workKey" :href="currentPageHref">{{ S.backToCurrent }}</a>
            </div>
        </div>

        <p v-if="store.failed && !book" class="bpn-status" role="alert">{{ S.loadError }}</p>
        <p v-else-if="!book" class="bpn-status" role="status">{{ S.loading }}</p>

        <template v-else>
            <section class="bpn-top">
                <HeroSection />
                <WaysToGet />
            </section>

            <ForMe />

            <section class="bpn-tabs">
                <div class="bpn-tablist" role="tablist" :aria-label="S.sections" @keydown="onTabKey">
                    <button
                        v-for="t in tabs"
                        :id="`bpn-tab-${t.id}`"
                        :key="t.id"
                        class="bpn-tab"
                        role="tab"
                        :data-tab="t.id"
                        :aria-selected="tab === t.id"
                        :aria-controls="`bpn-panel-${t.id}`"
                        :tabindex="tab === t.id ? 0 : -1"
                        @click="store.tab = t.id"
                    >
                        {{ t.label }}
                        <span v-if="t.count" class="bpn-tab__count">{{ t.count }}</span>
                    </button>
                </div>
                <div :id="`bpn-panel-${tab}`" role="tabpanel" :aria-labelledby="`bpn-tab-${tab}`">
                    <InsideTab v-if="tab === 'inside'" :key="book.id" />
                    <CastTab v-else-if="tab === 'cast'" :key="book.id" />
                    <EditionsTab v-else-if="tab === 'editions'" />
                    <ReceptionTab v-else-if="tab === 'reception'" />
                    <MoreTab v-else-if="tab === 'more'" />
                    <DetailsTab v-else-if="tab === 'details'" />
                </div>
            </section>
        </template>
    </div>
</template>

<style>
.bpn {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-section-gap);
    box-sizing: border-box;
    max-width: calc(1240px + 2 * var(--spacing-page-gutter));
    margin-inline: auto;
    padding: var(--spacing-3xl) var(--spacing-page-gutter) var(--spacing-6xl);
    font-family: var(--font-family-body);
    font-size: var(--font-size-body-medium);
    font-weight: var(--font-weight-regular);
    line-height: var(--line-height-body);
    color: var(--color-text);
    text-align: start;
    /* A step up from the site's medium, so the small caps hold their own beside the serif figures. */
    --font-weight-overline: var(--font-weight-semibold);
}

@media (max-width: 767px) {
    .bpn {
        padding-block-start: var(--spacing-2xl);
    }
}

.bpn *,
.bpn *::before,
.bpn *::after {
    box-sizing: border-box;
}

/* :where() keeps the reset weaker than any class, so a paragraph can set its own margin. */
:where(.bpn) :where(h1, h2, h3, h4, p, ol, ul, figure, blockquote) {
    margin: 0;
    padding: 0;
}

.bpn h2,
.bpn h3,
.bpn h4 {
    font-family: var(--font-family-heading);
    font-weight: var(--font-weight-medium);
    line-height: var(--line-height-heading);
    color: var(--color-text-heading);
    text-wrap: balance;
}

.bpn h2,
.bpn .bpn-tabs h3 {
    font-family: var(--font-family-title);
    font-size: var(--font-size-title-large);
    font-weight: var(--font-weight-semibold);
}

.bpn h3 {
    font-size: var(--font-size-title-medium);
}

.bpn a {
    color: var(--color-link);
    text-decoration: none;
}

@media (hover: hover) and (pointer: fine) {
    .bpn a:hover {
        color: var(--color-link-hover);
        text-decoration: underline;
    }
}

.bpn a:focus-visible,
.bpn button:focus-visible,
.bpn input:focus-visible {
    outline: var(--focus-width) solid var(--color-focus-ring);
    outline-offset: 2px;
}

.bpn-status {
    padding: var(--spacing-5xl) var(--spacing-lg);
    text-align: center;
    color: var(--color-text-secondary);
}

.bpn-ribbon {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-sm) var(--spacing-2xl);
    padding: var(--spacing-sm) var(--spacing-lg);
    border: var(--border-card);
    border-radius: var(--border-radius-card);
    background: var(--color-surface-sunken);
    font-size: var(--font-size-body-small);
    color: var(--color-text-secondary);
}

.bpn-ribbon__name {
    font-weight: var(--font-weight-medium);
    color: var(--color-text-heading);
}

.bpn-ribbon__group {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-xs);
}

.bpn-ribbon__group--end {
    margin-inline-start: auto;
    gap: var(--spacing-sm);
}

.bpn-top {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    gap: var(--spacing-3xl) var(--spacing-4xl);
}

.bpn-section {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-lg);
}

.bpn-grid {
    display: flex;
    flex-wrap: wrap;
    align-items: stretch;
    gap: var(--spacing-xl);
}

.bpn-grid--top {
    align-items: flex-start;
}

.bpn-stack {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-xl);
}

.bpn-col {
    flex: 1 1 440px;
    min-width: 0;
}

.bpn-card {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-md);
    min-width: 0;
    padding: var(--spacing-xl) var(--spacing-2xl);
    border: var(--border-card);
    border-radius: var(--border-radius-card);
    background: var(--color-surface);
}

.bpn-card--wide {
    flex: 2 1 520px;
}

.bpn-card--narrow {
    flex: 1 1 340px;
}

.bpn-card__head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--spacing-xs) var(--spacing-md);
}

.bpn-sub {
    font-size: var(--font-size-body-small);
    color: var(--color-text-secondary);
}

.bpn-meta {
    color: var(--color-text-secondary);
}

.bpn-overline {
    font-size: var(--font-size-overline);
    font-weight: var(--font-weight-overline);
    letter-spacing: var(--letter-spacing-overline);
    text-transform: var(--text-transform-overline);
    color: var(--color-text-secondary);
}

.bpn-serif {
    font-family: var(--font-family-title);
}

.bpn-figure {
    font-family: var(--font-family-title);
    font-size: var(--font-size-title-large);
    font-weight: var(--font-weight-semibold);
    line-height: var(--line-height-tight);
    color: var(--color-text-heading);
    font-variant-numeric: tabular-nums;
}

.bpn-tag {
    display: inline-flex;
    align-items: center;
    padding: var(--spacing-3xs) var(--spacing-xs);
    border-radius: var(--border-radius-badge);
    font-size: var(--font-size-label-medium);
    font-weight: var(--font-weight-medium);
    line-height: var(--line-height-snug);
    white-space: nowrap;
}

.bpn-tag--catalog {
    color: var(--color-info-fg);
    background: var(--color-info-bg);
}

.bpn-tag--text {
    color: var(--color-success-fg);
    background: var(--color-success-bg);
}

.bpn-tag--sample {
    color: var(--color-warning-fg);
    background: var(--color-warning-bg);
}

.bpn-badge {
    display: inline-flex;
    align-items: center;
    padding: var(--spacing-3xs) var(--spacing-sm);
    border-radius: var(--border-radius-badge);
    background: var(--color-chip-neutral-bg);
    font-size: var(--font-size-body-small);
    font-weight: var(--font-weight-medium);
    color: var(--color-chip-neutral-fg);
    white-space: nowrap;
}

.bpn-badge ol-icon {
    margin-inline-end: var(--spacing-2xs);
}

.bpn-badge--ok {
    color: var(--color-success-fg);
    background: var(--color-success-bg);
}

.bpn-badge--info {
    color: var(--color-info-fg);
    background: var(--color-info-bg);
}

.bpn-badge--warn {
    color: var(--color-warning-fg);
    background: var(--color-warning-bg);
}

.bpn .bpn-rows > * {
    padding-block: var(--spacing-md);
    border-block-start: 1px solid var(--color-border-extra-subtle);
}

.bpn-link {
    padding: 0;
    border: 0;
    background: none;
    font: inherit;
    color: var(--color-link);
    text-align: start;
    cursor: pointer;
}

@media (hover: hover) and (pointer: fine) {
    .bpn-link:hover {
        color: var(--color-link-hover);
        text-decoration: underline;
    }
}

.bpn-filters {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-xs);
}

.bpn-cover {
    display: block;
    object-fit: cover;
    border-radius: var(--border-radius-thumbnail);
    background: var(--color-surface-sunken);
    box-shadow: var(--box-shadow-cover);
}

.bpn-strip {
    display: flex;
    flex: 1;
    gap: 1px;
    min-width: 0;
}

.bpn-strip__cell {
    position: relative;
    flex: 1 1 0;
    height: 18px;
    border-radius: 1px;
    background: var(--color-control-track);
    overflow: hidden;
}

.bpn-strip__cell--gap {
    margin-inline-start: var(--spacing-2xs);
}

.bpn-strip__fill {
    position: absolute;
    inset: 0;
    background: var(--color-chart-1);
}

.bpn-strip--places .bpn-strip__fill {
    background: var(--color-chart-2);
}

.bpn-tabs {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-2xl);
}

.bpn-tablist {
    display: flex;
    gap: var(--spacing-2xs) var(--spacing-2xl);
    border-block-end: 1px solid var(--color-border-subtle);
    overflow-x: auto;
}

.bpn-tab {
    display: inline-flex;
    align-items: center;
    gap: var(--spacing-xs);
    margin-block-end: -1px;
    padding: var(--spacing-md) var(--spacing-3xs);
    border: 0;
    border-block-end: var(--border-width-heavy) solid transparent;
    background: none;
    font-family: var(--font-family-button);
    font-size: var(--font-size-body-xlarge);
    font-weight: var(--font-weight-medium);
    color: var(--color-text);
    white-space: nowrap;
    cursor: pointer;
}

.bpn-tab__count {
    font-size: var(--font-size-body-medium);
    font-weight: var(--font-weight-regular);
    color: var(--color-text-secondary);
}

@media (max-width: 600px) {
    .bpn-tab {
        font-size: var(--font-size-body-large);
    }
}

.bpn-tab[aria-selected='true'] {
    border-block-end-color: var(--color-primary);
    color: var(--color-link);
}

@media (hover: hover) and (pointer: fine) {
    .bpn-tab:hover {
        color: var(--color-text-heading);
    }
}

.bpn-scroll {
    overflow-x: auto;
}

.bpn-visually-hidden {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
}
</style>
