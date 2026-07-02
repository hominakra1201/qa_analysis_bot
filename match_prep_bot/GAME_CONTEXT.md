# Cricket Manager — Game Context for an AI Bot

This file is **background knowledge** fed to an AI agent that operates the mobile game *Cricket Manager*
(Unity). It describes WHAT the game is, HOW you win, and WHAT elements exist — so the bot starts with a
mental model of the world instead of exploring blind.

**Read this as a map, not a script.** It tells you what exists and how the systems relate. It does **not**
tell you which button to press — the live on-screen state (the current screen, the pressable actions, the
visible text/numbers) is always the ground truth. When this file and the screen disagree, **believe the
screen**: numbers here are default/approximate values from the game config and can be tuned server-side.

---

## 1. What the game is

You are the **manager** of a cricket club, not a player on the field. You don't bat or bowl ball-by-ball.
Instead you run the club between and around matches: pick the squad, train and recruit players, keep them
fit, happy and match-sharp, manage the club's money, and prepare the team for each fixture. Matches
themselves are **simulated** by the game engine from your team's quality and state — your job is to put the
best-prepared team into that simulation.

The loop, in one sentence: **build a strong squad → keep it fit/sharp/happy → prepare well for each
fixture → win league matches → climb the league pyramid season after season.**

## 2. How you "win"

There is no single end screen — it's a **progression / promotion** game. Success means climbing leagues
and winning trophies across repeating seasons:

- The club plays in a **league** of (typically) 10–12 teams. A season is a **round-robin** of fixtures
  (`LEAGUE_LENGTH` ≈ 14 rounds) followed by **semi-finals** and a **final**.
- A **points table** ranks teams by results. At season's end the **top 4 teams** (`QUALIFYING_TEAMS`)
  qualify / get **promoted** to the next league **level** (level 1 is the start; higher level = tougher).
- Promotion has a cost: promoted players drop a few levels (`PLAYER_LEVEL_DOWN_ON_PROMOTION` ≈ 3), so a
  promoted club must rebuild strength at the harder tier.
- So "winning" = finishing high in the table → winning the final → getting promoted → surviving and
  thriving at the next level. It repeats; there's always a higher league to chase.

**What actually decides a match:** the simulation rewards a team that is (a) made of high-quality, high-level
players with good attributes, and (b) well *prepared* — fit, sharp, in-form, happy, correctly set up. Both
the long game (squad building) and the per-match game (preparation) matter.

## 3. The core gameplay loop (per match / per day)

1. **Recruit** good players (auction, scouting, assistant) to strengthen the squad.
2. **Train** players to gain experience/level, attributes and team bonding (costs energy/fitness).
3. **Play practice matches** to raise **sharpness** before competitive fixtures.
4. **Manage condition** — rest tired players (energy), heal injuries, keep morale up.
5. **Prepare** for the next fixture via the **Match Preparation** screen (see §6).
6. **Play the league fixture** (simulated) → collect rewards → repeat.
7. **Spend earnings** on wages, facilities, items, more recruits.

Time matters: fitness recovers over real time, sharpness decays over real time, injuries heal over time, and
fixtures are scheduled at set times. Much of management is timing these against the next fixture.

---

## 4. Currencies & economy

The game uses several "currencies" (enum `Currency`): two true currencies plus consumable item-packs.

| Currency | Role |
|---|---|
| **CASH** | Soft currency. Earned from matches, league finishes, sponsorships, ticket sales. Spent on player wages, recruiting, facilities, day-to-day club running. |
| **GOLD** | Premium / hard currency. Scarcer and more valuable. Spent on paid practice matches, scouting, name edits, saving event progress, and shop items. Top up via real-money IAP or rewarded ads. |
| **RESTPACK** | Consumable item that restores player **energy/fitness** (rest pack effect ≈ +0.2 fitness). |
| **INJURYPACK** | Consumable item that speeds up **injury healing** (≈ 8 hours of recovery). |
| **EVENTSTICKET** | Consumable used to enter / play **Events**. |

Key economic facts:
- A **paid practice match** costs **GOLD** (default ≈ 10). There are also **2 free practice matches**
  (`FREE_PRACTICE_MATCHES_PER_MATCH`) that refresh on a timer — prefer free ones.
- **Players cost money to buy and to keep**: each player has a **gold cost** and **cash cost** to recruit,
  and an ongoing **salary** (see §5). Wages are a recurring drain — don't over-spend the wage bill.
- **Income** comes from: match rewards, league position rewards (better finish = bigger payout),
  **sponsorships** (a sponsor pays the club), and **stadium ticket sales** (you set a ticket price).
