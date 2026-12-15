<script setup>
import { TAGS } from '../strings.js';

defineProps({
    /** Where the content beside it comes from: "catalog", "text" or "sample". */
    kind: { type: String, required: true }
});
</script>

<template>
    <span class="bpn-tag" :class="`bpn-tag--${kind}`">{{ TAGS[kind] }}</span>
</template>
