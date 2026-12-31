#!/usr/bin/env node
// Full-platform encrypted ops restore with SHA-256 verification, dry-run default,
// single DB transaction, and preservation of newer payment ledger entries.
//
// Usage:
//   node server/scripts/platform-restore.js --in backup.enc.json [--apply]
const fs = require('fs');
const crypto = require('crypto');
const { open } = require('../store');
const { decrypt } = require('../db');

const parseArg = (name, fallback = '') => {
  const idx = process.argv.indexOf(name);
  return idx >= 0 && process.argv[idx + 1] ? process.argv[idx + 1] : fallback;
};
const hasFlag = (name) => process.argv.includes(name);

function computeChecksum(obj) {
  const copy = { ...obj };
  delete copy.checksumSha256;
  return crypto.createHash('sha256').update(JSON.stringify(copy)).digest('hex');
}

async function main() {
  const inPath = parseArg('--in');
  const apply = hasFlag('--apply');
  if (!inPath) throw new Error('Pass --in <backup.enc.json>');
  if (!process.env.SECRET_KEY) {
    throw new Error('SECRET_KEY environment variable is required to decrypt platform backups.');
  }
  const env = JSON.parse(fs.readFileSync(inPath, 'utf8'));
  if (env.format !== 'lws-encrypted-platform-backup-v1' || typeof env.blob !== 'string') {
    throw new Error('Invalid encrypted platform backup format.');
  }
  const plain = decrypt(env.blob);
  if (!plain) throw new Error('Failed to decrypt backup (wrong SECRET_KEY or corrupted file).');
  const payload = JSON.parse(plain);
  if (payload.kind !== 'lws-platform-backup' || !Array.isArray(payload.records)) {
    throw new Error('Invalid decrypted platform backup payload.');
  }
  const want = payload.checksumSha256 || env.checksumSha256;
  if (!want || computeChecksum(payload) !== want) {
    throw new Error('Backup integrity checksum mismatch — aborting restore.');
  }

  const d = await open();
  try {
    const summary = {
      mode: apply ? 'APPLY' : 'DRY_RUN',
      usersToUpsert: 0,
      recordsToInsert: 0,
      recordsToUpdate: 0,
      skippedNewerLedger: 0,
      metaToUpsert: 0,
    };
    const run = async (t) => {
      for (const u of payload.users || []) {
        const ex = await t.get('SELECT id FROM users WHERE id = ?', [u.id]);
        if (!ex) {
          summary.usersToUpsert++;
          if (apply) {
            await t.run(
              'INSERT INTO users(id, username, name, role, pass_hash, aadhaar, mobile, dob, gender, address, photo, signature, details, active, created_by, created_at, last_login) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
              [u.id, u.username, u.name, u.role, u.pass_hash, u.aadhaar || null, u.mobile || null, u.dob || null, u.gender || null, u.address || null, u.photo || null, u.signature || null, u.details || null, Number(u.active ?? 1), u.created_by || null, u.created_at, u.last_login || null],
            );
          }
        }
      }
      for (const r of payload.records || []) {
        const ex = await t.get('SELECT data, version, deleted FROM records WHERE coll = ? AND id = ?', [r.coll, r.id]);
        if (!ex) {
          summary.recordsToInsert++;
          if (apply) {
            await t.run(
              'INSERT INTO records(coll, id, data, version, deleted, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
              [r.coll, r.id, r.data, Number(r.version || 1), Number(r.deleted || 0), r.updated_by || 'restore', r.updated_at || new Date().toISOString()],
            );
          }
          continue;
        }
        if (r.coll === 'ledger' && ex.data && !ex.deleted) {
          const curObj = JSON.parse(ex.data);
          const incObj = r.data ? JSON.parse(r.data) : null;
          const curTs = String(curObj.updatedAt || curObj.createdAt || curObj.date || '');
          const incTs = incObj ? String(incObj.updatedAt || incObj.createdAt || incObj.date || '') : '';
          if (!incObj || (curTs && incTs && curTs > incTs)) {
            summary.skippedNewerLedger++;
            continue;
          }
        }
        if (Number(r.version || 0) > Number(ex.version || 0)) {
          summary.recordsToUpdate++;
          if (apply) {
            await t.run(
              'UPDATE records SET data = ?, version = ?, deleted = ?, updated_by = ?, updated_at = ? WHERE coll = ? AND id = ?',
              [r.data, Number(r.version || 1), Number(r.deleted || 0), r.updated_by || 'restore', r.updated_at || new Date().toISOString(), r.coll, r.id],
            );
          }
        }
      }
      for (const m of payload.meta || []) {
        const ex = await t.get('SELECT value FROM meta WHERE key = ?', [m.key]);
        let upd = !ex;
        if (ex && (m.key === 'version' || m.key === 'receipt')) {
          upd = Number(m.value) > Number(ex.value);
        }
        if (upd) {
          summary.metaToUpsert++;
          if (apply) {
            await t.run(
              'INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value',
              [m.key, String(m.value)],
            );
          }
        }
      }
    };
    if (apply) await d.tx(run);
    else await run(d);
    console.log(JSON.stringify(summary));
  } finally {
    if (d.raw && d.raw.end) await d.raw.end();
    else if (d.raw && d.raw.close) d.raw.close();
  }
}

main().catch((err) => {
  console.error(err.message || err);
  process.exit(1);
});
