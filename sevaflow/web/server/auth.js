// Passwords, sessions, login throttling and role rules.
// Everything lives in the database so it also works on serverless hosts (Netlify Functions).
const crypto = require('crypto');
const { repo } = require('./repo');

const SESSION_DAYS = Number(process.env.SESSION_DAYS || 7);
const COOKIE = 'md_sess';
const ROLES = ['admin', 'manager', 'employee'];
// Standard fixed Admin account (cannot be changed via UI or API; MUST come from server env vars).
const ADMIN_USERNAME = String(process.env.ADMIN_USERNAME || 'admin').trim();
const ADMIN_PASSWORD = String(process.env.ADMIN_PASSWORD || '');
const ADMIN_NAME = String(process.env.ADMIN_NAME || 'Admin').trim();
if (!ADMIN_PASSWORD) {
  throw new Error('ADMIN_PASSWORD environment variable is required. Refusing to start with a default password.');
}
const isStandardAdmin = (u) => !!u && (u.role === 'admin' || String(u.username || '').toLowerCase() === ADMIN_USERNAME.toLowerCase());
const timingSafeStrEq = (a, b) => {
  const ha = crypto.createHash('sha256').update(String(a || '')).digest();
  const hb = crypto.createHash('sha256').update(String(b || '')).digest();
  return crypto.timingSafeEqual(ha, hb);
};

// ---------- passwords (scrypt, per-user salt) ----------
function hashPassword(pw) {
  const salt = crypto.randomBytes(16);
  const hash = crypto.scryptSync(pw, salt, 64, { N: 16384, r: 8, p: 1 });
  return `scrypt$${salt.toString('hex')}$${hash.toString('hex')}`;
}
function verifyPassword(pw, stored) {
  const [alg, saltHex, hashHex] = String(stored).split('$');
  if (alg !== 'scrypt') return false;
  const want = Buffer.from(hashHex, 'hex');
  const got = crypto.scryptSync(pw, Buffer.from(saltHex, 'hex'), want.length, { N: 16384, r: 8, p: 1 });
  return crypto.timingSafeEqual(want, got);
}
// A constant hash so unknown usernames take the same time as wrong passwords.
const DUMMY = hashPassword(crypto.randomBytes(8).toString('hex'));

const PASSWORD_MIN_LENGTH = Math.max(8, Number(process.env.PASSWORD_MIN_LENGTH || 12));

