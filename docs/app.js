/* PriceDropTracker ES - Cloud Dashboard powered by GitHub Pages + GitHub Actions. */

const STORAGE_KEY = 'pdt_github_config_v2';
const STATE_PATH = 'data/state.json';
const WORKFLOW_FILE = 'price_check.yml';
const CHART_COLORS = ['#10b981', '#38bdf8', '#f59e0b', '#a78bfa', '#fb7185', '#2dd4bf'];

let stateData = { version: 2, last_run_at: null, products: [] };
let stateSha = null;
let pollTimer = null;
let historyChart = null;

function isLocalBackend() {
  const h = window.location.hostname;
  return h === '127.0.0.1' || h === 'localhost';
}

function detectRepoFromUrl() {
  const host = window.location.hostname;
  if (host.endsWith('.github.io')) {
    const owner = host.split('.')[0];
    const parts = window.location.pathname.split('/').filter(Boolean);
    const repo = parts[0] || '';
    return { owner, repo };
  }
  return { owner: '', repo: '' };
}

function loadConfig() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) return JSON.parse(raw);
  } catch {
    // ignore
  }
  const guessed = detectRepoFromUrl();
  return { owner: guessed.owner, repo: guessed.repo, token: '' };
}

function saveConfig(cfg) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(cfg));
}

function clearConfig() {
  localStorage.removeItem(STORAGE_KEY);
}

function isCloudConnected() {
  const cfg = loadConfig();
  return Boolean(cfg.owner && cfg.repo && cfg.token);
}

/* UTF-8 safe Base64 helpers for € and Spanish accents */
function encodeUtf8Base64(text) {
  const bytes = new TextEncoder().encode(text);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary);
}

function decodeUtf8Base64(b64) {
  const cleaned = b64.replace(/\s+/g, '');
  const binary = atob(cleaned);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return new TextDecoder().decode(bytes);
}

function escapeHtml(val) {
  if (val === null || val === undefined) return '';
  return String(val)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function formatEur(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return '--';
  return `€${Number(val).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function formatRelative(iso) {
  if (!iso) return 'Never';
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return iso;
  const diffSec = Math.max(0, Math.floor((Date.now() - then.getTime()) / 1000));
  if (diffSec < 15) return 'Just now';
  if (diffSec < 60) return `${diffSec}s ago`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  return `${Math.floor(diffHr / 24)}d ago`;
}

function showToast(msg, variant = 'info') {
  const box = document.getElementById('toast-container');
  const styles = {
    success: 'border-emerald-500/40 bg-emerald-950/90 text-emerald-200',
    error: 'border-rose-500/40 bg-rose-950/90 text-rose-200',
    warning: 'border-amber-500/40 bg-amber-950/90 text-amber-200',
    info: 'border-slate-700 bg-slate-900/95 text-slate-100',
  };
  const el = document.createElement('div');
  el.className = `pointer-events-auto max-w-sm rounded-xl border px-4 py-3 text-sm shadow-xl transition-opacity ${styles[variant] || styles.info}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    setTimeout(() => el.remove(), 300);
  }, 4500);
}

/* GitHub REST API wrapper */
async function ghApi(path, options = {}) {
  const cfg = loadConfig();
  if (!cfg.owner || !cfg.repo || !cfg.token) {
    throw new Error('Connect GitHub first.');
  }
  const url = `https://api.github.com/repos/${cfg.owner}/${cfg.repo}${path}`;
  const resp = await fetch(url, {
    ...options,
    headers: {
      Authorization: `Bearer ${cfg.token}`,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
  });
  if (resp.status === 204) return null;
  let body = null;
  try {
    body = await resp.json();
  } catch {
    body = null;
  }
  if (!resp.ok) {
    const err = new Error((body && body.message) || `GitHub API error (${resp.status})`);
    err.status = resp.status;
    throw err;
  }
  return body;
}

/* State Loading & Saving */
async function fetchState() {
  if (isCloudConnected()) {
    const file = await ghApi(`/contents/${STATE_PATH}?t=${Date.now()}`);
    stateSha = file.sha;
    stateData = JSON.parse(decodeUtf8Base64(file.content));
    return;
  }
  if (isLocalBackend()) {
    const resp = await fetch(`/api/state?t=${Date.now()}`);
    if (resp.ok) {
      stateData = await resp.json();
      return;
    }
  }
  // Public read-only fallback on GitHub Pages
  const resp = await fetch(`https://raw.githubusercontent.com/${detectRepoFromUrl().owner}/${detectRepoFromUrl().repo}/main/${STATE_PATH}?t=${Date.now()}`);
  if (resp.ok) {
    stateData = await resp.json();
  }
}

async function persistState(commitMessage) {
  if (isCloudConnected()) {
    const encoded = encodeUtf8Base64(`${JSON.stringify(stateData, null, 2)}\n`);
    const res = await ghApi(`/contents/${STATE_PATH}`, {
      method: 'PUT',
      body: JSON.stringify({
        message: commitMessage,
        content: encoded,
        sha: stateSha,
      }),
    });
    stateSha = res.content.sha;
    return;
  }
  if (isLocalBackend()) {
    const resp = await fetch('/api/state', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(stateData),
    });
    if (!resp.ok) throw new Error('Failed to save local state.');
    return;
  }
  openConnectModal();
  throw new Error('Connect GitHub first to save changes.');
}

