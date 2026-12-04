import { initGoalSubmitButtons } from '../../../openlibrary/plugins/openlibrary/js/reading-goals';

function addGoalSection(goal) {
    const section = document.createElement('section');
    section.className = 'yearly-goal-section';
    section.innerHTML = `
        <div class="reading-goal-progress">
            <span class="reading-goal-progress__books-read">5</span>
            <span class="reading-goal-progress__goal">${goal}</span>
            <span class="reading-goal-progress__completed" style="width: 25%"></span>
            <form action="/account/reading-goal" method="post">
                <input name="goal" type="number" value="${goal}" required>
                <input name="year" type="hidden" value="2026">
                <button class="reading-goal-submit-button" type="submit">Save</button>
            </form>
        </div>
    `;
    document.body.append(section);
    return section;
}

afterEach(() => {
    document.body.innerHTML = '';
    vi.unstubAllGlobals();
});

describe('reading goal editing', () => {
    test('updates both yearly goal copies after editing either one', async () => {
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true }));

        const desktopSection = addGoalSection(20);
        const mobileSection = addGoalSection(20);

        initGoalSubmitButtons(document.querySelectorAll('.reading-goal-submit-button'));

        const desktopInput = desktopSection.querySelector('input[name=goal]');
        desktopInput.value = '25';
        desktopSection.querySelector('.reading-goal-submit-button').click();

        // Wait for the mocked fetch response and its .then() handler.
        await new Promise(resolve => setTimeout(resolve, 0));

        for (const section of [desktopSection, mobileSection]) {
            expect(section.querySelector('.reading-goal-progress__goal').textContent).toBe('25');

            expect(section.querySelector('.reading-goal-progress__completed').style.width).toBe('20%');

            expect(section.querySelector('input[name=goal]').value).toBe('25');
        }
    });
});
