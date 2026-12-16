# Details

Finds the highest-scoring relic loadout over every vessel, for each nightfarer, in either mode:
- **Deep of Night** (`don`): 3 normal + 3 deep slots.
- **Normal expedition** (`normal`): only the 3 normal slots, and deep relics are never picked.

Each nightfarer has its own preferences in `prefs/<character>.toml` (weights, vessels, synergy model). `raider.toml` is
the hand-tuned original. The other nine were seeded on 2026-10-27 from Raider's generic weights plus a per-character
profile (weapon classes, scaling stats, spells, their own tagged effects, stat-swap curses). Tune them as you play.

**Special builds** are extra profiles for a nightfarer: a prefs file with a top-level `variant = "..."` next to
`character = "..."`, e.g. `prefs/wylder_halo_scythe.toml` is "Wylder (Halo Scythe)". It has its own weights and damage
model, appears after its nightfarer in the web UI and `--character`, and counts as its own profile for Keep & sell.
Three were seeded on 2026-12-02: Wylder (Halo Scythe), Raider (Mage), Revenant (Beast Claw). Add one by copying a
nightfarer's file, adding `variant`, and changing the weights.

## Relic source
By default relics are read from your save, `%APPDATA%\Nightreign\<steam id>\NR0000.sl2` (the most recently written one;
read-only, `sl2_reader.py`). With several characters in one save, the slot with the most relics is used; pick another
with `--slot NAME`. `uv run sl2_reader.py` lists the slots. You can also pass a save path, or an
`all_relics_exported_YYYYMMDD.xlsx` export from the [Nightreign Relic Editor](https://github.com/alfizari/Elden-Ring-Nightreign-Save-Editor), as the first argument to any script. Relic names,
colors, deep-ness and effect names come from the game tables in `reference/save_editor/` (en_US).

**Guaranteed relics** are always assumed: every fixed-effect relic in the game (remembrance rewards like Slate
Whetstone, Nightlord and event relics, shop relics; `relic_opt.guaranteed_relics`, effects from
`EquipParamAntique.attachEffectTableId`) that isn't in your save can be added once to a solve. They show as "guaranteed" instead of a relic number, and none
of them can be sold. The CLI and the Builds tab include them by default (the Builds tab's "Guaranteed relics" checkbox,
remembered per browser; CLI `--owned-only` to leave them out): turn them off for the best build you can make now.

## Workflow after new relics or a game patch
1. `uv run relic_opt.py --sync`  (re-maps IDs to the reference sheet, then adds any new effect/curse IDs to every
   `prefs/*.toml` at weight 0, tagged `# --- new in ...`, in [stacking] or [once] per the sheet). This needs
   `reference/useful_info.xlsx`, which is not in the repo (see "Stacking rules").
2. Set weights for those new lines.
3. `uv run relic_opt.py`

Options: `--character Duchess` (default: all), `--mode don|normal` (default: the file's `mode`, else `don`),
`--top N`, `--per-vessel N`, `--vessel "Urn"` (name filter), `--prefs other.toml`.

## Web UI (Relic Optimizer)
`uv run relic_ui.py` opens http://127.0.0.1:8765/. It has four tabs, *Builds*, *Keep & sell*, *Expected value* and *God build*
(`#builds` / `#keep` / `#bazaar` / `#god` in the URL, so a refresh keeps the tab; a new visit opens on Builds).

**Builds**: pick the nightfarer in the header and
Deep of Night / Normal above the results (both remembered per browser). Edit weights / stacking / vessels in the table
and the top loadouts re-solve on every change (~1.5 s). Click an effect in a result to jump to its weight. Under each
effect, "Game:" gives what it does in numbers, read from the installed game's regulation.bin (e.g. "×1.12 physical
damage", "damage taken ×1.35 for 15 s"); rebuild `reference/game_effects.json` after a game patch with
`uv run --with zstandard build_game_effects.py` (row layouts: Smithbox's paramdefs, downloaded at build time). "Save to
prefs/<character>.toml" writes edits back (comments and layout kept); unsaved edits are lost on reload.

**Keep & sell**: the relics to favorite in game before selling everything that isn't favorited (`favorites.recommend`,
also `uv run favorites.py` → `favorites.md`). Choose your mains (one or more; remembered per browser). A relic is kept
if, in Deep of Night or Normal, it's in any profile's (nightfarer or special build) top 3 loadouts overall with the
relics you own now, in its best loadout on some vessel (a main's top 3) if you also had every guaranteed relic (a
relic one of them would displace isn't kept for that vessel), or scores >= 12 on its own for a main. Loadouts tied
with the last one kept (same score) are kept too, so tie-breaking never decides what you sell. Only relics you can sell are listed or counted
(guaranteed relics never need a favorite). Only relics without the in-game favorite flag are listed; if a build needs
two identical copies and one is favorited, one more is listed. "Show relics to unfavorite" (off by default, remembered
per browser) adds a second list: favorited relics no rule keeps, or more identical copies than any build needs (the
oldest copies stay favorited); unfavorite and sell those too. It uses the saved prefs files, except that
the nightfarer open on the Builds tab uses your unsaved edits there (weights, stacking, synergy model, vessels), and
takes ~7 s (see "Keep & sell's search" below); the result is cached until the save, a prefs file or those edits change, and switching to the tab after
editing recomputes. An `.xlsx` source has no favorite flags, so
nothing counts as favorited. CLI options: `--main PROFILE` (repeatable, default Raider; e.g. `--main "Raider (Mage)"`),
`--keep-score 12`, `--top 3`, `--main-per-vessel 3`, `--unfavorite`, `--exact` (the MILP instead of the fast search).

**Expected value** (`bazaar.py`, also `uv run bazaar.py [--profile Raider] [--normal] [--k 5]`): the expected value of
the Small Jar Bazaar's Scenic Flatstone (600 murk) vs Deep Scenic Flatstone (1800 murk) for the best build, with the
Builds tab's nightfarer, expedition, Guaranteed relics checkbox and (unsaved) weights: expected points and the chance of
any improvement per 1,000,000 murk, per buy, by relic type, and the rolls worth the most. Current stones only (not the
legacy ones). Shop odds are the game's own (regulation.bin, ItemTableParam lots 49020 / 49300: Scenic 45% one effect /
35% two / 20% three; Deep Scenic's nine strong / weak / curse templates); effect odds are the roll tables in
`reference/save_editor/param/AttachEffectTableParam.csv`; colors are 25% each. Every roll that could beat the build is
scored exactly (a bound skips the rest; the page warns if the bound failed on a run). It takes minutes (Deep of Night:
2-6 min, trying the new relic with the 5 best builds per vessel slot; Normal: under a minute), so it runs only
when you click Calculate, in its own low-priority process; the last result stays on the tab until the next.

**God build** (`godbuild.py`, also `uv run godbuild.py [--profile Raider] [--normal]`): the header's nightfarer's (or
named build's) best possible build in Deep of Night or Normal (picked on the tab) out of every relic the game can make, owned or not, with
its saved weights or your unsaved edits; on Calculate (~2 min Deep of Night, ~10 s Normal). A random normal relic rolls up to 3 effects from one pool;
a random deep relic up to 3, each "strong" (with a curse) or "weak"; colors don't limit effects; two effects on one
relic never share a compatibility group. Fixed-effect relics (remembrance, Nightlord, shop...) count too, where their
colors fit one of the profile's vessels. The score only sees the multiset of effects and curses, so it searches over
effects: a beam search (exact scores, `fast_search.Scorer`), then every one- and two-effect change of the best builds
until they stop improving, each curse re-picked from all of them, and the effects packed into relics. Like Keep &
sell's search it's a search, not a proof: what it shows is exact, but a better build could in principle exist.

**Keep & sell's search** (`fast_search.py`): Keep & sell needs every profile's top builds on every vessel, which the
exact MILP takes about a minute for, so it uses a fast search instead: a beam search (builds grown one relic at a
time, keeping the 96 best at each size, no relic in more than half of them) followed by every one- and two-relic change
of the best builds found, repeated until they stop changing. Candidates are rated in bulk by a vectorized copy of the
scoring (`Scorer`), and every build reported is re-scored exactly. It isn't guaranteed to find every build: checked
against the MILP (top 3 + ties per vessel, every profile, both modes, with and without guaranteed relics) it found all
1,868 on a full save, and all but 1 of 16,770 on nine random subsets of it (a #2 tied with #3, made of mostly other
relics than #1). `test_solver.py` cross-checks it against brute force.

## Stacking rules (source: reference sheet)
`reference/useful_info.xlsx` is the community "Nightreign Useful Info (1.03.2 + DLC)" sheet (not in the repo: download
it and save it there to rebuild references). Its result, `reference/effect_ref.json`, is included. `build_ref.py` maps every
effect/curse ID in an export to its row (`reference/effect_ref.json`); unmatched names are printed — add a pattern to
`OVERRIDES` in `build_ref.py`. The optimizer warns at startup when a prefs file stacks an effect differently from the sheet,
and the editor shows each effect's sheet text with a red "sheet says" flag on any disagreement.
Rules the sheet only gives in its notes live in code, not preferences: `REF_KIND_OVERRIDE` in `relic_opt.py`
(Improved Critical Hits +0 stacks, +1 doesn't) and `rules.py` (alias IDs of one effect, rally: +0 adds nothing next
to +1/+2, +1 with +2 = w(+1) x w(+2) / w(+0); effects that don't stack with each other). New sheet version: replace `reference/useful_info.xlsx`
and run `--sync`.

## Multiplicative synergy (`[synergy]` in each prefs file, `MultSynergy` in `rules.py`)
Every effect's weight is yours, including Physical Attack Up, Improved Melee Attack Power and Strength (all linear:
Physical Attack Up +4 = 12, a 12% damage boost). Damage multipliers that hit the same attacks multiply, though, so a
build is worth a bit more than the sum of their weights: two 10% buffs give 21%, not 20%. That extra is the
**synergy**, shown as a second, lighter sticker next to each effect in a build (light green, or light red for a curse
next to a buff) and included in the score.

- Your damage is split into parts by source (`sources`: weapon attacks / Character Skill / Ultimate Art / other),
  weapon class (`weapon_classes`: how often you run each) and element (`affinity_weapon`: share of runs on an affinity
  weapon, which deals `affinity_elemental` of its damage as `elements`: 0.48 per the game files, half of base attack and
  about the same after stat scaling for every nightfarer; `skill_art_elemental` for skill and art, which for most
  nightfarers deal a share of the weapon's attack, so affinity_weapon x affinity_elemental).
- Each multiplier applies to some parts (`MULT_RULES`): Physical Attack Up to the physical part of everything,
  Improved Great Hammer Attack Power to Great Hammer attacks, Fire Attack Power Up to the fire part, Improved Affinity
  Attack Power to the elemental part, Improved Skill Attack Power to the Character Skill, Strength/Dexterity and the
  stat curses to physical weapon attacks. So a class buff multiplies with Physical Attack Up but not with another
  class's buff. Multipliers are the game's values; for Strength/Dexterity and the stat curses (worth different
  amounts per character) they're read off your weight. An effect weighted 0 takes no part.
- In each part, synergy = share x (product of multipliers - 1 - sum of (multiplier - 1)) x 100 x
  `points_per_pct_damage`. Each joint term is shared equally by the effects in it (Shapley value): identical copies
  get equal shares, a buff next to a curse gets a negative share.
- `points_per_pct_damage` is set so Physical Attack Up's weight equals its boost (1 / the share of your damage that's
  physical): Physical Attack Up +4 = 12 applies 12% to ~80% of a Raider's damage.

The ranking is exact with synergy: the solver bounds synergy from above (chords over the convex product, in the
MILP) and re-scores every build it finds exactly, holding each until no unseen build can beat it. That costs time
(vessels are solved in parallel, about 3-7 s), so the Builds tab first shows a preview in under a second: the best
builds without synergy, re-scored with it (dimmed, "Preview"), replaced by the exact ranking when it's done. Results
are cached, so Revert or switching a setting back is instant. Keep & sell (~15 s for all profiles) is worked out in the
background, at low priority on a quarter of the cores, when the server starts, after a save, when your mains change and,
while the page is in use, whenever the relics or favorite flags in your save change; opening the tab usually finds it
ready.

## Synergies (`SYNERGY_DEFAULTS` in `rules.py`, `[synergies]` in each prefs file)
Pairs of effects/curses worth extra points when both are in the build, on top of each one's own weight. A pair counts
once however many copies you have; two different pairs each count (two buildup curses + All Resistances Down = both
penalties). Flat defaults, the same for every profile:

| Rule | Pair | Points |
|---|---|---|
| `status_curse_all_resist_down` | any status buildup curse ("Taking Damage Causes X Buildup", "Poison/Rot Buildup When Below Max HP") + All Resistances Down | -4 |
| `status_curse_resist` | that curse + Improved X Resistance | +3 |
| `status_curse_resist_plus1` | that curse + Improved X Resistance +1 | +2 |
| `dormant_attack_power` | Dormant Power Helps Discover X + Improved X Attack Power | +5 |
| `dormant_three_plus` | ... + Improved Attack Power with 3+ X Equipped | +5 |
| `dormant_hp_restoration` | ... + HP Restoration upon X Attacks | +2 |
| `dormant_fp_restoration` | ... + FP Restoration upon X Attacks | +1 |
| `hp_loss_below_max_hp_curse` | Continuous HP Loss + Lower Attack / Poison Buildup / Rot Buildup When Below Max HP | -3 |
| `hp_recovery_below_max_hp_curse` | Continuous HP Recovery + one of those three curses | +2 |
| `armament_element_attack_up` | Starting armament deals magic/fire/lightning/holy damage + that element's Attack Power Up (any tier) | +3 |
| `armament_affinity_boost` | any starting armament element/status + Boosts Attack Power of Added Affinity Attacks | +3 |
| `armament_poison_vicinity` | Starting armament inflicts poison, or the Poisonous Mist / Poison Moth Flight skill + Poison & Rot in Vicinity Increases Attack Power | +2 |
| `armament_poison_ironeye` | Starting armament inflicts poison + [Ironeye] Character Skill Inflicts Heavy Poison Damage on Poisoned Enemies | +3 |
| `armament_frost_conceal` | Starting armament inflicts frost + Frostbite in Vicinity Conceals Self | +1 |

Dormant Power pairs apply only to weapon classes whose payoff effect has a positive weight in that profile (no Dagger
bonus for Raider). Effects for another character never pair. Dormant Power and starting armament effects don't stack
with each other, so only the one that applies scores its synergies: the solver picks the best (its own weight plus
its synergies), and these rules can't be negative. Edit them per profile in the Builds tab (the "Synergies" section
at the end of the weights table, or "Synergies" in the filter): edits re-solve live, and Save writes the rules you
changed into the prefs file's `[synergies]` table (created at the end of the file if absent). Each row shows its
default and how many pairs exist among your relics for that profile (hover to list them). Or edit the table by hand, e.g.

```toml
[synergies]
dormant_attack_power = 8
armament_frost_conceal = 0   # off
```

The editor shows each effect's or curse's pairs under its name. In a build, each scoring pair gets its own dashed
sticker on every effect or curse in it, with the pair's points shared equally (a -3 pair: -1.5 on each half; hover for
"synergy -3 with ..., shared by 2"); the main sticker is only the effect's own weight. The CLI lists it as
"synergy: A + B". Keep & sell's "scores >= 12
on its own" counts a synergy only when the relic holds both halves. Pairs whose value depends on whether "in vicinity"
effects count your own status (Madness curse + Madness in Vicinity Improves Attack Power, etc.) are left out.

`uv run test_solver.py` cross-checks the solver against brute force on random
small inventories and random weights.

## Changing preferences (all in `prefs/<character>.toml`)
- **Effect value**: edit the number on its line (search by name or ID). Negative = actively bad.
- **Stacking**: `[stacking]` counts every copy; `[once]` counts once. Move the line to switch.
- **Rally** (Partial HP Restoration upon Post-Damage Attacks): weight +0, +1 and +2 in `[once]`, each its value on its
  own; +1 with +2 is worth w(+1) x w(+2) / w(+0) (their healing multipliers multiply). +0 adds nothing next to a tier;
  duplicates add nothing.
- **Synergy model**: `[synergy]` (see "Multiplicative synergy"), or "Synergy settings" on the Builds tab (hidden until you click it).
- **Synergies**: `[synergies]` overrides the flat pair bonuses (see "Synergies"); 0 turns one off.
- **Curses**: `[curses]` per copy, plus `curse_count_penalty` per curse of any kind.
- **Vessels**: every character's 11 vessels are listed (colors from the sheet's Chalices tab); comment out a line to exclude it.
- **Mode**: optional top-level `mode = "normal"` makes normal expeditions the CLI default for that character.
- Effects for other characters are inert and score 0 automatically.
- **Normal vs DoN**: one set of weights serves both modes. If an effect is worth less outside Deep of Night (e.g. Night
  Invader kills), that's a judgment the weights don't capture yet.

Relic numbers in the output are acquisition order in the save (`#12`), or Excel row numbers for an export (`row 12`);
`dupes` lists identical relics.
