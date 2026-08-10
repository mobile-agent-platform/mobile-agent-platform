"""Phase B CLI 入口：对 xlsx 用例 sheet 跑无人值守回归测试。

用法：
  python -m mobile_agent_platform.agent.run_tests \
    --xlsx examples/example_mobile_suite.xlsx --sheet Example \
    --app Settings --device <adb-serial> --out runs/example
"""

import argparse
import os
import anyio

from mobile_agent_platform.agent import runner


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--xlsx", required=True)
    ap.add_argument("--sheet", required=True)
    ap.add_argument("--app", default="")
    ap.add_argument("--device", default="", help="adb serial；不传时只允许恰好一台 ready 设备")
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-stop-on-fail", action="store_true")
    ap.add_argument("--max-cases", type=int, default=0, help="只跑前N条(0=全部)")
    a = ap.parse_args()

    if a.device:
        os.environ["DEVICE_SERIAL"] = a.device
    os.makedirs(a.out, exist_ok=True)
    anyio.run(runner.run_suite, a.xlsx, a.sheet, a.app, a.out, not a.no_stop_on_fail, a.max_cases)


if __name__ == "__main__":
    main()
