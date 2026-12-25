// Settings' rows are folded; a link to one (/settings#bank-cards, from the
// dashboard or this page) opens it and brings it into view.
(() => {
    function openLinked() {
        const row = document.getElementById(location.hash.slice(1));
        if (row?.tagName !== 'DETAILS') return;
        row.open = true;
        row.scrollIntoView();
    }

    addEventListener('hashchange', openLinked);
    openLinked();
})();

// The Show / Hide button inside a password field.
document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-show-password]');
    if (!button) return;
    const input = document.getElementById(button.getAttribute('aria-controls'));
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    button.textContent = show ? 'Hide' : 'Show';
    button.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
});
