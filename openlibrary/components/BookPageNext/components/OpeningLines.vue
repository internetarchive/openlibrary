<script setup>
import { computed, inject } from 'vue';

import { isReadable, openHref } from '../book.js';
import { S } from '../strings.js';
import ProvTag from './ProvTag.vue';

const store = inject('bookPage');
const taste = computed(() => store.book.taste);
const readHref = computed(() => (store.edition && isReadable(store.edition) ? openHref(store.edition, { demo: store.book.demo }) : null));
</script>

<template>
    <div class="bpn-card">
        <div class="bpn-card__head">
            <h3>{{ S.howItBegins }}</h3>
            <ProvTag :kind="taste.tag" />
        </div>
        <blockquote class="bpn-opening bpn-serif">
            <p v-if="taste.epigraph" class="bpn-opening__epigraph">{{ taste.epigraph }}</p>
            <p :class="{ 'bpn-opening__solo': taste.mode !== 'full' }">{{ taste.first }}</p>
            <p v-for="(paragraph, i) in taste.rest" :key="i" class="bpn-opening__rest">{{ paragraph }}</p>
        </blockquote>
        <div class="bpn-card__head">
            <span class="bpn-sub">{{ taste.source }}</span>
            <ol-button v-if="taste.cta && readHref" :href="readHref">{{ taste.cta }}</ol-button>
        </div>
    </div>
</template>

<style>
.bpn .bpn-opening {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-sm);
    margin: 0;
    padding: 0;
    border: 0;
    font-size: var(--font-size-body-large);
    line-height: var(--line-height-loose);
    color: var(--color-text-heading);
}

.bpn-opening__epigraph {
    margin-block-end: var(--spacing-sm);
    padding-inline-start: var(--spacing-lg);
    border-inline-start: var(--border-width-thick) solid var(--color-border-muted);
    font-style: italic;
    color: var(--color-text-secondary);
}

.bpn-opening__rest {
    text-indent: 1.4em;
}

.bpn-opening__solo {
    font-size: var(--font-size-title-large);
    line-height: var(--line-height-normal);
    text-wrap: pretty;
}
</style>
