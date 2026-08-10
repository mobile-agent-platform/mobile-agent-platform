// 任务步骤抽屉：测试套件用例行 + 通用 tool_call 步骤行。
// 任何多步任务呼起：同一轮内第 2 个 tool_call 自动滑出。
import { api } from './ws.js';

const body = () => document.querySelector('#drawerBody');
let toolCountThisTurn = 0;
let suiteRunning = false;
const teRows = {};   // tool_event: id → 抽屉行(原地更新 running→ok/fail)
const TE_ICON = { running: '⏳', ok: '✓', fail: '✗' };

function open(){ document.querySelector('#app').classList.add('drawer-open'); }

// 运行状态标：running/paused/stopping/stopped/done/idle
const STATUS = {
  running: ['运行中', 'running'], paused: ['已暂停', 'paused'],
  stopping: ['正在停止', 'paused'],
  stopped: ['已停止', 'stopped'], done: ['已完成', 'done'], idle: ['待命', 'idle'],
};
export function setStatus(state){
  const el = document.querySelector('#drawerStatus');
  if (!el) return;
  const [txt, cls] = STATUS[state] || STATUS.idle;
  el.textContent = txt;
  el.className = 'drawer-status ' + cls;
}
function row(html){
  const d = document.createElement('div');
  d.className = 'step';
  d.innerHTML = html;
  body().appendChild(d);
  body().scrollTop = 1e9;
  return d;
}
// 转义 & < > " ' —— 覆盖文本与属性两种上下文，杜绝 innerHTML 注入
function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }

// 每轮开始(chat_done 触发)重置计数，让下一轮重新判定"第2步"
// 每轮结束(chat_done)：重置计数；套件没在跑就置"待命"
export function resetTurn(){ toolCountThisTurn = 0; for (const k in teRows) delete teRows[k]; if (!suiteRunning) setStatus('idle'); }

export function resetDrawerState(){
  body().innerHTML = '';
  toolCountThisTurn = 0;
  suiteRunning = false;
  for (const k in teRows) delete teRows[k];
  setStatus('idle');
}

export function onDrawer(ev){
  if (ev.type === 'tool_call'){
    toolCountThisTurn++;
    row(`<span>▸ ${esc(ev.name)}</span><span>${esc(ev.summary)}</span>`);
    if (toolCountThisTurn >= 2){ open(); if (!suiteRunning) setStatus('running'); }  // 多步任务 → 呼起
  } else if (ev.type === 'tool_event'){
    let r = teRows[ev.id];
    if (!r){ r = row(''); r.classList.add('te'); r._d = {}; teRows[ev.id] = r; open(); }
    const d = r._d;
    if (ev.name) d.name = ev.name;
    if (ev.args) d.args = ev.args;
    r.dataset.status = ev.status;
    const icon = TE_ICON[ev.status] || '·';
    const det = ev.detail ? ` — ${ev.detail}` : '';
    r.innerHTML = `<span>${icon} ${esc(d.name)} ${esc(d.args || '')}${esc(det)}</span>`;
    body().scrollTop = 1e9;
  } else if (ev.type === 'suite_start'){
    toolCountThisTurn = 0; suiteRunning = true; open(); body().innerHTML = ''; setStatus('running');
    (ev.cases || []).forEach(c => {
      const r = row(`<b>#${esc(c.seq)}</b><span>${esc(c.operation)}</span><span class="v running" data-v="${esc(c.seq)}">待运行</span>`);
      r.dataset.seq = c.seq;
    });
  } else if (ev.type === 'case_start'){
    const v = body().querySelector(`[data-v="${ev.seq}"]`);
    if (v){ v.className = 'v running'; v.textContent = '运行中'; }
  } else if (ev.type === 'case_result'){
    const v = body().querySelector(`[data-v="${ev.seq}"]`);
    if (v){ v.className = 'v ' + ev.verdict; v.textContent = ev.verdict + (ev.cost_usd ? ` $${(+ev.cost_usd).toFixed(2)}` : ''); }
  } else if (ev.type === 'suite_done'){
    suiteRunning = false; setStatus('done');
  }
}

document.querySelector('#drawerClose').onclick = () => document.querySelector('#app').classList.remove('drawer-open');
// 步骤抽屉可重新唤起：收起后用顶栏"☰ 步骤"重开(不必重跑任务)
document.querySelector('#drawerToggle').onclick = () => document.querySelector('#app').classList.toggle('drawer-open');
document.querySelector('#stopBtn').onclick = () => {
  // 统一走对话区的停止逻辑；后端 chat_done 前不提前解锁。
  const b = document.querySelector('#sendBtn');
  if (b.dataset.mode === 'stop') b.click();
};
document.querySelector('#pauseBtn').onclick = () => {
  api.control('pause'); setStatus('paused');
  document.querySelector('#pauseBtn').hidden = true;
  document.querySelector('#resumeBtn').hidden = false;
};
document.querySelector('#resumeBtn').onclick = () => {
  api.control('resume'); setStatus(suiteRunning ? 'running' : 'idle');
  document.querySelector('#resumeBtn').hidden = true;
  document.querySelector('#pauseBtn').hidden = false;
};
