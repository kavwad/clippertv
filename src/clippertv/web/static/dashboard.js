// Chart.js defaults to match style.css. Chart.js is only loaded once a
// dashboard has rides to chart.
function chartPalette() {
    const css = getComputedStyle(document.documentElement);
    Chart.defaults.color = css.getPropertyValue('--muted').trim();
    Chart.defaults.borderColor = css.getPropertyValue('--hairline').trim();
}
function setUpCharts() {
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    Chart.defaults.font.size = 12;
    chartPalette();
    Chart.defaults.plugins.legend.labels.usePointStyle = true;
    Chart.defaults.plugins.legend.labels.pointStyle = 'rectRounded';
    Chart.defaults.plugins.tooltip.backgroundColor = '#0d2238';
    Chart.defaults.plugins.tooltip.padding = 10;
    Chart.defaults.plugins.tooltip.cornerRadius = 8;
    Chart.defaults.plugins.tooltip.boxPadding = 4;
    Chart.defaults.plugins.tooltip.usePointStyle = true;
}

// Month labels like "Jan 2025": skip some rather than tilt them
const monthTicks = { maxRotation: 0, autoSkip: true, autoSkipPadding: 12 };

// Chart instances by name, to replace or recolor them
const charts = {};
// Set by loadCharts(): redraws the activity chart from new data in place.
let refreshActivity = null;

// "/" is a public path in Cloudflare Access, so the dashboard can render from
// a sign-in cookie that Access itself no longer takes. Every other path is
// then bounced to Access's sign-in page, which a fetch() can't follow
// (another origin), so the page would look fine with its fetched parts
// silently empty. getOwn() reports that bounce as SignedOut.
class SignedOut extends Error {}

async function getOwn(url, options = {}) {
    const response = await fetch(url, { ...options, redirect: 'manual' });
    if (response.type === 'opaqueredirect' || response.status === 401) {
        throw new SignedOut(url);
    }
    if (!response.ok) throw new Error(response.status);
    return response;
}

async function getJson(url, options) {
    return (await getOwn(url, options)).json();
}

// Sign in again through /login (Access-protected, back to "/" afterwards).
// Access usually renews it without asking. Once every few minutes at most,
// so a sign-in that keeps failing can't loop: after that, say so instead.
function signInAgain() {
    const KEY = 'signInAgainAt';
    const last = Number(sessionStorage.getItem(KEY)) || 0;
    if (Date.now() - last > 5 * 60000) {
        sessionStorage.setItem(KEY, String(Date.now()));
        location.assign('/login');
        return true;
    }
    return false;
}

function colorSeries(series) {
    const color = appearance.seriesColor(series.originalColor);
    series.backgroundColor = color;
    if (series.borderColor) series.borderColor = color;
}

function themedSeries(series) {
    const copy = { ...series, originalColor: series.backgroundColor };
    colorSeries(copy);
    return copy;
}

window.addEventListener('themechange', () => {
    if (!window.Chart) return;
    chartPalette();
    for (const chart of Object.values(charts)) {
        if (!chart) continue;
        // Chart.js copies scale defaults when it creates the chart.
        for (const scale of Object.values(chart.options.scales)) {
            scale.ticks.color = Chart.defaults.color;
            scale.grid.color = Chart.defaults.borderColor;
        }
        chart.data.datasets.forEach(colorSeries);
        chart.paintRace?.();
        chart.update('none');
    }
});

function destroyChart(name) {
    if (charts[name]) {
        charts[name].destroy();
        charts[name] = null;
    }
}

// Legend entries that dim the names not lit up on the chart, where Chart.js
// would strike them out.
function legendNames(datasets, lit, pointStyle) {
    const ink = getComputedStyle(document.body).color;
    return datasets.map((series, i) => ({
        text: series.label, datasetIndex: i, lineWidth: 0,
        fillStyle: series.backgroundColor, pointStyle,
        fontColor: lit(series, i) ? ink : Chart.defaults.color,
    }));
}

// "1st" over each month the rider won among friends, in the page's place tag
// (.place in style.css). Months too narrow for the word get a bare flag.
const firstFlags = {
    id: 'firstFlags',
    afterDatasetsDraw(chart, _args, { firsts }) {
        if (!firsts?.length) return;
        const { ctx, scales } = chart;
        const pitch = scales.x.width / chart.data.labels.length;
        const [width, height, size] = pitch >= 46 ? [32, 18, 15] : [21, 13, 11];
        const worded = pitch >= width + 2;
        for (const i of firsts) {
            const bars = chart.getSortedVisibleDatasetMetas()
                .filter(meta => meta.stack === 'transit' && chart.data.datasets[meta.index].data[i])
                .map(meta => meta.data[i]);
            if (!bars.length) continue;
            const [w, h] = worded ? [width, height] : [bars[0].width, 5];
            ctx.save();
            ctx.translate(bars[0].x, Math.min(...bars.map(bar => bar.y)) - 4 - h / 2);
            ctx.transform(1, 0, -.21, 1, 0, 0);
            ctx.fillStyle = '#ffad2b';
            ctx.fillRect(-w / 2, -h / 2, w, h);
            if (worded) {
                ctx.fillStyle = '#102f37';
                ctx.font = `800 ${size}px "Barlow Condensed", sans-serif`;
                ctx.textAlign = 'center';
                ctx.textBaseline = 'alphabetic';
                const { actualBoundingBoxAscent: tall } = ctx.measureText('1ST');
                ctx.fillText('1ST', 0, tall / 2);
            }
            ctx.restore();
        }
    }
};

// API labels are English abbreviated months followed by a four-digit year.
function monthIndex(label) {
    const [month, year] = label.split(' ');
    return year * 12 + 'JanFebMarAprMayJunJulAugSepOctNovDec'.indexOf(month) / 3;
}

