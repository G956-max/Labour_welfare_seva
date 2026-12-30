import { $, $$, html, raw, fmtDate, fmtDateTime, ageFrom, initials, maskMobile, copyText, formData, debounce, uid, money, fmtBytes, compressImageTo50KB } from '../util.js';
import {
  store, S, getCustomer, saveCustomer, deleteCustomer, searchCustomers, findByMobile, addNote, persist,
  academicYear, ayLabel, currentStd, stdLabel, cardState, suggestionsFor, memberRuleCheck, workerCheck, RELATIONS, addManualReminder, can,
} from '../store.js';
import { icon, pill, toast, openDrawer, closeDrawer, confirmBox, emptyState, field, select } from '../ui.js';
import { go, refresh } from '../nav.js';
import { openAppForm, openAppDetail } from './applications.js';

let listQuery = '';
let listFilter = 'all';
let detailTab = 'family';

// ---------------- list ----------------
export function renderList(el) {
  el.innerHTML = String(html`
    <div class="page-head">
      <div><h1>Customers <span class="ta">வாடிக்கையாளர்கள்</span></h1><p class="muted">${store.data.customers.length} பதிவுகள்</p></div>
      <div class="row gap"><button class="btn" id="exp-csv">${icon('download')} CSV</button><button class="btn primary" id="add-cust">${icon('plus')} புதிய Customer <kbd>F2</kbd></button></div>
    </div>
    <div class="toolbar">
      <div class="search-inline">${icon('search')}<input id="cust-q" placeholder="பெயர் / mobile / card no / Aadhaar / குடும்ப உறுப்பினர்" value="${listQuery}"></div>
      <div class="seg" id="cust-filter">
        ${[['all', 'அனைத்தும்'], ['card', 'Card உள்ளவர்'], ['expiring', 'Card expiry'], ['students', 'மாணவர் உள்ள குடும்பம்']].map(([v, t]) => html`<button data-v="${v}" class="${listFilter === v ? 'on' : ''}">${t}</button>`)}
      </div>
    </div>
    <div id="cust-table"></div>`);
  const drawTable = () => {
    let rows = searchCustomers(listQuery, 500);
    if (listFilter === 'card') rows = rows.filter((c) => c.cardNo);
    if (listFilter === 'expiring') rows = rows.filter((c) => { const s = cardState(c); return c.cardNo && s.days != null && s.days <= S().renewWindowDays; });
    if (listFilter === 'students') rows = rows.filter((c) => (c.family || []).some((m) => currentStd(m) != null));
    $('#cust-table').innerHTML = rows.length ? String(html`
      <table class="grid clickable">
        <thead><tr><th>பெயர்</th><th>Mobile</th><th>Welfare card</th><th>குடும்பம்</th><th>விண்ணப்பம்</th><th>சேர்த்த நாள்</th></tr></thead>
        <tbody>${rows.map((c) => {
          const cs = cardState(c);
          const apps = store.data.applications.filter((a) => a.customerId === c.id).length;
          return html`<tr data-id="${c.id}">
            <td><div class="who"><span class="av">${initials(c.name)}</span><div><b>${c.name}</b><small>${c.district || c.address || ''}</small></div></div></td>
            <td class="mono">${c.mobile}</td>
            <td>${c.cardNo ? html`<span class="chip ${cs.cls}">${c.cardNo}</span>` : html`<span class="muted">—</span>`}</td>
            <td>${(c.family || []).length}</td><td>${apps}</td><td class="muted">${fmtDate(c.createdAt)}</td></tr>`;
        })}</tbody></table>`) : String(emptyState('Customer இல்லை', listQuery ? 'தேடலுக்கு பொருந்தவில்லை' : 'F2 அழுத்தி முதல் customer-ஐ சேர்க்கவும்'));
    $$('#cust-table tr[data-id]').forEach((tr) => { tr.onclick = () => go('customer', tr.dataset.id); });
  };
  drawTable();
  $('#cust-q').oninput = debounce((e) => { listQuery = e.target.value; drawTable(); }, 100);
  $$('#cust-filter button').forEach((b) => { b.onclick = () => { listFilter = b.dataset.v; $$('#cust-filter button').forEach((x) => x.classList.toggle('on', x === b)); drawTable(); }; });
  $('#add-cust').onclick = () => openCustomerForm();
  $('#exp-csv').onclick = exportCSV;
}

async function exportCSV() {
  const { toCSV } = await import('../util.js');
  const rows = [['Name', 'Mobile', 'Alt Mobile', 'Gender', 'DOB', 'Aadhaar', 'Card No', 'Card Reg', 'Card Expiry', 'Address', 'District', 'Taluk', 'Bank', 'Account', 'IFSC', 'Family']];
  store.data.customers.forEach((c) => rows.push([c.name, c.mobile, c.altMobile, c.gender, c.dob, c.aadhaar, c.cardNo, c.cardRegDate, c.cardExpiry, c.address, c.district, c.taluk, c.bankName, c.accNo, c.ifsc,
    (c.family || []).map((m) => `${m.name} (${m.relation})`).join('; ')]));
  const p = await window.desk.saveText('customers.csv', toCSV(rows), 'csv');
  if (p) toast('CSV சேமிக்கப்பட்டது');
}

