// oxlint-disable-next-line no-restricted-imports -- Existing consumer tracked in #14831.
import $ from 'jquery';
export function initOfflineBanner() {
    window.addEventListener('offline', () => {
        $('#offline-info').slideDown();
        $('#offline-info').fadeTo(5000, 1).slideUp();
    });
}
