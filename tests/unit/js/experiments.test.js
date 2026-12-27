import { afterEach, describe, expect, test } from 'vitest';
import { getExperiment } from '../../../openlibrary/plugins/openlibrary/js/experiments.js';

function renderBlock(json) {
    document.head.innerHTML = `<script type="application/json" id="ol-experiments">${json}</script>`;
}

describe('getExperiment', () => {
    afterEach(() => {
        document.head.innerHTML = '';
    });

    test('returns the variant the server assigned', () => {
        renderBlock('{"new-nav": "treatment"}');
        expect(getExperiment('new-nav')).toBe('treatment');
    });

    test('falls back to control for an experiment not assigned', () => {
        renderBlock('{"new-nav": "treatment"}');
        expect(getExperiment('other')).toBe('control');
    });

    test('falls back to control on a page without the block', () => {
        expect(getExperiment('new-nav')).toBe('control');
    });

    test('falls back to control when the block is not valid JSON', () => {
        renderBlock('{not json');
        expect(getExperiment('new-nav')).toBe('control');
    });

    test('is exposed on window for scripts outside the bundle', () => {
        expect(window.getExperiment).toBe(getExperiment);
    });
});
