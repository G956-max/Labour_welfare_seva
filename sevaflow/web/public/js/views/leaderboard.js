// Weekly Leaderboard: Admin sees weekly revenue + forms count; Manager & Employee see forms count ONLY.
import { $, $$, html, fmtDate, money, todayISO, parseDate, toISO, initials, applyInlineMetrics } from '../util.js';
import { can } from '../store.js';
import { icon, emptyState } from '../ui.js';
import { go } from '../nav.js';

let weekRef = todayISO();
let showAllRoles = false;

function shiftWeek(iso, deltaDays) {
  const d = parseDate(iso) || new Date();
  d.setDate(d.getDate() + deltaDays);
  return toISO(d);
}
function av(person, cls = '') {
  return person.photo
    ? html`<img class="u-av-img ${cls}" src="${person.photo}" alt="${person.name || person.managerName}">`
    : html`<span class="av ${cls}">${initials(person.name || person.managerName)}</span>`;
}
const medal = (rank) => (rank === 1 ? '🥇' : rank === 2 ? '🥈' : rank === 3 ? '🥉' : `#${rank}`);

export async function render(el) {
  el.innerHTML = String(html`<div class="page-head"><div><h1>Leaderboard <span class="ta">வாராந்திர தரவரிசை</span></h1><p class="muted">ஏற்றுகிறது…</p></div></div>`);
  let data;
  try {
    data = await window.desk.getLeaderboard(weekRef);
  } catch (err) {
    el.innerHTML = String(html`<div class="page-head"><div><h1>Leaderboard <span class="ta">வாராந்திர தரவரிசை</span></h1></div></div>
      <div class="card">${emptyState('ஏற்ற முடியவில்லை', err.message)}</div>`);
    return;
  }

  const { weekStart, weekEnd, totalForms, totalIncome, includeRevenue, employees, staffAll, teams, topEmployee, topTeam } = data;
  const showRev = !!includeRevenue;
  const isThisWeek = weekStart <= todayISO() && todayISO() <= weekEnd;
  const list = showAllRoles ? staffAll : employees;
  const maxEmpForms = Math.max(1, ...list.map((r) => r.forms));
  const maxTeamForms = Math.max(1, ...teams.map((t) => t.teamForms));
  const podium = list.filter((r) => r.forms > 0).slice(0, 3);
  const canDrill = can('analytics');
  const meId = window.desk.user?.id;

  el.innerHTML = String(html`
    <div class="page-head wrap">
      <div>
        <h1>Leaderboard <span class="ta">வாராந்திர தரவரிசை</span></h1>
        <p class="muted">${fmtDate(weekStart)} – ${fmtDate(weekEnd)}${isThisWeek ? ' · இந்த வாரம்' : ''} · அதிக Forms நிரப்பிய Employee &amp; Manager Team (${showRev ? 'Revenue & Count — Admin View' : 'Count மட்டுமே'})</p>
      </div>
      <div class="row gap wrap">
        <button class="btn sm" id="lb-prev">← முந்தைய வாரம்</button>
        <input type="date" id="lb-pick" value="${weekStart}" title="வாரம் தேர்வு செய்">
        <button class="btn sm" id="lb-next">அடுத்த வாரம் →</button>
        ${isThisWeek ? '' : html`<button class="btn sm primary" id="lb-now">இந்த வாரம்</button>`}
      </div>
    </div>

    <div class="kpis">
      <div class="kpi"><span>வார மொத்த Forms</span><b>${totalForms}</b><small class="muted">${fmtDate(weekStart)} – ${fmtDate(weekEnd)}</small></div>
      ${showRev ? html`<div class="kpi good"><span>வார மொத்த Revenue</span><b>${money(totalIncome || 0)}</b><small class="muted">Admin View</small></div>` : ''}
      <div class="kpi lb-kpi-gold"><span>🏆 Top Employee (வாரம்)</span><b>${topEmployee ? topEmployee.name : '—'}</b><small class="muted">${topEmployee ? `${topEmployee.forms} forms${showRev ? ` · ${money(topEmployee.income || 0)}` : ''}` : 'இன்னும் பதிவு இல்லை'}</small></div>
      <div class="kpi accent"><span>👑 Top Manager Team</span><b>${topTeam ? topTeam.managerName : '—'}</b><small class="muted">${topTeam ? `${topTeam.teamForms} team forms${showRev ? ` · ${money(topTeam.teamIncome || 0)}` : ''}` : 'இன்னும் பதிவு இல்லை'}</small></div>
    </div>

    ${podium.length ? html`
      <section class="lb-podium mb">
        ${podium.map((p) => html`
          <div class="lb-pod lb-pod-${p.rank}">
            <span class="lb-medal">${medal(p.rank)}</span>
            ${av(p, 'lg')}
            <b>${p.name}</b>
            <small class="muted">${p.managerName ? `Team: ${p.managerName}` : p.role.toUpperCase()}</small>
            <strong class="lb-pod-amt">${p.forms} forms${showRev ? ` · ${money(p.income || 0)}` : ''}</strong>
          </div>`)}
      </section>` : ''}

    <section class="card">
      <div class="row between wrap gap mb">
        <h3>${icon('chart')} வாராந்திர பணியாளர் தரவரிசை · Employee Leaderboard (${showRev ? 'Forms & Revenue' : 'Count Only'})</h3>
        <div class="seg" id="lb-scope">
          <button data-v="emp" class="${!showAllRoles ? 'on' : ''}">Employees (${employees.length})</button>
          <button data-v="all" class="${showAllRoles ? 'on' : ''}">All Staff (${staffAll.length})</button>
        </div>
      </div>
      ${list.length ? html`<div class="tbl-scroll"><table class="grid">
        <thead><tr><th class="lb-rk">Rank</th><th>பணியாளர்</th><th>Manager / Team</th><th class="num">Forms Count</th>${showRev ? html`<th class="num">Income ₹</th>` : ''}<th>Progress</th></tr></thead>
        <tbody>
          ${list.map((r) => html`<tr class="${r.rank === 1 && r.forms > 0 ? 'lb-top-row' : ''} ${r.id && r.id === meId ? 'an-row-on' : ''} ${r.active ? '' : 'inactive'}">
            <td class="lb-rk"><b>${medal(r.rank)}</b></td>
            <td><div class="who">${av(r)}<div>
              ${canDrill ? html`<a href="#" class="u-name-link" data-emp="${r.name}"><b>${r.name}</b></a>` : html`<b>${r.name}</b>`}
              ${r.id && r.id === meId ? html` <small class="muted">(நீங்கள்)</small>` : ''}
              <small>${r.role}</small>
            </div></div></td>
            <td class="muted">${r.managerName || '—'}</td>
            <td class="num"><b>${r.forms}</b></td>
            ${showRev ? html`<td class="num good-t"><b>${money(r.income || 0)}</b></td>` : ''}
            <td><div class="an-share"><div><i class="${r.rank === 1 && r.forms > 0 ? 'lb-bar-gold' : ''}" data-w="${r.forms > 0 ? Math.round((r.forms / maxEmpForms) * 100) : 0}"></i></div><span>${totalForms > 0 ? Math.round((r.forms / totalForms) * 100) : 0}%</span></div></td>
          </tr>`)}
        </tbody>
      </table></div>` : emptyState('பணியாளர் பதிவு இல்லை', 'Users பக்கத்தில் Employee-களை சேர்க்கவும்')}
    </section>

    <section class="card mt">
      <div class="row between wrap gap mb">
        <div>
          <h3>${icon('users')} Manager Team Leaderboard · டீம் வாரியான ${showRev ? 'Revenue & Forms' : 'Forms Count'}</h3>
          <small class="muted">ஒவ்வொரு Manager-க்கு கீழ் உள்ள Employees + Manager சேர்ந்து இந்த வாரம் நிரப்பிய மொத்த ${showRev ? 'Forms & வருமானம் (Admin View).' : 'Forms எண்ணிக்கை.'}</small>
        </div>
      </div>
      ${teams.length ? html`<div class="lb-teams">
        ${teams.map((t) => html`
          <div class="lb-team ${t.rank === 1 && t.teamForms > 0 ? 'lb-team-top' : ''} ${t.managerId === meId ? 'lb-team-me' : ''}">
            <div class="lb-team-head">
              <div class="row gap">
                <span class="lb-medal-sm">${medal(t.rank)}</span>
                ${av({ name: t.managerName, photo: t.photo })}
                <div>
                  <b>${canDrill && !t.isDirectAdmin ? html`<a href="#" class="u-name-link" data-emp="${t.managerName}">${t.managerName}</a>` : t.managerName}${t.managerId === meId ? html` <small class="muted">(உங்கள் team)</small>` : ''}</b>
                  <small class="muted">${t.members.length} employees${!t.isDirectAdmin ? ` · Manager own: ${t.ownForms} forms${showRev ? ` (${money(t.ownIncome || 0)})` : ''}` : ''}</small>
                </div>
              </div>
              <div class="lb-team-tot">
                <strong>${showRev ? money(t.teamIncome || 0) : t.teamForms}</strong>
                <small class="muted">${showRev ? `${t.teamForms} team forms` : 'total forms'}</small>
              </div>
            </div>
            <div class="lb-team-bar"><i data-w="${t.teamForms > 0 ? Math.round((t.teamForms / maxTeamForms) * 100) : 0}"></i></div>
            ${t.members.length ? html`<div class="lb-members">
              ${t.members.map((m, idx) => html`
                <div class="lb-mem">
                  <span>${idx + 1}. ${canDrill ? html`<a href="#" data-emp="${m.name}">${m.name}</a>` : m.name}</span>
                  <span><b>${m.forms}</b> forms${showRev ? html` · <b class="good-t">${money(m.income || 0)}</b>` : ''}</span>
                </div>`)}
            </div>` : html`<small class="muted block mt-sm">இந்த Manager-க்கு கீழ் இன்னும் Employees சேர்க்கப்படவில்லை.</small>`}
          </div>`)}
      </div>` : emptyState('Manager Team இல்லை', 'Admin → Users பக்கத்தில் Manager & Employee-களை சேர்க்கவும்')}
    </section>
  `);
  applyInlineMetrics(el);

  $('#lb-prev', el).onclick = () => { weekRef = shiftWeek(weekStart, -7); render(el); };
  $('#lb-next', el).onclick = () => { weekRef = shiftWeek(weekStart, 7); render(el); };
  if ($('#lb-now', el)) $('#lb-now', el).onclick = () => { weekRef = todayISO(); render(el); };
  $('#lb-pick', el).onchange = (e) => { if (e.target.value) { weekRef = e.target.value; render(el); } };
  $$('#lb-scope button', el).forEach((b) => { b.onclick = () => { showAllRoles = b.dataset.v === 'all'; render(el); }; });
  $$('[data-emp]', el).forEach((a) => {
    a.onclick = (e) => { e.preventDefault(); go('analytics', { employee: a.dataset.emp, date: weekStart }); };
  });
}
