"""Home-screen stress / fuzz tester for Cricket Manager (Unity), driven through AltTester.

WHAT IT DOES
  Rapidly clicks random buttons on the game's HOME screen (like a user mashing the UI), and after
  each click checks whether it is still on the home hub. If a click navigated away, it records WHICH
  button caused it, then presses a bottom-nav tab (the "lower panel") to bounce back home and keeps
  going. Meanwhile it tails Unity's Editor.log and attributes any exception/error to the button that
  was clicked just before it appeared. Runs for a fixed duration, then prints + logs + emails a report
  of coverage and faults.

CHANNEL
  Native AltTester driver (`pip install AltTester-Driver`), same as the other bots. It only READS UI
  fields and performs real UI clicks (AltObject.click()) — nothing is injected into the Unity project.
  The game must be in Play mode with the AltTester Desktop app connected on 127.0.0.1:13000.

HOME MODEL (discovered live)
  Scene = "HOME"; the hub is Canvas/SafeAreaHomeScreen/HomeScreen with a persistent bottom nav bar
  `HomeScreenBottomNavBar` (tabs: Market, Squad, Match, Practice, Stadium). "Home" = scene HOME AND
  the bottom nav present. Any of the 5 hub pages counts as home, so fuzzing naturally roams all tabs.

USAGE
  python fuzzer.py --minutes 3
  python fuzzer.py --minutes 1 --home-tab Match --delay-ms 60 --refresh-every 8

EMAIL (optional; set env vars or it just prints + writes a logfile)
  SMTP_HOST, SMTP_PORT (default 465), SMTP_USER, SMTP_PASSWORD, REPORT_FROM, REPORT_TO
"""

import argparse
import datetime
import os
import random
import re
import smtplib
import ssl
import time
from collections import defaultdict
from email.mime.text import MIMEText

from alttester import AltDriver, By

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 13000

# A screen counts as "home" when the bottom nav bar is on screen and the scene is the home scene.
NAV_BAR_TOKEN = "HomeScreenBottomNavBar"
HOME_SCENE_TOKEN = "HOME"

# The game keeps scene=HOME but stacks full sub-screens / blocking modals ON TOP of the hub (the nav
# bar often stays visible underneath). When any of these path markers is present we treat ourselves as
# OFF the clean hub and bounce back (close the modal / press a nav tab). This is what makes "if the
# screen changes, return home" work, and stops the fuzzer from wandering deep into a sub-screen.
OVERLAY_TOKENS = ("/Screens/", "(Clone)", "LevelUpPanel", "SettingsPanel", "IAPPostPurchase")
# Controls that get us out of a sub-screen / modal, checked against a button's label+path (lowercased).
BACK_TOKENS = ("close", "back", "return", "exit", "cancel", "btn - x", "/x", "cross", "dismiss")

# Never treat AltTester's own overlay as a game button.
_ALT_OVERLAY = ("AltTesterPrefab", "AltDialog")

# GameObject-name prefixes that are structural, not part of the human label.
_PREFIXES = ("txt - ", "btn - ", "cont - ", "img - ", "Btn - ", "Txt - ", "btn-")

# Lines in Editor.log that we treat as faults. Matches real exception TYPE names (e.g.
# NullReferenceException), asserts, and compile errors -- but NOT the substring "Exception" inside
# harmless counters like the game's own `loopExceptions=0` INFO log (the \b after "Exception" fails
# there because it is followed by 's'). We also skip INFO/DEBUG lines outright (see faults_in).
_FAULT_RE = re.compile(r"[A-Za-z]*Exception\b|error CS\d+|Assertion failed|Fatal error", re.IGNORECASE)
# Log lines from the game's own leveled logger that are never faults.
_INFO_RE = re.compile(r"\b(INFO|DEBUG|TRACE|VERBOSE)\b\s*-")
# Rich-text/color tags Unity's custom logger wraps lines in; stripped before matching.
_TAG_RE = re.compile(r"<[^>]+>")
# Stack-trace continuation lines, so we capture a whole fault block, not just its first line.
_STACK_RE = re.compile(r"^\s*(at |UnityEngine\.|System\.|\(at |--- End of)")


def _clean_label(name):
    s = name or ""
    for p in _PREFIXES:
        if s.startswith(p):
            return s[len(p):].strip()
    return s.strip()