function loadCharts() {
    // Race is the tab the page opens on.
    if (document.querySelector('#comparison.tab-content.active')) {
        loadComparisonChart();
    }
    destroyChart('activity');
    refreshActivity = null;
    const canvas = document.getElementById('activity');
    if (!canvas) return;
    const status = canvas.previousElementSibling;
    const range = document.getElementById('history');
    const buttons = document.querySelectorAll('[data-metric]');
    // Both metrics come with the page; /api/<metric> is the fallback.
    const inline = document.getElementById('chart-data');
    const cache = inline ? JSON.parse(inline.textContent) : {};
    let metric = 'trips';
    // Legend clicks, by series (true = hidden); they last across metric and
    // range changes. Untouched, Lyft Bike starts hidden beside transit, but
    // shows when there's no transit to show, so a bike-only chart isn't blank.
    const hiddenSeries = new Map();
    // What last pressed the chart: 'mouse', 'touch' or 'pen'. Read here, not
    // from the click, because older Safari's clicks don't say.
    let pointerType = 'mouse';
    canvas.addEventListener('pointerdown', event => { pointerType = event.pointerType; });

    // quiet: new data under a chart that's already up, so don't regrow it.
    function render(quiet = false) {
        const source = cache[metric];
        const money = metric === 'costs';
        const format = value => (value < 0 ? '−' : '') + (money ? '$' : '')
            + Math.abs(value).toLocaleString('en-US', { maximumFractionDigits: money ? 2 : 0 });
        const months = Number(range.value);
        const last = monthIndex(source.labels.at(-1));
        const start = months ? source.labels.findIndex(label => monthIndex(label) > last - months) : 0;
        const labels = source.labels.slice(start);
        const periods = source.periods.slice(start);
        // Lyft Bike isn't transit: it gets its own bar beside the transit stack.
        const datasets = source.datasets.map(series => ({
            ...themedSeries(series), data: series.data.slice(start),
            stack: series.label === 'Lyft Bike' ? 'bike' : 'transit'
        })).filter(series => series.data.some(Boolean));
        const transit = datasets.some(series => series.stack === 'transit');
        datasets.forEach(series => {
            series.hidden = hiddenSeries.get(series.label)
                ?? (series.stack === 'bike' && transit);
        });
        const firsts = (source.firsts || []).map(p => periods.indexOf(p)).filter(i => i >= 0);
        const sideBar = datasets.some(series => series.stack === 'bike');
        const animation = matchMedia('(prefers-reduced-motion: reduce)').matches ? false : { duration: 320 };

        destroyChart('activity');
        if (!datasets.length) {
            // Back after a long break: their new rides are in a month that isn't over.
            status.textContent = months ? `Nothing in the last ${months} full months.` : 'Nothing yet.';
            status.className = 'text-muted';
            status.hidden = false;
            canvas.hidden = true;
            return;
        }
        status.hidden = true;
        canvas.hidden = false;
        canvas.setAttribute('aria-label', (money ? 'Spending' : 'Rides') + ' by month and transit service');
        charts.activity = new Chart(canvas, {
            type: 'bar',
            data: { labels, datasets },
            plugins: [firstFlags],
            options: {
                maintainAspectRatio: false,
                layout: { padding: { top: firsts.length ? 22 : 0 } },
                animation: quiet ? false : animation,
                datasets: { bar: { borderRadius: 2, maxBarThickness: 42, categoryPercentage: sideBar ? .82 : .71, barPercentage: sideBar ? 1 : .9 } },
                interaction: { mode: 'index', intersect: false },
                // Clicking a bar opens that month's rides in that service;
                // clicking elsewhere in the month opens all of them. A finger
                // can't hover, so a tap only shows the month's breakdown.
                onClick(event, _active, chart) {
                    if (pointerType !== 'mouse') return;
                    const [bar] = chart.getElementsAtEventForMode(event, 'nearest', { intersect: true }, false);
                    const [column] = bar ? [bar] : chart.getElementsAtEventForMode(event, 'index', { intersect: false }, false);
                    if (!column) return;
                    const params = new URLSearchParams({ period: periods[column.index] });
                    if (bar) params.set('category', chart.data.datasets[bar.datasetIndex].label);
                    openRides(params.toString());
                },
                onHover(event, active) {
                    event.native.target.style.cursor = active.length ? 'pointer' : 'default';
                },
                plugins: {
                    firstFlags: { firsts },
                    legend: {
                        position: 'bottom', align: 'center',
                        onClick(event, item, legend) {
                            Chart.defaults.plugins.legend.onClick.call(this, event, item, legend);
                            const label = legend.chart.data.datasets[item.datasetIndex].label;
                            hiddenSeries.set(label, !legend.chart.isDatasetVisible(item.datasetIndex));
                        },
                        labels: {
                            boxHeight: 9, boxWidth: 9, padding: 18,
                            // A hidden one has no bars at all, so its square fades too.
                            generateLabels: chart => legendNames(
                                datasets, (_, i) => chart.isDatasetVisible(i), 'rect'
                            ).map(item => chart.isDatasetVisible(item.datasetIndex)
                                ? item : {
                                    ...item,
                                    fillStyle: Chart.helpers.color(item.fillStyle).alpha(.4).rgbString(),
                                }),
                        }
                    },
                    tooltip: {
                        // Transit rides and their total, then Lyft Bike
                        // (its own bar) a little below, when it's shown
                        filter: (item, i, items) => item.raw !== 0
                            && (item.dataset.stack !== 'bike'
                                || items.every(o => o.dataset.stack === 'bike' || o.raw === 0)),
                        footerSpacing: 7,
                        callbacks: {
                            label: ctx => ctx.dataset.label + ': ' + format(ctx.raw),
                            footer: items => {
                                const transit = items.filter(item => item.dataset.stack !== 'bike');
                                if (!transit.length) return [];
                                const lines = ['Total: '
                                    + format(transit.reduce((sum, item) => sum + item.raw, 0))];
                                const chart = items[0].chart;
                                const index = items[0].dataIndex;
                                if (firsts.includes(index)) lines.push('1st among friends');
                                chart.data.datasets.forEach((set, k) => {
                                    const value = set.data[index];
                                    if (set.stack === 'bike' && value && chart.isDatasetVisible(k)) {
                                        lines.push(set.label + ': ' + format(value));
                                    }
                                });
                                return lines;
                            }
                        }
                    }
                },
                scales: {
                    x: {
                        stacked: true, grid: { display: false }, border: { display: false },
                        ticks: { ...monthTicks, padding: 8, callback(index) {
                            const label = labels[index];
                            return months && labels.length > 1 ? label.slice(0, 3) : label;
                        } }
                    },
                    y: {
                        stacked: true, beginAtZero: true, border: { display: false, dash: [4, 4] },
                        ticks: { precision: 0, maxTicksLimit: 7, padding: 8, callback: format }
                    }
                }
            }
        });
        if (quiet) charts.activity.options.animation = animation;
    }

    refreshActivity = data => {
        Object.assign(cache, data);
        if (charts.activity && cache[metric].labels.length) render(true);
        else selectMetric(metric);
    };

    async function selectMetric(key) {
        metric = key;
        buttons.forEach(btn => btn.setAttribute('aria-pressed', btn.dataset.metric === key));
        status.className = 'chart-skeleton';
        status.textContent = '';
        status.hidden = false;
        canvas.hidden = true;
        try {
            if (!cache[key]) cache[key] = await getJson('/api/' + key);
            if (!canvas.isConnected || key !== metric) return;
            if (cache[key].labels.length) return render();
            status.textContent = 'No activity recorded yet.';
        } catch (error) {
            if (key !== metric) return;
            if (error instanceof SignedOut && signInAgain()) return;
            status.textContent = 'The chart didn’t load. Pick Rides or Spending to try again.';
        }
        status.className = 'text-muted';
    }

    buttons.forEach(btn => btn.addEventListener('click', () => selectMetric(btn.dataset.metric)));
    range.addEventListener('change', () => selectMetric(metric));
    selectMetric(metric);
}

