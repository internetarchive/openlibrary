/**
 * The part of the autocompletes' recent values (recent-values.js) that runs on
 * every page. It stays small and loads recent-values.js only when a `__new__`
 * value is waiting for its key.
 */

/** Followed by the record type, the localStorage key of a RecentValueStore. */
export const RECENT_VALUES_PREFIX = 'ol.recent.';

/**
 * Get the logged-in patron's key from `<body data-user-key>`, which the site
 * shell sets exactly when the server recognised the session.
 * @returns {string} empty when logged out
 */
export function getCurrentUserKey() {
    return document.body?.dataset.userKey || '';
}

/**
 * Find the record types with a `__new__` value.
 * @returns {string[]} e.g. ['series']
 */
export function findTypesWithNewValues() {
    const types = [];
    try {
        for (let i = 0; i < window.localStorage.length; i++) {
            const storageKey = window.localStorage.key(i);
            if (!storageKey?.startsWith(RECENT_VALUES_PREFIX)) continue;
            const values = JSON.parse(window.localStorage.getItem(storageKey));
            if (Array.isArray(values) && values.some(value => value?.key === '__new__')) {
                types.push(storageKey.slice(RECENT_VALUES_PREFIX.length));
            }
        }
    } catch {
        // Unreadable storage holds nothing to resolve.
    }
    return types;
}

/** Remove every RecentValueStore's values. */
export function clearRecentValues() {
    try {
        const keys = [];
        for (let i = 0; i < window.localStorage.length; i++) {
            const key = window.localStorage.key(i);
            if (key?.startsWith(RECENT_VALUES_PREFIX)) keys.push(key);
        }
        keys.forEach(key => window.localStorage.removeItem(key));
    } catch {
        // Unreadable storage holds nothing to clear.
    }
}

/**
 * On every page load: when logged out, clear the recent values, since they
 * name what a patron worked on and must not be left for the next person on a
 * shared browser. Otherwise look up the keys of the `__new__` values: a save
 * that created a record lands on its book's page, where the record is the
 * patron's newest edit.
 * @param {() => Promise<{RecentValueStore: Function}>} [loadRecentValues] - imports recent-values.js
 * @returns {Promise<void>}
 */
export async function initRecentValues(loadRecentValues = () => import('./recent-values.js')) {
    const userKey = getCurrentUserKey();
    if (!userKey) {
        clearRecentValues();
        return;
    }
    const types = findTypesWithNewValues();
    if (!types.length) return;
    try {
        const { RecentValueStore } = await loadRecentValues();
        await Promise.all(types.map(type => new RecentValueStore(type).resolveNewValues(userKey)));
    } catch {
        // Storage only changes once a lookup returns, so this page just skips it.
    }
}
