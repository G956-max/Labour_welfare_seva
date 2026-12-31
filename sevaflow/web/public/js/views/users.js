// Users: Admin creates Managers & Employees; Manager creates Employees.
// Exact same rich onboarding form for both: Name, Photo, 12-digit Aadhaar,
// Signature (draw on canvas or upload), Personal/Contact/Bank details, and Login credentials.
import { $, $$, html, raw, fmtDate, fmtDateTime, formData, initials, fmtBytes, fmtMB, compressImageTo50KB } from '../util.js';
import { role, can } from '../store.js';
import { icon, toast, openDrawer, closeDrawer, emptyState, field, select, clearFieldError, markFieldMissing, clearAllMissing, focusMissing } from '../ui.js';
import { go, refresh } from '../nav.js';

const ROLE_LABEL = { admin: 'Admin', manager: 'Manager', employee: 'Employee' };
const GENDER_LABEL = { M: 'ஆண் (Male)', F: 'பெண் (Female)', O: 'மற்றவை (Other)' };
const roleChip = (r) => html`<span class="role-chip role-${r}">${ROLE_LABEL[r]}</span>`;
const canManage = (actor, target) => (actor === 'admin' ? ['manager', 'employee'].includes(target) : actor === 'manager' && target === 'employee');
const maskAadhaar = (a) => {
  const d = String(a || '').replace(/\D/g, '');
  return d.length === 12 ? `XXXX XXXX ${d.slice(8)}` : '—';
};
const formatAadhaar = (a) => {
  const d = String(a || '').replace(/\D/g, '');
  return d.length === 12 ? `${d.slice(0, 4)} ${d.slice(4, 8)} ${d.slice(8)}` : (a || '—');
};
const DETAIL_KEYS = ['altMobile', 'email', 'guardian', 'district', 'taluk', 'pincode', 'qualification', 'joiningDate', 'bankName', 'accNo', 'ifsc', 'notes'];
const pickDetails = (v) => {
  const out = {};
  for (const k of DETAIL_KEYS) if (v[k] !== undefined) out[k] = v[k];
  return out;
};

function compressImage(file, maxW, maxH, mime = 'image/jpeg', quality = 0.84) {
  return new Promise((resolve, reject) => {
    if (!file) return reject(new Error('File தேர்வு செய்யவில்லை'));
    if (!/^image\/(png|jpeg|jpg|webp)$/i.test(file.type)) return reject(new Error('PNG, JPG அல்லது WebP image மட்டும் தேர்வு செய்யவும்'));
    if (file.size > 8 * 1024 * 1024) return reject(new Error('File அளவு 8MB-க்கு குறைவாக இருக்க வேண்டும்'));
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('File படிக்க முடியவில்லை'));
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => reject(new Error('Image திறக்க முடியவில்லை'));
      img.onload = () => {
        const scale = Math.min(1, maxW / img.width, maxH / img.height);
        const w = Math.max(1, Math.round(img.width * scale));
        const h = Math.max(1, Math.round(img.height * scale));
        const c = document.createElement('canvas');
        c.width = w; c.height = h;
        const ctx = c.getContext('2d');
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, w, h);
        ctx.drawImage(img, 0, 0, w, h);
        resolve(c.toDataURL(mime, quality));
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  });
}

function userAvatar(u, cls = '') {
  return u.photo
    ? html`<img class="u-av-img ${cls}" src="${u.photo}" alt="${u.name}">`
    : html`<span class="av ${cls}">${initials(u.name)}</span>`;
}

