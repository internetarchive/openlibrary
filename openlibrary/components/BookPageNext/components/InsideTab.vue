<script setup>
import { computed, inject, onMounted, ref, watch } from 'vue';

import { bucketPages, pageHref, readerSearchHref, searchInside } from '../searchInside.js';
import { F, S } from '../strings.js';
import OpeningLines from './OpeningLines.vue';
import ProvTag from './ProvTag.vue';

const BUCKETS = 60;
const SNIPPETS = 5;

const store = inject('bookPage');
const book = computed(() => store.book);

/** archive.org only answers in-book searches for scans anyone may open. */
const isOpen = edition => edition.avail === 'read';

const scan = computed(() => {
    const offered = store.edition?.ocaid ? store.edition : null;
    if (offered && isOpen(offered)) return offered;
    const scans = store.editions.filter(e => e.ocaid);
    return scans.find(isOpen) || offered || scans[0] || null;
});

const restricted = computed(() => Boolean(scan.value) && !isOpen(scan.value));

const query = ref(book.value.search.default);
const state = ref('idle');
const result = ref(null);
const bucket = ref(null);
let latest = 0;

async function run(text = query.value) {
    query.value = text;
    const q = text.trim();
    bucket.value = null;
    if (!q || !scan.value || restricted.value) {
        result.value = null;
        state.value = 'idle';
        return;
    }
    const request = ++latest;
    state.value = 'searching';
    try {
        // Quoting keeps a multi-word query together as a phrase.
        const found = await searchInside(scan.value.ocaid, q.includes(' ') && !q.includes('"') ? `"${q}"` : q);
        if (request !== latest) return;
        const pages = found.matches.map(m => m.page);
        const span = Math.max(found.pages, ...pages, 1);
        result.value = { q, ocaid: scan.value.ocaid, matches: found.matches, span, counts: bucketPages(pages, found.pages, BUCKETS) };
        state.value = 'done';
    } catch {
        if (request === latest) state.value = 'failed';
    }
}

const bucketOf = page => Math.min(BUCKETS - 1, Math.floor((page / result.value.span) * BUCKETS));

const bars = computed(() => {
    if (!result.value) return [];
    const max = Math.max(1, ...result.value.counts);
    const perBucket = result.value.span / BUCKETS;
    return result.value.counts.map((count, i) => ({
        count,
        height: count ? Math.round(8 + 48 * Math.sqrt(count / max)) : 3,
        tip: F.bucketTip(count, Math.floor(i * perBucket) + 1, Math.floor((i + 1) * perBucket))
    }));
});

const snippets = computed(() => {
    if (!result.value) return [];
    const pool = bucket.value === null ? result.value.matches : result.value.matches.filter(m => bucketOf(m.page) === bucket.value);
    return pool.slice(0, SNIPPETS);
});

const status = computed(() => {
    if (!scan.value) return S.searchNoScan;
    if (restricted.value) return S.searchRestricted;
    if (state.value === 'searching') return S.searching;
    if (state.value === 'failed') return S.searchFailed;
    if (!result.value) return S.searchPrompt;
    const n = result.value.matches.length;
    return n ? F.matches(n, n, result.value.q) : F.noMatch(result.value.q);
});

const rangeNote = computed(() => {
    if (!result.value) return '';
    if (bucket.value !== null) return S.onePart;
    return result.value.matches.length > SNIPPETS ? S.firstFive : '';
});

const group = ref(0);
const hideSpoilers = ref(false);
const contents = computed(() => book.value.contents);
const rows = computed(() => {
    const c = contents.value;
    return c.groups[Math.min(group.value, c.groups.length - 1)].rows.map(row => ({
        ...row,
        hidden: hideSpoilers.value && c.place !== null && row.idx >= c.place,
        here: c.place !== null && row.idx + 1 === c.place
    }));
});

onMounted(() => {
    if (query.value) run();
});
watch(scan, () => run());
</script>

