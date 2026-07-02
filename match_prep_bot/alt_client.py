"""Access the running Cricket Manager game through AltTester (the only channel).

This is a drop-in replacement for the unity-mcp `McpClient`: it exposes the same public surface
(`ping`, `get_state`, `press`, `close`) so the generic agent loop (agent.py) is unchanged. NOTHING is
injected into the Unity project — AltTester only READS UI fields and performs real UI clicks, exactly
like a human tap. No game method is invoked, no file lands in Assets/ or git.

Backend: the native AltTester Python driver (`pip install AltTester-Driver`, imported as `alttester`).
It connects through the AltTester Desktop app on 127.0.0.1:13000 to the instrumented build (the game
must be in Play mode with the AltTesterPrefab in the boot scene).

How a state read is kept cheap (AltTester is chattier than a custom C# snippet, so we avoid per-element
round-trips):
  * ONE `get_all_elements()` gives every object's name + id + transform parent — from which we build
    each button's hierarchy PATH and a free, readable LABEL (its `txt - *` descendant's name). No
    per-button text call.
  * Only the HUD values we actually need (team sharpness %, gold) are read with a targeted
    `find_objects_which_contain` + `get_text` — a couple of calls, not a scan of all ~200 texts.
  * A button press is `AltObject.click()` — a real EventSystem pointer click on that object.
"""

import os
import re

from alttester import AltDriver, By

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 13000

# GameObject-name prefixes that are structural, not part of the human label.
_PREFIXES = ("txt - ", "btn - ", "cont - ", "img - ", "Btn - ", "Txt - ")


def _clean_label(name):
    s = name or ""
    for p in _PREFIXES:
        if s.startswith(p):
            s = s[len(p):]
            break
    return s.strip()