export async function render(el) {
  const me = window.desk.user;
  el.innerHTML = String(html`<div class="page-head"><div><h1>Users <span class="ta">பயனர்கள்</span></h1>
    <p class="muted">${me.role === 'admin' ? 'Admin: Manager மற்றும் Employee கணக்குகளை உருவாக்கலாம் (Name, Photo, Aadhaar, Signature & முழு விவரங்கள்).' : 'Manager: Employee கணக்குகளை உருவாக்கலாம் (Name, Photo, Aadhaar, Signature & முழு விவரங்கள்).'}</p></div>
    <div class="row gap">
      ${me.role === 'admin' ? html`<button class="btn" id="u-add-m">${icon('plus')} Manager</button>` : ''}
      <button class="btn primary" id="u-add-e">${icon('plus')} Employee</button></div></div>
    <div class="card" id="u-list"><p class="muted">ஏற்றுகிறது…</p></div>`);
  if ($('#u-add-m')) $('#u-add-m').onclick = () => userForm('manager');
  $('#u-add-e').onclick = () => userForm('employee');
  let users;
  try { users = (await window.desk.listUsers()).users; } catch (e) { $('#u-list').innerHTML = String(emptyState('ஏற்ற முடியவில்லை', e.message)); return; }
  const counts = { admin: 0, manager: 0, employee: 0 };
  users.forEach((u) => { if (u.active) counts[u.role]++; });
  $('#u-list').innerHTML = String(html`
    <div class="row gap mb">${Object.entries(counts).filter(([r]) => me.role === 'admin' || r === 'employee').map(([r, n]) => html`<span class="chip">${ROLE_LABEL[r]}: <b>${n}</b></span>`)}</div>
    <div class="tbl-scroll"><table class="grid"><thead><tr><th>பெயர்</th><th>Username</th><th>Aadhaar</th><th>Mobile</th><th>Photo / Sign</th><th>Role</th><th>உருவாக்கியவர்</th><th>நிலை</th><th></th></tr></thead><tbody>
    ${users.map((u) => html`<tr class="${u.active ? '' : 'inactive'}">
      <td><div class="who">${userAvatar(u)}<div>${can('analytics') ? html`<a href="#" class="u-name-link" data-chart="${u.name}"><b>${u.name}</b></a>` : html`<b>${u.name}</b>`}${u.id === me.id ? html` <small class="muted">(நீங்கள்)</small>` : ''}<small>${u.details?.qualification || (u.last_login ? 'Login: ' + fmtDateTime(u.last_login) : 'Login இல்லை')}</small></div></div></td>
      <td class="mono">${u.username}</td>
      <td class="mono muted">${maskAadhaar(u.aadhaar)}</td>
      <td class="mono muted">${u.mobile || '—'}</td>
      <td><div class="row gap"><span class="chip ${u.photo ? 'good' : ''}" title="Photo">${u.photo ? 'Photo ✓' : 'No Photo'}</span><span class="chip ${u.signature ? 'good' : ''}" title="Signature">${u.signature ? 'Sign ✓' : 'No Sign'}</span><span class="chip ${u.details?.aadhaarPhoto ? 'good' : ''}" title="Aadhaar Photo">${u.details?.aadhaarPhoto ? 'Aadhaar ✓' : 'No Aadhaar'}</span></div></td>
      <td>${roleChip(u.role)}</td><td class="muted">${u.created_by_name || '—'}</td>
      <td>${u.active ? html`<span class="chip good">Active</span>` : html`<span class="chip bad">முடக்கப்பட்டது</span>`}</td>
      <td class="end"><div class="row gap end">
        <button class="btn sm ghost" data-view="${u.id}" title="முழு விவரங்கள்">${icon('eye')} Profile</button>
        ${can('analytics') ? html`<button class="btn sm ghost" data-chart="${u.name}" title="Data analysis chart">${icon('chart')} Chart</button>` : ''}
        ${u.role === 'admin' ? html`<span class="chip" title="Admin password நிலையானது">🔒 Fixed</span>` : canManage(me.role, u.role) ? html`<button class="btn sm" data-edit="${u.id}">${icon('edit')} மாற்று</button>` : ''}
      </div></td></tr>`)}
    </tbody></table></div>`);
  $$('[data-view]').forEach((b) => { b.onclick = () => openProfile(users.find((u) => u.id === b.dataset.view), me); });
  $$('[data-edit]').forEach((b) => { b.onclick = () => editForm(users.find((u) => u.id === b.dataset.edit)); });
  $$('[data-chart]').forEach((b) => { b.onclick = (e) => { e.preventDefault(); go('analytics', { employee: b.dataset.chart }); }; });
}

