// Chart.js defaults to match style.css
Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
Chart.defaults.font.size = 12;
function chartPalette() {
    const css = getComputedStyle(document.documentElement);
    Chart.defaults.color = css.getPropertyValue('--muted').trim();
    Chart.defaults.borderColor = css.getPropertyValue('--hairline').trim();
}
chartPalette();
Chart.defaults.plugins.legend.labels.usePointStyle = true;
Chart.defaults.plugins.legend.labels.pointStyle = 'rectRounded';
Chart.defaults.plugins.tooltip.backgroundColor = '#0d2238';
Chart.defaults.plugins.tooltip.padding = 10;
Chart.defaults.plugins.tooltip.cornerRadius = 8;
Chart.defaults.plugins.tooltip.boxPadding = 4;
Chart.defaults.plugins.tooltip.usePointStyle = true;

// Month labels like "Jan 2025": skip some rather than tilt them
const monthTicks = { maxRotation: 0, autoSkip: true, autoSkipPadding: 12 };

// Track chart instances for cleanup on rider switch
const charts = {};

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
    chartPalette();
    for (const chart of Object.values(charts)) {
        if (!chart) continue;
        // Chart.js copies scale defaults when it creates the chart.
        for (const scale of Object.values(chart.options.scales)) {
            scale.ticks.color = Chart.defaults.color;
            scale.grid.color = Chart.defaults.borderColor;
        }
        chart.data.datasets.forEach(colorSeries);
        chart.update('none');
    }
});

function destroyChart(name) {
    if (charts[name]) {
        charts[name].destroy();
        charts[name] = null;
    }
}

// API labels are English abbreviated months followed by a four-digit year.
function monthIndex(label) {
    const [month, year] = label.split(' ');
    return year * 12 + 'JanFebMarAprMayJunJulAugSepOctNovDec'.indexOf(month) / 3;
}

function loadCharts() {
    destroyChart('activity');
    const canvas = document.getElementById('activity');
    if (!canvas) return;
    const status = canvas.previousElementSibling;
    const range = document.getElementById('history');
    const buttons = document.querySelectorAll('[data-metric]');
    const cache = {};
    let metric = 'trips';

    function render() {
        const source = cache[metric];
        const money = metric === 'costs';
        const format = value => (money ? '$' : '') + value.toLocaleString('en-US', {
            maximumFractionDigits: money ? 2 : 0
        });
        const months = Number(range.value);
        const last = monthIndex(source.labels.at(-1));
        const start = months ? source.labels.findIndex(label => monthIndex(label) > last - months) : 0;
        const labels = source.labels.slice(start);
        const periods = source.periods.slice(start);
        const datasets = source.datasets.map(series => ({
            ...themedSeries(series), data: series.data.slice(start)
        })).filter(series => series.data.some(Boolean));

        destroyChart('activity');
        status.hidden = true;
        canvas.hidden = false;
        canvas.setAttribute('aria-label', (money ? 'Spending' : 'Rides') + ' by month and transit service');
        charts.activity = new Chart(canvas, {
            type: 'bar',
            data: { labels, datasets },
            options: {
                maintainAspectRatio: false,
                animation: matchMedia('(prefers-reduced-motion: reduce)').matches ? false : { duration: 320 },
                datasets: { bar: { borderRadius: 0, maxBarThickness: 42, categoryPercentage: .71 } },
                interaction: { mode: 'index', intersect: false },
                // Tapping a bar opens that month's rides in that service;
                // tapping elsewhere in the month opens all of them.
                onClick(event, _active, chart) {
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
                    legend: {
                        position: 'bottom', align: 'center',
                        labels: { boxHeight: 9, boxWidth: 9, padding: 18, pointStyle: 'rect' }
                    },
                    tooltip: {
                        filter: item => item.raw !== 0,
                        callbacks: {
                            label: ctx => ctx.dataset.label + ': ' + format(ctx.raw),
                            footer: items => 'Total: ' + format(items.reduce((sum, item) => sum + item.raw, 0))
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
    }

    async function selectMetric(key) {
        metric = key;
        buttons.forEach(btn => btn.setAttribute('aria-pressed', btn.dataset.metric === key));
        status.className = 'chart-skeleton';
        status.textContent = '';
        status.hidden = false;
        canvas.hidden = true;
        try {
            if (!cache[key]) {
                const response = await fetch('/api/' + key);
                if (!response.ok) throw new Error(response.status);
                cache[key] = await response.json();
            }
            if (!canvas.isConnected || key !== metric) return;
            if (cache[key].labels.length) return render();
            status.textContent = 'No activity recorded yet.';
        } catch {
            if (key !== metric) return;
            status.textContent = 'Activity unavailable. Select the metric again to retry.';
        }
        status.className = 'text-muted';
    }

    buttons.forEach(btn => btn.addEventListener('click', () => selectMetric(btn.dataset.metric)));
    range.addEventListener('change', () => selectMetric(metric));
    selectMetric(metric);
}

function loadComparisonChart() {
    const compCanvas = document.getElementById('comparisonChart');
    if (!compCanvas) return;
    if (charts.comparison) return; // already loaded

    fetch('/api/comparison')
        .then(r => r.json())
        .then(data => {
            charts.comparison = new Chart(compCanvas, {
                type: 'line',
                data: { labels: data.labels, datasets: data.datasets.map(themedSeries) },
                options: {
                    responsive: true,
                    maintainAspectRatio: true,
                    aspectRatio: window.innerWidth < 640 ? 1.1 : 2.4,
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
                            labels: { boxWidth: 8, boxHeight: 8, padding: 14 },
                        }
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
                        }
                    }
                }
            });
        });
}

// Rides panel: chart bars, table cells and stops all open it with filters.
function openRides(query) {
    const panel = document.getElementById('rides');
    if (!panel) return;
    htmx.ajax('GET', '/partials/rides' + (query ? '?' + query : ''), {
        target: panel, swap: 'outerHTML'
    }).then(() => {
        const rides = document.getElementById('rides');
        if (!rides) return;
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
    if (link) openRides(link.dataset.rides);
});

// Re-init charts after HTMX swaps dashboard content
document.body.addEventListener('htmx:afterSwap', function(event) {
    if (event.detail.target.id === 'dashboard-content') {
        destroyChart('comparison');
        loadCharts();
    }
});

// Tab click handling via event delegation (works across HTMX swaps)
document.body.addEventListener('click', function(event) {
    const btn = event.target.closest('.tab-btn');
    if (!btn) return;
    const tabGroup = btn.closest('.tab-group');
    switchTab(tabGroup.id, btn.dataset.tab);
    if (btn.dataset.tab === 'comparison') {
        loadComparisonChart();
    }
});

// While a new user's first import runs, check every few seconds and reload
// when it reaches further back or finishes, so the page fills in by itself.
function watchImport(backTo) {
    const check = async () => {
        try {
            const resp = await fetch("/api/import-status", { cache: "no-store" });
            if (resp.ok) {
                const status = await resp.json();
                if (status.state !== "running" || status.back_to !== backTo) {
                    location.reload();
                    return;
                }
            }
        } catch (e) {
            // A dropped request: try again next time.
        }
        setTimeout(check, 5000);
    };
    setTimeout(check, 5000);
}
