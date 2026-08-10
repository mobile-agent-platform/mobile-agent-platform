"""M2 runner：读 xlsx 用例 → 逐条 Claude Agent 跑 → 回填观测效果+截图 → 出 token/成本汇总。"""

import asyncio
import json
import os
import time
from dataclasses import dataclass, field

from mobile_agent_platform.agent import tools
from mobile_agent_platform.agent.telemetry import PhaseTimer
from claude_agent_sdk import (
    query, ClaudeAgentOptions, AssistantMessage, UserMessage,
    TextBlock, ThinkingBlock, ToolUseBlock, ToolResultBlock, ResultMessage,
)

_SKILL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills", "mobile-testing", "SKILL.md")
DISCIPLINE = open(_SKILL, encoding="utf-8").read()


@dataclass
class Case:
    seq: int
    row: int          # xlsx 行号
    scenario: str
    operation: str
    observe: str


@dataclass
class CaseResult:
    seq: int
    verdict: str = "needs_review"
    observed_effect: str = ""
    evidence: list = field(default_factory=list)
    cost_usd: float = 0.0
    tokens: dict = field(default_factory=dict)
    turns: int = 0
    duration_ms: int = 0
    api_ms: int = 0          # SDK 汇总 duration_api_ms；可能大于总时长，禁止用差值精确推导设备耗时
    api_error_status: int | None = None   # ③底层API HTTP错误码(429/500/529);传输层中断留证
    agent_log: list = field(default_factory=list)


def read_cases(xlsx: str, sheet: str) -> list[Case]:
    # 实际列结构：col1 序号 | col2 操作 | col3 观测点 | col4 观测效果 | col5 截图（无"场景"列）。
    # 场景来源=sheet 表名，存进 case.scenario，_prompt 据此让 agent 判断当前测试场景。
    import openpyxl
    ws = openpyxl.load_workbook(xlsx)[sheet]
    cases = []
    for r in range(2, ws.max_row + 1):
        seq = ws.cell(r, 1).value
        if seq is None:
            continue
        # 跳过 setup 步骤行（序号列含"要求"）
        if "要求" in str(seq):
            continue
        op = ws.cell(r, 2).value      # col2 操作
        ob = ws.cell(r, 3).value      # col3 观测点
        if op is None:
            continue
        cases.append(Case(int(seq), r, sheet, str(op), str(ob or "")))
    return cases


def read_setup_steps(xlsx: str, sheet: str) -> list:
    """'序号列含"要求"的行' = 跑编号用例前要先执行一次的 setup 前置步骤，按序返回 (操作, 观测点)。
    通用：引擎不解析其语义，把步骤原文交通用 agent 执行；具体怎么完成由 agent 及其当前可用的工具决定。"""
    import openpyxl
    ws = openpyxl.load_workbook(xlsx)[sheet]
    steps = []
    for r in range(2, ws.max_row + 1):
        c1 = ws.cell(r, 1).value
        if c1 is None or "要求" not in str(c1):
            continue
        op = ws.cell(r, 2).value
        if op in (None, ""):
            continue
        steps.append((str(op), str(ws.cell(r, 3).value or "")))
    return steps


_LOGIN_KW = ("帐号", "账号", "登录")   # 序号列标签含这些+“要求”=登录前置行(通用"登录要求"概念,非某app业务)


def read_login_requirement(xlsx: str, sheet: str) -> str:
    """返回'登录/账号要求'setup 行的操作文本，供后续用例和非登录 setup 使用。
    这样子 agent 无需为重新读取账号信息而破坏当前测试现场。找不到返回空字符串。
    引擎不解析账号名(那是 app 数据),只按'序号列含 帐号/账号/登录 + 要求'通用识别该行、原样转发其文本。"""
    import openpyxl
    ws = openpyxl.load_workbook(xlsx)[sheet]
    for r in range(2, ws.max_row + 1):
        c1 = ws.cell(r, 1).value
        c1s = str(c1) if c1 is not None else ""
        if "要求" in c1s and any(k in c1s for k in _LOGIN_KW):
            op = ws.cell(r, 2).value
            if op not in (None, ""):
                return str(op)
    return ""


_NOTE_SHEET_KW = ("须知", "需知", "说明", "备注", "注意", "note")   # 须知/需知 两种写法都收