function openProfile(u, me) {
  if (!u) return;
  const det = u.details || {};
  let showFull = false;
  const addrParts = [u.address, det.taluk, det.district, det.pincode].filter(Boolean).join(', ');
  const d = openDrawer(`${u.name} — ${ROLE_LABEL[u.role]}`, html`
    <div class="staff-prof-head">
      <div class="staff-prof-photo">${u.photo ? html`<img src="${u.photo}" alt="${u.name}">` : html`<span class="av lg">${initials(u.name)}</span>`}</div>
      <div class="grow">
        <h2>${u.name} ${roleChip(u.role)}</h2>
        <p class="mono muted">@${u.username}${u.active ? '' : ' · முடக்கப்பட்டது'}</p>
        <p class="muted">${det.joiningDate ? `சேர்ந்த தேதி: ${fmtDate(det.joiningDate)}` : `உருவாக்கியது: ${fmtDate(u.created_at)}`}</p>
      </div>
    </div>
    <div class="kv-grid mt">
      <div><span>Aadhaar</span><b class="mono" id="pf-aa">${maskAadhaar(u.aadhaar)}</b>${u.aadhaar ? html` <button type="button" class="link-btn" id="pf-aa-btn">காட்டு</button>` : ''}</div>
      <div><span>Mobile</span><b class="mono">${u.mobile || '—'}${det.altMobile ? ` / ${det.altMobile}` : ''}</b></div>
      <div><span>பிறந்த தேதி (DOB)</span><b>${u.dob ? fmtDate(u.dob) : '—'}</b></div>
      <div><span>பாலினம்</span><b>${GENDER_LABEL[u.gender] || '—'}</b></div>
      <div><span>தந்தை / கணவர் / பாதுகாவலர்</span><b>${det.guardian || '—'}</b></div>
      <div><span>Email</span><b>${det.email || '—'}</b></div>
      <div><span>கல்வித் தகுதி</span><b>${det.qualification || '—'}</b></div>
      <div><span>உருவாக்கியவர்</span><b>${u.created_by_name || '—'}</b></div>
      <div><span>கடைசி login</span><b>${u.last_login ? fmtDateTime(u.last_login) : 'இல்லை'}</b></div>
      <div><span>நிலை</span><b>${u.active ? 'Active' : 'முடக்கப்பட்டது'}</b></div>
    </div>
    ${addrParts ? html`<div class="note mb"><b>முகவரி:</b> ${addrParts}</div>` : ''}
    ${(det.bankName || det.accNo || det.ifsc) ? html`<div class="sec">வங்கி விவரம் · Bank</div>
      <div class="kv-grid mt">
        <div><span>Bank</span><b>${det.bankName || '—'}</b></div>
        <div><span>Account No</span><b class="mono">${det.accNo || '—'}</b></div>
        <div><span>IFSC</span><b class="mono">${det.ifsc || '—'}</b></div>
      </div>` : ''}
    ${det.notes ? html`<div class="sec">குறிப்பு</div><div class="note mt">${det.notes}</div>` : ''}
    <div class="sec mt">Aadhaar Photo</div>
    ${det.aadhaarPhoto ? html`<div class="staff-aadhaar-prev mt">
      <button type="button" class="doc-thumb lg" id="pf-aa-img-btn" title="பெரிதாகப் பார்க்க"><img src="${det.aadhaarPhoto}" alt="Aadhaar Photo"></button>
      <div class="doc-meta">
        <div class="doc-fname">${det.aadhaarPhotoName || 'aadhaar.jpg'}</div>
        <span class="doc-status ok">${det.aadhaarPhotoOrigBytes ? `அசல்: ${fmtMB(Number(det.aadhaarPhotoOrigBytes))} → ` : ''}${det.aadhaarPhotoBytes ? fmtBytes(Number(det.aadhaarPhotoBytes)) : '≤ 50 KB'} ✓</span>
        <div class="row gap">
          <button type="button" class="btn sm" id="pf-aa-view">${icon('eye')} View</button>
          <a class="btn sm" href="${det.aadhaarPhoto}" download="${String(u.name || 'staff').replace(/[^a-zA-Z0-9_-]+/g, '_').slice(0, 40) || 'staff'}-aadhaar.jpg">${icon('download')} Save</a>
        </div>
      </div>
    </div>` : html`<div class="sig-preview-lg mt"><span class="muted">Aadhaar photo சேர்க்கப்படவில்லை</span></div>`}
    <div class="sec mt">கையொப்பம் · Signature</div>
    <div class="sig-preview-lg mt">${u.signature ? html`<img src="${u.signature}" alt="Signature">` : html`<span class="muted">கையொப்பம் சேர்க்கப்படவில்லை</span>`}</div>
    <div class="form-foot mt">
      ${can('analytics') ? html`<button type="button" class="btn" id="pf-chart">${icon('chart')} Analytics Chart</button>` : ''}
      <span class="grow"></span>
      ${u.role !== 'admin' && canManage(me.role, u.role) ? html`<button type="button" class="btn primary" id="pf-edit">${icon('edit')} Edit</button>` : ''}
    </div>`, { wide: true });
  const aaBtn = $('#pf-aa-btn', d);
  if (aaBtn) aaBtn.onclick = () => {
    showFull = !showFull;
    $('#pf-aa', d).textContent = showFull ? formatAadhaar(u.aadhaar) : maskAadhaar(u.aadhaar);
    aaBtn.textContent = showFull ? 'மறை' : 'காட்டு';
  };
  if ($('#pf-chart', d)) $('#pf-chart', d).onclick = () => { closeDrawer(); go('analytics', { employee: u.name }); };
  if ($('#pf-edit', d)) $('#pf-edit', d).onclick = () => editForm(u);
  const showAaPhoto = () => openAadhaarPreview(`${u.name} — Aadhaar Photo`, det);
  if ($('#pf-aa-img-btn', d)) $('#pf-aa-img-btn', d).onclick = showAaPhoto;
  if ($('#pf-aa-view', d)) $('#pf-aa-view', d).onclick = showAaPhoto;
}

function openAadhaarPreview(title, det) {
  if (!det || !det.aadhaarPhoto) return;
  const m = $('#modal');
  const dlName = `${String(det.aadhaarPhotoName || 'aadhaar.jpg').replace(/\.[^.]+$/, '').replace(/[^a-zA-Z0-9_-]+/g, '_').slice(0, 40) || 'aadhaar'}.jpg`;
  m.innerHTML = String(html`<div class="modal-card doc-modal-card">
    <div class="row between mb-sm">
      <div><b>${title}</b><div class="muted">${det.aadhaarPhotoName || 'aadhaar.jpg'}${det.aadhaarPhotoBytes ? ` · ${fmtBytes(Number(det.aadhaarPhotoBytes))}` : ''}${det.aadhaarPhotoOrigBytes ? ` (அசல்: ${fmtMB(Number(det.aadhaarPhotoOrigBytes))})` : ''}</div></div>
      <button type="button" class="icon-btn" data-doc-close title="Close">${icon('x')}</button>
    </div>
    <div class="doc-modal-body"><img src="${det.aadhaarPhoto}" alt="${title}"></div>
    <div class="row end gap mt">
      <a class="btn" href="${det.aadhaarPhoto}" download="${dlName}">${icon('download')} Download</a>
      <button type="button" class="btn primary" data-doc-close>மூடு</button>
    </div>
  </div>`);
  m.classList.add('show');
  const done = () => { m.classList.remove('show'); m.innerHTML = ''; };
  $$('[data-doc-close]', m).forEach((b) => { b.onclick = done; });
  m.onclick = (e) => { if (e.target === m) done(); };
  m.onkeydown = (e) => { if (e.key === 'Escape') done(); };
}

function bindAadhaarDigits(form) {
  const inp = form.aadhaar;
  if (!inp) return;
  inp.oninput = () => { inp.value = inp.value.replace(/\D/g, '').slice(0, 12); };
}

