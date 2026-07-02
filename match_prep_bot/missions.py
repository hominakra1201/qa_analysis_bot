"""Mission registry: makes the bot task-agnostic.

Each mission tells the generic agent loop three things:
  * build_system(params)        -> the system prompt (goal + domain knowledge)
  * is_done(state, params)      -> True/False to end via Python, or None to rely on the LLM `finish`
  * brief(state)                -> the compact state dict shown to the model each step

This bot is prep-only: it carries a single PrepMission. (Sharpness/bid missions live in the
sharpness_bot_alt sibling; this folder will be merged back later.)
"""

from prompts import build_prep_system


class Mission:
    """A task definition. A mission OWNS everything task-specific so the generic pieces
    (main.py / agent.py / alt_client.py / tools.py) never branch on the mission name. To add a
    new task, subclass this, fill in the hooks below, and register it in MISSIONS — nothing else
    needs to change."""

    key = "base"
    default_steps = 80      # step budget when MAX_STEPS isn't set in the env
    needs_texts = False     # does the brief need the full on-screen text dump? (chatty read)
    needs_icons = False     # does the brief need role-icon sprite names? (chatty read)
    text_filter = None      # path tokens that scope the text read; None/empty = read ALL visible text

    def add_args(self, ap):
        """Register any mission-specific CLI args on the argparse parser (e.g. --target)."""
        pass

    def build_params(self, args):
        """Turn parsed CLI args into the params dict passed to build_system/is_done/brief.
        Raise ValueError with a user-facing message on bad input."""
        return {}

    def default_task(self, params):
        """Plain-English task description used (for the report) when --task isn't given."""
        return ""

    def build_system(self, params):
        raise NotImplementedError

    def is_done(self, state, params):
        return None

    def brief(self, state):
        raise NotImplementedError


# Match-preparation overall grade, lowest -> highest (from the game's OverallPreparationGrade enum).
PREP_STATUS_ORDER = ["critical", "poor", "decent", "good", "exceptional"]

# A structured "world map" of the game, shown to the bot in the state EVERY turn so it doesn't
# explore blindly. Terrain facts ONLY: what areas exist, what each is for, where each preparation
# factor is raised, and where the overall grade is shown. It deliberately does NOT contain button
# ids or a click route — the bot still chooses each action from the live on-screen `actions`.
# (The 8 factor types + 5-level grade scale are authoritative from the game source; the per-factor
# area/how hints are best-known guidance, and the live Match Preparation rows the bot reads each
# turn are the ground truth, so an imperfect hint can't strand it.)
PREP_GAME_MAP = {
    "goal": "raise the team's overall match-preparation grade",
    "gradeScale": PREP_STATUS_ORDER,
    "overallGradeShownOn": ("Match Preparation screen (open from the Match area); it lists the "
                            "overall grade and one row per factor, each row routing to where that "
                            "factor is improved"),
    "factors": [
        {"factor": "sharpness",        "area": "Practice",   "how": "play practice matches (most repeatable lever)"},
        {"factor": "teamBonding",      "area": "Training",   "how": "training sessions"},
        {"factor": "captain",          "area": "Squad",      "how": "assign/change captain"},
        {"factor": "battingPositions", "area": "Squad",      "how": "set a good batting order"},
        {"factor": "attributePoints",  "area": "Squad",      "how": "assign attribute points"},
        {"factor": "salary",           "area": "Finance",    "how": "raise player wages"},
        {"factor": "energy",           "area": "Squad/Shop", "how": "rest players / rest items"},
        {"factor": "injuries",         "area": "Squad/Shop", "how": "heal injured players / medical items"},
    ],
    "areas": [
        {"area": "Match",    "for": "fixtures + the Match Preparation screen"},
        {"area": "Practice", "for": "practice matches -> raises sharpness"},
        {"area": "Squad",    "for": "captain, batting order, attribute points, energy/injury management"},
        {"area": "Training", "for": "team bonding"},
        {"area": "Finance",  "for": "player salaries"},
        {"area": "Shop",     "for": "items (rest/energy, healing)"},
    ],
}


class PrepMission(Mission):
    """Raise "match preparation" using a structured game map (in `state.map`) instead of blind
    exploration. The map gives terrain facts (areas + factors + where the grade is shown); the bot
    still decides every click from the live screen. Success is LLM-judged (is_done=None): the bot
    must OBSERVE the on-screen overall grade reach the target and report the before/after it saw."""

    key = "prep"
    default_steps = 120     # preparation can need several matches/actions
    needs_texts = True      # the bot must read on-screen text to see the overall grade + factor rows
    needs_icons = False
    text_filter = None      # no scope: read ALL visible text wherever the bot goes

    def add_args(self, ap):
        ap.add_argument("--target", default="good",
                        help="[prep] target overall grade: critical | poor | decent | good | exceptional")

    def build_params(self, args):
        target = (args.target or "").strip().lower()
        if target not in PREP_STATUS_ORDER:
            raise ValueError(f"unknown --target '{args.target}'. "
                             f"Use critical | poor | decent | good | exceptional.")
        return {"target": target}

    def default_task(self, params):
        return f"raise match preparation until the overall grade is at least '{params['target']}'"

    def build_system(self, params):
        return build_prep_system(params["task"], params["target"])

    def is_done(self, state, params):
        return None  # the model decides success/failure via finish, and reports the before/after

    def brief(self, state):
        # Perception (what a human sees) + the structured game map. No GameObject paths.
        return {
            "screen": state.get("screen"),
            "busy": state.get("busy", False),
            "gold": state.get("gold", 0),
            "map": PREP_GAME_MAP,
            "actions": [{"id": a["id"], "label": (a.get("label") or "")[:40]}
                        for a in state.get("actions", [])],
            "texts": [t.get("text", "") for t in state.get("screenTexts", []) if t.get("text")][:80],
        }


MISSIONS = {m.key: m for m in (PrepMission(),)}
