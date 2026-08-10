"""
mobile-agent-platform 的命令行壳：在不经 MCP 的情况下直接调用手眼工具。
用法：
  python cli.py get_screen [--no-filter]
  python cli.py get_focused_app
  python cli.py save_screenshot <path>
  python cli.py tap <x> <y>
  python cli.py tap_element --rid <resource_id> | --text <text> [--index N]
  python cli.py swipe <x1> <y1> <x2> <y2> [duration_ms]
  python cli.py input_text <text>
  python cli.py press_key <back|home|enter|delete>
  python cli.py long_press <x> <y> [duration_ms]
  python cli.py launch_app <package>
  python cli.py stop_app <package>
输出统一为 JSON，便于大脑解析。
"""

import json
import sys

from mobile_agent_platform import server


def main(argv: list[str]) -> int:
    if not argv:
        print(json.dumps({"error": "需要子命令"}, ensure_ascii=False))
        return 1
    cmd, args = argv[0], argv[1:]

    if cmd == "get_screen":
        filter_useful = "--no-filter" not in args
        out = server.get_screen(filter_useful=filter_useful)
    elif cmd == "find":
        text = args[args.index("--text") + 1] if "--text" in args else ""
        rid = args[args.index("--rid") + 1] if "--rid" in args else ""
        out = server.find(text=text, resource_id=rid, clickable_only="--clickable" in args)
    elif cmd == "wait_for":
        text = args[args.index("--text") + 1] if "--text" in args else ""
        rid = args[args.index("--rid") + 1] if "--rid" in args else ""
        timeout = float(args[args.index("--timeout") + 1]) if "--timeout" in args else 10.0
        out = server.wait_for(text=text, resource_id=rid, timeout_s=timeout)
    elif cmd == "get_focused_app":
        out = {"focused_app": server.get_focused_app()}
    elif cmd == "save_screenshot":
        out = server.save_screenshot(args[0])
    elif cmd == "tap":
        out = server.tap(int(args[0]), int(args[1]))
    elif cmd == "tap_element":
        rid = args[args.index("--rid") + 1] if "--rid" in args else ""
        text = args[args.index("--text") + 1] if "--text" in args else ""
        index = int(args[args.index("--index") + 1]) if "--index" in args else 0
        out = server.tap_element(resource_id=rid, text=text, index=index)
    elif cmd == "swipe":
        dur = int(args[4]) if len(args) > 4 else 300
        out = server.swipe(int(args[0]), int(args[1]), int(args[2]), int(args[3]), dur)
    elif cmd == "input_text":
        out = server.input_text(" ".join(args))
    elif cmd == "tap_digits":
        out = server.tap_digits(args[0], tap_confirm="--confirm" in args)
    elif cmd == "press_key":
        out = server.press_key(args[0])
    elif cmd == "long_press":
        dur = int(args[2]) if len(args) > 2 else 800
        out = server.long_press(int(args[0]), int(args[1]), dur)
    elif cmd == "launch_app":
        out = server.launch_app(args[0])
    elif cmd == "stop_app":
        out = server.stop_app(args[0])
    else:
        out = {"error": f"未知子命令: {cmd}"}

    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
