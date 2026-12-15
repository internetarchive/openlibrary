import { initTagChips } from '../../../openlibrary/plugins/openlibrary/js/tag-chips.js';

// ol-chip stays an un-upgraded element here; the tests set its `selected` property the way the real chip does.
function render() {
    document.body.innerHTML = `
        <form>
            <span data-subject="space travel">space travel</span>
            <span data-subject="robots">robots</span>
            <div data-many-choice="work--genres">
                <ol-chip data-value="/tags/OL1T" data-subjects='["space travel"]'></ol-chip>
                <ol-chip data-value="/tags/OL2T"></ol-chip>
                <ol-chip data-value="/tags/OL3T"></ol-chip>
                <input type="hidden" name="work--genres" value="/tags/OL2T" data-pick>
            </div>
        </form>`;
    const group = document.querySelector('[data-many-choice]');
    group.querySelector('[data-value="/tags/OL2T"]').selected = true;
    initTagChips(group);
    return group;
}

function toggle(group, value, selected) {
    group.querySelector(`[data-value="${value}"]`).dispatchEvent(new CustomEvent('ol-chip-select', { bubbles: true, detail: { selected } }));
}

const posted = () => new FormData(document.querySelector('form')).getAll('work--genres');

describe('initTagChips', () => {
    test('keeps the server-rendered picks until a chip changes', () => {
        render();
        expect(posted()).toEqual(['/tags/OL2T']);
    });

    test('posts every picked chip', () => {
        const group = render();
        toggle(group, '/tags/OL1T', true);
        toggle(group, '/tags/OL3T', true);
        expect(posted()).toEqual(['/tags/OL1T', '/tags/OL2T', '/tags/OL3T']);
    });

    test('drops a chip that is unpicked', () => {
        const group = render();
        toggle(group, '/tags/OL2T', false);
        expect(posted()).toEqual([]);
        expect(group.querySelectorAll('input[data-pick]')).toHaveLength(0);
    });

    test('lights the subjects behind a suggested chip while it is hovered or focused', () => {
        const group = render();
        const chip = group.querySelector('[data-value="/tags/OL1T"]');
        const lit = () => [...document.querySelectorAll('[data-lit]')].map(el => el.dataset.subject);
        chip.dispatchEvent(new Event('mouseenter'));
        expect(lit()).toEqual(['space travel']);
        chip.dispatchEvent(new Event('mouseleave'));
        expect(lit()).toEqual([]);
        chip.dispatchEvent(new FocusEvent('focusin'));
        expect(lit()).toEqual(['space travel']);
    });
});