function validatePassword(pw) {
  if (typeof pw !== 'string' || pw.length < PASSWORD_MIN_LENGTH) {
    return `Password குறைந்தது ${PASSWORD_MIN_LENGTH} எழுத்துகள் இருக்க வேண்டும்`;
  }
  if (pw.length > 128) return 'Password மிக நீளம்';
  if (!/[a-z]/.test(pw) || !/[A-Z]/.test(pw) || !/\d/.test(pw)) {
    return 'Password-ல் சிறிய எழுத்து (a-z), பெரிய எழுத்து (A-Z), மற்றும் எண் (0-9) அவசியம்';
  }
  return null;
}
function validateUsername(u) {
  if (typeof u !== 'string' || !/^[a-zA-Z0-9._-]{3,32}$/.test(u)) return 'Username: 3–32 எழுத்துகள் (a-z, 0-9, . _ -) மட்டும்';
  return null;
}
const normalizeAadhaar = (v) => String(v || '').replace(/\D/g, '');
const VERHOEFF_D = [
  [0,1,2,3,4,5,6,7,8,9],[1,2,3,4,0,6,7,8,9,5],[2,3,4,0,1,7,8,9,5,6],[3,4,0,1,2,8,9,5,6,7],[4,0,1,2,3,9,5,6,7,8],
  [5,9,8,7,6,0,4,3,2,1],[6,5,9,8,7,1,0,4,3,2],[7,6,5,9,8,2,1,0,4,3],[8,7,6,5,9,3,2,1,0,4],[9,8,7,6,5,4,3,2,1,0],
];
const VERHOEFF_P = [
  [0,1,2,3,4,5,6,7,8,9],[1,5,7,6,2,8,3,0,9,4],[5,8,0,3,7,9,6,1,4,2],[8,9,1,6,0,4,3,5,2,7],
  [9,4,5,3,1,2,6,8,7,0],[4,2,8,6,5,7,3,9,0,1],[2,7,9,3,8,0,6,4,1,5],[7,0,4,6,9,1,3,2,5,8],
];
function verhoeffValid(num) {
  if (!/^[2-9]\d{11}$/.test(num)) return false;
  let c = 0;
  const arr = num.split('').reverse().map(Number);
  for (let i = 0; i < arr.length; i++) c = VERHOEFF_D[c][VERHOEFF_P[i % 8][arr[i]]];
  return c === 0;
}
function validateAadhaar(v, { required = false } = {}) {
  const d = normalizeAadhaar(v);
  if (!d) return required ? 'Aadhaar எண் (12 இலக்கம்) தேவை' : null;
  if (d.length !== 12) return 'Aadhaar எண் சரியாக 12 இலக்கமாக இருக்க வேண்டும்';
  return null;
}
function validateImageDataUrl(v, { label = 'Image', maxLen = 450000 } = {}) {
  if (!v) return null;
  if (typeof v !== 'string') return `${label} சரியாக இல்லை`;
  if (v.length > maxLen) return `${label} அளவு அதிகமாக உள்ளது (சிறிய image தேர்வு செய்யவும்)`;
  if (!/^data:image\/(png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=]+$/i.test(v)) {
    return `${label}: PNG, JPG அல்லது WebP மட்டும் அனுமதி`;
  }
  return null;
}
const AADHAAR_PHOTO_MAX_BYTES = 50 * 1024;
function validateAadhaarPhoto(v) {
  if (!v) return null;
  if (typeof v !== 'string') return 'Aadhaar Photo சரியாக இல்லை';
  if (v.length > 72000) return 'Aadhaar Photo 50 KB-க்குள் இருக்க வேண்டும்';
  const m = /^data:image\/(?:png|jpeg|jpg|webp);base64,([A-Za-z0-9+/]+={0,2})$/i.exec(v);
  if (!m) return 'Aadhaar Photo: PNG, JPG அல்லது WebP மட்டும் அனுமதி';
  const buf = Buffer.from(m[1], 'base64');
  if (!buf.length || buf.length > AADHAAR_PHOTO_MAX_BYTES) {
    return 'Aadhaar Photo 50 KB-க்குள் இருக்க வேண்டும்';
  }
  return null;
}
const DETAIL_KEYS = ['altMobile', 'email', 'guardian', 'district', 'taluk', 'pincode', 'qualification', 'joiningDate', 'bankName', 'accNo', 'ifsc', 'notes', 'aadhaarPhoto', 'aadhaarPhotoName', 'aadhaarPhotoOrigBytes', 'aadhaarPhotoBytes'];
function sanitizeDetails(raw) {
  const out = {};
  if (!raw || typeof raw !== 'object') return out;
  for (const k of DETAIL_KEYS) {
    if (raw[k] !== undefined && raw[k] !== null) {
      if (k === 'aadhaarPhoto') {
        const s = String(raw[k]).trim();
        if (s && !validateAadhaarPhoto(s)) out[k] = s;
        continue;
      }
      if (k === 'aadhaarPhotoOrigBytes' || k === 'aadhaarPhotoBytes') {
        const d = String(raw[k]).replace(/\D/g, '').slice(0, 12);
        if (d) out[k] = d;
        continue;
      }
      const limit = k === 'notes' ? 500 : 120;
      const s = String(raw[k]).trim().slice(0, limit);
      if (s) out[k] = s;
    }
  }
  return out;
}

// ---------- sessions ----------
const sha = (t) => crypto.createHash('sha256').update(t).digest('hex');

