import { initLoginForm } from '../../../openlibrary/plugins/openlibrary/js/signup.js';

test('login disables only its own submit button and leaves native submission enabled', () => {
    document.body.innerHTML = `
        <form name="login"><button type="submit">Log In</button></form>
        <form><button type="submit">Search</button></form>`;
    const login = document.forms.login;
    const search = document.forms[1].querySelector('button');
    initLoginForm(login);

    const submit = new Event('submit', { bubbles: true, cancelable: true });
    expect(login.dispatchEvent(submit)).toBe(true);
    expect(login.querySelector('button').disabled).toBe(true);
    expect(login.querySelector('button').textContent).toBe('Loading...');
    expect(search.disabled).toBe(false);
    expect(search.textContent).toBe('Search');
    document.body.replaceChildren();
});
