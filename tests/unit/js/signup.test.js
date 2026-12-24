import { initSignupForm } from '../../../openlibrary/plugins/openlibrary/js/signup';

const fetchMock = vi.fn();

beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock);
    fetchMock.mockResolvedValue(new Response('{}'));
    document.body.innerHTML = `
    <form id="signup" name="signup">
      <label for="emailAddr">Email</label>
      <div id="emailAddrMessage" class="ol-signup-form__error"></div>
      <input type="email" id="emailAddr">
      <label for="username">Screen Name</label>
      <div id="usernameMessage" class="ol-signup-form__error"></div>
      <input type="text" id="username">
      <div id="passwordMessage" class="ol-signup-form__error"></div>
      <label for="password">Password</label>
      <input type="password" id="password">
      <div id="rpd-checkbox" class="ol-signup-form__checkbox">
        <input id="pd-request" type="checkbox">
        <label for="pd-request">PD Checkbox</label>
      </div>
      <div id="pda-selector" class="ol-signup-form__select hidden">
        <select id="pd_program" name="pd_program" aria-label="$_('Select qualifying program')" aria-describedby="pd-program-advisory" aria-invalid="false" aria-required="false">
            <option value="" disabled selected>"Select qualifying program"</option>
        </select>
      </div>
      <span id="userUrl"></span>
      <div id="pd_programMessage"></div>
      <button type="submit" name="signup">Sign Up</button>
      <div class="g-recaptcha"></div>
    </form>
  `;
});

afterEach(() => {
    fetchMock.mockReset();
    vi.unstubAllGlobals();
    delete window.submitCreateAccountForm;
    delete window.handleSignupCaptchaFailure;
});

describe('Email tests', () => {
    let emailLabel, emailField;

    beforeEach(() => {
        // call the function
        initSignupForm();

        //declare the elements
        emailLabel = document.querySelector('label[for="emailAddr"]');
        emailField = document.getElementById('emailAddr');
    });

    test('validateEmail should update elements correctly on success', () => {
        // set the email value
        emailField.value = 'testemail@archive.org';

        // Trigger the blur event on the email field
        emailField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(emailField.classList.contains('invalid')).toBe(false);
        expect(emailLabel.classList.contains('invalid')).toBe(false);
    });

    test('validateEmail should update elements correctly for empty fields', () => {
        // set the email value
        emailField.value = '';

        // Trigger the blur event on the email field
        emailField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(emailField.classList.contains('invalid')).toBe(false);
        expect(emailLabel.classList.contains('invalid')).toBe(false);
    });

    test('validateEmail should update elements correctly for emails with plus signs', () => {
        // set the email value
        emailField.value = 'testemail+01@archive.org';

        // Trigger the blur event on the email field
        emailField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(emailField.classList.contains('invalid')).toBe(false);
        expect(emailLabel.classList.contains('invalid')).toBe(false);
    });

    test('validateEmail should update elements correctly for emails with no punctuation', () => {
        // set the password values
        emailField.value = 'testemail';

        // Trigger the blur event on the email fields
        emailField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(emailField.classList.contains('invalid')).toBe(true);
        expect(emailLabel.classList.contains('invalid')).toBe(true);
    });

    test('validateEmail should update elements correctly for emails with invalid punctuation', () => {
        // set the email values
        emailField.value = 'testemail@archive-org';

        // Trigger the blur event on the email fields
        emailField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(emailField.classList.contains('invalid')).toBe(true);
        expect(emailLabel.classList.contains('invalid')).toBe(true);
    });
});

describe('Username tests', () => {
    let usernameLabel, usernameField;

    beforeEach(() => {
        // call the function
        initSignupForm();

        //declare the elements
        usernameLabel = document.querySelector('label[for="username"]');
        usernameField = document.getElementById('username');
    });

    test('validateUsername should update elements correctly on success', () => {
        // set the username value
        usernameField.value = 'username123';

        // Trigger the blur event on the username field
        usernameField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(usernameField.classList.contains('invalid')).toBe(false);
        expect(usernameLabel.classList.contains('invalid')).toBe(false);
    });

    test('validateUsername should update elements correctly for empty fields', () => {
        // set the username value
        usernameField.value = '';

        // Trigger the blur event on the username field
        usernameField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(usernameField.classList.contains('invalid')).toBe(false);
        expect(usernameLabel.classList.contains('invalid')).toBe(false);
    });

    test('validateUsername should update elements correctly for usernames over 20 chars', () => {
        // set the username values
        usernameField.value = 'username1234567891011';

        // Trigger the blur event on the username fields
        usernameField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(usernameField.classList.contains('invalid')).toBe(true);
        expect(usernameLabel.classList.contains('invalid')).toBe(true);
    });

    test('validateusername should update elements correctly for usernames under 3 chars', () => {
        // set the username values
        usernameField.value = 'us';

        // Trigger the blur event on the username fields
        usernameField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(usernameField.classList.contains('invalid')).toBe(true);
        expect(usernameLabel.classList.contains('invalid')).toBe(true);
    });
});