// ---------------- form ----------------
const REQUIRED_CUSTOMER_FIELDS = [
  ['name', 'பெயர் / Name'],
  ['mobile', 'Mobile'],
  ['altMobile', 'மாற்று Mobile'],
  ['gender', 'பாலினம் / Gender'],
  ['dob', 'பிறந்த தேதி / DOB'],
  ['aadhaar', 'Aadhaar'],
  ['occupation', 'தொழில் / Occupation'],
  ['guardian', 'தந்தை/கணவர் பெயர்'],
  ['address', 'முகவரி / Address'],
  ['district', 'மாவட்டம் / District'],
  ['taluk', 'வட்டம் / Taluk'],
  ['village', 'கிராமம் / Village'],
  ['pincode', 'Pincode'],
  ['rationNo', 'Ration card'],
  ['cardNo', 'Card / Reg No'],
  ['cardRegDate', 'பதிவு தேதி'],
  ['cardExpiry', 'Valid till / Expiry'],
  ['bankName', 'Bank name'],
  ['bankBranch', 'Branch'],
  ['accNo', 'Account No'],
  ['ifsc', 'IFSC'],
];

const CUSTOMER_DOCS = [
  ['aadhaar', 'Aadhaar Card', 'ஆதார் அட்டை'],
  ['rationCard', 'Ration Card', 'ரேஷன் அட்டை'],
  ['welfareCard', 'Welfare Card', 'நலவாரிய அட்டை'],
  ['passbook', 'Bank Passbook', 'வங்கி புத்தகம்'],
];

function openDocPreview(title, docObj, customerName, key) {
  if (!docObj || !docObj.dataUrl) return;
  const m = $('#modal');
  const safeName = String(customerName || 'customer').replace(/[^a-zA-Z0-9_-]+/g, '_').slice(0, 40) || 'customer';
  const dlName = `${safeName}-${key}.jpg`;
  m.innerHTML = String(html`<div class="modal-card doc-modal-card">
    <div class="row between mb-sm">
      <div><b>${title}</b><div class="muted">${docObj.width && docObj.height ? `${docObj.width}×${docObj.height} · ` : ''}${fmtBytes(docObj.sizeBytes)}${docObj.originalBytes ? ` (அசல்: ${fmtBytes(docObj.originalBytes)})` : ''}</div></div>
      <button type="button" class="icon-btn" data-doc-close title="Close">${icon('x')}</button>
    </div>
    <div class="doc-modal-body"><img src="${docObj.dataUrl}" alt="${title}"></div>
    <div class="row end gap mt">
      <a class="btn" href="${docObj.dataUrl}" download="${dlName}">${icon('download')} Download (${fmtBytes(docObj.sizeBytes)})</a>
      <button type="button" class="btn primary" data-doc-close>மூடு</button>
    </div>
  </div>`);
  m.classList.add('show');
  const done = () => { m.classList.remove('show'); m.innerHTML = ''; };
  $$('[data-doc-close]', m).forEach((b) => { b.onclick = done; });
  m.onclick = (e) => { if (e.target === m) done(); };
  m.onkeydown = (e) => { if (e.key === 'Escape') done(); };
}

function docSizeLabel(docObj) {
  if (!docObj || !docObj.sizeBytes) return '';
  if (docObj.originalBytes && docObj.originalBytes > docObj.sizeBytes) {
    return `${fmtBytes(docObj.originalBytes)} → ${fmtBytes(docObj.sizeBytes)} ✓`;
  }
  return `${fmtBytes(docObj.sizeBytes)} ✓`;
}

