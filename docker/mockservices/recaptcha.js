// Stands in for Google's reCAPTCHA script. Each widget has a menu to choose what happens,
// so the site's handling of failures can be tested too. siteverify() in recaptcha.go reads
// the choice from the response token.
(() => {
    const OUTCOMES = {
        pass: 'Pass',
        reject: 'Reject',
        outage: 'Google is down',
        error: 'Widget error'
    };

    function addWidget(container) {
        const invisible = container.dataset.size === 'invisible';
        const callPage = name => window[container.dataset[name]]?.();

        const response = document.createElement('textarea');
        response.name = 'g-recaptcha-response';
        response.hidden = true;

        const outcome = document.createElement('select');
        outcome.setAttribute('aria-label', 'Fake reCAPTCHA result');
        for (const [value, label] of Object.entries(OUTCOMES)) outcome.add(new Option(label, value));

        function solve() {
            if (outcome.value === 'error') {
                callPage('errorCallback');
                return false;
            }
            response.value = `mock-${outcome.value}`;
            callPage('callback');
            return true;
        }

        const box = document.createElement('div');
        box.style.cssText = 'display:inline-flex;gap:8px;align-items:center;padding:8px;border:1px dashed #888;background:#fff;color:#333;font-size:12px';
        if (invisible) {
            box.style.cssText += ';position:fixed;right:8px;bottom:8px;z-index:1';
            box.append('Fake reCAPTCHA:', outcome);
        } else {
            const label = document.createElement('label');
            const checkbox = document.createElement('input');
            checkbox.type = 'checkbox';
            checkbox.addEventListener('change', () => {
                response.value = '';
                if (checkbox.checked) checkbox.checked = solve();
            });
            outcome.addEventListener('change', () => {
                checkbox.checked = false;
                response.value = '';
            });
            label.append(checkbox, " I'm not a robot");
            box.append(label, outcome, '(fake reCAPTCHA)');
        }
        container.append(box, response);
        return { solve, response };
    }

    function start() {
        const widgets = [...document.querySelectorAll('.g-recaptcha')].map(addWidget);
        window.grecaptcha = {
            execute: async () => widgets[0].solve(),
            getResponse: () => widgets[0].response.value
        };
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})();