# --------------------------------------------------------------------------------------------------
# AltTester connection: snapshot the current screen's buttons + click them.
# --------------------------------------------------------------------------------------------------
class Game:
    def __init__(self, host, port, timeout=20):
        self.driver = AltDriver(host=host, port=port, timeout=timeout)
        self._objs = {}  # id -> AltObject from the latest snapshot (click cached objects = 1 round-trip)

    def close(self):
        try:
            self.driver.stop()
        except Exception:
            pass

    def scene(self):
        try:
            return self.driver.get_current_scene()
        except Exception:
            return "?"

    def snapshot(self):
        """Return {scene, is_home, buttons:[{id,label,path}]} and cache the AltObjects for clicking."""
        scene = self.scene()
        els = self.driver.get_all_elements()
        name_parent = {}
        for e in els:
            d = e._data
            name_parent[d["transformId"]] = (d["name"], d.get("transformParentId", 0))

        def path_of(tid):
            parts, seen = [], 0
            while tid and tid in name_parent and seen < 60:
                nm, pid = name_parent[tid]
                parts.append(nm)
                tid, seen = pid, seen + 1
            return "/".join(reversed(parts))

        btns = self.driver.find_objects(By.COMPONENT, "Button")
        self._objs = {}
        buttons = []
        for b in btns:
            d = b._data
            path = path_of(d["transformId"])
            if any(tok in path for tok in _ALT_OVERLAY):
                continue
            bid = d["id"]
            self._objs[bid] = b
            label = _clean_label(d["name"]) or d["name"]
            buttons.append({"id": bid, "label": label[:60], "path": path})

        nav_present = any(NAV_BAR_TOKEN in b["path"] for b in buttons)
        overlay = any(any(tok in b["path"] for tok in OVERLAY_TOKENS) for b in buttons)
        in_scene = HOME_SCENE_TOKEN in scene.upper()
        return {
            "scene": scene,
            "buttons": buttons,
            "nav_present": nav_present,
            "overlay": overlay,
            # "home" = on the clean hub: right scene, nav bar there, and no sub-screen/modal on top.
            "home": in_scene and nav_present and not overlay,
        }

    def nav_buttons(self, snap):
        """The bottom-nav tabs from a snapshot, if present."""
        return [b for b in snap["buttons"] if NAV_BAR_TOKEN in b["path"]]

    def back_buttons(self, snap):
        """Best-guess back/close/exit buttons for recovering from a non-home sub-screen or modal.
        Prefer ones that live INSIDE the active overlay so we close the thing that's on top."""
        out = []
        for b in snap["buttons"]:
            hay = (b["label"] + " " + b["path"]).lower()
            if any(k in hay for k in BACK_TOKENS):
                in_overlay = any(tok in b["path"] for tok in OVERLAY_TOKENS)
                out.append((0 if in_overlay else 1, b))  # overlay-local closers first
        return [b for _, b in sorted(out, key=lambda x: x[0])]

    def click(self, bid):
        """Click a cached button object. Returns (ok, err)."""
        obj = self._objs.get(bid)
        try:
            if obj is None:
                obj = self.driver.find_object(By.ID, str(bid))
            obj.click()
            return True, None
        except Exception as e1:
            try:
                self.driver.find_object(By.ID, str(bid)).tap()
                return True, None
            except Exception as e2:
                return False, f"{e1} / {e2}"


# --------------------------------------------------------------------------------------------------
# Editor.log tail: read only newly-appended text and pull out fault blocks.
# --------------------------------------------------------------------------------------------------
class LogTail:
    def __init__(self, path):
        self.path = path
        self.pos = 0
        if path and os.path.exists(path):
            self.pos = os.path.getsize(path)  # start at end: ignore everything before the run

    def read_new(self):
        if not self.path or not os.path.exists(self.path):
            return ""
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                data = f.read()
                self.pos = f.tell()
            return data.decode("utf-8", errors="replace")
        except Exception:
            return ""

    def faults_in(self, text):
        """Return a list of fault blocks (first matching line + following stack lines)."""
        blocks, lines, i = [], text.splitlines(), 0
        while i < len(lines):
            clean = _TAG_RE.sub("", lines[i])
            if _INFO_RE.search(clean):        # the game's own INFO/DEBUG logger -> never a fault
                i += 1
                continue
            if _FAULT_RE.search(clean):
                block = [clean.strip()]
                j = i + 1
                while j < len(lines) and (_STACK_RE.match(lines[j]) or lines[j].strip() == ""):
                    if lines[j].strip():
                        block.append(lines[j].strip())
                    j += 1
                    if len(block) >= 12:  # cap block size
                        break
                blocks.append("\n".join(block))
                i = j
            else:
                i += 1
        return blocks


