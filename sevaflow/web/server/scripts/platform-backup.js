#!/usr/bin/env node
// Full-platform encrypted ops backup (ALL tenants/employees/records) without breaking
// the web UI's strict Rule #40 self-scoped Admin backup endpoint.
// Requires SECRET_KEY env var (AES-256-GCM envelope + SHA-256 integrity checksum).
//
// Usage:
//   node server/scripts/platform-backup.js --out backup.enc.json [--include-users]
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { open } = require('../store');
const { encrypt } = require('../db');

const parseArg = (name, fallback = '') => {
  const idx = process.argv.indexOf(name);
  return idx >= 0 && process.argv[idx + 1] ? process.argv[idx + 1] : fallback;
};
const hasFlag = (name) => process.argv.includes(name);

async function main() {
  if (!process.env.SECRET_KEY) {
    throw new Error('SECRET_KEY environment variable is required to encrypt platform backups.');
  }
  const outPath = parseArg('--out', path.join(process.cwd(), `platform-backup-${new Date().toISOString().slice(0, 10)}.enc.json`));
  const includeUsers = hasFlag('--include-users');
  const d = await open();
  try {
    const records = await d.all('SELECT coll, id, data, version, deleted, updated_by, updated_at FROM records');
    const meta = await d.all('SELECT key, value FROM meta');
    const users = includeUsers
      ? await d.all('SELECT id, username, name, role, pass_hash, aadhaar, mobile, dob, gender, address, photo, signature, details, active, created_by, created_at, last_login FROM users')
      : [];
    const payload = {
      schema: 1,
      kind: 'lws-platform-backup',
      exportedAt: new Date().toISOString(),
      includesUsers: includeUsers,
      users,
      meta,
      records,
    };
    const checksumSha256 = crypto.createHash('sha256').update(JSON.stringify(payload)).digest('hex');
    const envelope = {
      format: 'lws-encrypted-platform-backup-v1',
      exportedAt: payload.exportedAt,
      checksumSha256,
      blob: encrypt(JSON.stringify({ ...payload, checksumSha256 })),
    };
    fs.mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true });
    fs.writeFileSync(outPath, JSON.stringify(envelope, null, 2), 'utf8');
    console.log(JSON.stringify({
      ok: true,
      out: outPath,
      users: users.length,
      records: records.length,
      meta: meta.length,
      checksumSha256,
    }));
  } finally {
    if (d.raw && d.raw.end) await d.raw.end();
    else if (d.raw && d.raw.close) d.raw.close();
  }
}

main().catch((err) => {
  console.error(err.message || err);
  process.exit(1);
});
