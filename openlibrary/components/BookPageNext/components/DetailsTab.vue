<script setup>
import { computed, inject, ref, watch } from 'vue';

import { isReadable, siteFor } from '../book.js';
import { useBookFill } from '../bookFill.js';
import { buildDetails } from '../details.js';
import { fetchRecords } from '../live.js';
import { D, S } from '../strings.js';
import DetailRows from './DetailRows.vue';
import ProvTag from './ProvTag.vue';
import RecordExports from './RecordExports.vue';

const store = inject('bookPage');
const book = computed(() => store.book);
const edition = computed(() => store.edition);
const records = ref(null);
const failed = ref(false);

const site = computed(() => siteFor({ demo: book.value.demo }));
const recordHref = computed(() => `${site.value}/books/${edition.value.key}`);
const workHref = computed(() => `${site.value}${book.value.workKey}`);
const actions = computed(() => store.actions[edition.value?.key]);
const canSync = computed(() => !!actions.value?.can_sync_ocaid);
const heading = computed(() => [edition.value?.year, edition.value?.publisher].filter(Boolean).join(' · '));

watch(
    () => [book.value.workKey, edition.value?.key],
    async ([workKey, editionKey], _previous, onCleanup) => {
        let stale = false;
        onCleanup(() => {
            stale = true;
        });
        records.value = null;
        failed.value = false;
        if (!editionKey) return;
        try {
            const found = await fetchRecords([`/books/${editionKey}`, workKey], { demo: book.value.demo });
            if (!stale) records.value = found;
        } catch {
            if (!stale) failed.value = true;
        }
    },
    { immediate: true }
);

const details = computed(
    () =>
        records.value &&
        buildDetails(...records.value, {
            labels: store.catalogLabels,
            uiLang: store.uiLang,
            readable: isReadable(edition.value) || canSync.value
        })
);
const { fillRows } = useBookFill(store);
const ocaid = computed(() => records.value?.[0].ocaid);
</script>

<template>
    <p v-if="failed" class="bpn-status" role="alert">{{ D.loadError }}</p>
    <p v-else-if="!details" class="bpn-status" role="status">{{ S.loading }}</p>
    <div v-else class="bpn-stack">
        <div class="bpn-card">
            <div class="bpn-card__head">
                <div>
                    <h3>{{ D.thisEdition }}</h3>
                    <span class="bpn-sub">{{ heading }} <button class="bpn-link" @click="store.showEditions()">{{ S.changeEdition }}</button></span>
                </div>
                <div class="bpn-filters">
                    <ProvTag kind="catalog" />
                    <ol-button size="small" :href="`${recordHref}?m=history`">{{ D.history }}</ol-button>
                    <ol-button size="small" :href="`${recordHref}/edit`">{{ D.edit }}</ol-button>
                </div>
            </div>
            <div class="bpn-details__columns">
                <DetailRows :title="D.publication" :rows="fillRows(details.edition)" />
                <DetailRows :title="D.physical" :rows="fillRows(details.physical)" />
                <DetailRows :title="D.classifications" :rows="details.classifications" />
                <DetailRows :title="D.editionIds" :rows="details.editionIds" />
                <div v-if="details.notes" class="bpn-details__group">
                    <h4>{{ D.notes }}</h4>
                    <p class="bpn-details__prose">{{ details.notes }}</p>
                </div>
                <div v-if="details.sources.length" class="bpn-details__group">
                    <h4>{{ D.sources }}</h4>
                    <ul class="bpn-details__list">
                        <li v-for="source in details.sources" :key="source.id">
                            <a :href="source.href">{{ source.name }}</a>
                            <template v-if="source.record"> · <a :href="source.record" rel="nofollow">{{ D.viewRecord }}</a></template>
                        </li>
                    </ul>
                </div>
                <div v-if="canSync && ocaid" class="bpn-details__group">
                    <h4>{{ D.librarianTools }}</h4>
                    <div class="bpn-filters">
                        <ol-button size="small" :href="`/admin/sync?edition_id=${edition.key}`">{{ D.syncOcaid }}</ol-button>
                        <ol-button size="small" :href="`https://archive.org/details/${encodeURIComponent(ocaid)}`">{{ D.viewOnArchive }}</ol-button>
                    </div>
                </div>
            </div>
            <RecordExports :href="recordHref" :citation="actions?.citation" />
        </div>

        <div class="bpn-card">
            <div class="bpn-card__head">
                <div>
                    <h3>{{ D.allEditions }}</h3>
                    <span class="bpn-sub">{{ D.allEditionsSub }}</span>
                </div>
                <div class="bpn-filters">
                    <ProvTag kind="catalog" />
                    <ol-button size="small" :href="`${workHref}?m=history`">{{ D.history }}</ol-button>
                    <ol-button size="small" :href="`${workHref}/edit`">{{ D.edit }}</ol-button>
                </div>
            </div>
            <div class="bpn-details__columns">
                <div v-if="!book.summary" class="bpn-details__group">
                    <h4>{{ D.description }}</h4>
                    <p>{{ D.noDescription }} <a :href="`${recordHref}/edit#about/about`" rel="nofollow">{{ D.addDescription }}</a></p>
                </div>
                <DetailRows :title="D.workIds" :rows="details.workIds" />
                <DetailRows :title="D.languages" :rows="details.work" />
                <div v-if="details.links.length" class="bpn-details__group">
                    <h4>{{ D.links }}</h4>
                    <ul class="bpn-details__list">
                        <li v-for="link in details.links" :key="link.href"><a :href="link.href">{{ link.text }}</a></li>
                    </ul>
                </div>
                <div v-if="details.excerpts.length" class="bpn-details__group">
                    <h4>{{ D.excerpts }}</h4>
                    <blockquote v-for="(excerpt, i) in details.excerpts" :key="i">
                        <p class="bpn-serif bpn-details__prose">{{ excerpt.text }}</p>
                        <footer v-if="excerpt.note" class="bpn-sub">{{ excerpt.note }}</footer>
                    </blockquote>
                </div>
            </div>
        </div>
    </div>
</template>

<style>
.bpn-details__columns {
    columns: 2 360px;
    column-gap: var(--spacing-4xl);
}

.bpn-details__columns > * {
    break-inside: avoid;
    margin-block-end: var(--spacing-2xl);
}

.bpn-details__prose {
    white-space: pre-line;
    overflow-wrap: anywhere;
}

.bpn .bpn-details__list {
    list-style: none;
}

.bpn-details__list li {
    padding-block: var(--spacing-2xs);
    overflow-wrap: anywhere;
}
</style>
