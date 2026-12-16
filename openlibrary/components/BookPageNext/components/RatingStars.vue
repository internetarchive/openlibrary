<script setup>
import { computed, inject, ref } from 'vue';

import { redirectToLogin } from '../../lit/utils/books-api.js';
import { getNextKeyboardFocusIndex } from '../../lit/utils/keyboard-nav.js';
import { showToast } from '../../lit/toast.js';
import { formatNumber } from '../book.js';
import { F, S } from '../strings.js';

const store = inject('bookPage');
const average = computed(() => store.book.rating);
const mine = computed(() => store.reading[store.book.workKey]?.rating || null);
/** The star under the pointer or the keyboard focus; 0 when there is none. */
const preview = ref(0);
const filled = computed(() => preview.value || mine.value || average.value.avg);
const hint = computed(() => (preview.value && preview.value === mine.value ? S.clearRating : F.rateStar(preview.value || 5)));

function onFocus(event, n) {
    if (event.target.matches(':focus-visible')) preview.value = n;
}

function onKeydown(event) {
    const stars = [...event.currentTarget.querySelectorAll('button')];
    const next = getNextKeyboardFocusIndex(event.key, { count: stars.length, current: stars.indexOf(event.target) });
    if (next === -1) return;
    event.preventDefault();
    stars[next].focus();
}

async function rate(n) {
    if (!document.body.dataset.userKey) return redirectToLogin();
    // Back to the resting text, so the reader sees the rating they just gave and not an offer to clear it.
    preview.value = 0;
    try {
        await store.rate(n === mine.value ? null : n);
    } catch (error) {
        if (error.status === 401) redirectToLogin();
        else showToast(S.ratingError, { type: 'error' });
    }
}
</script>

<template>
    <span class="bpn-rating">
        <span class="bpn-stars" role="radiogroup" :aria-label="S.rateThisBook" @keydown="onKeydown" @mouseleave="preview = 0">
            <span class="bpn-stars__row" aria-hidden="true">
                <ol-icon v-for="n in 5" :key="n" name="star" filled />
            </span>
            <span class="bpn-stars__row bpn-stars__row--on" :style="{ width: `${(filled / 5) * 100}%` }" aria-hidden="true">
                <ol-icon v-for="n in 5" :key="n" name="star" filled />
            </span>
            <span class="bpn-stars__row bpn-stars__row--buttons">
                <button
                    v-for="n in 5"
                    :key="n"
                    type="button"
                    role="radio"
                    :aria-checked="mine === n"
                    :aria-label="F.rateStar(n)"
                    :tabindex="n === (mine || 1) ? 0 : -1"
                    @mouseenter="preview = n"
                    @focus="onFocus($event, n)"
                    @blur="preview = 0"
                    @click="rate(n)"
                />
            </span>
        </span>
        <!-- Both texts keep their place, so the counts beside them don't move on hover. -->
        <span class="bpn-rating__text">
            <span :class="{ 'bpn-rating__off': preview }">
                <span v-if="mine" class="bpn-rating__mine">{{ F.youRated(mine) }} · </span>
                <strong>{{ average.avg.toFixed(2) }}</strong>
                {{ F.fromRatings(average.count, formatNumber(average.count, store.uiLang)) }}
            </span>
            <span :class="{ 'bpn-rating__off': !preview }" aria-hidden="true">{{ hint }}</span>
        </span>
    </span>
</template>

<style>
.bpn-rating {
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0 var(--spacing-sm);
}

.bpn-rating__text {
    display: grid;
    color: var(--color-text-secondary);
}

.bpn-rating__text > span {
    grid-area: 1 / 1;
}

.bpn-rating__off {
    visibility: hidden;
}

.bpn-rating__mine {
    color: var(--color-text);
}

.bpn-stars {
    position: relative;
    display: inline-flex;
    /* The stars' own padding would otherwise indent them from the title. */
    margin-inline-start: calc(-1 * var(--spacing-3xs));
    color: var(--color-neutral-object);
}

.bpn-stars__row {
    display: inline-flex;
}

.bpn-stars__row ol-icon {
    flex: none;
    padding: var(--spacing-3xs);
    box-sizing: content-box;
}

.bpn-stars__row--on {
    position: absolute;
    inset-block: 0;
    inset-inline-start: 0;
    overflow: hidden;
    color: var(--color-warning-object);
    transition: width 120ms var(--ease-out-quart);
}

.bpn-stars__row--buttons {
    position: absolute;
    inset: 0;
}

.bpn-stars__row--buttons button {
    flex: 1;
    padding: 0;
    border: 0;
    border-radius: var(--border-radius-sm);
    background: none;
    cursor: pointer;
}

@media (prefers-reduced-motion: reduce) {
    .bpn-stars__row--on {
        transition: none;
    }
}
</style>
