// WS 连接 + 事件分发。对外暴露 api(HTTP 动作)。
import { onChat, resetChatState, restoreTurnState } from './chat.js';
import { onDrawer, resetTurn, resetDrawerState } from './drawer.js';
import { onScreen, onDeviceStatus } from './device.js';
import { onProviderStatus, onSettingsDeviceStatus } from './settings.js';

const J = (u, body) => fetch(u, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
export const api = {
  send: (t, file, effort, clientMessageId) => J('/message', {text: t, ...(file ? {file} : {}), ...(effort ? {effort} : {}), ...(clientMessageId ? {client_message_id: clientMessageId} : {})}),
  respond: a => J('/respond', {answer: a}),
  control: a => J('/control', {action: a}).then(async r => ({ok: r.ok, ...(await r.json())})),
  upload: f => { const fd = new FormData(); fd.append('file', f); return fetch('/upload', {method: 'POST', body: fd}).then(r => r.json()); },
  status: () => fetch('/api/status').then(r => r.json()),
  snapshot: () => fetch('/api/snapshot').then(r => r.json()),
  setModelProvider: (providerId, key, baseUrl='', model='') => J('/api/model-provider', {
    provider_id: providerId,
    api_key: key,
    base_url: baseUrl,
    model,
  }).then(async r => ({ok: r.ok, ...(await r.json())})),
  settingsPlugins: () => fetch('/api/settings/plugins').then(r => r.json()),
  importPluginConfig: (pluginId, f) => {
    const fd = new FormData(); fd.append('file', f);
    return fetch(`/api/settings/plugins/${encodeURIComponent(pluginId)}/import`, {method: 'POST', body: fd})
      .then(async r => ({ok: r.ok, ...(await r.json())}));
  },
  selectDevice: serial => J('/api/device/select', {serial}).then(async r => ({ok: r.ok, ...(await r.json())})),
};

let ws;
let retryMs = 500;
let heartbeat;
let lastEventSeq = 0;
const seenEvents = new Set();

function connect(after=lastEventSeq){
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${scheme}://${location.host}/ws?after=${encodeURIComponent(after || 0)}`);
  ws.onopen = () => {
    retryMs = 500;
    clearInterval(heartbeat);
    heartbeat = setInterval(() => { try { ws.send('p'); } catch (e) {} }, 25000);
  };
  ws.onmessage = onMessage;
  ws.onclose = () => {
    clearInterval(heartbeat);
    setTimeout(connect, retryMs);
    retryMs = Math.min(retryMs * 2, 10000);
  };
}
function onMessage(ev){
  const m = JSON.parse(ev.data);
  dispatch(m);
}
function dispatch(m){
  if (m.event_id){
    if (seenEvents.has(m.event_id)) return;
    seenEvents.add(m.event_id);
  }
  if (m.event_seq) lastEventSeq = Math.max(lastEventSeq, Number(m.event_seq) || 0);
  if (m.type === 'screen') { onScreen(m); return; }
  if (m.type === 'device_status') { onDeviceStatus(m.device); onSettingsDeviceStatus(m.device); return; }
  if (['suite_start', 'case_start', 'case_result', 'suite_done', 'tool_call', 'tool_event'].includes(m.type)) onDrawer(m);
  if (m.type === 'chat_done') resetTurn();
  onChat(m);   // chat 处理 chat_delta/chat_done/tool_call/download_ready/need_human/error
}

async function bootstrap(){
  resetChatState();
  resetDrawerState();
  try {
    const snap = await api.snapshot();
    (snap.events || []).forEach(dispatch);
    lastEventSeq = Math.max(lastEventSeq, Number(snap.last_event_seq) || 0);
    restoreTurnState(Boolean(snap.busy));
    onDeviceStatus(snap.device);
    onSettingsDeviceStatus(snap.device);
  } catch (e) {
    restoreTurnState(false);
  }
  try {
    const s = await api.status();
    onDeviceStatus(s.device);
    onSettingsDeviceStatus(s.device);
    onProviderStatus(s.provider);
  } catch (e) {
    onDeviceStatus({status: 'adb_error', error: '无法读取 Companion 状态'});
  }
  connect(lastEventSeq);
}
bootstrap();