function aadhaarInfoHtml(st) {
  if (!st.aadhaarPhoto) return html`<small class="muted">Aadhaar அட்டை photo — தானாக ≤ 50 KB ஆகும் (JPG/PNG/WebP)</small>`;
  const fname = st.aadhaarPhotoName || 'aadhaar.jpg';
  const orig = st.aadhaarPhotoOrigBytes ? fmtMB(Number(st.aadhaarPhotoOrigBytes)) : '';
  const comp = st.aadhaarPhotoBytes ? fmtBytes(Number(st.aadhaarPhotoBytes)) : '≤ 50 KB';
  return html`<div class="doc-fname" title="${fname}">${fname}</div>
    <div class="doc-sizes">${orig ? html`<span class="doc-orig">அசல்: <b>${orig}</b></span><span class="doc-arrow">→</span>` : ''}<span class="doc-status ok"><b>${comp}</b> (≤ 50 KB) ✓</span></div>`;
}

function mediaBlock(photo, signature, aadhaarDet = {}) {
  const aaSt = {
    aadhaarPhoto: aadhaarDet.aadhaarPhoto || '',
    aadhaarPhotoName: aadhaarDet.aadhaarPhotoName || '',
    aadhaarPhotoOrigBytes: aadhaarDet.aadhaarPhotoOrigBytes || '',
    aadhaarPhotoBytes: aadhaarDet.aadhaarPhotoBytes || '',
  };
  return html`
    <div class="media-grid">
      <div class="media-card">
        <span class="fld-lbl">புகைப்படம் · Photo</span>
        <div class="media-row">
          <div class="photo-prev" id="ph-prev">${photo ? html`<img src="${photo}" alt="Photo">` : html`<span class="muted">Photo</span>`}</div>
          <div class="media-btns">
            <label class="btn sm upload-btn"><span>${icon('plus')} Upload Photo</span><input type="file" id="ph-file" accept="image/png,image/jpeg,image/webp" hidden></label>
            <button type="button" class="btn sm ghost danger" id="ph-rm" ${raw(photo ? '' : 'hidden')}>நீக்கு</button>
            <small class="muted">JPG / PNG / WebP</small>
          </div>
        </div>
      </div>

      <div class="media-card">
        <span class="fld-lbl">கையொப்பம் · Signature</span>
        <div class="media-row">
          <div class="sig-prev" id="sg-prev">${signature ? html`<img src="${signature}" alt="Signature">` : html`<span class="muted">Signature</span>`}</div>
          <div class="media-btns">
            <button type="button" class="btn sm" id="sg-draw-btn">${icon('edit')} Draw Sign</button>
            <label class="btn sm upload-btn"><span>Upload Sign</span><input type="file" id="sg-file" accept="image/png,image/jpeg,image/webp" hidden></label>
            <button type="button" class="btn sm ghost danger" id="sg-rm" ${raw(signature ? '' : 'hidden')}>நீக்கு</button>
          </div>
        </div>
        <div class="sig-pad-wrap" id="sg-pad-wrap" hidden>
          <canvas id="sg-canvas" width="460" height="140"></canvas>
          <div class="row gap mt-sm">
            <button type="button" class="btn sm ghost" id="sg-clear">Clear</button>
            <span class="grow"></span>
            <button type="button" class="btn sm ghost" id="sg-cancel">Cancel</button>
            <button type="button" class="btn sm primary" id="sg-use">Save Signature</button>
          </div>
        </div>
      </div>

      <div class="media-card media-card-wide ${aaSt.aadhaarPhoto ? 'has-doc' : ''}" id="aa-card">
        <span class="fld-lbl">Aadhaar Photo (ஆதார் அட்டை புகைப்படம்)</span>
        <div class="doc-row">
          <button type="button" class="doc-thumb lg" id="aa-prev" title="Aadhaar Photo">
            ${aaSt.aadhaarPhoto ? html`<img src="${aaSt.aadhaarPhoto}" alt="Aadhaar Photo">` : html`<span class="muted">Aadhaar</span>`}
          </button>
          <div class="doc-meta">
            <div class="doc-info" id="aa-info">${aadhaarInfoHtml(aaSt)}</div>
            <div class="row gap doc-actions">
              <button type="button" class="btn sm ${aaSt.aadhaarPhoto ? '' : 'primary'}" id="aa-pick">${icon('plus')} ${aaSt.aadhaarPhoto ? 'Change Aadhaar' : 'Upload Aadhaar'}</button>
              <input type="file" class="sr-only" id="aa-file" accept="image/*,.jpg,.jpeg,.png,.webp,.bmp,.gif,.heic,.heif,.jfif" tabindex="-1">
              <button type="button" class="btn sm ghost danger" id="aa-rm" ${raw(aaSt.aadhaarPhoto ? '' : 'hidden')}>நீக்கு</button>
            </div>
          </div>
        </div>
      </div>
    </div>`;
}