class AltClient:
    def __init__(self, host=None, port=None, timeout=20):
        self.host = host or os.environ.get("ALT_HOST", DEFAULT_HOST)
        self.port = int(port or os.environ.get("ALT_PORT", DEFAULT_PORT))
        # Path-substring hints to locate the sharpness / gold HUD text (tuned live, like the mcp bot).
        self._sharp_hint = (os.environ.get("SHARPNESS_TEXT_HINT") or "sharp").lower()
        self._gold_hint = (os.environ.get("GOLD_TEXT_HINT") or "goldvalue").lower()

        # Whether to gather the richer (per-element) reads. Off by default so the sharpness path
        # stays cheap; the mission turns these on (see main.py / Mission.needs_texts/needs_icons).
        self.want_texts = False
        self.want_icons = False
        # Path-token scope for the text read: a tuple of substrings keeps it cheap (e.g. the bid
        # mission reads only the auction subtree). None/empty = read ALL visible text, which an
        # exploratory mission needs. Set by main.py from the active mission's text_filter.
        self.text_filter = None

        self.driver = AltDriver(host=self.host, port=self.port, timeout=timeout)
        self._by_id = {}  # id -> AltObject from the most recent get_state (for press())

    # ---- lifecycle ----

    def close(self):
        try:
            self.driver.stop()
        except Exception:
            pass

    # ---- public API (matches the old McpClient / BridgeClient) ----

    def ping(self):
        try:
            scene = self.driver.get_current_scene()
            return {"ok": True, "scene": scene}
        except Exception as e:
            return {"ok": False, "error": f"alt ping failed: {e}"}

    def get_state(self):
        try:
            return self._read_state()
        except Exception as e:
            return {"ok": False, "error": f"alt get_state failed: {e}"}

    def press(self, action_id):
        try:
            aid = int(action_id)
            obj = self._by_id.get(aid)
            if obj is None:
                obj = self.driver.find_object(By.ID, str(aid))
            try:
                obj.click()
            except Exception:
                obj.tap()  # fall back to a coordinate tap if direct click is rejected
            return {"ok": True, "clicked": getattr(obj, "name", str(aid))}
        except Exception as e:
            return {"ok": False, "reason": f"alt press failed: {e}"}

    # ---- state read ----

    def _read_state(self):
        scene = self.driver.get_current_scene()

        els = self.driver.get_all_elements()
        # Maps for path building and for finding a button's label-bearing descendant.
        name_parent = {}        # transformId -> (name, parentTransformId)
        children = {}           # parentTransformId -> [transformId, ...]
        for e in els:
            d = e._data
            tid = d["transformId"]
            pid = d.get("transformParentId", 0)
            name_parent[tid] = (d["name"], pid)
            children.setdefault(pid, []).append(tid)

        def path_of(tid):
            parts = []
            seen = 0
            while tid and tid in name_parent and seen < 60:
                nm, pid = name_parent[tid]
                parts.append(nm)
                tid = pid
                seen += 1
            return "/".join(reversed(parts))

        def label_for(tid, fallback_name):
            # The button's OWN cleaned name is usually the best label in this game
            # (e.g. "cont - Practice Matches" -> "Practice Matches"). Trust it unless it's generic.
            base = _clean_label(fallback_name)
            if base.lower() not in ("", "button", "btn", "cont", "image", "img", "icon"):
                return base
            # Generic name: look only a couple of levels down for a "txt - X" label, so we don't grab
            # deeply-nested unrelated text (which previously mislabeled container buttons).
            frontier = [(c, 1) for c in children.get(tid, [])]
            while frontier:
                cid, depth = frontier.pop(0)
                nm = name_parent.get(cid, ("", 0))[0]
                low = nm.lower()
                if low.startswith("txt - ") or low.startswith("txt-") or low == "text":
                    lab = _clean_label(nm)
                    if lab:
                        return lab
                if depth < 2:
                    frontier.extend((g, depth + 1) for g in children.get(cid, []))
            return base or "?"

        # Active buttons -> actions. AltTester's default enabled=True returns only active objects.
        btns = self.driver.find_objects(By.COMPONENT, "Button")
        self._by_id = {}
        actions = []
        for b in btns:
            d = b._data
            bid = d["id"]
            tid = d["transformId"]
            path = path_of(tid)
            # Never expose AltTester's own overlay dialog as a pressable game action.
            if "AltTesterPrefab" in path or "AltDialog" in path:
                continue
            self._by_id[bid] = b
            actions.append({
                "id": bid,
                "label": (label_for(tid, d["name"]) or d["name"])[:60],
                "path": path,
            })

        all_paths = [a["path"] for a in actions]
        screen = self._derive_screen(all_paths)

        # The team-sharpness value element is named "txt - Total Shar" (a truncated GameObject name)
        # and shows "NN%". Match that first, then fall back to other sharpness-ish names.
        sharpness = self._read_percent_by_name(("Total Shar", "Total Sharpness", "Sharpness", "Sharp"))
        gold = self._read_number_by_name(("GoldValue", "Gold"))

        # Rich reads are per-element (chatty), so they run only when the active mission asks for
        # them (e.g. the bid mission). The sharpness mission leaves both off and pays nothing.
        screen_texts = self._read_texts(els, path_of) if self.want_texts else []
        icons = self._read_role_icons(els, path_of) if self.want_icons else []

        return {
            "ok": True,
            "scene": scene,
            "screen": screen,
            "busy": False,
            "teamSharpnessPercent": sharpness,
            "gold": gold,
            "paidPracticeCost": 0,  # the model reads the cost from the gold-cost button label
            "actions": actions,
            "screenTexts": screen_texts,
            "icons": icons,
        }

    # ---- rich reads for the bid mission (role sprites + auction popup text) ----
    #
    # These mirror what the unity-mcp client returns, but AltTester has no single "dump every
    # text/sprite" call, so we read per element. To stay cheap we filter by hierarchy path FIRST
    # (only auction-relevant subtrees) and cap the result, then make the targeted UI-field read.
    # Both are pure reads (get_text / get_component_property) — no gameplay method is invoked.

    def _read_texts(self, els, path_of, cap=120):
        # `self.text_filter` (set by the active mission) is a tuple of path tokens that scopes the
        # read — e.g. the bid mission limits it to the auction subtree to stay cheap. When it is
        # None/empty we read ALL visible text, which an exploratory mission needs; that costs one
        # get_text round-trip per text element (chatty), so we cap the result.
        tokens = self.text_filter
        out = []
        for e in els:
            d = e._data
            nm = (d.get("name") or "").lower()
            if not (nm.startswith("txt") or "text" in nm):
                continue
            path = path_of(d["transformId"])
            if tokens and not any(tok in path for tok in tokens):
                continue
            txt = self._safe_text(e)
            if txt:
                out.append({"path": path, "text": txt})
                if len(out) >= cap:
                    break
        return out

    def _read_role_icons(self, els, path_of, cap=120):
        out = []
        for e in els:
            path = path_of(e._data["transformId"])
            if "role icon" not in path.lower():  # the role sprite itself, not "Role Bg"/stars
                continue
            out.append({"path": path, "sprite": self._sprite_name(e)})
            if len(out) >= cap:
                break
        return out

    @staticmethod
    def _sprite_name(obj):
        """Read the Image's sprite NAME via AltTester component-property reads (no gameplay call).
        The raw sprite name is what the model interprets into a cricket role. Tries the direct
        nested path first, then degrades gracefully so a driver/version mismatch never crashes."""
        for comp, prop in (("UnityEngine.UI.Image", "sprite.name"),
                           ("UnityEngine.UI.Image", "sprite")):
            try:
                val = obj.get_component_property(comp, prop, "UnityEngine.UI")
            except Exception:
                continue
            if isinstance(val, str) and val:
                return val
            if isinstance(val, dict):  # some drivers return the serialized object
                name = val.get("name") or val.get("Name")
                if name:
                    return name
        return ""

    # ---- targeted HUD reads (a couple of round-trips, not a full text scan) ----

    def _read_percent_by_name(self, needles):
        for needle in needles:
            for o in self._contains(needle):
                txt = self._safe_text(o)
                m = re.search(r"(\d+(?:\.\d+)?)\s*%", txt or "")
                if m:
                    return int(float(m.group(1)))
        return 0

    def _read_number_by_name(self, needles):
        for needle in needles:
            for o in self._contains(needle):
                val = self._parse_amount(self._safe_text(o))
                if val:
                    return val
        return 0

    def _contains(self, needle):
        try:
            return self.driver.find_objects_which_contain(By.NAME, needle) or []
        except Exception:
            return []

    @staticmethod
    def _safe_text(obj):
        try:
            return obj.get_text() or ""
        except Exception:
            return ""

    # ---- parsing helpers (ported from the unity-mcp client so behavior matches) ----

    _SCREEN_TOKENS = [
        ("Recruit-Auction", "Auction"), ("Recruit Screen UI", "Recruit"),
        ("HomePracticeScreen", "Practice"), ("HomeTrainingScreen", "Training"),
        ("HomeSquadScreen", "Squad"), ("HomeMatchScreen", "Home"),
        ("PracticeScreen", "Practice"), ("Finance", "Finance"),
        ("MatchScene", "Match"),
    ]

    @classmethod
    def _derive_screen(cls, paths):
        for token, name in cls._SCREEN_TOKENS:
            if any(token in p for p in paths):
                return name
        for p in paths:
            m = re.search(r"HomeScreenPages/([A-Za-z]+)", p)
            if m:
                return m.group(1).replace("Home", "").replace("Screen", "") or "Home"
        return "Home" if any("HomeScreen" in p for p in paths) else "Unknown"

    @staticmethod
    def _parse_amount(text):
        """Parse an on-screen amount, including abbreviations: '8092', '8,092', '6.25K', '1.2M'.
        Strips a leading TMP sprite tag like '<sprite=0>2647'."""
        if not text:
            return 0
        text = re.sub(r"<[^>]+>", "", text)  # drop TMP rich-text/sprite tags
        m = re.search(r"([\d,]*\.?\d+)\s*([KMB])?", text, re.IGNORECASE)
        if not m:
            return 0
        num = float(m.group(1).replace(",", ""))
        mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get((m.group(2) or "").lower(), 1)
        return int(num * mult)


