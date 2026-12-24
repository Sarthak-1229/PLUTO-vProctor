import ws from 'k6/ws';
import { check } from 'k6';

/**
 * WebSocket room signaling heartbeat & resync test.
 * Run against staging: k6 run -e WS_BASE=wss://staging.example.com -e ROOM_ID=... -e ACCESS_TOKEN=... loadtest/ws_rooms.js
 */
export const options = {
  vus: 10,
  duration: '30s',
};

const WS_BASE = (__ENV.WS_BASE || 'ws://127.0.0.1:8000').replace(/\/+$/, '');
const ROOM_ID = __ENV.ROOM_ID || '';
const TOKEN = __ENV.ACCESS_TOKEN || '';

export default function () {
  if (!ROOM_ID || !TOKEN) {
    console.warn('ROOM_ID and ACCESS_TOKEN required for ws_rooms.js');
    return;
  }
  const url = `${WS_BASE}/api/rooms/${ROOM_ID}/ws?token=${encodeURIComponent(TOKEN)}`;
  const res = ws.connect(url, {}, (socket) => {
    socket.on('open', () => socket.send(JSON.stringify({ type: 'ping' })));
    socket.on('message', (data) => {
      if (String(data).includes('pong')) socket.close();
    });
    socket.setTimeout(() => socket.close(), 5000);
  });
  check(res, { 'ws status 101': (r) => r && r.status === 101 });
}