def read_notes(xlsx: str, sheet: str) -> str:
    """收集'本次运行须知'——用户随文件带的自由说明，逐条用例都会看到。两种放法：
      放法A：用例表(sheet)内'序号列不是数字'的行（非用例行）——整行文字当一条须知。
             合法用例(序号为数字)与表头(第1行)天然排除，不会被误收。
      放法B：表名含 须知/说明/备注/note 的整张 sheet——全部非空文字当须知。
    返回拼接文本（可空）。规则见 docs/superpowers/specs 2026-07-10 设计。"""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx)
    frags: list[str] = []

    def _row_text(ws, r: int) -> str:
        vals = [str(ws.cell(r, c).value).strip()
                for c in range(1, ws.max_column + 1)
                if ws.cell(r, c).value not in (None, "")]
        return " ".join(vals)

    # 放法A：用例表内序号非数字的行（跳过表头行 r=1）
    if sheet in wb.sheetnames:
        ws = wb[sheet]
        for r in range(2, ws.max_row + 1):
            c1 = ws.cell(r, 1).value
            is_case = False
            if c1 is not None:
                try:
                    int(c1); is_case = True          # 合法序号 → 用例行
                except (TypeError, ValueError):
                    is_case = False
            if is_case:
                continue
            c1s = str(c1).strip() if c1 is not None else ""
            if "要求" in c1s:                 # '…要求'行是 setup 步骤(run_suite 执行),不当自由须知
                continue
            t = _row_text(ws, r)
            if t:
                frags.append(t)

    # 放法B：命名含关键词的整张 sheet（排除用例表自身）
    for name in wb.sheetnames:
        if name == sheet or not any(kw in name.lower() for kw in _NOTE_SHEET_KW):
            continue
        ws = wb[name]
        for r in range(1, ws.max_row + 1):
            t = _row_text(ws, r)
            if t:
                frags.append(t)

    return "\n".join(frags).strip()


def _prompt(case: Case, total: int, app: str, shots_dir: str, notes: str = "", account_ctx: str = "") -> str:
    shot = os.path.join(shots_dir, f"case{case.seq}.png")
    app_part = f"（{app}）" if app else ""
    if case.scenario.startswith("setup"):
        _sheet = case.scenario.split("·", 1)[1] if "·" in case.scenario else ""
        _sctx = f"当前用例表：{_sheet}（据此判断本次测试场景）。" if _sheet else ""
        _head = (f"你在对安卓真机做移动端测试的前置准备（setup）。{_sctx}"
                 "这是跑编号用例前的一个前置步骤，设备处于当前状态——不要假设前面已执行过用例。")
    else:
        _head = (f"你在对安卓真机做移动端回归测试{app_part}。当前用例表：{case.scenario}"
                 "（据此判断本次测试场景；须知若要求按场景做某事，也据此表名判定）。\n"
                 f"这是第 {case.seq}/{total} 条用例，前面的用例已执行，设备处于流程中间状态。")
    # 把本套件登录上下文注入 prompt，避免子 agent 为重新读取账号而退出当前页面。
    # setup 登录步骤本身不注入，因为它正在建立该上下文。
    _acct = (f"\n【当前设备登录账号】本套件 setup 已核对/切换到位、本次运行内不会变：{account_ctx}"
             "\n——需要账号信息时直接使用该上下文，不要为了重新读取它而退出当前页面、破坏测试现场。"
             if account_ctx else "")
    body = f"""{_head}{_acct}
【这是隔离测试环境中的套件执行】只执行当前这一条用例需要的操作；遇到缺失授权、凭据或高风险动作时调用 ask_human，结果通过 report_result 如实记录。

【用例边界与原子工具交接——最高优先级】
- 前一条用例调用的原子工具可能在内部连续完成“输入→等待页面离开”，从而顺带完成当前用例的操作。每条开始时先核对当前页面：如果已经有硬证据满足本条“观测点”，说明操作已由前一原子工具完成；不要重复操作，直接取证并 report_result(pass)。
- 一旦当前“观测点”得到硬证据，当前用例立即结束。禁止继续执行下一条用例可能包含的动作；下一条会由新的独立 Agent 接手。
- 当前页面已经越过操作起点但恰好等于观测结果，不是 blocked；只有操作未完成且观测点也未满足、又无法恢复时才 blocked。

操作：{case.operation}
观测点：{case.observe}

要求：
1. 先 get_screen 看当前在哪一页，并先判断当前状态是否已经满足“观测点”（webview a11y 可能读错层，必要时 screenshot 以像素为准）；已满足就跳过操作、直接取证通过。
2. 尚未满足才按"操作"执行；用 wait_for 等页面稳定后再核验。**webview 页 wait_for 预期新页文本用短超时(timeout_s=2~3)，别用默认 10s 空转**；没命中（尤其返回 webview_surface=true）就直接 screenshot 视觉核验、**别重试点击、别据此判失败**。
3. 对照"观测点"判断结果；把实际现象写进 observed_effect。
4. 证据截图存到 {shot}（FLAG_SECURE 安全页截图为0字节时，用 get_screen 的 a11y 文本作为证据，evidence 写"a11y:关键文本"）。
5. 只有遇到**真正卡住且自己无法解决**的阻碍（设备未连接、权限未授予、缺少必要值或决策）→ 调 **ask_human** 请求人类指示；仍无法解决再 report_result verdict=blocked。绝不猜测或复用凭据。
6. 最后必须调用 report_result(verdict, observed_effect, evidence_paths)。verdict∈{{pass,fail,blocked,needs_review}}；拿不准/无硬证据→needs_review，别谎报 pass。

【省 token/少轮次】wait_for 已直接返回目标 center，命中后别再 get_screen；能用 find/wait_for 就别全量 get_screen；截图只在 a11y 读不到/错层时拍一次；别反复确认已确认的状态。尽量用最少轮次完成。"""
    if notes:
        body += (f"\n\n【本次运行须知（仅本次生效，与上面纪律冲突时以此为准）】\n{notes}\n"
                 "——若须知要求你在某条件下停止本条用例，请 report_result(verdict=\"blocked\") 并说明，套件会据此停后续。")
    return body


