/**
 * The logic behind the text-style audit that needs no rendered page: selector
 * specificity for the cascade replay, the marker values that tie a computed
 * style back to a design token, and the grouping of scanned text into rows.
 */
import { compare, specificity, splitSelectorList } from '../../../openlibrary/plugins/openlibrary/js/design-system/text-styles/cascade.js';
import {
    aliasChain,
    arrange,
    groupStyles,
    rampBySize,
    summarize,
    tokensWithValue
} from '../../../openlibrary/plugins/openlibrary/js/design-system/text-styles/model.js';
import { decode, markerFor, primaryFamily } from '../../../openlibrary/plugins/openlibrary/js/design-system/text-styles/scan.js';

describe('splitSelectorList', () => {
    test('splits on top-level commas only', () => {
        expect(splitSelectorList('h1, .a:is(b, c) > d, [title="x, y"]')).toEqual(['h1', '.a:is(b, c) > d', '[title="x, y"]']);
    });
});

describe('specificity', () => {
    test.each([
        ['h1', [0, 0, 1]],
        ['.card h2.title', [0, 2, 1]],
        ['#nav a:hover', [1, 1, 1]],
        ['input[type="text"]::placeholder', [0, 1, 2]],
        ['*', [0, 0, 0]],
        [':where(.a, #b) p', [0, 0, 1]],
        [':is(.a, #b) p', [1, 0, 1]],
        ['li:not(.done)', [0, 1, 1]],
        [':host', [0, 1, 0]],
        [':host([size="small"])', [0, 2, 0]],
        ['::slotted(.label)', [0, 1, 1]],
        ['li:nth-child(2n of .on)', [0, 2, 1]]
    ])('%s', (selector, expected) => {
        expect(specificity(selector)).toEqual(expected);
    });

    test('an id outranks any number of classes', () => {
        expect(compare(specificity('#a'), specificity('.a.b.c.d'))).toBeGreaterThan(0);
    });
});

describe('token markers', () => {
    const size = { name: '--font-size-body-medium', kind: 'size', value: '14px' };
    const weight = { name: '--font-weight-semibold', kind: 'weight', value: '600' };

    test('each token of a kind gets its own stand-in value', () => {
        expect(markerFor(size, 0)).toBe('14.01px');
        expect(markerFor(size, 4)).toBe('14.05px');
        expect(markerFor(weight, 2)).toBe('903');
        expect(markerFor({ kind: 'family', value: 'Literata, serif' }, 1)).toBe('"ol-token-1", Literata, serif');
    });

    test('a value that is not a plain length has no stand-in', () => {
        expect(markerFor({ kind: 'size', value: 'clamp(1rem, 2vw, 2rem)' }, 0)).toBeNull();
        expect(markerFor({ kind: 'case', value: 'uppercase' }, 5)).toBeNull();
    });

    test('a value the markers did not move uses no token', () => {
        expect(decode('size', { sizePx: 14 }, { sizePx: 14 }, [{ token: size, marker: '14.01px' }])).toBeNull();
    });

    test('a value that moved to a marker is that token', () => {
        expect(decode('size', { sizePx: 14 }, { sizePx: 14.01 }, [{ token: size, marker: '14.01px' }])).toEqual({ token: '--font-size-body-medium' });
    });

    test('a value that moved somewhere else is derived from a token', () => {
        // 0.85em under a parent sized by the token.
        expect(decode('size', { sizePx: 11.9 }, { sizePx: 11.9085 }, [{ token: size, marker: '14.01px' }])).toEqual({ derived: true });
    });

    test('`bolder` over a token weight keeps the marker but is not the token', () => {
        const markers = [{ token: { name: '--font-weight-regular', kind: 'weight', value: '400' }, marker: '901' }];
        expect(decode('weight', { weight: 700 }, { weight: 901 }, markers)).toEqual({ derived: true });
        expect(decode('weight', { weight: 400 }, { weight: 901 }, markers)).toEqual({ token: '--font-weight-regular' });
    });

    test('a family is matched on the first font of the stack', () => {
        const markers = [
            {
                token: { name: '--font-family-body', kind: 'family', value: 'Schibsted Grotesk, sans-serif' },
                marker: '"ol-token-0", Schibsted Grotesk, sans-serif'
            }
        ];
        const marked = { stack: '"ol-token-0", "Schibsted Grotesk", sans-serif', family: primaryFamily('"ol-token-0", "Schibsted Grotesk", sans-serif') };
        expect(decode('family', { stack: '"Schibsted Grotesk", sans-serif' }, marked, markers)).toEqual({ token: '--font-family-body' });
    });
});

const TOKENS = [
    { name: '--font-size-body-medium', kind: 'size', raw: '14px', value: '14px' },
    { name: '--font-size-label-medium', kind: 'size', raw: '12px', value: '12px' },
    { name: '--font-size-overline', kind: 'size', raw: 'var(--font-size-label-medium)', value: '12px' },
    { name: '--font-size-fluid', kind: 'size', raw: 'clamp(1rem, 2vw, 2rem)', value: 'clamp(16px, 2vw, 32px)' },
    { name: '--font-weight-medium', kind: 'weight', raw: '500', value: '500' }
];

