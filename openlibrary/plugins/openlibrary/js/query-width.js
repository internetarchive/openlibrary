const CJK_CHARACTER = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/gu;

/**
 * How specific a query is, in Latin letters: a CJK character carries a syllable or a whole
 * word, so it counts as two. 鲁迅 (4) is a full name, while "lu" (2) starts thousands of them.
 *
 * Only for deciding whether to search as someone types. A search they submit runs at any length.
 * @param {string} query
 * @returns {number}
 */
export function queryWidth(query) {
    const text = query.trim();
    return [...text].length + (text.match(CJK_CHARACTER)?.length ?? 0);
}
