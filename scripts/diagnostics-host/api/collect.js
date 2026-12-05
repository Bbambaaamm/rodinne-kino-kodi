import { get, put, BlobPreconditionFailedError } from '@vercel/blob';
import { timingSafeEqual } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { Readable } from 'node:stream';
import { monday, readEvents, summarize } from '../report.js';

const schema = JSON.parse(await readFile(new URL('../schema.json', import.meta.url), 'utf8'));
const retentionDays = 30;
const weeklyLimit = 2000;
const dayMs = 86_400_000;

function respond(status, body = null) {
  return new Response(body, {
    status,
    headers: { 'Cache-Control': 'no-store', 'Content-Type': 'text/plain; charset=utf-8' },
  });
}

function authorized(request) {
  const key = process.env.KODI_REPORT_KEY;
  if (!key) return false;
  const expected = Buffer.from('Bearer ' + key);
  const actual = Buffer.from(request.headers.get('authorization') ?? '');
  return actual.length === expected.length && timingSafeEqual(actual, expected);
}

const pathname = (week, sample) => (sample ? 'verification/' : 'diagnostics/') + week + '.json';

async function load(week, sample) {
  const blob = await get(pathname(week, sample), { access: 'private', useCache: false });
  return blob ? { etag: blob.blob.etag, rows: await new Response(blob.stream).json() }
    : { etag: null, rows: [] };
}

async function receive(request, now, sample) {
  const rows = await readEvents(request, schema);
  if (!rows) return respond(400);
  const week = monday(now);
  const previous = await Promise.all([7, 14].map((days) => load(monday(now - days * dayMs), sample)));
  const priorIds = new Set(previous.flatMap(({ rows }) => rows.map(({ id }) => id)));
  for (let attempt = 0; attempt < 4; attempt++) {
    const snapshot = await load(week, sample);
    const known = new Set(snapshot.rows.map(({ id }) => id));
    const fresh = rows.filter(({ id }) => {
      if (known.has(id) || priorIds.has(id)) return false;
      known.add(id);
      return true;
    });
    if (!fresh.length) return respond(204);
    if (snapshot.rows.length + fresh.length > weeklyLimit) return respond(429);
    try {
      await put(pathname(week, sample), JSON.stringify([...snapshot.rows, ...fresh]), {
        access: 'private',
        addRandomSuffix: false,
        allowOverwrite: snapshot.etag !== null,
        ifMatch: snapshot.etag ?? undefined,
        contentType: 'application/json',
        ttlDays: retentionDays,
      });
      return respond(204);
    } catch (error) {
      if (!(error instanceof BlobPreconditionFailedError) && snapshot.etag !== null) throw error;
      // Creation with allowOverwrite=false can race another first writer.
      if (snapshot.etag === null && !(await load(week, sample)).etag) throw error;
    }
  }
  return respond(503);
}

async function collect(request) {
  const now = Date.now();
  const params = new URL(request.url).searchParams;
  const sample = params.get('sample') === '1';
  try {
    if (sample && !authorized(request)) return respond(404);
    if (request.method === 'POST') {
      return await receive(request, now, sample);
    }
    if (request.method === 'GET') {
      if (!authorized(request)) return respond(404);
      const current = monday(now);
      const week = params.get('week') ?? monday(now - 7 * dayMs);
      const parsed = Date.parse(week);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(week) || !Number.isFinite(parsed)
          || monday(parsed) !== week || week > current || parsed < now - 30 * dayMs) {
        return respond(400);
      }
      const { rows } = await load(week, sample);
      return respond(200, summarize(week, rows));
    }
    return respond(404);
  } catch {
    // Requests and storage errors can contain credentials. Return a fixed status.
    return respond(503);
  }
}

export default async function handler(incoming, outgoing) {
  if (!outgoing) return collect(incoming);
  let response;
  try {
    const method = incoming.method ?? 'GET';
    const headers = new Headers();
    for (const [name, value] of Object.entries(incoming.headers)) {
      if (value !== undefined) headers.set(name, Array.isArray(value) ? value.join(', ') : value);
    }
    const options = { method, headers };
    if (method === 'POST') {
      options.body = Readable.toWeb(incoming);
      options.duplex = 'half';
    }
    response = await collect(new Request(new URL(incoming.url, 'https://localhost'), options));
  } catch {
    response = respond(400);
  }
  outgoing.writeHead(response.status, Object.fromEntries(response.headers));
  outgoing.end(Buffer.from(await response.arrayBuffer()));
}