# ---------- 停顿看门狗（只观测，不干预） ----------
# 治的是 fallback_model 覆盖不到的那半边失效：API【静默挂起】——请求发出去、连接开着、既不回也不报错。
# fallback_model 的触发条件是"Repeated 529 Overloaded errors"(见打包 CLI)，必须先有错误码；
# 挂起没有任何信号 → fallback / 重试 / 错误处理都不会被唤醒，只能通过独立心跳识别。
# ⚠️【为什么只观测不中断】中断后若自动重跑整条用例，会重复已完成的设备操作并污染中间态。
#   自动恢复必须先有幂等保护。这里只落事件 + 通知前端。
STALL_WARN_S = float(os.environ.get("STALL_WARN_S", "180"))   # 静默超过多久算停顿
_STALL_TICK_S = 15.0                                          # 多久查一次
_STALL_REPEAT_S = 60.0                                        # 持续停顿时，隔多久再播报一次


async def _stall_watchdog(hb: dict, seq: int, trace_dir: str, emit) -> None:
    """周期检查"距上一条消息多久"，超阈值就落 stall 事件 + 前端心跳提示。随消息循环结束而取消。"""
    from mobile_agent_platform.agent.web import events
    reported = 0.0
    try:
        while True:
            await asyncio.sleep(_STALL_TICK_S)
            silent = time.time() - hb["ts"]
            if silent < STALL_WARN_S:
                reported = 0.0
                continue
            if reported and silent - reported < _STALL_REPEAT_S:
                continue                                   # 别刷屏：持续停顿每 _STALL_REPEAT_S 播一次
            reported = silent
            hb["stalled"] = True
            _turn_log(trace_dir, {"ts": round(time.time(), 3), "type": "stall", "seq": seq,
                                  "silent_s": round(silent, 1), "last_msg_ts": round(hb["ts"], 3)})
            print(f"[run_case {seq}] ⚠ 已静默 {silent / 60:.1f} 分钟（无新轮次，模型侧无响应）", flush=True)
            if emit:
                await emit(events.tool_event(f"stall-{seq}", "⏳ 等待模型响应", status="running",
                                             detail=f"已静默 {silent / 60:.1f} 分钟（无错误码，非设备问题）", seq=seq))
    except asyncio.CancelledError:
        pass


