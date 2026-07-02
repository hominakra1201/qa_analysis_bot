"""Entry point: hand the bot a mission and it drives the game through AltTester until the goal is met.

Prep-only bot: raises match preparation using a structured game map (see missions.py / prompts.py).
It perceives and acts ONLY through AltTester.

Example:
  python main.py --mission prep --target good
"""

import argparse
import os
import sys

from dotenv import load_dotenv

from alt_client import AltClient
from reporter import Reporter
from agent import Agent
from missions import MISSIONS


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description="Autonomous Cricket Manager bot (AltTester-driven)")
    ap.add_argument("--mission", choices=sorted(MISSIONS), default="prep",
                    help="which task to run (default: prep)")
    ap.add_argument("--task", default=None, help="plain-English task description (for the report)")
    # The chosen mission contributes its own args (e.g. --target / --role); resolve --mission first.
    args, _ = ap.parse_known_args()
    mission = MISSIONS[args.mission]
    mission.add_args(ap)
    args = ap.parse_args()

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("ERROR: ANTHROPIC_API_KEY not set. Copy .env.example to .env and fill it in.")
        sys.exit(1)

    host = os.environ.get("ALT_HOST", "127.0.0.1")
    port = int(os.environ.get("ALT_PORT", "13000"))
    model = os.environ.get("MODEL", "claude-haiku-4-5")

    try:
        params = mission.build_params(args)
    except ValueError as e:
        print(f"ERROR: {e}")
        sys.exit(1)
    task = args.task or mission.default_task(params)
    params["task"] = task  # build_system reads it for the report/prompt
    max_steps = int(os.environ.get("MAX_STEPS", mission.default_steps))

    smtp_cfg = {
        "host": os.environ.get("SMTP_HOST", ""),
        "port": os.environ.get("SMTP_PORT", "465"),
        "user": os.environ.get("SMTP_USER", ""),
        "password": os.environ.get("SMTP_PASSWORD", ""),
    }
    reporter = Reporter(smtp_cfg, os.environ.get("REPORT_FROM", ""), os.environ.get("REPORT_TO", ""))

    try:
        bridge = AltClient(host, port)
        # The mission decides which (chatty) rich reads the client should gather.
        bridge.want_texts = mission.needs_texts
        bridge.want_icons = mission.needs_icons
        bridge.text_filter = mission.text_filter
        ping = bridge.ping()
        if not ping.get("ok"):
            raise RuntimeError(ping.get("error", "ping failed"))
    except Exception as e:
        print(f"ERROR: cannot reach the game through AltTester at {host}:{port} ({e}).")
        print("Make sure the AltTester Desktop app is running and connected, the Cricket Manager")
        print("project is open in the Unity Editor in PLAY mode (booted to the HOME screen), and the")
        print("AltTesterPrefab is in the boot scene, then retry.")
        sys.exit(1)

    reporter.log(f"connected to game via AltTester at {host}:{port}; mission={args.mission}; model={model}")
    agent = Agent(bridge, reporter, api_key, model, mission, params, max_steps)
    try:
        agent.run(task)
    finally:
        bridge.close()


if __name__ == "__main__":
    main()