// Race: a transit race, and under it a smaller Lyft Bike race when anyone
// in it rides Lyft Bike. A chart with nothing to compare stays hidden.
function loadComparisonChart() {
    const panel = document.getElementById('comparison');
    if (!panel || panel.dataset.loaded) return;
    panel.dataset.loaded = '1';

    getJson('/api/comparison')
        .then(data => {
            const transit = data.labels.length > 0;
            const bike = data.bike.labels.length > 0;
            document.getElementById('race-transit').hidden = !transit;
            document.getElementById('race-bike').hidden = !bike;
            if (transit) raceChart('comparison', 'race-transit', data, data.me, 2.4, 1.1);
            if (bike) raceChart('bikeComparison', 'race-bike', data.bike, data.me, 4, 1.6);
            if (transit && bike) {
                panel.querySelector('#race-transit h3').textContent = 'Transit rides per month';
            }
            const empty = document.getElementById('race-empty');
            empty.textContent = 'No full months to compare yet.';
            // Without friends, the invitation above says it all.
            empty.hidden = transit || bike || !data.friends;
        })
        .catch(error => {
            delete panel.dataset.loaded;
            if (error instanceof SignedOut && signInAgain()) return;
            const empty = document.getElementById('race-empty');
            if (error instanceof SignedOut) {
                const link = Object.assign(document.createElement('a'),
                    { href: '/login', textContent: 'Sign in again' });
                empty.replaceChildren(link, ' to see the race.');
            } else {
                empty.textContent = 'The race didn’t load. Open the tab again to retry.';
            }
            empty.hidden = false;
        });
}

// More lines than this and the race fades all but the viewer's, the top three
// in the standings above it, and whoever is tapped.
const CROWD = 6;
const racePicks = new Map();  // name -> lit or not, once tapped

function raceLeaders() {
    const board = document.querySelector('[data-board-for]:not([hidden])');
    return [...board?.querySelectorAll('.lane-name') ?? []].slice(0, 3).map(e => e.title);
}

function repaintRaces() {
    for (const chart of [charts.comparison, charts.bikeComparison]) {
        chart?.paintRace();
        chart?.update('none');
    }
}

function raceChart(name, sectionId, data, own, wide, narrow) {
    // Already drawn once: this is newer data, so skip the entrance.
    const quiet = Boolean(charts[name]);
    destroyChart(name);
    const section = document.getElementById(sectionId);
    section.hidden = false;
    // Months a person's data doesn't cover are null, so their line stops there.
    // One month alone draws no line, so it gets a dot.
    const datasets = data.datasets.map(series => ({
        ...themedSeries(series),
        pointRadius: series.data.filter(count => count !== null).length === 1 ? 4 : 0,
    }));
    const crowded = datasets.length > CROWD;
    // The standings are about transit; the bike race goes by its own rides.
    const total = series => series.data.reduce((sum, count) => sum + count, 0);
    const riders = [...datasets].sort((a, b) => total(b) - total(a)).slice(0, 3).map(d => d.label);
    const leaders = () => name === 'bikeComparison' ? riders : raceLeaders();
    const stands = label => !crowded || label === own
        || (racePicks.get(label) ?? leaders().includes(label));
    const toggle = label => {
        if (label === own) return;
        racePicks.set(label, !stands(label));
        repaintRaces();
    };
    const paint = () => {
        if (!crowded) return;
        for (const series of datasets) {
            const mine = series.label === own;
            const lit = stands(series.label);
            // backgroundColor keeps their own color, for the legend.
            const color = lit ? series.backgroundColor : Chart.defaults.color + '40';
            Object.assign(series, {
                borderColor: color,
                pointBackgroundColor: color,
                borderWidth: mine ? 4 : lit ? 3 : 1.5,
                pointHoverRadius: lit ? 4 : 0,
                order: mine ? 0 : lit ? 1 : 2,
            });
        }
    };
    paint();
    charts[name] = new Chart(section.querySelector('canvas'), {
        type: 'line',
        data: { labels: data.labels, datasets },
        options: {
            responsive: true,
            ...(quiet && { animation: false }),
            maintainAspectRatio: true,
            aspectRatio: window.innerWidth < 640 ? narrow : wide,
            ...(crowded && {
                onClick(event, _, chart) {
                    if (event.y > chart.chartArea.bottom) return;
                    const near = chart.getElementsAtEventForMode(
                        event.native, 'nearest', { axis: 'xy', intersect: false }, false)[0];
                    if (near && Math.hypot(near.element.x - event.x, near.element.y - event.y) < 16) {
                        toggle(datasets[near.datasetIndex].label);
                    }
                },
            }),
            elements: {
                line: { cubicInterpolationMode: 'monotone', borderWidth: 2.5 },
                point: { radius: 0, hoverRadius: 4 },
            },
            interaction: {
                mode: 'index',
                intersect: false,
            },
            plugins: {
                legend: {
                    position: 'bottom',
                    align: 'start',
                    labels: {
                        boxWidth: 8, boxHeight: 8, padding: 14,
                        ...(crowded && {
                            generateLabels: () => legendNames(
                                datasets, series => stands(series.label), 'rectRounded'),
                        }),
                    },
                    ...(crowded && {
                        onClick: (event, item) => toggle(item.text),
                    }),
                },
                tooltip: { filter: item => stands(item.dataset.label) },
            },
            scales: {
                x: {
                    grid: { display: false },
                    border: { display: false },
                    ticks: monthTicks,
                },
                y: {
                    beginAtZero: true,
                    border: { display: false },
                    ticks: { precision: 0 },
                }
            }
        }
    });
    charts[name].paintRace = paint;
}

// Rides panel: chart bars, table cells and stops all open it with filters.
// Opened from a table below it, the panel offers the way back down.
let cameFrom = null;

function showWayBack() {
    const rides = document.getElementById('rides');
    if (!rides || !cameFrom || rides.querySelector('.way-back')) return;
    const back = Object.assign(document.createElement('button'), {
        type: 'button', className: 'cell-link way-back', textContent: '↓ Back to ' + cameFrom.name
    });
    rides.prepend(back);
}

document.body.addEventListener('click', event => {
    const back = event.target.closest('.way-back');
    if (!back || !cameFrom) return;
    // Its table may have been replaced by newer data meanwhile.
    const from = cameFrom.link.isConnected && cameFrom.link.offsetParent
        ? cameFrom.link : document.getElementById('dataTabs');
    cameFrom = null;
    back.remove();
    const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
    from.scrollIntoView({
        block: from.id === 'dataTabs' ? 'start' : 'center', behavior: reduce ? 'auto' : 'smooth'
    });
    from.focus({ preventScroll: true });
});

