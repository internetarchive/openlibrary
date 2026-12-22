<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';

import { fitCount, formatNumber } from '../book.js';
import { F, S } from '../strings.js';

const props = defineProps({
    label: { type: String, required: true },
    items: { type: Array, required: true },
    /** Maps a tag's name to its page; tags are plain buttons without it. */
    hrefFor: { type: Function, default: null },
    icon: { type: String, default: '' }
});

const store = inject('bookPage');
const group = ref(null);
const more = ref(null);
const open = ref(false);
const measuring = ref(true);
const fits = ref(props.items.length);

const shown = computed(() => (measuring.value || open.value ? props.items : props.items.slice(0, fits.value)));
const overflows = computed(() => measuring.value || fits.value < props.items.length);
const moreLabel = computed(() => {
    if (open.value) return S.showLess;
    // While measuring, the widest label the button can have.
    const n = measuring.value ? props.items.length : props.items.length - fits.value;
    return F.plusMore(n, formatNumber(n, store.uiLang));
});

let widths = { chips: [], more: 0, gap: 0 };
let observer = null;

function fit() {
    if (group.value && !measuring.value) fits.value = fitCount(widths.chips, widths.more, group.value.clientWidth, widths.gap);
}

async function measure() {
    measuring.value = true;
    open.value = false;
    await Promise.all([customElements.whenDefined('ol-chip'), document.fonts.ready]);
    await nextTick();
    if (!group.value) return;
    const chips = [...group.value.querySelectorAll('ol-chip')];
    await Promise.all(chips.map(chip => chip.updateComplete));
    if (!group.value) return;
    widths = {
        chips: chips.map(chip => chip.getBoundingClientRect().width),
        more: more.value.getBoundingClientRect().width,
        gap: parseFloat(getComputedStyle(group.value).columnGap) || 0
    };
    measuring.value = false;
    fit();
}

onMounted(() => {
    observer = new ResizeObserver(fit);
    observer.observe(group.value);
    measure();
});
onBeforeUnmount(() => observer?.disconnect());
watch(() => props.items, measure);
</script>

<template>
    <div class="bpn-tagrow">
        <span class="bpn-tagrow__label">{{ label }}</span>
        <ol-chip-group ref="group" class="bpn-tagrow__chips" :class="{ 'bpn-tagrow__chips--measuring': measuring }" gap="small" :aria-label="label">
            <ol-chip v-for="item in shown" :key="item" size="small" variant="neutral" :href="hrefFor ? hrefFor(item) : null"
                ><ol-icon v-if="icon" class="bpn-tagrow__icon" :name="icon" size="sm" filled />{{ item }}</ol-chip
            >
            <button v-if="overflows" ref="more" class="bpn-link bpn-tagrow__more" :aria-expanded="open" @click="open = !open">{{ moreLabel }}</button>
        </ol-chip-group>
    </div>
</template>

<style>
.bpn-tagrow {
    display: flex;
    align-items: baseline;
    gap: var(--spacing-sm);
}

.bpn-tagrow__label {
    flex: 0 0 72px;
    color: var(--color-text-secondary);
}

.bpn-tagrow__chips {
    flex: 1;
    align-items: center;
    min-width: 0;
    /* Flat and lightly edged: these describe the book rather than ask for a click. */
    --box-shadow-raised: 0 0 transparent;
    --color-chip-neutral-border: var(--color-border-subtle);
}

.bpn-tagrow__icon {
    width: 12px;
    height: 12px;
    margin-inline-end: var(--spacing-2xs);
    vertical-align: -1px;
    color: var(--color-warning-object);
}

/* One line until the widths are known, so a long list doesn't flash open. */
.bpn-tagrow__chips--measuring {
    max-height: var(--control-height-small);
    overflow: hidden;
}

.bpn .bpn-tagrow__more {
    padding-inline: var(--spacing-2xs);
    font-size: var(--font-size-body-small);
    white-space: nowrap;
}
</style>
