// Load test: many READERS at once (the common case: lots of people watching a few stories).
// k6 runs "virtual users" (VUs); each one loops: open the story list, open a story (REST
// snapshot), then hold a live WebSocket for a while like a real reader, then start again.
//
//   docker run --rm -i --network host -e BASE=http://127.0.0.1:8080 grafana/k6:0.54.0 run - < tools/load/readers.js
//   (Google Cloud: BASE=http://<load balancer ip from "terraform output public_ip">; more readers: -e PEAK=300)
//
// The thresholds are the pass/fail lines: the run FAILS if p95 latency or the error rate is too high.
import http from 'k6/http';
import ws from 'k6/ws';
import { check, sleep } from 'k6';
import { Counter, Trend } from 'k6/metrics';

const BASE = __ENV.BASE || 'http://127.0.0.1:8080';
const WS_BASE = BASE.replace(/^http/, 'ws');
const PEAK = parseInt(__ENV.PEAK || '100', 10);

const wsMessages = new Counter('ws_messages');
const snapshotTime = new Trend('ws_snapshot_ms', true);

export const options = {
  scenarios: {
    readers: {
      executor: 'ramping-vus',
      stages: [
        { duration: '30s', target: Math.round(PEAK / 4) },   // warm up
        { duration: '1m', target: PEAK },                     // ramp to the peak
        { duration: '2m', target: PEAK },                     // hold it
        { duration: '30s', target: 0 },                       // ramp down
      ],
    },
  },
  thresholds: {
    http_req_failed: ['rate<0.01'],                 // fewer than 1% failed requests
    http_req_duration: ['p(95)<500'],               // 95% of requests answered within 0.5 s
    ws_snapshot_ms: ['p(95)<1000'],                 // a new viewer sees the story within 1 s
    checks: ['rate>0.99'],
  },
};

export function setup() {
  const stories = http.get(`${BASE}/api/stories`).json();
  if (!stories.length) throw new Error('no stories: create one first');
  return { ids: stories.slice(0, 10).map((s) => s.id) };
}

export default function (data) {
  const list = http.get(`${BASE}/api/stories`, { tags: { name: 'list' } });
  check(list, { 'list 200': (r) => r.status === 200 });
  const id = data.ids[Math.floor(Math.random() * data.ids.length)];
  const story = http.get(`${BASE}/api/stories/${id}`, { tags: { name: 'story' } });
  check(story, { 'story 200': (r) => r.status === 200 });

  // a live reader: connect, time the snapshot, then stay 10-20 s receiving updates
  const started = Date.now();
  const res = ws.connect(`${WS_BASE}/ws/stories/${id}`, {}, (socket) => {
    let first = true;
    socket.on('message', () => {
      wsMessages.add(1);
      if (first) { snapshotTime.add(Date.now() - started); first = false; }
    });
    socket.setTimeout(() => socket.close(), 10000 + Math.random() * 10000);
  });
  check(res, { 'ws 101': (r) => r && r.status === 101 });
  sleep(1);
}