function bindMedia(root, initial = {}) {
  const det = initial.details || {};
  const state = {
    photo: initial.photo || '',
    signature: initial.signature || '',
    aadhaarPhoto: det.aadhaarPhoto || '',
    aadhaarPhotoName: det.aadhaarPhotoName || '',
    aadhaarPhotoOrigBytes: det.aadhaarPhotoOrigBytes || '',
    aadhaarPhotoBytes: det.aadhaarPhotoBytes || '',
    busy: false,
  };
  const phPrev = $('#ph-prev', root);
  const phRm = $('#ph-rm', root);
  const sgPrev = $('#sg-prev', root);
  const sgRm = $('#sg-rm', root);
  const aaCard = $('#aa-card', root);
  const aaPrev = $('#aa-prev', root);
  const aaInfo = $('#aa-info', root);
  const aaPick = $('#aa-pick', root);
  const aaFile = $('#aa-file', root);
  const aaRm = $('#aa-rm', root);
  const drawWrap = $('#sg-pad-wrap', root);
  const canvas = $('#sg-canvas', root);
  const ctx = canvas.getContext('2d');

  const drawPhoto = () => {
    phPrev.innerHTML = state.photo ? String(html`<img src="${state.photo}" alt="Photo">`) : '<span class="muted">Photo</span>';
    phRm.hidden = !state.photo;
  };
  const drawSig = () => {
    sgPrev.innerHTML = state.signature ? String(html`<img src="${state.signature}" alt="Signature">`) : '<span class="muted">Signature</span>';
    sgRm.hidden = !state.signature;
  };
  const drawAadhaar = () => {
    if (aaCard) aaCard.classList.toggle('has-doc', !!state.aadhaarPhoto);
    if (aaPrev) aaPrev.innerHTML = state.aadhaarPhoto ? String(html`<img src="${state.aadhaarPhoto}" alt="Aadhaar Photo">`) : '<span class="muted">Aadhaar</span>';
    if (aaInfo) aaInfo.innerHTML = String(aadhaarInfoHtml(state));
    if (aaPick) {
      aaPick.className = `btn sm ${state.aadhaarPhoto ? '' : 'primary'}`;
      aaPick.innerHTML = String(html`${icon('plus')} ${state.aadhaarPhoto ? 'Change Aadhaar' : 'Upload Aadhaar'}`);
    }
    if (aaRm) aaRm.hidden = !state.aadhaarPhoto;
  };
  if (aaPick && aaFile) {
    const openPicker = () => { aaFile.value = ''; aaFile.click(); };
    aaPick.onclick = openPicker;
    aaPrev.onclick = () => { if (state.aadhaarPhoto) openAadhaarPreview('Aadhaar Photo', state); else openPicker(); };
    aaRm.onclick = () => {
      state.aadhaarPhoto = '';
      state.aadhaarPhotoName = '';
      state.aadhaarPhotoOrigBytes = '';
      state.aadhaarPhotoBytes = '';
      drawAadhaar();
    };
    aaFile.onchange = async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      state.busy = true;
      aaPick.disabled = true;
      aaInfo.innerHTML = String(html`<div class="doc-fname" title="${file.name}">${file.name}</div><span class="doc-status busy">அசல்: <b>${fmtMB(file.size)}</b> → 50 KB-க்குள் மாற்றுகிறது…</span>`);
      try {
        const res = await compressImageTo50KB(file);
        state.aadhaarPhoto = res.dataUrl;
        state.aadhaarPhotoName = res.originalName || res.name;
        state.aadhaarPhotoOrigBytes = String(res.originalBytes);
        state.aadhaarPhotoBytes = String(res.sizeBytes);
        drawAadhaar();
        toast(`Aadhaar Photo: ${fmtMB(res.originalBytes)} → ${fmtBytes(res.sizeBytes)} ✓`);
      } catch (err) {
        aaInfo.innerHTML = String(html`<div class="doc-fname" title="${file.name}">${file.name}</div><span class="doc-status err">${err.message || 'Upload தோல்வி'}</span>`);
        toast(err.message || 'Upload தோல்வி', 'err');
      } finally {
        state.busy = false;
        aaPick.disabled = false;
        e.target.value = '';
      }
    };
  }

  $('#ph-file', root).onchange = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      state.photo = await compressImage(file, 400, 400, 'image/jpeg', 0.84);
      drawPhoto();
      toast('Photo சேர்க்கப்பட்டது');
    } catch (err) { toast(err.message, 'err'); }
    e.target.value = '';
  };
  phRm.onclick = () => { state.photo = ''; drawPhoto(); };

  $('#sg-file', root).onchange = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      state.signature = await compressImage(file, 500, 180, 'image/png', 0.92);
      drawSig();
      drawWrap.hidden = true;
      toast('Signature சேர்க்கப்பட்டது');
    } catch (err) { toast(err.message, 'err'); }
    e.target.value = '';
  };
  sgRm.onclick = () => { state.signature = ''; drawSig(); };

  // Canvas signature pad (mouse + touch via pointer events)
  let drawing = false, hasInk = false;
  const resetCanvas = () => {
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.strokeStyle = '#112244';
    ctx.lineWidth = 2.4;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    hasInk = false;
  };
  const pt = (ev) => {
    const r = canvas.getBoundingClientRect();
    return { x: ((ev.clientX - r.left) / r.width) * canvas.width, y: ((ev.clientY - r.top) / r.height) * canvas.height };
  };
  canvas.addEventListener('pointerdown', (ev) => {
    drawing = true; hasInk = true;
    canvas.setPointerCapture?.(ev.pointerId);
    const p = pt(ev);
    ctx.beginPath(); ctx.moveTo(p.x, p.y); ctx.lineTo(p.x + 0.1, p.y + 0.1); ctx.stroke();
  });
  canvas.addEventListener('pointermove', (ev) => {
    if (!drawing) return;
    const p = pt(ev);
    ctx.lineTo(p.x, p.y); ctx.stroke();
  });
  const endDraw = () => { drawing = false; };
  canvas.addEventListener('pointerup', endDraw);
  canvas.addEventListener('pointercancel', endDraw);

  $('#sg-draw-btn', root).onclick = () => {
    drawWrap.hidden = !drawWrap.hidden;
    if (!drawWrap.hidden) resetCanvas();
  };
  $('#sg-clear', root).onclick = resetCanvas;
  $('#sg-cancel', root).onclick = () => { drawWrap.hidden = true; };
  $('#sg-use', root).onclick = () => {
    if (!hasInk) { toast('முதலில் கையொப்பமிடவும்', 'err'); return; }
    state.signature = canvas.toDataURL('image/png');
    drawSig();
    drawWrap.hidden = true;
    toast('Signature சேமிக்கப்பட்டது');
  };

  return state;
}

