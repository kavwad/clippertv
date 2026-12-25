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