export function openCustomerForm(prefill = {}, onSaved) {
  const c = prefill.id ? getCustomer(prefill.id) : prefill;
  const isNew = !c.id;
  const req = isNew;
  const docsState = {};
  for (const [k] of CUSTOMER_DOCS) {
    if (c.documents && c.documents[k] && c.documents[k].dataUrl) {
      docsState[k] = { ...c.documents[k] };
    }
  }
  const compressing = new Set();
  const d = openDrawer(isNew ? 'புதிய Customer' : `Edit — ${c.name}`, html`
    <form id="cust-form" class="form">
      ${isNew ? html`<div class="note">புதிய Customer உருவாக்க கீழே உள்ள அனைத்து (<b class="req">*</b>) விவரங்களும் 4 ஆவணங்களும் கட்டாயம் சேர்க்க வேண்டும். எவ்வளவு MB photo upload செய்தாலும் தானாக <b>50 KB-க்குள்</b> மாற்றப்படும்.</div>` : ''}
      <div class="sec">அடிப்படை விவரம் · Basic</div>
      <div class="cols2">
        ${field('பெயர் / Name', 'name', c.name, { required: true, attrs: 'autofocus' })}
        ${field('Mobile', 'mobile', c.mobile, { required: true, attrs: 'inputmode="numeric" maxlength="10" pattern="[0-9]{10}"', hint: '10 இலக்க எண்' })}
        ${field('மாற்று Mobile', 'altMobile', c.altMobile, { required: req, attrs: 'inputmode="numeric" maxlength="10" pattern="[0-9]{10}"', hint: '10 இலக்க எண்' })}
        ${select('பாலினம் / Gender', 'gender', [['', '— தேர்வு செய்யவும் —'], ['M', 'ஆண் / Male'], ['F', 'பெண் / Female'], ['T', 'Transgender']], c.gender, { required: req })}
        ${field('பிறந்த தேதி / DOB', 'dob', c.dob, { type: 'date', required: req })}
        ${field('Aadhaar', 'aadhaar', c.aadhaar, { required: req, attrs: 'inputmode="numeric" maxlength="12" pattern="[0-9]{12}"', hint: '12 இலக்க எண்' })}
        ${field('தொழில் / Occupation', 'occupation', c.occupation, { required: req })}
        ${field('தந்தை/கணவர் பெயர்', 'guardian', c.guardian, { required: req })}
      </div>
      <div class="sec">முகவரி · Address</div>
      <label class="fld"><span>முகவரி${req ? raw('<b class="req">*</b>') : ''}</span><textarea name="address" rows="2" ${raw(req ? 'required' : '')}>${c.address || ''}</textarea></label>
      <div class="cols3">
        ${field('மாவட்டம் / District', 'district', c.district, { required: req })}
        ${field('வட்டம் / Taluk', 'taluk', c.taluk, { required: req })}
        ${field('கிராமம் / Village', 'village', c.village, { required: req })}
        ${field('Pincode', 'pincode', c.pincode, { required: req, attrs: 'inputmode="numeric" maxlength="6" pattern="[0-9]{6}"', hint: '6 இலக்க எண்' })}
        ${field('Ration card', 'rationNo', c.rationNo, { required: req })}
      </div>
      <div class="sec">நலவாரிய அட்டை · Welfare card</div>
      <div class="cols3">
        ${field('Card / Reg No', 'cardNo', c.cardNo, { required: req })}
        ${field('பதிவு தேதி', 'cardRegDate', c.cardRegDate, { type: 'date', required: req })}
        ${field('Valid till / Expiry', 'cardExpiry', c.cardExpiry, { type: 'date', required: req })}
      </div>
      <div class="sec">வங்கி · Bank</div>
      <div class="cols2">
        ${field('Bank name', 'bankName', c.bankName, { required: req })}
        ${field('Branch', 'bankBranch', c.bankBranch, { required: req })}
        ${field('Account No', 'accNo', c.accNo, { required: req, attrs: 'inputmode="numeric" minlength="9" maxlength="18" pattern="[0-9]{9,18}"', hint: '9–18 இலக்க எண்' })}
        ${field('IFSC', 'ifsc', c.ifsc, { required: req, attrs: 'maxlength="11" pattern="[A-Za-z]{4}0[A-Za-z0-9]{6}" style="text-transform:uppercase"', hint: 'உதா: UBIN0576077' })}
      </div>
      <div class="sec">ஆவணங்கள் · Documents <small class="muted">(தானாக 50 KB-க்குள் மாற்றப்படும்)</small></div>
      <div class="doc-grid">
        ${CUSTOMER_DOCS.map(([k, en, ta]) => {
          const cur = docsState[k];
          return html`<div class="doc-card ${cur ? 'has-doc' : ''}" data-doc-card="${k}">
            <div class="doc-card-head">
              <b>${en}${req ? raw('<b class="req">*</b>') : ''}</b>
              <small class="muted">${ta}</small>
            </div>
            <div class="doc-row">
              <button type="button" class="doc-thumb" data-doc-prev="${k}" title="${cur ? 'பெரிதாகப் பார்க்க' : en}">
                ${cur ? html`<img src="${cur.dataUrl}" alt="${en}">` : html`<span class="muted">No File</span>`}
              </button>
              <div class="doc-meta">
                <span class="doc-status ${cur ? 'ok' : ''}" data-doc-status="${k}">${cur ? docSizeLabel(cur) : 'JPG / PNG / WebP → max 50 KB'}</span>
                <div class="row gap">
                  <label class="btn sm upload-btn"><span>${icon('plus')} ${cur ? 'Change' : 'Upload'}</span><input type="file" data-doc-input="${k}" accept="image/jpeg,image/png,image/webp" hidden></label>
                  <button type="button" class="btn sm ghost danger" data-doc-rm="${k}" ${raw(cur ? '' : 'hidden')}>நீக்கு</button>
                </div>
              </div>
            </div>
          </div>`;
        })}
      </div>
      <div id="cust-form-err"></div>
      <div id="dup-warn"></div>
      <div class="form-foot"><button type="button" class="btn ghost" data-cancel>ரத்து</button><button class="btn primary">சேமி <kbd>Ctrl+Enter</kbd></button></div>
    </form>`, { wide: true });
  const form = $('#cust-form', d);
  const mob = form.elements.mobile;
  const errBox = $('#cust-form-err', d);
  const showErr = (msg, el) => {
    errBox.innerHTML = String(html`<div class="note warn">${msg}</div>`);
    toast(msg, 'err');
    if (el && el.focus) el.focus();
  };
  for (const numKey of ['altMobile', 'aadhaar', 'pincode', 'accNo']) {
    const inp = form.elements[numKey];
    if (inp) inp.addEventListener('input', () => { inp.value = inp.value.replace(/\D/g, ''); });
  }
  const ifscInp = form.elements.ifsc;
  if (ifscInp) ifscInp.addEventListener('input', () => { ifscInp.value = ifscInp.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 11); });
  mob.oninput = () => {
    mob.value = mob.value.replace(/\D/g, '');
    const ex = findByMobile(mob.value);
    $('#dup-warn').innerHTML = ex && ex.id !== c.id && mob.value.length === 10
      ? String(html`<div class="note warn">இந்த mobile ஏற்கனவே <a href="#" data-open="${ex.id}">${ex.name}</a>-க்கு உள்ளது.</div>`) : '';
    const a = $('#dup-warn a'); if (a) a.onclick = (e) => { e.preventDefault(); go('customer', a.dataset.open); };
  };
  form.onkeydown = (e) => { if (e.ctrlKey && e.key === 'Enter') form.requestSubmit(); };
  form.querySelector('[data-cancel]').onclick = closeDrawer;

  const paintDocCard = (k, en) => {
    const card = form.querySelector(`[data-doc-card="${k}"]`);
    const prev = form.querySelector(`[data-doc-prev="${k}"]`);
    const st = form.querySelector(`[data-doc-status="${k}"]`);
    const rm = form.querySelector(`[data-doc-rm="${k}"]`);
    const lbl = form.querySelector(`[data-doc-input="${k}"]`)?.previousElementSibling;
    const cur = docsState[k];
    card.classList.toggle('has-doc', !!cur);
    prev.innerHTML = cur ? String(html`<img src="${cur.dataUrl}" alt="${en}">`) : '<span class="muted">No File</span>';
    prev.title = cur ? 'பெரிதாகப் பார்க்க' : en;
    st.className = `doc-status ${cur ? 'ok' : ''}`;
    st.textContent = cur ? docSizeLabel(cur) : 'JPG / PNG / WebP → max 50 KB';
    rm.hidden = !cur;
    if (lbl) lbl.innerHTML = String(html`${icon('plus')} ${cur ? 'Change' : 'Upload'}`);
  };

  for (const [k, en, ta] of CUSTOMER_DOCS) {
    const inp = form.querySelector(`[data-doc-input="${k}"]`);
    const rm = form.querySelector(`[data-doc-rm="${k}"]`);
    const prev = form.querySelector(`[data-doc-prev="${k}"]`);
    const st = form.querySelector(`[data-doc-status="${k}"]`);

    prev.onclick = () => {
      if (docsState[k]) openDocPreview(`${en} (${ta})`, docsState[k], form.elements.name.value || c.name, k);
      else inp.click();
    };
    rm.onclick = () => {
      delete docsState[k];
      inp.value = '';
      paintDocCard(k, en);
    };
    inp.onchange = async () => {
      const file = inp.files && inp.files[0];
      if (!file) return;
      compressing.add(k);
      st.className = 'doc-status busy';
      st.textContent = `${fmtBytes(file.size)} → 50 KB ஆக மாற்றுகிறது…`;
      try {
        const res = await compressImageTo50KB(file);
        docsState[k] = res;
        paintDocCard(k, en);
        toast(`${en}: ${fmtBytes(res.originalBytes)} → ${fmtBytes(res.sizeBytes)} ✓`);
      } catch (err) {
        st.className = 'doc-status err';
        st.textContent = err.message || 'Upload தோல்வி';
        toast(err.message || 'Upload தோல்வி', 'err');
      } finally {
        compressing.delete(k);
        inp.value = '';
      }
    };
  }

  form.onsubmit = (e) => {
    e.preventDefault();
    errBox.innerHTML = '';
    if (compressing.size) {
      showErr('Photo 50 KB-ஆக மாற்றப்பட்டு வருகிறது — 1 விநாடி காத்திருக்கவும்.');
      return;
    }
    const v = formData(form);
    v.ifsc = (v.ifsc || '').trim().toUpperCase();
    for (const k of ['mobile', 'altMobile', 'aadhaar', 'pincode', 'accNo']) {
      if (v[k] !== undefined) v[k] = String(v[k] || '').replace(/\D/g, '');
    }
    if (isNew) {
      for (const [k, label] of REQUIRED_CUSTOMER_FIELDS) {
        if (!String(v[k] || '').trim()) {
          showErr(`${label} கட்டாயம் நிரப்ப வேண்டும்.`, form.elements[k]);
          return;
        }
      }
      if (!/^[0-9]{10}$/.test(v.mobile)) { showErr('Mobile 10 இலக்க எண்ணாக இருக்க வேண்டும்.', form.elements.mobile); return; }
      if (!/^[0-9]{10}$/.test(v.altMobile)) { showErr('மாற்று Mobile 10 இலக்க எண்ணாக இருக்க வேண்டும்.', form.elements.altMobile); return; }
      if (!['M', 'F', 'T'].includes(v.gender)) { showErr('பாலினம் தேர்வு செய்யவும்.', form.elements.gender); return; }
      if (!/^[0-9]{12}$/.test(v.aadhaar)) { showErr('Aadhaar 12 இலக்க எண்ணாக இருக்க வேண்டும்.', form.elements.aadhaar); return; }
      if (!/^[0-9]{6}$/.test(v.pincode)) { showErr('Pincode 6 இலக்க எண்ணாக இருக்க வேண்டும்.', form.elements.pincode); return; }
      if (!/^[0-9]{9,18}$/.test(v.accNo)) { showErr('Account No 9–18 இலக்க எண்ணாக இருக்க வேண்டும்.', form.elements.accNo); return; }
      if (!/^[A-Z]{4}0[A-Z0-9]{6}$/.test(v.ifsc)) { showErr('IFSC Code வடிவம் தவறு (உதா: UBIN0576077).', form.elements.ifsc); return; }
      if (v.cardExpiry < v.cardRegDate) { showErr('Expiry தேதி பதிவு தேதிக்குப் பிறகு இருக்க வேண்டும்.', form.elements.cardExpiry); return; }
      for (const [k, en, ta] of CUSTOMER_DOCS) {
        if (!docsState[k] || !docsState[k].dataUrl) {
          showErr(`${en} (${ta}) photo கட்டாயம் upload செய்ய வேண்டும்.`, form.querySelector(`[data-doc-prev="${k}"]`));
          return;
        }
      }
    }
    const payloadDocs = { ...docsState };
    const saved = saveCustomer({ ...(isNew ? {} : { id: c.id }), ...v, documents: payloadDocs });
    closeDrawer();
    toast(isNew ? 'Customer சேர்க்கப்பட்டது' : 'மாற்றங்கள் சேமிக்கப்பட்டது');
    if (onSaved) onSaved(saved);
    else if (isNew) { detailTab = 'family'; go('customer', saved.id); }
    else refresh();
  };
}

