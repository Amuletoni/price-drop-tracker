/* Personal Price-Drop Tracker frontend controller. */

const CHART_COLORS = [
  '#10b981', // emerald
  '#38bdf8', // sky
  '#f59e0b', // amber
  '#a78bfa', // violet
  '#fb7185', // rose
  '#2dd4bf', // teal
];

let productsCache = [];
let checkingProductIds = new Set();
let historyChartInstance = null;

function escapeHtml(value) {
  if (value === null || value === undefined) return '';
  return String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function currencySymbol(code) {
  const map = { EUR: '€', USD: '$', GBP: '£', JPY: '¥' };
  const upper = (code || 'EUR').toUpperCase();
  return map[upper] || `${upper} `;
}

function formatPrice(val, currency = 'EUR') {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return '--';
  const num = Number(val);
  const sym = currencySymbol(currency);
  const formatted = num.toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return sym.endsWith(' ') ? `${formatted} ${sym.trim()}` : `${sym}${formatted}`;
}

function formatRelativeTime(iso) {
  if (!iso) return 'Never';
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return iso;
  const diffSec = Math.max(0, Math.floor((Date.now() - then.getTime()) / 1000));
  if (diffSec < 10) return 'Just now';
  if (diffSec < 60) return `${diffSec}s ago`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDay = Math.floor(diffHr / 24);
  return `${diffDay}d ago`;
}

function formatDateTime(iso) {
  if (!iso) return '--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function showToast(message, variant = 'info') {
  const container = document.getElementById('toast-container');
  const styles = {
    success: 'border-emerald-500/40 bg-emerald-950/90 text-emerald-200',
    error: 'border-rose-500/40 bg-rose-950/90 text-rose-200',
    warning: 'border-amber-500/40 bg-amber-950/90 text-amber-200',
    info: 'border-slate-700 bg-slate-900/95 text-slate-100',
  };
  const el = document.createElement('div');
  el.className = `pointer-events-auto max-w-sm rounded-xl border px-4 py-3 text-sm shadow-xl transition-opacity ${styles[variant] || styles.info}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    setTimeout(() => el.remove(), 300);
  }, 4500);
}

async function apiFetch(url, options = {}) {
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  const resp = await fetch(url, { ...options, headers });
  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }
  if (!resp.ok) {
    const detail = (data && (data.detail || data.message)) || `Request failed (${resp.status})`;
    const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

function renderChannelBadges(channels) {
  const container = document.getElementById('channel-badges');
  const badge = (label, active) => {
    const cls = active
      ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
      : 'border-slate-800 bg-slate-900 text-slate-500';
    const dot = active ? 'bg-emerald-400' : 'bg-slate-600';
    return `<span class="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${cls}">
      <span class="h-1.5 w-1.5 rounded-full ${dot}"></span>${escapeHtml(label)}
    </span>`;
  };
  container.innerHTML = `${badge('Telegram', Boolean(channels.telegram))}${badge('Email', Boolean(channels.email))}`;
}

function renderKpis(counts) {
  if (!counts) return;
  document.getElementById('kpi-active-products').textContent = counts.active_products ?? 0;
  document.getElementById('kpi-total-urls').textContent = counts.total_urls ?? 0;
  document.getElementById('kpi-total-alerts').textContent = counts.total_alerts ?? 0;
  document.getElementById('kpi-attention-urls').textContent = counts.attention_urls ?? 0;
}

function stockBadgeHtml(stockState) {
  if (stockState === 'in_stock') {
    return '<span class="inline-flex items-center rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-medium text-emerald-300">In Stock</span>';
  }
  if (stockState === 'out_of_stock') {
    return '<span class="inline-flex items-center rounded-full border border-rose-500/30 bg-rose-500/10 px-2.5 py-0.5 text-xs font-medium text-rose-300">Out of Stock</span>';
  }
  return '<span class="inline-flex items-center rounded-full border border-slate-700 bg-slate-800/70 px-2.5 py-0.5 text-xs font-medium text-slate-400">Unchecked</span>';
}

function statusBadgeHtml(status, lastError) {
  const titleAttr = lastError ? ` title="${escapeHtml(lastError)}"` : '';
  if (status === 'ok') {
    return `<span${titleAttr} class="inline-flex items-center rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-medium text-emerald-300">ok</span>`;
  }
  if (status === 'blocked') {
    return `<span${titleAttr} class="inline-flex cursor-help items-center rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-0.5 text-xs font-medium text-amber-300">blocked</span>`;
  }
  if (status === 'parse_error') {
    return `<span${titleAttr} class="inline-flex cursor-help items-center rounded-full border border-rose-500/30 bg-rose-500/10 px-2.5 py-0.5 text-xs font-medium text-rose-300">parse_error</span>`;
  }
  return '<span class="inline-flex items-center rounded-full border border-slate-700 bg-slate-800/70 px-2.5 py-0.5 text-xs font-medium text-slate-400">pending</span>';
}

function deltaBadgeHtml(pctDelta) {
  if (pctDelta === null || pctDelta === undefined) {
    return '<span class="text-slate-500">--</span>';
  }
  const num = Number(pctDelta);
  const label = `${num > 0 ? '+' : ''}${num.toFixed(1)}%`;
  if (num < 0) {
    return `<span class="inline-flex items-center rounded-md bg-emerald-500/15 px-2 py-0.5 text-xs font-semibold text-emerald-300">${escapeHtml(label)}</span>`;
  }
  if (num > 0) {
    return `<span class="inline-flex items-center rounded-md bg-rose-500/15 px-2 py-0.5 text-xs font-semibold text-rose-300">${escapeHtml(label)}</span>`;
  }
  return `<span class="inline-flex items-center rounded-md bg-slate-800 px-2 py-0.5 text-xs font-medium text-slate-300">0.0%</span>`;
}

function renderProductsTable() {
  const tbody = document.getElementById('products-tbody');
  if (!productsCache.length) {
    tbody.innerHTML = `
      <tr>
        <td colspan="8" class="px-6 py-16 text-center">
          <p class="text-base font-semibold text-white">Ready to track prices</p>
          <p class="mt-1.5 text-sm text-slate-400">Add a store URL directly, or load sample products to explore the dashboard and charts in one click.</p>
          <div class="mt-5 flex flex-wrap items-center justify-center gap-3">
            <button type="button" id="btn-empty-add"
              class="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2.5 text-sm font-medium text-white shadow-sm transition hover:bg-emerald-500">
              <span>+ Add Your First Product</span>
            </button>
            <button type="button" id="btn-empty-demo"
              class="inline-flex items-center gap-2 rounded-lg border border-sky-500/40 bg-sky-500/10 px-4 py-2.5 text-sm font-medium text-sky-300 transition hover:bg-sky-500/20 disabled:opacity-50">
              <span>Load Demo Products (1-Click)</span>
            </button>
          </div>
        </td>
      </tr>
    `;
    document.getElementById('btn-empty-add')?.addEventListener('click', () => openProductModal(null));
    document.getElementById('btn-empty-demo')?.addEventListener('click', handleLoadDemo);
    return;
  }

  tbody.innerHTML = productsCache
    .map((p) => {
      const isChecking = checkingProductIds.has(p.id);
      const currency = p.best_currency || 'EUR';
      const targetSub = p.target_price !== null && p.target_price !== undefined
        ? `<div class="mt-0.5 text-xs text-slate-400">Target: ${escapeHtml(formatPrice(p.target_price, currency))}</div>`
        : '';
      const pausedTag = p.active
        ? ''
        : '<span class="ml-2 rounded border border-slate-700 bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-slate-400">Paused</span>';

      const storePills = (p.urls || [])
        .map((u) => {
          const priceTxt = u.last_price !== null && u.last_price !== undefined
            ? ` ${formatPrice(u.last_price, u.last_currency || currency)}`
            : '';
          const dotColor = u.last_status === 'ok'
            ? (u.in_stock ? 'bg-emerald-400' : 'bg-rose-400')
            : u.last_status === 'blocked'
              ? 'bg-amber-400'
              : u.last_status === 'parse_error'
                ? 'bg-rose-400'
                : 'bg-slate-600';
          const title = u.last_error ? `${u.store_name}: ${u.last_error}` : u.url;
          return `<a href="${escapeHtml(u.url)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(title)}"
            class="inline-flex items-center gap-1.5 rounded-md border border-slate-800 bg-slate-900 px-2 py-0.5 text-xs text-slate-300 transition hover:border-slate-600 hover:text-white"
            onclick="event.stopPropagation()">
            <span class="h-1.5 w-1.5 rounded-full ${dotColor}"></span>
            <span>${escapeHtml(u.store_name)}</span>
            <span class="text-slate-400">${escapeHtml(priceTxt)}</span>
          </a>`;
        })
        .join('');

      const bestPriceDisplay = p.best_in_stock_price !== null && p.best_in_stock_price !== undefined
        ? `<div class="font-semibold text-white">${escapeHtml(formatPrice(p.best_in_stock_price, currency))}</div>${p.best_store_name ? `<div class="text-xs text-slate-400">${escapeHtml(p.best_store_name)}</div>` : ''}`
        : '<span class="text-slate-500">--</span>';

      const medianDisplay = p.median_14d !== null && p.median_14d !== undefined
        ? `<span class="text-slate-200">${escapeHtml(formatPrice(p.median_14d, currency))}</span>`
        : '<span class="text-slate-500">--</span>';

      const rowOpacity = p.active ? '' : 'opacity-65';

      return `
        <tr class="transition hover:bg-slate-900/70 ${rowOpacity}">
          <td class="px-5 py-4 align-top">
            <button type="button" data-action="history" data-id="${p.id}"
              class="text-left font-medium text-white transition hover:text-emerald-400">
              ${escapeHtml(p.name)}${pausedTag}
            </button>
            ${targetSub}
            <div class="mt-2 flex flex-wrap gap-1.5">${storePills}</div>
          </td>
          <td class="px-4 py-4 align-top whitespace-nowrap">${bestPriceDisplay}</td>
          <td class="px-4 py-4 align-top whitespace-nowrap">${medianDisplay}</td>
          <td class="px-4 py-4 align-top whitespace-nowrap">${deltaBadgeHtml(p.pct_delta)}</td>
          <td class="px-4 py-4 align-top whitespace-nowrap">${stockBadgeHtml(p.stock_state)}</td>
          <td class="px-4 py-4 align-top whitespace-nowrap">${statusBadgeHtml(p.status, p.last_error)}</td>
          <td class="px-4 py-4 align-top whitespace-nowrap text-xs text-slate-400" title="${escapeHtml(formatDateTime(p.last_checked_at))}">
            ${escapeHtml(formatRelativeTime(p.last_checked_at))}
          </td>
          <td class="px-5 py-4 align-top whitespace-nowrap text-right">
            <div class="inline-flex items-center gap-1.5">
              <button type="button" data-action="check" data-id="${p.id}" ${isChecking ? 'disabled' : ''}
                class="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/30 bg-sky-500/10 px-2.5 py-1.5 text-xs font-medium text-sky-300 transition hover:bg-sky-500/20 disabled:opacity-60">
                ${isChecking ? '<span class="spinner"></span><span>Checking</span>' : '<span>Check Now</span>'}
              </button>
              <button type="button" data-action="toggle" data-id="${p.id}"
                class="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition hover:bg-slate-700"
                title="${p.active ? 'Pause scheduled checks' : 'Resume scheduled checks'}">
                ${p.active ? 'Pause' : 'Resume'}
              </button>
              <button type="button" data-action="edit" data-id="${p.id}"
                class="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition hover:bg-slate-700">
                Edit
              </button>
              <button type="button" data-action="history" data-id="${p.id}"
                class="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition hover:bg-slate-700">
                History
              </button>
              <button type="button" data-action="delete" data-id="${p.id}"
                class="rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-xs font-medium text-rose-300 transition hover:bg-rose-500/20">
                Delete
              </button>
            </div>
          </td>
        </tr>
      `;
    })
    .join('');
}

async function refreshAll() {
  try {
    const [statusData, productsData] = await Promise.all([
      apiFetch('/api/status'),
      apiFetch('/api/products'),
    ]);
    renderChannelBadges(statusData.channels || {});
    productsCache = productsData.products || [];
    renderKpis(productsData.counts || statusData.counts);
    renderProductsTable();
  } catch (err) {
    showToast(`Failed to load dashboard: ${err.message}`, 'error');
  }
}

/* ---------------- Add / Edit Modal ---------------- */

function createUrlRow(urlData = {}) {
  const row = document.createElement('div');
  row.className = 'url-row rounded-xl border border-slate-800 bg-slate-950/70 p-3';
  row.innerHTML = `
    <input type="hidden" class="url-id" value="${escapeHtml(urlData.id ?? '')}" />
    <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-12">
      <div class="sm:col-span-6">
        <label class="mb-1 block text-[11px] font-medium text-slate-400">Product URL *</label>
        <input type="url" required placeholder="https://www.amazon.de/dp/..."
          class="url-input w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder-slate-500 focus:border-emerald-500 focus:outline-none"
          value="${escapeHtml(urlData.url || '')}" />
      </div>
      <div class="sm:col-span-3">
        <label class="mb-1 block text-[11px] font-medium text-slate-400">Store Name</label>
        <input type="text" placeholder="Auto from domain"
          class="store-input w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder-slate-500 focus:border-emerald-500 focus:outline-none"
          value="${escapeHtml(urlData.store_name || '')}" />
      </div>
      <div class="sm:col-span-3 flex items-end gap-2">
        <div class="flex-1">
          <label class="mb-1 block text-[11px] font-medium text-slate-400">CSS Selector</label>
          <input type="text" placeholder="Optional"
            class="selector-input w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white placeholder-slate-500 focus:border-emerald-500 focus:outline-none"
            value="${escapeHtml(urlData.custom_css_selector || '')}" />
        </div>
        <button type="button" class="btn-remove-url mb-0.5 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-2 text-xs text-slate-400 hover:border-rose-500/40 hover:text-rose-300" title="Remove URL">
          &times;
        </button>
      </div>
    </div>
  `;
  row.querySelector('.btn-remove-url').addEventListener('click', () => {
    const container = document.getElementById('url-rows-container');
    if (container.querySelectorAll('.url-row').length > 1) {
      row.remove();
    } else {
      showToast('At least one store URL is required.', 'warning');
    }
  });
  return row;
}

function openProductModal(product = null) {
  const modal = document.getElementById('product-modal');
  const title = document.getElementById('product-modal-title');
  const errBox = document.getElementById('form-error');
  errBox.classList.add('hidden');
  errBox.textContent = '';

  const container = document.getElementById('url-rows-container');
  container.innerHTML = '';

  if (product) {
    title.textContent = 'Edit Product';
    document.getElementById('form-product-id').value = product.id;
    document.getElementById('form-name').value = product.name || '';
    document.getElementById('form-target-price').value =
      product.target_price !== null && product.target_price !== undefined ? product.target_price : '';
    document.getElementById('form-drop-pct').value = product.drop_threshold_pct ?? 15.0;
    document.getElementById('form-interval').value = product.check_interval_min ?? 30;
    (product.urls || []).forEach((u) => container.appendChild(createUrlRow(u)));
    if (!product.urls || !product.urls.length) container.appendChild(createUrlRow());
  } else {
    title.textContent = 'Add Product';
    document.getElementById('form-product-id').value = '';
    document.getElementById('form-name').value = '';
    document.getElementById('form-target-price').value = '';
    document.getElementById('form-drop-pct').value = '15.0';
    document.getElementById('form-interval').value = '30';
    container.appendChild(createUrlRow());
  }

  modal.classList.remove('hidden');
  modal.classList.add('flex');
}

function closeProductModal() {
  const modal = document.getElementById('product-modal');
  modal.classList.add('hidden');
  modal.classList.remove('flex');
}

async function handleSaveProduct(event) {
  event.preventDefault();
  const errBox = document.getElementById('form-error');
  const saveBtn = document.getElementById('btn-save-product');
  errBox.classList.add('hidden');

  const productId = document.getElementById('form-product-id').value.trim();
  const name = document.getElementById('form-name').value.trim();
  const targetRaw = document.getElementById('form-target-price').value.trim();
  const dropPct = Number(document.getElementById('form-drop-pct').value);
  const intervalMin = Number(document.getElementById('form-interval').value);

  const urlRows = Array.from(document.querySelectorAll('#url-rows-container .url-row'));
  const urls = urlRows.map((row) => {
    const idVal = row.querySelector('.url-id').value.trim();
    const urlVal = row.querySelector('.url-input').value.trim();
    const storeVal = row.querySelector('.store-input').value.trim();
    const selectorVal = row.querySelector('.selector-input').value.trim();
    const item = { url: urlVal };
    if (idVal) item.id = Number(idVal);
    if (storeVal) item.store_name = storeVal;
    if (selectorVal) item.custom_css_selector = selectorVal;
    return item;
  });

  const payload = {
    name,
    target_price: targetRaw === '' ? null : Number(targetRaw),
    drop_threshold_pct: dropPct,
    check_interval_min: intervalMin,
    urls,
  };

  if (productId) {
    const existing = productsCache.find((p) => p.id === Number(productId));
    if (existing) payload.active = existing.active;
  }

  saveBtn.disabled = true;
  try {
    if (productId) {
      await apiFetch(`/api/products/${productId}`, {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      closeProductModal();
      showToast('Product updated.', 'success');
      await refreshAll();
    } else {
      const created = await apiFetch('/api/products', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      closeProductModal();
      showToast('Product added. Running initial price check...', 'success');
      await refreshAll();
      // Trigger initial check in background without blocking the UI.
      runCheckNow(created.id, true);
    }
  } catch (err) {
    errBox.textContent = err.message;
    errBox.classList.remove('hidden');
  } finally {
    saveBtn.disabled = false;
  }
}

/* ---------------- Actions ---------------- */

async function runCheckNow(productId, silentStart = false) {
  if (checkingProductIds.has(productId)) return;
  checkingProductIds.add(productId);
  renderProductsTable();
  try {
    const res = await apiFetch(`/api/products/${productId}/check`, { method: 'POST' });
    const alertsCount = (res.alerts_triggered || []).length;
    const failedCount = (res.results || []).filter((r) => r.status !== 'ok').length;
    if (alertsCount > 0) {
      showToast(`Check complete: ${alertsCount} price alert(s) triggered!`, 'success');
    } else if (failedCount > 0) {
      showToast(`Check complete with ${failedCount} blocked/error URL(s).`, 'warning');
    } else if (!silentStart) {
      showToast('Check complete. Prices updated.', 'success');
    }
    await refreshAll();
  } catch (err) {
    showToast(`Check failed: ${err.message}`, 'error');
  } finally {
    checkingProductIds.delete(productId);
    renderProductsTable();
  }
}

async function handleToggle(productId) {
  try {
    const updated = await apiFetch(`/api/products/${productId}/toggle`, { method: 'PATCH' });
    showToast(updated.active ? 'Monitoring resumed.' : 'Monitoring paused.', 'info');
    await refreshAll();
  } catch (err) {
    showToast(`Toggle failed: ${err.message}`, 'error');
  }
}

async function handleDelete(productId) {
  const product = productsCache.find((p) => p.id === productId);
  const name = product ? product.name : 'this product';
  if (!window.confirm(`Delete "${name}" and all its price history?`)) return;
  try {
    await apiFetch(`/api/products/${productId}`, { method: 'DELETE' });
    showToast('Product deleted.', 'info');
    await refreshAll();
  } catch (err) {
    showToast(`Delete failed: ${err.message}`, 'error');
  }
}

async function handleTestNotification() {
  const btn = document.getElementById('btn-test-notification');
  btn.disabled = true;
  try {
    const res = await apiFetch('/api/test-notification', { method: 'POST' });
    showToast(res.message || 'Test notification sent.', res.ok ? 'success' : 'error');
  } catch (err) {
    showToast(err.message, 'warning');
  } finally {
    btn.disabled = false;
  }
}

async function handleLoadDemo() {
  const btn = document.getElementById('btn-empty-demo');
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span><span>Loading demo...</span>';
  }
  try {
    const res = await apiFetch('/api/demo-seed', { method: 'POST' });
    productsCache = res.products || [];
    renderKpis(res.counts);
    renderProductsTable();
    showToast('Loaded 2 demo products. Click a product name to view its chart or hit "Check Now".', 'success');
  } catch (err) {
    showToast(`Failed to load demo products: ${err.message}`, 'error');
    if (btn) {
      btn.disabled = false;
      btn.textContent = 'Load Demo Products (1-Click)';
    }
  }
}

/* ---------------- Settings Modal ---------------- */

let settingsState = { has_telegram_token: false, has_smtp_password: false };

async function openSettingsModal() {
  const modal = document.getElementById('settings-modal');
  const errBox = document.getElementById('settings-error');
  errBox.classList.add('hidden');
  errBox.textContent = '';

  try {
    const data = await apiFetch('/api/settings');
    settingsState = {
      has_telegram_token: Boolean(data.has_telegram_token),
      has_smtp_password: Boolean(data.has_smtp_password),
    };

    const tgTokenInput = document.getElementById('set-tg-token');
    const clearTgWrap = document.getElementById('wrap-clear-tg-token');
    const clearTgCheck = document.getElementById('clear-tg-token');
    tgTokenInput.value = '';
    clearTgCheck.checked = false;
    if (settingsState.has_telegram_token) {
      tgTokenInput.placeholder = 'Saved (leave blank to keep)';
      clearTgWrap.classList.remove('hidden');
      clearTgWrap.classList.add('flex');
    } else {
      tgTokenInput.placeholder = '123456:ABC-DEF...';
      clearTgWrap.classList.add('hidden');
      clearTgWrap.classList.remove('flex');
    }

    document.getElementById('set-tg-chat-id').value = data.telegram_chat_id || '';
    document.getElementById('settings-tg-status').textContent = data.channels?.telegram ? 'Configured' : 'Optional';
    document.getElementById('settings-tg-status').className = data.channels?.telegram
      ? 'text-[11px] font-medium text-emerald-400'
      : 'text-[11px] text-slate-400';

    const smtpPassInput = document.getElementById('set-smtp-password');
    const clearPassWrap = document.getElementById('wrap-clear-smtp-password');
    const clearPassCheck = document.getElementById('clear-smtp-password');
    smtpPassInput.value = '';
    clearPassCheck.checked = false;
    if (settingsState.has_smtp_password) {
      smtpPassInput.placeholder = 'Saved (leave blank to keep)';
      clearPassWrap.classList.remove('hidden');
      clearPassWrap.classList.add('flex');
    } else {
      smtpPassInput.placeholder = 'App password';
      clearPassWrap.classList.add('hidden');
      clearPassWrap.classList.remove('flex');
    }

    document.getElementById('set-smtp-host').value = data.smtp_host || '';
    document.getElementById('set-smtp-port').value = data.smtp_port || '587';
    document.getElementById('set-smtp-user').value = data.smtp_user || '';
    document.getElementById('set-alert-email-to').value = data.alert_email_to || '';
    document.getElementById('settings-email-status').textContent = data.channels?.email ? 'Configured' : 'Optional';
    document.getElementById('settings-email-status').className = data.channels?.email
      ? 'text-[11px] font-medium text-emerald-400'
      : 'text-[11px] text-slate-400';

    modal.classList.remove('hidden');
    modal.classList.add('flex');
  } catch (err) {
    showToast(`Failed to load settings: ${err.message}`, 'error');
  }
}

function closeSettingsModal() {
  const modal = document.getElementById('settings-modal');
  modal.classList.add('hidden');
  modal.classList.remove('flex');
}

async function saveSettings(sendTestAfter = false) {
  const errBox = document.getElementById('settings-error');
  const saveBtn = document.getElementById('btn-save-settings');
  const testBtn = document.getElementById('btn-save-test-settings');
  errBox.classList.add('hidden');

  const tgTokenVal = document.getElementById('set-tg-token').value.trim();
  const clearTg = document.getElementById('clear-tg-token').checked;
  const smtpPassVal = document.getElementById('set-smtp-password').value.trim();
  const clearSmtpPass = document.getElementById('clear-smtp-password').checked;

  const payload = {
    telegram_bot_token: clearTg ? '' : (tgTokenVal !== '' ? tgTokenVal : null),
    telegram_chat_id: document.getElementById('set-tg-chat-id').value.trim(),
    smtp_host: document.getElementById('set-smtp-host').value.trim(),
    smtp_port: document.getElementById('set-smtp-port').value.trim() || '587',
    smtp_user: document.getElementById('set-smtp-user').value.trim(),
    smtp_password: clearSmtpPass ? '' : (smtpPassVal !== '' ? smtpPassVal : null),
    alert_email_to: document.getElementById('set-alert-email-to').value.trim(),
  };

  saveBtn.disabled = true;
  testBtn.disabled = true;
  try {
    const updated = await apiFetch('/api/settings', {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
    renderChannelBadges(updated.channels || {});
    closeSettingsModal();

    if (sendTestAfter) {
      const testRes = await apiFetch('/api/test-notification', { method: 'POST' });
      showToast(testRes.message || 'Settings saved and test sent.', testRes.ok ? 'success' : 'error');
    } else {
      showToast('Notification settings saved.', 'success');
    }
  } catch (err) {
    if (err.status === 400 && sendTestAfter) {
      showToast('Settings saved, but no complete channel is configured yet.', 'warning');
      closeSettingsModal();
    } else {
      errBox.textContent = err.message;
      errBox.classList.remove('hidden');
    }
  } finally {
    saveBtn.disabled = false;
    testBtn.disabled = false;
  }
}

/* ---------------- History Modal ---------------- */

function closeHistoryModal() {
  const modal = document.getElementById('history-modal');
  modal.classList.add('hidden');
  modal.classList.remove('flex');
  if (historyChartInstance) {
    historyChartInstance.destroy();
    historyChartInstance = null;
  }
}

async function openHistoryModal(productId) {
  const modal = document.getElementById('history-modal');
  const title = document.getElementById('history-modal-title');
  const subtitle = document.getElementById('history-modal-subtitle');
  const emptyMsg = document.getElementById('history-chart-empty');
  const urlStrip = document.getElementById('history-urls-strip');
  const alertsBody = document.getElementById('history-alerts-tbody');

  modal.classList.remove('hidden');
  modal.classList.add('flex');
  title.textContent = 'Loading history...';
  subtitle.textContent = '';
  urlStrip.innerHTML = '';
  alertsBody.innerHTML = '';
  emptyMsg.classList.add('hidden');

  if (historyChartInstance) {
    historyChartInstance.destroy();
    historyChartInstance = null;
  }

  try {
    const data = await apiFetch(`/api/products/${productId}/history`);
    const product = data.product;
    const series = data.series || [];
    const alerts = data.alerts || [];

    title.textContent = product.name;
    const targetTxt = product.target_price !== null && product.target_price !== undefined
      ? `Target: ${formatPrice(product.target_price, 'EUR')}`
      : 'No target price';
    subtitle.textContent = `${targetTxt} | Drop threshold: ${product.drop_threshold_pct}% | Every ${product.check_interval_min} min`;

    // Render URL status strip
    urlStrip.innerHTML = series
      .map((s) => `
        <div class="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
          <div class="flex items-center justify-between gap-2">
            <a href="${escapeHtml(s.url)}" target="_blank" rel="noopener noreferrer"
              class="truncate text-sm font-medium text-sky-400 hover:underline">
              ${escapeHtml(s.store_name)}
            </a>
            ${statusBadgeHtml(s.last_status, s.last_error)}
          </div>
          <div class="mt-1.5 flex items-center justify-between text-xs">
            <span class="font-semibold text-white">${escapeHtml(formatPrice(s.last_price, s.last_currency))}</span>
            <span class="${s.in_stock ? 'text-emerald-400' : 'text-slate-400'}">
              ${s.last_status === 'ok' ? (s.in_stock ? 'In Stock' : 'Out of Stock') : 'Unchecked'}
            </span>
          </div>
          ${s.last_error ? `<p class="mt-1.5 truncate text-[11px] text-amber-300/90" title="${escapeHtml(s.last_error)}">${escapeHtml(s.last_error)}</p>` : ''}
        </div>
      `)
      .join('');

    // Render Chart.js dataset using linear numeric timestamp axis (no adapter CDN needed).
    const datasets = [];
    let minTs = Infinity;
    let maxTs = -Infinity;

    series.forEach((s, idx) => {
      const color = CHART_COLORS[idx % CHART_COLORS.length];
      const points = (s.points || []).map((pt) => {
        const ts = new Date(pt.checked_at).getTime();
        if (ts < minTs) minTs = ts;
        if (ts > maxTs) maxTs = ts;
        return { x: ts, y: pt.price };
      });
      if (points.length) {
        datasets.push({
          label: s.store_name,
          data: points,
          borderColor: color,
          backgroundColor: color,
          borderWidth: 2,
          pointRadius: 3,
          pointHoverRadius: 5,
          tension: 0.2,
          fill: false,
        });
      }
    });

    const hasPoints = datasets.length > 0;
    if (!hasPoints) {
      emptyMsg.classList.remove('hidden');
      emptyMsg.classList.add('flex');
    } else {
      if (product.target_price !== null && product.target_price !== undefined) {
        const lineStart = minTs === maxTs ? minTs - 3600 * 1000 : minTs;
        const lineEnd = minTs === maxTs ? maxTs + 3600 * 1000 : maxTs;
        datasets.push({
          label: 'Target Price',
          data: [
            { x: lineStart, y: Number(product.target_price) },
            { x: lineEnd, y: Number(product.target_price) },
          ],
          borderColor: '#f43f5e',
          borderDash: [6, 6],
          borderWidth: 1.5,
          pointRadius: 0,
          fill: false,
        });
      }

      const ctx = document.getElementById('history-chart').getContext('2d');
      historyChartInstance = new Chart(ctx, {
        type: 'line',
        data: { datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: 'nearest', intersect: false },
          plugins: {
            legend: {
              labels: { color: '#cbd5e1', boxWidth: 12 },
            },
            tooltip: {
              callbacks: {
                title(items) {
                  if (!items.length) return '';
                  return new Date(items[0].parsed.x).toLocaleString();
                },
                label(item) {
                  return `${item.dataset.label}: ${formatPrice(item.parsed.y, 'EUR')}`;
                },
              },
            },
          },
          scales: {
            x: {
              type: 'linear',
              grid: { color: 'rgba(148, 163, 184, 0.1)' },
              ticks: {
                color: '#94a3b8',
                maxTicksLimit: 6,
                callback(value) {
                  const d = new Date(Number(value));
                  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
                },
              },
            },
            y: {
              grid: { color: 'rgba(148, 163, 184, 0.1)' },
              ticks: {
                color: '#94a3b8',
                callback(value) {
                  return `€${Number(value).toFixed(0)}`;
                },
              },
            },
          },
        },
      });
    }

    // Render recent alerts table
    if (!alerts.length) {
      alertsBody.innerHTML = '<tr><td colspan="5" class="px-4 py-6 text-center text-slate-500">No alerts sent for this product yet.</td></tr>';
    } else {
      alertsBody.innerHTML = alerts
        .map((a) => {
          const triggerBadge = a.trigger_type === 'target_price'
            ? '<span class="rounded bg-emerald-500/15 px-2 py-0.5 text-emerald-300">target_price</span>'
            : '<span class="rounded bg-sky-500/15 px-2 py-0.5 text-sky-300">pct_drop</span>';
          return `
            <tr>
              <td class="px-4 py-2.5 text-slate-300">${escapeHtml(formatDateTime(a.sent_at))}</td>
              <td class="px-4 py-2.5 text-slate-200">${escapeHtml(a.store_name)}</td>
              <td class="px-4 py-2.5">${triggerBadge}</td>
              <td class="px-4 py-2.5 font-semibold text-white">${escapeHtml(formatPrice(a.price, a.currency))}</td>
              <td class="px-4 py-2.5 text-slate-400">${escapeHtml(formatPrice(a.reference_price, a.currency))}</td>
            </tr>
          `;
        })
        .join('');
    }
  } catch (err) {
    title.textContent = 'Error loading history';
    showToast(`Failed to load history: ${err.message}`, 'error');
  }
}

/* ---------------- Wiring ---------------- */

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('btn-add-product').addEventListener('click', () => openProductModal(null));
  document.getElementById('btn-close-product-modal').addEventListener('click', closeProductModal);
  document.getElementById('btn-cancel-product-modal').addEventListener('click', closeProductModal);
  document.getElementById('btn-add-url-row').addEventListener('click', () => {
    document.getElementById('url-rows-container').appendChild(createUrlRow());
  });
  document.getElementById('product-form').addEventListener('submit', handleSaveProduct);
  document.getElementById('btn-close-history-modal').addEventListener('click', closeHistoryModal);
  document.getElementById('btn-test-notification').addEventListener('click', handleTestNotification);
  document.getElementById('btn-settings').addEventListener('click', openSettingsModal);
  document.getElementById('channel-badges').addEventListener('click', openSettingsModal);
  document.getElementById('btn-close-settings-modal').addEventListener('click', closeSettingsModal);
  document.getElementById('btn-cancel-settings-modal').addEventListener('click', closeSettingsModal);
  document.getElementById('settings-form').addEventListener('submit', (e) => {
    e.preventDefault();
    saveSettings(false);
  });
  document.getElementById('btn-save-test-settings').addEventListener('click', () => saveSettings(true));

  // Close modals when clicking backdrop
  document.getElementById('product-modal').addEventListener('click', (e) => {
    if (e.target.id === 'product-modal') closeProductModal();
  });
  document.getElementById('history-modal').addEventListener('click', (e) => {
    if (e.target.id === 'history-modal') closeHistoryModal();
  });
  document.getElementById('settings-modal').addEventListener('click', (e) => {
    if (e.target.id === 'settings-modal') closeSettingsModal();
  });

  // Table action delegation
  document.getElementById('products-tbody').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-action]');
    if (!btn) return;
    const action = btn.dataset.action;
    const id = Number(btn.dataset.id);
    if (action === 'check') runCheckNow(id);
    else if (action === 'toggle') handleToggle(id);
    else if (action === 'edit') {
      const product = productsCache.find((p) => p.id === id);
      if (product) openProductModal(product);
    } else if (action === 'history') openHistoryModal(id);
    else if (action === 'delete') handleDelete(id);
  });

  refreshAll();
  setInterval(refreshAll, 30000);
});
