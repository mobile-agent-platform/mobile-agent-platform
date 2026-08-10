"""持久对话会话：包 claude-agent-sdk 的 ClaudeSDKClient，跨轮保上下文。
send() 流式经 emit 推 chat_delta/tool_call/chat_done；stop() 用 interrupt()。"""
import os
import sys

_WEB = os.path.dirname(os.path.abspath(__file__))       # mobile-agent-platform/agent/web
_AGENT = os.path.dirname(_WEB)                           # mobile-agent-platform/agent
for _p in (_AGENT, _WEB):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from mobile_agent_platform.agent import tools      # noqa: E402  (mobile-agent-platform/agent/tools.py)
from mobile_agent_platform.agent import runner     # noqa: E402
from mobile_agent_platform.agent.web import events     # noqa: E402
from mobile_agent_platform.agent.auth import claude_sdk_env  # noqa: E402
from mobile_agent_platform.agent.telemetry import append_jsonl, utc_ts_ms  # noqa: E402
from claude_agent_sdk import (  # noqa: E402
    ClaudeSDKClient, ClaudeAgentOptions,
    AssistantMessage, UserMessage, TextBlock, ThinkingBlock, ToolUseBlock, ToolResultBlock, ResultMessage,
)


def _result_detail(content) -> str:
    """工具结果内容 → 简短详情(前端 tool_event 的 ok/fail 尾注)。截断,别灌屏。"""
    if isinstance(content, list):
        content = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
    s = str(content or "").replace("\n", " ").strip()
    return (s[:80] + "…") if len(s) > 80 else s

_SYS = (
    runner.DISCIPLINE
    + "\n\n你现在是对话式手机助手：按用户消息实时操作安卓真机(用 device 工具：看→做→等稳→核验)。"
    "需要跑 Excel 测试用例套件时调 run_test_suite；真卡住(设备没连/权限/缺值)调 ask_human。"
    "调 run_test_suite 前，若用户在对话里给了本次执行的须知/特殊规则(如'遇系统繁忙就重进小程序重试三次'、'用测试账号X'、'超时放宽')，"
    "把这些原样填进 run_test_suite 的 notes 参数——它们只本次生效、逐条注入子agent，不用你写死进任何地方。"
    "回答简洁，别废话。"
)


def _summ(tool_name: str, inp) -> str:
    return tools.safe_arg_summary(tool_name, inp) if isinstance(inp, dict) else ""


class ChatSession:
    def __init__(self, emit, provider_env=None):
        self.emit = emit          # async callable(dict)
        self.client = None
        # 主agent(对话档)叙述落盘:补观测盲区(原本只子agent写log,主agent的编排叙述没留档)。
        # 纯文本追加,微秒级、对性能可忽略;每次进程启动一个 dialog-<ts>.log。
        import time as _t
        _ob = (getattr(tools, "RUN_CONTEXT", {}) or {}).get("out_base", os.path.dirname(_AGENT))
        self.log_path = os.path.join(_ob, f"dialog-{_t.strftime('%Y%m%d-%H%M%S')}.log")
        self.trace_dir = os.path.join(_ob, "trace", "interactive")
        srv, allowed = tools.device_server()
        self.options = ClaudeAgentOptions(
            system_prompt=_SYS,
            mcp_servers={"device": srv},
            allowed_tools=allowed,
            max_turns=60,
            strict_mcp_config=True,
            tools=[],
            setting_sources=[],
            skills=[],
            env=dict(provider_env) if provider_env is not None else claude_sdk_env(),
        )

    def _log(self, line: str):
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line.rstrip() + "\n")
        except Exception:
            pass

    async def connect(self):
        self.client = ClaudeSDKClient(options=self.options)
        await self.client.connect()

    async def send(self, text: str, file=None, phase_timer=None):
        if file:
            fn = file.get("filename", "")
            sheets = file.get("sheets") or []
            note = f"（用户上传了文件：{fn}"
            if sheets:
                note += f"；这是 Excel 测试用例，可用工作表：{', '.join(sheets)}。要跑测试就用 run_test_suite(filename, sheet)"
            note += "）\n\n"
            text = note + (text or "")
        self._log(f"\n===== USER =====\n{text}")
        message_i = 0
        first_message = False
        first_content = False
        last_model = ""
        try:
            if phase_timer:
                phase_timer.mark("sdk_query_started")
            await self.client.query(text)
            if phase_timer:
                phase_timer.mark("sdk_query_submitted")
            async for m in self.client.receive_response():
                message_i += 1
                message_type = type(m).__name__
                if phase_timer:
                    phase_timer.mark("sdk_message", message_index=message_i, message_type=message_type)
                    if not first_message:
                        phase_timer.mark("first_sdk_message", message_type=message_type)
                        first_message = True
                if isinstance(m, AssistantMessage):
                    last_model = getattr(m, "model", None) or last_model
                    if phase_timer and not first_content and getattr(m, "content", None):
                        phase_timer.mark("first_assistant_content", model=last_model)
                        first_content = True
                    for b in m.content:
                        if isinstance(b, TextBlock) and b.text.strip():
                            await self.emit(events.chat_delta(b.text.strip()))
                            self._log(f"[主agent] {b.text.strip()}")
                        elif isinstance(b, ThinkingBlock) and getattr(b, "thinking", "").strip():
                            await self.emit(events.thinking(b.thinking.strip()))
                            self._log(f"[主agent·思考] {b.thinking.strip()}")
                        elif isinstance(b, ToolUseBlock) and str(b.name).startswith("mcp__"):
                            short_name = str(b.name).split("__")[-1]
                            safe_args = _summ(short_name, b.input)
                            # tool_event running：按 SDK tool_use_id 键控，结果回来时原地更新为 ok/fail
                            await self.emit(events.tool_event(
                                b.id, short_name, status="running", args=safe_args))
                            self._log(f"[主agent·工具] {short_name}({safe_args})")
                elif isinstance(m, UserMessage):
                    for b in getattr(m, "content", []) or []:
                        if isinstance(b, ToolResultBlock):
                            st = "fail" if getattr(b, "is_error", False) else "ok"
                            await self.emit(events.tool_event(
                                b.tool_use_id, "", status=st, detail=_result_detail(b.content)))
                elif isinstance(m, ResultMessage):
                    usage = m.usage if isinstance(m.usage, dict) else {}
                    if phase_timer:
                        phase_timer.mark(
                            "result_received", model=last_model,
                            service_tier=usage.get("service_tier", ""),
                            duration_ms=m.duration_ms, api_ms=m.duration_api_ms,
                            num_turns=m.num_turns,
                        )
                    append_jsonl(os.path.join(self.trace_dir, "results.jsonl"), {
                        "type": "interactive_result",
                        "ts": utc_ts_ms(),
                        **(phase_timer.identifiers if phase_timer else {}),
                        "model": last_model,
                        "service_tier": usage.get("service_tier", ""),
                        "duration_ms": m.duration_ms,
                        "api_ms": m.duration_api_ms,
                        "num_turns": m.num_turns,
                        "cost_usd": m.total_cost_usd,
                        "is_error": getattr(m, "is_error", None),
                        "api_error_status": getattr(m, "api_error_status", None),
                        "usage": usage,
                    })
                    await self.emit(events.chat_done())
                    break
        except BaseException as exc:
            if phase_timer:
                phase_timer.mark("query_failed", error_type=type(exc).__name__)
            raise

    async def stop(self):
        if self.client:
            try:
                await self.client.interrupt()
            except Exception:
                pass

    async def close(self):
        if self.client:
            try:
                await self.client.disconnect()
            except Exception:
                pass
