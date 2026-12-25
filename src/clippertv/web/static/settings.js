// Settings' sidebar: one pane at a time. The address picks it, so links
// like /settings#bank-cards open the right pane and row, and Back works.
(() => {
    const root = document.getElementById('settings');
    const panes = [...root.querySelectorAll('.settings-section')];
    const links = [...root.querySelectorAll('[data-pane]')];

    function show() {
        const id = decodeURIComponent(location.hash.slice(1));
        const target = id ? document.getElementById(id) : null;
        const pane = target?.closest('.settings-section') ?? panes[0];
        panes.forEach((p) => { p.hidden = p !== pane; });
        links.forEach((a) => {
            if (a.dataset.pane === pane.id) a.setAttribute('aria-current', 'true');
            else a.removeAttribute('aria-current');
        });
        for (let el = target; el; el = el.parentElement) {
            if (el.tagName === 'DETAILS') el.open = true;
        }
        if (target?.tagName === 'DETAILS') target.scrollIntoView();
    }

    links.forEach((a) => a.addEventListener('click', (e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey) return;
        // Switch without the jump a plain #link makes.
        e.preventDefault();
        if (location.hash !== a.hash) history.pushState(null, '', a.hash);
        show();
    }));
    addEventListener('popstate', show); // Back, Forward and #links in the page.
    show();
})();