// ---------------- family member form ----------------
function stdOptions() {
  const o = [['', 'படிக்கவில்லை / NA'], ['0', 'LKG/UKG']];
  for (let i = 1; i <= 12; i++) o.push([String(i), `${i} std`]);
  for (let i = 1; i <= 5; i++) o.push([String(12 + i), `College yr ${i}`]);
  return o;
}
export function openMemberForm(customerId, memberId) {
  const c = getCustomer(customerId);
  const m = (c.family || []).find((x) => x.id === memberId) || {};
  const ay = academicYear();
  const cur = m.id ? currentStd(m) : '';
  const d = openDrawer(m.id ? `Edit — ${m.name}` : 'குடும்ப உறுப்பினர் சேர்', html`
    <form id="mem-form" class="form">
      <div class="cols2">
        ${field('பெயர் / Name', 'name', m.name, { required: true, attrs: 'autofocus' })}
        ${select('உறவு / Relation', 'relation', RELATIONS, m.relation || 'Son')}
        ${select('பாலினம்', 'gender', [['M', 'ஆண் / Male'], ['F', 'பெண் / Female'], ['T', 'Transgender']], m.gender || 'M')}
        ${field('பிறந்த தேதி / DOB', 'dob', m.dob, { type: 'date' })}
        ${field('Aadhaar', 'aadhaar', m.aadhaar, { attrs: 'inputmode="numeric" maxlength="12"' })}
        ${select('திருமண நிலை', 'marital', [['', '—'], ['Unmarried', 'திருமணமாகாதவர்'], ['Married', 'திருமணமானவர்']], m.marital)}
      </div>
      <div class="sec">${icon('grad')} படிப்பு · Education <small class="muted">(AY ${ayLabel(ay)})</small></div>
      <div class="cols2">
        ${select('இப்போது படிக்கும் வகுப்பு', 'std', stdOptions(), cur == null ? '' : String(cur))}
        ${field('பள்ளி / கல்லூரி', 'school', m.school)}
        ${field('Course / Group', 'course', m.course, { placeholder: 'e.g. B.Sc, Diploma' })}
        ${field('EMIS / Roll No', 'emis', m.emis)}
      </div>
      <p class="hint">வகுப்பு ஒவ்வொரு கல்வியாண்டும் (June) தானாக உயரும். Claim-க்கு தகுதி வந்ததும் Reminders-ல் வரும்.</p>
      <div class="form-foot">
        ${m.id ? html`<button type="button" class="btn danger ghost" data-del>${icon('trash')} நீக்கு</button>` : ''}
        <span class="grow"></span>
        <button type="button" class="btn ghost" data-cancel>ரத்து</button><button class="btn primary">சேமி</button></div>
    </form>`);
  const form = $('#mem-form', d);
  form.querySelector('[data-cancel]').onclick = closeDrawer;
  const del = form.querySelector('[data-del]');
  if (del) del.onclick = async () => {
    if (!(await confirmBox(`${m.name}-ஐ நீக்கவா?`, { ok: 'நீக்கு', danger: true }))) return;
    c.family = c.family.filter((x) => x.id !== m.id); persist(); closeDrawer(); refresh();
  };
  form.onsubmit = (e) => {
    e.preventDefault();
    const v = formData(form);
    const rec = { ...m, ...v, studying: v.std !== '', stdYear: ay };
    if (!rec.id) { rec.id = uid(); c.family = c.family || []; c.family.push(rec); }
    else c.family = c.family.map((x) => (x.id === rec.id ? rec : x));
    persist(); closeDrawer(); toast('சேமிக்கப்பட்டது'); refresh();
  };
}

