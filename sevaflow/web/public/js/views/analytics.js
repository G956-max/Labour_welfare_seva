// Analytics:
// - Admin sees ALL Managers & Employees forms count AND revenue/income (daily, monthly, yearly, total).
// - Manager sees OWN team FORM COUNTS ONLY (ZERO revenue/amounts).
import { $, $$, html, raw, esc, fmtDate, money, todayISO, localDateOf, initials, toCSV, applyInlineMetrics, MONTH_SHORT } from '../util.js';
import { store } from '../store.js';
import { icon, toast, emptyState } from '../ui.js';
import { go } from '../nav.js';

const ROLE_LABEL = { admin: 'Admin', manager: 'Manager', employee: 'Employee' };
const state = {
  date: todayISO(),
  month: todayISO().slice(0, 7),
  year: todayISO().slice(0, 4),
  selected: null,
  roleFilter: 'all',
  cmpMode: 'day',
};

export function appStaff(a) {
  return String(a?.handledBy || a?.history?.[0]?.by || 'Unassigned').trim() || 'Unassigned';
}
export function appIncome(a) {
  if (a?.paid !== '' && a?.paid != null) return Number(a.paid) || 0;
  return Number(a?.fee) || 0;
}
export function appDate(a) {
  return localDateOf(a?.createdAt);
}
export function selectEmployeeForAnalytics(name) {
  state.selected = name || null;
}

function renderCountChartSVG({ items, activeIndex = -1, idPrefix = 'ch-cnt', barColor = 'var(--accent)', height = 220, valueFmt = null }) {
  const W = 720, H = height;
  const padL = 42, padR = 16, padT = 22, padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const n = items.length;
  const slotW = plotW / Math.max(1, n);
  const barW = Math.max(5, Math.min(34, slotW * 0.62));
  const maxVal = Math.max(1, Math.ceil(Math.max(0, ...items.map((x) => x.forms)) * 1.15));
  const yOf = (v) => padT + plotH - (v / maxVal) * plotH;

  const grid = [0, 0.5, 1].map((t) => {
    const y = (padT + plotH - t * plotH).toFixed(1);
    return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" class="ch-grid"/>` +
      `<text x="${padL - 8}" y="${Number(y) + 4}" text-anchor="end" class="ch-ax">${Math.round(maxVal * t)}</text>`;
  }).join('');

  const bars = items.map((it, i) => {
    const cx = padL + i * slotW + slotW / 2;
    const x = cx - barW / 2;
    const yTop = yOf(it.forms);
    const h = Math.max(it.forms > 0 ? 3 : 0, padT + plotH - yTop);
    const active = i === activeIndex;
    const showVal = n <= 12 && it.forms > 0;
    const tip = valueFmt ? `${it.tipTitle} | ${valueFmt(it.forms)}` : `${it.tipTitle} | Forms: ${it.forms}`;
    return `<g class="ch-slot ${active ? 'is-active' : ''}" data-idx="${i}" data-tip="${esc(tip)}">
      <rect x="${(padL + i * slotW).toFixed(1)}" y="${padT}" width="${slotW.toFixed(1)}" height="${plotH}" fill="transparent"/>
      <rect x="${x.toFixed(1)}" y="${yTop.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="3" class="ch-bar" data-fill="${active ? 'var(--teal)' : barColor}"/>
      ${showVal ? `<text x="${cx.toFixed(1)}" y="${(yTop - 5).toFixed(1)}" text-anchor="middle" class="ch-val">${valueFmt ? esc(valueFmt(it.forms)) : it.forms}</text>` : ''}
      ${it.showTick ? `<text x="${cx.toFixed(1)}" y="${H - 12}" text-anchor="middle" class="ch-ax">${esc(it.label)}</text>` : ''}
    </g>`;
  }).join('');

  return raw(`<svg class="an-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="${esc(idPrefix)}">
    ${grid}${bars}
    <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" class="ch-base"/>
  </svg>`);
}

