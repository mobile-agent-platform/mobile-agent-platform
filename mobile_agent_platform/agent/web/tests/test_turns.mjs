import { test } from 'node:test';
import assert from 'node:assert';
import { assistantBubbleAfter, durableMessageKey } from '../turns.js';

test('第二轮用户 Prompt 必须关闭上一轮 assistant 气泡', () => {
  const previous = { id: 'assistant-turn-1' };
  assert.equal(assistantBubbleAfter(previous, 'user_message'), null);
  assert.equal(assistantBubbleAfter(previous, 'chat_done'), null);
  assert.equal(assistantBubbleAfter(previous, 'chat_delta'), previous);
});

test('刷新回放优先用稳定的浏览器消息 ID 去重', () => {
  assert.equal(durableMessageKey({client_message_id: 'm1', event_id: 'e1'}), 'm1');
  assert.equal(durableMessageKey({event_id: 'e1'}), 'e1');
});
