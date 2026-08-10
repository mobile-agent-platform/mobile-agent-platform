// 对话渲染：流式气泡、动作行、上传、下载卡、need_human 浮层。
import { api } from './ws.js';
import { setStatus } from './drawer.js';   // 停止时同步抽屉状态标(drawer 不 import 本模块，无循环)
import { follow } from './scroll.js';
import { assistantBubbleAfter, durableMessageKey } from './turns.js';

const chat = () => document.querySelector('#chat');
let cur = null;   // 当前 assistant 气泡
const toolRows = {};   // tool_event: id → DOM 行(原地更新 running→ok/fail,Claude Code 式)
const userRows = {};   // client_message_id → 用户消息节点；乐观显示与 durable 回放去重

const STATUS_ICON = { running: '⏳', ok: '✓', fail: '✗' };
function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }

// 一次工具调用一行：▸ 名 参数 [图标] 详情；有 cmd 则可折叠看底层命令。按 id 复用同一行(心跳原地刷新)。
function renderToolEvent(ev){
  if (!cur) cur = bubble('assistant');
  let row = toolRows[ev.id];
  if (!row){
    row = document.createElement('div');
    row.className = 'tool-event';
    row.innerHTML = '<div class="te-head"></div><pre class="te-cmd hidden"></pre>';
    row.querySelector('.te-head').onclick = () => row.querySelector('.te-cmd').classList.toggle('hidden');
    cur.appendChild(row);
    toolRows[ev.id] = row;
    row._d = {};   // 保留 name/args/cmd,后续 ok/fail 更新可能只带 status+detail
  }
  const d = row._d;
  if (ev.name) d.name = ev.name;
  if (ev.args) d.args = ev.args;
  if (ev.cmd) d.cmd = ev.cmd;
  row.dataset.status = ev.status;
  const icon = STATUS_ICON[ev.status] || '·';
  const seqTag = ev.seq ? `<b>#${esc(ev.seq)}</b> ` : '';
  const detail = ev.detail ? ` — <span class="te-detail">${esc(ev.detail)}</span>` : '';
  row.querySelector('.te-head').innerHTML =
    `${seqTag}<span class="te-icon">${icon}</span> <b>${esc(d.name)}</b> <span class="te-args">${esc(d.args || '')}</span>${detail}`;
  const cmdEl = row.querySelector('.te-cmd');
  if (d.cmd){ cmdEl.textContent = d.cmd; } else { cmdEl.classList.add('hidden'); }
  toBottom();
}

// 流式跟随底部。状态机在 scroll.js（纯函数可单测）：贴底→跟随，往上翻→脱离，滚回底部→自动恢复。
// ⚠️ 别改回"append 后测 gap 再决定滚不滚"——那样一个高过阈值的块就会永久锁死跟随，见 scroll.js 注释。
const { toBottom, forceBottom } = follow(chat());

function bubble(role){
  const empty = chat().querySelector('.chat-empty');
  if (empty) empty.remove();
  const d = document.createElement('div');
  d.className = 'msg ' + role;
  chat().appendChild(d);
  toBottom();
  return d;
}
function userMsg(t, file, messageId=''){
  if (messageId && userRows[messageId]) return userRows[messageId];
  cur = assistantBubbleAfter(cur, 'user_message'); // 后续 Agent 回复必须创建新气泡，不能续写上一轮
  for (const k in toolRows) delete toolRows[k];
  const d = bubble('user');
  if (messageId){ d.dataset.messageId = messageId; userRows[messageId] = d; }
  if (t){ const p = document.createElement('div'); p.textContent = t; d.appendChild(p); }
  if (file){ const a = document.createElement('div'); a.className = 'attach'; a.textContent = '📎 ' + file.filename; d.appendChild(a); }
  forceBottom();   // 用户刚发消息:无条件滚到底,必须看到自己发的(不受"贴底才跟随"限制)
  requestAnimationFrame(forceBottom); // 等本轮 DOM 高度落定后再锚一次，治第二轮消息未随回复上移
  return d;
}

export function resetChatState(){
  chat().innerHTML = '<div class="chat-empty"><div class="empty-mark" aria-hidden="true"></div><p class="empty-title">开始对话，或上传测试用例</p><p class="empty-sub">发自然语言指令即可实时操作手机；多步任务会在右侧展开执行步骤。</p></div>';
  cur = null;
  for (const k in toolRows) delete toolRows[k];
  for (const k in userRows) delete userRows[k];
}