describe('tokens', () => {
    test('rampBySize lists the tokens at each pixel size', () => {
        const ramp = rampBySize(TOKENS);
        expect(ramp.get(12)).toEqual(['--font-size-label-medium', '--font-size-overline']);
        expect(ramp.has(16)).toBe(false);
    });

    test('aliasChain follows a role token to the step it points at', () => {
        expect(aliasChain('--font-size-overline', TOKENS)).toEqual(['--font-size-label-medium']);
        expect(aliasChain('--font-size-body-medium', TOKENS)).toEqual([]);
    });

    test('tokensWithValue offers the ramp step, not the roles built on it', () => {
        expect(tokensWithValue('size', 12, TOKENS)).toEqual(['--font-size-label-medium']);
        expect(tokensWithValue('weight', 500, TOKENS)).toEqual(['--font-weight-medium']);
        expect(tokensWithValue('color', 'rgb(0, 0, 0)', TOKENS)).toEqual([]);
    });
});

function occurrence(page, values = {}, tokens = {}) {
    return {
        page,
        text: 'A line of sample text',
        kind: 'text',
        desc: 'p.sample',
        path: 'main',
        fallback: false,
        values: {
            stack: 'Literata, serif',
            family: 'Literata',
            size: 14,
            weight: 400,
            italic: false,
            lh: 1.5,
            ls: 0,
            case: 'none',
            color: 'rgb(0, 0, 0)',
            ...values
        },
        tokens
    };
}

const ON_TOKENS = {
    family: { token: '--font-family-body' },
    size: { token: '--font-size-body-medium' },
    weight: { token: '--font-weight-regular' },
    lh: { token: '--line-height-normal' }
};

describe('groupStyles', () => {
    test('text set alike is one row, counted per page', () => {
        const rows = groupStyles([occurrence(0), occurrence(0), occurrence(1), occurrence(0, { size: 16 })]);
        expect(rows).toHaveLength(2);
        const row = rows.find(candidate => candidate.size === 14);
        expect(row.occurrences).toHaveLength(3);
        expect(row.pages).toEqual([
            [0, 2],
            [1, 1]
        ]);
    });

    test('colour only tells styles apart when asked to', () => {
        const pair = [occurrence(0), occurrence(0, { color: 'rgb(255, 0, 0)' })];
        expect(groupStyles(pair)).toHaveLength(1);
        expect(groupStyles(pair, { family: true, weight: true, italic: true, lh: true, ls: true, case: true, color: true })).toHaveLength(2);
    });

    test('size always splits, even with every other property merged', () => {
        expect(groupStyles([occurrence(0), occurrence(0, { size: 13, weight: 700 }), occurrence(0, { weight: 700 })], {})).toHaveLength(2);
    });

    test('a row is on tokens only when family, size, weight and line height all are', () => {
        const [on] = groupStyles([occurrence(0, {}, ON_TOKENS)]);
        expect(on.tokenState).toBe('on');
        const [mixed] = groupStyles([occurrence(0, {}, { ...ON_TOKENS, lh: null })]);
        expect(mixed.tokenState).toBe('mixed');
        const [off] = groupStyles([occurrence(0, {}, { size: { derived: true } })]);
        expect(off.tokenState).toBe('off');
        expect(off.sources.size[0]).toEqual({ status: 'derived', label: '14px', count: 1 });
    });

    test('rows one property apart at the same size point at each other', () => {
        const rows = groupStyles([
            occurrence(0),
            occurrence(0, { weight: 500 }),
            occurrence(0, { weight: 500, lh: 1.2 }),
            occurrence(0, { size: 15, weight: 500 })
        ]);
        const regular = rows.find(row => row.size === 14 && row.values.weight[0][0] === 400);
        expect(regular.near).toHaveLength(1);
        expect(regular.near[0][0].values.weight[0][0]).toBe(500);
        expect(regular.near[0][1].id).toBe('weight');
        expect(rows.find(row => row.size === 15).near).toEqual([]);
    });
});

describe('arrange', () => {
    const rows = groupStyles([
        occurrence(0, { size: 12 }),
        occurrence(0, { size: 32 }, ON_TOKENS),
        occurrence(0, { size: 20 }),
        occurrence(1, { size: 20 }),
        { ...occurrence(1, { size: 20 }), text: 'Borrow', desc: 'ol-button label' }
    ]);

    test('sorts by size either way, or by use', () => {
        expect(arrange(rows).map(row => row.size)).toEqual([32, 20, 12]);
        expect(arrange(rows, { sort: 'smallest' }).map(row => row.size)).toEqual([12, 20, 32]);
        expect(arrange(rows, { sort: 'used' })[0].size).toBe(20);
    });

    test('filters by token use', () => {
        expect(arrange(rows, { tokens: 'on' }).map(row => row.size)).toEqual([32]);
        expect(arrange(rows, { tokens: 'off' }).map(row => row.size)).toEqual([20, 12]);
    });

    test('searches the text, the element and the token names', () => {
        expect(arrange(rows, { query: 'borrow' }).map(row => row.size)).toEqual([20]);
        expect(arrange(rows, { query: 'OL-BUTTON' }).map(row => row.size)).toEqual([20]);
        expect(arrange(rows, { query: 'body-medium' }).map(row => row.size)).toEqual([32]);
    });
});

describe('summarize', () => {
    test('counts what is in use and how much of it comes from tokens', () => {
        const rows = groupStyles([occurrence(0, {}, ON_TOKENS), occurrence(0, { size: 13, weight: 700 })]);
        const summary = summarize(rows, rampBySize(TOKENS));
        expect(summary).toMatchObject({ styles: 2, uses: 2, weights: 2, families: 1, offRamp: 1, tokenShare: 0.5, onTokens: 1 });
        expect(summary.sizes).toEqual([
            [14, 1],
            [13, 1]
        ]);
    });
});
