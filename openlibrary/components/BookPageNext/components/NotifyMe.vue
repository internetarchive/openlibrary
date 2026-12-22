<script setup>
import { computed, inject } from 'vue';

import { S } from '../strings.js';

const props = defineProps({
    label: { type: String, default: '' },
    /** What the reader is signing up for, under the button. */
    note: { type: String, default: '' }
});

const store = inject('bookPage');
const on = computed(() => !!store.notified[store.book.id]);
const text = computed(() => (on.value ? S.notifyOn : props.label || S.notify));
</script>

<template>
    <div v-if="store.showNotify" class="bpn-access">
        <ol-toggle variant="button" :label="text" :checked="on || null" @ol-toggle-change="store.notified[store.book.id] = $event.detail.checked" />
        <span v-if="on || note" class="bpn-meta bpn-access__note">{{ on ? S.notifyOnNote : note }}</span>
    </div>
</template>
