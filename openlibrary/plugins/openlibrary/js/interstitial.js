/**
 * Counts down the interstitial's `data-wait` seconds, then opens `data-url`.
 *
 * @param {HTMLElement} elem the `.interstitial` element
 * @param {(url: string) => void} [goTo] opens `url` when the countdown ends
 */
export function initInterstitial(elem, goTo = url => window.location.assign(url)) {
    const url = elem.dataset.url;
    let seconds = Number(elem.dataset.wait) || 0;
    const timerElement = elem.querySelector('#timer');

    const countdown = setInterval(() => {
        seconds--;
        if (timerElement) {
            timerElement.textContent = seconds;
        }
        if (seconds <= 0) {
            clearInterval(countdown);
            goTo(url);
        }
    }, 1000);

    elem.querySelector('.close-window')?.addEventListener('click', () => {
        window.close();
    });
}