function openRides(query) {
    const panel = document.getElementById('rides');
    if (!panel) return;
    htmx.ajax('GET', '/partials/rides' + (query ? '?' + query : ''), {
        target: panel, swap: 'outerHTML'
    }).then(() => {
        const rides = document.getElementById('rides');
        if (!rides) return;
        rides.classList.add('is-just-filtered');
        setTimeout(() => rides.classList.remove('is-just-filtered'), 900);
        // Bring the panel into view unless its top is already on screen.
        const top = rides.getBoundingClientRect().top;
        if (top < 0 || top > innerHeight * .6) {
            const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
            rides.scrollIntoView({ block: 'start', behavior: reduce ? 'auto' : 'smooth' });
        }
    });
}

document.body.addEventListener('click', event => {
    const link = event.target.closest('[data-rides]');
    if (link) {
        const tabs = link.closest('#dataTabs');
        if (tabs) {
            const { tab } = tabs.querySelector('.tab-btn.active').dataset;
            cameFrom = { link, name: { annual: 'years', monthly: 'months' }[tab] || 'routes' };
        } else if (link.closest('#reach')) {
            document.getElementById('reach').close();
            cameFrom = { link: reachOpener, name: 'routes' };
        } else if (!link.closest('#rides')) {
            cameFrom = null;
        }
        openRides(link.dataset.rides);
        return;
    }
    const row = event.target.closest('.ride');
    if (!row) return;
    if (event.target.closest('a, button:not(.ride-toggle), input, select')) return;
    if (window.getSelection()?.toString()) return;
    const detail = row.querySelector('.ride-detail');
    const toggle = row.querySelector('.ride-toggle');
    if (!detail) return;
    const open = detail.hidden;
    detail.hidden = !open;
    row.classList.toggle('is-open', open);
    if (toggle) toggle.setAttribute('aria-expanded', String(open));
});

// Long tables come with their first rows only (data-partial). The rest is
// fetched when "Load more" is about to scroll into view, so it's usually there
// by the time it's pressed.
const tableRequests = new Map();

async function fetchTable(id) {
    const page = await getPage('/partials/table/' + encodeURIComponent(id));
    const table = page.getElementById(id);
    if (!table) throw new Error('No table ' + id);
    return table;
}

async function completeTable(id) {
    const whole = await fetchTable(id);
    const table = document.getElementById(id);
    if (!table?.matches('[data-partial]')) return;
    const words = el => el.textContent.replace(/\s+/g, ' ');
    const rows = [...whole.querySelectorAll('tbody tr')];
    const have = [...table.querySelectorAll('tbody tr')];
    const same = words(table.tHead) === words(whole.tHead)
        && have.every((row, i) => rows[i] && words(row) === words(rows[i]));
    if (same) {
        // Add to it rather than replace it: a finger may be on a cell.
        table.tBodies[0].append(...rows.slice(have.length));
        table.removeAttribute('data-partial');
    } else {
        // New rides since the page loaded.
        table.replaceWith(whole);
    }
}

function wholeTable(id) {
    if (!document.getElementById(id)?.matches('[data-partial]')) return null;
    if (!tableRequests.has(id)) {
        tableRequests.set(id, completeTable(id).finally(() => tableRequests.delete(id)));
    }
    return tableRequests.get(id);
}

const moreInView = 'IntersectionObserver' in window && new IntersectionObserver(entries => {
    for (const { isIntersecting, target } of entries) {
        if (!isIntersecting) continue;
        moreInView.unobserve(target);
        // If it fails, pressing the button tries again.
        wholeTable(target.dataset.showMore)?.catch(() => {});
    }
}, { rootMargin: '600px 0px' });

function watchLoadMore() {
    if (!moreInView) return;
    moreInView.disconnect();
    document.querySelectorAll('[data-show-more]').forEach(btn => moreInView.observe(btn));
}

// Runs once the table is whole; false if the rest couldn't be fetched.
async function withWholeTable(id, btn) {
    const request = wholeTable(id);
    if (!request) return true;
    btn.disabled = true;
    try {
        await request;
        return true;
    } catch (error) {
        if (error instanceof SignedOut) signInAgain();
        return false;
    } finally {
        btn.disabled = false;
    }
}

// "Load more" on tables whose later rows start hidden.
document.body.addEventListener('click', async event => {
    const btn = event.target.closest('[data-show-more]');
    if (!btn || !await withWholeTable(btn.dataset.showMore, btn)) return;
    const table = document.getElementById(btn.dataset.showMore);
    if (!table) return;
    const step = Number(btn.dataset.step) || 25;
    const hidden = [...table.querySelectorAll('tbody tr.row-more')];
    hidden.slice(0, step).forEach(row => row.classList.remove('row-more'));
    if (hidden.length <= step) btn.remove();
});

// Keep backwards compatibility for any button using [data-show-all].
document.body.addEventListener('click', event => {
    const btn = event.target.closest('[data-show-all]');
    if (!btn) return;
    document.getElementById(btn.dataset.showAll)?.classList.add('show-all');
    btn.remove();
});

// "N more systems": show the rest of the per-system counts or totals.
document.addEventListener('click', (event) => {
    const btn = event.target.closest('[data-show-facts]');
    if (btn) btn.closest('.route-coverage, .route-systems')?.classList.add('show-facts');
});

// "New in 2026": show only the routes first taken that year, or all again.
document.addEventListener('click', async (event) => {
    const btn = event.target.closest('[data-show-new]');
    if (!btn || !await withWholeTable(btn.dataset.showNew, btn)) return;
    const on = btn.getAttribute('aria-pressed') !== 'true';
    btn.setAttribute('aria-pressed', String(on));
    document.getElementById(btn.dataset.showNew)?.classList.toggle('only-new', on);
});

// Share dialog: pick an image, then hand it to the phone's share sheet or save
// it. The image is fetched as soon as it's picked, because browsers only open
// the share sheet straight from a tap, with the file already in hand.
let sharedImage = null;

async function showShareImage(dialog, key) {
    const image = dialog.querySelector('.share-image');
    const frame = dialog.querySelector('.share-frame');
    const send = dialog.querySelector('[data-share-send]');
    const save = dialog.querySelector('[data-share-save]');
    const failed = dialog.querySelector('.share-failed');
    const wanted = {};
    sharedImage = wanted;
    frame.classList.add('is-loading');
    failed.hidden = true;
    send.disabled = true;
    save.removeAttribute('href');
    try {
        const reply = await getOwn('/share.png?key=' + encodeURIComponent(key));
        const blob = await reply.blob();
        if (sharedImage !== wanted) return;  // another was picked meanwhile
        const name = 'clippertv-' + key.toLowerCase().replace(/[^a-z0-9]+/g, '-') + '.png';
        wanted.file = new File([blob], name, { type: 'image/png' });
        if (image.src) URL.revokeObjectURL(image.src);
        image.src = URL.createObjectURL(blob);
        image.alt = dialog.querySelector('select:not([hidden])').selectedOptions[0].text;
        save.href = image.src;
        save.download = name;
        send.hidden = !navigator.canShare?.({ files: [wanted.file] });
        send.disabled = false;
    } catch (error) {
        if (error instanceof SignedOut && signInAgain()) return;
        if (sharedImage === wanted) failed.hidden = false;
    } finally {
        if (sharedImage === wanted) frame.classList.remove('is-loading');
    }
}

