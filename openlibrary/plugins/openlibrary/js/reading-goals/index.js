/**
 * Adds click listeners to given collection of goal submission
 * buttons.
 *
 * @param {HTMLCollection<HTMLElement>} submitButtons Submit goal buttons
 */
export function initGoalSubmitButtons(submitButtons) {
    for (const button of submitButtons) {
        addGoalSubmissionListener(button);
    }
}

/**
 * POSTs the button's form when clicked. The sidebar's goal card is
 * server-rendered, so the page reloads to show the new goal.
 * @param {HTMLElement} submitButton Reading goal form submit button
 */
function addGoalSubmissionListener(submitButton) {
    submitButton.addEventListener('click', function (event) {
        event.preventDefault();

        const form = submitButton.closest('form');

        if (!form.checkValidity()) {
            form.reportValidity();
            throw new Error('Form invalid');
        }

        fetch(form.action, {
            method: 'POST',
            headers: {
                'content-type': 'application/x-www-form-urlencoded'
            },
            body: new URLSearchParams(new FormData(form))
        }).then(response => {
            if (!response.ok) {
                throw new Error('Failed to set reading goal');
            }
            form.closest('ol-dialog')?.close();
            location.reload();
        });
    });
}
