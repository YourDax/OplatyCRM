import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import express from 'express';
import pg from 'pg';

const limit = 900_000;
const path = '/v1/school-aliases';
const empty = JSON.stringify({ version: 1, batches: {} });
const caseFold = JSON.parse(readFileSync(new URL('./case-fold.json', import.meta.url), 'utf8'));

class JournalError extends Error {
  constructor(status) {
    super(`Journal request rejected with status ${status}`);
    this.status = status;
  }
}

function normalize(value) {
  const text = value.normalize('NFKC').replace(/\p{Cf}/gu, '')
    .replace(/[\p{White_Space}\x1c-\x1f]+/gu, ' ').replace(/^ | $/gu, '');
  return Array.from(text, character => caseFold[character] ?? character.toLowerCase())
    .join('').replace(/ё/gu, 'е');
}

function validate(journal) {
  if (journal?.version !== 1 || !journal.batches || Array.isArray(journal.batches)
      || typeof journal.batches !== 'object') {
    throw new JournalError(400);
  }
  for (const [batch, rows] of Object.entries(journal.batches)) {
    if (!/^[0-9a-f]{32}$/u.test(batch) || !Array.isArray(rows) || rows.length === 0) {
      throw new JournalError(400);
    }
    for (const row of rows) {
      if (!Array.isArray(row) || row.length !== 4) throw new JournalError(400);
      const [key, name, alias, parents] = row;
      if (typeof key !== 'string' || !key || typeof name !== 'string' || !name || !name.isWellFormed()
          || normalize(key) !== key || normalize(name) !== key
          || (alias !== null && (typeof alias !== 'string' || !alias.isWellFormed() || !normalize(alias)))
          || !Array.isArray(parents)
          || parents.some(parent => typeof parent !== 'string' || !/^[0-9a-f]{32}:[0-9]+$/u.test(parent))) {
        throw new JournalError(400);
      }
    }
  }
  return journal.batches;
}

function merge(previous, pending) {
  const { batches } = JSON.parse(previous);
  let changed = false;
  for (const [batch, rows] of Object.entries(pending)) {
    if (Object.hasOwn(batches, batch)) {
      if (JSON.stringify(batches[batch]) !== JSON.stringify(rows)) throw new JournalError(409);
      continue;
    }
    batches[batch] = rows;
    changed = true;
  }
  if (!changed) return previous;
  const result = JSON.stringify({ version: 1, batches });
  if (Buffer.byteLength(result) > limit) throw new JournalError(413);
  return result;
}

async function update(pool, pending) {
  const connection = await pool.connect();
  try {
    await connection.query('BEGIN');
    const { rows } = await connection.query('SELECT body FROM school_alias_journal WHERE id = 1 FOR UPDATE');
    const previous = rows[0].body;
    const next = merge(previous, pending);
    if (next !== previous) {
      await connection.query('UPDATE school_alias_journal SET body = $1 WHERE id = 1', [next]);
    }
    await connection.query('COMMIT');
    return next;
  } catch (error) {
    await connection.query('ROLLBACK');
    throw error;
  } finally {
    connection.release();
  }
}

if (!process.env.DATABASE_URL) throw new Error('DATABASE_URL is required');
const pool = new pg.Pool({ connectionString: process.env.DATABASE_URL, max: 3,
  idleTimeoutMillis: 10_000, connectionTimeoutMillis: 12_000, statement_timeout: 5_000 });
pool.on('error', error => console.error('Idle database connection closed', error.code));

let ready;
function ensureJournal() {
  ready ??= (async () => {
    await pool.query('CREATE TABLE IF NOT EXISTS school_alias_journal (id integer PRIMARY KEY, body text NOT NULL)');
    await pool.query('INSERT INTO school_alias_journal VALUES (1, $1) ON CONFLICT DO NOTHING', [empty]);
  })().catch(error => {
    ready = undefined;
    throw error;
  });
  return ready;
}

function sendJournal(res, body) {
  const etag = '"' + createHash('sha256').update(body).digest('hex') + '"';
  return res.type('json').set({ 'Cache-Control': 'no-cache', ETag: etag }).send(body);
}

const app = express();
app.disable('x-powered-by');
app.get('/health', (_req, res) => res.sendStatus(200));
app.get(path, async (_req, res) => {
  await ensureJournal();
  const { rows } = await pool.query('SELECT body FROM school_alias_journal WHERE id = 1');
  sendJournal(res, rows[0].body);
});
app.post(path, express.json({ limit, strict: true }), async (req, res) => {
  const pending = validate(req.body);
  await ensureJournal();
  sendJournal(res, await update(pool, pending));
});
app.all(path, (_req, res) => res.set('Allow', 'GET, HEAD, POST').sendStatus(405));
app.use((error, _req, res, _next) => {
  if ([400, 409, 413, 415].includes(error.status)) return res.sendStatus(error.status);
  console.error('School alias request failed', error.code ?? error.name);
  return res.sendStatus(503);
});
app.listen(Number(process.env.PORT ?? 3000), '0.0.0.0');
