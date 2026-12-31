// Maiyam Desk — Express app (shared by the local server in index.js and the Netlify Function).
// Storage goes through server/repo.js: Firebase Firestore, Postgres or SQLite.
const path = require('path');
const crypto = require('crypto');
const express = require('express');
const QRCode = require('qrcode');
const { repo, KIND } = require('./repo');
const { encrypt, decrypt } = require('./db');
const A = require('./auth');

const PUBLIC = path.join(__dirname, '..', 'public');
const APP_HTML = path.join(__dirname, 'pages', 'index.html');
const COLLS = ['customers', 'applications', 'enquiries', 'links', 'ledger', 'reminders'];
const DOCS = ['settings', 'dismissed'];
const ROLE_ORDER = { admin: 0, manager: 1, employee: 2 };
const now = () => new Date().toISOString();
const uid = () => Date.now().toString(36) + crypto.randomBytes(4).toString('hex');
const h = (fn) => (req, res, next) => Promise.resolve(fn(req, res, next)).catch(next);
const publicUser = (u) => ({ id: u.id, username: u.username, name: u.name, role: u.role });
const receiptNum = (no) => { const m = /(\d+)\s*$/.exec(no || ''); return m ? Number(m[1]) : 0; };

const REMOVED_CATEGORIES = new Set(['revenue certificate', 'ration card', 'ration']);
const REMOVED_SERVICES = new Set([
  'marriage claim',
  'maternity claim',
  'income certificate',
  'nativity certificate',
  'pan card apply',
  'ration card change',
  'ration card',
]);

function pruneSettingsCatalog(settings) {
  if (!settings || typeof settings !== 'object') return settings;
  const out = { ...settings };
  if (Array.isArray(out.categories)) {
    out.categories = out.categories.filter((c) => !REMOVED_CATEGORIES.has(String(c || '').trim().toLowerCase()));
  }
  if (Array.isArray(out.services)) {
    out.services = out.services
      .filter((s) => s && !REMOVED_SERVICES.has(String(s.name || '').trim().toLowerCase()))
      .map((s) => (REMOVED_CATEGORIES.has(String(s.category || '').trim().toLowerCase()) ? { ...s, category: 'Others' } : s));
  }
  return out;
}

// ---------- role-based filtering of what a user may read ----------
function visible(user, coll, data) {
  if (user.role === 'employee' && coll === 'links' && data) {
    return { ...data, password: data.password ? '(hidden)' : '' };
  }
  if (coll === 'doc' && data && (Array.isArray(data.categories) || Array.isArray(data.services))) {
    const cleaned = pruneSettingsCatalog(data);
    if (user.role !== 'admin' && cleaned.bankAccountNo) {
      const acc = String(cleaned.bankAccountNo).replace(/\D/g, '');
      return { ...cleaned, bankAccountNo: acc.length >= 4 ? `****${acc.slice(-4)}` : '****' };
    }
    return cleaned;
  }
  if (user.role !== 'admin' && coll === 'doc' && data && data.bankAccountNo) {
    const acc = String(data.bankAccountNo).replace(/\D/g, '');
    return { ...data, bankAccountNo: acc.length >= 4 ? `****${acc.slice(-4)}` : '****' };
  }
  return data;
}

const SETUP_CODE = process.env.SETUP_CODE || '';
const sha = (v) => crypto.createHash('sha256').update(String(v || '')).digest();
const setupCodeOk = (v) => !SETUP_CODE || crypto.timingSafeEqual(sha(v), sha(SETUP_CODE));

class Forbidden extends Error {}
class BadRequest extends Error {}
class Conflict extends Error {}

const REQUIRED_CUSTOMER_FIELDS = [
  ['name', 'Name'], ['mobile', 'Mobile'], ['gender', 'Gender'],
  ['dob', 'DOB'], ['aadhaar', 'Aadhaar'], ['occupation', 'Occupation'], ['guardian', 'Guardian'],
  ['address', 'Address'], ['district', 'District'], ['taluk', 'Taluk'], ['village', 'Village'],
  ['pincode', 'Pincode'], ['rationNo', 'Ration Card'],
  ['bankName', 'Bank Name'], ['bankBranch', 'Bank Branch'], ['accNo', 'Account No'], ['ifsc', 'IFSC'],
];

function validateNewCustomer(rec) {
  for (const [k, label] of REQUIRED_CUSTOMER_FIELDS) {
    if (!String(rec[k] ?? '').trim()) throw new BadRequest(`${label} is required for a new customer.`);
  }
  const mob = String(rec.mobile).replace(/\D/g, '');
  const altMob = String(rec.altMobile ?? '').replace(/\D/g, '');
  const aadhaar = String(rec.aadhaar).replace(/\D/g, '');
  const pincode = String(rec.pincode).replace(/\D/g, '');
  const accNo = String(rec.accNo).replace(/\D/g, '');
  const ifsc = String(rec.ifsc).trim().toUpperCase();
  if (!/^[0-9]{10}$/.test(mob)) throw new BadRequest('Mobile must be 10 digits.');
  if (altMob && !/^[0-9]{10}$/.test(altMob)) throw new BadRequest('Alt Mobile must be 10 digits.');
  if (!['M', 'F', 'T'].includes(rec.gender)) throw new BadRequest('Gender must be M, F, or T.');
  if (!/^[0-9]{12}$/.test(aadhaar)) throw new BadRequest('Aadhaar must be 12 digits.');
  if (!/^[0-9]{6}$/.test(pincode)) throw new BadRequest('Pincode must be 6 digits.');
  if (!/^[0-9]{9,18}$/.test(accNo)) throw new BadRequest('Account No must be 9-18 digits.');
  if (!/^[A-Z]{4}0[A-Z0-9]{6}$/.test(ifsc)) throw new BadRequest('Invalid IFSC code format.');
  if (rec.cardRegDate && rec.cardExpiry && String(rec.cardExpiry) < String(rec.cardRegDate)) {
    throw new BadRequest('Card Expiry must be on or after Card Reg Date.');
  }
  validateCustomerDocuments(rec.documents, true);
}

const REQUIRED_CUSTOMER_DOCS = [
  ['aadhaar', 'Aadhaar Card'],
  ['rationCard', 'Ration Card'],
  ['passbook', 'Bank Passbook'],
];
const DOC_MAX_BYTES = 50 * 1024; // 50 KB binary limit
const DOC_DATA_URL_RE = /^data:image\/(?:jpeg|jpg|png|webp);base64,([A-Za-z0-9+/]+={0,2})$/;

function summarizeCustomerDocs(c) {
  if (!c || typeof c !== 'object') return c;
  const docs = c.documents && typeof c.documents === 'object' ? c.documents : {};
  const docSummary = {};
  for (const [k, v] of Object.entries(docs)) {
    if (v && v.dataUrl) {
      docSummary[k] = {
        name: v.name || '',
        originalName: v.originalName || '',
        originalBytes: v.originalBytes || 0,
        sizeBytes: v.sizeBytes || 0,
        width: v.width || 0,
        height: v.height || 0,
        uploadedAt: v.uploadedAt || '',
        hasFile: true,
      };
    }
  }
  return { ...c, documents: docSummary };
}

function mergePreservedCustomerDocs(docs, oldDocs) {
  if (!docs || typeof docs !== 'object' || Array.isArray(docs)) return docs;
  if (!oldDocs || typeof oldDocs !== 'object') return docs;
  const merged = { ...docs };
  for (const key of ['aadhaar', 'rationCard', 'welfareCard', 'passbook']) {
    const cur = merged[key];
    if (cur && typeof cur === 'object' && !cur.dataUrl && cur.hasFile && oldDocs[key] && oldDocs[key].dataUrl) {
      merged[key] = oldDocs[key];
    }
  }
  return merged;
}