async function createSession(res, req, userId) {
  const r = await repo();
  const token = crypto.randomBytes(32).toString('hex');
  const exp = Date.now() + SESSION_DAYS * 86400000;
  await r.insertSession(sha(token), userId, exp);
  if (Math.random() < 0.05) await r.purgeSessions(Date.now()); // occasional cleanup
  res.setHeader('Set-Cookie', cookieStr(req, token, SESSION_DAYS * 86400));
}
function cookieStr(req, value, maxAge) {
  const secure = process.env.COOKIE_SECURE === '1' || !!process.env.VERCEL || req.secure || req.headers['x-forwarded-proto'] === 'https';
  return `${COOKIE}=${value}; Path=/; HttpOnly; SameSite=Strict; Max-Age=${maxAge}${secure ? '; Secure' : ''}`;
}
function readToken(req) {
  const m = (req.headers.cookie || '').match(new RegExp(`(?:^|;\\s*)${COOKIE}=([a-f0-9]{64})`));
  return m ? m[1] : null;
}
async function sessionUser(req) {
  const t = readToken(req);
  if (!t) return null;
  const row = await (await repo()).sessionWithUser(sha(t));
  if (!row || row.expires_at < Date.now() || !row.active) return null;
  return { id: row.id, username: row.username, name: row.name, role: row.role };
}
async function destroySession(req, res) {
  const t = readToken(req);
  if (t) await (await repo()).deleteSession(sha(t));
  res.setHeader('Set-Cookie', cookieStr(req, '', 0));
}

// ---------- login throttling (stored in DB) ----------
const WINDOW = 15 * 60000;
function throttleKey(req, username) { return `${req.ip}|${String(username).toLowerCase()}`; }
async function isLocked(key, limit = 8) {
  const r = await repo();
  const f = await r.getFail(key);
  if (!f) return 0;
  if (Date.now() - f.first_at > WINDOW) { await r.clearFail(key); return 0; }
  return f.count >= limit ? Math.ceil((f.first_at + WINDOW - Date.now()) / 60000) : 0;
}
const noteFail = async (key) => (await repo()).noteFail(key, Date.now(), WINDOW);
const clearFails = async (key) => (await repo()).clearFail(key);

// ---------- middleware ----------
async function requireAuth(req, res, next) {
  try {
    const u = await sessionUser(req);
    if (!u) return res.status(401).json({ error: 'Login தேவை' });
    req.user = u;
    next();
  } catch (e) { next(e); }
}
const requireRole = (...roles) => (req, res, next) =>
  roles.includes(req.user.role) ? next() : res.status(403).json({ error: 'இந்த செயலுக்கு அனுமதி இல்லை' });

// Who may create / manage which role.
function canManage(actorRole, targetRole) {
  if (actorRole === 'admin') return targetRole === 'manager' || targetRole === 'employee';
  if (actorRole === 'manager') return targetRole === 'employee';
  return false;
}
function canManageUser(actor, target) {
  if (!actor || !target) return false;
  if (actor.role === 'admin') return target.role === 'manager' || target.role === 'employee';
  if (actor.role === 'manager') return target.role === 'employee' && target.created_by === actor.id;
  return false;
}

async function ensureStandardAdmin(r) {
  const existing = await r.userByName(ADMIN_USERNAME);
  if (!existing) {
    await r.insertUser({
      id: 'u-admin-std',
      username: ADMIN_USERNAME,
      name: ADMIN_NAME,
      role: 'admin',
      pass_hash: hashPassword(ADMIN_PASSWORD),
      created_by: null,
      created_at: new Date().toISOString(),
    });
    return;
  }
  if (existing.role !== 'admin') return;
  const f = {};
  if (!existing.active) f.active = true;
  if (!verifyPassword(ADMIN_PASSWORD, existing.pass_hash)) f.pass_hash = hashPassword(ADMIN_PASSWORD);
  if (Object.keys(f).length) await r.updateUser(existing.id, f);
}

module.exports = {
  ROLES, ADMIN_USERNAME, ADMIN_PASSWORD, ADMIN_NAME, isStandardAdmin, timingSafeStrEq, ensureStandardAdmin,
  hashPassword, verifyPassword, DUMMY, validatePassword, validateUsername, normalizeAadhaar, verhoeffValid, validateAadhaar, validateImageDataUrl, validateAadhaarPhoto, sanitizeDetails,
  createSession, sessionUser, destroySession,
  throttleKey, isLocked, noteFail, clearFails, requireAuth, requireRole, canManage, canManageUser,
};
