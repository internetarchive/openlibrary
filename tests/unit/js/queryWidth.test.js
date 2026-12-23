import { queryWidth } from '../../../openlibrary/plugins/openlibrary/js/query-width.js';

test.each([
    ['', 0],
    ['  li ', 2],
    ['smith', 5],
    ['李', 2],
    ['鲁迅', 4],
    ['雪国', 4],
    ['ゆき', 4],
    ['김구', 4],
    ['ㅠㅠ', 4],
    ['〇〇', 4],
    // Bengali: NFC would split its second letter in two, and the server counts two.
    ['\u099C\u09DF', 2],
    ['𠮷', 2],
    ['李 a', 4]
])('queryWidth(%j) is %i', (query, width) => {
    expect(queryWidth(query)).toBe(width);
});