// ---------------- detail ----------------
export function renderDetail(el, id) {
  const c = getCustomer(id);
  if (!c) { el.innerHTML = String(emptyState('Customer கிடைக்கவில்லை')); return; }
  const cs = cardState(c);
  const apps = store.data.applications.filter((a) => a.customerId === c.id);
  const sugg = suggestionsFor(c);
  const age = ageFrom(c.dob);

  const docCount = CUSTOMER_DOCS.filter(([k]) => c.documents && c.documents[k] && c.documents[k].dataUrl).length;
  el.innerHTML = String(html`
    <div class="crumbs"><a href="#" id="to-list">Customers</a> / ${c.name}</div>
    <div class="profile-head">
      <span class="av lg">${initials(c.name)}</span>
      <div class="ph-main">
        <h1>${c.name} ${c.gender ? html`<small class="muted">${c.gender === 'F' ? 'பெண்' : c.gender === 'M' ? 'ஆண்' : 'TG'}${age != null ? ' · ' + age + ' வயது' : ''}</small>` : ''}</h1>
        <div class="ph-meta">
          <span class="mono">${icon('phone')} ${c.mobile}</span>
          ${c.cardNo ? html`<span class="chip ${cs.cls}">${c.cardNo} · ${cs.label}</span>` : html`<span class="chip muted">Welfare card இல்லை</span>`}
          ${c.district ? html`<span class="muted">${c.taluk ? c.taluk + ', ' : ''}${c.district}</span>` : ''}
        </div>
      </div>
      <div class="ph-actions">
        <button class="btn primary" id="d-newapp">${icon('plus')} Application</button>
        <button class="btn" id="d-wa" title="WhatsApp">${icon('wa')}</button>
        <button class="btn" id="d-rem" title="Reminder சேர்">${icon('bell')}</button>
        <button class="btn" id="d-edit">${icon('edit')} Edit</button>
        ${can('delete') ? html`<button class="btn ghost danger" id="d-del" title="நீக்கு">${icon('trash')}</button>` : ''}
      </div>
    </div>

    <div class="detail-grid">
      <div class="detail-main">
        <div class="tabs" id="d-tabs">
          ${[['family', `குடும்பம் (${(c.family || []).length})`], ['docs', `ஆவணங்கள் (${docCount}/4)`], ['apps', `விண்ணப்பங்கள் (${apps.length})`], ['eligibility', 'தகுதி'], ['notes', `குறிப்புகள் (${(c.notes || []).length})`]].map(([k, t]) => html`<button data-t="${k}" class="${detailTab === k ? 'on' : ''}">${t}</button>`)}
        </div>
        <div id="d-tab-body" class="card"></div>
      </div>
      <aside class="detail-side">
        ${sugg.length ? html`<div class="card side-card">
          <h3>${icon('check')} பரிந்துரை · Suggested</h3>
          ${sugg.map((s, i) => html`<div class="sugg ${s.warn ? 'warn' : ''}"><div><b>${s.service}</b><small>${s.who} · ${s.why}</small></div><button class="btn sm" data-sugg="${i}">Apply</button></div>`)}
        </div>` : ''}
        <div class="card side-card">
          <h3>${icon('copy')} Quick copy <small class="muted">portal-ல் paste செய்ய</small></h3>
          <div id="qc"></div>
          <button class="btn sm block" id="qc-all">${icon('copy')} அனைத்தையும் text ஆக copy</button>
        </div>
      </aside>
    </div>`);

  $('#to-list').onclick = (e) => { e.preventDefault(); go('customers'); };
  $('#d-edit').onclick = () => openCustomerForm({ id: c.id });
  $('#d-newapp').onclick = () => openAppForm({ customerId: c.id });
  $('#d-wa').onclick = () => window.desk.open(`https://wa.me/91${c.mobile}`);
  $('#d-rem').onclick = () => openReminderForm(c.id);
  if ($('#d-del')) $('#d-del').onclick = async () => {
    if (!(await confirmBox(`${c.name} மற்றும் அவரது ${apps.length} விண்ணப்பங்களையும் நிரந்தரமாக நீக்கவா?`, { ok: 'நீக்கு', danger: true }))) return;
    deleteCustomer(c.id); toast('நீக்கப்பட்டது'); go('customers');
  };
  $$('[data-sugg]').forEach((b) => { b.onclick = () => { const s = sugg[+b.dataset.sugg]; openAppForm({ customerId: c.id, memberId: s.memberId || '', service: s.service }); }; });
  $$('#d-tabs button').forEach((b) => { b.onclick = () => { detailTab = b.dataset.t; $$('#d-tabs button').forEach((x) => x.classList.toggle('on', x === b)); drawTab(c, apps); }; });
  drawTab(c, apps);
  drawQuickCopy(c);
}

