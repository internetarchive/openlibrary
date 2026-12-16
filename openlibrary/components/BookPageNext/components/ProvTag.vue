<script setup>
import { inject } from 'vue';

import { TAGS } from '../strings.js';

const store = inject('bookPage');

defineProps({
    /** Where the content beside it comes from: "catalog", "text" or "sample". */
    kind: { type: String, required: true }
});
</script>

<template>
    <span v-if="store.showSources || kind === 'sample'" class="bpn-tag" :class="`bpn-tag--${kind}`">{{ TAGS[kind] }}</span>
</template>
