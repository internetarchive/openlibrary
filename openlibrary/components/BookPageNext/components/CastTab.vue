<script setup>
import { computed, inject, ref } from 'vue';

import { stripCells } from '../book.js';
import { F, S } from '../strings.js';
import ProvTag from './ProvTag.vue';

const store = inject('bookPage');
const cast = computed(() => store.book.cast);
const selectedId = ref(null);

const cells = vals => stripCells(vals, cast.value, F.chapter, F.mentions);
const rows = computed(() => cast.value.rows.map(row => ({ ...row, cells: cells(row.vals) })));
const places = computed(() => cast.value.places.map(place => ({ ...place, cells: cells(place.vals) })));
const selected = computed(() => rows.value.find(row => row.id === selectedId.value) || rows.value[0]);

const graph = computed(() => {
    const g = cast.value.graph;
    if (!g) return null;
    const id = selected.value.id;
    const linked = new Set([id]);
    let path = '';
    for (const edge of g.edges) {
        if (edge.a === id || edge.b === id) {
            linked.add(edge.a);
            linked.add(edge.b);
            path += edge.d;
        }
    }
    return { ...g, path, nodes: g.nodes.map(node => ({ ...node, on: node.id === id, linked: linked.has(node.id) })) };
});
</script>

<template>
    <div class="bpn-stack">
        <div class="bpn-grid bpn-grid--top">
            <div class="bpn-card bpn-cast__list">
                <div class="bpn-card__head">
                    <div>
                        <h3>{{ cast.h }}</h3>
                        <span class="bpn-sub">{{ cast.sub }}. {{ cast.unitNote }}</span>
                    </div>
                    <ProvTag :kind="cast.tag" />
                </div>
                <div class="bpn-cast__rows">
                    <button v-for="row in rows" :key="row.id" class="bpn-cast__row" :aria-pressed="row.id === selected.id" @click="selectedId = row.id">
                        <span class="bpn-cast__name">{{ row.name }}</span>
                        <span class="bpn-strip">
                            <span
                                v-for="(cell, i) in row.cells"
                                :key="i"
                                class="bpn-strip__cell"
                                :class="{ 'bpn-strip__cell--gap': cell.gap }"
                                :title="cell.tip"
                                ><span class="bpn-strip__fill" :style="{ opacity: cell.alpha }"
                            /></span>
                        </span>
                        <span v-if="row.total" class="bpn-cast__total bpn-sub">{{ row.total }}</span>
                    </button>
                </div>
            </div>

            <div class="bpn-card bpn-cast__detail">
                <div>
                    <h3>{{ selected.name }}</h3>
                    <p>{{ selected.role }}</p>
                </div>
                <dl class="bpn-cast__stats">
                    <div v-for="stat in selected.stats" :key="stat.k">
                        <dt class="bpn-overline">{{ stat.k }}</dt>
                        <dd class="bpn-get__title">{{ stat.v }}</dd>
                    </div>
                </dl>
                <p v-if="selected.withLine"><span class="bpn-get__title">{{ S.mostOftenWith }}</span> {{ selected.withLine }}</p>
                <div v-if="graph" class="bpn-cast__graphwrap">
                    <div class="bpn-scroll">
                        <div class="bpn-cast__graph">
                            <svg aria-hidden="true" width="440" height="350" viewBox="0 0 440 350">
                                <path class="bpn-cast__edge bpn-cast__edge--1" :d="graph.p1" />
                                <path class="bpn-cast__edge bpn-cast__edge--2" :d="graph.p2" />
                                <path class="bpn-cast__edge bpn-cast__edge--3" :d="graph.p3" />
                                <path class="bpn-cast__edge bpn-cast__edge--on" :d="graph.path" />
                            </svg>
                            <button
                                v-for="node in graph.nodes"
                                :key="node.id"
                                class="bpn-cast__node"
                                :class="{ 'bpn-cast__node--on': node.on, 'bpn-cast__node--linked': node.linked }"
                                :style="{ insetInlineStart: `${node.left}px`, top: `${node.top}px`, width: `${node.size}px`, height: `${node.size}px` }"
                                :aria-pressed="node.on"
                                :aria-label="node.id"
                                @click="selectedId = node.id"
                            >
                                <span class="bpn-cast__nodelabel">{{ node.id }}</span>
                            </button>
                        </div>
                    </div>
                    <span class="bpn-sub">{{ cast.graphNote }} {{ S.selectTies }}</span>
                </div>
            </div>
        </div>

        <div class="bpn-card">
            <div class="bpn-card__head">
                <div>
                    <h3>{{ cast.placesH }}</h3>
                    <span class="bpn-sub">{{ cast.placesSub }}</span>
                </div>
                <ProvTag :kind="cast.tag" />
            </div>
            <div class="bpn-rows">
                <div v-for="place in places" :key="place.name" class="bpn-cast__place">
                    <div class="bpn-cast__placename">
                        <div class="bpn-get__title">{{ place.name }}</div>
                        <div class="bpn-sub">{{ place.role }}</div>
                    </div>
                    <span class="bpn-strip bpn-strip--places">
                        <span v-for="(cell, i) in place.cells" :key="i" class="bpn-strip__cell" :class="{ 'bpn-strip__cell--gap': cell.gap }" :title="cell.tip"
                            ><span class="bpn-strip__fill" :style="{ opacity: cell.alpha }"
                        /></span>
                    </span>
                </div>
            </div>
        </div>
    </div>
