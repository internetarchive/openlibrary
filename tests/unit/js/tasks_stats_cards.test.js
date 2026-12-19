import { init } from '../../../openlibrary/plugins/openlibrary/js/tasks_stats.js';

vi.mock('chart.js', () => {
    class Chart {
        static defaults = { font: {} };
        static register() {}
        static getChart() {
            return undefined;
        }
    }
    return {
        Chart,
        BarController: {},
        BarElement: {},
        CategoryScale: {},
        Filler: {},
        LinearScale: {},
        LineController: {},
        LineElement: {},
        PointElement: {},
        Tooltip: {}
    };
});

const DAYS = 40;
const fill = (/** @type {(i: number) => number | null} */ at) => Array.from({ length: DAYS }, (_v, i) => at(i));

// Tasks saves are counted from the first day; edit totals from day 35, as on the live site; the book page's drawer from day 30.
function series() {
    return {
        book_edits: fill(i => (i < 35 ? null : 100)),
        tasks_saves_1d: fill(() => 10),
        // The stored window runs a little above 28 daily counts.
        tasks_saves_28d: fill(() => 300),
        book_page_saves_1d: fill(i => (i < 30 ? null : 2)),
        book_page_saves_28d: fill(i => (i < 30 ? null : 20)),
        book_editors_1d: fill(() => 5),
        book_editors_28d: fill(() => 50),
        new_book_editors_1d: fill(() => 1),
        new_book_editors_28d: fill(() => 20),
        tasks_editors_1d: fill(() => 2),
        tasks_editors_28d: fill(() => 25)
    };
}

const METRICS = ['saves', 'tasks_editors', 'saves_per_editor', 'not_found', 'edits', 'editors', 'new_editors', 'tasks_share'];

async function render() {
    const dates = fill(i => i).map(i => new Date(Date.UTC(2026, 10, 1 + i)).toISOString().slice(0, 10));
    vi.stubGlobal('fetch', async () => ({ ok: true, json: async () => ({ dates, series: series(), initiatives: {} }) }));
    window.matchMedia = () => /** @type {MediaQueryList} */ ({ matches: true });
    document.body.innerHTML = `
        <div class="tasks-stats" data-scope="tasks" data-door="all">
            <div class="tasks-stats__door"></div>
            <div class="tasks-stats__window"></div>
            <div class="tasks-stats__cards" data-scope="tasks">
                ${METRICS.map(
                    m => `<button class="tasks-stats__card" data-metric="${m}">
                        <span class="tasks-stats__card-label"></span><span class="tasks-stats__card-value"></span>
                        <span class="tasks-stats__card-detail"></span><span class="tasks-stats__card-note"></span>
                    </button>`
                ).join('')}
            </div>
            <h2 class="tasks-stats__chart-title"></h2><span class="tasks-stats__chart-unit"></span>
            <span class="tasks-stats__parts"></span><p class="tasks-stats__chart-note"></p>
            <canvas data-chart="main"></canvas><canvas data-chart="undone"></canvas><canvas data-chart="share"></canvas>
        </div>`;
    const root = /** @type {HTMLElement} */ (document.querySelector('.tasks-stats'));
    await init(root);
    const change = (/** @type {string} */ control, /** @type {string} */ value) =>
        root.querySelector(`.tasks-stats__${control}`)?.dispatchEvent(new CustomEvent('ol-segmented-control-change', { detail: { value } }));
    const card = (/** @type {string} */ metric) => ({
        value: root.querySelector(`[data-metric="${metric}"] .tasks-stats__card-value`)?.textContent,
        detail: root.querySelector(`[data-metric="${metric}"] .tasks-stats__card-detail`)?.textContent
    });
    return { change, card };
}

describe('Tasks stats cards', () => {
    test('the 28-day saves card stays on the stored count after switching doors', async () => {
        const { change, card } = await render();
        change('door', 'book_page');
        expect(card('saves').value).toBe('20');
        change('door', 'tasks_page');
        expect(card('saves').value).toBe('280');
        change('door', 'all');
        expect(card('saves').value).toBe('300');
        expect(card('saves_per_editor').value).toBe('12.0');
    });

    test('daily saves count on days before edit totals began', async () => {
        const { change, card } = await render();
        change('window', '7');
        change('door', 'all');
        expect(card('saves').value).toBe('70');
    });

    test('all time adds up every counted day and says since when', async () => {
        const { change, card } = await render();
        change('window', 'all');
        expect(card('saves').value).toBe('400');
        expect(card('saves').detail).toBe('Since Nov 1, 2026');
        expect(card('edits').value).toBe('500');
        expect(card('edits').detail).toBe('Since Dec 6, 2026');
        // Saves on the days edits were counted, over those edits.
        expect(card('tasks_share').value).toBe('10.0%');
        expect(card('editors').value).toBe('—');
        expect(card('tasks_editors').value).toBe('—');
        expect(card('new_editors').value).toBe('—');
    });
});
