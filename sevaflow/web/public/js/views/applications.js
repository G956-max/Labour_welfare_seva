import { $, $$, html, raw, esc, fmtDate, fmtDateTime, money, formData, debounce, rangeFor, todayISO, localDateOf, toCSV, maskMobile, copyText } from '../util.js';
import { store, S, STATUSES, STATUS_TA, getApp, saveApp, setStatus, deleteApp, appPaymentSummary, recordAppPayment, recordAppRefund, getCustomer, memberOf, enqueue, searchCustomers, reserveReceiptNo, staffList, can, flush } from '../store.js';
import { icon, pill, toast, openDrawer, closeDrawer, confirmBox, emptyState, field, select, clearFieldError, markFieldMissing, clearAllMissing, focusMissing } from '../ui.js';
import { go, refresh } from '../nav.js';

const f = { q: '', status: 'all', range: 'month', from: '', to: '', service: '' };
const picked = new Set();

function filtered() {
  const [a, b] = rangeFor(f.range, f.from, f.to);
  const q = f.q.trim().toLowerCase();
  return store.data.applications.filter((x) => {
    const d = localDateOf(x.createdAt);
    if (d < a || d > b) return false;
    if (f.status !== 'all' && x.status !== f.status) return false;
    if (f.service && x.service !== f.service) return false;
    if (q) {
      const c = getCustomer(x.customerId);
      const hay = `${x.receiptNo} ${x.ackNo || ''} ${x.service} ${c?.name || ''} ${c?.mobile || ''}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

export function renderList(el) {
  el.innerHTML = String(html`
    <div class="page-head">
      <div><h1>Applications <span class="ta">விண்ணப்பங்கள்</span></h1><p class="muted" id="app-count"></p></div>
      <div class="row gap"><button class="btn" id="app-csv">${icon('download')} CSV</button><button class="btn primary" id="app-new">${icon('plus')} புதிய Application <kbd>F3</kbd></button></div>
    </div>
    <div class="toolbar wrap">
      <div class="search-inline">${icon('search')}<input id="app-q" placeholder="பெயர் / mobile / receipt / ack no" value="${f.q}"></div>
      <div class="seg" id="app-range">${[['today', 'இன்று'], ['week', 'இந்த வாரம்'], ['month', 'இந்த மாதம்'], ['year', 'இந்த ஆண்டு'], ['all', 'அனைத்தும்'], ['custom', 'தேதி…']].map(([v, t]) => html`<button data-v="${v}" class="${f.range === v ? 'on' : ''}">${t}</button>`)}</div>
      <span id="custom-range" ${raw(f.range === 'custom' ? '' : 'hidden')}><input type="date" id="r-from" value="${f.from}"> – <input type="date" id="r-to" value="${f.to}"></span>
      <select id="app-svc"><option value="">எல்லா services</option>${S().services.map((s) => html`<option ${s.name === f.service ? 'selected' : ''}>${s.name}</option>`)}</select>
    </div>
    <div class="status-strip" id="st-strip"></div>
    <div class="bulkbar" id="bulkbar" hidden><span id="bulk-n"></span><button class="btn sm" id="bulk-print">${icon('print')} Receipts print (2 per A4)</button><button class="btn sm" id="bulk-queue">${icon('queue')} Queue-ல் சேர்</button><button class="btn sm ghost" id="bulk-clear">தேர்வை நீக்கு</button></div>
    <div id="app-table"></div>`);

  const draw = () => {
    const rows = filtered();
    const counts = {};
    store.data.applications.forEach(() => {});
    const [a, b] = rangeFor(f.range, f.from, f.to);
    store.data.applications.forEach((x) => { const d = localDateOf(x.createdAt); if (d >= a && d <= b) counts[x.status] = (counts[x.status] || 0) + 1; });
    const total = Object.values(counts).reduce((s, n) => s + n, 0);
    $('#st-strip').innerHTML = String(html`<button data-s="all" class="${f.status === 'all' ? 'on' : ''}"><b>${total}</b>அனைத்தும்</button>${STATUSES.map((s) => html`<button data-s="${s}" class="st-${s.toLowerCase()} ${f.status === s ? 'on' : ''}"><b>${counts[s] || 0}</b>${s}</button>`)}`);
    $$('#st-strip button').forEach((btn) => { btn.onclick = () => { f.status = btn.dataset.s; draw(); }; });
    $('#app-count').textContent = `${rows.length} பொருந்துகிறது · மொத்தம் ${money(rows.reduce((s, x) => s + (x.paid || 0), 0))}`;
    $('#app-table').innerHTML = rows.length ? String(html`<table class="grid clickable">
      <thead><tr><th class="ck"><input type="checkbox" id="ck-all"></th><th>Receipt</th><th>Customer</th><th>Service</th><th>Ack No</th><th>கட்டணம்</th><th>நிலை</th><th>தேதி</th></tr></thead>
      <tbody>${rows.map((x) => { const c = getCustomer(x.customerId); const m = memberOf(c, x.memberId); return html`<tr data-id="${x.id}">
        <td class="ck"><input type="checkbox" data-ck="${x.id}" ${raw(picked.has(x.id) ? 'checked' : '')}></td>
        <td class="mono">${x.receiptNo}</td><td><b>${c?.name || '—'}</b><small class="muted block">${m ? 'for ' + m.name : maskMobile(c?.mobile)}</small></td>
        <td>${x.service}${x.queue === 'waiting' ? html` <span class="chip q">Queue</span>` : ''}</td><td class="mono">${x.ackNo || '—'}</td><td>${money(x.paid ?? x.fee)}</td><td>${pill(x.status)}</td><td class="muted">${fmtDate(x.createdAt)}</td></tr>`; })}</tbody></table>`)
      : String(emptyState('விண்ணப்பம் இல்லை', 'Filter-ஐ மாற்றவும் அல்லது F3 அழுத்தி புதியது சேர்க்கவும்'));
    $$('#app-table tr[data-id]').forEach((tr) => { tr.onclick = (e) => { if (e.target.matches('input')) return; openAppDetail(tr.dataset.id); }; });
    $$('#app-table [data-ck]').forEach((ck) => { ck.onchange = () => { ck.checked ? picked.add(ck.dataset.ck) : picked.delete(ck.dataset.ck); bulk(); }; });
    const all = $('#ck-all');
    if (all) all.onchange = () => { rows.forEach((x) => (all.checked ? picked.add(x.id) : picked.delete(x.id))); draw(); };
    bulk();
  };
  const bulk = () => {
    $('#bulkbar').hidden = picked.size === 0;
    $('#bulk-n').textContent = `${picked.size} தேர்வு`;
  };
  draw();
  $('#app-q').oninput = debounce((e) => { f.q = e.target.value; draw(); }, 100);
  $$('#app-range button').forEach((b) => { b.onclick = () => { f.range = b.dataset.v; $$('#app-range button').forEach((x) => x.classList.toggle('on', x === b)); $('#custom-range').hidden = f.range !== 'custom'; draw(); }; });
  $('#r-from').onchange = (e) => { f.from = e.target.value; draw(); };
  $('#r-to').onchange = (e) => { f.to = e.target.value; draw(); };
  $('#app-svc').onchange = (e) => { f.service = e.target.value; draw(); };
  $('#app-new').onclick = () => openAppForm();
  $('#bulk-print').onclick = () => printReceipts([...picked].map(getApp).filter(Boolean), { bulk: true });
  $('#bulk-queue').onclick = () => { picked.forEach((id) => enqueue(id)); toast(`${picked.size} queue-ல் சேர்க்கப்பட்டது`); picked.clear(); draw(); };
  $('#bulk-clear').onclick = () => { picked.clear(); draw(); };
  $('#app-csv').onclick = async () => {
    const rows = [['Receipt', 'Date', 'Customer', 'Mobile', 'Beneficiary', 'Service', 'Category', 'Ack No', 'Fee', 'Paid', 'Status', 'Handled by']];
    filtered().forEach((x) => { const c = getCustomer(x.customerId); rows.push([x.receiptNo, x.createdAt.slice(0, 10), c?.name, c?.mobile, memberOf(c, x.memberId)?.name || '', x.service, x.category, x.ackNo, x.fee, x.paid, x.status, x.handledBy]); });
    if (await window.desk.saveText('applications.csv', toCSV(rows), 'csv')) toast('CSV சேமிக்கப்பட்டது');
  };
}

// ---------------- form ----------------
export function openAppForm(pre = {}) {
  const editing = pre.id ? getApp(pre.id) : null;
  const a = editing ? { ...editing } : { status: 'Pending', handledBy: store.data.ui.staff, ...pre };
  let cust = a.customerId ? getCustomer(a.customerId) : null;
  const svcs = S().services;
  if (!editing && a.service) { const s = svcs.find((x) => x.name === a.service); if (s && !a.category) a.category = s.category; }

  const d = openDrawer(editing ? `Edit — ${a.receiptNo}` : 'புதிய Application', html`
    <form id="app-form" class="form" novalidate>
      <div class="fld"><span>Customer<b class="req">*</b></span>
        <div id="cust-pick"></div>
      </div>
      <div class="cols2">
        <label class="fld"><span>Service<b class="req">*</b></span><input name="service" list="svc-list" value="${a.service || ''}" required autocomplete="off" placeholder="Type to search…">
          <datalist id="svc-list">${svcs.map((s) => html`<option value="${s.name}">${s.category}</option>`)}</datalist></label>
        ${select('Category', 'category', ['', ...S().categories], a.category)}
        <label class="fld"><span>பயனாளி / Beneficiary</span><select name="memberId" id="mem-sel"></select></label>
        ${select('நிலை / Status', 'status', STATUSES.map((s) => [s, `${s} · ${STATUS_TA[s]}`]), a.status)}
        ${field('தொகை / Amount ₹', 'fee', editing ? (a.fee ? Math.round(Number(a.fee) || 0) : '') : '', { type: 'text', attrs: 'inputmode="numeric" pattern="[0-9]*" autocomplete="off" placeholder="முழு ரூபாய் மட்டும் (உதா: 250)"' })}
        ${field('பெற்றது / Paid ₹', 'paid', editing ? (a.paid !== '' && a.paid != null ? Math.round(Number(a.paid) || 0) : '') : '', { type: 'text', attrs: 'inputmode="numeric" pattern="[0-9]*" autocomplete="off" placeholder="காலியாக விட்டால் = தொகை"', hint: 'முழு ரூபாய் மட்டும் (பைசா வேண்டாம்)' })}
        ${field('Acknowledgement No', 'ackNo', a.ackNo)}
        ${select('Handled by', 'handledBy', [...new Set([...staffList(), a.handledBy].filter(Boolean))], a.handledBy)}
        ${field('கடைசி தேதி / Due date', 'dueDate', a.dueDate, { type: 'date', hint: 'இந்த தேதிக்கு முன் நினைவூட்டல் pop-up வரும்' })}
      </div>
      <div id="app-qr-box" class="qr-pay-box"></div>
      <label class="fld"><span>குறிப்பு / Remarks</span><textarea name="remarks" rows="2">${a.remarks || ''}</textarea></label>
      ${editing ? '' : html`<label class="check-row"><input type="checkbox" name="toQueue" ${raw(pre.toQueue ? 'checked' : '')}> Camp queue-ல் சேர் (processing desk-க்கு)</label>
      <label class="check-row"><input type="checkbox" name="printNow" checked> சேமித்ததும் receipt காட்டு</label>`}
      <div id="app-form-err"></div>
      <div class="form-foot"><button type="button" class="btn ghost" data-cancel>ரத்து</button><button class="btn primary">சேமி <kbd>Ctrl+Enter</kbd></button></div>
    </form>`, { wide: true });

  const form = $('#app-form', d);
  const drawMembers = () => {
    const opts = [['', cust ? `${cust.name} (சுயம்)` : '—'], ...((cust?.family) || []).map((m) => [m.id, `${m.name} · ${m.relation}`])];
    $('#mem-sel').innerHTML = opts.map(([v, t]) => `<option value="${esc(v)}" ${v === (a.memberId || '') ? 'selected' : ''}>${esc(t)}</option>`).join('');
  };
  const drawPick = () => {
    const box = $('#cust-pick');
    if (cust) {
      box.innerHTML = String(html`<div class="picked"><div><b>${cust.name}</b><small class="muted">${cust.mobile}${cust.cardNo ? ' · ' + cust.cardNo : ''}</small></div>${editing ? '' : html`<button type="button" class="btn sm ghost" id="chg">மாற்று</button>`}</div>`);
      const chg = $('#chg'); if (chg) chg.onclick = () => { cust = null; a.memberId = ''; drawPick(); drawMembers(); };
    } else {
      box.innerHTML = String(html`<div class="pick-search"><input id="cp-q" placeholder="Mobile எண் அல்லது பெயர்…" autocomplete="off"><div id="cp-res" class="pick-res"></div></div>`);
      const q = $('#cp-q'); setTimeout(() => q.focus(), 80);
      q.oninput = () => {
        const v = q.value.trim();
        const res = v ? searchCustomers(v, 6) : [];
        const digits = v.replace(/\D/g, '');
        $('#cp-res').innerHTML = String(html`${res.map((c) => html`<button type="button" data-id="${c.id}"><b>${c.name}</b> <small>${c.mobile}</small></button>`)}
          ${v ? html`<button type="button" data-new="1" class="new">+ புதிய customer: ${v}</button>` : ''}`);
        $$('#cp-res [data-id]').forEach((b) => { b.onclick = () => { cust = getCustomer(b.dataset.id); clearFieldError($('#cust-pick')); drawPick(); drawMembers(); }; });
        const nb = $('#cp-res [data-new]');
        if (nb) nb.onclick = async () => {
          const { openCustomerForm } = await import('./customers.js');
          const keep = formData(form);
          openCustomerForm(digits.length >= 10 ? { mobile: digits } : { name: v }, (saved) => openAppForm({ ...keep, customerId: saved.id }));
        };
      };
      q.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); const first = $('#cp-res button'); first && first.click(); } };
    }
  };
  drawPick(); drawMembers();
  form.service.onchange = () => {
    const s = svcs.find((x) => x.name === form.service.value);
    if (s) form.category.value = s.category;
  };
  const qrBox = $('#app-qr-box', d);
  const keepWholeRupees = (inp) => {
    if (!inp) return;
    inp.addEventListener('input', () => {
      // Strip paise/decimal part or non-digits so only whole rupees are allowed.
      const beforeDot = String(inp.value || '').split('.')[0];
      const clean = beforeDot.replace(/\D/g, '');
      if (inp.value !== clean) inp.value = clean;
    });
  };
  keepWholeRupees(form.fee);
  keepWholeRupees(form.paid);
  const drawFormQr = debounce(() => {
    const fee = Math.round(Number(form.fee.value) || 0);
    const paidRaw = form.paid.value.trim();
    const paid = paidRaw !== '' ? Math.round(Number(paidRaw) || 0) : 0;
    const bal = fee > 0 ? Math.max(0, fee - paid) : 0;
    if (fee > 0 && paidRaw !== '' && bal === 0) {
      qrBox.innerHTML = String(html`<div class="note good"><b>Fully Paid ✓</b> — மீதி தொகை இல்லை (₹0). Payment QR தேவையில்லை.</div>`);
      return;
    }
    renderUpiQrBox(qrBox, bal, form.service.value || (editing ? editing.receiptNo : 'Service Payment'), { fee, paid });
  }, 220);
  form.fee.addEventListener('input', drawFormQr);
  form.paid.addEventListener('input', drawFormQr);
  form.service.addEventListener('input', drawFormQr);
  drawFormQr();
  form.onkeydown = (e) => { if (e.ctrlKey && e.key === 'Enter') form.requestSubmit(); };
  form.querySelector('[data-cancel]').onclick = closeDrawer;
  form.addEventListener('input', (e) => { if (e.target && e.target.name) clearFieldError(e.target); });
  form.addEventListener('change', (e) => { if (e.target && e.target.name) clearFieldError(e.target); });
  form.onsubmit = async (e) => {
    e.preventDefault();
    const errBox = $('#app-form-err', d);
    if (errBox) errBox.innerHTML = '';
    clearAllMissing(form);
    const v = formData(form);
    const missing = [];
    if (!cust) {
      markFieldMissing($('#cust-pick'), 'Customer தேர்வு செய்யவும்');
      missing.push({ el: $('#cust-pick'), label: 'Customer' });
    }
    if (!String(v.service || '').trim()) {
      markFieldMissing(form.service, 'Service கட்டாயம் நிரப்பவும்');
      missing.push({ el: form.service, label: 'Service' });
    }
    if (v.fee !== '' && !/^[0-9]+$/.test(String(v.fee).trim())) {
      markFieldMissing(form.fee, 'முழு ரூபாய் மட்டும் (பைசா வேண்டாம்)');
      missing.push({ el: form.fee, label: 'தொகை / Amount' });
    }
    if (v.paid !== '' && !/^[0-9]+$/.test(String(v.paid).trim())) {
      markFieldMissing(form.paid, 'முழு ரூபாய் மட்டும் (பைசா வேண்டாம்)');
      missing.push({ el: form.paid, label: 'பெற்றது / Paid' });
    }
    if (missing.length) {
      if (errBox) errBox.innerHTML = String(html`<div class="missing-summary"><b>⚠ ${missing.length} இடங்கள் நிரப்பப்படவில்லை / தவறாக உள்ளன</b> — சிவப்பு நிறத்தில் highlight செய்யப்பட்டுள்ளது.<small>${missing.map((m) => m.label).join(', ')}</small></div>`);
      toast(`${missing.length} இடங்களை நிரப்பவும் (சிவப்பு highlight)`, 'err');
      focusMissing(missing[0].el);
      return;
    }
    const btn = form.querySelector('.btn.primary');
    btn.disabled = true;
    if (!editing) {
      try { v.receiptNo = await reserveReceiptNo(); } catch (err) { btn.disabled = false; toast(err.message, 'err'); return; }
    }
    const { toQueue, printNow } = v; delete v.toQueue; delete v.printNow;
    const prevApp = editing ? JSON.parse(JSON.stringify(editing)) : null;
    const prevLed = JSON.parse(JSON.stringify(store.data.ledger));
    const saved = saveApp({ ...(editing ? { id: editing.id } : {}), ...v, customerId: cust.id });
    if (toQueue) enqueue(saved.id);
    const ok = await flush();
    if (!ok) {
      if (editing && prevApp) {
        const idx = store.data.applications.findIndex((x) => x.id === editing.id);
        if (idx >= 0) store.data.applications[idx] = prevApp;
      } else {
        store.data.applications = store.data.applications.filter((x) => x.id !== saved.id);
      }
      store.data.ledger = prevLed;
      store.emit();
      btn.disabled = false;
      toast(window.desk.lastError || 'Server-ல் சேமிக்க முடியவில்லை', 'err');
      return;
    }
    closeDrawer();
    toast(editing ? 'Application update ஆனது' : `${saved.receiptNo} சேமிக்கப்பட்டது`);
    refresh();
    if (!editing && printNow) openReceipt(saved.id);
  };
}

// ---------------- detail drawer ----------------
export function openAppDetail(id) {
  const a = getApp(id);
  if (!a) return;
  const c = getCustomer(a.customerId);
  const m = memberOf(c, a.memberId);
  const psum = appPaymentSummary(a);
  const payHist = Array.isArray(a.payments) ? a.payments : [];
  const d = openDrawer(`${a.receiptNo} · ${a.service}`, html`
    <div class="app-detail">
      <div class="kv-grid">
        <div><span>Customer</span><b><a href="#" id="ad-cust">${c?.name || '—'}</a></b><small>${c?.mobile || ''}</small></div>
        <div><span>பயனாளி</span><b>${m ? m.name + ' (' + m.relation + ')' : 'சுயம்'}</b></div>
        <div><span>Category</span><b>${a.category || '—'}</b></div>
        <div><span>Ack No</span><b class="mono">${a.ackNo || '—'}</b></div>
        <div><span>மொத்த கட்டணம் / Paid / Balance</span><b>${money(psum.fee)} / ${money(psum.netPaid)} / <span class="${psum.balance > 0 ? 'bad-t' : 'good-t'}">${psum.fullyPaid ? 'Fully Paid ✓' : money(psum.balance)}</span></b>${psum.refunded > 0 ? html`<small class="muted">Refunded: ${money(psum.refunded)}</small>` : ''}</div>
        <div><span>Handled by</span><b>${a.handledBy || '—'}</b></div>
        ${a.dueDate ? html`<div><span>கடைசி தேதி</span><b>${fmtDate(a.dueDate)}</b></div>` : ''}
      </div>
      ${a.remarks ? html`<div class="note">${a.remarks}</div>` : ''}
      <div class="sec">நிலை மாற்று · Status</div>
      <div class="status-buttons">${STATUSES.map((s) => html`<button class="sbtn st-${s.toLowerCase()} ${a.status === s ? 'on' : ''}" data-s="${s}">${s}<small>${STATUS_TA[s]}</small></button>`)}</div>
      <div class="row gap wrap mt">
        <button class="btn primary" id="ad-receipt">${icon('print')} Receipt</button>
        ${psum.balance > 0 ? html`<button class="btn" id="ad-qr">QR Pay (${money(psum.balance)})</button>` : ''}
        ${psum.balance > 0 ? html`<button class="btn" id="ad-addpay">+ Payment</button>` : ''}
        ${psum.netPaid > 0 && can('delete') ? html`<button class="btn ghost" id="ad-refund">Refund</button>` : ''}
        <button class="btn" id="ad-edit">${icon('edit')} Edit</button>
        <button class="btn" id="ad-queue" ${raw(a.queue === 'waiting' ? 'disabled' : '')}>${icon('queue')} ${a.queue === 'waiting' ? 'Queue-ல் உள்ளது' : 'Queue-ல் சேர்'}</button>
        <button class="btn" id="ad-wa">${icon('wa')} Status WhatsApp</button>
        <span class="grow"></span>
        ${can('delete') ? html`<button class="btn ghost danger" id="ad-del">${icon('trash')}</button>` : ''}
      </div>
      <div id="ad-qr-box" class="qr-pay-box mt" hidden></div>
      ${payHist.length ? html`<div class="sec">பணம் பெற்ற விவரம் · Payments</div>
        <table class="grid"><thead><tr><th>தேதி</th><th>வகை</th><th>Method</th><th class="num">தொகை</th><th>குறிப்பு</th></tr></thead><tbody>
        ${payHist.map((p) => html`<tr><td>${fmtDate(p.date)}</td><td>${p.type === 'refund' ? 'Refund' : 'Payment'}</td><td>${p.method || '—'}</td><td class="num ${p.type === 'refund' ? 'bad-t' : 'good-t'}">${p.type === 'refund' ? '-' : ''}${money(p.amount)}</td><td class="muted">${p.note || ''}</td></tr>`)}
        </tbody></table>` : ''}
      <div class="sec">வரலாறு · History</div>
      <ol class="timeline">${[...(a.history || [])].reverse().map((h) => html`<li><b>${h.text}</b><small>${h.by || ''} · ${fmtDateTime(h.at)}</small></li>`)}</ol>
    </div>`);
  $('#ad-cust', d).onclick = (e) => { e.preventDefault(); go('customer', c.id); };
  $$('.sbtn', d).forEach((b) => {
    b.onclick = () => {
      const s = b.dataset.s;
      if (s === a.status) return;
      if (s === 'Submitted' && !a.ackNo) {
        const ack = prompt2('Acknowledgement No (விருப்பம்)');
        ack.then((v) => { setStatus(a.id, s, v ? { ackNo: v } : {}); toast(`நிலை: ${s}`); refresh(); openAppDetail(a.id); });
        return;
      }
      setStatus(a.id, s); toast(`நிலை: ${s}`); refresh(); openAppDetail(a.id);
    };
  });
  $('#ad-receipt', d).onclick = () => openReceipt(a.id);
  if ($('#ad-qr', d)) $('#ad-qr', d).onclick = () => {
    const box = $('#ad-qr-box', d);
    box.hidden = !box.hidden;
    if (!box.hidden) renderUpiQrBox(box, psum.balance, a.receiptNo || a.service, psum);
  };
  if ($('#ad-addpay', d)) $('#ad-addpay', d).onclick = async () => {
    const amtStr = await prompt2(`புதிய Payment தொகை (Balance: ${money(psum.balance)})`, String(psum.balance));
    if (!amtStr) return;
    if (!/^[0-9]+$/.test(amtStr.trim())) { toast('முழு ரூபாய் மட்டும் உள்ளிடவும்', 'err'); return; }
    const method = (await prompt2('Payment method (UPI / CASH / CARD / BANK)', 'UPI')).toUpperCase() || 'UPI';
    const prevA = JSON.parse(JSON.stringify(a));
    const prevL = JSON.parse(JSON.stringify(store.data.ledger));
    try {
      const nxt = recordAppPayment(a.id, Number(amtStr), { method });
      const ok = await flush();
      if (!ok) throw new Error(window.desk.lastError || 'Server save failed');
      toast(`₹${amtStr} சேமிக்கப்பட்டது · Balance: ${money(nxt.balance)}`);
      refresh(); openAppDetail(a.id);
    } catch (err) {
      Object.assign(a, prevA); store.data.ledger = prevL; store.emit();
      toast(err.message, 'err');
    }
  };
  if ($('#ad-refund', d)) $('#ad-refund', d).onclick = async () => {
    const amtStr = await prompt2(`Refund தொகை (Max: ${money(psum.netPaid)})`, '');
    if (!amtStr) return;
    if (!/^[0-9]+$/.test(amtStr.trim())) { toast('முழு ரூபாய் மட்டும் உள்ளிடவும்', 'err'); return; }
    const reason = await prompt2('Refund காரணம்', 'Customer refund');
    const prevA = JSON.parse(JSON.stringify(a));
    const prevL = JSON.parse(JSON.stringify(store.data.ledger));
    try {
      const nxt = recordAppRefund(a.id, Number(amtStr), { reason });
      const ok = await flush();
      if (!ok) throw new Error(window.desk.lastError || 'Server save failed');
      toast(`Refund ₹${amtStr} பதிவு செய்யப்பட்டது · Balance: ${money(nxt.balance)}`);
      refresh(); openAppDetail(a.id);
    } catch (err) {
      Object.assign(a, prevA); store.data.ledger = prevL; store.emit();
      toast(err.message, 'err');
    }
  };
  $('#ad-edit', d).onclick = () => openAppForm({ id: a.id });
  $('#ad-queue', d).onclick = () => { enqueue(a.id); toast('Queue-ல் சேர்க்கப்பட்டது'); refresh(); openAppDetail(a.id); };
  $('#ad-wa', d).onclick = () => {
    const msg = `வணக்கம் ${c?.name || ''},\nஉங்கள் ${a.service} விண்ணப்பம் (${a.ackNo || a.receiptNo}) நிலை: ${a.status} (${STATUS_TA[a.status]}).${psum.balance > 0 ? `\nமீதி தொகை: ${money(psum.balance)}` : ''}\n— ${S().centerName}`;
    window.desk.open(`https://wa.me/91${c?.mobile || ''}?text=${encodeURIComponent(msg)}`);
  };
  if ($('#ad-del', d)) $('#ad-del', d).onclick = async () => {
    if (!(await confirmBox(`${a.receiptNo} நீக்கவா? (Cash Book financial history பாதுகாக்கப்படும்)`, { ok: 'நீக்கு', danger: true }))) return;
    deleteApp(a.id); closeDrawer(); toast('நீக்கப்பட்டது (Financial history preserved)'); refresh();
  };
}

export function prompt2(label, value = '') {
  return new Promise((resolve) => {
    const m = $('#modal');
    m.innerHTML = String(html`<form class="modal-card"><label class="fld"><span>${label}</span><input name="v" value="${value}" autocomplete="off"></label>
      <div class="row end gap"><button type="button" class="btn ghost" data-no>விடு</button><button class="btn primary">சரி</button></div></form>`);
    m.classList.add('show');
    const form = m.querySelector('form');
    const done = (v) => { m.classList.remove('show'); m.innerHTML = ''; resolve(v); };
    form.onsubmit = (e) => { e.preventDefault(); done(form.v.value.trim()); };
    m.querySelector('[data-no]').onclick = () => done('');
    form.v.focus();
  });
}

// Balance due ONLY (Fee - Net Paid). When fully paid (balance === 0), NO QR is shown!
const appPayAmount = (a) => appPaymentSummary(a).balance;

// ---------------- UPI Payment QR ----------------
async function renderUpiQrBox(box, amount, note = '', breakdown = null) {
  if (!box) return;
  const reqId = (Number(box.dataset.qrReq) || 0) + 1;
  box.dataset.qrReq = String(reqId);
  const amt = Math.round(Number(amount) || 0);
  if (breakdown && breakdown.fee > 0 && amt === 0) {
    box.innerHTML = String(html`<div class="note good"><b>Fully Paid ✓</b> — கட்டணம்: ${money(breakdown.fee)} · பெற்றது: ${money(breakdown.paid)} · Balance: ₹0 (QR தேவையில்லை).</div>`);
    return;
  }
  if (amt <= 0) {
    box.innerHTML = String(html`<div class="qr-empty"><span class="muted">மீதி தொகை (Balance ₹) இருந்தால் UPI Payment QR இங்கே தானாக வரும்.</span></div>`);
    return;
  }
  box.innerHTML = String(html`<div class="qr-empty"><span class="muted">QR உருவாக்குகிறது…</span></div>`);
  try {
    const res = await window.desk.getUpiQr({ amount: amt, note });
    if (box.dataset.qrReq !== String(reqId)) return; // ignore stale response
    box.innerHTML = String(html`<div class="qr-card">
      <img class="qr-img" src="${res.qrDataUrl}" alt="UPI Payment QR">
      <div class="qr-info">
        <span class="eyebrow">${res.mode === 'bank' ? 'SCAN & PAY BALANCE · BANK QR' : 'SCAN & PAY BALANCE · UPI'}</span>
        <b class="qr-amt">${money(res.amount)}</b>
        ${breakdown && breakdown.fee > 0 ? html`<small class="muted">Fee: ${money(breakdown.fee)} · Paid: ${money(breakdown.netPaid ?? breakdown.paid)} · Balance: ${money(amt)}</small>` : ''}
        <small class="mono">${res.displayId || res.upiId}</small>
        <small class="muted">${res.payeeName}</small>
        ${res.warning ? html`<small class="muted">${res.warning}</small>` : ''}
        <div class="row gap wrap mt-sm">
          <button type="button" class="btn sm" data-copy-upi>Copy UPI Link</button>
          <a class="btn sm primary" href="${res.upiUrl}">Open UPI App</a>
        </div>
      </div>
    </div>`);
    const cp = box.querySelector('[data-copy-upi]');
    if (cp) cp.onclick = async () => { await copyText(res.upiUrl); toast('UPI link copied'); };
  } catch (err) {
    if (box.dataset.qrReq !== String(reqId)) return; // ignore stale error
    const needCfg = err.message && err.message.includes('UPI ID');
    box.innerHTML = String(html`<div class="note warn qr-warn">
      <b>${err.message || 'QR உருவாக்க முடியவில்லை'}</b>
      ${needCfg && can('settings') ? html` <button type="button" class="btn sm" data-go-settings>Settings →</button>` : ''}
    </div>`);
    const gs = box.querySelector('[data-go-settings]');
    if (gs) gs.onclick = () => { closeDrawer(); go('settings'); };
  }
}

// ---------------- receipts ----------------
function receiptHTML(a, { showFee = S().receiptShowFee, qrDataUrl = '' } = {}) {
  const s = S();
  const c = getCustomer(a.customerId) || {};
  const m = memberOf(c, a.memberId);
  const psum = appPaymentSummary(a);
  const payHist = Array.isArray(a.payments) ? a.payments : [];
  return html`<div class="receipt">
    <header><img src="${s.logo || '/logo.jpg'}" alt=""><div><h2>${s.centerName}</h2><p>${s.centerAddress}</p>${s.centerPhone ? html`<p>☎ ${s.centerPhone}</p>` : ''}</div></header>
    <div class="r-title"><span>ரசீது / RECEIPT</span><b>${a.receiptNo}</b></div>
    <table>
      <tr><td>தேதி</td><td>${fmtDateTime(a.createdAt)}</td></tr>
      <tr><td>பெயர்</td><td>${c.name || ''}</td></tr>
      <tr><td>Mobile</td><td>${c.mobile || ''}</td></tr>
      ${m ? html`<tr><td>பயனாளி</td><td>${m.name} (${m.relation})</td></tr>` : ''}
      <tr><td>சேவை</td><td><b>${a.service}</b></td></tr>
      ${a.category ? html`<tr><td>வகை</td><td>${a.category}</td></tr>` : ''}
      ${a.ackNo ? html`<tr><td>Ack No</td><td>${a.ackNo}</td></tr>` : ''}
      <tr><td>நிலை</td><td>${a.status}</td></tr>
      ${showFee ? html`
        <tr><td>மொத்த கட்டணம்</td><td>${money(psum.fee)}</td></tr>
        <tr><td>பெற்றது</td><td>${money(psum.paid)}</td></tr>
        ${psum.refunded > 0 ? html`<tr><td>Refund</td><td>-${money(psum.refunded)}</td></tr>` : ''}
        <tr class="amt"><td>மீதி (Balance)</td><td>${psum.fullyPaid ? 'Fully Paid ✓ (₹0)' : money(psum.balance)}</td></tr>` : ''}
    </table>
    ${showFee && payHist.length ? html`<table class="r-pay-hist"><thead><tr><th>தேதி</th><th>விவரம்</th><th class="num">தொகை</th></tr></thead><tbody>
      ${payHist.map((p) => html`<tr><td>${fmtDate(p.date)}</td><td>${p.type === 'refund' ? 'Refund' : (p.method || 'Payment')}${p.note ? ` · ${p.note}` : ''}</td><td class="num">${p.type === 'refund' ? '-' : ''}${money(p.amount)}</td></tr>`)}
    </tbody></table>` : ''}
    ${showFee && psum.balance > 0 && qrDataUrl ? html`<div class="r-qr"><img src="${qrDataUrl}" alt="UPI QR"><div><b>Scan to Pay Balance ${money(psum.balance)}</b><small>${s.upiId || (s.bankIfsc ? `${s.bankName || 'Bank'} · ${s.bankIfsc}` : '')}</small></div></div>` : ''}
    <footer><span>${s.receiptFooter}</span><span>கையொப்பம் ____________</span></footer>
  </div>`;
}

export function openReceipt(id) {
  const a = getApp(id);
  const c = getCustomer(a.customerId);
  let size = S().receiptSize, showFee = S().receiptShowFee, showQr = true, qrDataUrl = '';
  const d = openDrawer(`Receipt — ${a.receiptNo}`, html`
    <div class="row gap wrap"><div class="seg" id="rc-size">${['A5', 'A4'].map((x) => html`<button data-v="${x}" class="${x === size ? 'on' : ''}">${x}</button>`)}</div>
      <label class="check-row"><input type="checkbox" id="rc-fee" ${raw(showFee ? 'checked' : '')}> கட்டணம் காட்டு</label>
      <label class="check-row"><input type="checkbox" id="rc-qr" ${raw(showQr ? 'checked' : '')}> Payment QR காட்டு</label></div>
    <div class="receipt-preview" id="rc-prev"></div>
    <div class="row gap wrap"><button class="btn primary" id="rc-print">${icon('print')} Print</button><button class="btn" id="rc-pdf">${icon('download')} PDF</button><button class="btn" id="rc-wa">${icon('wa')} WhatsApp</button></div>`, { wide: true });
  const draw = () => { $('#rc-prev', d).innerHTML = String(receiptHTML(a, { showFee, qrDataUrl: showQr ? qrDataUrl : '' })); $('#rc-prev', d).dataset.size = size; };
  draw();
  const amt = appPayAmount(a);
  if (amt > 0 && (S().upiId || (S().bankAccountNo && S().bankIfsc))) {
    window.desk.getUpiQr({ amount: amt, note: a.receiptNo || a.service }).then((res) => { qrDataUrl = res.qrDataUrl; draw(); }).catch(() => {});
  }
  $$('#rc-size button', d).forEach((b) => { b.onclick = () => { size = b.dataset.v; $$('#rc-size button', d).forEach((x) => x.classList.toggle('on', x === b)); draw(); }; });
  $('#rc-fee', d).onchange = (e) => { showFee = e.target.checked; draw(); };
  $('#rc-qr', d).onchange = (e) => { showQr = e.target.checked; draw(); };
  $('#rc-print', d).onclick = () => printReceipts([a], { size, showFee, qrMap: showQr && qrDataUrl ? { [a.id]: qrDataUrl } : {} });
  $('#rc-pdf', d).onclick = () => printReceipts([a], { size, showFee, pdf: true, qrMap: showQr && qrDataUrl ? { [a.id]: qrDataUrl } : {} });
  $('#rc-wa', d).onclick = () => {
    const msg = `${S().centerName}\nரசீது ${a.receiptNo}\n${a.service}${a.ackNo ? '\nAck: ' + a.ackNo : ''}${showFee ? '\nகட்டணம்: ' + money(appPayAmount(a)) : ''}\nதேதி: ${fmtDate(a.createdAt)}\nநன்றி!`;
    window.desk.open(`https://wa.me/91${c?.mobile || ''}?text=${encodeURIComponent(msg)}`);
  };
}

export async function printReceipts(apps, { size = S().receiptSize, showFee = S().receiptShowFee, bulk = false, pdf = false, qrMap = {} } = {}) {
  if (!apps.length) return;
  const area = $('#print-area');
  const pageSize = bulk ? 'A4' : size;
  let pages = [];
  if (bulk) for (let i = 0; i < apps.length; i += 2) pages.push(html`<div class="pg a4 twoup">${receiptHTML(apps[i], { showFee, qrDataUrl: qrMap[apps[i].id] || '' })}${apps[i + 1] ? receiptHTML(apps[i + 1], { showFee, qrDataUrl: qrMap[apps[i + 1].id] || '' }) : ''}</div>`);
  else pages = apps.map((a) => html`<div class="pg ${pageSize.toLowerCase()}">${receiptHTML(a, { showFee, qrDataUrl: qrMap[a.id] || '' })}</div>`);
  area.innerHTML = String(html`${pages}`);
  const printCss = `@page { size: ${pageSize}; margin: 0; }`;
  if ('adoptedStyleSheets' in document && typeof CSSStyleSheet === 'function') {
    if (!printReceipts._sheet) {
      printReceipts._sheet = new CSSStyleSheet();
      document.adoptedStyleSheets = [...document.adoptedStyleSheets, printReceipts._sheet];
    }
    printReceipts._sheet.replaceSync(printCss);
  }
  document.body.classList.add('printing');
  try {
    if (pdf) { const p = await window.desk.printPdf({ name: `${apps[0].receiptNo}.pdf`, pageSize }); if (p) toast('PDF சேமிக்கப்பட்டது'); }
    else await window.desk.print();
  } finally {
    document.body.classList.remove('printing');
    area.innerHTML = '';
  }
}