describe('Password tests', () => {
    let passwordLabel, passwordField;

    beforeEach(() => {
        // call the function
        initSignupForm();

        //declare the elements
        passwordLabel = document.querySelector('label[for="password"]');
        passwordField = document.getElementById('password');
    });

    test('validatePassword should update elements correctly on success', () => {
        // set the password value
        passwordField.value = 'password123';

        // Trigger the blur event on the password field
        passwordField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(passwordField.classList.contains('invalid')).toBe(false);
        expect(passwordLabel.classList.contains('invalid')).toBe(false);
    });

    test('validatePassword should update elements correctly for empty fields', () => {
        // set the password value
        passwordField.value = '';

        // Trigger the blur event on the password field
        passwordField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(passwordField.classList.contains('invalid')).toBe(false);
        expect(passwordLabel.classList.contains('invalid')).toBe(false);
    });

    test('validatePassword should update elements correctly for passwords over 20 chars', () => {
        // set the password values
        passwordField.value = 'password1234567891011';

        // Trigger the blur event on the password fields
        passwordField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(passwordField.classList.contains('invalid')).toBe(true);
        expect(passwordLabel.classList.contains('invalid')).toBe(true);
    });

    test('validatePassword should update elements correctly for passwords under 3 chars', () => {
        // set the password values
        passwordField.value = 'pa';

        // Trigger the blur event on the password fields
        passwordField.dispatchEvent(new Event('blur'));

        // Assert that the elements have the expected classes
        expect(passwordField.classList.contains('invalid')).toBe(true);
        expect(passwordLabel.classList.contains('invalid')).toBe(true);
    });
});

describe('Print disability tests', () => {
    let checkbox, selector;

    beforeEach(() => {
        initSignupForm();

        checkbox = document.querySelector('#pd-request');
        selector = document.querySelector('#pda-selector');
    });

    test('Qualifying authority selector only visible when PD checkbox is checked', () => {
        checkbox.checked = false;
        checkbox.dispatchEvent(new Event('change', { bubbles: true }));
        expect(selector.classList.contains('hidden')).toBe(true);

        checkbox.checked = true;
        checkbox.dispatchEvent(new Event('change', { bubbles: true }));
        expect(selector.classList.contains('hidden')).toBe(false);
    });
});

test('validates plus-addresses and ignores results for a previous value', async () => {
    initSignupForm();
    const previous = Promise.withResolvers();
    fetchMock.mockReturnValueOnce(previous.promise).mockResolvedValueOnce(new Response('{}'));
    const email = document.getElementById('emailAddr');
    email.value = 'old+note@archive.org';
    email.dispatchEvent(new Event('blur'));
    expect(fetchMock).toHaveBeenCalledWith('/account/validate?email=old%2Bnote%40archive.org');
    email.value = 'new@archive.org';
    email.dispatchEvent(new Event('input'));
    email.dispatchEvent(new Event('blur'));
    previous.resolve(new Response(JSON.stringify({ email: 'Old error' })));
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(email.classList.contains('invalid')).toBe(false);
});

test('shows network failures and updates the username preview on input', async () => {
    initSignupForm();
    fetchMock.mockRejectedValueOnce(new Error('Network'));
    const username = document.getElementById('username');
    username.value = 'new_patron';
    username.dispatchEvent(new Event('input'));
    expect(document.getElementById('userUrl').textContent).toBe('new_patron');
    username.dispatchEvent(new Event('blur'));
    await vi.waitFor(() => expect(document.getElementById('usernameMessage').textContent).toBe('Something went wrong. Please try again.'));
});

test('starts reCAPTCHA once and submits through its callback', () => {
    const execute = vi.fn();
    vi.stubGlobal('grecaptcha', { execute });
    const submit = vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(() => {});
    try {
        initSignupForm();
        const form = document.forms.signup;
        form.dispatchEvent(new Event('submit', { cancelable: true }));
        form.dispatchEvent(new Event('submit', { cancelable: true }));
        expect(execute).toHaveBeenCalledTimes(1);
        expect(form.querySelector('button').textContent).toBe('Loading...');
        expect(submit).not.toHaveBeenCalled();
        window.submitCreateAccountForm();
        expect(submit).toHaveBeenCalledTimes(1);
    } finally {
        submit.mockRestore();
    }
});

test('allows signup to retry after reCAPTCHA reports a failure', () => {
    const execute = vi.fn();
    vi.stubGlobal('grecaptcha', { execute });
    initSignupForm();

    const form = document.forms.signup;
    const button = form.querySelector('button');
    form.dispatchEvent(new Event('submit', { cancelable: true }));
    expect(button.disabled).toBe(true);
    expect(button.textContent).toBe('Loading...');

    window.handleSignupCaptchaFailure();

    expect(button.disabled).toBe(false);
    expect(button.textContent).toBe('Sign Up');
    expect(document.querySelector('ol-toast[type="error"]').getAttribute('message')).toBe('Something went wrong. Please try again.');
    form.dispatchEvent(new Event('submit', { cancelable: true }));
    expect(execute).toHaveBeenCalledTimes(2);
});

test('submits directly when the page has no reCAPTCHA widget', () => {
    const submit = vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(() => {});
    try {
        document.querySelector('.g-recaptcha').remove();
        initSignupForm();
        const form = document.forms.signup;
        form.dispatchEvent(new Event('submit', { cancelable: true }));
        form.dispatchEvent(new Event('submit', { cancelable: true }));
        expect(submit).toHaveBeenCalledTimes(1);
    } finally {
        submit.mockRestore();
    }
});
