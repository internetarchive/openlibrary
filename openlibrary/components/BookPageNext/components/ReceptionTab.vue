<script setup>
import { computed, inject } from 'vue';

import { formatNumber } from '../book.js';
import { F, S } from '../strings.js';
import ProvTag from './ProvTag.vue';

const HONOUR_TONE = { Award: 'warn', Bestseller: 'ok', List: 'info' };

const store = inject('bookPage');
const book = computed(() => store.book);
const num = n => formatNumber(n, store.uiLang);

const ratingBars = computed(() => {
    const dist = book.value.rating?.dist;
    if (!dist) return [];
    const max = Math.max(1, ...Object.values(dist));
    return [5, 4, 3, 2, 1].map(star => ({ star, n: dist[star] || 0, share: ((dist[star] || 0) / max) * 100 }));
});
</script>

<template>
    <div class="bpn-grid bpn-grid--top">
        <div class="bpn-col bpn-stack">
            <div v-if="book.honours" class="bpn-card">
                <div class="bpn-card__head">
                    <h3>{{ S.honours }}</h3>
                    <ProvTag kind="sample" />
                </div>
                <div class="bpn-rows">
                    <div v-for="honour in book.honours" :key="honour.text" class="bpn-reception__row">
                        <span class="bpn-reception__year">{{ honour.year }}</span>
                        <div class="bpn-get__rowbody">
                            <span class="bpn-badge" :class="`bpn-badge--${HONOUR_TONE[honour.type] || 'plain'}`">{{ honour.type }}</span> {{ honour.text }}
                        </div>
                    </div>
                </div>
                <span class="bpn-sub">{{ S.honoursNote }}</span>
            </div>

            <div v-if="ratingBars.length" class="bpn-card">
                <div class="bpn-card__head">
                    <h3>{{ S.readerRatings }}</h3>
                    <ProvTag kind="catalog" />
                </div>
                <div class="bpn-reception__ratings">
                    <div>
                        <div class="bpn-reception__average">{{ book.rating.avg.toFixed(2) }}</div>
                        <span class="bpn-sub">{{ F.ratings(book.rating.count, num(book.rating.count)) }}</span>
                    </div>
                    <div class="bpn-reception__bars">
                        <div v-for="bar in ratingBars" :key="bar.star" class="bpn-reception__bar bpn-sub">
                            <span class="bpn-reception__star">{{ F.stars(bar.star) }}</span>
                            <span class="bpn-reception__track"><span :style="{ width: `${bar.share}%` }" /></span>
                            <span class="bpn-reception__count">{{ num(bar.n) }}</span>
                        </div>
                    </div>
                </div>
            </div>
        </div>

        <div v-if="book.reviews || book.quotes" class="bpn-col bpn-stack">
            <div v-if="book.reviews" class="bpn-card">
                <div class="bpn-card__head">
                    <h3>{{ S.critics }}</h3>
                    <ProvTag kind="sample" />
                </div>
                <div class="bpn-rows">
                    <figure v-for="review in book.reviews" :key="review.who" class="bpn-reception__review">
                        <blockquote class="bpn-serif bpn-reception__quote">“{{ review.quote }}”</blockquote>
                        <figcaption class="bpn-hero__note">
                            <span class="bpn-get__title">{{ review.who }}</span>
                            <span class="bpn-sub">{{ review.where }}</span>
                            <span class="bpn-badge">{{ review.stance }}</span>
                        </figcaption>
                    </figure>
                </div>
            </div>

            <div v-if="book.quotes" class="bpn-card">
                <div class="bpn-card__head">
                    <h3>{{ S.quotes }}</h3>
                    <ProvTag :kind="book.quotes.tag" />
                </div>
                <ol class="bpn-rows bpn-contents">
                    <li v-for="(quote, i) in book.quotes.items" :key="quote.q" class="bpn-reception__row">
                        <span class="bpn-reception__rank">{{ i + 1 }}</span>
                        <div class="bpn-get__rowbody">
                            <p class="bpn-serif bpn-reception__quote">{{ quote.q }}</p>
                            <span class="bpn-sub">{{ quote.loc }}</span>
                        </div>
                    </li>
                </ol>
                <span class="bpn-sub">{{ book.quotes.note }}</span>
            </div>
        </div>
    </div>
</template>

<style>
.bpn-reception__row {
    display: flex;
    align-items: baseline;
    gap: var(--spacing-md);
}

.bpn-reception__year {
    flex: 0 0 48px;
    font-size: var(--font-size-body-large);
    font-weight: var(--font-weight-medium);
    color: var(--color-text-heading);
    font-variant-numeric: tabular-nums;
}

.bpn-reception__rank {
    flex: 0 0 20px;
    font-size: var(--font-size-body-large);
    font-weight: var(--font-weight-medium);
    color: var(--color-text-secondary);
}

.bpn-reception__ratings {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-lg) var(--spacing-2xl);
}

.bpn-reception__average {
    font-size: var(--font-size-display-medium);
    font-weight: var(--font-weight-medium);
    line-height: var(--line-height-single);
    color: var(--color-text-heading);
    font-variant-numeric: tabular-nums;
}

.bpn-reception__bars {
    display: flex;
    flex: 1 1 240px;
    flex-direction: column;
    gap: var(--spacing-2xs);
}

.bpn-reception__bar {
    display: flex;
    align-items: center;
    gap: var(--spacing-sm);
}

.bpn-reception__star {
    flex: 0 0 48px;
}

.bpn-reception__count {
    flex: 0 0 36px;
    text-align: end;
    font-variant-numeric: tabular-nums;
}

.bpn-reception__track {
    display: block;
    flex: 1;
    height: 10px;
    border-radius: var(--border-radius-xs);
    background: var(--color-control-track);
}

.bpn-reception__track span {
    display: block;
    height: 100%;
    border-radius: var(--border-radius-xs);
    background: var(--color-warning-object);
}

.bpn-reception__review {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-xs);
}

.bpn-reception__quote {
    font-size: var(--font-size-body-large);
    line-height: var(--line-height-relaxed);
    color: var(--color-text-heading);
}
</style>
