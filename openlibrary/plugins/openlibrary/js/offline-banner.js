export function initOfflineBanner() {
    const banner = document.getElementById('offline-info');
    const body = banner?.querySelector('.offline-banner__body');
    if (!body) return;

    new ResizeObserver(() => {
        banner.style.setProperty('--offline-banner-height', `${body.offsetHeight}px`);
    }).observe(body);

    let hideTimer;
    window.addEventListener('offline', () => {
        banner.classList.add('is-visible');
        clearTimeout(hideTimer);
        hideTimer = setTimeout(() => banner.classList.remove('is-visible'), 5000);
    });
}