async function dispatchWorkflow(mode = 'check') {
  if (isCloudConnected()) {
    await ghApi(`/actions/workflows/${WORKFLOW_FILE}/dispatches`, {
      method: 'POST',
      body: JSON.stringify({
        ref: 'main',
        inputs: { mode },
      }),
    });
    return;
  }
  if (isLocalBackend()) {
    const endpoint = mode === 'test_email' ? '/api/test-notification' : '/api/check-all';
    const resp = await fetch(endpoint, { method: 'POST' });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.message || data.detail || 'Action failed');
    if (data.state) stateData = data.state;
    return data;
  }
  openConnectModal();
  throw new Error('Connect GitHub first.');
}

async function loadEmailSetting() {
  const input = document.getElementById('input-alert-email');
  if (isCloudConnected()) {
    try {
      const v = await ghApi('/actions/variables/ALERT_EMAIL_TO');
      input.value = (v && v.value) || '';
    } catch (err) {
      if (err.status === 404) input.value = '';
    }
    return;
  }
  if (isLocalBackend()) {
    try {
      const resp = await fetch('/api/settings');
      if (resp.ok) {
        const data = await resp.json();
        input.value = data.alert_email_to || '';
      }
    } catch {
      // ignore
    }
  }
}

async function saveEmailSetting(email) {
  if (isCloudConnected()) {
    try {
      await ghApi('/actions/variables/ALERT_EMAIL_TO', {
        method: 'PATCH',
        body: JSON.stringify({ name: 'ALERT_EMAIL_TO', value: email }),
      });
    } catch (err) {
      if (err.status === 404) {
        await ghApi('/actions/variables', {
          method: 'POST',
          body: JSON.stringify({ name: 'ALERT_EMAIL_TO', value: email }),
        });
      } else {
        throw err;
      }
    }
    return;
  }
  if (isLocalBackend()) {
    const resp = await fetch('/api/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ alert_email_to: email }),
    });
    if (!resp.ok) throw new Error('Failed to save email setting.');
    return;
  }
  openConnectModal();
  throw new Error('Connect GitHub first.');
}

/* Rendering */
function updateCloudBadge() {
  const dot = document.getElementById('cloud-dot');
  const label = document.getElementById('cloud-label');
  const banner = document.getElementById('connect-banner');

  if (isCloudConnected()) {
    dot.className = 'h-1.5 w-1.5 rounded-full bg-emerald-400';
    label.textContent = 'GitHub Cloud';
    banner.classList.add('hidden');
  } else if (isLocalBackend()) {
    dot.className = 'h-1.5 w-1.5 rounded-full bg-sky-400';
    label.textContent = 'Local Mode';
    banner.classList.add('hidden');
  } else {
    dot.className = 'h-1.5 w-1.5 rounded-full bg-amber-400';
    label.textContent = 'Connect GitHub';
    banner.classList.remove('hidden');
  }
}

function deltaBadge(pct) {
  if (pct === null || pct === undefined) return '';
  const n = Number(pct);
  const txt = `${n > 0 ? '+' : ''}${n.toFixed(1)}%`;
  if (n < 0) return `<span class="rounded-md bg-emerald-500/15 px-2 py-0.5 text-xs font-semibold text-emerald-300">${escapeHtml(txt)}</span>`;
  if (n > 0) return `<span class="rounded-md bg-rose-500/15 px-2 py-0.5 text-xs font-semibold text-rose-300">${escapeHtml(txt)}</span>`;
  return `<span class="rounded-md bg-slate-800 px-2 py-0.5 text-xs text-slate-300">0.0%</span>`;
}

