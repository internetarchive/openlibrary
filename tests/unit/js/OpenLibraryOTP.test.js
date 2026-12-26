import { OpenLibraryOTP } from '../../../openlibrary/components/lit/OpenLibraryOTP.js';

vi.mock('@internetarchive/elements/ia-otp-form/ia-otp-form', () => ({}));

const fetchMock = vi.fn();

async function openDialog() {
    const el = document.createElement('ol-otp-login');
    document.body.append(el);
    await el.updateComplete;
    el.shadowRoot.querySelector('.trigger-btn').click();
    await el.updateComplete;
    return { el, dialog: document.querySelector('.ol-otp-dialog') };
}

async function submitEmail(el, dialog, email) {
    const input = dialog.querySelector('input');
    input.value = email;
    input.dispatchEvent(new Event('input'));
    dialog.querySelector('form').dispatchEvent(new Event('submit', { cancelable: true }));
    await vi.waitFor(() => expect(el._submitting).toBe(false));
    await el.updateComplete;
}

beforeEach(() => vi.stubGlobal('fetch', fetchMock));

afterEach(() => {
    document.body.replaceChildren();
    delete window.OL_I18N;
    vi.resetAllMocks();
    vi.unstubAllGlobals();
});

test('is registered', () => {
    expect(customElements.get('ol-otp-login')).toBe(OpenLibraryOTP);
});

test('shows the page language in the button, the dialog and its errors', async () => {
    window.OL_I18N = {
        'Sign in with a one-time code': 'Entrar con un código',
        Email: 'Correo',
        'Send me a code': 'Enviar código',
        'Unable to send code. Please try again.': 'No se pudo enviar.'
    };
    fetchMock.mockResolvedValue(new Response('{}', { status: 400 }));
    const { el, dialog } = await openDialog();

    expect(el.shadowRoot.querySelector('.trigger-btn').textContent).toBe('Entrar con un código');
    expect(dialog.getAttribute('aria-label')).toBe('Entrar con un código');
    expect(dialog.querySelector('label').textContent).toBe('Correo');
    expect(dialog.querySelector('button[type="submit"]').textContent).toBe('Enviar código');

    await submitEmail(el, dialog, 'a@example.org');
    expect(dialog.querySelector('.ol-otp-error').textContent).toBe('No se pudo enviar.');
});

test('shows the typed email as text, wherever the translation puts it', async () => {
    window.OL_I18N = { 'We sent a 6-digit code to %(email)s.': '%(email)s: código enviado.' };
    fetchMock.mockResolvedValue(new Response('{"success": true}'));
    const { el, dialog } = await openDialog();

    await submitEmail(el, dialog, '"<img src=x>"@example.org');

    expect(dialog.querySelector('p').textContent).toBe('"<img src=x>"@example.org: código enviado.');
    expect(dialog.querySelector('p strong').textContent).toBe('"<img src=x>"@example.org');
    expect(dialog.querySelector('img')).toBeNull();
});