function pickShareKind(dialog, kind, key) {
    dialog.querySelectorAll('[data-share-kind]').forEach(btn => {
        btn.setAttribute('aria-pressed', String(btn.dataset.shareKind === kind));
    });
    let shown;
    dialog.querySelectorAll('select').forEach(select => {
        select.hidden = select.dataset.kind !== kind;
        if (!select.hidden) shown = select;
    });
    if (key) shown.value = key;
    showShareImage(dialog, shown.value);
}

async function openShare(dialog, want) {
    sharedImage = null;
    try {
        const at = '?key=' + encodeURIComponent(want);
        dialog.innerHTML = await (await getOwn('/partials/share' + at)).text();
    } catch (error) {
        if (error instanceof SignedOut) signInAgain();
        return;
    }
    if (!dialog.open) dialog.showModal();
    const selects = [...dialog.querySelectorAll('select')];
    if (!selects.length) return;
    const match = selects.find(s => s.dataset.kind === want)
        || selects.find(s => [...s.options].some(o => o.value === want))
        || selects.find(s => s.dataset.kind === want.split(':')[0])
        || selects[0];
    const listed = [...match.options].some(o => o.value === want);
    pickShareKind(dialog, match.dataset.kind, listed ? want : null);
}

// A rider with no name yet can add one without leaving their image.
document.body.addEventListener('submit', async event => {
    const form = event.target.closest('[data-share-name]');
    if (!form) return;
    event.preventDefault();
    const dialog = document.getElementById('share');
    const key = dialog.querySelector('select:not([hidden])').value;
    const button = form.querySelector('button');
    button.disabled = true;
    try {
        await getOwn('/settings/name', { method: 'POST', body: new FormData(form) });
    } catch (error) {
        button.disabled = false;
        if (error instanceof SignedOut && signInAgain()) return;
        button.textContent = 'Not saved. Try again';
        return;
    }
    await openShare(dialog, key);
    refreshNow();  // the page's heading has the name too
});

// "Your reach": a system's lines or stations (or every system), ridden and left.
let reachOpener = null;

document.body.addEventListener('click', async event => {
    const dialog = document.getElementById('reach');
    if (!dialog) return;
    if (event.target === dialog || event.target.closest('[data-reach-close]')) {
        dialog.close();
        return;
    }
    const open = event.target.closest('[data-reach]');
    if (!open) return;
    try {
        const url = '/partials/reach?system=' + encodeURIComponent(open.dataset.reach);
        dialog.innerHTML = await (await getOwn(url)).text();
    } catch (error) {
        if (error instanceof SignedOut) signInAgain();
        return;
    }
    if (!dialog.open) {  // or a system's tile, from inside it
        reachOpener = open;
        dialog.showModal();
    }
    dialog.scrollTop = 0;
});

document.body.addEventListener('click', event => {
    const open = event.target.closest('[data-share-image]');
    const dialog = document.getElementById('share');
    if (!dialog) return;
    if (open) {
        openShare(dialog, open.dataset.shareImage);
        return;
    }
    // A click on the dialog itself is on the backdrop around its content.
    if (event.target === dialog || event.target.closest('[data-share-close]')) {
        dialog.close();
        return;
    }
    const kind = event.target.closest('[data-share-kind]');
    if (kind) {
        pickShareKind(dialog, kind.dataset.shareKind);
        return;
    }
    if (event.target.closest('[data-share-send]') && sharedImage?.file) {
        // Closing the share sheet rejects too; there's nothing to report.
        const image = { files: [sharedImage.file] };
        const linked = { ...image, url: location.origin + '/' };
        navigator.share(navigator.canShare(linked) ? linked : image).catch(() => {});
    }
});

document.body.addEventListener('change', event => {
    const select = event.target.closest('#share select');
    if (select) showShareImage(document.getElementById('share'), select.value);
});

// An HTMX request bounced to Access's sign-in page fails like a dropped
// connection; ask once more to tell the two apart.
document.body.addEventListener('htmx:sendError', () => {
    getJson('/api/freshness', { cache: 'no-store' }).catch(error => {
        if (error instanceof SignedOut) signInAgain();
    });
});

// Tab click handling via event delegation (works across HTMX swaps)
document.body.addEventListener('click', function(event) {
    const btn = event.target.closest('.tab-btn');
    if (!btn) return;
    const tabGroup = btn.closest('.tab-group');
    const pinned = tabsPinned(tabGroup);
    // Room for a short tab to sit under the pinned tabs, so they don't jump.
    if (pinned) tabGroup.style.minHeight = '100vh';
    switchTab(tabGroup.id, btn.dataset.tab);
    if (btn.dataset.tab === 'comparison') {
        loadComparisonChart();
    }
    // Start the next tab at its top, not partway down like the last one.
    if (pinned) scrollBy({ top: tabsOffset(tabGroup), behavior: 'instant' });
});

// The Race tab's standings, for the month or the year.
function showBoard(key) {
    const boards = [...document.querySelectorAll('[data-board-for]')];
    if (!boards.some(board => board.dataset.boardFor === key)) return;
    boards.forEach(board => { board.hidden = board.dataset.boardFor !== key; });
    document.querySelectorAll('[data-board]').forEach(btn => {
        btn.setAttribute('aria-pressed', String(btn.dataset.board === key));
    });
    repaintRaces();
}

document.body.addEventListener('click', event => {
    const btn = event.target.closest('[data-board]');
    if (btn) {
        showBoard(btn.dataset.board);
        return;
    }
    // A place elsewhere on the page opens the standings it comes from.
    const link = event.target.closest('[data-open-race]');
    if (link) openRace(link.dataset.openRace);
});

function openRace(board) {
    const tabGroup = document.getElementById('dataTabs');
    if (!tabGroup) return;
    showBoard(board);
    switchTab(tabGroup.id, 'comparison');
    // The chart is still loading: keep room for it, or the page is too short
    // to scroll the tabs to the top.
    tabGroup.style.minHeight = '100vh';
    loadComparisonChart();
    const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
    tabGroup.scrollIntoView({ block: 'start', behavior: reduce ? 'auto' : 'smooth' });
    tabGroup.querySelector('[data-tab="comparison"]').focus({ preventScroll: true });
}

