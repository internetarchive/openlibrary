import { showToast } from '../../../components/lit/toast.js';
import { debounce } from './nonjquery_utils.js';
import { _ } from './i18n.js';

export function initSignupForm() {
    const signupForm = document.querySelector('form[name=signup]');
    const submitBtn = signupForm.querySelector('button[name=signup]');
    const submitLabel = submitBtn.textContent;
    const rpdCheckbox = signupForm.querySelector('#pd-request');
    const pdaSelectorContainer = signupForm.querySelector('#pda-selector');
    const pdaSelector = signupForm.querySelector('#pd_program');
    const username = signupForm.querySelector('#username');
    const email = signupForm.querySelector('#emailAddr');
    const password = signupForm.querySelector('#password');
    const userUrl = signupForm.querySelector('#userUrl');

    function showError(field, error = '') {
        field.classList.toggle('invalid', Boolean(error));
        signupForm.querySelector(`label[for="${field.id}"]`)?.classList.toggle('invalid', Boolean(error));
        signupForm.querySelector(`#${field.id}Message`).textContent = error;
    }

    function validatePDSelection() {
        const invalid = rpdCheckbox.checked && !pdaSelector.value;
        showError(pdaSelector, invalid ? _('A qualifying program must be selected') : '');
        pdaSelector.setAttribute('aria-invalid', String(invalid));
    }

    // Keep the same formats as openlibrary/plugins/upstream/forms.py.
    const lengthError = () => _('Must be between 3 and 20 characters');
    function validateUsername(value) {
        if (value.length < 3 || value.length > 20) return lengthError();
        if (!/^[a-z0-9-_]{3,20}$/i.test(value)) return _('Username may only contain numbers, letters, - or _');
        return '';
    }

    function watchRemoteField(field, key, validateFormat) {
        const wrapper = field.closest('.ol-signup-form__input');
        const loader = wrapper?.querySelector('.ol-signup-form__icon--loading');
        const success = wrapper?.querySelector('.ol-signup-form__icon--success');
        let revision = 0;
        function setVisibility(node, visible) {
            if (node) node.style.display = visible ? '' : 'none';
        }
        async function validate() {
            const value = field.value;
            const request = ++revision;
            const current = () => request === revision && value === field.value;
            const formatError = value ? validateFormat(value) : '';
            setVisibility(success, false);
            if (!value || formatError) {
                setVisibility(loader, false);
                showError(field, formatError);
                return;
            }
            setVisibility(loader, true);
            const query = new URLSearchParams({ [key]: value });
            try {
                const response = await fetch(`/account/validate?${query}`);
                if (!response.ok) throw new Error('Signup validation failed');
                const errors = await response.json();
                if (!current()) return;
                showError(field, errors[key]);
                setVisibility(success, !errors[key]);
            } catch {
                if (current()) showError(field, _('Something went wrong. Please try again.'));
            } finally {
                if (current()) setVisibility(loader, false);
            }
        }
        const revalidate = debounce(validate, 50);
        field.addEventListener('input', () => {
            revision++;
            setVisibility(loader, false);
            setVisibility(success, false);
            if (field.classList.contains('invalid')) revalidate();
        });
        field.addEventListener('blur', () => {
            if (!field.classList.contains('invalid')) validate();
        });
    }

    watchRemoteField(username, 'username', validateUsername);
    watchRemoteField(email, 'email', value => (/^.*@.*\..*$/.test(value) ? '' : _('Must be a valid email address')));
    const validatePassword = () => {
        const { value } = password;
        showError(password, value && (value.length < 3 || value.length > 20) ? lengthError() : '');
    };
    password.addEventListener(
        'input',
        debounce(() => {
            if (password.classList.contains('invalid')) validatePassword();
        }, 50)
    );
    password.addEventListener('blur', validatePassword);

    username.addEventListener('input', () => {
        if (!userUrl) return;
        userUrl.classList.add('darkgreen');
        userUrl.textContent = username.value;
        userUrl.style.fontWeight = '700';
    });
    pdaSelector.addEventListener('change', validatePDSelection);

    window.submitCreateAccountForm = () => signupForm.submit();
    window.handleSignupCaptchaFailure = () => {
        if (!submitBtn.disabled) return;
        submitBtn.disabled = false;
        submitBtn.textContent = submitLabel;
        showToast(_('Something went wrong. Please try again.'), { type: 'error' });
    };
    signupForm.addEventListener('submit', async event => {
        event.preventDefault();
        if (submitBtn.disabled) return;
        validatePDSelection();
        const formattingValid = !signupForm.reportValidity || signupForm.reportValidity();
        if (!formattingValid || signupForm.querySelector('.invalid')) return;

        // The widget is only rendered when reCAPTCHA keys are configured, which they aren't in local development.
        const usesCaptcha = Boolean(signupForm.querySelector('.g-recaptcha'));
        if (usesCaptcha && !window.grecaptcha) return;

        submitBtn.disabled = true;
        submitBtn.textContent = _('Loading...');
        if (!usesCaptcha) {
            signupForm.submit();
            return;
        }
        try {
            await window.grecaptcha.execute();
        } catch {
            window.handleSignupCaptchaFailure();
        }
    });

    function updateSelectorVisibility() {
        if (rpdCheckbox.checked) {
            pdaSelectorContainer.classList.remove('hidden');
            rpdCheckbox.setAttribute('aria-expanded', 'true');
            pdaSelectorContainer.setAttribute('aria-hidden', 'false');
            pdaSelector.setAttribute('aria-required', 'true');
        } else {
            pdaSelectorContainer.classList.add('hidden');
            rpdCheckbox.setAttribute('aria-expanded', 'false');
            pdaSelectorContainer.setAttribute('aria-hidden', 'true');
            pdaSelector.setAttribute('aria-required', 'false');
        }
    }

    rpdCheckbox.addEventListener('change', updateSelectorVisibility);

    // On page reload, display PD program options and validate selection
    updateSelectorVisibility();
    validatePDSelection();
}

export function initLoginForm(form) {
    form.addEventListener('submit', () => {
        for (const button of form.querySelectorAll('button[type="submit"]')) {
            button.disabled = true;
            button.textContent = _('Loading...');
        }
    });
}
