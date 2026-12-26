import { expect, test } from 'vitest';
import { render } from 'vitest-browser-vue';
import ObservationForm from '../../openlibrary/components/ObservationForm.vue';

const encode = value => encodeURIComponent(JSON.stringify(value));

test('shows translated names and sends the English ones', async () => {
    const posts = [];
    window.fetch = async (url, options) => {
        posts.push(JSON.parse(options.body));
        return { ok: true };
    };
    const screen = await render(ObservationForm, {
        props: {
            schema: encode({
                observations: [{ id: 1, label: 'Pace', description: 'How fast?', multi_choice: true, values: ['Slow paced', 'Fast paced'] }]
            }),
            labels: encode({ Pace: 'Ritmo', 'How fast?': '¿Qué tan rápido?', 'Slow paced': 'Lento', 'Fast paced': 'Rápido' }),
            observations: encode({ Pace: ['Slow paced'] }),
            workKey: '/works/OL1W',
            username: 'reader'
        }
    });

    await expect.element(screen.getByText('¿Qué tan rápido?')).toBeVisible();
    await expect.element(screen.getByText(/Ritmo: Lento/)).toBeVisible();

    await screen.getByText('Rápido', { exact: true }).click();
    await expect.element(screen.getByText(/Ritmo: Rápido/)).toBeVisible();
    await screen.getByText('Lento', { exact: true }).click();
    await expect.element(screen.getByText(/Ritmo: Lento/)).not.toBeInTheDocument();

    expect(posts).toEqual([
        { username: 'reader', action: 'add', observation: { Pace: 'Fast paced' } },
        { username: 'reader', action: 'delete', observation: { Pace: 'Slow paced' } }
    ]);
});
