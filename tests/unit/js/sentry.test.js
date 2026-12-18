import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

vi.mock('@sentry/browser', () => ({
    init: vi.fn(),
    browserTracingIntegration: vi.fn(() => ({ name: 'BrowserTracing' }))
}));

import * as Sentry from '@sentry/browser';
import initSentry from '../../../openlibrary/plugins/openlibrary/js/sentry.js';

function renderBlock(json) {
    document.head.innerHTML = `<script type="application/json" id="ol-sentry-config">${json}</script>`;
}

describe('initSentry', () => {
    beforeEach(() => {
        Sentry.init.mockClear();
    });

    afterEach(() => {
        document.head.innerHTML = '';
    });

    test('starts Sentry with the config from the page head', () => {
        renderBlock('{"dsn": "https://key@sentry.example/1", "environment": "testing", "release": "abc", "sampleRate": 0.5, "tracesSampleRate": 0.1}');

        initSentry();

        expect(Sentry.init).toHaveBeenCalledOnce();
        expect(Sentry.init.mock.calls[0][0]).toMatchObject({
            dsn: 'https://key@sentry.example/1',
            environment: 'testing',
            release: 'abc',
            sampleRate: 0.5,
            tracesSampleRate: 0.1
        });
    });

    test('does nothing when Sentry is disabled and the block is absent', () => {
        initSentry();
        expect(Sentry.init).not.toHaveBeenCalled();
    });

    test('does nothing when the config has no DSN', () => {
        renderBlock('{"environment": "testing"}');
        initSentry();
        expect(Sentry.init).not.toHaveBeenCalled();
    });

    test('does nothing when the block is not valid JSON', () => {
        renderBlock('{not json');
        initSentry();
        expect(Sentry.init).not.toHaveBeenCalled();
    });
});
