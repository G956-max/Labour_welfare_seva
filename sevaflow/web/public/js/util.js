// Small DOM + date helpers shared by all views.

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export const esc = (v) => (v == null ? '' : String(v)).replace(/[&<>"']/g, (c) => ESC[c]);

const RAW_MARK = Symbol.for('lws.raw');
class Raw { constructor(s) { this.s = s; this[RAW_MARK] = true; } toString() { return this.s; } }
export const raw = (s) => new Raw(s);

// Tagged template: escapes interpolations unless wrapped with raw(); arrays are joined.
export function html(strings, ...vals) {
  let out = '';
  strings.forEach((s, i) => {
    out += s;
    if (i < vals.length) out += fmtVal(vals[i]);
  });
  return raw(out);
}
function fmtVal(v) {
  if (v && v[RAW_MARK]) return v.s;
  if (Array.isArray(v)) return v.map(fmtVal).join('');
  if (v === false || v == null) return '';
  return esc(v);
}

export const uid = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 7);

// ---- dates (all stored as ISO yyyy-mm-dd or full ISO timestamps) ----
export const todayISO = () => toISO(new Date());
export function toISO(d) {
  const z = new Date(d.getTime() - d.getTimezoneOffset() * 60000);
  return z.toISOString().slice(0, 10);
}
export function localDateOf(s) {
  if (!s) return '';
  if (typeof s === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
  const d = parseDate(s);
  return d ? toISO(d) : String(s).slice(0, 10);
}
export const MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
export function parseDate(s) {
  if (!s) return null;
  const d = new Date(s.length === 10 ? s + 'T00:00:00' : s);
  return isNaN(d) ? null : d;
}
export function fmtDate(s) {
  const d = parseDate(s);
  if (!d) return '—';
  return d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
}
export function fmtDateTime(s) {
  const d = parseDate(s);
  if (!d) return '—';
  return d.toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
}
export function daysBetween(a, b) {
  const da = parseDate(a), db = parseDate(b);
  if (!da || !db) return null;
  return Math.round((db.setHours(0, 0, 0, 0) - da.setHours(0, 0, 0, 0)) / 86400000);
}
export function addMonths(iso, n) {
  const d = parseDate(iso);
  if (!d) return null;
  d.setMonth(d.getMonth() + Number(n));
  return toISO(d);
}
export function ageFrom(dob, at = todayISO()) {
  const d = parseDate(dob), t = parseDate(at);
  if (!d || !t) return null;
  let a = t.getFullYear() - d.getFullYear();
  if (t.getMonth() < d.getMonth() || (t.getMonth() === d.getMonth() && t.getDate() < d.getDate())) a--;
  return a;
}
export function relDays(iso) {
  const n = daysBetween(todayISO(), iso);
  if (n == null) return '';
  if (n === 0) return 'இன்று';
  if (n === 1) return 'நாளை';
  if (n === -1) return 'நேற்று';
  return n > 0 ? `${n} நாளில்` : `${-n} நாள் முன்`;
}

// Date-range presets for filters
export function rangeFor(preset, from, to) {
  const t = new Date();
  const iso = toISO;
  switch (preset) {
    case 'today': return [iso(t), iso(t)];
    case 'week': { const s = new Date(t); s.setDate(t.getDate() - ((t.getDay() + 6) % 7)); return [iso(s), iso(t)]; }
    case 'month': return [iso(new Date(t.getFullYear(), t.getMonth(), 1)), iso(t)];
    case 'year': return [iso(new Date(t.getFullYear(), 0, 1)), iso(t)];
    case 'custom': return [from || '0000-01-01', to || '9999-12-31'];
    default: return ['0000-01-01', '9999-12-31'];
  }
}

export const money = (n) => '₹' + (Number(n) || 0).toLocaleString('en-IN');
export const maskMobile = (m) => (m && m.length >= 10 ? m.slice(0, 2) + '•••••' + m.slice(-3) : m || '');
export const initials = (name) => (name || '?').trim().split(/\s+/).map((p) => p[0]).slice(0, 2).join('').toUpperCase();

export function debounce(fn, ms = 150) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch (_) { return false; }
}

export function neutralizeCsvCell(c) {
  const s = c == null ? '' : String(c);
  if (s && /^[=+\-@\t\r]/.test(s)) return "'" + s;
  return s;
}

export function applyInlineMetrics(root = document) {
  root.querySelectorAll('[data-w]').forEach((el) => { el.style.width = `${el.dataset.w}%`; });
  root.querySelectorAll('[data-h]').forEach((el) => { el.style.height = `${el.dataset.h}%`; });
  root.querySelectorAll('[data-fill]').forEach((el) => { el.style.fill = el.dataset.fill; });
}

export function toCSV(rows) {
  return rows.map((r) => r.map((c) => {
    const s = neutralizeCsvCell(c);
    return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }).join(',')).join('\r\n');
}

export function formData(form) {
  const o = {};
  for (const el of form.elements) {
    if (!el.name) continue;
    if (el.type === 'checkbox') o[el.name] = el.checked;
    else o[el.name] = el.value.trim();
  }
  return o;
}

// ---- document image compression (auto-shrinks any photo strictly <= 50 KB JPEG) ----
export const DOC_MAX_BYTES = 50 * 1024; // 50 KB binary limit
export const DOC_MAX_INPUT_BYTES = 100 * 1024 * 1024; // Accept large camera / scanned photos up to 100 MB
const DOC_EXT_RE = /\.(jpe?g|png|webp|bmp|gif|heic|heif|jfif|tiff?)$/i;

export function fmtBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${n} B`;
}

export function fmtMB(bytes) {
  const n = Number(bytes) || 0;
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(2)} MB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB (${(n / 1024).toFixed(1)} KB)`;
}

