// 对话回合的纯状态规则；DOM 渲染只消费这里的决定，便于锁定多轮回归。
export function assistantBubbleAfter(current, eventType){
  return ['user_message', 'chat_done', 'error'].includes(eventType) ? null : current;
}

export function durableMessageKey(event){
  return event.client_message_id || event.event_id || '';
}