function detailsFields(u = {}) {
  const det = u.details || {};
  return html`
    <div class="sec">2 · தனிப்பட்ட &amp; தொடர்பு விவரம் (Personal Details)</div>
    <div class="cols2">
      ${field('Mobile எண்', 'mobile', u.mobile || '', { attrs: 'inputmode="numeric" maxlength="10"', placeholder: '9876543210' })}
      ${field('மாற்று Mobile', 'altMobile', det.altMobile || '', { attrs: 'inputmode="numeric" maxlength="10"' })}
    </div>
    <div class="cols2">
      ${field('பிறந்த தேதி / DOB', 'dob', u.dob || '', { type: 'date' })}
      ${select('பாலினம் / Gender', 'gender', [['', '— தேர்வு செய் —'], ['M', 'ஆண் (Male)'], ['F', 'பெண் (Female)'], ['O', 'மற்றவை (Other)']], u.gender || '')}
    </div>
    <div class="cols2">
      ${field('தந்தை / கணவர் / பாதுகாவலர்', 'guardian', det.guardian || '')}
      ${field('Email', 'email', det.email || '', { type: 'email', placeholder: 'name@example.com' })}
    </div>
    <label class="fld"><span>முகவரி / Full Address</span><textarea name="address" rows="2" placeholder="வீட்டு எண், தெரு, ஊர்…">${u.address || ''}</textarea></label>
    <div class="cols3">
      ${field('Taluk', 'taluk', det.taluk || '')}
      ${field('District', 'district', det.district || '')}
      ${field('Pincode', 'pincode', det.pincode || '', { attrs: 'inputmode="numeric" maxlength="6"' })}
    </div>
    <div class="cols2">
      ${field('கல்வித் தகுதி / Qualification', 'qualification', det.qualification || '', { placeholder: 'e.g. B.Com, 12th, Diploma' })}
      ${field('சேர்ந்த தேதி / Joining Date', 'joiningDate', det.joiningDate || '', { type: 'date' })}
    </div>
    <div class="sec">3 · வங்கி விவரம் · Bank (விருப்பம்)</div>
    <div class="cols3">
      ${field('Bank Name', 'bankName', det.bankName || '')}
      ${field('Account No', 'accNo', det.accNo || '', { attrs: 'inputmode="numeric"' })}
      ${field('IFSC', 'ifsc', det.ifsc || '')}
    </div>
    <label class="fld"><span>குறிப்பு / Notes</span><textarea name="notes" rows="2">${det.notes || ''}</textarea></label>`;
}