</template>

<style>
.bpn-cast__list {
    flex: 3 1 520px;
}

.bpn-cast__detail {
    flex: 2 1 460px;
}

.bpn-cast__rows {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-3xs);
}

.bpn-cast__row {
    display: flex;
    align-items: center;
    gap: var(--spacing-md);
    width: 100%;
    min-height: var(--menu-row-height);
    padding: var(--spacing-xs) var(--spacing-sm);
    border: 0;
    border-radius: var(--border-radius-menu-row);
    background: none;
    font: inherit;
    color: inherit;
    text-align: start;
    cursor: pointer;
}

.bpn-cast__row[aria-pressed='true'] {
    background: var(--color-control-selected-bg);
    color: var(--color-link);
}

@media (hover: hover) and (pointer: fine) {
    .bpn-cast__row:hover {
        background: var(--color-hover-overlay);
    }

    .bpn-cast__row[aria-pressed='true']:hover {
        background: var(--color-control-selected-bg-hover);
    }
}

.bpn-cast__name {
    flex: 0 0 150px;
    min-width: 0;
    font-weight: var(--font-weight-medium);
}

.bpn-cast__total {
    flex: 0 0 34px;
    text-align: end;
    font-variant-numeric: tabular-nums;
}

.bpn .bpn-cast__stats {
    display: flex;
    flex-wrap: wrap;
    gap: var(--spacing-sm) var(--spacing-2xl);
    margin: 0;
}

.bpn-cast__stats dd {
    margin: 0;
}

.bpn-cast__graphwrap {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-xs);
    padding-block-start: var(--spacing-md);
    border-block-start: var(--border-divider);
}

.bpn-cast__graph {
    position: relative;
    width: 440px;
    height: 350px;
    margin-inline: auto;
}

.bpn-cast__graph svg {
    position: absolute;
    inset: 0;
}

.bpn-cast__edge {
    fill: none;
    stroke: var(--color-border-subtle);
    stroke-width: 1.25;
}

.bpn-cast__edge--2 {
    stroke: var(--color-border-muted);
    stroke-width: 2.5;
}

.bpn-cast__edge--3 {
    stroke: var(--color-icon-muted);
    stroke-width: 4.5;
}

.bpn-cast__edge--on {
    stroke: var(--color-primary);
    stroke-width: 2;
    stroke-linecap: round;
}

.bpn-cast__node {
    position: absolute;
    padding: 0;
    border: var(--border-width-thick) solid var(--color-border-muted);
    border-radius: var(--border-radius-circle);
    background: var(--color-control-track-sunken);
    color: var(--color-text-secondary);
    cursor: pointer;
}

.bpn-cast__node--linked {
    border-color: var(--color-primary);
    background: var(--color-info-border);
    color: var(--color-text-heading);
}

.bpn-cast__node--on {
    border-color: var(--color-primary-active);
    background: var(--color-primary);
}

.bpn-cast__nodelabel {
    position: absolute;
    top: 100%;
    inset-inline-start: 50%;
    margin-block-start: var(--spacing-3xs);
    padding-inline: var(--spacing-3xs);
    border-radius: var(--border-radius-xs);
    background: color-mix(in srgb, var(--color-surface) 85%, transparent);
    font-family: var(--font-family-body);
    font-size: var(--font-size-label-medium);
    white-space: nowrap;
    transform: translateX(-50%);
}

.bpn-cast__node:dir(rtl) .bpn-cast__nodelabel {
    transform: translateX(50%);
}

.bpn-cast__place {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--spacing-2xs) var(--spacing-xl);
}

.bpn-cast__placename {
    flex: 1 1 280px;
    min-width: 0;
}

.bpn-cast__place .bpn-strip {
    flex: 2 1 420px;
}
</style>