function canvasToBlob(canvas, type, quality) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error('Photo-வை compress செய்ய முடியவில்லை.'));
    }, type, quality);
  });
}

function blobToDataUrl(blob) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onerror = () => reject(new Error('Image-ஐ படிக்க முடியவில்லை.'));
    r.onload = () => resolve(String(r.result || ''));
    r.readAsDataURL(blob);
  });
}

function dataUrlByteLength(dataUrl) {
  const idx = dataUrl.indexOf(',');
  if (idx < 0) return 0;
  const b64 = dataUrl.slice(idx + 1);
  const pad = b64.endsWith('==') ? 2 : b64.endsWith('=') ? 1 : 0;
  return Math.max(0, Math.floor((b64.length * 3) / 4) - pad);
}

async function decodeImageSource(file) {
  if (typeof createImageBitmap === 'function') {
    try {
      const bmp = await createImageBitmap(file, { imageOrientation: 'from-image' });
      return { src: bmp, w: bmp.width, h: bmp.height, close: () => bmp.close && bmp.close() };
    } catch (_) { /* fall back to HTMLImageElement */ }
  }
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((resolve, reject) => {
      const im = new Image();
      im.onload = () => resolve(im);
      im.onerror = () => reject(new Error('Image-ஐ திறக்க முடியவில்லை. JPG / PNG / WebP photo தேர்வு செய்யவும்.'));
      im.src = url;
    });
    return {
      src: img,
      w: img.naturalWidth || img.width,
      h: img.naturalHeight || img.height,
      close: () => URL.revokeObjectURL(url),
    };
  } catch (err) {
    URL.revokeObjectURL(url);
    throw err;
  }
}

export async function compressImageTo50KB(file, maxBytes = DOC_MAX_BYTES) {
  if (!file) throw new Error('File தேர்வு செய்யவில்லை.');
  const mime = String(file.type || '');
  const fname = String(file.name || 'document.jpg');
  // Accept any image/* MIME or image extension (handles blank file.type on Android/WhatsApp/Windows)
  if (mime && !/^image\//i.test(mime) && !DOC_EXT_RE.test(fname)) {
    throw new Error('Image photo மட்டும் upload செய்யவும் (JPG / PNG / WebP).');
  }
  if (!mime && !DOC_EXT_RE.test(fname)) {
    throw new Error('Image photo மட்டும் upload செய்யவும் (JPG / PNG / WebP).');
  }
  if (file.size > DOC_MAX_INPUT_BYTES) {
    throw new Error('Photo அளவு 100 MB-க்கு குறைவாக இருக்க வேண்டும்.');
  }
  const decoded = await decodeImageSource(file);
  try {
    const srcW = Math.max(1, decoded.w);
    const srcH = Math.max(1, decoded.h);
    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d');
    const dims = [1600, 1400, 1200, 1024, 880, 760, 640, 520, 420, 340, 260, 200, 160];
    let bestBlob = null;
    let bestW = srcW;
    let bestH = srcH;

    for (const maxDim of dims) {
      const scale = Math.min(1, maxDim / Math.max(srcW, srcH));
      const w = Math.max(1, Math.round(srcW * scale));
      const h = Math.max(1, Math.round(srcH * scale));
      canvas.width = w;
      canvas.height = h;
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(0, 0, w, h);
      ctx.drawImage(decoded.src, 0, 0, w, h);

      const lowQ = maxDim >= 640 ? 0.25 : 0.10;
      const minBlob = await canvasToBlob(canvas, 'image/jpeg', lowQ);
      if (minBlob.size > maxBytes) {
        bestBlob = minBlob;
        bestW = w;
        bestH = h;
        continue;
      }

      let lo = lowQ;
      let hi = 0.90;
      let fitBlob = minBlob;
      for (let i = 0; i < 7; i++) {
        const mid = (lo + hi) / 2;
        const b = await canvasToBlob(canvas, 'image/jpeg', mid);
        if (b.size <= maxBytes) {
          fitBlob = b;
          lo = mid;
        } else {
          hi = mid;
        }
      }
      bestBlob = fitBlob;
      bestW = w;
      bestH = h;
      break;
    }

    if (!bestBlob || bestBlob.size > maxBytes) {
      throw new Error('இந்த photo-வை 50 KB-க்குள் compress செய்ய முடியவில்லை. வேறு தெளிவான image முயற்சிக்கவும்.');
    }
    const dataUrl = await blobToDataUrl(bestBlob);
    const actualBytes = dataUrlByteLength(dataUrl);
    if (!actualBytes || actualBytes > maxBytes) {
      throw new Error('Compressed photo 50 KB-க்கு மேல் உள்ளது. மீண்டும் முயற்சிக்கவும்.');
    }
    const origName = fname.slice(0, 120);
    const safeBase = fname.replace(/\.[^.]+$/, '').replace(/[^a-zA-Z0-9_-]+/g, '_').slice(0, 48) || 'document';
    return {
      dataUrl,
      originalName: origName,
      name: `${safeBase}.jpg`,
      type: 'image/jpeg',
      originalBytes: file.size,
      sizeBytes: actualBytes,
      width: bestW,
      height: bestH,
      uploadedAt: new Date().toISOString(),
    };
  } finally {
    decoded.close();
  }
}