export function restoreTurnState(busy){
  if (busy){ lock(); showTyping(); }
  else { unlock(); hideTyping(); }
}

let pendingFile = null;   // 已上传、待随下一条消息发出的文件
function renderChip(){
  const box = document.querySelector('#attachments');
  box.textContent = '';
  if (!pendingFile){ box.classList.add('hidden'); return; }
  box.classList.remove('hidden');
  const chip = document.createElement('span'); chip.className = 'chip';
  const name = document.createElement('span'); name.textContent = '📎 ' + pendingFile.filename;
  const x = document.createElement('span'); x.className = 'x'; x.textContent = '✕';
  x.onclick = () => { pendingFile = null; renderChip(); };
  chip.appendChild(name); chip.appendChild(x); box.appendChild(chip);
}
// 方案C：运行中把 ↑ 发送键就地切成 ⏹ 停止键(同一个键,按 dataset.mode 切换语义)。
// 这样发送后中断入口始终可见,不再依赖右侧抽屉是否展开(原 bug:普通对话/单步时抽屉不开→⏸⏹ 藏起来点不到)。
function setSendMode(mode){   // 'send'=↑发送 | 'stop'=⏹停止
  const b = document.querySelector('#sendBtn');
  b.dataset.mode = mode;
  b.textContent = mode === 'stop' ? '⏹' : '↑';
  b.title = mode === 'stop' ? '停止' : '发送';
}
function lock(){ setSendMode('stop'); document.querySelector('#msgInput').placeholder = '套件运行时可输入追加指令并按 Enter；停止请点 ⏹'; }
function unlock(){ setSendMode('send'); document.querySelector('#msgInput').placeholder = '发消息，或上传文件后加说明再发…'; }
function showTyping(){ document.querySelector('#typing').classList.remove('hidden'); }
function hideTyping(){ document.querySelector('#typing').classList.add('hidden'); }
// 停止当前轮：复用后端 /control stop(app.py:157 会 interrupt 外层会话+置 CONTROL.stopped+解锁)。抽屉里的 ⏹ 与此共用同一后端。
export async function stopTurn(){
  setStatus('stopping');
  const resp = await api.control('stop');
  if (!resp.ok){
    const d = bubble('assistant');
    d.style.color = 'var(--amber)';
    d.textContent = '⚠ ' + (resp.error || '停止请求失败');
    toBottom();
  }
  // 保持停止态，直到后端真正发出 chat_done；避免提前换机撞 409。
}

export function onChat(ev){
  if (ev.type === 'user_message' || ev.type === 'operator_instruction'){
    userMsg(ev.text || '', ev.file || null, durableMessageKey(ev));
    if (ev.type === 'operator_instruction'){
      const row = userRows[durableMessageKey(ev)];
      if (row) row.dataset.instruction = 'queued';
    }
  } else if (ev.type === 'chat_delta'){
    if (!cur) cur = bubble('assistant');
    const p = document.createElement('div');
    p.textContent = ev.text;
    cur.appendChild(p);
    toBottom();
  } else if (ev.type === 'chat_done'){
    cur = assistantBubbleAfter(cur, 'chat_done'); hideTyping(); unlock();
    for (const k in toolRows) delete toolRows[k];   // 新一轮工具行不复用旧 id
  } else if (ev.type === 'thinking'){
    if (!cur) cur = bubble('assistant');
    let det = cur.querySelector('details.thinking');
    if (!det){
      det = document.createElement('details'); det.className = 'thinking';
      const s = document.createElement('summary'); s.textContent = '💭 思考过程'; det.appendChild(s);
      const bd = document.createElement('div'); bd.className = 'think-body'; det.appendChild(bd);
      cur.appendChild(det);
    }
    const p = document.createElement('div'); p.textContent = ev.text;
    det.querySelector('.think-body').appendChild(p);
    toBottom();
  } else if (ev.type === 'tool_call'){
    if (!cur) cur = bubble('assistant');
    const a = document.createElement('div');
    a.className = 'actions';
    a.textContent = `▸ ${ev.name} ${ev.summary || ''}`.trim();
    cur.appendChild(a);
    toBottom();
  } else if (ev.type === 'tool_event'){   // Claude Code 式工具行:按 id 原地更新 running→ok/fail
    renderToolEvent(ev);
  } else if (ev.type === 'agent_text'){   // 套件内逐条用例的实时思考/动作叙述
    if (!cur) cur = bubble('assistant');
    const a = document.createElement('div');
    a.className = 'agent-text';
    a.textContent = (ev.seq ? `用例${ev.seq}· ` : '') + ev.text;
    cur.appendChild(a);
    toBottom();
  } else if (ev.type === 'download_ready'){
    const d = bubble('assistant');
    const c = document.createElement('div');
    c.className = 'dl-card';
    c.textContent = '⬇ 下载回填用例 ' + ev.filename;
    c.onclick = () => location = '/download?run_id=' + encodeURIComponent(ev.nested_run_id || ev.run_id || '');
    d.appendChild(c);
    toBottom();   // bubble() 那次是空气泡高度，卡片填完再滚一次才真到底
  } else if (ev.type === 'need_human'){
    showHuman(ev.question);
  } else if (ev.type === 'human_resolved'){
    hideHuman();
  } else if (ev.type === 'warn'){
    // 非致命提醒：本轮还在跑。刻意不动 cur/hideTyping/unlock——
    // 解锁发送键会让用户以为回合结束，再发就撞 /message 的 409 并发护栏。
    const d = bubble('assistant');
    d.style.color = 'var(--amber)';
    d.textContent = '⚠ ' + ev.msg;
    toBottom();
  } else if (ev.type === 'error'){
    const d = bubble('assistant');
    d.style.color = 'var(--fail)';
    d.textContent = '错误: ' + ev.msg;
    cur = assistantBubbleAfter(cur, 'error'); hideTyping(); unlock();
  }
}