function quickFields(c) {
  return [
    ['பெயர்', c.name], ['Mobile', c.mobile], ['Alt mobile', c.altMobile], ['DOB', c.dob ? c.dob.split('-').reverse().join('/') : ''],
    ['Aadhaar', c.aadhaar], ['தந்தை/கணவர்', c.guardian], ['Card No', c.cardNo], ['Ration', c.rationNo],
    ['முகவரி', c.address], ['District', c.district], ['Taluk', c.taluk], ['Village', c.village], ['Pincode', c.pincode],
    ['Bank', c.bankName], ['Branch', c.bankBranch], ['Account', c.accNo], ['IFSC', c.ifsc],
  ].filter(([, v]) => v);
}
function drawQuickCopy(c) {
  const f = quickFields(c);
  $('#qc').innerHTML = f.length ? String(html`${f.map(([k, v], i) => html`<button class="qc-row" data-i="${i}" title="Click to copy"><span>${k}</span><b>${v}</b>${icon('copy')}</button>`)}`) : '<p class="muted">விவரங்கள் இல்லை</p>';
  $$('#qc .qc-row').forEach((b) => {
    b.onclick = async () => { await copyText(f[+b.dataset.i][1]); b.classList.add('copied'); setTimeout(() => b.classList.remove('copied'), 700); toast(`${f[+b.dataset.i][0]} copied`); };
  });
  $('#qc-all').onclick = async () => {
    const fam = (c.family || []).map((m) => `${m.relation}: ${m.name}${m.dob ? ' (' + m.dob + ')' : ''}`).join('\n');
    await copyText(f.map(([k, v]) => `${k}: ${v}`).join('\n') + (fam ? '\n--\n' + fam : ''));
    toast('அனைத்து விவரங்களும் copy ஆனது');
  };
}