function renderProducts() {
  const container = document.getElementById('products-container');
  const lastRunEl = document.getElementById('last-run-info');
  lastRunEl.textContent = `Last cloud check: ${stateData.last_run_at ? formatRelative(stateData.last_run_at) : 'Never'}`;

  const products = stateData.products || [];
  if (!products.length) {
    container.innerHTML = `
      <div class="rounded-2xl border border-slate-800 bg-slate-900/50 px-6 py-14 text-center">
        <p class="text-base font-medium text-slate-200">No products tracked yet</p>
        <p class="mt-1 text-sm text-slate-400">Type a product name above (for example "Samsung 990 PRO 2TB SSD") and click "+ Track Everywhere".</p>
      </div>
    `;
    return;
  }

  container.innerHTML = products
    .map((p) => {
      const isSearching = p.status === 'searching';
      const offers = p.offers || [];
      const bestPriceHtml = p.best_price
        ? `<div class="text-2xl font-bold text-emerald-400">${escapeHtml(formatEur(p.best_price))}</div>
           <a href="${escapeHtml(p.best_url || '#')}" target="_blank" rel="noopener noreferrer" class="text-xs font-medium text-sky-400 hover:underline">${escapeHtml(p.best_store || 'Best store')}</a>`
        : isSearching
          ? `<div class="inline-flex items-center gap-2 text-sm text-sky-300"><span class="spinner"></span><span>Scanning stores...</span></div>`
          : `<div class="text-sm text-slate-500">${p.status === 'no_offers' ? 'No matching offers found yet' : 'Pending check'}</div>`;

      const targetText = p.target_price !== null && p.target_price !== undefined
        ? `<span class="rounded-md bg-slate-800 px-2 py-0.5 text-xs text-slate-300">Target: ${escapeHtml(formatEur(p.target_price))}</span>`
        : '';
      const medianText = p.median_14d
        ? `<span class="text-xs text-slate-400">14d median: ${escapeHtml(formatEur(p.median_14d))}</span>`
        : '';
      const pausedBadge = p.active === false
        ? `<span class="rounded-md border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] uppercase tracking-wide text-slate-400">Paused</span>`
        : '';

      const offerPills = offers
        .map((o, idx) => {
          const highlight = idx === 0
            ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
            : 'border-slate-800 bg-slate-950 text-slate-300 hover:border-slate-600';
          return `<a href="${escapeHtml(o.url)}" target="_blank" rel="noopener noreferrer"
            class="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition ${highlight}">
            <span>${escapeHtml(o.store_name)}</span>
            <span class="font-semibold">${escapeHtml(formatEur(o.price))}</span>
          </a>`;
        })
        .join('');

      return `
        <article class="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 shadow-lg ${p.active === false ? 'opacity-65' : ''}">
          <div class="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-center gap-2">
                <button type="button" data-action="chart" data-id="${escapeHtml(p.id)}"
                  class="text-left text-base font-semibold text-white transition hover:text-emerald-400">
                  ${escapeHtml(p.name)}
                </button>
                ${pausedBadge}
                ${targetText}
                ${deltaBadge(p.pct_delta)}
              </div>
              <div class="mt-1 flex flex-wrap items-center gap-3">
                ${medianText}
                <span class="text-xs text-slate-500">Checked: ${escapeHtml(formatRelative(p.last_checked_at))}</span>
              </div>
            </div>

            <div class="shrink-0 sm:text-right">${bestPriceHtml}</div>
          </div>

          ${offerPills ? `<div class="mt-4 flex flex-wrap gap-2">${offerPills}</div>` : ''}

          <div class="mt-4 flex flex-wrap items-center justify-end gap-2 border-t border-slate-800/80 pt-3">
            <button type="button" data-action="check" data-id="${escapeHtml(p.id)}"
              class="rounded-lg border border-sky-500/30 bg-sky-500/10 px-3 py-1.5 text-xs font-medium text-sky-300 hover:bg-sky-500/20">
              Check Now
            </button>
            <button type="button" data-action="chart" data-id="${escapeHtml(p.id)}"
              class="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700">
              Chart
            </button>
            <button type="button" data-action="toggle" data-id="${escapeHtml(p.id)}"
              class="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700">
              ${p.active === false ? 'Resume' : 'Pause'}
            </button>
            <button type="button" data-action="delete" data-id="${escapeHtml(p.id)}"
              class="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300 hover:bg-rose-500/20">
              Delete
            </button>
          </div>
        </article>
      `;
    })
    .join('');

  maybeSchedulePoll();
}