async def _stall_clear(hb: dict, seq: int, trace_dir: str, emit) -> None:
    """收到新消息时调用：若此前报过停顿，落 stall_end 并把前端那行心跳收成 ok。"""
    now = time.time()
    if hb.get("stalled"):
        silent = now - hb["ts"]
        _turn_log(trace_dir, {"ts": round(now, 3), "type": "stall_end", "seq": seq,
                              "silent_s": round(silent, 1)})
        print(f"[run_case {seq}] ✓ 已恢复（本次静默 {silent / 60:.1f} 分钟）", flush=True)
        if emit:
            from mobile_agent_platform.agent.web import events
            await emit(events.tool_event(f"stall-{seq}", "⏳ 等待模型响应", status="ok",
                                         detail=f"已恢复，本次静默 {silent / 60:.1f} 分钟", seq=seq))
        hb["stalled"] = False
    hb["ts"] = now


def _turn_log(trace_dir: str, rec: dict) -> None:
    """原始流B·轮次流:per-case turns.jsonl。SDK 每轮的 usage(每轮token!)/请求了哪些工具/时间戳。
    纯 append 观测;写失败不影响执行。指标离线派生。"""
    try:
        with open(os.path.join(trace_dir, "turns.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass


async def run_case(case: Case, total: int, app: str, shots_dir: str, emit=None, control=None,
                   notes: str = "", account_ctx: str = "", model: str = "", effort: str = "",
                   provider_env: dict | None = None) -> CaseResult:
    from mobile_agent_platform.agent.auth import claude_sdk_env

    srv, allowed = tools.device_server()
    tools.reset_result()
    # 动作留痕：每个 tap/swipe 前后截全分辨率图+落点红十字+屏幕差，落盘到 out_dir/trace/caseN
    trace_dir = os.path.join(os.path.dirname(shots_dir), "trace", f"case{case.seq}")
    tools.set_trace_dir(trace_dir)
    options = ClaudeAgentOptions(
        system_prompt=DISCIPLINE,
        mcp_servers={"device": srv},
        allowed_tools=allowed,
        permission_mode="bypassPermissions",
        max_turns=70,   # 单条用例轮次预算(治系统繁忙重进小程序重试会吃掉轮次的场景)
        strict_mcp_config=True,   # 只用本 device 工具，不加载全局外部 MCP(serena 等)→不弹 serena 窗
        # ↓ 优化①（前缀瘦身）：子 agent 只用 mcp__device__* 手眼工具，
        #   不需要 CC 内置工具/全局 settings/项目 CLAUDE.md/skills 清单。默认(None)会全灌进上下文，
        #   实测每案白背 ~42k token 前缀、还触发 deferred-tool 延迟加载逼子 agent 先调 ToolSearch。
        tools=[],                 # 禁所有 CC 内置工具(Bash/Read/Edit/Glob/Grep/WebFetch/Task…)；mcp 工具不受此影响，仍可用
        setting_sources=[],       # SDK 隔离:不加载 ~/.claude/settings.json / 项目 CLAUDE.md / skills 目录
        skills=[],                # 抑制全部 skill 清单(setting_sources=[] 已隔离文件设置，此为双保险)
        # ↓ 优化②（降低 output token/生成时延）：手机点点点的机械活不吃 xhigh 推理深度。
        #   实测 medium=甜点:v1/v2/v7 整表 pass 持平 xhigh、成本降~72%、时延降~43%(见 ⑦)。
        # Use a portable default across Claude-compatible providers.
        effort=(effort or "high"),
        # 范围A:前端选的套件主模型(别名 opus/sonnet);空=默认(opus)。用别名→CLI 自动解析最新版,不写死版本号。
        model=(model or None),
        # ①治 SDK 传输层偶发中断("error result: success"=底层API 429/500/529,见 types.api_error_status):
        #   主模型限流/过载时,SDK 自动换备用模型接住那次调用,从源头减少 error_during_execution 抛错。
        #   用别名 "haiku"(非写死版本号)→CLI 自动解析最新 Haiku;haiku 最快最便宜,兜过载够用。
        fallback_model="haiku",
        env=dict(provider_env) if provider_env is not None else claude_sdk_env(),
    )
    cr = CaseResult(seq=case.seq)
    prompt = _prompt(case, total, app, shots_dir, notes, account_ctx)
    # 原始流C·用例头:每 case 固定开销的组成(SKILL/notes 大小),供离线算"固定 vs 变动"token
    # effort 一并留档:本条用例实际用的推理深度,供离线按档位分组做成本/时延/通过率 A/B。
    # 记 options 里的实际值(不是入参),入参空时落的是真正生效的 medium,不会记成空。
    _turn_log(trace_dir, {"ts": round(time.time(), 3), "type": "case_start", "seq": case.seq,
                          "skill_chars": len(DISCIPLINE), "notes_chars": len(notes),
                          "prompt_chars": len(prompt), "effort": options.effort})
    timing = PhaseTimer(
        os.path.join(trace_dir, "phase_timing.jsonl"),
        {"scope": "suite", "case_seq": case.seq,
         "execution_id": f"{case.seq}-{time.time_ns()}"},
    )
    timing.mark("case_started")
    turn_i = 0
    sdk_message_i = 0
    first_sdk_message = False
    first_content = False
    last_model = None
    # 停顿看门狗：与消息循环并行跑，只观测不干预（详见 _stall_watchdog 上方注释）
    _hb = {"ts": time.time(), "stalled": False}
    _watch = asyncio.create_task(_stall_watchdog(_hb, case.seq, trace_dir, emit))
    try:
        timing.mark("sdk_query_started")
        async for msg in query(prompt=prompt, options=options):
            sdk_message_i += 1
            message_type = type(msg).__name__
            timing.mark("sdk_message", message_index=sdk_message_i, message_type=message_type)
            if not first_sdk_message:
                timing.mark("first_sdk_message", message_type=message_type)
                first_sdk_message = True
            await _stall_clear(_hb, case.seq, trace_dir, emit)   # 任何消息都算"还活着"
            if control is not None and getattr(control, "stopped", False):
                print(f"[run_case {case.seq}] 收到 stop → 中断本条", flush=True)
                break
            if isinstance(msg, AssistantMessage):
                last_model = getattr(msg, "model", None) or last_model
                if not first_content and getattr(msg, "content", None):
                    timing.mark("first_assistant_content", model=last_model or "")
                    first_content = True
                turn_i += 1
                _turn_log(trace_dir, {
                    "ts": round(time.time(), 3), "type": "turn", "i": turn_i,
                    "model": getattr(msg, "model", None),
                    "tools": [b.name for b in msg.content if isinstance(b, ToolUseBlock)],
                    "text_chars": sum(len(b.text) for b in msg.content if isinstance(b, TextBlock)),
                    "think_chars": sum(len(getattr(b, "thinking", "")) for b in msg.content if isinstance(b, ThinkingBlock)),
                    "usage": msg.usage if isinstance(msg.usage, dict) else None,   # 每轮 in/out/cache_read/cache_write
                })
                for b in msg.content:
                    if isinstance(b, TextBlock) and b.text.strip():
                        cr.agent_log.append(b.text.strip())
                        if emit:
                            await emit({"type": "agent_text", "seq": case.seq, "text": b.text.strip()})
                    elif isinstance(b, ThinkingBlock) and b.thinking.strip() and emit:
                        await emit({"type": "thinking", "seq": case.seq,
                                    "text": b.thinking.strip()})
                    elif isinstance(b, ToolUseBlock) and emit:
                        short_name = str(b.name).split("__")[-1]
                        await emit({
                            "type": "tool_event", "id": b.id, "seq": case.seq,
                            "name": short_name, "status": "running",
                            "args": tools.safe_arg_summary(short_name, b.input),
                        })
            elif isinstance(msg, UserMessage):
                for b in (msg.content if isinstance(msg.content, list) else []):
                    if isinstance(b, ToolResultBlock) and emit:
                        failed = bool(b.is_error)
                        await emit({
                            "type": "tool_event", "id": b.tool_use_id, "seq": case.seq,
                            "name": "", "status": "fail" if failed else "ok",
                            "detail": "执行失败" if failed else "完成",
                        })
            elif isinstance(msg, ResultMessage):
                usage = msg.usage if isinstance(msg.usage, dict) else {}
                timing.mark(
                    "result_received",
                    model=last_model or "",
                    service_tier=usage.get("service_tier", ""),
                    duration_ms=msg.duration_ms,
                    api_ms=msg.duration_api_ms,
                    num_turns=msg.num_turns,
                )
                cr.cost_usd = msg.total_cost_usd or 0.0
                cr.tokens = msg.usage or {}
                cr.turns = msg.num_turns
                cr.duration_ms = msg.duration_ms
                cr.api_ms = msg.duration_api_ms or 0
                # ③观测:api_error_status=底层API HTTP码(429/500/529),仅 is_error+subtype=success 时有值。
                #   落盘留证——下次传输层中断能直接看到是限流/过载/服务端错,并验证 fallback 有没有起效。
                cr.api_error_status = getattr(msg, "api_error_status", None)
                _turn_log(trace_dir, {"ts": round(time.time(), 3), "type": "result",
                                      "duration_ms": msg.duration_ms, "api_ms": msg.duration_api_ms,
                                      "num_turns": msg.num_turns, "cost_usd": msg.total_cost_usd,
                                      "is_error": getattr(msg, "is_error", None),
                                      "api_error_status": getattr(msg, "api_error_status", None),
                                      "usage": msg.usage if isinstance(msg.usage, dict) else None})
    except BaseException as exc:
        timing.mark("query_failed", error_type=type(exc).__name__)
        raise
    finally:
        _watch.cancel()          # 用例结束/中断都要收掉看门狗，别泄漏任务
    lr = tools.LAST_RESULT
    if lr:
        cr.verdict = lr["verdict"]
        cr.observed_effect = lr["observed_effect"]
        cr.evidence = lr["evidence_paths"]
    elif control is not None and getattr(control, "stopped", False):
        # 用户主动取消、正在跑的这条被打断：如实标"已取消"，别混成 needs_review(防"要复核"的假象)
        cr.verdict = "cancelled"
        cr.observed_effect = "(执行被取消，未完成)"
    else:
        cr.verdict = "needs_review"
        cr.observed_effect = "(agent 未调用 report_result)"
    return cr


def writeback(xlsx: str, sheet: str, results: list[CaseResult], cases: list[Case]):
    import openpyxl
    from openpyxl.styles import Alignment
    from openpyxl.drawing.image import Image as XLImage
    from PIL import Image as PImage
    wb = openpyxl.load_workbook(xlsx)
    ws = wb[sheet]
    by_seq = {c.seq: c for c in cases}
    ws.column_dimensions["E"].width = 52
    ws.column_dimensions["F"].width = 24
    for cr in results:
        row = by_seq[cr.seq].row
        mark = {"pass": "✅", "fail": "❌", "blocked": "⏸️", "needs_review": "⚠️", "cancelled": "🚫"}.get(cr.verdict, "")
        ws.cell(row, 5, f"{mark}{cr.verdict} | {cr.observed_effect}").alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[row].height = 110
        img = next((p for p in cr.evidence if p.lower().endswith(".png") and os.path.exists(p) and os.path.getsize(p) > 0), None)
        if img:
            try:
                thumb = img.replace(".png", "_th.png")
                im = PImage.open(img); h = 150; im = im.resize((int(im.width * h / im.height), h)); im.save(thumb)
                ws.add_image(XLImage(thumb), f"F{row}")
            except Exception:
                ws.cell(row, 6, os.path.basename(img))
        elif cr.evidence:
            ws.cell(row, 6, " / ".join(cr.evidence)[:60]).alignment = Alignment(wrap_text=True, vertical="top")
    wb.save(xlsx)


def _persist(out_dir: str, out_xlsx: str, xlsx: str, sheet: str, app: str,
             results: list["CaseResult"], cases: list["Case"]) -> dict:
    """把当前已完成的 results 落盘：回填 xlsx + summary.json + 各 case_log，返回 summary。
    每条 case 跑完就调一次——任一后续 case 崩溃(如工具返回超 1MB 撑破 SDK 缓冲)也不丢已跑结果。"""
    import shutil
    shutil.copy(xlsx, out_xlsx)                       # 每次从原表重拷,再按全部 results 回填(幂等)
    writeback(out_xlsx, sheet, results, cases)
    summary = {
        "sheet": sheet, "app": app, "cases": len(cases),
        "verdicts": {v: sum(1 for r in results if r.verdict == v) for v in ("pass", "fail", "blocked", "needs_review", "cancelled")},
        "total_cost_usd": round(sum(r.cost_usd for r in results), 4),
        "tokens": {
            "input": sum(r.tokens.get("input_tokens", 0) for r in results),
            "output": sum(r.tokens.get("output_tokens", 0) for r in results),
            "cache_read": sum(r.tokens.get("cache_read_input_tokens", 0) for r in results),
        },
        "per_case": [{"seq": r.seq, "verdict": r.verdict, "cost_usd": round(r.cost_usd, 4), "turns": r.turns,
                      "duration_s": round(r.duration_ms/1000), "api_s": round(r.api_ms/1000)} for r in results],
    }
    with open(os.path.join(out_dir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    for r in results:
        with open(os.path.join(out_dir, f"case{r.seq}_log.txt"), "w", encoding="utf-8") as f:
            f.write("\n\n".join(r.agent_log))
    return summary


def _safe_persist(out_dir, out_xlsx, xlsx, sheet, app, results, cases):
    """每条 case 后的增量落盘：落盘本身失败也别拖垮整轮(打印告警、继续跑)。"""
    try:
        return _persist(out_dir, out_xlsx, xlsx, sheet, app, results, cases)
    except Exception as e:
        print(f"  ⚠ 增量落盘失败(不影响继续跑): {e}", flush=True)
        return None


async def run_suite(xlsx: str, sheet: str, app: str, out_dir: str, stop_on_fail: bool = True,
                    max_cases: int = 0, emit=None, control=None, notes: str = "", start_seq: int = 0,
                    model: str = "", effort: str = "", provider_env: dict | None = None):
    shots = os.path.join(out_dir, "shots")
    os.makedirs(shots, exist_ok=True)
    cases = read_cases(xlsx, sheet)
    if start_seq:                                    # 从第 N 条续跑：只留 seq>=start_seq(设备须已在对应中间态)
        cases = [c for c in cases if c.seq >= start_seq]
    if max_cases:
        cases = cases[:max_cases]
    # 本次运行须知 = xlsx 内(放法A行内 + 放法B命名表) + 对话传入的 notes；逐条用例都会带上
    run_notes = "\n".join(t for t in (read_notes(xlsx, sheet), notes) if t).strip()
    # 将登录要求原文作为上下文注入编号用例和其他 setup 步骤；登录步骤本身不注入。
    login_req = read_login_requirement(xlsx, sheet)
    # 本次可用的 UI 步骤脚本（xlsx『步骤脚本』表；没有该表就是空 dict，run_ui_steps 会如实说没脚本）。
    # 每次 run_suite 现读 → 改表格不必重启服务；引擎只搬运，不解析任何流程语义。
    from mobile_agent_platform.agent import uiscripts
    ui_scripts = uiscripts.read_scripts(xlsx)
    tools.set_ui_scripts(ui_scripts)
    if ui_scripts:
        print(f"读到 UI 步骤脚本 {len(ui_scripts)} 个：" +
              "、".join(f"{k}({len(v)}步)" for k, v in ui_scripts.items()))
    print(f"读到 {len(cases)} 条用例（sheet={sheet}，start_seq={start_seq or '从头'}，max_cases={max_cases or '全部'}）")
    if run_notes:
        print(f"本次运行须知：\n{run_notes}")
    if emit:
        await emit({"type": "suite_start", "notes": run_notes,
                    "cases": [{"seq": c.seq, "operation": c.operation, "observe": c.observe} for c in cases]})
    results: list[CaseResult] = []
    stopped_at = None
    out_xlsx = os.path.join(out_dir, os.path.basename(xlsx))   # 增量落盘目标(每条 case 后回填)
    provider_kw = {"provider_env": provider_env} if provider_env is not None else {}

    async def apply_operator_instructions(current_notes: str) -> str:
        """只在 setup/case 边界消费追加指令；绝不打断或改写正在执行的设备动作。"""
        pending = list(getattr(control, "instructions", []) or []) if control is not None else []
        if not pending:
            return current_notes
        del control.instructions[:len(pending)]
        addition = "\n".join(f"[测试人员追加] {item}" for item in pending)
        merged = "\n".join(part for part in (current_notes, addition) if part).strip()
        if emit:
            await emit({"type": "instruction_applied", "instructions": pending,
                        "apply_at": "case_boundary"})
        return merged

    # ---- setup 阶段:按序跑'…要求'前置步骤(通用agent执行);任一失败→全编号用例blocked。续跑跳过。----
    # 引擎不解析步骤语义:只把 setup 文本原文交 run_case,由 agent 及其当前可用的工具完成。
    if start_seq == 0:
        for i, (op, ob) in enumerate(read_setup_steps(xlsx, sheet)):
            if control is not None and getattr(control, "stopped", False):
                break
            if emit:
                await emit({"type": "setup_step", "index": i, "operation": op})
            run_notes = await apply_operator_instructions(run_notes)
            sc = Case(seq=0, row=0, scenario=f"setup·{sheet}", operation=op, observe=ob or "完成")
            # 登录步骤自身在建立账号→不注入；其他 setup 可使用已建立的账号上下文。
            step_acct = "" if (login_req and op == login_req) else login_req
            cr = await run_case(sc, len(cases), app, shots, emit=emit, control=control,
                                notes=run_notes, account_ctx=step_acct, model=model, effort=effort,
                                **provider_kw)
            # setup 子agent 叙述落盘(补观测盲区:setup 步骤原本不写 log,出问题无从查)
            try:
                with open(os.path.join(out_dir, f"setup{i}_log.txt"), "w", encoding="utf-8") as f:
                    f.write(f"[setup步骤{i}] 操作: {op}\n判定: {cr.verdict} | {cr.observed_effect}\n\n" + "\n\n".join(cr.agent_log))
            except Exception:
                pass
            if cr.verdict != "pass":
                stopped_at = f"setup步骤未过({cr.verdict}): {cr.observed_effect}"
                break

    for c in cases:
        if control is not None and getattr(control, "stopped", False):
            print(f"[run_suite] 收到 stop → 在用例{c.seq}前停止，不再跑后续", flush=True)
            break
        if control is not None and getattr(control, "paused", None) is not None:
            await control.paused.wait()  # 暂停时阻塞，resume 时放行
        run_notes = await apply_operator_instructions(run_notes)
        if stopped_at is not None:
            results.append(CaseResult(seq=c.seq, verdict="blocked", observed_effect=f"(前置用例{stopped_at}未通过，跳过)"))
            _safe_persist(out_dir, out_xlsx, xlsx, sheet, app, results, cases)
            continue
        print(f"\n===== 用例{c.seq}: {c.operation[:30]} =====")
        if emit:
            await emit({"type": "case_start", "seq": c.seq, "operation": c.operation, "observe": c.observe})
        try:
            cr = await run_case(c, len(cases), app, shots, emit=emit, control=control,
                                notes=run_notes, account_ctx=login_req, model=model, effort=effort,
                                **provider_kw)
        except Exception as e:
            # 传输/SDK 层异常(如工具返回超 1MB 撑破缓冲、CLI 断流)——不是测试失败:如实记 needs_review、
            # 落盘保住已跑结果、停后续(传输可能已损、续跑多半也崩)。绝不因此丢掉前面 pass 的用例。
            print(f"  ✖ 用例{c.seq} 执行异常中断(非测试失败): {e}", flush=True)
            # "error result" 类=底层API瞬时错误(429/500/529),已配 fallback;确切HTTP码见 trace/caseN/turns.jsonl 的 api_error_status
            hint = "；疑似底层API瞬时错误(429/500/529),已配 fallback_model,HTTP码见 trace/case{}/turns.jsonl".format(c.seq) if "error result" in str(e) else ""
            cr = CaseResult(seq=c.seq, verdict="needs_review", observed_effect=f"(执行异常中断,非测试失败: {e}{hint})")
            results.append(cr)
            _safe_persist(out_dir, out_xlsx, xlsx, sheet, app, results, cases)
            if emit:
                await emit({"type": "case_result", "seq": cr.seq, "verdict": cr.verdict, "observed_effect": cr.observed_effect,
                            "evidence": [], "cost_usd": 0, "turns": 0, "duration_s": 0})
            stopped_at = c.seq
            break
        print(f"  → {cr.verdict} | ${cr.cost_usd:.3f} | {cr.turns}轮 {cr.duration_ms/1000:.0f}s")
        print(f"  观测: {cr.observed_effect[:120]}")
        results.append(cr)
        _safe_persist(out_dir, out_xlsx, xlsx, sheet, app, results, cases)   # 每条落盘,崩溃不丢
        if emit:
            await emit({"type": "case_result", "seq": cr.seq, "verdict": cr.verdict, "observed_effect": cr.observed_effect,
                        "evidence": cr.evidence, "cost_usd": round(cr.cost_usd, 4), "turns": cr.turns, "duration_s": round(cr.duration_ms/1000)})
        if stop_on_fail and cr.verdict in ("fail", "blocked"):
            stopped_at = c.seq
            print(f"  ⛔ 用例{c.seq} {cr.verdict}，停止后续（顺序依赖）")

    # 最终汇总（中途每条已落盘；这里再落一次拿完整 summary 返回）
    summary = _persist(out_dir, out_xlsx, xlsx, sheet, app, results, cases)
    print("\n===== 整轮汇总 =====")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\n回填 xlsx: {out_xlsx}")
    if emit:
        await emit({"type": "suite_done", "summary": summary, "out_xlsx": out_xlsx})
    return summary