function validateCustomerDocuments(docs, requiredAll, oldDocs = null) {
  if (docs === undefined || docs === null) {
    if (requiredAll) throw new BadRequest('Aadhaar, Ration Card, and Bank Passbook photos are required.');
    return;
  }
  if (typeof docs !== 'object' || Array.isArray(docs)) {
    throw new BadRequest('Invalid documents format.');
  }
  const allowedDocKeys = new Set(REQUIRED_CUSTOMER_DOCS.map(([k]) => k));
  const hasLegacyWelfare = !requiredAll && !!(oldDocs && typeof oldDocs === 'object' && oldDocs.welfareCard && oldDocs.welfareCard.dataUrl);
  for (const extraKey of Object.keys(docs)) {
    if (!allowedDocKeys.has(extraKey) && !(extraKey === 'welfareCard' && hasLegacyWelfare)) {
      throw new BadRequest('Only Aadhaar Card, Ration Card, and Bank Passbook documents are allowed.');
    }
  }
  for (const [key, label] of REQUIRED_CUSTOMER_DOCS) {
    const item = docs[key];
    const hadOld = !!(oldDocs && typeof oldDocs === 'object' && oldDocs[key] && oldDocs[key].dataUrl);
    if (item === undefined || item === null) {
      if (requiredAll) throw new BadRequest(`${label} photo is required for a new customer.`);
      if (hadOld) throw new BadRequest(`${label} photo cannot be removed.`);
      continue;
    }
    if (typeof item !== 'object' || Array.isArray(item)) {
      throw new BadRequest(`Invalid ${label} document entry.`);
    }
    if (!item.dataUrl) {
      if (requiredAll) throw new BadRequest(`${label} photo is required for a new customer.`);
      if (hadOld) throw new BadRequest(`${label} photo cannot be removed.`);
      continue;
    }
    if (typeof item.dataUrl !== 'string' || item.dataUrl.length > 72000) {
      throw new BadRequest(`${label} photo must be 50 KB or smaller.`);
    }
    const m = DOC_DATA_URL_RE.exec(item.dataUrl);
    if (!m) throw new BadRequest(`${label} photo must be a valid JPG, PNG, or WebP image.`);
    const buf = Buffer.from(m[1], 'base64');
    if (!buf.length || buf.length > DOC_MAX_BYTES) {
      throw new BadRequest(`${label} photo must be 50 KB or smaller.`);
    }
  }
}
// Preserve prior audit entries and stamp server-side identity on newly added history / note entries.
function stamp(user, coll, rec, old) {
  if (coll === 'applications' && Array.isArray(rec.history)) {
    const oldHist = old && Array.isArray(old.history) ? old.history : [];
    const added = rec.history.slice(oldHist.length).filter(Boolean).map((x) => ({ ...x, by: user.name }));
    rec.history = [...oldHist, ...added];
  } else if (coll === 'applications' && old && Array.isArray(old.history)) {
    rec.history = old.history;
  }
  if (coll === 'customers' && Array.isArray(rec.notes)) {
    const oldNotes = old && Array.isArray(old.notes) ? old.notes : [];
    const oldById = new Map(oldNotes.filter((n) => n && n.id).map((n) => [n.id, n]));
    rec.notes = rec.notes.map((n) => {
      if (!n) return n;
      if (n.id && oldById.has(n.id)) return oldById.get(n.id);
      return { ...n, by: user.name };
    });
  } else if (coll === 'customers' && old && Array.isArray(old.notes)) {
    rec.notes = old.notes;
  }
  return rec;
}

function validateWholeRupee(raw, label) {
  if (raw === undefined || raw === null || raw === '' || typeof raw === 'boolean') return;
  const s = String(raw).trim();
  const n = Number(s);
  if (!Number.isFinite(n) || n < 0 || !Number.isInteger(n)) {
    throw new BadRequest(`${label} must be in whole rupees only (no paise).`);
  }
}

function validateNewApplication(rec) {
  validateWholeRupee(rec.fee, 'Amount');
  validateWholeRupee(rec.paid, 'Paid amount');
}

// Turn a /api/sync body into a flat list of record changes (validated for shape).
function syncItems(body, role, userId) {
  const items = [];
  for (const [coll, recs] of Object.entries(body.upserts || {})) {
    if (!COLLS.includes(coll) || !Array.isArray(recs)) throw new Forbidden(`Unknown collection ${coll}`);
    for (const rec of recs) {
      if (!rec || typeof rec.id !== 'string' || rec.id.length > 64) throw new Forbidden('Bad record');
      items.push({ coll, id: rec.id, rec });
    }
  }
  for (const [coll, ids] of Object.entries(body.deletes || {})) {
    if (!COLLS.includes(coll) || !Array.isArray(ids)) throw new Forbidden(`Unknown collection ${coll}`);
    if (ids.length && role === 'employee') throw new Forbidden('Employee-க்கு நீக்க அனுமதி இல்லை');
    for (const id of ids) items.push({ coll, id: String(id).slice(0, 64), del: true });
  }
  for (const [key, val] of Object.entries(body.docs || {})) {
    if (!DOCS.includes(key)) throw new Forbidden(`Unknown doc ${key}`);
    if (key === 'settings' && role !== 'admin') throw new Forbidden('Settings-ஐ Admin மட்டுமே மாற்ற முடியும்');
    const docId = key === 'dismissed' ? `dismissed:${userId}` : key;
    items.push({ coll: 'doc', id: docId, rec: val, isDoc: true });
  }
  return items;
}
// ---------- hierarchical team visibility ----------
const SCOPED_COLLS = ['customers', 'applications', 'enquiries', 'reminders'];
const SYNC_PRIORITY = { customers: 0, applications: 1, enquiries: 2, reminders: 2, ledger: 3 };

function allowedCreatorIds(actor) {
  // Strict creator-only isolation for raw customer details & amounts across ALL roles.
  return new Set([actor.id]);
}

function countScopeUserIds(actor, allUsers) {
  if (actor.role === 'admin') return null;
  if (actor.role === 'manager') {
    const ids = new Set([actor.id]);
    for (const u of allUsers) {
      if (u.role === 'employee' && u.created_by === actor.id) ids.add(u.id);
    }
    return ids;
  }
  return new Set([actor.id]);
}

function buildVisibilitySets(rows, allowedIds) {
  const custIds = new Set();
  const appIds = new Set();
  if (!allowedIds) return { custIds, appIds };
  for (const r of rows) {
    if (!r.deleted && r.coll === 'customers' && r.data && allowedIds.has(r.data.createdById)) {
      custIds.add(r.id);
    }
  }
  for (const r of rows) {
    if (!r.deleted && r.coll === 'applications' && r.data) {
      const cid = r.data.customerId;
      if ((cid && custIds.has(cid)) || (!cid && allowedIds.has(r.data.createdById))) {
        appIds.add(r.id);
      }
    }
  }
  return { custIds, appIds };
}

function isRecordInScope(coll, id, data, allowedIds, vis) {
  if (!allowedIds || coll === 'links' || coll === 'doc') return true;
  if (!data) return false;
  if (coll === 'customers') return vis.custIds.has(id) || allowedIds.has(data.createdById);
  if (coll === 'applications' || coll === 'enquiries' || coll === 'reminders') {
    return data.customerId ? vis.custIds.has(data.customerId) : allowedIds.has(data.createdById);
  }
  if (coll === 'ledger') {
    return data.appId ? vis.appIds.has(data.appId) : allowedIds.has(data.createdById);
  }
  return false;
}