// An ask to race answered from a banner. A new friend comes into the page where
// it is; with more asks to answer, the standings wait for the last one.
let racesAccepted = false;

document.body.addEventListener('race-answered', async event => {
    const { accepted, left } = event.detail;
    racesAccepted ||= accepted;
    const open = racesAccepted && !left;
    if (open) racesAccepted = false;
    if (accepted || open) await refreshNow();
    if (open) openRace('month');
});

// Whether to see friends' friends, answered: the question goes, and a yes shows
// who they are, under the standings.
document.body.addEventListener('names-answered', async event => {
    document.getElementById('names-ask')?.remove();
    await refreshNow();
    const people = document.getElementById('people');
    if (!event.detail.shown || !people) return;
    openRace('month');
    if (people.children.length) people.scrollIntoView({ block: 'center' });
});

// Someone picked from that list had picked the rider too: they're racing.
document.body.addEventListener('friend-added', refreshNow);

// The notice that a race started, followed to the standings.
document.body.addEventListener('race-opened', async () => {
    await refreshNow();
    openRace('month');
});

// How far the tabs' own place in the page is from the top of the screen.
function tabsOffset(tabGroup) {
    return tabGroup.getBoundingClientRect().top + tabGroup.clientTop
        + parseFloat(getComputedStyle(tabGroup).paddingTop);
}

// On phones the tabs stay at the top of the screen while their section scrolls.
function tabsPinned(tabGroup) {
    const tabs = tabGroup.querySelector('.tabs');
    return getComputedStyle(tabs).position === 'sticky' && tabsOffset(tabGroup) < 0;
}

// Quiet updates. When the rider's data changes, fetch the page again and swap
// in only the parts that came back different, so the scroll position, open
// tab, chart settings and ride filters all stay as they were.
const LIVE_PARTS = [
    '#banners', '#import-status', '#recap', '#news', '.empty-state',
    '#import-done', '.panorama .eyebrow', '.panorama h1', '.top-totals', '.summary',
    '#rides .rides-header', '#rides .ride-filters', '#rides .rides-total',
    '#rides .ride-passes', '#rides .ride-list',
    '#table-tabs', '#routes', '#standings',
];
// Each part as the server last sent it, before clicks and scripts changed it.
const sentParts = new Map();
// The rides panel's own request, once it's been filtered, and whether
// "Load more" has added to its list.
let ridesUrl = null;
let ridesExtended = false;

function rememberParts(within = '') {
    for (const part of LIVE_PARTS) {
        if (!part.startsWith(within)) continue;
        sentParts.set(part, document.querySelector(part)?.outerHTML);
    }
}

document.body.addEventListener('htmx:afterSwap', event => {
    const { target, pathInfo } = event.detail;
    if (target.id === 'rides') {
        ridesUrl = pathInfo.finalRequestPath;
        ridesExtended = false;
        rememberParts('#rides');
        showWayBack();
    } else if (target.matches('.ride-more')) {
        ridesExtended = true;
    }
});

const typingIn = el => {
    const field = document.activeElement;
    return Boolean(field?.matches('input, select, textarea') && el.contains(field));
};

// Bring what the rider had open or expanded in a part over to its new copy.
function keepState(from, to) {
    const pairs = selector => {
        const next = [...to.querySelectorAll(selector)];
        return [...from.querySelectorAll(selector)]
            .map((el, i) => [el, next[i]]).filter(([, el]) => el);
    };
    if (from.matches('.tab-content')) {
        to.classList.toggle('active', from.classList.contains('active'));
    }
    pairs('.tab-content').forEach(([a, b]) => {
        b.classList.toggle('active', a.classList.contains('active'));
    });
    const board = from.querySelector('[data-board][aria-pressed="true"]')?.dataset.board;
    if (board && to.querySelector(`[data-board="${board}"]`)) {
        to.querySelectorAll('[data-board]').forEach(btn => {
            btn.setAttribute('aria-pressed', String(btn.dataset.board === board));
        });
        to.querySelectorAll('[data-board-for]').forEach(el => {
            el.hidden = el.dataset.boardFor !== board;
        });
    }
    pairs('details').forEach(([a, b]) => { b.open = a.open; });
    pairs('.ride').forEach(([a, b]) => {
        if (!a.classList.contains('is-open') || a.textContent !== b.textContent) return;
        b.classList.add('is-open');
        b.querySelector('.ride-detail').hidden = false;
        b.querySelector('.ride-toggle').setAttribute('aria-expanded', 'true');
    });
    pairs('.route-coverage, .route-systems').forEach(([a, b]) => {
        b.classList.toggle('show-facts', a.classList.contains('show-facts'));
    });
    pairs('[data-show-new]').forEach(([a, b]) => {
        b.setAttribute('aria-pressed', a.getAttribute('aria-pressed'));
    });
    pairs('.routes-table').forEach(([a, b]) => {
        b.classList.toggle('only-new', a.classList.contains('only-new'));
    });
    from.querySelectorAll('table[id]').forEach(a => {
        const b = to.querySelector('#' + a.id);
        if (!b) return;
        const shown = a.querySelectorAll('tbody tr:not(.row-more)').length;
        [...b.querySelectorAll('tbody tr')].slice(0, shown)
            .forEach(row => row.classList.remove('row-more'));
        if (!b.querySelector('.row-more') && !b.matches('[data-partial]')) {
            to.querySelector(`[data-show-more="${a.id}"]`)?.remove();
        }
    });
}

