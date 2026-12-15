<script setup>
import { computed, inject } from 'vue';

import { coverUrl, workHref } from '../book.js';
import { ACCESS, F, S } from '../strings.js';
import ProvTag from './ProvTag.vue';

const store = inject('bookPage');
const book = computed(() => store.book);
const href = key => workHref(key, { demo: book.value.demo });
const canGet = access => access === 'public' || access === 'borrowable';
</script>

<template>
    <div class="bpn-stack">
        <div v-if="book.series" class="bpn-card">
            <div class="bpn-card__head">
                <div>
                    <h3>{{ book.series.name }}</h3>
                    <span class="bpn-sub"
                        >{{ F.seriesPosition(book.series.pos, book.series.total) }}. {{ F.nextUp(book.series.items[book.series.pos]?.title) }}</span
                    >
                </div>
                <ProvTag kind="catalog" />
            </div>
            <div class="bpn-scroll">
                <div class="bpn-more__series">
                    <a v-for="item in book.series.items" :key="item.key" class="bpn-more__volume" :href="href(item.key)">
                        <span class="bpn-more__coverwrap">
                            <img class="bpn-cover bpn-more__seriescover" :src="coverUrl(item.cover)" alt="" loading="lazy" />
                            <span class="bpn-more__number">{{ item.n }}</span>
                        </span>
                        <span class="bpn-serif bpn-more__title">{{ item.title }}</span>
                        <span class="bpn-sub">{{ item.year }}</span>
                        <span v-if="item.here" class="bpn-badge bpn-badge--info">{{ S.youAreHere }}</span>
                        <span v-else class="bpn-badge" :class="{ 'bpn-badge--ok': canGet(item.access) }">{{ ACCESS[item.access] }}</span>
                    </a>
                </div>
            </div>
        </div>

        <div v-if="book.recs.items.length" class="bpn-card">
            <div class="bpn-card__head">
                <div>
                    <h3>{{ book.demo ? S.readsLike : F.moreBy(book.author) }}</h3>
                    <span v-if="book.demo" class="bpn-sub">{{ S.readsLikeSub }}</span>
                </div>
                <ProvTag :kind="book.recs.tag" />
            </div>
            <div class="bpn-more__recs">
                <a v-for="rec in book.recs.items" :key="rec.key" class="bpn-more__rec" :href="href(rec.key)">
                    <img v-if="rec.cover" class="bpn-cover bpn-more__reccover" :src="coverUrl(rec.cover)" alt="" loading="lazy" />
                    <span class="bpn-more__recbody">
                        <span class="bpn-serif bpn-more__title">{{ rec.title }}</span>
                        <span class="bpn-sub">{{ [rec.author, rec.year].filter(Boolean).join(', ') }}</span>
                        <span v-if="rec.why" class="bpn-more__why">{{ rec.why }}</span>
                        <span class="bpn-more__meta">
                            <span class="bpn-badge" :class="{ 'bpn-badge--ok': canGet(rec.access) }">{{ ACCESS[rec.access] || ACCESS.no_ebook }}</span>
                            <span v-if="rec.rating" class="bpn-sub">{{ F.ratedShort(rec.rating.toFixed(1)) }}</span>
                        </span>
                    </span>
                </a>
            </div>
        </div>

        <div v-if="book.adaptations" class="bpn-card">
            <div class="bpn-card__head">
                <h3>{{ S.adaptations }}</h3>
                <ProvTag kind="sample" />
            </div>
            <div class="bpn-more__adaptations">
                <div v-for="item in book.adaptations" :key="`${item.year}-${item.title}`" class="bpn-reception__row bpn-more__adaptation">
                    <span class="bpn-reception__year">{{ item.year }}</span>
                    <div class="bpn-get__rowbody">
                        <div><span class="bpn-get__title">{{ item.title }}</span> <span class="bpn-badge">{{ item.type }}</span></div>
                        <div class="bpn-sub">{{ item.note }}</div>
                    </div>
                </div>
            </div>
            <span class="bpn-sub">{{ S.adaptationsNote }}</span>
        </div>
    </div>
</template>

<style>
.bpn-more__series {
    display: flex;
    align-items: flex-start;
    gap: var(--spacing-lg);
    width: max-content;
    padding-block-end: var(--spacing-xs);
}

.bpn .bpn-more__volume {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--spacing-2xs);
    width: 118px;
    color: inherit;
}

.bpn-more__coverwrap {
    position: relative;
    display: block;
}

.bpn-more__seriescover {
    width: 118px;
    height: 177px;
}

.bpn-more__number {
    position: absolute;
    top: var(--spacing-xs);
    inset-inline-start: var(--spacing-xs);
    display: flex;
    align-items: center;
    justify-content: center;
    width: 26px;
    height: 26px;
    border-radius: var(--border-radius-circle);
    background: var(--color-surface-inverse);
    font-weight: var(--font-weight-medium);
    color: var(--color-text-inverse);
}

.bpn-more__title {
    font-size: var(--font-size-body-large);
    font-weight: var(--font-weight-medium);
    line-height: var(--line-height-snug);
    color: var(--color-text-heading);
}

.bpn-more__recs {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));
    gap: var(--spacing-lg);
}

.bpn .bpn-more__rec {
    display: flex;
    gap: var(--spacing-md);
    padding: var(--spacing-md);
    border: var(--border-card);
    border-radius: var(--border-radius-card);
    color: inherit;
}

@media (hover: hover) and (pointer: fine) {
    .bpn .bpn-more__rec:hover,
    .bpn .bpn-more__volume:hover {
        text-decoration: none;
    }

    .bpn-more__rec:hover {
        border-color: var(--color-border-muted);
        background: var(--color-control-hover);
    }
}

.bpn-more__reccover {
    flex: none;
    width: 76px;
    height: 114px;
}

.bpn-more__recbody {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-3xs);
    min-width: 0;
}

.bpn-more__why {
    color: var(--color-text-secondary);
}

.bpn-more__meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-xs);
    margin-block-start: auto;
    padding-block-start: var(--spacing-2xs);
}

.bpn-more__adaptations {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
    gap: 0 var(--spacing-2xl);
}

.bpn-more__adaptation {
    padding-block: var(--spacing-md);
    border-block-start: 1px solid var(--color-border-extra-subtle);
}
</style>