function bindChartTooltips(chartWrap, onClick) {
  const tip = chartWrap.querySelector('.ch-tip');
  $$('.ch-slot', chartWrap).forEach((slot) => {
    slot.addEventListener('mouseenter', () => { if (tip) { tip.textContent = slot.dataset.tip || ''; tip.hidden = false; } });
    slot.addEventListener('mousemove', (e) => {
      if (!tip) return;
      const rect = chartWrap.getBoundingClientRect();
      let left = e.clientX - rect.left + 12;
      if (left + 180 > rect.width) left = Math.max(8, e.clientX - rect.left - 180);
      tip.style.left = left + 'px';
      tip.style.top = Math.max(6, e.clientY - rect.top - 36) + 'px';
    });
    slot.addEventListener('mouseleave', () => { if (tip) tip.hidden = true; });
    if (onClick) slot.addEventListener('click', () => onClick(Number(slot.dataset.idx)));
  });
}

export async function render(el, param) {
  if (param && typeof param === 'object') {
    if ('employee' in param) state.selected = param.employee || null;
    if (param.date) { state.date = param.date; state.month = param.date.slice(0, 7); state.year = param.date.slice(0, 4); }
  } else if (typeof param === 'string' && param) {
    state.selected = param;
  }
  await loadAndDraw(el);
}

