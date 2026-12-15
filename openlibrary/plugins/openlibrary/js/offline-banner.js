export function initOfflineBanner() {
    const banner = document.getElementById('offline-info');
    const body = banner?.querySelector('.offline-banner__body');
    if (!body) return;

    const status = document.getElementById('offline-status');

    new ResizeObserver(() => {
        banner.style.setProperty('--offline-banner-height', `${body.offsetHeight}px`);
    }).observe(body);

    let hideTimer;
    window.addEventListener('offline', () => {
        if (status && !status.textContent) status.textContent = body.textContent.trim();
        banner.classList.add('is-visible');
        clearTimeout(hideTimer);
        hideTimer = setTimeout(() => {
            banner.classList.remove('is-visible');
            if (status) status.textContent = '';
        }, 5000);
    });
}
