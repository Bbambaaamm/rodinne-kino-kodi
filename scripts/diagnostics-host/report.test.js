import assert from 'node:assert/strict';
import test from 'node:test';
import { monday, readEvents, summarize } from './report.js';

const row = {
  id: '0123456789abcdef0123456789abcdef',
  event: 'stream_timeout',
  stage: 'playback',
  error: 'none',
  kodi: '21.3',
  addon: '1.8.29',
  provider: '0.9.27',
  platform: 'windows',
};
const schema = { event: [row.event], stage: [row.stage], error: [row.error], platform: [row.platform] };
const request = (rows) => new Request('https://localhost/events', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(rows),
});

test('accepts only supported technical events in bounded batches', async () => {
  assert.deepEqual(await readEvents(request([row]), schema), [row]);
  assert.equal(await readEvents(request([{ ...row, title: 'Private title' }]), schema), null);
  assert.equal(await readEvents(request([{ ...row, kodi: 'custom https://host/token' }]), schema), null);
  assert.equal(await readEvents(request(Array(21).fill(row)), schema), null);
  assert.equal(await readEvents(request([{ ...row, id: 'a'.repeat(8192) }]), schema), null);
});

test('weekly report contains only aggregations and uses UTC', () => {
  const week = monday(Date.parse('2026-12-07T00:10:00+01:00'));
  assert.equal(week, '2026-11-30');
  const report = summarize(week, [row, { ...row, id: '0123456789abcdef0123456789abcdee' }]);
  assert.match(report, /stream_timeout \| playback \| none \| 21\.3 \| 1\.8\.29 \| 0\.9\.27 \| windows \| 2/);
  assert.ok(!report.includes(row.id));
});
