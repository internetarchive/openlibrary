<script setup>
import { computed, inject } from 'vue';

import { canOpen, coverUrl, formatNumber, isReadable, siteFor } from '../book.js';
import { AVAIL, F, S, TRAITS } from '../strings.js';
import EditionAccess from './EditionAccess.vue';
import NotifyMe from './NotifyMe.vue';
import ProvTag from './ProvTag.vue';

const TIMELINE_LIMIT = 60;
const LANGUAGE_LIMIT = 8;
const READABLE = 'readable';

const store = inject('bookPage');
const book = computed(() => store.book);
const info = computed(() => book.value.editions);
const filter = computed(() => store.filter);
const num = n => formatNumber(n, store.uiLang);
const traitName = trait => TRAITS[trait] || trait;

const heading = computed(() => {
    const { total, nlang, since } = info.value;
    return since ? F.editionsHeading(num(total), num(nlang), since) : F.editionsHeadingNoYear(num(total), num(nlang));
});

const languages = computed(() => {
    const counts = new Map();
    for (const e of store.editions) {
        counts.set(e.lang, { code: e.lang, name: e.langName, n: (counts.get(e.lang)?.n || 0) + 1 });
    }
    return [...counts.values()].sort((a, b) => b.n - a.n).slice(0, LANGUAGE_LIMIT);
});

const traits = computed(() => [...new Set(store.editions.flatMap(e => e.traits))]);

const decades = computed(() => {
    const max = Math.max(1, ...info.value.decades.map(([, n]) => n));
    return info.value.decades.map(([decade, n]) => ({
        decade,
        n,
        height: 6 + 84 * Math.sqrt(n / max),
        listed: store.editions.some(e => e.year && Math.floor(e.year / 10) * 10 === decade)
    }));
});

const filtered = computed(() =>
    store.editions.filter(
        e =>
            (filter.value.lang === 'all' || e.lang === filter.value.lang) &&
            (filter.value.trait === 'all' || (filter.value.trait === READABLE ? isReadable(e) : e.traits.includes(filter.value.trait))) &&
            (filter.value.decade === null || (e.year && Math.floor(e.year / 10) * 10 === filter.value.decade))
    )
);

const shown = computed(() => (filter.value.view === 'timeline' ? filtered.value.slice(0, TIMELINE_LIMIT) : filtered.value));

const picked = computed(() => {
    const rows = filtered.value;
    return rows.find(e => e.idx === filter.value.selected) || rows.find(e => e.idx === store.edition?.idx) || rows[0] || null;
});

const pickedMeta = computed(() => {
    const e = picked.value;
    return [e.langName, e.format, e.pages ? F.pages(e.pages, num(e.pages)) : '', e.editionName].filter(Boolean).join(' · ');
});

const reasons = computed(() => {
    const e = picked.value;
    const inLanguage = e.lang === store.readerMarc;
    const access = isReadable(e) ? S.readableNow : { listen: S.listenNow, wait: S.onLoanNow }[e.avail] || S.libraryOnly;
    return [
        { text: inLanguage ? S.inYourLanguage : F.inLanguage(e.langName), good: inLanguage },
        e.ocaid && !e.partner ? { text: S.scannedYes, good: true } : null,
        { text: access, good: canOpen(e) }
    ].filter(Boolean);
});

const isMine = computed(() => picked.value.idx === store.edition?.idx);
const site = computed(() => siteFor({ demo: book.value.demo }));
const worldcatHref = computed(
    () => `https://search.worldcat.org/search?q=${encodeURIComponent(picked.value.isbn || `${picked.value.title} ${book.value.author}`)}`
);

function setFilter(key, value) {
    filter.value[key] = value;
    filter.value.selected = null;
}
</script>