function maybeSchedulePoll() {
  const hasSearching = (stateData.products || []).some((p) => p.status === 'searching');
  if (hasSearching && !pollTimer) {
    pollTimer = setInterval(async () => {
      try {
        await fetchState();
        renderProducts();
        if (!(stateData.products || []).some((p) => p.status === 'searching')) {
          clearInterval(pollTimer);
          pollTimer = null;
        }
      } catch {
        // ignore transient poll errors
      }
    }, 6000);
  } else if (!hasSearching && pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

/* History Chart Modal */
function openHistoryModal(productId) {
  const p = (stateData.products || []).find((item) => item.id === productId);
  if (!p) return;

  const modal = document.getElementById('history-modal');
  document.getElementById('history-title').textContent = p.name;
  document.getElementById('history-subtitle').textContent = p.target_price
    ? `Target: ${formatEur(p.target_price)} | Drop threshold: ${p.drop_threshold_pct ?? 15}%`
    : `Drop threshold: ${p.drop_threshold_pct ?? 15}%`;

  const emptyEl = document.getElementById('history-empty');
  const alertsBody = document.getElementById('history-alerts-tbody');

  if (historyChart) {
    historyChart.destroy();
    historyChart = null;
  }

  const history = p.price_history || [];
  if (!history.length) {
    emptyEl.classList.remove('hidden');
    emptyEl.classList.add('flex');
  } else {
    emptyEl.classList.add('hidden');
    emptyEl.classList.remove('flex');

    const storeSeries = {};
    let minTs = Infinity;
    let maxTs = -Infinity;

    history.forEach((snap) => {
      const ts = new Date(snap.checked_at).getTime();
      if (ts < minTs) minTs = ts;
      if (ts > maxTs) maxTs = ts;
      (snap.offers || []).forEach((o) => {
        if (!storeSeries[o.store_name]) storeSeries[o.store_name] = [];
        storeSeries[o.store_name].push({ x: ts, y: o.price });
      });
    });

    const datasets = Object.entries(storeSeries).map(([storeName, pts], idx) => ({
      label: storeName,
      data: pts,
      borderColor: CHART_COLORS[idx % CHART_COLORS.length],
      backgroundColor: CHART_COLORS[idx % CHART_COLORS.length],
      borderWidth: 2,
      pointRadius: 3,
      tension: 0.2,
      fill: false,
    }));

    if (!datasets.length) {
      datasets.push({
        label: 'Best Price',
        data: history.map((s) => ({ x: new Date(s.checked_at).getTime(), y: s.best_price })),
        borderColor: '#10b981',
        backgroundColor: '#10b981',
        borderWidth: 2,
        pointRadius: 3,
      });
    }

    if (p.target_price !== null && p.target_price !== undefined) {
      const x1 = minTs === maxTs ? minTs - 3600000 : minTs;
      const x2 = minTs === maxTs ? maxTs + 3600000 : maxTs;
      datasets.push({
        label: 'Target Price',
        data: [{ x: x1, y: Number(p.target_price) }, { x: x2, y: Number(p.target_price) }],
        borderColor: '#f43f5e',
        borderDash: [6, 6],
        borderWidth: 1.5,
        pointRadius: 0,
      });
    }

    const ctx = document.getElementById('history-chart').getContext('2d');
    historyChart = new Chart(ctx, {
      type: 'line',
      data: { datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: 'nearest', intersect: false },
        plugins: {
          legend: { labels: { color: '#cbd5e1', boxWidth: 12 } },
          tooltip: {
            callbacks: {
              title: (items) => (items.length ? new Date(items[0].parsed.x).toLocaleString() : ''),
              label: (item) => `${item.dataset.label}: ${formatEur(item.parsed.y)}`,
            },
          },
        },
        scales: {
          x: {
            type: 'linear',
            grid: { color: 'rgba(148,163,184,0.1)' },
            ticks: {
              color: '#94a3b8',
              maxTicksLimit: 6,
              callback: (v) => new Date(Number(v)).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }),
            },
          },
          y: {
            grid: { color: 'rgba(148,163,184,0.1)' },
            ticks: {
              color: '#94a3b8',
              callback: (v) => `€${Number(v).toFixed(0)}`,
            },
          },
        },
      },
    });
  }

  const alerts = p.alerts_sent || [];
  if (!alerts.length) {
    alertsBody.innerHTML = '<tr><td colspan="5" class="px-4 py-6 text-center text-slate-500">No alerts sent for this product yet.</td></tr>';
  } else {
    alertsBody.innerHTML = alerts
      .map((a) => `
        <tr>
          <td class="px-4 py-2.5 text-slate-300">${escapeHtml(new Date(a.sent_at).toLocaleString())}</td>
          <td class="px-4 py-2.5 text-slate-200">${escapeHtml(a.store_name || '--')}</td>
          <td class="px-4 py-2.5"><span class="rounded bg-emerald-500/15 px-2 py-0.5 text-emerald-300">${escapeHtml(a.trigger_type)}</span></td>
          <td class="px-4 py-2.5 font-semibold text-white">${escapeHtml(formatEur(a.price))}</td>
          <td class="px-4 py-2.5 text-slate-400">${escapeHtml(formatEur(a.reference_price))}</td>
        </tr>
      `)
      .join('');
  }

  modal.classList.remove('hidden');
  modal.classList.add('flex');
}

