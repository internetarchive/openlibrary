/**
 * Values a patron recently set in an autocomplete field, remembered across
 * page loads the way a browser remembers form entries: per device, the last
 * three.
 *
 * A store holds one type of record, e.g. 'series', whose keys look like
 * `/series/OL1L`. It lives in localStorage under `ol.recent.<type>` as
 * `[{ key, name }]`, most recent first. It holds only the logged-in patron's
 * values: every logged-out page load clears it (see recent-values-boot.js),
 * and switching accounts always passes through one.
 *
 * A "Create a new record" pick is stored with key `__new__` and the typed name,
 * since the record has no key until the save creates it. The next page load
 * (normally the saved book's page, see recent-values-boot.js) looks the key up
 * once. Until then it is never offered, since picking it would create the
 * record a second time.
 */

import { RECENT_VALUES_PREFIX } from './recent-values-boot.js';

/**
 * Fetch the keys of the records with a key prefix that a user created
 * (revision 1 in their recent edit-book changesets), newest first.
 * @param {string} userKey
 * @param {string} keyPrefix - e.g. '/series/'
 * @returns {Promise<string[]>}
 */
async function fetchCreatedKeys(userKey, keyPrefix) {
    const params = new URLSearchParams({ author: userKey, limit: '20' });
    const response = await fetch(`/recentchanges/edit-book.json?${params}`);
    if (!response.ok) throw new Error(`recentchanges ${response.status}`);
    const keys = [];
    for (const changeset of await response.json()) {
        if (changeset.author?.key !== userKey) continue;
        for (const change of changeset.changes || []) {
            if (change.revision === 1 && change.key?.startsWith(keyPrefix)) keys.push(change.key);
        }
    }
    return keys;
}

/** The logged-in patron's recent values of one type of record. */
export class RecentValueStore {
    /**
     * @param {string} type - the records' type, e.g. 'series' for keys like `/series/OL1L`
     */
    constructor(type) {
        this.storageKey = RECENT_VALUES_PREFIX + type;
        this.keyPrefix = `/${type}/`;
    }

    /**
     * Read the stored values, `__new__` ones included. Unreadable storage, or
     * anything but an array, counts as empty: recent values are a convenience,
     * not worth an error.
     * @returns {Array<{key: string, name: string}>}
     */
    #readValues() {
        try {
            const values = JSON.parse(window.localStorage.getItem(this.storageKey));
            return Array.isArray(values) ? values.filter(value => value?.key) : [];
        } catch {
            return [];
        }
    }

    /**
     * Replace the stored values, keeping the three most recent.
     * @param {Array<{key: string, name: string}>} values
     */
    #writeValues(values) {
        try {
            window.localStorage.setItem(this.storageKey, JSON.stringify(values.slice(0, 3)));
        } catch {
            // Unwritable storage: nothing is remembered.
        }
    }

    /**
     * Get the values the patron can pick again, most recent first.
     * @returns {Array<{key: string, name: string}>}
     */
    getRecentValues() {
        return this.#readValues().filter(value => value.key !== '__new__');
    }

    /**
     * Add a value the patron just set, as the most recent. A `__new__` value is
     * kept under its name until resolveNewValues looks up its key.
     * @param {{key: string, name: string}} value
     */
    addRecentValue({ key, name }) {
        if (!key) return;
        const sameName = value => value.name.trim().toLowerCase() === name.trim().toLowerCase();
        const others = this.#readValues().filter(value => (key === '__new__' ? !(value.key === '__new__' && sameName(value)) : value.key !== key));
        this.#writeValues([{ key, name }, ...others]);
    }

    /**
     * Look up the keys of the `__new__` values, once: each, most recent first,
     * takes the newest record the patron created that isn't already
     * remembered. One left unmatched, or every one if the lookup fails, is
     * removed, since retrying on every page load would never end.
     *
     * Storage is re-read before writing and only the `__new__` values looked up
     * here are changed, so what another tab wrote meanwhile isn't overwritten.
     * @param {string} userKey - the logged-in patron, whose changes are looked up
     * @returns {Promise<void>}
     */
    async resolveNewValues(userKey) {
        const values = this.#readValues();
        const newNames = values.filter(value => value.key === '__new__').map(value => value.name);
        if (!newNames.length) return;

        const remembered = new Set(values.map(value => value.key));
        let created = [];
        try {
            created = (await fetchCreatedKeys(userKey, this.keyPrefix)).filter(key => !remembered.has(key));
        } catch {
            // Treated like no match.
        }
        const keyByName = new Map(newNames.map((name, i) => [name, created[i]]));

        const current = this.#readValues();
        const updated = current.flatMap(value => {
            if (value.key !== '__new__' || !keyByName.has(value.name)) return [value];
            const key = keyByName.get(value.name);
            return key && !current.some(other => other.key === key) ? [{ key, name: value.name }] : [];
        });
        this.#writeValues(updated);
    }
}
