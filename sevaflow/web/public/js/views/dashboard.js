// Dashboard:
// - Employee sees OWN customers, OWN applications, and OWN amounts.
// - Manager sees OWN team FORM COUNTS ONLY (zero revenue/amounts).
// - Admin sees ALL Managers & Employees revenue + form counts (customer personal details remain hidden).
import { $, $$, html, fmtDate, money, todayISO, localDateOf } from '../util.js';
import { store, STATUSES, STATUS_TA, statusCounts, computeReminders, getCustomer, academicYear, ayLabel, queueList, can, role } from '../store.js';
import { icon, pill } from '../ui.js';
import { go } from '../nav.js';
import { openAppForm, openAppDetail } from './applications.js';
import { openCustomerForm } from './customers.js';
import { reminderRow, bindReminderRows } from './reminders.js';

export function render(el) {
  const today = todayISO();
  const r = role();
  const isEmployee = r === 'employee';
  const apps = store.data.applications;
  const todays = apps.filter((a) => localDateOf(a.createdAt) === today);
  const collected = store.data.ledger.filter((l) => l.date === today).reduce((s, l) => s + (l.type === 'income' ? l.amount : -l.amount), 0);
  const counts = statusCounts();
  const rems = computeReminders();
  const dueNow = rems.filter((x) => x.due <= today);
  const q = queueList();
  const showCounts = can('analytics');
  const hour = new Date().getHours();
  const greet = hour < 12 ? 'காலை வணக்கம்' : hour < 17 ? 'மதிய வணக்கம்' : 'மாலை வணக்கம்';

  el.innerHTML = String(html`
    <div class="hello">
      <div><p class="muted">${new Date().toLocaleDateString('ta-IN', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' })} · கல்வியாண்டு ${ayLabel(academicYear())}</p>
      <h1>${greet}, ${store.data.ui.staff} 👋</h1></div>
    </div>
    <div class="quick-grid">
      <button class="quick" id="q-cust"><span class="qi">${icon('users')}</span><b>புதிய Customer</b><kbd>F2</kbd></button>
      <button class="quick" id="q-app"><span class="qi">${icon('file')}</span><b>புதிய Application</b><kbd>F3</kbd></button>
      <button class="quick" id="q-camp"><span class="qi">${icon('queue')}</span><b>Camp Queue <em>${q.length}</em></b><kbd>F4</kbd></button>
      <button class="quick" id="q-search"><span class="qi">${icon('search')}</span><b>Mobile எண்ணால் தேடு</b><kbd>Ctrl K</kbd></button>
    </div>

    ${isEmployee ? html`
      <div class="kpis">
        <div class="kpi"><span>என் இன்றைய விண்ணப்பங்கள்</span><b>${todays.length}</b></div>
        <div class="kpi good"><span>என் இன்றைய வசூல்</span><b>${money(collected)}</b></div>
        <div class="kpi"><span>என் Customers</span><b>${store.data.customers.length}</b></div>
        <div class="kpi accent"><span>இன்று செய்ய வேண்டியவை</span><b>${dueNow.length}</b></div>
      </div>` : html`
      <div class="kpis" id="dash-cnt-kpis">
        <div class="kpi"><span>${r === 'admin' ? 'இன்றைய Forms (மொத்தம்)' : 'இன்றைய Forms (Team)'}</span><b>—</b></div>
        <div class="kpi"><span>இந்த மாத Forms</span><b>—</b></div>
        <div class="kpi"><span>மொத்த Customers (Count)</span><b>—</b></div>
        <div class="kpi accent"><span>மொத்த Forms (Count)</span><b>—</b></div>
      </div>`}

    <h2 class="h2">என் விண்ணப்ப நிலை <span class="ta">My Application status</span></h2>
    <div class="status-cards">${STATUSES.map((s) => html`<button class="scard st-${s.toLowerCase()}" data-s="${s}"><b>${counts[s] || 0}</b><span>${s}</span><small>${STATUS_TA[s]}</small></button>`)}</div>

    <div id="dash-lb" class="mb"></div>

    ${showCounts ? html`
      <section class="card mb" id="dash-staff-box">
        <div class="row between wrap gap mb">
          <h3>${icon('users')} ${r === 'admin' ? 'இன்றைய பணியாளர் Revenue & Forms' : 'என் Team Forms Count'} <small class="muted">${fmtDate(today)} · ${r === 'admin' ? 'Admin Revenue View' : 'Details & Amount Hidden'}</small></h3>
          <button class="btn sm primary" id="to-analytics">${icon('chart')} ${r === 'admin' ? 'Revenue Charts →' : 'Count Charts →'}</button>
        </div>
        <div id="dash-staff-grid"><p class="muted">ஏற்றுகிறது…</p></div>
      </section>` : ''}

    <div class="two-col">
      <section class="card">
        <div class="row between"><h3>${icon('bell')} நினைவூட்டல்கள் <small class="muted">${rems.length}</small></h3><button class="btn sm ghost" id="all-rem">அனைத்தும் →</button></div>
        <div class="rem-list" id="dash-rems">${rems.length ? rems.slice(0, 7).map((x) => reminderRow(x)) : html`<p class="muted pad">எல்லாம் சரியாக உள்ளது ✓</p>`}</div>
      </section>
      <section class="card">
        <div class="row between"><h3>${icon('clock')} சமீபத்திய என் விண்ணப்பங்கள்</h3><button class="btn sm ghost" id="all-app">அனைத்தும் →</button></div>
        <div class="mini-list">${apps.slice(0, 8).map((a) => { const c = getCustomer(a.customerId); return html`<button class="mini" data-a="${a.id}"><div><b>${c?.name || '—'}</b><small>${a.service} · ${a.receiptNo}</small></div>${pill(a.status)}</button>`; })}
        ${apps.length ? '' : html`<p class="muted pad">இன்னும் விண்ணப்பம் இல்லை. F3 அழுத்தவும்.</p>`}</div>
      </section>
    </div>`);

  $('#q-cust').onclick = () => openCustomerForm();
  $('#q-app').onclick = () => openAppForm();
  $('#q-camp').onclick = () => go('camp');
  $('#q-search').onclick = () => $('#global-search').focus();
  $('#all-rem').onclick = () => go('reminders');
  $('#all-app').onclick = () => go('applications');
  if ($('#to-analytics', el)) $('#to-analytics', el).onclick = () => go('analytics');

  if (showCounts && window.desk.getCounts) {
    window.desk.getCounts({ date: today, month: today.slice(0, 7), year: today.slice(0, 4) }).then((cs) => {
      const showRev = !!cs.includeRevenue;
      const kpis = $('#dash-cnt-kpis', el);
      if (kpis) {
        kpis.innerHTML = showRev
          ? String(html`
            <div class="kpi good"><span>இன்றைய Revenue (${cs.totals.dayForms} forms)</span><b>${money(cs.totals.dayIncome || 0)}</b></div>
            <div class="kpi good"><span>இந்த மாத Revenue (${cs.totals.monthForms} forms)</span><b>${money(cs.totals.monthIncome || 0)}</b></div>
            <div class="kpi"><span>ஆண்டு Revenue (${cs.totals.yearForms} forms)</span><b>${money(cs.totals.yearIncome || 0)}</b></div>
            <div class="kpi accent"><span>மொத்த Revenue (${cs.totals.totalForms} forms)</span><b>${money(cs.totals.totalIncome || 0)}</b></div>`)
          : String(html`
            <div class="kpi"><span>இன்றைய Forms (Team)</span><b>${cs.totals.dayForms}</b></div>
            <div class="kpi"><span>இந்த மாத Forms</span><b>${cs.totals.monthForms}</b></div>
            <div class="kpi"><span>மொத்த Customers (Count)</span><b>${cs.totals.customers}</b></div>
            <div class="kpi accent"><span>மொத்த Forms (Count)</span><b>${cs.totals.totalForms}</b></div>`);
      }
      const grid = $('#dash-staff-grid', el);
      if (!grid) return;
      grid.innerHTML = cs.rows.length
        ? String(html`<div class="dash-staff-grid">
            ${cs.rows.map((st) => html`<button type="button" class="dash-staff-card" data-emp="${st.name}">
              <b>${st.name}</b>
              <div class="ds-nums"><span><em>${st.dayForms}</em> forms இன்று</span>${showRev ? html`<strong class="good-t">${money(st.dayIncome || 0)}</strong>` : html`<strong>${st.customers} customers</strong>`}</div>
              <small class="muted">${showRev ? `இந்த மாதம்: ${money(st.monthIncome || 0)} (${st.monthForms} forms) · மொத்தம்: ${money(st.totalIncome || 0)}` : `இந்த மாதம்: ${st.monthForms} forms · மொத்தம்: ${st.totalForms}`}</small>
            </button>`)}
          </div>`)
        : String(html`<p class="muted">இன்னும் விண்ணப்பம் இல்லை.</p>`);
      $$('.dash-staff-card', grid).forEach((b) => { b.onclick = () => go('analytics', { employee: b.dataset.emp, date: today }); });
    }).catch(() => {});
  }

  if (window.desk.getLeaderboard) {
    window.desk.getLeaderboard(today).then((lb) => {
      const box = $('#dash-lb', el);
      if (!box) return;
      const lbRev = !!lb.includeRevenue;
      box.innerHTML = String(html`
        <section class="card lb-spot">
          <div class="row between wrap gap mb">
            <h3>${icon('trophy')} வாராந்திர முன்னணி · This Week Top Performers (${lbRev ? 'Revenue & Count' : 'Count Only'})</h3>
            <button class="btn sm primary" id="to-lb">Full Leaderboard →</button>
          </div>
          <div class="two-col lb-spot-grid">
            <div class="lb-spot-item">
              <span class="lb-medal-sm">🥇</span>
              <div><small class="muted">Top Employee (${fmtDate(lb.weekStart)} – ${fmtDate(lb.weekEnd)})</small>
              <b>${lb.topEmployee ? lb.topEmployee.name : 'இன்னும் பதிவு இல்லை'}</b>
              ${lb.topEmployee ? html`<span><b>${lb.topEmployee.forms}</b> forms${lbRev ? html` · <b class="good-t">${money(lb.topEmployee.income || 0)}</b>` : ''}</span>` : ''}</div>
            </div>
            <div class="lb-spot-item">
              <span class="lb-medal-sm">👑</span>
              <div><small class="muted">Top Manager Team</small>
              <b>${lb.topTeam ? lb.topTeam.managerName : 'இன்னும் பதிவு இல்லை'}</b>
              ${lb.topTeam ? html`<span><b>${lb.topTeam.teamForms}</b> team forms${lbRev ? html` · <b class="good-t">${money(lb.topTeam.teamIncome || 0)}</b>` : ''}</span>` : ''}</div>
            </div>
          </div>
        </section>`);
      const btn = $('#to-lb', box);
      if (btn) btn.onclick = () => go('leaderboard');
    }).catch(() => {});
  }
  $$('.scard').forEach((b) => { b.onclick = async () => { await import('./applications.js'); go('applications'); const btn = document.querySelector(`#st-strip [data-s="${b.dataset.s}"]`); btn && btn.click(); }; });
  $$('.mini[data-a]').forEach((b) => { b.onclick = () => openAppDetail(b.dataset.a); });
  bindReminderRows($('#dash-rems'), rems);
}