function drawTab(c, apps) {
  const body = $('#d-tab-body');
  if (detailTab === 'family') {
    const fam = c.family || [];
    body.innerHTML = String(html`
      <div class="row between"><h3>குடும்ப உறுப்பினர்கள்</h3><button class="btn sm" id="add-mem">${icon('plus')} உறுப்பினர்</button></div>
      ${fam.length ? html`<table class="grid clickable"><thead><tr><th>பெயர்</th><th>உறவு</th><th>வயது</th><th>இப்போது வகுப்பு</th><th>பள்ளி/கல்லூரி</th></tr></thead><tbody>
        ${fam.map((m) => { const st = currentStd(m); const a = ageFrom(m.dob); return html`<tr data-m="${m.id}">
          <td><b>${m.name}</b> <small class="muted">${m.gender === 'F' ? '♀' : m.gender === 'M' ? '♂' : ''}</small></td><td>${m.relation}</td><td>${a ?? '—'}</td>
          <td>${st != null ? html`<span class="chip edu">${stdLabel(st)}</span>` : html`<span class="muted">—</span>`}</td><td class="muted">${m.school || ''}</td></tr>`; })}
      </tbody></table>` : emptyState('உறுப்பினர் இல்லை', 'குழந்தைகளின் படிப்பு விவரம் சேர்த்தால் education claim reminder தானாக வரும்')}`);
    $('#add-mem').onclick = () => openMemberForm(c.id);
    $$('tr[data-m]', body).forEach((tr) => { tr.onclick = () => openMemberForm(c.id, tr.dataset.m); });
  } else if (detailTab === 'docs') {
    const docs = c.documents || {};
    body.innerHTML = String(html`
      <div class="row between mb-sm"><h3>ஆவணங்கள் · Documents <small class="muted">(அனைத்தும் ≤ 50 KB)</small></h3><button class="btn sm" id="tab-edit-docs">${icon('edit')} Upload / Change</button></div>
      <div class="doc-grid">
        ${CUSTOMER_DOCS.map(([k, en, ta]) => {
          const cur = docs[k] && docs[k].dataUrl ? docs[k] : null;
          const safeName = String(c.name || 'customer').replace(/[^a-zA-Z0-9_-]+/g, '_').slice(0, 40) || 'customer';
          return html`<div class="doc-card ${cur ? 'has-doc' : ''}">
            <div class="doc-card-head"><b>${en}</b><small class="muted">${ta}</small></div>
            <div class="doc-row">
              <button type="button" class="doc-thumb" ${raw(cur ? `data-view-doc="${k}"` : 'disabled')}>
                ${cur ? html`<img src="${cur.dataUrl}" alt="${en}">` : html`<span class="muted">—</span>`}
              </button>
              <div class="doc-meta">
                <span class="doc-status ${cur ? 'ok' : ''}">${cur ? docSizeLabel(cur) : 'சேர்க்கப்படவில்லை'}</span>
                ${cur ? html`<div class="row gap">
                  <button type="button" class="btn sm" data-view-doc="${k}">${icon('eye')} View</button>
                  <a class="btn sm" href="${cur.dataUrl}" download="${safeName}-${k}.jpg">${icon('download')} Save</a>
                </div>` : ''}
              </div>
            </div>
          </div>`;
        })}
      </div>`);
    $('#tab-edit-docs', body).onclick = () => openCustomerForm({ id: c.id });
    $$('[data-view-doc]', body).forEach((b) => {
      const k = b.dataset.viewDoc;
      const meta = CUSTOMER_DOCS.find(([id]) => id === k);
      b.onclick = () => openDocPreview(`${meta[1]} (${meta[2]})`, docs[k], c.name, k);
    });
  } else if (detailTab === 'apps') {
    body.innerHTML = String(html`
      <div class="row between"><h3>விண்ணப்பங்கள்</h3><button class="btn sm" id="tab-newapp">${icon('plus')} Application</button></div>
      ${apps.length ? html`<table class="grid clickable"><thead><tr><th>Receipt</th><th>Service</th><th>பயனாளி</th><th>Ack No</th><th>கட்டணம்</th><th>நிலை</th><th>தேதி</th></tr></thead><tbody>
      ${apps.map((a) => { const m = (c.family || []).find((x) => x.id === a.memberId); return html`<tr data-a="${a.id}"><td class="mono">${a.receiptNo}</td><td>${a.service}</td><td>${m ? m.name : 'சுயம்'}</td><td class="mono">${a.ackNo || '—'}</td><td>${money(a.fee)}</td><td>${pill(a.status)}</td><td class="muted">${fmtDate(a.createdAt)}</td></tr>`; })}
      </tbody></table>` : emptyState('விண்ணப்பம் இல்லை')}`);
    $('#tab-newapp').onclick = () => openAppForm({ customerId: c.id });
    $$('tr[data-a]', body).forEach((tr) => { tr.onclick = () => openAppDetail(tr.dataset.a); });
  } else if (detailTab === 'eligibility') {
    body.innerHTML = String(eligibilityBlock(c));
  } else {
    body.innerHTML = String(html`
      <form id="note-form" class="row gap"><input name="t" placeholder="Staff-க்கு மட்டும் தெரியும் குறிப்பு…" class="grow" autocomplete="off"><button class="btn primary">சேர்</button></form>
      <div class="notes">${(c.notes || []).map((n) => html`<div class="note-item"><p>${n.text}</p><small class="muted">${n.by || ''} · ${fmtDateTime(n.at)}</small></div>`)}</div>`);
    $('#note-form').onsubmit = (e) => { e.preventDefault(); const t = e.target.t.value.trim(); if (!t) return; addNote(c.id, t); refresh(); };
  }
}