- Treat GOLD as precious: spend it only when the expected gain (a needed win, a key player, a preparation
  bump you can't get free) clearly justifies it, and never spend currency you don't have.

---

## 5. Players — the heart of the squad

Every player is an object with the following live state. A bot reasoning about team strength or preparation
should think in these terms:

**Identity / role**
- `role`: one of **BATSMAN, BOWLER, ALLROUNDER, WICKETKEEPER**. Determines primary vs secondary skills.
- `battingType` (LEFT/RIGHT), `bowlingType` (PACER, SWING, OFFSPINNER, LEGSPINNER), batting position
  (TOP/MIDDLE/LOWER), ideal bowling overs, nationality, age, jersey number.
- `age`: players start 18–35; **retire at ≈ 36** (`RETIREMENT_AGE`). Older players are near the end.

**Skill / growth**
- `attributes`: four core ratings — **BATTING_ATTACK, BATTING_DEFENSE, BOWLING_ATTACK, BOWLING_DEFENSE**.
  Each has a current value and a **max (potential)** cap. Higher = better. Batting/Bowling **overall** is
  derived from these. These drive match performance.
- `level` + `experience (XP)`: players gain XP (mainly from training/matches) and **level up**. Leveling up
  grants **attribute points** to assign, raises potential, and **raises the player's salary**.
- **Quality (stars)**: a star rating derived from level — a quick read of how good a player is.
- Unassigned **attribute points**: when available, you can spend them to raise a player's attributes
  (this is one of the match-preparation factors — see §6).

**Condition (changes constantly — the "health/energy" of a player)**
- **Fitness / energy** (`fitness`, 0–1, shown as %): a player's stamina. Spent by playing and training;
  **recovers slowly over real time** (≈ +0.02/hour) or instantly via a **RESTPACK**. A player needs a
  minimum fitness to train (≈ 0.5) and to play well. Energy bands: very-bad < 0.2 < bad < 0.4 < neutral
  < 0.6 < good < 0.8.
- **Injury**: a player can be injured for a number of hours (with a description/severity). Injured players
  **can't perform**; injuries **heal over real time** or faster with an **INJURYPACK**.
- **Sharpness** (`sharpness`, 0–1, shown as %): match-readiness / rhythm. **Raised only by playing matches**
  (esp. practice matches: ≈ **+0.25 per practice match**, capped at 1.0). **Decays over real time**
  (≈ 0.0166/hour, i.e. it slowly bleeds away if the player doesn't play). Bands: bad < 0.4 < average < 0.75.
- **Morale** (`morale`): how happy the player is. Affected by results, wages, selection, captaincy.
  Low morale hurts; high morale helps. Bands run very-bad → bad → neutral → good.
- **Form**: recent-performance trend (bad → below-average → average → above-average → good).

**Money**
- **Salary**: each player has an expected salary based on role and level (allrounders cost most ~1.25×,
  wicketkeepers least ~0.8×). Paying at/above expectation keeps players content; underpaying hurts morale.
  Salaries rise as players level up — a leveled squad has a bigger wage bill.
- **Cost**: gold + cash price to recruit the player.

> **Mental model:** a player contributes to winning when they are **good** (high attributes/level/quality)
> **and** in good **condition** (fit, sharp, fit-to-play/uninjured, high morale). Squad-building raises the
> first; condition management and preparation raise the second.

---

## 6. Match Preparation (per-fixture readiness)

Before a competitive fixture you prepare the team. The **Match Preparation** screen shows an **overall
grade** plus one row per contributing **factor**, and each row routes you to where that factor is improved.

**Overall grade scale** (`OverallPreparationGrade`, low → high):
**CRITICAL < POOR < DECENT < GOOD < EXCEPTIONAL.**
(Individual factors use a finer scale: CRITICAL < TERRIBLE < POOR < DECENT < GREAT < EXCELLENT < PERFECT.)

**The preparation factors** (`PreparationType`) and where each is improved:

| Factor | Where it's raised | How |
|---|---|---|
| **SHARPNESS** | Practice | Play practice matches (most repeatable lever). |
| **TEAMBONDING** | Training | Run training sessions (needs ≥ ~10 players). |
| **CAPTAIN** | Squad | Assign a suitable captain. |
| **BATTINGPOSITION** | Squad | Set a sensible batting order. |
| **ATTRIBUTEPOINTS** | Squad | Spend players' available attribute points. |
| **ENERGY** | Squad / Shop | Rest tired players / use RESTPACK items. |
| **INJURYSTATUS** | Squad / Shop | Heal injured players / use INJURYPACK items. |
| **SALARY** | Finance | Pay players appropriate (not under-) wages. |

Raising **any** factor can lift the overall grade. A bot targeting a preparation grade should read the live
factor rows, find the weakest/cheapest factor to improve, act in the right area, then re-read the grade.

---

## 7. The game's areas / screens (navigation map)

The home scene hosts the main areas (enum `HomeScreen`). Roughly:

- **Home** (`HOME_SQUAD`, `HOME_MATCH`, `HOME_HQ`, `HOME_PRACTICE`) — the main hub tabs.
- **Squad** (`SQUAD`, `ASSIGN_OVERS`, `TACTICS`) — view/manage players: captain, batting order, attribute
  points, energy/injury, tactics, bowling overs. The center of condition management.
- **Practice** (`PRACTICE`) — practice matches → raise **sharpness** (2 free, then paid in gold).
- **Training** (`TRAINING`) — training sessions → XP/level, attribute potential, **team bonding**.
- **Match** (`HOME_MATCH`, `MATCH`, `MATCH_PREPARATION`, `MATCH_PREPARATION_OPPONENT_DETAILS`,
  `LIVE_MATCH_POPUP`, `POST_MATCH_SCREEN`) — fixtures, the Match Preparation screen, and playing/watching
  the (simulated) match and its result.
- **Recruit** (`RECRUIT_AUCTION`, `RECRUIT_SCOUTING`, `RECRUIT_ASSISTANT`) — acquire new players (see §8).
- **League & Fixtures** (`LEAGUE_AND_FIXTURES`, `POST_LEAGUE_POPUP`) — table, schedule, standings, season
  results, promotion.
- **Finance** (`FINANCE`) — wages, sponsorships, ticket price, club money.
- **Stadium** (`STADIUM`) — stadium / facilities (ticket capacity & income, training facilities, etc.).
- **Shop** (`SHOP`, `SHOP_IAP_POST_PURCHASE_POPUP`) — buy items (rest/injury packs), currency, offers.
- **Events** (`EVENTS`) — special limited content entered with EVENTSTICKETs.
- **Settings** (`SETTINGS`), plus assorted popups (`PLAYER_LEVEL_UP`, notifications, Discord, etc.).

Navigation is by pressing real on-screen buttons; locked/contextual screens appear as popups. The bot should
match the live screen + button labels against this map, not assume a fixed click path.

## 8. Recruiting players (growing the squad)

Three ways to add players, under the **Recruit** area:

- **Auction** (`RECRUIT_AUCTION`): a **live, timed** auction. Players are listed with attributes, salary,
  age, quality. You **bid GOLD**; bids are **irreversible** and opponents bid against you. If you're the
  highest bidder when the timer hits 0, you win the player. Don't overpay; never bid gold you don't have.
- **Scouting** (`RECRUIT_SCOUTING`): spend resources (gold/time) to scout and unearth new prospects.
- **Assistant** (`RECRUIT_ASSISTANT`): an assistant that helps with recruitment / market suggestions.

New recruits join the squad, draw a salary, and (if added mid-league) are registered into league stats.

## 9. Training & practice (developing & readying players)

- **Training** (`TRAINING`): select players and run a session. Grants **experience** (→ levels →
  attributes, potential, higher salary), a chance of **potential gains**, and **team bonding** (a prep
  factor). Training costs **fitness/energy** (fatigue ≈ 0.075 per session) and needs players above a minimum
  fitness (≈ 0.5). Watching an ad can boost the reward. "Quick Training" is a fast path.
- **Practice matches** (`PRACTICE`): the main way to raise **sharpness** before fixtures. **2 free** per
  cycle (timer-gated); beyond that, **pay gold**. Each completed practice match adds ≈ 25% sharpness
  (capped at 100%). After pressing play, a match scene **loads/simulates** — wait, then advance through the
  result back to the hub.

## 10. Finance, sponsorship & stadium (the money engine)

- **Finance** (`FINANCE`): manage the wage bill and view income/expenses. **Sponsorships** provide income
  over a contract period (a sponsor id with start/end dates). You set the **stadium ticket price**, which
  trades attendance/goodwill against per-match ticket revenue.
- **Stadium / Facilities** (`STADIUM`): the ground and club facilities. Upgrading facilities (with cash)
  improves things like training quality and ticket capacity/income — long-term investments that compound.

---

## 11. How a bot should think (operating principles)

- **Perceive, then act.** Each turn, read the current `screen`, the pressable `actions` (label + id), the
  visible `texts`/numbers, and your currency. Match them against this map. Take **one** action that moves
  toward the goal, then **observe what changed** and adapt. Never invent a button that isn't on screen.
- **The screen is truth.** Numbers in this file are defaults and may be tuned; always trust the live values
  (a player's actual fitness %, the actual practice cost shown, the actual grade word displayed).
- **Respect time & irreversibility.** Fitness/sharpness/injuries change with real time. Bids and gold spends
  are irreversible — only commit when clearly worth it and affordable.
- **Goal-first, weakest-link.** To raise something (a prep grade, team strength), find the cheapest/weakest
  lever (e.g. the lowest prep factor, the most under-strength role) and improve that first; re-measure.
- **Don't thrash.** If an action doesn't change the state, don't repeat it — wait/re-read, then try a
  different route from the map. If genuinely blocked (locked, can't afford, nothing moves it), stop and
  report what you tried and what blocked you, citing the before/after you actually observed.

---

### Quick reference — magnitudes (defaults; verify on screen)

- Free practice matches per cycle: **2**; paid practice cost: **~10 gold**.
- Practice match sharpness gain: **~+25%** (cap 100%); sharpness decay: **~1.66%/hour**.
- Fitness recovery: **~+2%/hour**; rest pack: **~+20% fitness**; injury pack: **~8h healing**.
- Min fitness to train: **~50%**; training fatigue: **~7.5%/session**.
- Retirement age **~36**; players start age **18–35**.
- League: **~14 rounds** + semis + final; **top 4** promoted; **level 1** is the lowest tier.
- Salary index by role: allrounder **1.25×**, batsman/bowler **1×**, wicketkeeper **0.8×**.