async function doSend(){
  const i = document.querySelector('#msgInput');
  const t = i.value.trim();
  if (!t && !pendingFile) return;
  const file = pendingFile;
  const wasBusy = document.querySelector('#sendBtn').dataset.mode === 'stop';
  const messageId = (globalThis.crypto && crypto.randomUUID) ? crypto.randomUUID() : `m-${Date.now()}-${Math.random()}`;
  const optimistic = userMsg(t, file, messageId);
  i.value = ''; pendingFile = null; renderChip(); lock(); showTyping();
  const effort = (document.querySelector('#effortSel') || {}).value || ''; // provider-neutral reasoning effort
  const resp = await api.send(t, file, effort, messageId);
  if (resp && !resp.ok){
    let msg = '发送失败';
    try { msg = (await resp.json()).error || msg; } catch (e) {}
    if (wasBusy){
      optimistic.dataset.instruction = 'rejected';
      const d = bubble('assistant'); d.style.color = 'var(--amber)'; d.textContent = '⚠ ' + msg;
      lock(); showTyping(); forceBottom();
    } else {
      onChat({ type: 'error', msg });
    }
  }
}
document.querySelector('#sendBtn').onclick = () => {
  // 按当前语义分发：停止态点=中断本轮，发送态点=发消息
  if (document.querySelector('#sendBtn').dataset.mode === 'stop') stopTurn();
  else doSend();
};
document.querySelector('#msgInput').addEventListener('keydown', e => {
  // 运行(停止)态时 Enter 不触发停止——避免打字准备下一条时误停；中断只走点击 ⏹
  // 输入法用 Enter 确认候选词时不能发送；keyCode 229 兼容部分浏览器的 IME 事件。
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229){
    e.preventDefault(); doSend();
  }
});
document.querySelector('#fileInput').onchange = async e => {
  const f = e.target.files[0]; if (!f) return;
  const r = await api.upload(f);
  if (r.error){ const d = bubble('assistant'); d.style.color = 'var(--fail)'; d.textContent = '上传失败: ' + r.error; e.target.value = ''; return; }
  pendingFile = { filename: r.filename, sheets: r.sheets || [] };  // 挂起，等下一条消息一起发
  renderChip();
  e.target.value = '';
};

function showHuman(q){
  document.querySelector('#humanQ').textContent = q;
  document.querySelector('#humanModal').classList.remove('hidden');
  document.querySelector('#humanInput').focus();
}
function hideHuman(){
  document.querySelector('#humanModal').classList.add('hidden');
  document.querySelector('#humanInput').value = '';
}
document.querySelector('#humanSubmit').onclick = async () => {
  const v = document.querySelector('#humanInput').value;
  await api.respond(v);
  hideHuman();
};