// At the top of the page, a banner that comes or goes slides the page along
// rather than jolting it. Further down, holdScroll keeps it out of the way.
function easeHeight(el, from) {
    const to = el.offsetHeight;
    if (from === to || scrollY > 0) return;
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    el.animate(
        [{ height: from + 'px', overflow: 'hidden' }, { height: to + 'px', overflow: 'hidden' }],
        { duration: 260, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' }
    );
}

function swapPart(old, next) {
    const scrolled = [...old.querySelectorAll('.table-container')].map(el => el.scrollLeft);
    keepState(old, next);
    next.classList.add('is-quiet');
    const height = old.offsetHeight;
    const line = next.querySelector('.import-line');
    const from = old.querySelector('.import-line')?.style.getPropertyValue('--at');
    const to = line?.style.getPropertyValue('--at');
    if (from) line?.style.setProperty('--at', from);
    old.replaceWith(next);
    showView();
    appearance.updateSwatches();
    if (from && line) {
        // The train runs on from where it was.
        line.getBoundingClientRect();
        line.style.setProperty('--at', to);
    }
    if (next.matches('.banners')) easeHeight(next, height);
    next.querySelectorAll('.table-container').forEach((el, i) => {
        el.scrollLeft = scrolled[i] || 0;
    });
    htmx.process(next);
}

// Hold the section at the top of the screen still while something above it
// changes height. Safari doesn't do this by itself; browsers that do are told
// not to, so it isn't done twice.
function holdScroll(change) {
    const root = document.documentElement;
    const section = scrollY > 0 && [...document.querySelectorAll(
        '.panorama, .summary, .chart-panel, #rides, #dataTabs'
    )].find(el => el.getBoundingClientRect().bottom > 0);
    const before = section && section.getBoundingClientRect().top;
    root.style.overflowAnchor = 'none';
    change();
    if (section && section.isConnected) {
        scrollBy({ top: section.getBoundingClientRect().top - before, behavior: 'instant' });
    } else if (section) {
        // .summary is itself a part, so its old copy is gone.
        const again = document.querySelector('.' + section.classList[0]);
        if (again) {
            scrollBy({ top: again.getBoundingClientRect().top - before, behavior: 'instant' });
        }
    }
    requestAnimationFrame(() => requestAnimationFrame(() => {
        root.style.overflowAnchor = '';
    }));
}

function loadScript(src) {
    return new Promise((resolve, reject) => {
        const script = Object.assign(document.createElement('script'), { src });
        script.onload = resolve;
        script.onerror = reject;
        document.head.append(script);
    });
}

async function getPage(url) {
    const html = await (await getOwn(url, { cache: 'no-store' })).text();
    return new DOMParser().parseFromString(html, 'text/html');
}

// The import is over: say so where its progress was.
function showImportDone() {
    const status = document.getElementById('import-status');
    const done = document.getElementById('import-done');
    if (!status || !done || status.children.length) return;
    status.classList.remove('is-quiet');
    status.replaceChildren(done.content.cloneNode(true));
}

// Returns the new #freshness mark, or null to leave it for the next check.
async function updateDashboard(stale = () => false) {
    const page = await getPage('/');
    if (stale()) return null;
    const mark = page.getElementById('freshness');
    const script = doc => doc.querySelector('script[src*="/dashboard.js"]')?.getAttribute('src');
    if (!mark || script(page) !== script(document)) {
        // Signed out, or a new version of the site: start over.
        location.reload();
        return null;
    }
    // A filtered rides panel is updated from its own request.
    const filtered = ridesUrl;
    if (filtered && page.getElementById('rides')) {
        const rides = (await getPage(filtered)).getElementById('rides');
        if (rides) page.getElementById('rides').replaceWith(rides);
    }

    // Each part as sent, before its tables are filled in to match this page's.
    const sent = new Map(LIVE_PARTS.map(part => [part, page.querySelector(part)?.outerHTML]));
    await Promise.all([...page.querySelectorAll('table[data-partial]')].map(async table => {
        const mine = document.getElementById(table.id);
        if (!mine || mine.matches('[data-partial]')) return;
        const part = LIVE_PARTS.find(part => table.closest(part));
        if (sent.get(part) !== sentParts.get(part)) table.replaceWith(await fetchTable(table.id));
    }));

    const imported = document.getElementById('freshness').dataset.import === 'running'
        && !mark.dataset.import;
    const content = document.getElementById('dashboard-content');
    const next = page.getElementById('dashboard-content');
    const differs = part => !document.querySelector(part) !== !page.querySelector(part);
    if (LIVE_PARTS.some(part => !part.startsWith('#rides') && differs(part))) {
        // A different page altogether: the first rides have arrived.
        if (typingIn(content) || document.getElementById('share')?.open) return null;
        const chartScript = page.querySelector('script[src*="/vendor/chart"]');
        if (chartScript && !window.Chart) {
            await loadScript(chartScript.getAttribute('src'));
            setUpCharts();
        }
        Object.keys(charts).forEach(destroyChart);
        content.replaceChildren(...next.childNodes);
        showView();
        appearance.updateSwatches();
        ridesUrl = null;
        ridesExtended = false;
        rememberParts();
        htmx.process(content);
        if (window.Chart) loadCharts();
        watchLoadMore();
        animateHeroNumbers();
        if (imported) showImportDone();
        return mark;
    }

    holdScroll(() => {
        // Filters changed while this was loading: the panel is newer than it.
        const parts = LIVE_PARTS.filter(part => !part.startsWith('#rides') || filtered === ridesUrl);
        if (parts.some(part => part.startsWith('#rides') && differs(part))) {
            const rides = document.getElementById('rides');
            if (!typingIn(rides)) {
                swapPart(rides, page.getElementById('rides'));
                ridesExtended = false;
                rememberParts('#rides');
                showWayBack();
            }
        } else {
            for (const part of parts) {
                const old = document.querySelector(part);
                const fresh = page.querySelector(part);
                if (!old || sent.get(part) === sentParts.get(part)) continue;
                if (part === '#rides .ride-list' && ridesExtended) continue;
                if (typingIn(old)) continue;
                sentParts.set(part, sent.get(part));
                swapPart(old, fresh);
            }
        }
        if (imported) showImportDone();
    });

    const data = document.getElementById('chart-data');
    const newData = page.getElementById('chart-data');
    if (data && newData && data.textContent !== newData.textContent) {
        data.textContent = newData.textContent;
        refreshActivity?.(JSON.parse(newData.textContent));
    }
    watchLoadMore();
    // Race loads when its tab opens; have it load again.
    const friends = document.getElementById('comparison');
    if (friends?.dataset.loaded) {
        delete friends.dataset.loaded;
        if (friends.classList.contains('active')) loadComparisonChart();
    }
    return mark;
}

// Update now, after the rider changed something, rather than at the next check.
// Another change meanwhile makes this one's page out of date: its own follows.
let refreshes = 0;

async function refreshNow() {
    const mine = ++refreshes;
    try {
        const mark = await updateDashboard(() => mine !== refreshes);
        if (mark) document.getElementById('freshness').replaceWith(mark);
    } catch {
        // The next check picks it up.
    }
}

// Keep an open dashboard current. It checks /api/freshness when the tab
// comes back into view and every so often while it's on screen, and updates
// when the rider's data has changed: after the morning import, a bank-card
// upload's rebuild, or each month a first import adds. Checks come every few
// seconds while an import or an upload's rebuild is under way. A tab left
// open but untouched stops checking after a while, so it doesn't keep the
// server awake overnight; looking at it again starts it up.
const FAST_CHECK = 5000;
const SLOW_CHECK = 60000;
const IDLE_AFTER = 30 * 60000;
const AWAY_AFTER = 2 * 60000;

function watchFreshness() {
    const shown = () => document.getElementById('freshness').dataset;
    if (!document.getElementById('freshness')) return;
    let busy = shown().import === 'running' || Boolean(shown().pending);
    let checking = false;
    let lastActive = Date.now();
    let lastCheck = Date.now();
    let timer = null;

    function schedule() {
        clearTimeout(timer);
        timer = null;
        if (document.hidden) return;
        if (!busy && Date.now() - lastActive > IDLE_AFTER) return;
        timer = setTimeout(check, busy ? FAST_CHECK : SLOW_CHECK);
    }

    async function check() {
        if (checking) return;
        checking = true;
        lastCheck = Date.now();
        try {
            // Open but left alone, the page may not be on anyone's screen.
            const away = Date.now() - lastActive > AWAY_AFTER;
            const now = await getJson(`/api/freshness${away ? '?away=1' : ''}`, { cache: 'no-store' });
            const { version, import: state, backTo, banners } = shown();
            const changed = now.version !== version || now.banners !== banners || (state === 'running'
                && (now.state !== 'running' || (now.back_to || '') !== backTo));
            const mark = changed && await updateDashboard();
            if (mark) document.getElementById('freshness').replaceWith(mark);
            busy = now.state === 'running' || now.pending || (changed && !mark);
        } catch (error) {
            // Signed out: sign in again, which comes back to a fresh page.
            if (error instanceof SignedOut && signInAgain()) return;
            // A dropped request: try again next time.
        } finally {
            checking = false;
        }
        schedule();
    }

    function wake() {
        const idle = !timer;
        lastActive = Date.now();
        if (document.hidden) return;
        if (idle && Date.now() - lastCheck > 15000) check();
        else if (idle) schedule();
    }

    document.addEventListener('visibilitychange', () => {
        if (document.hidden) {
            clearTimeout(timer);
            timer = null;
        } else {
            wake();
        }
    });
    for (const type of ['pointerdown', 'keydown', 'scroll', 'focus']) {
        window.addEventListener(type, () => {
            lastActive = Date.now();
            if (!timer && !document.hidden) wake();
        }, { passive: true });
    }
    schedule();
}

// The switch at the top: the month's, the year's or all-time numbers. All of
// them come with the page.
let topView = 'month';

function showView() {
    if (!document.querySelector(`[data-show-view="${topView}"]`)) topView = 'month';
    document.querySelectorAll('[data-show-view]').forEach(button => {
        button.setAttribute('aria-pressed', String(button.dataset.showView === topView));
    });
    document.querySelectorAll('[data-view]').forEach(el => {
        el.hidden = el.dataset.view !== topView;
    });
}

document.addEventListener('click', event => {
    const button = event.target.closest('[data-show-view]');
    if (!button || button.dataset.showView === topView) return;
    const before = new Map(shownNumbers().map(el => [el.dataset.count, finalText(el)]));
    topView = button.dataset.showView;
    showView();
    shownNumbers().forEach(el => {
        const from = before.get(el.dataset.count);
        if (!from) return;
        // As many digits as it ends with all along, so the words beside it stay put.
        const digits = String(parseNumber(finalText(el))).length;
        const least = digits > 1 ? 10 ** (digits - 1) : 0;
        countTo(el, Math.max(least, Math.min(10 ** digits - 1, parseNumber(from))), 450);
    });
});

// The numbers at the top count to their value: from zero when the page opens,
// from the last view's number when the switch is used.
const counting = new WeakMap(); // number on the move -> the text it ends on

const shownNumbers = () => [...document.querySelectorAll('[data-view]:not([hidden]) [data-count]')];
const finalText = el => counting.get(el)?.text ?? el.textContent.trim();
const parseNumber = text => parseInt(text.replace(/[$,]/g, ''), 10);

function countTo(el, from, duration) {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const text = finalText(el);
    const prefix = text.startsWith('$') ? '$' : '';
    const target = parseNumber(text);
    const run = { text };
    counting.set(el, run);
    // Digits differ in width: hold the line as wide as it will end.
    const line = el.closest('dt');
    el.textContent = text;
    if (line) line.style.cssText = `width: ${line.getBoundingClientRect().width}px; white-space: nowrap`;
    const began = performance.now();
    function frame(now) {
        if (counting.get(el) !== run) return; // started over
        const t = Math.min(1, Math.max(0, (now - began) / duration));
        const eased = 1 - Math.pow(1 - t, 3);
        el.textContent = prefix + Math.round(from + (target - from) * eased).toLocaleString('en-US');
        if (t < 1) {
            requestAnimationFrame(frame);
        } else {
            el.textContent = text;
            line?.removeAttribute('style');
            counting.delete(el);
        }
    }
    frame(began);
}

function animateHeroNumbers() {
    shownNumbers().filter(el => el.closest('.totals')).forEach(el => countTo(el, 0, 650));
}

// Scroll-triggered entrance for framed print plates below the fold.
function bindScrollReveals() {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    if (!('IntersectionObserver' in window)) return;
    const targets = [...document.querySelectorAll('.chart-panel, .route-highlights, .route-coverage, .route-systems')];
    if (!targets.length) return;
    const io = new IntersectionObserver((entries) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                entry.target.classList.add('is-revealed');
                io.unobserve(entry.target);
            }
        });
    }, { threshold: 0.01, rootMargin: '120px 0px 40px 0px' });
    targets.forEach(el => {
        const rect = el.getBoundingClientRect();
        if (rect.top < window.innerHeight * 1.1) return;
        el.classList.add('reveal-ready');
        io.observe(el);
    });
    const revealPassed = () => {
        targets.forEach(el => {
            if (!el.classList.contains('reveal-ready') || el.classList.contains('is-revealed')) return;
            if (el.getBoundingClientRect().top < window.innerHeight * 1.15) {
                el.classList.add('is-revealed');
                io.unobserve(el);
            }
        });
    };
    window.addEventListener('scroll', revealPassed, { passive: true });
}

// The Bay illustration's far planes trail the scroll (style.css reads --bay-scroll).
function bindScrollParallax() {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    let raf = 0;
    function update() {
        raf = 0;
        const hero = document.querySelector('.panorama');
        const scene = hero && hero.querySelector('.bay-scene');
        if (!hero || !scene) return;
        const span = Math.max(240, hero.offsetHeight + 80);
        const p = Math.max(0, Math.min(1, window.scrollY / span));
        scene.style.setProperty('--bay-scroll', p.toFixed(3));
    }
    window.addEventListener('scroll', () => {
        if (!raf) raf = requestAnimationFrame(update);
    }, { passive: true });
    update();
}

// Scripts are deferred: the page has been parsed by the time this runs.
rememberParts();
if (window.Chart) {
    setUpCharts();
    loadCharts();
}
// Canvas text doesn't wait for a font the way the page does.
document.fonts?.load('800 15px "Barlow Condensed"').then(() => charts.activity?.draw());
animateHeroNumbers();
bindScrollParallax();
bindScrollReveals();
watchLoadMore();
watchFreshness();
if (location.hash === '#friends') openRace('month');
