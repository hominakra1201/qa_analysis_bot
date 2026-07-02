"""The autonomous decision loop: Claude reasons over live state and chooses each action.

Task-agnostic — the goal, prompt, and completion check come from a Mission (see missions.py).
"""

import json
import os
import time

from anthropic import Anthropic
from langsmith import get_current_run_tree, traceable
from langsmith.wrappers import wrap_anthropic

from tools import TOOLS

# USD per 1M tokens (input, output), matched by substring of the model id. Cache reads bill at
# ~0.10x input and cache writes at ~1.25x input — applied in _log_usage.
_PRICES = {"haiku": (1.0, 5.0), "sonnet": (3.0, 15.0), "opus": (5.0, 25.0), "fable": (10.0, 50.0)}


class Agent:
    def __init__(self, client, reporter, api_key, model, mission, params, max_steps):
        self.client = client
        self.reporter = reporter
        # wrap_anthropic auto-traces every messages.create call to LangSmith when
        # LANGSMITH_TRACING=true; it's a transparent no-op otherwise.
        self.api = wrap_anthropic(Anthropic(api_key=api_key))
        self.model = model
        self.mission = mission
        self.params = params
        self.max_steps = max_steps
        self.messages = []
        self._valid_ids = set()
        # Optional reasoning-depth knob (low|medium|high|max). Off by default = full reasoning.
        # Not supported on Haiku, so it's ignored there.
        self.effort = os.environ.get("EFFORT") or None
        # Running token tally for exact per-run cost reporting.
        self.usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}

    @traceable(run_type="chain", name="sharpness_run")
    def run(self, task):
        # Tag/label this run so missions are filterable in LangSmith (no-op when tracing is off).
        rt = get_current_run_tree()
        if rt is not None:
            rt.extra.setdefault("metadata", {}).update({
                "mission": self.mission.key, "model": self.model,
                "params": self.params, "max_steps": self.max_steps,
            })
            rt.tags = [self.mission.key, self.model]
        # Cache the static prefix (tools render before system, so this one breakpoint caches both).
        system = [{"type": "text", "text": self.mission.build_system(self.params),
                   "cache_control": {"type": "ephemeral"}}]
        state = self._read_until_ready()
        if self._done(state):
            self._report(True, "Goal already satisfied at start.")
            return

        # Content is a list (not a bare string) so a cache breakpoint can be placed on it.
        self.messages.append({
            "role": "user",
            "content": [{"type": "text",
                         "text": f"Begin. Task: {task}\nCurrent state:\n{self._brief_json(state)}"}],
        })

        for step in range(1, self.max_steps + 1):
            self._mark_cache_breakpoint()  # roll the conversation cache point to the latest turn
            resp = self.api.messages.create(**self._create_kwargs(system))
            self._tally(resp.usage)
            self.reporter.log(f"step {step}: running cost ~${self._cost():.4f}")
            self.messages.append({"role": "assistant", "content": self._assistant_blocks(resp)})

            tool_use = next((b for b in resp.content if b.type == "tool_use"), None)
            if tool_use is None:
                text = " ".join(b.text for b in resp.content if b.type == "text")
                self.reporter.log(f"step {step}: model gave no tool call: {text[:160]}")
                self.messages.append({"role": "user", "content": "Call exactly one tool."})
                continue

            if tool_use.name == "finish":
                ok = bool(tool_use.input.get("success"))
                self._report(ok, tool_use.input.get("summary", "(no summary)"))
                return

            result_text = self._handle_tool(step, tool_use)

            new_state = self._read_until_ready()
            if self._done(new_state):
                self._report(True, "Goal reached.")
                return

            payload = f"{result_text}\nNew state:\n{self._brief_json(new_state)}"
            self.messages.append({
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": tool_use.id, "content": payload}],
            })

        self._report(False, f"Reached the {self.max_steps}-step budget without finishing.")

    # ---- request building, caching, and cost accounting ----

    def _create_kwargs(self, system):
        kwargs = {"model": self.model, "max_tokens": 1024, "system": system,
                  "tools": TOOLS, "messages": self.messages}
        # effort isn't accepted by Haiku; only attach it for models that support it.
        if self.effort and "haiku" not in self.model.lower():
            kwargs["output_config"] = {"effort": self.effort}
        return kwargs

    def _mark_cache_breakpoint(self):
        """Keep exactly one rolling cache breakpoint, on the last block of the most recent message.
        Everything before it (the whole prior conversation) is then served from cache on each step."""
        for m in self.messages:
            content = m.get("content")
            if isinstance(content, list):
                for blk in content:
                    if isinstance(blk, dict):
                        blk.pop("cache_control", None)
        content = self.messages[-1].get("content")
        if isinstance(content, list) and content and isinstance(content[-1], dict):
            content[-1]["cache_control"] = {"type": "ephemeral"}

    def _tally(self, usage):
        if not usage:
            return
        self.usage["input"] += getattr(usage, "input_tokens", 0) or 0
        self.usage["output"] += getattr(usage, "output_tokens", 0) or 0
        self.usage["cache_read"] += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.usage["cache_write"] += getattr(usage, "cache_creation_input_tokens", 0) or 0

    def _report(self, ok, summary):
        self._log_usage()
        self.reporter.send_report(ok, summary)

    def _cost(self):
        """Running USD cost from the tally so far (cache reads ~0.10x, writes ~1.25x of input)."""
        u = self.usage
        p_in, p_out = next((v for k, v in _PRICES.items() if k in self.model.lower()), (3.0, 15.0))
        return (u["input"] * p_in + u["cache_write"] * p_in * 1.25
                + u["cache_read"] * p_in * 0.10 + u["output"] * p_out) / 1_000_000

    def _log_usage(self):
        u = self.usage
        cost = self._cost()
        self.reporter.log(
            f"usage: input={u['input']} cache_write={u['cache_write']} "
            f"cache_read={u['cache_read']} output={u['output']} ~${cost:.3f} ({self.model})")

    # ---- helpers ----

    def _brief_json(self, state):
        """Build the mission's compact view, remember which ids are pressable, and serialize it."""
        if not state or state.get("ok") is False:
            self._valid_ids = set()
            note = state.get("error") if state else "no state"
            return json.dumps({"busy": True, "note": note or "state not ready"})
        # Pressable ids are exactly the ids of the on-screen buttons (the ground truth of what can
        # be clicked) — independent of how a mission names them in its brief. Whatever ids a brief
        # surfaces (e.g. openId/bidId) are themselves action ids, so they remain valid.
        self._valid_ids = {a["id"] for a in state.get("actions", []) if isinstance(a.get("id"), int)}
        brief = self.mission.brief(state)
        return json.dumps(brief)

    @traceable(run_type="tool")
    def _handle_tool(self, step, tool_use):
        name = tool_use.name
        args = tool_use.input or {}
        if name == "press_button":
            action_id = args.get("id")
            label = args.get("label", "")
            if action_id not in self._valid_ids:
                self.reporter.log(f"step {step}: REJECTED press id={action_id} ('{label}') - not in current state")
                return f"ERROR: id {action_id} is not pressable in the current state. Re-read 'New state' and pick a valid id."
            res = self.client.press(action_id)
            self.reporter.log(f"step {step}: press id={action_id} '{label}' -> {res}")
            return f"press result: {json.dumps(res)}"
        if name == "wait":
            secs = max(1.0, min(float(args.get("seconds", 2)), 10.0))
            self.reporter.log(f"step {step}: wait {secs}s ({args.get('reason', '')})")
            time.sleep(secs)
            return f"waited {secs}s"
        return f"unknown tool {name}"

    def _assistant_blocks(self, resp):
        blocks = []
        for b in resp.content:
            if b.type == "text":
                blocks.append({"type": "text", "text": b.text})
            elif b.type == "tool_use":
                blocks.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
        return blocks

    def _done(self, state):
        if not state or state.get("ok") is False:
            return False
        return bool(self.mission.is_done(state, self.params))

    def _read_until_ready(self, attempts=6, delay=2.0):
        """Poll state, tolerating transient 'not ready' (main-thread starved) responses."""
        state = self.client.get_state()
        tries = 0
        while (not state or state.get("ok") is False) and tries < attempts:
            self.reporter.log(f"  state not ready ({state.get('error') if state else '—'}); retrying...")
            time.sleep(delay)
            state = self.client.get_state()
            tries += 1
        return state