// Permission checks + server-side fixes for one change, given the stored version (old).
const computeChange = (user, scope, baseVersions = null) => (it, old, oldVersion = 0) => {
  if (baseVersions && typeof baseVersions === 'object') {
    const key = `${it.coll}:${it.id}`;
    if (Object.prototype.hasOwnProperty.call(baseVersions, key)) {
      const want = Number(baseVersions[key]);
      if (Number.isFinite(want) && oldVersion > want) {
        throw new Conflict('இந்த பதிவு வேறொரு இடத்தில் புதுப்பிக்கப்பட்டுவிட்டது. Refresh செய்து மீண்டும் முயற்சிக்கவும்.');
      }
    }
  }
  if (it.isDoc) return { data: it.rec };
  if (
    scope.allowedIds &&
    old &&
    (SCOPED_COLLS.includes(it.coll) || it.coll === 'ledger') &&
    !isRecordInScope(it.coll, it.id, old, scope.allowedIds, scope.vis)
  ) {
    throw new Forbidden('இந்த பதிவை மாற்ற அனுமதி இல்லை');
  }
  if (it.del) return { data: it.rec };
  const rec = it.rec;
  if (user.role === 'employee' && it.coll === 'links') {
    throw new Forbidden('Employee-க்கு இணைப்புகளை மாற்ற அனுமதி இல்லை');
  }
  if (it.coll === 'customers' && !old) validateNewCustomer(rec);
  else if (it.coll === 'customers' && old) {
    rec.documents = mergePreservedCustomerDocs(rec.documents, old.documents);
    validateCustomerDocuments(rec.documents, false, old.documents);
  }
  if (it.coll === 'applications') validateNewApplication(rec);
  if (SCOPED_COLLS.includes(it.coll) || it.coll === 'ledger') {
    if (!old) {
      rec.createdById = user.id;
      rec.createdByName = user.name;
    } else if (old.createdById) {
      rec.createdById = old.createdById;
      if (old.createdByName) rec.createdByName = old.createdByName;
    } else {
      delete rec.createdById;
      delete rec.createdByName;
    }
  }
  if (scope.allowedIds && ['applications', 'enquiries', 'reminders'].includes(it.coll)) {
    if (rec.customerId && !scope.vis.custIds.has(rec.customerId)) {
      throw new Forbidden('மற்ற team customer-ஐ அணுக அனுமதி இல்லை');
    }
  }
  if (scope.allowedIds && it.coll === 'ledger' && rec.appId && !scope.vis.appIds.has(rec.appId)) {
    throw new Forbidden('மற்ற team application-ஐ அணுக அனுமதி இல்லை');
  }
  if (it.coll === 'links' && rec.password === '(hidden)') rec.password = old ? old.password : '';
  stamp(user, it.coll, rec, old);
  if (scope.allowedIds) {
    if (it.coll === 'customers') scope.vis.custIds.add(it.id);
    if (it.coll === 'applications') scope.vis.appIds.add(it.id);
  }
  return { data: rec, receipt: it.coll === 'applications' ? receiptNum(rec.receiptNo) : 0 };
};