function closeHistoryModal() {
  const modal = document.getElementById('history-modal');
  modal.classList.add('hidden');
  modal.classList.remove('flex');
  if (historyChart) {
    historyChart.destroy();
    historyChart = null;
  }
}

/* Connect Modal */
function openConnectModal() {
  const cfg = loadConfig();
  document.getElementById('cfg-owner').value = cfg.owner || '';
  document.getElementById('cfg-repo').value = cfg.repo || '';
  document.getElementById('cfg-token').value = cfg.token || '';
  document.getElementById('connect-error').classList.add('hidden');
  const modal = document.getElementById('connect-modal');
  modal.classList.remove('hidden');
  modal.classList.add('flex');
}

function closeConnectModal() {
  const modal = document.getElementById('connect-modal');
  modal.classList.add('hidden');
  modal.classList.remove('flex');
}

/* Actions */
async function handleAddProduct(e) {
  e.preventDefault();
  const queryInput = document.getElementById('input-product-query');
  const targetInput = document.getElementById('input-target-price');
  const btn = document.getElementById('btn-add-product');
  const query = queryInput.value.trim();
  const targetRaw = targetInput.value.trim();
  if (!query) return;

  btn.disabled = true;
  try {
    const newProduct = {
      id: `p_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      name: query,
      query,
      target_price: targetRaw === '' ? null : Number(targetRaw),
      drop_threshold_pct: 15.0,
      active: true,
      status: 'searching',
      created_at: new Date().toISOString(),
      last_checked_at: null,
      best_price: null,
      best_currency: 'EUR',
      best_store: null,
      best_url: null,
      median_14d: null,
      pct_delta: null,
      offers: [],
      price_history: [],
      alerts_sent: [],
    };
    stateData.products = [newProduct, ...(stateData.products || [])];
    await persistState(`feat: track ${query}`);
    queryInput.value = '';
    targetInput.value = '';
    renderProducts();
    await dispatchWorkflow('check');
    showToast(`Scanning Spanish stores for "${query}" in the cloud...`, 'success');
    if (isLocalBackend()) {
      await fetchState();
      renderProducts();
    }
  } catch (err) {
    showToast(err.message, 'error');
    await fetchState().catch(() => {});
    renderProducts();
  } finally {
    btn.disabled = false;
  }
}

async function handleCheckNow() {
  const btn = document.getElementById('btn-check-all');
  btn.disabled = true;
  try {
    await dispatchWorkflow('check');
    showToast(isCloudConnected() ? 'Cloud price check started! Refreshing automatically...' : 'Price check complete.', 'success');
    if (isCloudConnected()) {
      (stateData.products || []).forEach((p) => {
        if (p.active !== false) p.status = 'searching';
      });
    } else {
      await fetchState();
    }
    renderProducts();
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    btn.disabled = false;
  }
}

async function handleSaveEmail(e) {
  e.preventDefault();
  const email = document.getElementById('input-alert-email').value.trim();
  const btn = document.getElementById('btn-save-email');
  btn.disabled = true;
  try {
    await saveEmailSetting(email);
    showToast(email ? `Alerts will be sent to ${email}.` : 'Alert email cleared.', 'success');
  } catch (err) {
    showToast(err.message, 'error');
  } finally {
    btn.disabled = false;
  }
}

async function handleTestEmail() {
  const email = document.getElementById('input-alert-email').value.trim();
  const btn = document.getElementById('btn-test-email');
  btn.disabled = true;
  try {
    if (email) await saveEmailSetting(email);
    const res = await dispatchWorkflow('test_email');
    if (isCloudConnected()) {
      showToast('Test email triggered on GitHub Actions! Check your inbox in ~30 seconds.', 'success');
    } else {
      showToast((res && res.message) || 'Test email sent.', 'success');
    }
  } catch (err) {
    showToast(err.message, 'warning');
  } finally {
    btn.disabled = false;
  }
}

async function handleCardAction(e) {
  const btn = e.target.closest('button[data-action]');
  if (!btn) return;
  const action = btn.dataset.action;
  const id = btn.dataset.id;

  if (action === 'chart') {
    openHistoryModal(id);
    return;
  }
  if (action === 'check') {
    await handleCheckNow();
    return;
  }
  if (action === 'toggle') {
    const prod = (stateData.products || []).find((p) => p.id === id);
    if (!prod) return;
    prod.active = prod.active === false;
    try {
      await persistState(`chore: toggle ${prod.name}`);
      renderProducts();
      showToast(prod.active ? 'Tracking resumed.' : 'Tracking paused.', 'info');
    } catch (err) {
      showToast(err.message, 'error');
    }
    return;
  }
  if (action === 'delete') {
    const prod = (stateData.products || []).find((p) => p.id === id);
    if (!prod) return;
    if (!window.confirm(`Stop tracking "${prod.name}"?`)) return;
    stateData.products = (stateData.products || []).filter((p) => p.id !== id);
    try {
      await persistState(`chore: remove ${prod.name}`);
      renderProducts();
      showToast('Product removed.', 'info');
    } catch (err) {
      showToast(err.message, 'error');
    }
  }
}

document.addEventListener('DOMContentLoaded', async () => {
  document.getElementById('btn-cloud-status').addEventListener('click', openConnectModal);
  document.getElementById('btn-banner-connect').addEventListener('click', openConnectModal);
  document.getElementById('btn-close-connect').addEventListener('click', closeConnectModal);
  document.getElementById('btn-cancel-connect').addEventListener('click', closeConnectModal);
  document.getElementById('btn-disconnect').addEventListener('click', () => {
    clearConfig();
    closeConnectModal();
    updateCloudBadge();
    showToast('Disconnected from GitHub.', 'info');
  });

  document.getElementById('connect-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const errEl = document.getElementById('connect-error');
    errEl.classList.add('hidden');
    const cfg = {
      owner: document.getElementById('cfg-owner').value.trim(),
      repo: document.getElementById('cfg-repo').value.trim(),
      token: document.getElementById('cfg-token').value.trim(),
    };
    saveConfig(cfg);
    try {
      await fetchState();
      await loadEmailSetting();
      updateCloudBadge();
      renderProducts();
      closeConnectModal();
      showToast('Connected to GitHub Cloud!', 'success');
    } catch (err) {
      clearConfig();
      errEl.textContent = err.message;
      errEl.classList.remove('hidden');
    }
  });

  document.getElementById('email-form').addEventListener('submit', handleSaveEmail);
  document.getElementById('btn-test-email').addEventListener('click', handleTestEmail);
  document.getElementById('add-product-form').addEventListener('submit', handleAddProduct);
  document.getElementById('btn-check-all').addEventListener('click', handleCheckNow);
  document.getElementById('products-container').addEventListener('click', handleCardAction);
  document.getElementById('btn-close-history').addEventListener('click', closeHistoryModal);
  document.getElementById('history-modal').addEventListener('click', (e) => {
    if (e.target.id === 'history-modal') closeHistoryModal();
  });
  document.getElementById('connect-modal').addEventListener('click', (e) => {
    if (e.target.id === 'connect-modal') closeConnectModal();
  });

  updateCloudBadge();
  try {
    await fetchState();
    await loadEmailSetting();
  } catch {
    // show empty or read-only banner
  }
  renderProducts();
});