<template>
    <div class="bpn-card">
        <div class="bpn-card__head">
            <div>
                <h3>{{ heading }}</h3>
                <span class="bpn-sub">
                    <template v-if="info.scanned !== null">{{ F.scannedCount(num(info.scanned)) }}{{ ' ' }}</template>{{ S.selectDecade }}
                </span>
            </div>
            <ProvTag kind="catalog" />
        </div>

        <div class="bpn-scroll">
            <div class="bpn-ed__decades">
                <button
                    v-for="d in decades"
                    :key="d.decade"
                    class="bpn-ed__decade"
                    :class="{ 'bpn-ed__decade--on': filter.decade === d.decade, 'bpn-ed__decade--listed': d.listed }"
                    :aria-pressed="filter.decade === d.decade"
                    :aria-label="F.decadeEditions(d.decade, d.n, num(d.n))"
                    @click="setFilter('decade', filter.decade === d.decade ? null : d.decade)"
                >
                    <span class="bpn-ed__decadecount">{{ num(d.n) }}</span>
                    <span class="bpn-ed__decadebar" :style="{ height: `${d.height}px` }" />
                    <span class="bpn-ed__decadelabel">{{ F.decade(d.decade) }}</span>
                </button>
            </div>
        </div>
        <span class="bpn-sub">{{ info.note }} {{ S.chartNote }}</span>

        <div class="bpn-ed__filters">
            <ol-chip-group>
                <ol-chip
                    v-for="l in languages"
                    :key="l.code"
                    size="small"
                    :selected="filter.lang === l.code || null"
                    @ol-chip-select="setFilter('lang', $event.detail.selected ? l.code : 'all')"
                    >{{ l.name }}</ol-chip
                >
            </ol-chip-group>
            <ol-chip-group>
                <ol-chip
                    size="small"
                    :selected="filter.trait === READABLE || null"
                    @ol-chip-select="setFilter('trait', $event.detail.selected ? READABLE : 'all')"
                    >{{ S.readableHere }}</ol-chip
                >
                <ol-chip
                    v-for="t in traits"
                    :key="t"
                    size="small"
                    :selected="filter.trait === t || null"
                    @ol-chip-select="setFilter('trait', $event.detail.selected ? t : 'all')"
                    >{{ traitName(t) }}</ol-chip
                >
            </ol-chip-group>
            <div class="bpn-card__head">
                <span class="bpn-sub">
                    {{ F.shown(num(shown.length), num(store.editions.length)) }}{{ ' ' }}<template v-if="info.handPicked">{{ S.handPicked }}{{ ' ' }}</template>
                    <button class="bpn-link" @click="store.resetFilter()">{{ S.clearFilters }}</button>
                </span>
                <ol-segmented-control
                    size="small"
                    :value="filter.view"
                    :accessible-label="S.view"
                    @ol-segmented-control-change="filter.view = $event.detail.value"
                >
                    <ol-segment value="timeline">{{ S.timeline }}</ol-segment>
                    <ol-segment value="table">{{ S.table }}</ol-segment>
                </ol-segmented-control>
            </div>
        </div>

        <p v-if="!picked" class="bpn-ed__none">{{ S.noMatches }} <button class="bpn-link" @click="store.resetFilter()">{{ S.clearFilters }}</button></p>

        <template v-else>
            <div v-if="filter.view === 'timeline'" class="bpn-scroll">
                <div class="bpn-ed__timeline">
                    <button v-for="e in shown" :key="e.key" class="bpn-ed__card" :aria-pressed="e.idx === picked.idx" @click="filter.selected = e.idx">
                        <img v-if="e.cover" class="bpn-cover bpn-ed__cover" :src="coverUrl(e.cover)" alt="" loading="lazy" />
                        <span v-else class="bpn-cover bpn-ed__cover bpn-ed__cover--blank bpn-serif">{{ e.title }}</span>
                        <span class="bpn-ed__rail" :class="{ 'bpn-ed__rail--ok': canOpen(e) }" aria-hidden="true"><span /></span>
                        <span class="bpn-ed__year">{{ e.year || S.undated }}</span>
                        <span class="bpn-ed__publisher bpn-sub">{{ e.publisher }}</span>
                        <span v-if="e.lang !== 'und'">{{ e.langName }}</span>
                        <span v-if="canOpen(e)" class="bpn-badge bpn-badge--ok">{{ AVAIL[e.avail] }}</span>
                    </button>
                </div>
            </div>

            <div v-else class="bpn-scroll bpn-ed__tablewrap">
                <table class="bpn-ed__table">
                    <thead>
                        <tr>
                            <th scope="col">{{ S.colYear }}</th>
                            <th scope="col">{{ S.colTitle }}</th>
                            <th scope="col">{{ S.colPublisher }}</th>
                            <th scope="col">{{ S.colLanguage }}</th>
                            <th scope="col">{{ S.colFormat }}</th>
                            <th scope="col">{{ S.colPages }}</th>
                            <th scope="col">{{ S.colAccess }}</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr v-for="e in shown" :key="e.key" :class="{ 'bpn-ed__row--on': e.idx === picked.idx }">
                            <td>{{ e.year || S.undated }}</td>
                            <th scope="row">
                                <button class="bpn-link" :aria-pressed="e.idx === picked.idx" @click="filter.selected = e.idx">{{ e.title }}</button>
                            </th>
                            <td>{{ e.publisher }}</td>
                            <td>{{ e.langName }}</td>
                            <td>{{ e.format || S.notRecorded }}</td>
                            <td>{{ e.pages || S.notRecorded }}</td>
                            <td>
                                <span v-if="AVAIL[e.avail]" class="bpn-badge" :class="{ 'bpn-badge--ok': canOpen(e) }">{{ AVAIL[e.avail] }}</span>
                            </td>
                        </tr>
                    </tbody>
                </table>
            </div>

            <div class="bpn-ed__detail">
                <img v-if="picked.cover" class="bpn-cover bpn-ed__detailcover" :src="coverUrl(picked.cover)" :alt="F.editionCoverAlt(picked.year || '')" />
                <div class="bpn-ed__detailbody">
                    <div>
                        <div class="bpn-overline">{{ [picked.year, picked.publisher].filter(Boolean).join(' · ') }}</div>
                        <h4 class="bpn-serif bpn-ed__detailtitle">{{ picked.title }}</h4>
                        <div class="bpn-sub">{{ pickedMeta }}</div>
                    </div>
                    <div v-if="picked.traits.length" class="bpn-filters">
                        <span v-for="t in picked.traits" :key="t" class="bpn-badge">{{ traitName(t) }}</span>
                        <ProvTag kind="catalog" />
                    </div>
                    <ul class="bpn-ed__reasons">
                        <li v-for="reason in reasons" :key="reason.text" :class="{ 'bpn-ed__reason--good': reason.good }">
                            <ol-icon :name="reason.good ? 'check' : 'minus'" size="sm" :label="reason.good ? S.yes : S.no" />{{ reason.text }}
                        </li>
                    </ul>
                    <div class="bpn-ed__links">
                        <a :href="`${site}/books/${picked.key}`">{{ S.editionRecord }}</a>
                        <a :href="`${site}/books/${picked.key}/edit`" rel="nofollow">{{ S.editEdition }}</a>
                    </div>
                </div>
                <div class="bpn-ed__actions">
                    <EditionAccess v-if="canOpen(picked) || (picked.ocaid && picked.avail !== 'pd')" :edition="picked" />
                    <ol-button v-else full-width :href="worldcatHref">{{ S.findInLibrary }}</ol-button>
                    <NotifyMe v-if="!canOpen(picked)" />
                    <span v-if="isMine" class="bpn-badge bpn-badge--ok bpn-ed__mine"><ol-icon name="check" size="sm" />{{ S.isMine }}</span>
                    <ol-button v-else full-width @click="store.myEdition[book.id] = picked.idx">{{ S.makeMine }}</ol-button>
                    <span class="bpn-sub bpn-access__note">{{ S.mineNote }}</span>
                </div>
            </div>
        </template>

        <a class="bpn-ed__add" :href="`${site}/books/add?work=${book.workKey}`" rel="nofollow">{{ S.addEdition }}</a>
    </div>
