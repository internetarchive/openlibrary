export function initOfflineBanner() {
    const banner = document.getElementById('offline-info');
    if (!banner) return;

    let hideTimer;
    window.addEventListener('offline', () => {
        banner.classList.add('is-visible');
        clearTimeout(hideTimer);
        hideTimer = setTimeout(() => banner.classList.remove('is-visible'), 5000);
    });
}
