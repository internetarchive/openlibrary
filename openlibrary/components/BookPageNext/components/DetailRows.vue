<script setup>
import { D } from '../strings.js';

defineProps({
    title: { type: String, required: true },
    /** An empty row shows an "Add" button; `fillable` says whether it opens the book-fill drawer (js/book-fill.js). */
    rows: { type: Array, required: true }
});
</script>

<template>
    <div v-if="rows.length" class="bpn-details__group">
        <h4>{{ title }}</h4>
        <dl class="bpn-details__rows">
            <div v-for="(row, i) in rows" :key="i" class="bpn-details__row">
                <dt>{{ row.label }}</dt>
                <dd>
                    <ol-button
                        v-if="!row.values.length"
                        class="bpn-details__add"
                        variant="ghost"
                        size="small"
                        :aria-label="D.fillFields[row.field]"
                        :data-book-fill="row.fillable ? row.field : null"
                    >
                        <!-- A slot of the ol-button element, which v-slot cannot target. -->
                        <!-- eslint-disable-next-line vue/no-deprecated-slot-attribute -->
                        <ol-icon slot="icon-start" name="plus" size="sm" />
                        {{ D.add }}
                    </ol-button>
                    <template v-for="(value, n) in row.values" :key="n"
                        ><template v-if="n">, </template><a v-if="value.href" :href="value.href">{{ value.text }}</a
                        ><template v-else>{{ value.text }}</template></template
                    >
                </dd>
            </div>
        </dl>
    </div>
</template>

<style>
.bpn-details__group {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-xs);
}

.bpn .bpn-details__group h4 {
    font-size: var(--font-size-title-medium);
}

.bpn-details__rows {
    margin: 0;
}

.bpn-details__row {
    display: flex;
    gap: var(--spacing-md);
    padding-block: var(--spacing-xs);
    border-block-start: 1px solid var(--color-border-extra-subtle);
}

.bpn-details__row dt {
    flex: 0 0 38%;
    color: var(--color-text-secondary);
}

.bpn-details__row dd {
    flex: 1;
    min-width: 0;
    margin: 0;
    overflow-wrap: anywhere;
}

/* Pulled out by its own padding, so the row keeps its height and the icon lines up with the values. */
.bpn-details__add {
    margin-block: calc(-1 * var(--spacing-2xs));
    margin-inline-start: calc(-1 * var(--spacing-sm));
}
</style>
