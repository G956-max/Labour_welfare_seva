// Repository on top of SQL (SQLite locally, or Postgres). Same interface as repo-firestore.js.
const { open, DIALECT } = require('./store');

const Q = {
  anyUser: 'SELECT id FROM users LIMIT 1',
  userByName: 'SELECT * FROM users WHERE lower(username) = lower(?)',
  userById: 'SELECT * FROM users WHERE id = ?',
  insUser: 'INSERT INTO users(id, username, name, role, pass_hash, aadhaar, mobile, dob, gender, address, photo, signature, details, active, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)',
  listUsers: `SELECT u.id, u.username, u.name, u.role, u.aadhaar, u.mobile, u.dob, u.gender, u.address, u.photo, u.signature, u.details, u.active, u.created_by, u.created_at, u.last_login, c.name AS created_by_name
              FROM users u LEFT JOIN users c ON c.id = u.created_by`,
  getRec: 'SELECT data, deleted, version FROM records WHERE coll = ? AND id = ?',
  upsertRec: `INSERT INTO records(coll, id, data, version, deleted, updated_by, updated_at) VALUES (?, ?, ?, ?, 0, ?, ?)
              ON CONFLICT(coll, id) DO UPDATE SET data = excluded.data, version = excluded.version, deleted = 0,
              updated_by = excluded.updated_by, updated_at = excluded.updated_at`,
  delRec: 'UPDATE records SET data = NULL, deleted = 1, version = ?, updated_by = ?, updated_at = ? WHERE coll = ? AND id = ?',
};
const isUnique = (e) => e && (e.code === '23505' || /UNIQUE/i.test(String(e.code || e.message)));

async function counter(d, key) {
  const r = await d.get('SELECT value FROM meta WHERE key = ?', [key]);
  return r ? Number(r.value) : 0;
}
async function incr(d, key) {
  const r = await d.get(
    `INSERT INTO meta(key, value) VALUES(?, '1')
     ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(meta.value AS INTEGER) + 1 AS TEXT) RETURNING value`, [key]);
  return Number(r.value);
}
const raiseTo = (d, key, n) =>
  d.run(`INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value
         WHERE CAST(meta.value AS INTEGER) < CAST(excluded.value AS INTEGER)`, [key, String(n)]);
const setCounter = (d, key, n) =>
  d.run('INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value', [key, String(n)]);

const parseDetails = (v) => {
  if (!v) return {};
  if (typeof v === 'object') return v;
  try { return JSON.parse(v) || {}; } catch (_) { return {}; }
};
const formatUserRow = (u) => (u ? { ...u, details: parseDetails(u.details) } : u);

