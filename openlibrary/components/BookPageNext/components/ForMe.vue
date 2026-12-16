<script setup>
import { computed, inject } from 'vue';

import { isReadable, openHref } from '../book.js';
import { F, S } from '../strings.js';
import ProvTag from './ProvTag.vue';

const store = inject('bookPage');
const book = computed(() => store.book);
// Reading time alone doesn't earn the card: the hero's facts row already shows it.
const hasLevel = computed(() => {
    const level = book.value.level;
    return !!(level && (level.lexile || level.fk || level.meters.length));
});
const hasMore = computed(() => !!(hasLevel.value || book.value.fit || book.value.pulse));
// One sentence on its own doesn't answer "Is it for me?", so it goes without that heading and the card.
const quoteOnly = computed(() => !hasMore.value && !!book.value.taste && book.value.taste.mode !== 'full');
const tasteHref = computed(() => (store.edition && isReadable(store.edition) ? openHref(store.edition, { demo: book.value.demo }) : null));
// The Lexile scale runs from about 200L to 1600L.
const lexilePercent = computed(() => Math.max(0, Math.min(100, ((book.value.level.lexile - 200) / 1400) * 100)));
</script>

<template>
    <section v-if="quoteOnly" class="bpn-section">
        <div class="bpn-card__head">
            <h2>{{ S.howItBegins }}</h2>
            <ProvTag :kind="book.taste.tag" />
        </div>
        <blockquote class="bpn-quote bpn-serif">{{ book.taste.first }}</blockquote>
    </section>
    <section v-else-if="book.taste || hasMore" class="bpn-section">
        <h2>{{ S.forMe }}</h2>
        <div class="bpn-grid">
            <div v-if="book.taste" class="bpn-card bpn-card--wide">
                <div class="bpn-card__head">
                    <h3>{{ S.howItBegins }}</h3>
                    <ProvTag :kind="book.taste.tag" />
                </div>
                <div class="bpn-taste bpn-serif">
                    <p v-if="book.taste.epigraph" class="bpn-taste__epigraph">{{ book.taste.epigraph }}</p>
                    <template v-if="book.taste.mode === 'full'">
                        <p>{{ book.taste.first }}</p>
                        <p v-for="(paragraph, i) in book.taste.rest" :key="i" class="bpn-taste__rest">{{ paragraph }}</p>
                    </template>
                    <p v-else class="bpn-taste__solo">{{ book.taste.first }}</p>
                </div>
                <div class="bpn-card__head">
                    <span class="bpn-sub">{{ book.taste.source }}</span>
                    <ol-button v-if="book.taste.cta && tasteHref" :href="tasteHref">{{ book.taste.cta }}</ol-button>
                </div>
            </div>

            <div v-if="hasLevel" class="bpn-card bpn-card--narrow">
                <h3>{{ S.levelHeading }}</h3>
                <div v-if="book.level.lexile || book.level.fk" class="bpn-level__figures">
                    <div v-if="book.level.lexile" class="bpn-level__figure">
                        <span class="bpn-figure">{{ book.level.lexile }}L</span>
                        <span class="bpn-sub">{{ S.lexileMeasure }}</span>
                        <ProvTag kind="catalog" />
                    </div>
                    <div v-if="book.level.fk" class="bpn-level__figure">
                        <span class="bpn-figure">{{ F.grade(book.level.fk) }}</span>
                        <span class="bpn-sub">{{ S.fleschKincaid }}</span>
                        <ProvTag :kind="book.level.fkTag" />
                    </div>
                </div>
                <div v-if="book.level.lexile">
                    <div class="bpn-level__scale" aria-hidden="true">
                        <span class="bpn-level__knob" :style="{ insetInlineStart: `${lexilePercent}%` }" />
                    </div>
                    <div class="bpn-level__labels bpn-sub">
                        <span>{{ S.scaleEarly }}</span><span>{{ S.scaleMiddle }}</span><span>{{ S.scaleAdult }}</span><span>{{ S.scaleScholarly }}</span>
                    </div>
                </div>
                <p v-if="book.level.band">{{ book.level.band }}</p>
                <div v-if="book.level.meters.length" class="bpn-level__meters">
                    <div v-for="meter in book.level.meters" :key="meter.k">
                        <div class="bpn-card__head">
                            <span class="bpn-get__title">{{ meter.k }}</span>
                            <span class="bpn-level__dots" aria-hidden="true">
                                <span v-for="n in 5" :key="n" class="bpn-level__dot" :class="{ 'bpn-level__dot--on': n <= meter.n }" />
                            </span>
                        </div>
                        <div class="bpn-hero__note">
                            <span class="bpn-sub">{{ meter.note }}</span>
                            <ProvTag :kind="meter.tag" />
                        </div>
                    </div>
                </div>
                <div v-if="book.level.time" class="bpn-level__time">
                    <ol-icon name="clock" />
                    <div class="bpn-get__rowbody">
                        <div class="bpn-get__title">{{ F.timeToRead(book.level.time) }}</div>
                        <div class="bpn-sub">{{ book.level.timeNote }}</div>
                    </div>
                    <ProvTag :kind="book.level.timeTag" />
                </div>
            </div>

            <div v-if="book.fit" class="bpn-card bpn-card--narrow">
                <div class="bpn-card__head">
                    <h3>{{ S.likeIt }}</h3>
                    <ProvTag kind="sample" />
                </div>
                <div class="bpn-fit">
                    <span class="bpn-overline bpn-fit__yes">{{ S.goodFit }}</span>
                    <div v-for="line in book.fit.yes" :key="line" class="bpn-fit__line"><ol-icon class="bpn-fit__yes" name="check" size="sm" />{{ line }}</div>
                </div>
                <div class="bpn-fit bpn-fit--ruled">
                    <span class="bpn-overline bpn-fit__ready">{{ S.beReady }}</span>
                    <div v-for="line in book.fit.ready" :key="line" class="bpn-fit__line">
                        <ol-icon class="bpn-fit__ready" name="arrow-right" size="sm" />{{ line }}
                    </div>
                </div>
            </div>

            <div v-if="book.pulse" class="bpn-card bpn-card--wide">
                <div class="bpn-card__head">
                    <div>
                        <h3>{{ S.pulse }}</h3>
                        <span class="bpn-sub">{{ S.pulseSub }}</span>
                    </div>
                    <ProvTag kind="sample" />
                </div>
                <div class="bpn-pulse">
                    <svg class="bpn-pulse__chart" role="img" :aria-label="F.pulseChart(book.pulse.trend)" viewBox="0 0 320 84" preserveAspectRatio="none">
                        <path class="bpn-pulse__area" :d="book.pulse.area" />
                        <path class="bpn-pulse__line" :d="book.pulse.line" vector-effect="non-scaling-stroke" />
                    </svg>
                    <span
                        v-for="note in book.pulse.notes"
                        :key="note.n"
                        class="bpn-pulse__marker"
                        aria-hidden="true"
                        :style="{ insetInlineStart: `${note.left}%`, top: `${note.top}%` }"
                        >{{ note.n }}</span
                    >
                </div>
                <div class="bpn-pulse__axis bpn-sub" aria-hidden="true">
                    <span>2019</span><span>2021</span><span>2023</span><span>2025</span><span>2026</span>
                </div>
                <div class="bpn-pulse__notes">
                    <span v-for="note in book.pulse.notes" :key="note.n" class="bpn-pulse__note"
                        ><span class="bpn-pulse__marker bpn-pulse__marker--inline" aria-hidden="true">{{ note.n }}</span>{{ note.label }}</span
                    >
                </div>
                <p>{{ book.pulse.trend }}</p>
            </div>
        </div>
    </section>