</template>

<style>
.bpn-ed__links {
    display: flex;
    flex-wrap: wrap;
    gap: var(--spacing-3xs) var(--spacing-lg);
}

.bpn-ed__add {
    align-self: flex-start;
}

.bpn-ed__decades {
    display: flex;
    align-items: flex-end;
    gap: var(--spacing-2xs);
    min-width: 560px;
}

.bpn-ed__decade {
    display: flex;
    flex: 1 1 0;
    flex-direction: column;
    align-items: center;
    justify-content: flex-end;
    gap: var(--spacing-3xs);
    min-width: 24px;
    height: 136px;
    padding: 0;
    border: 0;
    background: none;
    font-family: inherit;
    font-size: var(--font-size-label-small);
    color: var(--color-text-secondary);
    cursor: pointer;
}

.bpn-ed__decadebar {
    display: block;
    width: 100%;
    border-radius: var(--border-radius-xs) var(--border-radius-xs) 0 0;
    background: var(--color-info-border);
}

.bpn-ed__decade--listed .bpn-ed__decadebar {
    background: var(--color-publishing-history-bar);
}

.bpn-ed__decade--on .bpn-ed__decadebar {
    background: var(--color-primary-active);
}

.bpn-ed__decadelabel {
    width: 100%;
    padding-block-start: var(--spacing-3xs);
    border-block-start: 1px solid var(--color-border-muted);
    text-align: center;
}

.bpn-ed__decade--on .bpn-ed__decadelabel {
    color: var(--color-link);
}

@media (hover: hover) and (pointer: fine) {
    .bpn-ed__decade:hover {
        background: var(--color-hover-overlay);
    }
}

.bpn-ed__filters {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-sm);
    padding-block-start: var(--spacing-lg);
    border-block-start: var(--border-divider);
}