# --------------------------------------------------------------------------------------------------
# The fuzzer.
# --------------------------------------------------------------------------------------------------
class Fuzzer:
    def __init__(self, game, log, args):
        self.g = game
        self.log = log
        self.a = args
        self.report = []  # human-readable run transcript

        # coverage / stats keyed by button path (stable, unique per element)
        self.clicks = defaultdict(int)       # path -> times clicked
        self.labels = {}                     # path -> last-seen label
        self.navigated = defaultdict(int)    # path -> times it took us off home
        self.faults = []                     # {path,label,scene,block}
        self.stuck = []                      # {scene, note}
        self.total_clicks = 0
        self.click_errors = 0

    def say(self, msg):
        line = f"[{datetime.datetime.now():%H:%M:%S}] {msg}"
        print(line, flush=True)
        self.report.append(line)

    def run(self):
        deadline = time.time() + self.a.minutes * 60
        snap = self.g.snapshot()
        self.say(f"start: scene={snap['scene']} home={snap['home']} buttons={len(snap['buttons'])}")
        if not snap["home"]:
            self.say("not on clean hub at start -> bouncing")
            snap = self.bounce_home(snap, cause=None)

        since_refresh = 0
        last = None  # the most recently clicked button (for attributing a screen change)
        while time.time() < deadline:
            # Refresh the cached button set periodically or when empty, to follow hub page switches.
            if since_refresh >= self.a.refresh_every or not snap["buttons"]:
                snap = self.g.snapshot()
                if not snap["home"]:
                    snap = self.bounce_home(snap, cause=last)
                since_refresh = 0

            # Fuzz the hub buttons. De-prioritise the nav tabs so we exercise page content, not just
            # the tab bar, but keep them in the pool (they're home-screen buttons too).
            content = [b for b in snap["buttons"] if NAV_BAR_TOKEN not in b["path"]]
            navs = [b for b in snap["buttons"] if NAV_BAR_TOKEN in b["path"]]
            pool = content if (content and random.random() < 0.85) else (navs or content or snap["buttons"])
            if not pool:
                snap = self.bounce_home(snap, cause=last)
                continue
            btn = random.choice(pool)
            last = btn

            ok, err = self.g.click(btn["id"])
            self.total_clicks += 1
            since_refresh += 1
            self.clicks[btn["path"]] += 1
            self.labels[btn["path"]] = btn["label"]

            # human-ish pacing
            time.sleep((self.a.delay_ms + random.randint(0, 80)) / 1000.0)

            # any faults logged right after this click?
            new_text = self.log.read_new()
            for block in self.log.faults_in(new_text):
                self.faults.append({"path": btn["path"], "label": btn["label"],
                                    "scene": self.g.scene(), "block": block})
                self.say(f"FAULT after '{btn['label']}': {block.splitlines()[0][:120]}")

            if not ok:
                self.click_errors += 1
                # a failed click usually means the element went stale (screen changed) -> re-check
                snap = self.g.snapshot()
                if not snap["home"]:
                    snap = self.bounce_home(snap, cause=btn)
                since_refresh = 0

        self.say(f"time up after {self.total_clicks} clicks")

    def record_navigation(self, btn, snap):
        if not btn:
            return
        self.navigated[btn["path"]] += 1
        where = "overlay" if snap["overlay"] else f"scene={snap['scene']}"
        self.say(f"'{btn['label']}' left the hub -> {where}")

    def bounce_home(self, snap, cause):
        """Get back to the clean home hub after a click opened a sub-screen/modal or left the scene.

        Strategy per round: if there's a close/back control (preferring one inside the active overlay)
        press it; else press the configured bottom-nav tab to reset the page; else just settle. A short
        wait + re-snapshot each round absorbs transient animation frames so they don't count as stuck.
        """
        if not snap["home"]:
            self.record_navigation(cause, snap)
        prev_sig = None
        for _ in range(8):
            if snap["home"]:
                return snap
            backs = self.g.back_buttons(snap)
            navs = self.g.nav_buttons(snap)
            target = None
            if backs:
                target = backs[0]
            elif navs:
                target = next((n for n in navs if n["label"].lower() == self.a.home_tab.lower()), navs[0])
            if target is not None:
                self.g.click(target["id"])
            time.sleep(0.35)  # let the transition settle
            snap = self.g.snapshot()
            # If nothing about the screen is changing across rounds, we're genuinely stuck.
            sig = (snap["scene"], snap["nav_present"], snap["overlay"], len(snap["buttons"]))
            if sig == prev_sig and target is None:
                break
            prev_sig = sig
        if not snap["home"]:
            self._record_stuck(snap, cause)
        return snap

    def _record_stuck(self, snap, cause):
        sig = (snap["scene"], snap["overlay"], len(snap["buttons"]))
        note = (f"could not return to clean hub (overlay={snap['overlay']}, "
                f"nav={snap['nav_present']}, buttons={len(snap['buttons'])})")
        # de-dup identical stuck signatures so one sticky screen isn't logged dozens of times
        for s in self.stuck:
            if s["sig"] == sig:
                s["count"] += 1
                return
        cause_lbl = cause["label"] if cause else "?"
        self.stuck.append({"sig": sig, "scene": snap["scene"], "note": note,
                           "cause": cause_lbl, "count": 1})
        self.say(f"STUCK after '{cause_lbl}': {note}")
        return snap

    # ---- reporting ----
    def summary(self):
        covered = len(self.clicks)
        lines = []
        lines.append("=" * 70)
        lines.append("HOME-SCREEN FUZZ REPORT")
        lines.append("=" * 70)
        lines.append(f"duration:        {self.a.minutes} min")
        lines.append(f"total clicks:    {self.total_clicks}")
        lines.append(f"click errors:    {self.click_errors}")
        lines.append(f"buttons clicked: {covered} unique")
        lines.append(f"faults found:    {len(self.faults)}")
        lines.append(f"stuck screens:   {len(self.stuck)} distinct "
                     f"({sum(s['count'] for s in self.stuck)} events)")
        lines.append("")
        lines.append("--- coverage (button : clicks, times-it-left-the-hub) ---")
        for path in sorted(self.clicks, key=lambda p: -self.clicks[p]):
            lab = self.labels.get(path, "?")
            lines.append(f"  {self.clicks[path]:>4}x  nav={self.navigated.get(path,0):<3} {lab!r:32} {path}")
        if self.faults:
            lines.append("")
            lines.append("--- FAULTS (button -> Editor.log) ---")
            for f in self.faults:
                lines.append(f"  button={f['label']!r} scene={f['scene']}")
                lines.append(f"    path={f['path']}")
                for bl in f["block"].splitlines():
                    lines.append(f"      {bl}")
                lines.append("")
        if self.stuck:
            lines.append("--- STUCK SCREENS (could not bounce back to hub) ---")
            for s in self.stuck:
                lines.append(f"  x{s['count']:<3} cause={s['cause']!r} scene={s['scene']}  {s['note']}")
        return "\n".join(lines)


