// The season recap: turns the cards (taps, swipes, arrow keys) and shares them.
const byId = id => document.getElementById(id);
const stage = byId('stage');
const cards = [...stage.querySelectorAll('section')];
const stops = [...byId('line').children];
const share = byId('share');
const shareLabel = share.querySelector('span');
const year = stage.dataset.year;
// Computers have share sheets too, but there a file is easier to use.
const sheet = matchMedia('(pointer: coarse)').matches && !!navigator.canShare?.({
    files: [new File([''], 'a.png', { type: 'image/png' })],
});
const images = new Map();  // card id -> a promise of its image
let at = 0;
let settled;

function show(index) {
    at = Math.min(cards.length - 1, Math.max(0, index));
    const card = cards[at];
    const last = at === cards.length - 1;
    cards.forEach(c => c.classList.toggle('on', c === card));
    stops.forEach((stop, i) => {
        stop.className = i === at ? 'now' : i > at ? 'ahead' : '';
    });
    byId('line').style.setProperty('--at', `${at / (cards.length - 1) * 100}%`);
    stage.classList.toggle('dark', 'dark' in card.dataset);
    stage.classList.toggle('dark-foot', 'darkFoot' in card.dataset);
    byId('again').hidden = !last;
    byId('hint').textContent = at === 0 ? 'Tap to start'
        : last || 'share' in card.dataset ? '' : 'Just for you';
    history.replaceState(null, '', at ? '#' + card.dataset.card : location.pathname);

    clearTimeout(settled);
    share.hidden = !('share' in card.dataset);
    if (share.hidden) return;
    ready(card.dataset.card);
    // The share sheet only opens straight from a tap, with the image already in
    // hand. Fetch it once they've stopped to look, not for cards tapped past.
    settled = setTimeout(() => image(card.dataset.card), images.has(card.dataset.card) ? 0 : 500);
}

function ready(id, words = sheet ? 'Share' : 'Save image') {
    if (cards[at].dataset.card !== id) return;
    shareLabel.textContent = words;
    share.disabled = false;
}

function image(id) {
    if (!images.has(id)) {
        images.set(id, fetch(`/recap/${year}/${id}.png`).then(async reply => {
            const type = reply.headers.get('content-type');
            if (!reply.ok || type !== 'image/png') throw new Error('No image');
            const name = `clippertv-${year}-${id}.png`;
            return new File([await reply.blob()], name, { type });
        }));
        images.get(id).catch(() => images.delete(id));
    }
    return images.get(id);
}

function save(file) {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(file);
    link.download = file.name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
}

share.addEventListener('click', async () => {
    const id = cards[at].dataset.card;
    share.disabled = true;
    let file;
    try {
        file = await image(id);
    } catch {
        ready(id, 'Try again');
        return;
    }
    ready(id);
    if (!sheet) {
        save(file);
        return;
    }
    const linked = { files: [file], url: location.origin + '/' };
    const sending = navigator.canShare(linked) ? linked : { files: [file] };
    navigator.share(sending).catch(error => {
        // They closed it, or the image took too long and the tap no longer
        // counts: it's in hand now, so the next one works.
        if (error.name === 'NotAllowedError') ready(id, 'Ready. Share');
    });
});

byId('next').addEventListener('click', () => show(at + 1));
byId('back').addEventListener('click', () => show(at - 1));
byId('again').addEventListener('click', () => show(0));
addEventListener('keydown', event => {
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.key === 'ArrowRight') show(at + 1);
    if (event.key === 'ArrowLeft') show(at - 1);
    if (event.key === 'Escape') location.href = '/';
});

let from = null;
stage.addEventListener('touchstart', event => {
    from = event.touches.length === 1 ? event.touches[0].clientX : null;
}, { passive: true });
stage.addEventListener('touchend', event => {
    const moved = from === null ? 0 : event.changedTouches[0].clientX - from;
    if (Math.abs(moved) < 40) return;
    event.preventDefault();  // a swipe, not a tap as well
    show(at + (moved < 0 ? 1 : -1));
});

show(Math.max(0, cards.findIndex(card => '#' + card.dataset.card === location.hash)));