async function loadAndDraw(el) {
  const { date, month, year, selected, roleFilter, cmpMode } = state;
  el.innerHTML = String(html`<div class="page-head"><div><h1>Analytics <span class="ta">எண்ணிக்கை ஆய்வு</span></h1><p class="muted">ஏற்றுகிறது…</p></div></div>`);
  let data;
  try {
    data = await window.desk.getCounts({ date, month, year, employee: selected || '' });
  } catch (err) {
    el.innerHTML = String(html`<div class="page-head"><div><h1>Analytics <span class="ta">எண்ணிக்கை ஆய்வு</span></h1></div></div>
      <div class="card">${emptyState('ஏற்ற முடியவில்லை', err.message)}</div>`);
    return;
  }

  const allRows = data.rows || [];
  const totals = data.totals || { customers: 0, dayForms: 0, monthForms: 0, yearForms: 0, totalForms: 0 };
  const visibleRows = allRows.filter((r) => roleFilter === 'all' || r.role === roleFilter);
  const selRow = selected ? allRows.find((r) => r.name.toLowerCase() === selected.toLowerCase()) || null : null;
  if (selected && !selRow) state.selected = null;
  const activeName = selRow ? selRow.name : null;

  const dailyItems = (data.daily || []).map((cnt, i) => ({
    label: String(i + 1),
    showTick: i === 0 || (i + 1) % 5 === 0 || i === (data.daily.length - 1),
    tipTitle: fmtDate(`${month}-${String(i + 1).padStart(2, '0')}`),
    forms: cnt,
  }));
  const activeDayIdx = date.slice(0, 7) === month ? Number(date.slice(8, 10)) - 1 : -1;

  const monthlyItems = (data.monthly || []).map((cnt, i) => ({
    label: MONTH_SHORT[i],
    showTick: true,
    tipTitle: `${MONTH_SHORT[i]} ${year}`,
    forms: cnt,
  }));
  const activeMonthIdx = month.slice(0, 4) === year ? Number(month.slice(5, 7)) - 1 : -1;

  const kpiCust = selRow ? selRow.customers : totals.customers;
  const kpiDay = selRow ? selRow.dayForms : totals.dayForms;
  const kpiMonth = selRow ? selRow.monthForms : totals.monthForms;
  const kpiYear = selRow ? selRow.yearForms : totals.yearForms;
  const showRev = !!data.includeRevenue;
  const kpiDayInc = showRev ? (selRow ? (selRow.dayIncome || 0) : (totals.dayIncome || 0)) : 0;
  const kpiMonthInc = showRev ? (selRow ? (selRow.monthIncome || 0) : (totals.monthIncome || 0)) : 0;
  const kpiYearInc = showRev ? (selRow ? (selRow.yearIncome || 0) : (totals.yearIncome || 0)) : 0;
  const kpiTotInc = showRev ? (selRow ? (selRow.totalIncome || 0) : (totals.totalIncome || 0)) : 0;
  const dailyIncItems = showRev ? (data.dailyIncome || []).map((amt, i) => ({
    label: String(i + 1),
    showTick: i === 0 || (i + 1) % 5 === 0 || i === ((data.dailyIncome || []).length - 1),
    tipTitle: fmtDate(`${month}-${String(i + 1).padStart(2, '0')}`),
    forms: amt,
  })) : [];
  const monthlyIncItems = showRev ? (data.monthlyIncome || []).map((amt, i) => ({
    label: MONTH_SHORT[i],
    showTick: true,
    tipTitle: `${MONTH_SHORT[i]} ${year}`,
    forms: amt,
  })) : [];
  const sharePct = selRow && totals.monthForms > 0 ? Math.round((selRow.monthForms / totals.monthForms) * 100) : 0;

  const cmpKey = cmpMode === 'day' ? 'dayForms' : 'monthForms';
  const cmpSorted = [...allRows].sort((a, b) => b[cmpKey] - a[cmpKey] || a.name.localeCompare(b.name));
  const cmpMax = Math.max(1, ...cmpSorted.map((r) => r[cmpKey]));
  const years = data.years || [year];
  const scopeLabel = showRev
    ? 'அனைத்து Managers & Employees (Admin Revenue + Count View)'
    : 'உங்கள் Team பணியாளர்கள் (Manager Count Only)';

  el.innerHTML = String(html`
    <div class="page-head wrap">
      <div>
        <h1>Analytics <span class="ta">${showRev ? 'வருமானம் & எண்ணிக்கை ஆய்வு (Admin)' : 'எண்ணிக்கை ஆய்வு (Count Only)'}</span></h1>
        <p class="muted">${scopeLabel}${showRev ? ' · Customer personal details மறைக்கப்பட்டுள்ளது.' : ' · Customer details & amount இங்கே காட்டப்படாது.'}</p>
      </div>
      <div class="row gap wrap">
        <label class="an-ctl"><span>தேதி</span><input type="date" id="an-date" value="${date}"></label>
        <label class="an-ctl"><span>மாதம்</span><input type="month" id="an-month" value="${month}"></label>
        <label class="an-ctl"><span>ஆண்டு</span><select id="an-year">${years.map((y) => html`<option value="${y}" ${raw(y === year ? 'selected' : '')}>${y}</option>`)}</select></label>
        <button class="btn" id="an-lb">${icon('trophy')} Leaderboard</button>
        <button class="btn" id="an-csv">${icon('download')} CSV</button>
      </div>
    </div>

    <div class="an-scope-bar">
      <div class="an-chips">
        <button class="an-chip ${!activeName ? 'on' : ''}" data-emp="">📊 All (${totals.dayForms}${showRev ? ` · ${money(totals.dayIncome || 0)}` : ''})</button>
        ${allRows.map((r) => html`<button class="an-chip ${activeName && r.name.toLowerCase() === activeName.toLowerCase() ? 'on' : ''}" data-emp="${r.name}">${r.name} <small>${r.dayForms} இன்று${showRev ? ` · ${money(r.dayIncome || 0)}` : ''}</small></button>`)}
      </div>
    </div>

    ${selRow ? html`
      <div class="an-banner">
        <div class="row gap">
          <span class="av lg">${initials(selRow.name)}</span>
          <div>
            <h2>${selRow.name} <span class="role-chip role-${selRow.role}">${ROLE_LABEL[selRow.role] || selRow.role}</span></h2>
            <p class="muted">${showRev ? 'Individual Revenue & Count Chart' : 'Individual Count Chart'} · ${month} மாத மொத்த Forms-ல் <b>${sharePct}%</b> பங்கு${selRow.username ? ` · @${selRow.username}` : ''}</p>
          </div>
        </div>
        <button class="btn" id="an-back-all">← Total Chart (அனைத்தும்)</button>
      </div>` : ''}

    <div class="kpis">
      <div class="kpi"><span>Customers (Count)</span><b>${kpiCust}</b><small class="muted">${activeName || (showRev ? 'All Staff' : 'Team')}</small></div>
      <div class="kpi"><span>${fmtDate(date)} Forms</span><b>${kpiDay}</b>${showRev ? html`<small class="good-t">${money(kpiDayInc)}</small>` : ''}</div>
      <div class="kpi"><span>${month} Forms</span><b>${kpiMonth}</b>${showRev ? html`<small class="good-t">${money(kpiMonthInc)}</small>` : ''}</div>
      <div class="kpi accent"><span>${year} Forms</span><b>${kpiYear}</b>${showRev ? html`<small class="good-t">${money(kpiYearInc)}</small>` : ''}</div>
    </div>

    ${showRev ? html`
      <div class="kpis mt">
        <div class="kpi good"><span>இன்றைய Revenue (${fmtDate(date)})</span><b>${money(kpiDayInc)}</b></div>
        <div class="kpi good"><span>மாத Revenue (${month})</span><b>${money(kpiMonthInc)}</b></div>
        <div class="kpi good"><span>ஆண்டு Revenue (${year})</span><b>${money(kpiYearInc)}</b></div>
        <div class="kpi accent"><span>மொத்த Revenue (All Time)</span><b>${money(kpiTotInc)}</b></div>
      </div>` : ''}

    <div class="an-charts" id="an-charts">
      <section class="card an-chart-card">
        <h3>${icon('chart')} ${activeName ? `${activeName} — Daily Forms Count (${month})` : `Daily Forms Count (${month})`}</h3>
        <div class="ch-wrap" id="ch-daily">
          <div class="ch-tip" hidden></div>
          ${renderCountChartSVG({ items: dailyItems, activeIndex: activeDayIdx, idPrefix: 'daily-count', barColor: activeName ? 'var(--blue)' : 'var(--accent)' })}
        </div>
      </section>

      <section class="card an-chart-card">
        <h3>${icon('chart')} ${activeName ? `${activeName} — Monthly Forms Count (${year})` : `Monthly Forms Count (${year})`}</h3>
        <div class="ch-wrap" id="ch-monthly">
          <div class="ch-tip" hidden></div>
          ${renderCountChartSVG({ items: monthlyItems, activeIndex: activeMonthIdx, idPrefix: 'monthly-count', barColor: activeName ? 'var(--violet)' : 'var(--teal)' })}
        </div>
      </section>
    </div>

    ${showRev ? html`
      <div class="an-charts mt" id="an-rev-charts">
        <section class="card an-chart-card">
          <h3>${icon('wallet')} ${activeName ? `${activeName} — Daily Income ₹ (${month})` : `Daily Income ₹ (${month})`}</h3>
          <div class="ch-wrap" id="ch-daily-inc">
            <div class="ch-tip" hidden></div>
            ${renderCountChartSVG({ items: dailyIncItems, activeIndex: activeDayIdx, idPrefix: 'daily-income', barColor: 'var(--teal)', valueFmt: money })}
          </div>
        </section>

        <section class="card an-chart-card">
          <h3>${icon('wallet')} ${activeName ? `${activeName} — Monthly Income ₹ (${year})` : `Monthly Income ₹ (${year})`}</h3>
          <div class="ch-wrap" id="ch-monthly-inc">
            <div class="ch-tip" hidden></div>
            ${renderCountChartSVG({ items: monthlyIncItems, activeIndex: activeMonthIdx, idPrefix: 'monthly-income', barColor: 'var(--good)', valueFmt: money })}
          </div>
        </section>
      </div>` : ''}

    <section class="card mt">
      <div class="row between wrap gap mb">
        <h3>${icon('users')} ${showRev ? 'பணியாளர் வாரியாக — Forms & Revenue (₹)' : 'பணியாளர் வாரியாக — Counts Only'}</h3>
        <div class="seg" id="an-role">
          ${[['all', 'All'], ['employee', 'Employees'], ['manager', 'Managers'], ['admin', 'Admin']].map(([v, t]) => html`<button data-v="${v}" class="${roleFilter === v ? 'on' : ''}">${t}</button>`)}
        </div>
      </div>
      ${visibleRows.length ? html`<div class="tbl-scroll"><table class="grid clickable an-tbl">
        <thead><tr>
          <th>பணியாளர் / Employee</th>
          <th class="num">Customers</th>
          <th class="num">${fmtDate(date)}<br><small>Forms</small></th>
          ${showRev ? html`<th class="num">${fmtDate(date)}<br><small>Income ₹</small></th>` : ''}
          <th class="num">${month}<br><small>Forms</small></th>
          ${showRev ? html`<th class="num">${month}<br><small>Income ₹</small></th>` : ''}
          <th class="num">${year}<br><small>Forms</small></th>
          ${showRev ? html`<th class="num">Total<br><small>Income ₹</small></th>` : ''}
          <th class="num">Total<br><small>Forms</small></th>
          <th>Month Share</th>
          <th></th>
        </tr></thead>
        <tbody>
          ${visibleRows.map((r) => {
            const isOn = activeName && r.name.toLowerCase() === activeName.toLowerCase();
            const pct = totals.monthForms > 0 ? Math.round((r.monthForms / totals.monthForms) * 100) : 0;
            return html`<tr data-emp="${r.name}" class="${isOn ? 'an-row-on' : ''} ${r.active ? '' : 'inactive'}">
              <td><button type="button" class="an-emp-link" data-emp="${r.name}">
                <span class="av">${initials(r.name)}</span>
                <span><b>${r.name}</b><small>${ROLE_LABEL[r.role] || r.role}${r.username ? ` · @${r.username}` : ''}${r.active ? '' : ' · Inactive'}</small></span>
              </button></td>
              <td class="num">${r.customers}</td>
              <td class="num"><b>${r.dayForms}</b></td>
              ${showRev ? html`<td class="num good-t"><b>${money(r.dayIncome || 0)}</b></td>` : ''}
              <td class="num">${r.monthForms}</td>
              ${showRev ? html`<td class="num good-t">${money(r.monthIncome || 0)}</td>` : ''}
              <td class="num">${r.yearForms}</td>
              ${showRev ? html`<td class="num good-t"><b>${money(r.totalIncome || 0)}</b></td>` : ''}
              <td class="num"><b>${r.totalForms}</b></td>
              <td><div class="an-share"><div><i data-w="${pct}"></i></div><span>${pct}%</span></div></td>
              <td class="end"><button type="button" class="btn sm ${isOn ? 'primary' : ''}" data-emp="${r.name}">${isOn ? 'Selected' : 'Chart →'}</button></td>
            </tr>`;
          })}
        </tbody>
        <tfoot><tr class="an-total">
          <td><b>மொத்தம் · Total (${visibleRows.length})</b></td>
          <td class="num"><b>${visibleRows.reduce((s, r) => s + r.customers, 0)}</b></td>
          <td class="num"><b>${visibleRows.reduce((s, r) => s + r.dayForms, 0)}</b></td>
          ${showRev ? html`<td class="num good-t"><b>${money(visibleRows.reduce((s, r) => s + (r.dayIncome || 0), 0))}</b></td>` : ''}
          <td class="num"><b>${visibleRows.reduce((s, r) => s + r.monthForms, 0)}</b></td>
          ${showRev ? html`<td class="num good-t"><b>${money(visibleRows.reduce((s, r) => s + (r.monthIncome || 0), 0))}</b></td>` : ''}
          <td class="num"><b>${visibleRows.reduce((s, r) => s + r.yearForms, 0)}</b></td>
          ${showRev ? html`<td class="num good-t"><b>${money(visibleRows.reduce((s, r) => s + (r.totalIncome || 0), 0))}</b></td>` : ''}
          <td class="num"><b>${visibleRows.reduce((s, r) => s + r.totalForms, 0)}</b></td>
          <td colspan="2"></td>
        </tr></tfoot>
      </table></div>` : emptyState('பணியாளர் பதிவு இல்லை')}
    </section>

    <section class="card mt">
      <div class="row between mb">
        <h3>Employee Comparison — Forms Count <small class="muted">(${cmpMode === 'day' ? fmtDate(date) : month})</small></h3>
        <div class="seg" id="an-cmp"><button data-v="day" class="${cmpMode === 'day' ? 'on' : ''}">Day</button><button data-v="month" class="${cmpMode === 'month' ? 'on' : ''}">Month</button></div>
      </div>
      ${cmpSorted.length ? cmpSorted.map((r) => {
        const isOn = activeName && r.name.toLowerCase() === activeName.toLowerCase();
        return html`<button type="button" class="an-cmp-row ${isOn ? 'on' : ''}" data-emp="${r.name}">
          <span class="an-cmp-name">${r.name}</span>
          <div class="an-cmp-bar"><i data-w="${Math.round((r[cmpKey] / cmpMax) * 100)}"></i></div>
          <b>${r[cmpKey]} forms</b><small>${showRev ? `${money(cmpMode === 'day' ? (r.dayIncome || 0) : (r.monthIncome || 0))} · ` : ''}${r.customers} customers</small>
        </button>`;
      }) : html`<p class="muted">—</p>`}
    </section>
  `);
  applyInlineMetrics(el);

  $('#an-date', el).onchange = (e) => {
    if (!e.target.value) return;
    state.date = e.target.value; state.month = state.date.slice(0, 7); state.year = state.date.slice(0, 4);
    loadAndDraw(el);
  };
  $('#an-month', el).onchange = (e) => {
    if (!e.target.value) return;
    state.month = e.target.value; state.year = state.month.slice(0, 4);
    if (state.date.slice(0, 7) !== state.month) state.date = `${state.month}-01`;
    loadAndDraw(el);
  };
  $('#an-year', el).onchange = (e) => {
    state.year = e.target.value;
    if (state.month.slice(0, 4) !== state.year) state.month = `${state.year}-01`;
    if (state.date.slice(0, 4) !== state.year) state.date = `${state.year}-01-01`;
    loadAndDraw(el);
  };
  $$('#an-role button', el).forEach((b) => { b.onclick = () => { state.roleFilter = b.dataset.v; loadAndDraw(el); }; });
  $$('#an-cmp button', el).forEach((b) => { b.onclick = () => { state.cmpMode = b.dataset.v; loadAndDraw(el); }; });
  const pickEmp = (name) => { state.selected = name || null; loadAndDraw(el); };
  if ($('#an-back-all', el)) $('#an-back-all', el).onclick = () => pickEmp(null);
  $$('[data-emp]', el).forEach((node) => { node.onclick = (e) => { e.stopPropagation(); pickEmp(node.dataset.emp); }; });
  bindChartTooltips($('#ch-daily', el), (idx) => { state.date = `${month}-${String(idx + 1).padStart(2, '0')}`; loadAndDraw(el); });
  bindChartTooltips($('#ch-monthly', el), (idx) => {
    state.month = `${year}-${String(idx + 1).padStart(2, '0')}`;
    if (state.date.slice(0, 7) !== state.month) state.date = `${state.month}-01`;
    loadAndDraw(el);
  });
  if (showRev) {
    const di = $('#ch-daily-inc', el);
    const mi = $('#ch-monthly-inc', el);
    if (di) bindChartTooltips(di, (idx) => { state.date = `${month}-${String(idx + 1).padStart(2, '0')}`; loadAndDraw(el); });
    if (mi) bindChartTooltips(mi, (idx) => {
      state.month = `${year}-${String(idx + 1).padStart(2, '0')}`;
      if (state.date.slice(0, 7) !== state.month) state.date = `${state.month}-01`;
      loadAndDraw(el);
    });
  }
  $('#an-lb', el).onclick = () => go('leaderboard');
  $('#an-csv', el).onclick = async () => {
    const csvRows = showRev
      ? [['Employee', 'Role', 'Customers', `${date} Forms`, `${date} Income`, `${month} Forms`, `${month} Income`, `${year} Forms`, `${year} Income`, 'Total Forms', 'Total Income']]
      : [['Employee', 'Role', 'Customers', `${date} Forms`, `${month} Forms`, `${year} Forms`, 'Total Forms']];
    allRows.forEach((r) => csvRows.push(showRev
      ? [r.name, r.role, r.customers, r.dayForms, r.dayIncome || 0, r.monthForms, r.monthIncome || 0, r.yearForms, r.yearIncome || 0, r.totalForms, r.totalIncome || 0]
      : [r.name, r.role, r.customers, r.dayForms, r.monthForms, r.yearForms, r.totalForms]));
    csvRows.push(showRev
      ? ['TOTAL', '', totals.customers, totals.dayForms, totals.dayIncome || 0, totals.monthForms, totals.monthIncome || 0, totals.yearForms, totals.yearIncome || 0, totals.totalForms, totals.totalIncome || 0]
      : ['TOTAL', '', totals.customers, totals.dayForms, totals.monthForms, totals.yearForms, totals.totalForms]);
    if (await window.desk.saveText(`${showRev ? 'revenue-analytics' : 'counts-analytics'}-${date}.csv`, toCSV(csvRows), 'csv')) toast('CSV சேமிக்கப்பட்டது');
  };
}
// Keep store import referenced cleanly for legacy exports
export const hasOwnApps = () => (store.data.applications || []).length > 0;