def email_report(subject, body):
    host = os.environ.get("SMTP_HOST")
    to = os.environ.get("REPORT_TO")
    if not host or not to:
        print("(email disabled: set SMTP_HOST and REPORT_TO to send; report is above/logfile)")
        return
    try:
        port = int(os.environ.get("SMTP_PORT", 465))
        user = os.environ.get("SMTP_USER")
        pw = os.environ.get("SMTP_PASSWORD")
        frm = os.environ.get("REPORT_FROM", user)
        msg = MIMEText(body)
        msg["Subject"], msg["From"], msg["To"] = subject, frm, to
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(host, port, context=ctx) as s:
            if user:
                s.login(user, pw)
            s.sendmail(frm, [to], msg.as_string())
        print(f"emailed report to {to}")
    except Exception as e:
        print(f"(email failed: {e})")


def main():
    ap = argparse.ArgumentParser(description="Home-screen fuzz tester for Cricket Manager (AltTester).")
    ap.add_argument("--minutes", type=float, default=3, help="how long to fuzz")
    ap.add_argument("--host", default=os.environ.get("ALT_HOST", DEFAULT_HOST))
    ap.add_argument("--port", type=int, default=int(os.environ.get("ALT_PORT", DEFAULT_PORT)))
    ap.add_argument("--home-tab", default="Match", help="bottom-nav tab to return to")
    ap.add_argument("--delay-ms", type=int, default=60, help="base delay between clicks (+0-80ms jitter)")
    ap.add_argument("--refresh-every", type=int, default=8, help="re-snapshot the button set every N clicks")
    ap.add_argument("--editor-log", default=os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~/AppData/Local")),
        "Unity", "Editor", "Editor.log"))
    args = ap.parse_args()

    print(f"connecting to AltTester {args.host}:{args.port} ...")
    game = Game(args.host, args.port)
    log = LogTail(args.editor_log)
    print(f"tailing {args.editor_log} (from byte {log.pos})")

    fz = Fuzzer(game, log, args)
    try:
        fz.run()
    except KeyboardInterrupt:
        fz.say("interrupted by user")
    except Exception as e:
        fz.say(f"fuzzer crashed: {e}")
    finally:
        game.close()

    body = "\n".join(fz.report) + "\n\n" + fz.summary()
    print("\n" + fz.summary())

    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), f"fuzz_run_{ts}.log")
    with open(out, "w", encoding="utf-8") as f:
        f.write(body)
    print(f"\nwrote {out}")

    status = "FAULTS" if fz.faults or fz.stuck else "CLEAN"
    email_report(f"[Home Fuzz] {status}: {fz.total_clicks} clicks, "
                 f"{len(fz.faults)} faults, {len(fz.stuck)} stuck", body)


if __name__ == "__main__":
    main()