function userForm(r) {
  const d = openDrawer(`புதிய ${ROLE_LABEL[r]}`, html`<form class="form" id="u-form" autocomplete="off" novalidate>
    <div class="sec">1 · அடையாளம், Photo, Aadhaar Photo &amp; Signature</div>
    <div class="cols2">
      ${field('பெயர் / Full name', 'name', '', { required: true, attrs: 'autofocus' })}
      ${field('Aadhaar எண் (12 இலக்கம்)', 'aadhaar', '', { required: true, attrs: 'inputmode="numeric" maxlength="12" pattern="\\d{12}" autocomplete="off"', placeholder: '123456789012' })}
    </div>
    ${mediaBlock('', '', {})}
    ${detailsFields({})}

    <div class="sec">4 · Login கணக்கு</div>
    ${field('Username (login-க்கு)', 'username', '', { required: true, attrs: 'pattern="[a-zA-Z0-9._\\-]{3,32}" autocomplete="off"', hint: '3–32 எழுத்து: a-z, 0-9, . _ -' })}
    <div class="cols2">
      ${field('Password', 'password', '', { type: 'password', required: true, attrs: 'minlength="12" autocomplete="new-password"', hint: 'குறைந்தது 12 எழுத்துகள் (A-Z, a-z, 0-9)' })}
      ${field('Password மீண்டும்', 'password2', '', { type: 'password', required: true, attrs: 'minlength="12" autocomplete="new-password"' })}
    </div>
    <div class="note">${r === 'manager'
      ? 'Manager: தினசரி வேலை, Cash Book, Reports, Employee கணக்குகளை உருவாக்கலாம் (இதே Photo + Aadhaar + Signature form-உடன்). Settings மாற்ற முடியாது.'
      : 'Employee: Customers, Applications, Camp Queue, Reminders, Enquiries. நீக்க, Cash Book, Reports, Staff Analytics, Settings அனுமதி இல்லை.'}</div>
    <div id="u-form-err"></div>
    <div class="form-foot"><button type="button" class="btn ghost" data-cancel>ரத்து</button><button class="btn primary">உருவாக்கு</button></div></form>`, { wide: true });
  const form = $('#u-form', d);
  bindAadhaarDigits(form);
  const media = bindMedia(form);
  form.addEventListener('input', (e) => { if (e.target && e.target.name) clearFieldError(e.target); });
  form.addEventListener('change', (e) => { if (e.target && e.target.name) clearFieldError(e.target); });
  form.querySelector('[data-cancel]').onclick = closeDrawer;
  form.onsubmit = async (e) => {
    e.preventDefault();
    clearAllMissing(form);
    const errBox = $('#u-form-err', d);
    if (errBox) errBox.innerHTML = '';
    if (media.busy) { toast('Aadhaar photo 50 KB-ஆக மாற்றப்பட்டு வருகிறது — காத்திருக்கவும்', 'err'); return; }
    const v = formData(form);
    const missing = [];
    const addU = (name, label, msg) => { markFieldMissing(form.elements[name], msg); missing.push(label); return form.elements[name]; };
    let firstEl = null;
    const track = (el) => { if (!firstEl) firstEl = el; };
    if (!v.name) track(addU('name', 'பெயர்', 'பெயர் கட்டாயம் நிரப்பவும்'));
    if (!/^\d{12}$/.test(v.aadhaar || '')) track(addU('aadhaar', 'Aadhaar', '12 இலக்க Aadhaar எண் தேவை'));
    if (!/^[a-zA-Z0-9._-]{3,32}$/.test(v.username || '')) track(addU('username', 'Username', '3–32 எழுத்துகள் (a-z, 0-9, . _ -)'));
    if (!v.password || v.password.length < 12 || !/[a-z]/.test(v.password) || !/[A-Z]/.test(v.password) || !/\d/.test(v.password)) {
      track(addU('password', 'Password', 'குறைந்தது 12 எழுத்து (A-Z, a-z, 0-9)'));
    }
    if (!v.password2 || v.password !== v.password2) track(addU('password2', 'Password மீண்டும்', 'இரண்டு password-உம் ஒன்றாக இருக்க வேண்டும்'));
    if (missing.length) {
      if (errBox) errBox.innerHTML = String(html`<div class="missing-summary"><b>⚠ ${missing.length} இடங்கள் நிரப்பப்படவில்லை / தவறாக உள்ளன</b> — சிவப்பு நிறத்தில் highlight செய்யப்பட்டுள்ளது.<small>${missing.join(', ')}</small></div>`);
      toast(`${missing.length} இடங்களை நிரப்பவும் (சிவப்பு highlight)`, 'err');
      focusMissing(firstEl);
      return;
    }
    const details = {
      ...pickDetails(v),
      ...(media.aadhaarPhoto ? {
        aadhaarPhoto: media.aadhaarPhoto,
        aadhaarPhotoName: media.aadhaarPhotoName,
        aadhaarPhotoOrigBytes: media.aadhaarPhotoOrigBytes,
        aadhaarPhotoBytes: media.aadhaarPhotoBytes,
      } : {}),
    };
    try {
      await window.desk.createUser({
        name: v.name,
        aadhaar: v.aadhaar,
        mobile: v.mobile,
        dob: v.dob,
        gender: v.gender,
        address: v.address,
        photo: media.photo || null,
        signature: media.signature || null,
        details,
        username: v.username,
        password: v.password,
        role: r,
      });
      await window.desk.refreshStaff();
      closeDrawer(); toast(`${ROLE_LABEL[r]} "${v.username}" உருவாக்கப்பட்டது`); refresh();
    } catch (err) { toast(err.message, 'err'); }
  };
}

