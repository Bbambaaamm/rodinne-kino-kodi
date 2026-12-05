const fields = ['event', 'stage', 'error', 'kodi', 'addon', 'provider', 'platform'];

export function monday(timestamp) {
  const day = new Date(timestamp);
  day.setUTCDate(day.getUTCDate() - ((day.getUTCDay() + 6) % 7));
  return day.toISOString().slice(0, 10);
}

export async function readEvents(request, schema) {
  if (request.headers.get('content-type')?.split(';')[0] !== 'application/json'
      || !request.body) return null;
  const reader = request.body.getReader();
  const pieces = [];
  let bytes = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    bytes += value.length;
    if (bytes > 8192) {
      await reader.cancel();
      return null;
    }
    pieces.push(value);
  }
  let rows;
  try {
    rows = JSON.parse(Buffer.concat(pieces).toString('utf8'));
  } catch {
    return null;
  }
  if (!Array.isArray(rows) || rows.length < 1 || rows.length > 20) return null;
  return rows.every((row) => row && Object.keys(row).length === fields.length + 1
      && typeof row.id === 'string' && /^[a-f0-9]{32}$/.test(row.id)
      && fields.every((field) => typeof row[field] === 'string'
        && (schema[field] ? schema[field].includes(row[field])
          : /^\d{1,3}(\.\d{1,3}){0,3}$/.test(row[field]))))
    ? rows : null;
}

export function summarize(week, rows) {
  const counts = new Map();
  for (const row of rows) {
    const key = fields.map((field) => row[field]).join(' | ');
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return [
    '# Technické události Rodinného kina · týden od ' + week + ' UTC',
    '',
    'Celkem ' + rows.length + ' událostí z dobrovolně sdílené diagnostiky.',
    '',
    '| Událost | Krok | Chyba | Kodi | Instalátor | Filmový doplněk | Platforma | Počet |',
    '| --- | --- | --- | --- | --- | --- | --- | ---: |',
    ...[...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .map(([key, count]) => '| ' + key + ' | ' + count + ' |'),
    '',
  ].join('\n');
}