.bpn-ed__none {
    padding: var(--spacing-2xl);
    border-radius: var(--border-radius-card);
    background: var(--color-surface-sunken);
    text-align: center;
}

.bpn-ed__timeline {
    display: flex;
    align-items: flex-start;
    gap: var(--spacing-xs);
    width: max-content;
    padding-block-end: var(--spacing-xs);
}

.bpn-ed__card {
    display: flex;
    flex: none;
    flex-direction: column;
    align-items: center;
    gap: var(--spacing-xs);
    width: 132px;
    padding: var(--spacing-sm);
    border: var(--border-width-thick) solid transparent;
    border-radius: var(--border-radius-card);
    background: none;
    font: inherit;
    color: inherit;
    cursor: pointer;
}

.bpn-ed__card[aria-pressed='true'] {
    border-color: var(--color-control-selected-border);
    background: var(--color-control-selected-bg);
}

@media (hover: hover) and (pointer: fine) {
    .bpn-ed__card:hover {
        background: var(--color-hover-overlay);
    }

    .bpn-ed__card[aria-pressed='true']:hover {
        background: var(--color-control-selected-bg-hover);
    }
}

.bpn-ed__cover {
    width: 96px;
    height: 144px;
}

.bpn-ed__cover--blank {
    display: flex;
    align-items: center;
    justify-content: center;
    padding: var(--spacing-sm);
    overflow: hidden;
    font-size: var(--font-size-body-small);
    line-height: var(--line-height-snug);
    color: var(--color-text-secondary);
    text-align: center;
}

.bpn-ed__rail {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 100%;
    height: 12px;
    background: linear-gradient(var(--color-border-muted), var(--color-border-muted)) center / 100% 2px no-repeat;
}

.bpn-ed__rail span {
    width: 12px;
    height: 12px;
    border: var(--border-width-thick) solid var(--color-surface);
    border-radius: var(--border-radius-circle);
    background: var(--color-neutral-object);
}

.bpn-ed__rail--ok span {
    background: var(--color-success-object);
}

.bpn-ed__year {
    font-size: var(--font-size-body-xlarge);
    font-weight: var(--font-weight-medium);
    line-height: var(--line-height-tight);
    color: var(--color-text-heading);
    font-variant-numeric: tabular-nums;
}

.bpn-ed__publisher {
    min-height: 2.7em;
    line-height: var(--line-height-snug);
    text-align: center;
}

.bpn-ed__tablewrap {
    border: var(--border-table);
    border-radius: var(--border-radius-card);
}

.bpn-ed__table {
    width: 100%;
    min-width: 760px;
    border-collapse: collapse;
    line-height: var(--line-height-table);
}

.bpn-ed__table th,
.bpn-ed__table td {
    padding: var(--spacing-sm) var(--spacing-md);
    border-block-end: 1px solid var(--color-border-extra-subtle);
    font-weight: var(--font-weight-regular);
    text-align: start;
    vertical-align: middle;
}

.bpn-ed__table thead th {
    background: var(--color-surface-header);
    font-size: var(--font-size-overline);
    font-weight: var(--font-weight-overline);
    letter-spacing: var(--letter-spacing-overline);
    text-transform: var(--text-transform-overline);
    color: var(--color-text-secondary);
}

.bpn-ed__table tbody tr:last-child > * {
    border-block-end: 0;
}

.bpn-ed__row--on > * {
    background: var(--color-control-selected-bg);
}

.bpn-ed__detail {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    gap: var(--spacing-xl) var(--spacing-2xl);
    padding: var(--spacing-xl);
    border-radius: var(--border-radius-card);
    background: var(--color-surface-sunken);
}

.bpn-ed__detailcover {
    flex: none;
    width: 130px;
    height: 195px;
}

.bpn-ed__detailbody {
    display: flex;
    flex: 2 1 320px;
    flex-direction: column;
    gap: var(--spacing-sm);
    min-width: 0;
}

.bpn .bpn-ed__detailtitle {
    font-family: var(--font-family-title);
    font-size: var(--font-size-title-large);
}

.bpn .bpn-ed__reasons {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-2xs);
    list-style: none;
    color: var(--color-text-secondary);
}

.bpn-ed__reasons li {
    display: flex;
    align-items: center;
    gap: var(--spacing-sm);
}

.bpn .bpn-ed__reason--good {
    color: var(--color-success-fg);
}

.bpn-ed__actions {
    display: flex;
    flex: 1 1 220px;
    flex-direction: column;
    gap: var(--spacing-sm);
}

.bpn-ed__mine {
    justify-content: center;
    min-height: var(--control-height-medium);
}
</style>