function editForm(u) {
  const d = openDrawer(`${u.name} — ${ROLE_LABEL[u.role]}`, html`<form class="form" id="ue-form" autocomplete="off" novalidate>
    <div class="fld"><span>Username</span><code class="mono">${u.username}</code></div>
    <div class="sec">1 · அடையாளம், Photo, Aadhaar Photo &amp; Signature</div>
    <div class="cols2">
      ${field('பெயர்', 'name', u.name, { required: true })}
      ${field('Aadhaar எண் (12 இலக்கம்)', 'aadhaar', u.aadhaar || '', { attrs: 'inputmode="numeric" maxlength="12" pattern="\\d{12}" autocomplete="off"', placeholder: '123456789012' })}
    </div>
    ${mediaBlock(u.photo || '', u.signature || '', u.details || {})}
    ${detailsFields(u)}
    <div class="sec">4 · கணக்கு / Password</div>
    ${field('புதிய password (மாற்ற மட்டும்)', 'password', '', { type: 'password', attrs: 'minlength="12" autocomplete="new-password"', hint: 'காலியாக விட்டால் மாறாது. குறைந்தது 12 எழுத்துகள் (A-Z, a-z, 0-9).' })}
    <label class="check-row"><input type="checkbox" name="active" ${u.active ? 'checked' : ''}> கணக்கு Active (எடுத்தால் login செய்ய முடியாது)</label>
    <div id="ue-form-err"></div>
    <div class="form-foot"><button type="button" class="btn ghost" data-cancel>ரத்து</button><button class="btn primary">சேமி</button></div></form>`, { wide: true });
  const form = $('#ue-form', d);
  bindAadhaarDigits(form);
  const media = bindMedia(form, { photo: u.photo || '', signature: u.signature || '', details: u.details || {} });
  form.addEventListener('input', (e) => { if (e.target && e.target.name) clearFieldError(e.target); });
  form.addEventListener('change', (e) => { if (e.target && e.target.name) clearFieldError(e.target); });
  form.querySelector('[data-cancel]').onclick = closeDrawer;
  form.onsubmit = async (e) => {
    e.preventDefault();
    clearAllMissing(form);
    const errBox = $('#ue-form-err', d);
    if (errBox) errBox.innerHTML = '';
    if (media.busy) { toast('Aadhaar photo 50 KB-ஆக மாற்றப்பட்டு வருகிறது — காத்திருக்கவும்', 'err'); return; }
    const v = formData(form);
    const missing = [];
    let firstEl = null;
    if (!v.name) { markFieldMissing(form.elements.name, 'பெயர் கட்டாயம் நிரப்பவும்'); missing.push('பெயர்'); firstEl = form.elements.name; }
    if (v.aadhaar && !/^\d{12}$/.test(v.aadhaar)) { markFieldMissing(form.elements.aadhaar, '12 இலக்க Aadhaar எண் தேவை'); missing.push('Aadhaar'); firstEl = firstEl || form.elements.aadhaar; }
    if (v.password && (v.password.length < 12 || !/[a-z]/.test(v.password) || !/[A-Z]/.test(v.password) || !/\d/.test(v.password))) {
      markFieldMissing(form.elements.password, 'குறைந்தது 12 எழுத்து (A-Z, a-z, 0-9)'); missing.push('Password'); firstEl = firstEl || form.elements.password;
    }
    if (missing.length) {
      if (errBox) errBox.innerHTML = String(html`<div class="missing-summary"><b>⚠ ${missing.length} இடங்கள் தவறாக / காலியாக உள்ளன</b> — சிவப்பு நிறத்தில் highlight செய்யப்பட்டுள்ளது.<small>${missing.join(', ')}</small></div>`);
      toast(`${missing.length} இடங்களை சரிபார்க்கவும் (சிவப்பு highlight)`, 'err');
      focusMissing(firstEl);
      return;
    }
    const details = {
      ...pickDetails(v),
      ...(media.aadhaarPhoto ? {
        aadhaarPhoto: media.aadhaarPhoto,
        aadhaarPhotoName: media.aadhaarPhotoName,
        aadhaarPhotoOrigBytes: media.aadhaarPhotoOrigBytes,
        aadhaarPhotoBytes: media.aadhaarPhotoBytes,
      } : {}),
    };
    const patch = {
      name: v.name,
      aadhaar: v.aadhaar,
      mobile: v.mobile,
      dob: v.dob,
      gender: v.gender,
      address: v.address,
      photo: media.photo || null,
      signature: media.signature || null,
      details,
      active: v.active,
    };
    if (v.password) patch.password = v.password;
    try { await window.desk.updateUser(u.id, patch); await window.desk.refreshStaff(); closeDrawer(); toast('சேமிக்கப்பட்டது'); refresh(); }
    catch (err) { toast(err.message, 'err'); }
  };
}

export function openMyAccount() {
  const me = window.desk.user;
  const locked = me.role === 'admin' || me.passwordLocked;
  const d = openDrawer('என் கணக்கு', html`<div class="kv-grid"><div><span>பெயர்</span><b>${me.name}</b></div><div><span>Username</span><b class="mono">${me.username}</b></div><div><span>Role</span><b>${roleChip(me.role)}</b></div></div>
    ${locked
      ? html`<div class="note warn">🔒 Admin password நிலையானது (fixed standard password) — இதை யாரும் மாற்ற முடியாது.</div>
        <div class="form-foot mt"><button type="button" class="btn primary" id="pw-logout">Logout</button></div>`
      : html`<form class="form" id="pw-form" autocomplete="off"><div class="sec">Password மாற்று</div>
        ${field('தற்போதைய password', 'current', '', { type: 'password', required: true, attrs: 'autocomplete="current-password"' })}
        ${field('புதிய password', 'next', '', { type: 'password', required: true, attrs: 'minlength="12" autocomplete="new-password"', hint: 'குறைந்தது 12 எழுத்துகள் (A-Z, a-z, 0-9)' })}
        ${field('புதிய password மீண்டும்', 'next2', '', { type: 'password', required: true, attrs: 'minlength="12" autocomplete="new-password"' })}
        <div class="form-foot"><button type="button" class="btn ghost" id="pw-logout">Logout</button><span class="grow"></span><button class="btn primary">Password மாற்று</button></div></form>`}`);
  $('#pw-logout', d).onclick = () => window.desk.logout();
  const pwForm = $('#pw-form', d);
  if (pwForm) pwForm.onsubmit = async (e) => {
    e.preventDefault();
    const v = formData(e.target);
    if (v.next !== v.next2) { toast('இரண்டு password-உம் ஒன்றாக இல்லை', 'err'); return; }
    try { await window.desk.changePassword(v.current, v.next); closeDrawer(); toast('Password மாற்றப்பட்டது'); }
    catch (err) { toast(err.message, 'err'); }
  };
}
export { role };
