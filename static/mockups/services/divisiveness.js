// Whether a work's ratings are split between love and hate, from its per-star rating counts (which
// search.json returns as ratings_count_1..5).
//
// The score is the variance of the star ratings over its maximum (4: half 1★, half 5★), so 0 means
// everyone agrees (all 3★ or all 5★ alike) and 1 is a perfect split. Counts are first smoothed
// towards the site-wide distribution, so one 1★ and one 5★ don't make a book divisive. OL ratings
// lean positive, so "hate" is judged relative to that: a divisive work needs about twice the
// site's share of 1-2★ ratings. It takes 100 ratings for a split to say more about the book than
// about who happened to rate it.

/** Share of 1..5★ ratings across OL works with >= 20 ratings (Dec 2026). */
const PRIOR = [0.052, 0.045, 0.15, 0.294, 0.459];
/** How many site-average ratings to blend in. */
const PRIOR_WEIGHT = 10;
export const MIN_RATINGS = 100;

/**
 * @typedef {object} Divisiveness
 * @property {number} score - 0 (consensus) to 1 (half 1★, half 5★)
 * @property {boolean} isDivisive - split enough, over enough ratings, to call it
 */

/**
 * @param {number[]} counts - ratings per star, [1★, 2★, 3★, 4★, 5★]
 * @returns {Divisiveness}
 */
export function computeDivisiveness(counts) {
    const n = counts.reduce((a, b) => a + b, 0);
    const p = counts.map((c, i) => (c + PRIOR_WEIGHT * PRIOR[i]) / (n + PRIOR_WEIGHT));
    const mean = p.reduce((s, pi, i) => s + (i + 1) * pi, 0);
    const score = p.reduce((s, pi, i) => s + (i + 1 - mean) ** 2 * pi, 0) / 4;
    const low = p[0] + p[1];
    const high = p[3] + p[4];
    return { score, isDivisive: n >= MIN_RATINGS && score >= 0.5 && low >= 0.2 && high >= 0.4 };
}
