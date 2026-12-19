/**
 * Keeps the Details tab's empty rows in step with the page's book-fill drawer (js/book-fill.js), which lives
 * outside the component and reports back with `ol-book-fill-change`.
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';

/**
 * @param {Array<object>} rows - from buildDetails
 * @param {object} state
 * @param {Object<string, string>|undefined} state.fill - the fields the reader can fill in; undefined until known
 * @param {Object<string, string|null>} state.settled - fields dealt with here: the saved value, or null when not found
 * @param {boolean} state.signedIn
 */
export function applyFill(rows, { fill, settled, signedIn }) {
    return rows.flatMap(row => {
        if (row.values.length) return [row];
        if (settled[row.field]) return [{ ...row, values: [{ text: settled[row.field] }] }];
        const fillable = !!fill && row.field in fill;
        // The server leaves out a field this reader already looked for and could not find.
        const setAside = settled[row.field] === null || (signedIn && fill && !fillable);
        return setAside ? [] : [{ ...row, fillable }];
    });
}

export function useBookFill(store) {
    const signedIn = !!document.body.dataset.userKey;
    const editionKey = computed(() => store.edition?.key);
    const settled = ref({});

    function onChange({ detail }) {
        const next = { ...settled.value };
        if (detail.outcome === 'undone') delete next[detail.field];
        else next[detail.field] = detail.outcome === 'saved' ? detail.value : null;
        settled.value = next;
    }

    watch(
        editionKey,
        key => {
            settled.value = {};
            const drawer = document.querySelector('[data-book-fill-drawer]');
            if (!drawer || !key) return;
            // Open, it would go on asking about the edition that was on show.
            drawer.open = false;
            drawer.dataset.url = `/tasks/fill/${key}`;
        },
        { immediate: true }
    );

    onMounted(() => document.addEventListener('ol-book-fill-change', onChange));
    onBeforeUnmount(() => document.removeEventListener('ol-book-fill-change', onChange));

    return { fillRows: rows => applyFill(rows, { fill: store.actions[editionKey.value]?.fill, settled: settled.value, signedIn }) };
}