async function create() {
  const d = await open();
  const repo = {
    kind: DIALECT,
    raw: d.raw,

    // ---------- users ----------
    async hasUsers() { return !!(await d.get(Q.anyUser)); },
    userByName: async (name) => formatUserRow(await d.get(Q.userByName, [name])),
    userById: async (id) => formatUserRow(await d.get(Q.userById, [id])),
    userByAadhaar: async (aadhaar) => formatUserRow(await d.get('SELECT * FROM users WHERE aadhaar = ?', [aadhaar])),
    async lookupCustomerByAadhaar(aadhaar) {
      const rows = await d.all("SELECT data FROM records WHERE coll = 'customers' AND deleted = 0");
      for (const row of rows) {
        const c = JSON.parse(row.data);
        const cA = String(c.aadhaar || '').replace(/\D/g, '');
        if (cA === aadhaar) {
          const addr = [c.address, c.taluk, c.district].filter(Boolean).join(', ');
          return { source: 'customer', profile: { name: c.name || '', mobile: c.mobile || '', dob: c.dob || '', gender: c.gender || '', address: addr } };
        }
        for (const m of c.family || []) {
          if (String(m.aadhaar || '').replace(/\D/g, '') === aadhaar) {
            const addr = [c.address, c.taluk, c.district].filter(Boolean).join(', ');
            return { source: 'family', profile: { name: m.name || '', mobile: c.mobile || '', dob: m.dob || '', gender: m.gender || '', address: addr } };
          }
        }
      }
      return null;
    },
    async insertUser(u) {
      if (await d.get(Q.userByName, [u.username])) return false;
      try {
        await d.run(Q.insUser, [
          u.id, u.username, u.name, u.role, u.pass_hash,
          u.aadhaar || null, u.mobile || null, u.dob || null, u.gender || null, u.address || null,
          u.photo || null, u.signature || null, u.details ? JSON.stringify(u.details) : null,
          u.created_by, u.created_at,
        ]);
        return true;
      } catch (e) { if (isUnique(e)) return false; throw e; }
    },
    async createFirstAdmin(u) {
      return d.tx(async (t) => {
        if (await t.get(Q.anyUser)) return false;
        // Unique marker row: a concurrent second setup blocks here and then gets nothing back.
        const won = await t.get("INSERT INTO meta(key, value) VALUES('setup_done', ?) ON CONFLICT(key) DO NOTHING RETURNING key", [u.created_at]);
        if (!won) return false;
        await t.run(Q.insUser, [u.id, u.username, u.name, 'admin', u.pass_hash, null, null, null, null, null, null, null, null, null, u.created_at]);
        return true;
      });
    },
    listUsers: async () => (await d.all(Q.listUsers)).map(formatUserRow),
    async updateUser(id, f, { killSessions = false } = {}) {
      await d.tx(async (t) => {
        if (f.name !== undefined) await t.run('UPDATE users SET name = ? WHERE id = ?', [f.name, id]);
        if (f.pass_hash !== undefined) await t.run('UPDATE users SET pass_hash = ? WHERE id = ?', [f.pass_hash, id]);
        if (f.aadhaar !== undefined) await t.run('UPDATE users SET aadhaar = ? WHERE id = ?', [f.aadhaar || null, id]);
        if (f.mobile !== undefined) await t.run('UPDATE users SET mobile = ? WHERE id = ?', [f.mobile || null, id]);
        if (f.dob !== undefined) await t.run('UPDATE users SET dob = ? WHERE id = ?', [f.dob || null, id]);
        if (f.gender !== undefined) await t.run('UPDATE users SET gender = ? WHERE id = ?', [f.gender || null, id]);
        if (f.address !== undefined) await t.run('UPDATE users SET address = ? WHERE id = ?', [f.address || null, id]);
        if (f.photo !== undefined) await t.run('UPDATE users SET photo = ? WHERE id = ?', [f.photo || null, id]);
        if (f.signature !== undefined) await t.run('UPDATE users SET signature = ? WHERE id = ?', [f.signature || null, id]);
        if (f.details !== undefined) await t.run('UPDATE users SET details = ? WHERE id = ?', [f.details ? JSON.stringify(f.details) : null, id]);
        if (f.active !== undefined) await t.run('UPDATE users SET active = ? WHERE id = ?', [f.active ? 1 : 0, id]);
        if (f.last_login !== undefined) await t.run('UPDATE users SET last_login = ? WHERE id = ?', [f.last_login, id]);
        if (killSessions) await t.run('DELETE FROM sessions WHERE user_id = ?', [id]);
      });
    },
    async staffNames() { return (await d.all('SELECT name FROM users WHERE active = 1')).map((r) => r.name); },

    // ---------- sessions ----------
    insertSession: (hash, userId, exp) => d.run('INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)', [hash, userId, exp]),
    sessionWithUser: (hash) => d.get(
      `SELECT u.id, u.username, u.name, u.role, u.active, s.expires_at
       FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?`, [hash]),
    deleteSession: (hash) => d.run('DELETE FROM sessions WHERE token_hash = ?', [hash]),
    purgeSessions: (t) => d.run('DELETE FROM sessions WHERE expires_at < ?', [t]),

    // ---------- login throttling ----------
    getFail: (key) => d.get('SELECT count, first_at FROM fails WHERE key = ?', [key]),
    noteFail: (key, t, windowMs) => d.run(
      `INSERT INTO fails(key, count, first_at) VALUES (?, 1, ?)
       ON CONFLICT(key) DO UPDATE SET
         count = CASE WHEN fails.first_at < ? THEN 1 ELSE fails.count + 1 END,
         first_at = CASE WHEN fails.first_at < ? THEN excluded.first_at ELSE fails.first_at END`,
      [key, t, t - windowMs, t - windowMs]),
    clearFail: (key) => d.run('DELETE FROM fails WHERE key = ?', [key]),

    // ---------- counters ----------
    getCounter: (key) => counter(d, key),
    incrCounter: (key) => incr(d, key),
    getVersion: () => counter(d, 'version'),

    // ---------- records ----------
    async allLive() {
      const version = await counter(d, 'version');
      const rows = await d.all('SELECT coll, id, data FROM records WHERE deleted = 0');
      return { version, rows: rows.map((r) => ({ coll: r.coll, id: r.id, data: JSON.parse(r.data) })) };
    },
    async since(v) {
      const version = await counter(d, 'version');
      const rows = await d.all('SELECT coll, id, data, deleted, version FROM records WHERE version > ? ORDER BY version', [v]);
      return {
        version,
        rows: rows.filter((r) => r.version <= version)
          .map((r) => ({ coll: r.coll, id: r.id, deleted: !!r.deleted, data: r.deleted ? null : JSON.parse(r.data) })),
      };
    },
    // items: [{coll, id, del, rec}] ; compute(item, oldData, oldVersion) -> { data } (or throws). All in one transaction.
    async sync(items, compute, by, ts) {
      return d.tx(async (t) => {
        for (const it of items) {
          const row = await t.get(Q.getRec, [it.coll, it.id]);
          const old = row && !row.deleted ? JSON.parse(row.data) : null;
          const oldVersion = row ? Number(row.version) : 0;
          const out = compute(it, old, oldVersion);
          if (out.receipt) await raiseTo(t, 'receipt', out.receipt);
          if (it.del) await t.run(Q.delRec, [await incr(t, 'version'), by, ts, it.coll, it.id]);
          else await t.run(Q.upsertRec, [it.coll, it.id, JSON.stringify(out.data), await incr(t, 'version'), by, ts]);
        }
        return counter(t, 'version');
      });
    },
    async restore(records, receipt, by, ts) {
      await d.tx(async (t) => {
        await t.run('UPDATE records SET data = NULL, deleted = 1, version = ? WHERE deleted = 0', [await incr(t, 'version')]);
        for (const r of records) await t.run(Q.upsertRec, [r.coll, r.id, JSON.stringify(r.data), await incr(t, 'version'), by, ts]);
        await setCounter(t, 'receipt', receipt);
      });
    },
    async restoreScoped(records, receipt, by, ts, ownerId, docKeys = [], { preserveNewerLedger = true } = {}) {
      await d.tx(async (t) => {
        const live = await t.all('SELECT coll, id, data FROM records WHERE deleted = 0');
        const ownerCustIds = new Set();
        const ownerAppIds = new Set();
        const incomingByKey = new Map(records.map((r) => [`${r.coll}:${r.id}`, r.data]));
        for (const r of live) {
          if (r.coll === 'customers' && r.data) {
            const p = JSON.parse(r.data);
            if (p && p.createdById === ownerId) ownerCustIds.add(r.id);
          }
        }
        for (const r of live) {
          if (r.coll === 'applications' && r.data) {
            const p = JSON.parse(r.data);
            if (p && ((p.customerId && ownerCustIds.has(p.customerId)) || (!p.customerId && p.createdById === ownerId))) {
              ownerAppIds.add(r.id);
            }
          }
        }
        const skippedNewerLedger = new Set();
        for (const r of live) {
          if (r.coll === 'doc') {
            if (docKeys.includes(r.id)) await t.run(Q.delRec, [await incr(t, 'version'), by, ts, r.coll, r.id]);
            continue;
          }
          if (r.coll === 'links') {
            await t.run(Q.delRec, [await incr(t, 'version'), by, ts, r.coll, r.id]);
            continue;
          }
          const p = r.data ? JSON.parse(r.data) : null;
          if (!p) continue;
          const owned = (r.coll === 'customers' && ownerCustIds.has(r.id))
            || (['applications', 'enquiries', 'reminders'].includes(r.coll) && (p.customerId ? ownerCustIds.has(p.customerId) : p.createdById === ownerId))
            || (r.coll === 'ledger' && (p.appId ? ownerAppIds.has(p.appId) : p.createdById === ownerId));
          if (!owned) continue;
          if (preserveNewerLedger && r.coll === 'ledger') {
            const inc = incomingByKey.get(`ledger:${r.id}`);
            const curDate = String(p.updatedAt || p.createdAt || p.date || '');
            const incDate = inc ? String(inc.updatedAt || inc.createdAt || inc.date || '') : '';
            if (!inc || (curDate && incDate && curDate > incDate)) {
              skippedNewerLedger.add(`ledger:${r.id}`);
              continue; // Preserve existing / newer payment ledger entries!
            }
          }
          await t.run(Q.delRec, [await incr(t, 'version'), by, ts, r.coll, r.id]);
        }
        for (const r of records) {
          if (skippedNewerLedger.has(`${r.coll}:${r.id}`)) continue;
          await t.run(Q.upsertRec, [r.coll, r.id, JSON.stringify(r.data), await incr(t, 'version'), by, ts]);
        }
        if (receipt > 0) await raiseTo(t, 'receipt', receipt);
      });
    },
  };
  return repo;
}

module.exports = { create };