<template>
    <div class="bpn-grid bpn-grid--top">
        <div class="bpn-card bpn-col">
            <div class="bpn-card__head">
                <h3>{{ S.searchInside }}</h3>
                <ProvTag kind="text" />
            </div>
            <form v-if="scan && !restricted" class="bpn-search__form" @submit.prevent="run()">
                <label class="bpn-visually-hidden" for="bpn-search-inside">{{ S.searchLabel }}</label>
                <input id="bpn-search-inside" v-model="query" class="bpn-search__input" type="search" :placeholder="S.searchPlaceholder" />
                <ol-button variant="primary" size="large" @click="run()">{{ S.searchAction }}</ol-button>
            </form>
            <div v-if="scan && !restricted && book.search.chips.length" class="bpn-filters">
                <span class="bpn-sub">{{ S.tryLabel }}</span>
                <ol-button v-for="chip in book.search.chips" :key="chip" size="small" @click="run(chip)">{{ chip }}</ol-button>
            </div>
            <p class="bpn-get__title" role="status">{{ status }}</p>
            <a v-if="restricted" :href="readerSearchHref(scan.ocaid, query.trim())">{{ S.searchInReader }}</a>
            <template v-if="result && state === 'done'">
                <div v-if="result.matches.length">
                    <div class="bpn-scroll">
                        <div class="bpn-search__bars">
                            <button
                                v-for="(bar, i) in bars"
                                :key="i"
                                class="bpn-search__bar"
                                :class="{ 'bpn-search__bar--on': bucket === i, 'bpn-search__bar--empty': !bar.count }"
                                :title="bar.tip"
                                :aria-label="bar.tip"
                                :aria-pressed="bucket === i"
                                :disabled="!bar.count"
                                @click="bucket = bucket === i ? null : i"
                            >
                                <span :style="{ height: `${bar.height}px` }" />
                            </button>
                        </div>
                    </div>
                    <div class="bpn-search__axis bpn-sub">
                        <span>{{ S.axisStart }}</span>
                        <span>
                            {{ rangeNote }}
                            <button v-if="bucket !== null" class="bpn-link" @click="bucket = null">{{ S.showAll }}</button>
                        </span>
                        <span>{{ S.axisEnd }}</span>
                    </div>
                </div>
                <div class="bpn-rows">
                    <div v-for="(match, i) in snippets" :key="`${match.page}-${i}`">
                        <div class="bpn-card__head bpn-sub">
                            <span>{{ F.scanPage(match.page) }}</span>
                            <a :href="pageHref(result.ocaid, match.page, result.q)">{{ S.openInReader }}</a>
                        </div>
                        <p class="bpn-serif bpn-search__snippet">
                            <template v-for="(part, j) in match.parts" :key="j"
                                ><mark v-if="part.hit">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template
                            >
                        </p>
                    </div>
                </div>
            </template>
            <p v-if="scan && !restricted" class="bpn-sub">{{ F.searchingScan(scan.year || S.undated, scan.publisher || scan.title) }}</p>
        </div>

        <div v-if="book.taste || contents" class="bpn-stack bpn-col">
            <OpeningLines v-if="book.taste" />

            <div v-if="contents" class="bpn-card">
                <div class="bpn-card__head">
                    <div>
                        <h3>{{ book.demo ? S.contentsSummaries : S.contents }}</h3>
                        <span class="bpn-sub">{{ contents.note }}</span>
                    </div>
                    <ProvTag :kind="contents.tag" />
                </div>
                <div v-if="contents.groups.length > 1 || contents.place !== null" class="bpn-card__head">
                    <ol-segmented-control
                        v-if="contents.groups.length > 1"
                        size="small"
                        :value="String(group)"
                        :accessible-label="S.contents"
                        @ol-segmented-control-change="group = Number($event.detail.value)"
                    >
                        <ol-segment v-for="(g, i) in contents.groups" :key="g.label" :value="String(i)">{{ g.label }}</ol-segment>
                    </ol-segmented-control>
                    <ol-toggle
                        v-if="contents.place !== null"
                        size="small"
                        :label="S.hideSpoilers"
                        :checked="hideSpoilers || null"
                        @ol-toggle-change="hideSpoilers = $event.detail.checked"
                    />
                </div>
                <ol class="bpn-rows bpn-contents">
                    <li v-for="row in rows" :key="row.idx" class="bpn-contents__row">
                        <span v-if="row.n" class="bpn-contents__n">{{ row.n }}</span>
                        <div class="bpn-get__rowbody">
                            <div v-if="row.title" class="bpn-get__title">{{ row.title }}</div>
                            <div :class="{ 'bpn-contents__hidden': row.hidden }">{{ row.hidden ? S.hidden : row.sum }}</div>
                            <span v-if="row.here" class="bpn-badge bpn-badge--info">{{ S.youAreHere }}</span>
                        </div>
                        <div v-if="row.mins" class="bpn-contents__time">
                            <span class="bpn-sub">{{ F.minutes(row.mins) }}</span>
                            <span class="bpn-contents__track" aria-hidden="true"><span :style="{ width: `${row.share}%` }" /></span>
                        </div>
                    </li>
                </ol>
            </div>
        </div>
    </div>