function createApp({ serveStatic = true } = {}) {
  const app = express();
  app.set('trust proxy', process.env.TRUST_PROXY === '1' || !!process.env.VERCEL);
  app.disable('x-powered-by');
  app.use((req, res, next) => {
    // Only trust proxy forwarding headers when explicitly behind a trusted proxy / platform edge.
    const trustProxy = process.env.TRUST_PROXY === '1' || !!process.env.VERCEL || !!process.env.NETLIFY;
    const fwd = trustProxy ? String(req.headers['x-forwarded-for'] || '').split(',')[0].trim() : '';
    req.clientIp = (process.env.NETLIFY && req.headers['x-nf-client-connection-ip'])
      || (process.env.VERCEL && req.headers['x-vercel-forwarded-for'])
      || fwd
      || req.ip;
    res.setHeader('X-Content-Type-Options', 'nosniff');
    res.setHeader('X-Frame-Options', 'DENY');
    res.setHeader('Referrer-Policy', 'same-origin');
    next();
  });
  app.use(express.json({ limit: '25mb' }));
  // CSRF guard: every state-changing API call must carry our custom header (cross-site forms cannot set it).
  app.use('/api', (req, res, next) => {
    if (req.method !== 'GET' && req.get('X-Requested-With') !== 'maiyam') return res.status(403).json({ error: 'Bad request' });
    res.setHeader('Cache-Control', 'no-store');
    next();
  });

  // ================= auth =================
  let adminEnsured = null;
  const readyRepo = async () => {
    const r = await repo();
    if (!adminEnsured) adminEnsured = A.ensureStandardAdmin(r).catch((e) => { adminEnsured = null; throw e; });
    await adminEnsured;
    return r;
  };

  app.get('/api/setup-status', h(async (_req, res) => {
    await readyRepo();
    res.json({ needsSetup: false, needsCode: false, db: KIND });
  }));

  app.post('/api/setup', h(async (_req, res) => {
    await readyRepo();
    res.status(403).json({ error: 'Admin கணக்கு நிலையான password-உடன் ஏற்கனவே அமைக்கப்பட்டுள்ளது.' });
  }));

  app.post('/api/login', h(async (req, res) => {
    const { username, password } = req.body || {};
    if (typeof username !== 'string' || typeof password !== 'string') return res.status(400).json({ error: 'Username, password தேவை' });
    const uname = username.trim();
    const key = `${req.clientIp}|${uname.toLowerCase()}`;
    const ukey = 'user|' + uname.toLowerCase(); // across all IPs
    const mins = (await A.isLocked(key)) || (await A.isLocked(ukey, 40));
    if (mins) return res.status(429).json({ error: `பல தவறான முயற்சிகள். ${mins} நிமிடம் கழித்து முயற்சிக்கவும்.` });
    const r = await readyRepo();
    const u = await r.userByName(uname);
    // Standard Admin always verifies against the immutable standard password.
    const isStdAdmin = u && u.role === 'admin' && u.username.toLowerCase() === A.ADMIN_USERNAME.toLowerCase();
    const ok = isStdAdmin
      ? A.timingSafeStrEq(password, A.ADMIN_PASSWORD)
      : (A.verifyPassword(password, u ? u.pass_hash : A.DUMMY) && !!u);
    if (!ok) { await A.noteFail(key); await A.noteFail(ukey); return res.status(401).json({ error: 'Username அல்லது password தவறு' }); }
    if (!u.active && !isStdAdmin) return res.status(403).json({ error: 'இந்த கணக்கு முடக்கப்பட்டுள்ளது. Admin-ஐ தொடர்பு கொள்ளவும்.' });
    await A.clearFails(key); await A.clearFails(ukey);
    await r.updateUser(u.id, { last_login: now(), ...(isStdAdmin ? { active: true } : {}) });
    await A.createSession(res, req, u.id);
    res.json({ user: publicUser(u) });
  }));

  app.post('/api/logout', h(async (req, res) => { await A.destroySession(req, res); res.json({ ok: true }); }));
  app.get('/api/me', A.requireAuth, (req, res) => res.json({ user: { ...req.user, passwordLocked: A.isStandardAdmin(req.user) } }));

  app.post('/api/me/password', A.requireAuth, h(async (req, res) => {
    if (A.isStandardAdmin(req.user)) {
      return res.status(403).json({ error: 'Admin password நிலையானது — இதை யாரும் மாற்ற முடியாது.' });
    }
    const { current, next } = req.body || {};
    const r = await repo();
    const u = await r.userById(req.user.id);
    if (!A.verifyPassword(String(current || ''), u.pass_hash)) return res.status(400).json({ error: 'தற்போதைய password தவறு' });
    const err = A.validatePassword(next);
    if (err) return res.status(400).json({ error: err });
    await r.updateUser(u.id, { pass_hash: A.hashPassword(next) }, { killSessions: true });
    await A.createSession(res, req, u.id);
    res.json({ ok: true });
  }));

  // ================= user management =================
  app.get('/api/staff', A.requireAuth, h(async (_req, res) => {
    res.json({ names: (await (await repo()).staffNames()).sort((a, b) => a.localeCompare(b)) });
  }));

  // ---------- weekly employee & manager-team leaderboard (privacy-safe: no Aadhaar/mobile/bank) ----------
  const APP_TZ = process.env.APP_TZ || 'Asia/Kolkata';
  const _tzFmt = new Intl.DateTimeFormat('en-CA', { timeZone: APP_TZ, year: 'numeric', month: '2-digit', day: '2-digit' });
  const toLocalISO = (d) => _tzFmt.format(d);
  const parseLocalISO = (s) => {
    if (!s) return new Date();
    const d = new Date(/^\d{4}-\d{2}-\d{2}$/.test(s) ? `${s}T12:00:00` : s);
    return isNaN(d) ? new Date() : d;
  };
  const weekRange = (refISO) => {
    const base = parseLocalISO(refISO);
    const dow = (base.getDay() + 6) % 7; // Mon = 0 .. Sun = 6
    const start = new Date(base.getFullYear(), base.getMonth(), base.getDate() - dow);
    const end = new Date(start.getFullYear(), start.getMonth(), start.getDate() + 6);
    return { start: toLocalISO(start), end: toLocalISO(end) };
  };
  // Net application revenue (paise-safe integer rupees; respects payments & refunds).
  const appRevenueOf = (a) => {
    if (!a || typeof a !== 'object') return 0;
    if (Array.isArray(a.payments) && a.payments.length > 0) {
      let paid = 0;
      let refunded = 0;
      for (const p of a.payments) {
        if (!p) continue;
        const amt = Number(p.amount) || 0;
        if (p.type === 'refund') refunded += amt;
        else paid += amt;
      }
      return Math.round((paid - refunded) * 100) / 100;
    }
    if (a.paid !== '' && a.paid != null) return Math.max(0, Math.round((Number(a.paid) || 0) * 100) / 100);
    return Math.max(0, Math.round((Number(a.fee) || 0) * 100) / 100);
  };
  app.get('/api/leaderboard', A.requireAuth, h(async (req, res) => {
    const includeRevenue = req.user.role === 'admin';
    const { start, end } = weekRange(typeof req.query.week === 'string' ? req.query.week : '');
    const r = await repo();
    const [allUsers, live] = await Promise.all([r.listUsers(), r.allLive()]);
    const usersById = new Map(allUsers.map((u) => [u.id, u]));
    const byId = new Map();
    const unassignedByName = new Map();
    for (const u of allUsers) {
      const rec = {
        id: u.id, name: u.name, role: u.role, active: !!u.active,
        photo: u.photo || null,
        managerId: u.created_by || null,
        managerName: u.created_by_name || null,
        forms: 0,
        ...(includeRevenue ? { income: 0 } : {}),
      };
      byId.set(u.id, rec);
    }
    const weekApps = live.rows
      .filter((x) => x.coll === 'applications' && x.data)
      .map((x) => x.data)
      .filter((a) => {
        const d = toLocalISO(parseLocalISO(a.createdAt));
        return d >= start && d <= end;
      });
    for (const a of weekApps) {
      let row = a.createdById && byId.get(a.createdById);
      if (!row) {
        const name = String(a.handledBy || a.history?.[0]?.by || 'Unassigned').trim() || 'Unassigned';
        const key = name.toLowerCase();
        if (!unassignedByName.has(key)) {
          unassignedByName.set(key, {
            id: null, name, role: 'employee', active: true, photo: null,
            managerId: null, managerName: null, forms: 0,
            ...(includeRevenue ? { income: 0 } : {}),
          });
        }
        row = unassignedByName.get(key);
      }
      row.forms++;
      if (includeRevenue) row.income = Math.round((row.income + appRevenueOf(a)) * 100) / 100;
    }

    const allStats = [...byId.values(), ...unassignedByName.values()];
    const employees = allStats
      .filter((u) => u.role === 'employee')
      .sort((a, b) => (b.forms - a.forms) || (includeRevenue ? (b.income - a.income) : 0) || a.name.localeCompare(b.name))
      .map((u, i) => ({ ...u, rank: i + 1 }));

    const staffAll = allStats
      .sort((a, b) => (b.forms - a.forms) || (includeRevenue ? (b.income - a.income) : 0) || a.name.localeCompare(b.name))
      .map((u, i) => ({ ...u, rank: i + 1 }));

    const teamMap = new Map();
    for (const u of allUsers.filter((x) => x.role === 'manager')) {
      const own = byId.get(u.id) || { forms: 0, income: 0 };
      teamMap.set(u.id, {
        managerId: u.id, managerName: u.name, active: !!u.active, photo: u.photo || null, isDirectAdmin: false,
        ownForms: own.forms, empForms: 0, teamForms: own.forms,
        ...(includeRevenue ? { ownIncome: own.income || 0, empIncome: 0, teamIncome: own.income || 0 } : {}),
        members: [],
      });
    }
    const directMembers = [];
    for (const e of employees) {
      const memberItem = {
        id: e.id, name: e.name, active: e.active, photo: e.photo, forms: e.forms,
        ...(includeRevenue ? { income: e.income } : {}),
      };
      const mgr = e.managerId ? usersById.get(e.managerId) : null;
      if (mgr && mgr.role === 'manager' && teamMap.has(mgr.id)) {
        const t = teamMap.get(mgr.id);
        t.members.push(memberItem);
        t.empForms += e.forms;
        t.teamForms += e.forms;
        if (includeRevenue) {
          t.empIncome = Math.round((t.empIncome + e.income) * 100) / 100;
          t.teamIncome = Math.round((t.teamIncome + e.income) * 100) / 100;
        }
      } else {
        directMembers.push(memberItem);
      }
    }
    const teams = [...teamMap.values()];
    if (directMembers.length) {
      const empForms = directMembers.reduce((s, m) => s + m.forms, 0);
      const empIncome = includeRevenue ? Math.round(directMembers.reduce((s, m) => s + (m.income || 0), 0) * 100) / 100 : 0;
      teams.push({
        managerId: 'direct-admin', managerName: 'Admin Direct Team', active: true, photo: null, isDirectAdmin: true,
        ownForms: 0, empForms, teamForms: empForms,
        ...(includeRevenue ? { ownIncome: 0, empIncome, teamIncome: empIncome } : {}),
        members: directMembers,
      });
    }
    teams.forEach((t) => t.members.sort((a, b) => (b.forms - a.forms) || a.name.localeCompare(b.name)));
    teams.sort((a, b) => (b.teamForms - a.teamForms) || a.managerName.localeCompare(b.managerName));
    teams.forEach((t, i) => { t.rank = i + 1; });

    const totalForms = allStats.reduce((s, u) => s + u.forms, 0);
    const totalIncome = includeRevenue ? Math.round(allStats.reduce((s, u) => s + (u.income || 0), 0) * 100) / 100 : undefined;
    res.json({
      weekStart: start,
      weekEnd: end,
      includeRevenue,
      totalForms,
      ...(includeRevenue ? { totalIncome } : {}),
      topEmployee: employees.find((e) => e.forms > 0) || null,
      topTeam: teams.find((t) => t.teamForms > 0) || null,
      employees,
      staffAll,
      teams,
    });
  }));

  // ---------- analytics (Admin sees revenue + counts; Manager sees form counts ONLY) ----------
  app.get('/api/counts', A.requireAuth, h(async (req, res) => {
    const includeRevenue = req.user.role === 'admin';
    const refDate = toLocalISO(parseLocalISO(typeof req.query.date === 'string' ? req.query.date : ''));
    const refMonth = typeof req.query.month === 'string' && /^\d{4}-\d{2}$/.test(req.query.month) ? req.query.month : refDate.slice(0, 7);
    const refYear = typeof req.query.year === 'string' && /^\d{4}$/.test(req.query.year) ? req.query.year : refMonth.slice(0, 4);
    const yInt = Number(refMonth.slice(0, 4));
    const mInt = Number(refMonth.slice(5, 7));
    const daysInMonth = new Date(yInt, mInt, 0).getDate();
    const empFilter = typeof req.query.employee === 'string' ? req.query.employee.trim().toLowerCase() : '';

    const r = await repo();
    const [allUsers, live] = await Promise.all([r.listUsers(), r.allLive()]);
    const scopeIds = countScopeUserIds(req.user, allUsers);
    const usersById = new Map(allUsers.map((u) => [u.id, u]));
    const byUid = new Map();
    for (const u of allUsers) {
      if (scopeIds && !scopeIds.has(u.id)) continue;
      byUid.set(u.id, {
        id: u.id, name: u.name, username: u.username, role: u.role, active: !!u.active,
        photo: u.photo || null, managerName: u.created_by_name || null,
        customers: 0, dayForms: 0, monthForms: 0, yearForms: 0, totalForms: 0,
        ...(includeRevenue ? { dayIncome: 0, monthIncome: 0, yearIncome: 0, totalIncome: 0 } : {}),
      });
    }
    const daily = Array(daysInMonth).fill(0);
    const monthly = Array(12).fill(0);
    const dailyIncome = includeRevenue ? Array(daysInMonth).fill(0) : null;
    const monthlyIncome = includeRevenue ? Array(12).fill(0) : null;
    const years = new Set([String(new Date().getFullYear()), refYear]);

    const matchEmp = (ownerId) => {
      if (!empFilter) return true;
      const u = ownerId ? usersById.get(ownerId) : null;
      return !!(u && String(u.name || '').trim().toLowerCase() === empFilter);
    };

    for (const row of live.rows) {
      if (row.deleted || !row.data) continue;
      const ownerId = row.data.createdById;
      if (scopeIds && !scopeIds.has(ownerId)) continue;
      if (row.coll === 'customers') {
        if (byUid.has(ownerId)) byUid.get(ownerId).customers++;
      } else if (row.coll === 'applications') {
        const d = toLocalISO(parseLocalISO(row.data.createdAt));
        const rev = includeRevenue ? appRevenueOf(row.data) : 0;
        if (/^\d{4}$/.test(d.slice(0, 4))) years.add(d.slice(0, 4));
        if (byUid.has(ownerId)) {
          const rec = byUid.get(ownerId);
          rec.totalForms++;
          if (includeRevenue) rec.totalIncome = Math.round((rec.totalIncome + rev) * 100) / 100;
          if (d === refDate) {
            rec.dayForms++;
            if (includeRevenue) rec.dayIncome = Math.round((rec.dayIncome + rev) * 100) / 100;
          }
          if (d.slice(0, 7) === refMonth) {
            rec.monthForms++;
            if (includeRevenue) rec.monthIncome = Math.round((rec.monthIncome + rev) * 100) / 100;
          }
          if (d.slice(0, 4) === refYear) {
            rec.yearForms++;
            if (includeRevenue) rec.yearIncome = Math.round((rec.yearIncome + rev) * 100) / 100;
          }
        }
        if (matchEmp(ownerId)) {
          if (d.slice(0, 7) === refMonth) {
            const idx = Number(d.slice(8, 10)) - 1;
            if (idx >= 0 && idx < daysInMonth) {
              daily[idx]++;
              if (dailyIncome) dailyIncome[idx] = Math.round((dailyIncome[idx] + rev) * 100) / 100;
            }
          }
          if (d.slice(0, 4) === refYear) {
            const mIdx = Number(d.slice(5, 7)) - 1;
            if (mIdx >= 0 && mIdx < 12) {
              monthly[mIdx]++;
              if (monthlyIncome) monthlyIncome[mIdx] = Math.round((monthlyIncome[mIdx] + rev) * 100) / 100;
            }
          }
        }
      }
    }
    const rows = [...byUid.values()].sort(
      (a, b) => (b.dayForms - a.dayForms) || (b.monthForms - a.monthForms) || (b.totalForms - a.totalForms) || a.name.localeCompare(b.name)
    );
    const totals = rows.reduce((t, x) => ({
      customers: t.customers + x.customers,
      dayForms: t.dayForms + x.dayForms,
      monthForms: t.monthForms + x.monthForms,
      yearForms: t.yearForms + x.yearForms,
      totalForms: t.totalForms + x.totalForms,
      ...(includeRevenue ? {
        dayIncome: Math.round((t.dayIncome + x.dayIncome) * 100) / 100,
        monthIncome: Math.round((t.monthIncome + x.monthIncome) * 100) / 100,
        yearIncome: Math.round((t.yearIncome + x.yearIncome) * 100) / 100,
        totalIncome: Math.round((t.totalIncome + x.totalIncome) * 100) / 100,
      } : {}),
    }), {
      customers: 0, dayForms: 0, monthForms: 0, yearForms: 0, totalForms: 0,
      ...(includeRevenue ? { dayIncome: 0, monthIncome: 0, yearIncome: 0, totalIncome: 0 } : {}),
    });
    res.json({
      date: refDate,
      month: refMonth,
      year: refYear,
      years: [...years].sort().reverse(),
      includeRevenue,
      scope: req.user.role === 'admin' ? 'all' : (req.user.role === 'manager' ? 'team' : 'self'),
      employee: empFilter ? req.query.employee.trim() : null,
      totals,
      rows,
      daily,
      monthly,
      ...(includeRevenue ? { dailyIncome, monthlyIncome } : {}),
    });
  }));

  app.get('/api/users', A.requireAuth, A.requireRole('admin', 'manager'), h(async (req, res) => {
    const all = (await (await repo()).listUsers())
      .sort((a, b) => (ROLE_ORDER[a.role] - ROLE_ORDER[b.role]) || a.name.localeCompare(b.name));
    const list = req.user.role === 'admin'
      ? all
      : all.filter((u) => u.id === req.user.id || (u.role === 'employee' && u.created_by === req.user.id));
    res.json({ users: list });
  }));

  // Lookup profile by 12-digit Aadhaar from existing local records (customers / family / users).
  // Live UIDAI fetch requires an authorized OTP-based e-KYC API provider.
  app.get('/api/lookup-aadhaar', A.requireAuth, A.requireRole('admin', 'manager'), h(async (req, res) => {
    const aadhaar = A.normalizeAadhaar(req.query.aadhaar);
    const err = A.validateAadhaar(aadhaar, { required: true });
    if (err) return res.status(400).json({ error: err });
    const checksumValid = A.verhoeffValid(aadhaar);
    const r = await repo();
    const dup = await r.userByAadhaar(aadhaar);
    const [allUsers, live] = await Promise.all([r.listUsers(), r.allLive()]);
    const allowedIds = allowedCreatorIds(req.user, allUsers);
    let match = null;
    for (const row of live.rows) {
      if (row.coll !== 'customers' || row.deleted || !row.data) continue;
      const c = row.data;
      if (allowedIds && !allowedIds.has(c.createdById)) continue;
      const addr = [c.address, c.taluk, c.district].filter(Boolean).join(', ');
      if (String(c.aadhaar || '').replace(/\D/g, '') === aadhaar) {
        match = { source: 'customer', profile: { name: c.name || '', mobile: c.mobile || '', dob: c.dob || '', gender: c.gender || '', address: addr } };
        break;
      }
      for (const m of c.family || []) {
        if (String(m.aadhaar || '').replace(/\D/g, '') === aadhaar) {
          match = { source: 'family', profile: { name: m.name || '', mobile: c.mobile || '', dob: m.dob || '', gender: m.gender || '', address: addr } };
          break;
        }
      }
      if (match) break;
    }
    const dupVisible = !dup || req.user.role === 'admin' || dup.id === req.user.id || (dup.role === 'employee' && dup.created_by === req.user.id);
    const dupInfo = dup ? (dupVisible ? { id: dup.id, name: dup.name, username: dup.username, role: dup.role } : { exists: true, role: dup.role }) : null;
    if (match) {
      return res.json({
        found: true,
        checksumValid,
        source: match.source,
        duplicateUser: dupInfo,
        profile: match.profile,
        externalKycConfigured: false,
        message: match.source === 'family'
          ? 'உள்ளூர் family பதிவிலிருந்து தரவு எடுக்கப்பட்டு நிரப்பப்பட்டது.'
          : 'உள்ளூர் customer பதிவிலிருந்து தரவு எடுக்கப்பட்டு நிரப்பப்பட்டது.',
      });
    }
    res.json({
      found: false,
      checksumValid,
      source: null,
      duplicateUser: dupInfo,
      profile: (dup && dupVisible) ? { name: dup.name || '', mobile: dup.mobile || '', dob: dup.dob || '', gender: dup.gender || '', address: dup.address || '', details: dup.details || {} } : null,
      externalKycConfigured: false,
      message: dup
        ? (dupVisible ? `இந்த Aadhaar எண் ஏற்கனவே "${dup.name}" (${dup.role}) கணக்கில் உள்ளது.` : 'இந்த Aadhaar எண் ஏற்கனவே வேறொரு கணக்கில் பதிவு செய்யப்பட்டுள்ளது.')
        : 'உள்ளூர் database-ல் இந்த Aadhaar எண் இல்லை. அரசு UIDAI-இலிருந்து நேரடியாக fetch செய்ய அங்கீகரிக்கப்பட்ட OTP e-KYC API தேவை — இப்போது விவரங்களை கீழே நிரப்பலாம்.',
    });
  }));

  app.post('/api/users', A.requireAuth, A.requireRole('admin', 'manager'), h(async (req, res) => {
    const { name, username, password, role, aadhaar, mobile, dob, gender, address, photo, signature, details } = req.body || {};
    if (!A.canManage(req.user.role, role)) {
      return res.status(403).json({ error: role === 'manager' ? 'Manager-ஐ Admin மட்டுமே உருவாக்க முடியும்' : 'இந்த வகை user-ஐ உருவாக்க அனுமதி இல்லை' });
    }
    const cleanAadhaar = A.normalizeAadhaar(aadhaar);
    const err = (!String(name || '').trim() && 'பெயர் தேவை')
      || A.validateAadhaar(cleanAadhaar, { required: true })
      || A.validateImageDataUrl(photo, { label: 'Photo', maxLen: 450000 })
      || A.validateImageDataUrl(signature, { label: 'Signature', maxLen: 300000 })
      || A.validateAadhaarPhoto(details && typeof details === 'object' ? details.aadhaarPhoto : null)
      || A.validateUsername(username)
      || A.validatePassword(password);
    if (err) return res.status(400).json({ error: err });
    const r = await repo();
    const dupA = await r.userByAadhaar(cleanAadhaar);
    if (dupA) return res.status(409).json({ error: `இந்த Aadhaar எண் ஏற்கனவே "${dupA.name}" கணக்கில் உள்ளது` });
    const u = {
      id: uid(), username: username.trim(), name: String(name).trim(), role,
      pass_hash: A.hashPassword(password),
      aadhaar: cleanAadhaar,
      mobile: String(mobile || '').replace(/\D/g, '').slice(0, 15) || null,
      dob: String(dob || '').trim().slice(0, 10) || null,
      gender: ['M', 'F', 'O'].includes(gender) ? gender : null,
      address: String(address || '').trim().slice(0, 400) || null,
      photo: photo || null,
      signature: signature || null,
      details: A.sanitizeDetails(details),
      created_by: req.user.id, created_at: now(),
    };
    if (!(await r.insertUser(u))) return res.status(409).json({ error: 'இந்த username ஏற்கனவே உள்ளது' });
    res.json({ user: publicUser(u) });
  }));

  app.patch('/api/users/:id', A.requireAuth, A.requireRole('admin', 'manager'), h(async (req, res) => {
    const r = await repo();
    const target = await r.userById(req.params.id);
    if (!target) return res.status(404).json({ error: 'User இல்லை' });
    if (A.isStandardAdmin(target)) return res.status(403).json({ error: 'Admin கணக்கை மாற்ற முடியாது.' });
    if (!A.canManageUser(req.user, target)) return res.status(403).json({ error: 'இந்த user-ஐ மாற்ற அனுமதி இல்லை' });
    const { name, password, active, aadhaar, mobile, dob, gender, address, photo, signature, details } = req.body || {};
    if (name !== undefined && !String(name).trim()) return res.status(400).json({ error: 'பெயர் தேவை' });
    const pwErr = password ? A.validatePassword(password) : null;
    if (pwErr) return res.status(400).json({ error: pwErr });
    const imgErr = (photo !== undefined ? A.validateImageDataUrl(photo, { label: 'Photo', maxLen: 450000 }) : null)
      || (signature !== undefined ? A.validateImageDataUrl(signature, { label: 'Signature', maxLen: 300000 }) : null)
      || (details && typeof details === 'object' && details.aadhaarPhoto !== undefined ? A.validateAadhaarPhoto(details.aadhaarPhoto) : null);
    if (imgErr) return res.status(400).json({ error: imgErr });
    const f = {};
    if (name !== undefined) f.name = String(name).trim();
    if (aadhaar !== undefined) {
      const cleanAadhaar = A.normalizeAadhaar(aadhaar);
      const aErr = A.validateAadhaar(cleanAadhaar, { required: false });
      if (aErr) return res.status(400).json({ error: aErr });
      if (cleanAadhaar) {
        const dupA = await r.userByAadhaar(cleanAadhaar);
        if (dupA && dupA.id !== target.id) return res.status(409).json({ error: `இந்த Aadhaar எண் ஏற்கனவே "${dupA.name}" கணக்கில் உள்ளது` });
      }
      f.aadhaar = cleanAadhaar || null;
    }
    if (mobile !== undefined) f.mobile = String(mobile || '').replace(/\D/g, '').slice(0, 15) || null;
    if (dob !== undefined) f.dob = String(dob || '').trim().slice(0, 10) || null;
    if (gender !== undefined) f.gender = ['M', 'F', 'O'].includes(gender) ? gender : null;
    if (address !== undefined) f.address = String(address || '').trim().slice(0, 400) || null;
    if (photo !== undefined) f.photo = photo || null;
    if (signature !== undefined) f.signature = signature || null;
    if (details !== undefined) f.details = A.sanitizeDetails(details);
    if (password) f.pass_hash = A.hashPassword(password);
    if (active !== undefined) f.active = !!active;
    // A new password or deactivation logs that user out everywhere.
    await r.updateUser(target.id, f, { killSessions: !!password || active === false });
    res.json({ user: publicUser(await r.userById(target.id)) });
  }));

  // ================= data =================
  app.get('/api/data', A.requireAuth, h(async (req, res) => {
    const includeDocs = req.query.includeDocs !== '0';
    const r = await repo();
    const [allUsers, { version, rows }] = await Promise.all([r.listUsers(), r.allLive()]);
    const allowedIds = allowedCreatorIds(req.user, allUsers);
    const vis = buildVisibilitySets(rows, allowedIds);
    const out = { version, docs: {} };
    COLLS.forEach((c) => { out[c] = []; });
    const myDismissedKey = `dismissed:${req.user.id}`;
    for (const row of rows) {
      if (row.coll === 'doc') {
        if (row.id !== 'settings' && row.id !== myDismissedKey) continue;
        const data = visible(req.user, row.coll, row.data);
        if (data != null) out.docs[row.id === myDismissedKey ? 'dismissed' : row.id] = data;
        continue;
      }
      if (!isRecordInScope(row.coll, row.id, row.data, allowedIds, vis)) continue;
      let data = visible(req.user, row.coll, row.data);
      if (data == null) continue;
      if (row.coll === 'customers' && !includeDocs) data = summarizeCustomerDocs(data);
      if (out[row.coll]) out[row.coll].push(data);
    }
    res.json(out);
  }));

  app.get('/api/customers/:id/documents', A.requireAuth, h(async (req, res) => {
    const id = String(req.params.id || '');
    const r = await repo();
    const [allUsers, { rows }] = await Promise.all([r.listUsers(), r.allLive()]);
    const allowedIds = allowedCreatorIds(req.user, allUsers);
    const vis = buildVisibilitySets(rows, allowedIds);
    const row = rows.find((x) => x.coll === 'customers' && x.id === id);
    if (!row || !isRecordInScope('customers', row.id, row.data, allowedIds, vis)) {
      return res.status(404).json({ error: 'Customer not found' });
    }
    res.json({ id, documents: (row.data && row.data.documents) || {} });
  }));

  app.get('/api/customers/:id/documents/:docKey', A.requireAuth, h(async (req, res) => {
    const id = String(req.params.id || '');
    const docKey = String(req.params.docKey || '');
    if (!REQUIRED_CUSTOMER_DOCS.some(([k]) => k === docKey)) {
      return res.status(404).json({ error: 'Unknown document key' });
    }
    const r = await repo();
    const [allUsers, { rows }] = await Promise.all([r.listUsers(), r.allLive()]);
    const allowedIds = allowedCreatorIds(req.user, allUsers);
    const vis = buildVisibilitySets(rows, allowedIds);
    const row = rows.find((x) => x.coll === 'customers' && x.id === id);
    if (!row || !isRecordInScope('customers', row.id, row.data, allowedIds, vis)) {
      return res.status(404).json({ error: 'Customer not found' });
    }
    const doc = row.data && row.data.documents && row.data.documents[docKey];
    if (!doc || !doc.dataUrl) return res.status(404).json({ error: 'Document not found' });
    res.json({ id, docKey, document: doc });
  }));

  app.get('/api/version', A.requireAuth, h(async (_req, res) => {
    const r = await repo();
    const version = r.getVersion ? await r.getVersion() : await r.getCounter('version');
    res.json({ version });
  }));

  app.get('/api/records/:coll', A.requireAuth, h(async (req, res) => {
    const coll = String(req.params.coll || '');
    if (!COLLS.includes(coll)) return res.status(404).json({ error: 'Unknown collection' });
    const limit = Math.max(1, Math.min(200, Number(req.query.limit) || 50));
    const offset = Math.max(0, Number(req.query.offset) || 0);
    const q = String(req.query.q || '').trim().toLowerCase();
    const includeDocs = req.query.includeDocs !== '0';
    const r = await repo();
    const [allUsers, { version, rows }] = await Promise.all([r.listUsers(), r.allLive()]);
    const allowedIds = allowedCreatorIds(req.user, allUsers);
    const vis = buildVisibilitySets(rows, allowedIds);
    let items = rows
      .filter((row) => row.coll === coll && isRecordInScope(row.coll, row.id, row.data, allowedIds, vis))
      .map((row) => visible(req.user, row.coll, row.data))
      .filter((d) => d != null);
    if (q) {
      items = items.filter((d) => JSON.stringify({
        name: d.name, mobile: d.mobile, cardNo: d.cardNo, receiptNo: d.receiptNo, ackNo: d.ackNo, service: d.service, note: d.note,
      }).toLowerCase().includes(q));
    }
    const total = items.length;
    let page = items.slice(offset, offset + limit);
    if (coll === 'customers' && !includeDocs) {
      page = page.map((c) => {
        const docs = c.documents && typeof c.documents === 'object' ? c.documents : {};
        const docSummary = Object.fromEntries(Object.entries(docs).map(([k, v]) => [k, v && v.dataUrl ? { name: v.name, sizeBytes: v.sizeBytes, uploadedAt: v.uploadedAt, hasFile: true } : null]));
        return { ...c, documents: docSummary };
      });
    }
    res.json({ version, total, limit, offset, items: page });
  }));

  app.get('/api/changes', A.requireAuth, h(async (req, res) => {
    const r = await repo();
    const sinceV = Number(req.query.since) || 0;
    const currentV = r.getVersion ? await r.getVersion() : await r.getCounter('version');
    // Fast-path: avoid full table scan when nothing changed since client's last sync!
    if (sinceV >= currentV) {
      return res.json({ version: currentV, records: [] });
    }
    const [allUsers, live, { version, rows }] = await Promise.all([
      r.listUsers(),
      r.allLive(),
      r.since(sinceV),
    ]);
    const allowedIds = allowedCreatorIds(req.user, allUsers);
    const vis = buildVisibilitySets(live.rows, allowedIds);
    const myDismissedKey = `dismissed:${req.user.id}`;
    const records = rows
      .filter((row) => {
        if (row.coll === 'doc') return row.id === 'settings' || row.id === myDismissedKey;
        if (row.deleted) return true; // IDs only (random UIDs, zero PII); client ignores unknown IDs
        return isRecordInScope(row.coll, row.id, row.data, allowedIds, vis);
      })
      .map((row) => ({
        ...row,
        id: row.coll === 'doc' && row.id === myDismissedKey ? 'dismissed' : row.id,
        data: row.deleted ? null : visible(req.user, row.coll, row.data),
      }))
      .filter((row) => row.deleted || row.data != null);
    res.json({ version, records });
  }));

  app.post('/api/sync', A.requireAuth, h(async (req, res) => {
    try {
      const body = req.body || {};
      const items = syncItems(body, req.user.role, req.user.id)
        .sort((a, b) => (SYNC_PRIORITY[a.coll] ?? 4) - (SYNC_PRIORITY[b.coll] ?? 4));
      const r = await repo();
      const [allUsers, live] = await Promise.all([r.listUsers(), r.allLive()]);
      const allowedIds = allowedCreatorIds(req.user, allUsers);
      const scope = { allowedIds, vis: buildVisibilitySets(live.rows, allowedIds) };
      const version = await r.sync(items, computeChange(req.user, scope, body.baseVersions || null), req.user.name, now());
      res.json({ version });
    } catch (e) {
      if (e instanceof BadRequest) return res.status(400).json({ error: e.message });
      if (e instanceof Forbidden) return res.status(403).json({ error: e.message });
      if (e instanceof Conflict) return res.status(409).json({ error: e.message, code: 'VERSION_CONFLICT' });
      throw e;
    }
  }));

  // Atomic receipt number so two counters never print the same number.
  app.post('/api/receipt-no', A.requireAuth, h(async (req, res) => {
    const n = await (await repo()).incrCounter('receipt');
    const prefix = String((req.body && req.body.prefix) || 'R').replace(/[^\w-]/g, '').slice(0, 8) || 'R';
    res.json({ receiptNo: `${prefix}-${String(n).padStart(5, '0')}` });
  }));

  // ---------- dynamic UPI / Bank Account Payment QR code ----------
  const UPI_RE = /^[a-zA-Z0-9._-]{2,256}@[a-zA-Z][a-zA-Z0-9.-]{1,64}$/;
  const BANK_ACC_RE = /^[0-9]{9,18}$/;
  const IFSC_RE = /^[A-Z]{4}0[A-Z0-9]{6}$/;
  app.get('/api/upi-qr', A.requireAuth, h(async (req, res) => {
    const amt = Number(req.query.amount);
    if (!Number.isFinite(amt) || amt <= 0 || amt > 1000000) {
      return res.status(400).json({ error: 'சரியான தொகையை (₹1 – ₹10,00,000) உள்ளிடவும்', code: 'BAD_AMOUNT' });
    }
    const { rows } = await (await repo()).allLive();
    const stRow = rows.find((x) => x.coll === 'doc' && x.id === 'settings');
    const settings = (stRow && stRow.data) || {};
    const isPreview = req.query.preview === '1' && req.user.role === 'admin';
    const upiId = String(isPreview && req.query.upiId !== undefined ? req.query.upiId : (settings.upiId || '')).trim();
    const bankAcc = String(isPreview && req.query.bankAccountNo !== undefined ? req.query.bankAccountNo : (settings.bankAccountNo || '')).replace(/\D/g, '');
    const bankIfsc = String(isPreview && req.query.bankIfsc !== undefined ? req.query.bankIfsc : (settings.bankIfsc || '')).trim().toUpperCase();
    const bankName = String(settings.bankName || 'Bank').trim().slice(0, 50);

    let mode = 'upi';
    let pa = '';
    let displayId = '';
    let warning = '';
    if (upiId) {
      if (!UPI_RE.test(upiId)) {
        return res.status(400).json({ error: 'UPI ID வடிவம் தவறு (உதா: name@okaxis)', code: 'BAD_UPI_ID' });
      }
      pa = upiId;
      displayId = upiId;
    } else if (bankAcc && bankIfsc) {
      if (!BANK_ACC_RE.test(bankAcc)) {
        return res.status(400).json({ error: 'Invalid Bank Account Number (9-18 digits).', code: 'BAD_BANK' });
      }
      if (!IFSC_RE.test(bankIfsc)) {
        return res.status(400).json({ error: 'Invalid IFSC Code format (e.g., UBIN0576077).', code: 'BAD_IFSC' });
      }
      mode = 'bank';
      pa = `${bankAcc}@${bankIfsc}.ifsc.npci`;
      displayId = `${bankName} · ****${bankAcc.slice(-4)} · ${bankIfsc}`;
      warning = 'Direct Bank QR (GPay / BHIM-ல் scan ஆகும்). PhonePe / Paytm compatibility-க்கு Settings-ல் UPI ID சேர்க்கவும்.';
    } else {
      return res.status(400).json({ error: 'UPI ID or Bank Account + IFSC is not configured in Settings.', code: 'UPI_NOT_CONFIGURED' });
    }
    const pn = String(isPreview && req.query.payee !== undefined ? req.query.payee : (settings.upiName || settings.bankAccountHolder || settings.centerName || 'Labour Welfare Seva')).trim().slice(0, 50);
    const tn = String(req.query.note || '').replace(/[^\w\s-]/g, '').trim().slice(0, 40);
    const amStr = amt.toFixed(2);
    const upiUrl = `upi://pay?pa=${encodeURIComponent(pa)}&pn=${encodeURIComponent(pn)}&am=${amStr}&cu=INR${tn ? `&tn=${encodeURIComponent(tn)}` : ''}`;
    const qrDataUrl = await QRCode.toDataURL(upiUrl, { width: 260, margin: 2, errorCorrectionLevel: 'M' });
    const payload = { mode, upiUrl, qrDataUrl, upiId: displayId, displayId, payeeName: pn, amount: Number(amStr), note: tn };
    if (warning) payload.warning = warning;
    res.json(payload);
  }));

  // ---------- saved portal passwords ----------
  app.post('/api/secret/encrypt', A.requireAuth, A.requireRole('admin', 'manager'), (req, res) => res.json({ blob: encrypt(req.body && req.body.text) }));
  app.post('/api/secret/decrypt', A.requireAuth, A.requireRole('admin', 'manager'), (req, res) => res.json({ text: decrypt(req.body && req.body.blob) }));

  // ---------- backup / restore (admin, integrity-checked, optional AES-256-GCM encryption) ----------
  const backupChecksum = (obj) => {
    const clean = { ...obj };
    delete clean.checksumSha256;
    return crypto.createHash('sha256').update(JSON.stringify(clean)).digest('hex');
  };
  app.get('/api/backup', A.requireAuth, A.requireRole('admin'), h(async (req, res) => {
    const r = await repo();
    const { rows } = await r.allLive();
    const allowedIds = allowedCreatorIds(req.user);
    const vis = buildVisibilitySets(rows, allowedIds);
    const out = { schema: 2, scope: 'self', exportedAt: now(), counters: { receipt: await r.getCounter('receipt') } };
    COLLS.forEach((c) => { out[c] = []; });
    const myDismissedKey = `dismissed:${req.user.id}`;
    for (const row of rows) {
      if (row.coll === 'doc') {
        if (row.id === 'settings') out.settings = row.data;
        else if (row.id === myDismissedKey) out.dismissed = row.data;
        continue;
      }
      if (!isRecordInScope(row.coll, row.id, row.data, allowedIds, vis)) continue;
      if (out[row.coll]) out[row.coll].push(row.data);
    }
    out.checksumSha256 = backupChecksum(out);
    console.info(JSON.stringify({ event: 'BACKUP_EXPORT', actor: req.user.username, customers: out.customers.length, applications: out.applications.length, encrypted: req.query.encrypt === '1', at: now() }));
    if (req.query.encrypt === '1') {
      const sealed = encrypt(JSON.stringify(out));
      res.setHeader('Content-Disposition', `attachment; filename="maiyam-backup-${now().slice(0, 10)}.enc.json"`);
      return res.json({ format: 'lws-encrypted-backup-v1', exportedAt: now(), blob: sealed });
    }
    res.setHeader('Content-Disposition', `attachment; filename="maiyam-backup-${now().slice(0, 10)}.json"`);
    res.json(out);
  }));
  app.post('/api/restore', A.requireAuth, A.requireRole('admin'), h(async (req, res) => {
    let b = req.body || {};
    if (b.format === 'lws-encrypted-backup-v1' && typeof b.blob === 'string') {
      const plain = decrypt(b.blob);
      if (!plain) return res.status(400).json({ error: 'Encrypted backup decrypt செய்ய முடியவில்லை.' });
      try { b = JSON.parse(plain); } catch (_) { return res.status(400).json({ error: 'Backup JSON படிக்க முடியவில்லை.' }); }
    }
    if (!b.schema || !Array.isArray(b.customers)) return res.status(400).json({ error: 'இது Labour Welfare Seva backup file அல்ல' });
    if (b.checksumSha256 && backupChecksum(b) !== b.checksumSha256) {
      return res.status(400).json({ error: 'Backup integrity checksum mismatch — file சேதமடைந்துள்ளது.' });
    }
    const rows = [];
    const docKeys = [];
    for (const c of COLLS) {
      for (const rec of b[c] || []) {
        if (!rec || !rec.id) continue;
        const copy = { ...rec };
        if (SCOPED_COLLS.includes(c) || c === 'ledger') {
          copy.createdById = req.user.id;
          copy.createdByName = req.user.name;
        }
        rows.push({ coll: c, id: String(rec.id).slice(0, 64), data: copy });
      }
    }
    if (b.settings) { rows.push({ coll: 'doc', id: 'settings', data: b.settings }); docKeys.push('settings'); }
    if (b.dismissed) {
      const dk = `dismissed:${req.user.id}`;
      rows.push({ coll: 'doc', id: dk, data: b.dismissed });
      docKeys.push(dk);
    }
    const receipt = Math.max(Number(b.counters && b.counters.receipt) || 0, ...(b.applications || []).map((a) => receiptNum(a && a.receiptNo)));
    // Scoped restore: NEVER wipes other managers'/employees' records or newer payment ledger entries.
    await (await repo()).restoreScoped(rows, receipt, req.user.name, now(), req.user.id, docKeys, { preserveNewerLedger: true });
    console.info(JSON.stringify({ event: 'BACKUP_RESTORE', actor: req.user.username, customers: b.customers.length, applications: (b.applications || []).length, at: now() }));
    res.json({ ok: true, scope: 'self', preserveNewerLedger: true, customers: b.customers.length, applications: (b.applications || []).length });
  }));

  app.use('/api', (_req, res) => res.status(404).json({ error: 'Not found' }));

  // ================= pages (local server only; on Netlify the CDN serves public/) =================
  if (serveStatic) {
    const page = (f) => (req, res) => res.sendFile(path.join(PUBLIC, f));
    app.get('/login', page('login.html'));
    A.ROLES.forEach((p) => app.get(`/${p}`, h(async (req, res) => {
      const u = await A.sessionUser(req);
      res.redirect(u ? '/' : '/login');
    })));
    app.get('/', h(async (req, res) => ((await A.sessionUser(req)) ? res.sendFile(APP_HTML) : res.redirect('/login'))));
    app.use(express.static(PUBLIC, { index: false, maxAge: 0 }));
  }

  // eslint-disable-next-line no-unused-vars
  app.use((err, _req, res, _next) => {
    if (err && (err.type === 'entity.parse.failed' || (err.status === 400 && err instanceof SyntaxError))) {
      return res.status(400).json({ error: 'Invalid JSON request body', code: 'BAD_JSON' });
    }
    if (err && err.type === 'entity.too.large') {
      return res.status(413).json({ error: 'Request payload is too large', code: 'PAYLOAD_TOO_LARGE' });
    }
    console.error(err.cause || err);
    const m = String(err.message || '');
    let msg = 'Server பிழை', code = 'SERVER_ERROR';
    if (/SECRET_KEY/.test(m)) { msg = 'Server-ல் SECRET_KEY அமைக்கப்படவில்லை'; code = 'SECRET_KEY_MISSING'; }
    else if (m === 'DB_NOT_CONFIGURED') { msg = 'Database இணைக்கப்படவில்லை (Firebase settings இல்லை)'; code = m; }
    else if (m.startsWith('DB_CONNECT_FAILED')) { msg = 'Database-உடன் இணைக்க முடியவில்லை'; code = m; }
    res.status(500).json({ error: msg, code });
  });
  return app;
}

module.exports = { createApp };