</template>

<style>
.bpn .bpn-quote {
    max-width: 48ch;
    margin: 0;
    padding: 0;
    border: 0;
    font-size: var(--font-size-title-large);
    line-height: var(--line-height-normal);
    color: var(--color-text-heading);
    text-wrap: pretty;
}

.bpn-taste {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: var(--spacing-sm);
    padding: var(--spacing-2xl) var(--spacing-3xl);
    border: 1px solid var(--color-border-subtle);
    border-radius: var(--border-radius-badge);
    background: var(--color-surface-sunken);
    font-size: var(--font-size-body-large);
    line-height: var(--line-height-loose);
    color: var(--color-text-heading);
}

.bpn-taste__epigraph {
    margin-block-end: var(--spacing-sm);
    padding-inline-start: var(--spacing-lg);
    border-inline-start: var(--border-width-thick) solid var(--color-border-muted);
    font-style: italic;
    color: var(--color-text-secondary);
}

.bpn-taste__rest {
    text-indent: 1.4em;
}

.bpn-taste__solo {
    font-size: var(--font-size-title-large);
    line-height: var(--line-height-normal);
}

.bpn-level__figures {
    display: flex;
    flex-wrap: wrap;
    gap: var(--spacing-2xl);
}

.bpn-level__figure {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--spacing-3xs);
}