</template>

<style>
.bpn-search__form {
    display: flex;
    gap: var(--spacing-sm);
}

.bpn-search__input {
    flex: 1;
    min-width: 0;
    min-height: var(--control-height-large);
    padding-inline: var(--spacing-md);
    border: 1px solid var(--color-input-border);
    border-radius: var(--border-radius-input);
    background: var(--color-surface);
    font-family: inherit;
    /* 16px keeps iOS Safari from zooming the page when the field takes focus. */
    font-size: 16px;
    color: inherit;
}

.bpn-search__bars {
    display: flex;
    align-items: flex-end;
    gap: 2px;
    min-width: 420px;
    border-block-end: 1px solid var(--color-border-muted);
}

.bpn-search__bar {
    display: flex;
    flex: 1 1 0;
    align-items: flex-end;
    min-width: 4px;
    height: 64px;
    padding: 0;
    border: 0;
    background: none;
    cursor: pointer;
}

.bpn-search__bar span {
    display: block;
    width: 100%;
    border-radius: var(--border-radius-xs) var(--border-radius-xs) 0 0;
    background: var(--color-chart-1);
}

.bpn-search__bar--empty {
    cursor: default;
}

.bpn-search__bar--empty span {
    background: var(--color-control-track-sunken);
}

.bpn-search__bar--on span {
    background: var(--color-primary-active);
}

@media (hover: hover) and (pointer: fine) {
    .bpn-search__bar:not(:disabled):hover {
        background: var(--color-hover-overlay);
    }
}

.bpn-search__axis {
    display: flex;
    justify-content: space-between;
    gap: var(--spacing-md);
    padding-block-start: var(--spacing-2xs);
}

.bpn-search__snippet {
    font-size: var(--font-size-body-large);
    line-height: var(--line-height-relaxed);
}

.bpn-search__snippet mark {
    padding-inline: var(--spacing-3xs);
    border-radius: var(--border-radius-xs);
    background: var(--color-warning-bg);
    color: inherit;
}

.bpn .bpn-contents {
    list-style: none;
}

.bpn-contents__row {
    display: flex;
    align-items: baseline;
    gap: var(--spacing-md);
}

.bpn-contents__n {
    flex: none;
    width: 26px;
    font-weight: var(--font-weight-medium);
    color: var(--color-text-secondary);
    text-align: end;
    font-variant-numeric: tabular-nums;
}

.bpn-contents__hidden {
    font-style: italic;
    color: var(--color-text-secondary);
}

.bpn-contents__time {
    display: flex;
    flex: none;
    flex-direction: column;
    align-items: flex-end;
    gap: var(--spacing-3xs);
    width: 74px;
}

.bpn-contents__track {
    display: block;
    width: 100%;
    height: 4px;
    border-radius: var(--border-radius-xs);
    background: var(--color-control-track);
}

.bpn-contents__track span {
    display: block;
    height: 100%;
    border-radius: var(--border-radius-xs);
    background: var(--color-chart-2);
}
</style>
