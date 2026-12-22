<script setup>
import { ref, watch } from 'vue';

import { D } from '../strings.js';

const props = defineProps({
    /** The edition's page. */
    href: { type: String, required: true },
    /** Its {{cite book}} template; empty when there is none to offer. */
    citation: { type: String, default: '' }
});

const FORMATS = { RDF: 'rdf', JSON: 'json', OPDS: 'opds' };
const copied = ref(false);

watch(
    () => props.citation,
    () => {
        copied.value = false;
    }
);

async function copy() {
    try {
        await navigator.clipboard.writeText(props.citation);
        copied.value = true;
    } catch {
        // No clipboard permission. The code can still be selected.
    }
}
</script>

<template>
    <div class="bpn-exports bpn-sub">
        <span>{{ D.download }}</span>
        <a v-for="(extension, name) in FORMATS" :key="name" :href="`${href}.${extension}`" rel="nofollow">{{ name }}</a>
        <ol-popover v-if="citation" class="bpn-exports__cite" placement="top-end" :aria-label="D.citation" @ol-popover-close="copied = false">
            <!-- A slot of the ol-popover element, which v-slot cannot target. -->
            <!-- eslint-disable-next-line vue/no-deprecated-slot-attribute -->
            <button slot="trigger" type="button" class="bpn-link">{{ D.citation }}</button>
            <div class="bpn-exports__panel">
                <p class="bpn-sub">{{ D.citationIntro }}</p>
                <code class="bpn-exports__code">{{ citation }}</code>
                <div>
                    <ol-button size="small" @click="copy">
                        <!-- eslint-disable-next-line vue/no-deprecated-slot-attribute -->
                        <ol-icon slot="icon-start" :name="copied ? 'check' : 'copy'" size="sm" />
                        {{ copied ? D.citationCopied : D.citationCopy }}
                    </ol-button>
                </div>
            </div>
        </ol-popover>
    </div>
</template>

<style>
.bpn-exports {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: var(--spacing-2xs) var(--spacing-md);
    padding-block-start: var(--spacing-md);
    border-block-start: var(--border-divider);
}

.bpn-exports__cite {
    margin-inline-start: auto;
}

.bpn-exports__panel {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-sm);
    max-width: min(92vw, 480px);
    padding: var(--spacing-lg);
    font-size: var(--font-size-body-medium);
    color: var(--color-text);
}

.bpn-exports__code {
    max-height: 200px;
    padding: var(--spacing-sm);
    border-radius: var(--border-radius-button);
    background: var(--color-surface-sunken);
    overflow: auto;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
}
</style>