.bpn-level__scale {
    position: relative;
    height: 6px;
    margin-block: var(--spacing-sm);
    border-radius: var(--border-radius-pill);
    background: var(--color-control-track-sunken);
}

.bpn-level__knob {
    position: absolute;
    top: -6px;
    width: 18px;
    height: 18px;
    margin-inline-start: -9px;
    border: var(--border-width-heavy) solid var(--color-surface);
    border-radius: var(--border-radius-circle);
    background: var(--color-primary);
    box-shadow: 0 0 0 1px var(--color-primary);
}

.bpn-level__labels,
.bpn-pulse__axis {
    display: flex;
    justify-content: space-between;
}

.bpn-level__meters {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-sm);
    padding-block-start: var(--spacing-md);
    border-block-start: var(--border-divider);
}

.bpn-level__dots {
    display: flex;
    gap: var(--spacing-2xs);
}

.bpn-level__dot {
    width: 18px;
    height: 6px;
    border-radius: var(--border-radius-pill);
    background: var(--color-control-track-sunken);
}

.bpn-level__dot--on {
    background: var(--color-primary);
}

.bpn-level__time {
    display: flex;
    align-items: center;
    gap: var(--spacing-sm);
    padding-block-start: var(--spacing-md);
    border-block-start: var(--border-divider);
    color: var(--color-text-secondary);
}

.bpn-fit {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-sm);
}

.bpn-fit--ruled {
    padding-block-start: var(--spacing-md);
    border-block-start: var(--border-divider);
}

.bpn-fit__line {
    display: flex;
    align-items: flex-start;
    gap: var(--spacing-sm);
}

.bpn-fit__line ol-icon {
    margin-block-start: var(--spacing-3xs);
}

.bpn .bpn-fit__yes {
    color: var(--color-success-fg);
}

.bpn .bpn-fit__ready {
    color: var(--color-warning-fg);
}

.bpn-pulse {
    position: relative;
    height: 120px;
}

.bpn-pulse__chart {
    display: block;
    width: 100%;
    height: 100%;
}

.bpn-pulse__area {
    fill: var(--color-primary-subtle);
}

.bpn-pulse__line {
    fill: none;
    stroke: var(--color-chart-1);
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
}

.bpn-pulse__marker {
    position: absolute;
    display: flex;
    align-items: center;
    justify-content: center;
    width: 22px;
    height: 22px;
    margin: -11px 0 0 -11px;
    border: var(--border-width-thick) solid var(--color-surface);
    border-radius: var(--border-radius-circle);
    background: var(--color-surface-inverse);
    font-size: var(--font-size-label-medium);
    font-weight: var(--font-weight-medium);
    color: var(--color-text-inverse);
}

.bpn-pulse__marker--inline {
    position: static;
    margin: 0;
}

.bpn-pulse__axis {
    padding-block-start: var(--spacing-2xs);
    border-block-start: var(--border-divider);
}

.bpn-pulse__notes {
    display: flex;
    flex-wrap: wrap;
    gap: var(--spacing-xs) var(--spacing-xl);
}

.bpn-pulse__note {
    display: inline-flex;
    align-items: center;
    gap: var(--spacing-sm);
}
</style>
