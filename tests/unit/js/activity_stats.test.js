import { averageRating, metricBuckets, weeklyGrowth } from '../../../openlibrary/plugins/openlibrary/js/activity_stats.js';

const values = buckets => buckets.map(b => b.value);
const week = value => Array(7).fill(value);

describe('metricBuckets', () => {
    test('counts add up over a period', () => {
        expect(values(metricBuckets({ added: week(2) }, 'added', 7))).toEqual([14]);
    });

    test('people take the rolling window where one is kept', () => {
        const series = { people: week(5), people_7d: [1, 2, 3, 4, 5, 6, 30] };
        expect(values(metricBuckets(series, 'people', 7))).toEqual([30]);
        expect(values(metricBuckets(series, 'people', 1))).toEqual(week(5));
    });

    test('people without a window are averaged over the days counted', () => {
        expect(values(metricBuckets({ people: [null, null, null, null, null, 4, 8] }, 'people', 7))).toEqual([6]);
    });

    test('a metric with no data has no bars', () => {
        expect(metricBuckets({}, 'created', 7)).toEqual([]);
    });
});

describe('weeklyGrowth', () => {
    test('shares are of the lists made that week, ending at the last day with a figure', () => {
        const series = { growth_created: [...week(10), null, null], growth_two: [...week(3), null, null] };
        const [bucket] = weeklyGrowth(series, 'growth_two');
        expect(bucket).toEqual({ start: 0, end: 6, value: 30 });
    });

    test('a week with no new lists has no share', () => {
        expect(values(weeklyGrowth({ growth_created: week(0), growth_five: week(0) }, 'growth_five'))).toEqual([null]);
    });
});

describe('averageRating', () => {
    test('each star counts as many times as it was given', () => {
        const series = { rated: [4, 0], rated_1: [1, 0], rated_2: [0, 0], rated_3: [0, 0], rated_4: [0, 0], rated_5: [3, 0] };
        expect(values(averageRating(series, 1))).toEqual([4, null]);
        expect(values(averageRating(series, 2))).toEqual([4]);
    });
});