export function eligibilityBlock(c) {
  const ay = academicYear();
  const w = workerCheck(c);
  const kids = (c.family || []).filter((m) => currentStd(m) != null);
  return html`
    <h3>பதிவாளர் நிலை · Worker</h3>
    <div class="checks">${w.map((x) => html`<div class="check ${x.ok === true ? 'ok' : x.ok === false ? 'bad' : 'unk'}"><span>${x.ok === true ? '✓' : x.ok === false ? '✕' : '?'}</span><b>${x.label}</b><small>${x.detail}</small></div>`)}</div>
    <h3 class="mt">கல்வி உதவித்தொகை · AY ${ayLabel(ay)}</h3>
    ${kids.length ? html`<table class="grid"><thead><tr><th>மாணவர்</th><th>வகுப்பு</th>${S().claimRules.map((r) => html`<th class="rule-h">${r.service.replace('Education Claim ', '')}</th>`)}</tr></thead><tbody>
      ${kids.map((m) => html`<tr><td><b>${m.name}</b> <small class="muted">${m.gender === 'F' ? '♀' : '♂'}</small></td><td>${stdLabel(currentStd(m))}</td>
        ${S().claimRules.map((r) => { const k = memberRuleCheck(c, m, r, ay); const t = k.claimed ? 'இந்த ஆண்டு apply செய்யப்பட்டது' : k.reasons.concat(k.cardIssue || []).join(' · ') || 'தகுதி உண்டு';
          return html`<td title="${t}">${k.eligible ? html`<span class="verdict ok">Eligible</span>` : k.claimed ? html`<span class="verdict done">Applied</span>` : k.ruleMatch ? html`<span class="verdict warn">Card ⚠</span>` : html`<span class="verdict no">—</span>`}</td>`; })}
      </tr>`)}</tbody></table>
      <p class="hint">Cell மேல் mouse வைத்தால் காரணம் தெரியும். விதிகளை Settings → Claim rules-ல் மாற்றலாம்.</p>`
    : html`<p class="muted">படிக்கும் உறுப்பினர் யாரும் பதிவு செய்யப்படவில்லை.</p>`}`;
}

export function openReminderForm(customerId) {
  const d = openDrawer('Reminder சேர்', html`<form class="form" id="rem-form">
    ${field('என்ன? / What', 'text', '', { required: true, attrs: 'autofocus', placeholder: 'e.g. Income certificate collect' })}
    <div class="cols2">${field('தேதி / Due date', 'date', '', { type: 'date', required: true })}${field('நேரம் / Time (விருப்பம்)', 'time', '', { type: 'time', hint: 'அந்த நேரத்தில் pop-up வரும்' })}</div>
    ${customerId ? '' : html`<label class="fld"><span>Customer (விருப்பம்)</span><input id="rem-cust" placeholder="Mobile / பெயர்" autocomplete="off"><input type="hidden" name="customerId"><div id="rem-cres" class="pick-res"></div></label>`}
    <div class="form-foot"><button class="btn primary">சேர்</button></div></form>`);
  const rc = $('#rem-cust', d);
  if (rc) rc.oninput = () => {
    const res = rc.value.trim() ? searchCustomers(rc.value, 5) : [];
    $('#rem-cres').innerHTML = String(html`${res.map((x) => html`<button type="button" data-id="${x.id}"><b>${x.name}</b> <small>${x.mobile}</small></button>`)}`);
    $$('#rem-cres button').forEach((b) => { b.onclick = () => { $('#rem-form').customerId.value = b.dataset.id; rc.value = getCustomer(b.dataset.id).name; $('#rem-cres').innerHTML = ''; }; });
  };
  $('#rem-form', d).onsubmit = (e) => {
    e.preventDefault();
    const v = formData(e.target);
    addManualReminder({ ...v, customerId: customerId || v.customerId || '' });
    closeDrawer(); toast('Reminder சேர்க்கப்பட்டது'); refresh();
  };
}
export { maskMobile };