if __name__ == "__main__":
    # Live self-test (run while the game is in Play mode + Desktop app connected):
    #   python alt_client.py            -> print the full observed state
    #   python alt_client.py actions    -> just the pressable actions
    #   python alt_client.py icons      -> role-icon sprite names (open the Auction screen first)
    #   python alt_client.py texts      -> auction-relevant on-screen text (Auction screen first)
    import json
    import sys

    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    c = AltClient()
    # The rich reads are mission-gated; force them on for the icons/texts self-tests.
    if arg in ("icons", "texts"):
        c.want_texts = c.want_icons = True
    try:
        print("ping:", c.ping())
        st = c.get_state()
        if arg == "actions":
            for a in st.get("actions", []):
                print(f"  id={a['id']:>12}  {a['label']!r:30}  <- {a['path']}")
        elif arg == "icons":
            for i in st.get("icons", []):
                print(f"  sprite={i.get('sprite')!r:28} <- {i.get('path')}")
        elif arg == "texts":
            for t in st.get("screenTexts", []):
                print(f"  {t.get('text')!r:40}  <- {t.get('path')}")
        else:
            slim = dict(st)
            slim["actions"] = f"{len(st.get('actions', []))} actions"
            print(json.dumps(slim, indent=2))
            print(f"\nscene={st.get('scene')} screen={st.get('screen')} "
                  f"sharpness={st.get('teamSharpnessPercent')} gold={st.get('gold')} "
                  f"actions={len(st.get('actions', []))}")
    finally:
        c.close()
