// Resolve the saved preference before the stylesheet loads to avoid a light flash.
const appearance = (() => {
    const system = window.matchMedia('(prefers-color-scheme: dark)');
    const key = 'clippertv-theme';
    let preference = 'system';
    try {
        preference = localStorage.getItem(key) || 'system';
    } catch { /* Storage may be disabled. */ }

    function updateSwatches() {
        document.querySelectorAll('[data-swatch]').forEach(el => {
            el.style.backgroundColor = seriesColor(el.dataset.swatch);
        });
        document.querySelectorAll('[data-rider]').forEach(el => {
            el.style.setProperty('--rider', seriesColor(el.dataset.rider));
        });
    }

    function apply() {
        const dark = preference === 'dark' || (preference === 'system' && system.matches);
        document.documentElement.dataset.theme = dark ? 'dark' : 'light';
        document.querySelector('meta[name="theme-color"]').content = dark ? '#0b202b' : '#faf6e9';
        updateSwatches();
        window.dispatchEvent(new Event('themechange'));
    }

    // Keep transit and rider colors consistent across the charts and Settings.
    function seriesColor(hex) {
        if (document.documentElement.dataset.theme !== 'dark' || !/^#[\da-f]{6}$/i.test(hex)) return hex;
        const rgb = hex.slice(1).match(/../g).map(channel => parseInt(channel, 16));
        const mix = Math.max(0, (195 - Math.max(...rgb)) / 260);
        return 'rgb(' + rgb.map(c => Math.round(c + (255 - c) * mix)).join(',') + ')';
    }

    apply();
    system.addEventListener('change', apply);
    document.addEventListener('DOMContentLoaded', () => {
        const picker = document.getElementById('theme');
        picker.value = preference;
        picker.addEventListener('change', () => {
            preference = picker.value;
            try {
                localStorage.setItem(key, preference);
            } catch { /* Still apply the selection for this page. */ }
            apply();
        });
        updateSwatches();
    });
    return { seriesColor, updateSwatches };
})();
