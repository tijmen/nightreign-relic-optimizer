# Details

Finds the highest-scoring relic loadout over every vessel, for each nightfarer, in either mode:
- **Deep of Night** (`don`): 3 normal + 3 deep slots.
- **Normal expedition** (`normal`): only the 3 normal slots, and deep relics are never picked.

Each nightfarer has its own preferences in `prefs/<character>.toml` (weights, vessels, damage model). `raider.toml` is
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
`uv run relic_ui.py` opens http://127.0.0.1:8765/. It has two tabs, *Builds* and *Keep & sell* (`#builds` / `#keep` in
the URL, so a refresh keeps the tab; a new visit opens on Builds).

**Builds**: pick the nightfarer in the header and
Deep of Night / Normal above the results (both remembered per browser). Edit weights / stacking / vessels in the table
and the top loadouts re-solve on every change (~1.5 s). Click an effect in a result to jump to its weight. "Save to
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
the nightfarer open on the Builds tab uses your unsaved edits there (weights, stacking, damage model, vessels), and
takes ~7 s; the result is cached until the save, a prefs file or those edits change, and switching to the tab after
editing recomputes. An `.xlsx` source has no favorite flags, so
nothing counts as favorited. CLI options: `--main PROFILE` (repeatable, default Raider; e.g. `--main "Raider (Mage)"`),
`--keep-score 12`, `--top 3`, `--main-per-vessel 3`, `--unfavorite`.

## Stacking rules (source: reference sheet)
`reference/useful_info.xlsx` is the community "Nightreign Useful Info (1.03.2 + DLC)" sheet (not in the repo: download
it and save it there to rebuild references). Its result, `reference/effect_ref.json`, is included. `build_ref.py` maps every
effect/curse ID in an export to its row (`reference/effect_ref.json`); unmatched names are printed — add a pattern to
`OVERRIDES` in `build_ref.py`. The optimizer warns at startup when a prefs file stacks an effect differently from the sheet,
and the editor shows each effect's sheet text with a red "sheet says" flag on any disagreement.
Rules the sheet only gives in its notes live in code, not preferences: `REF_KIND_OVERRIDE` in `relic_opt.py`
(Improved Critical Hits +0 stacks, +1 doesn't) and `rules.py` (alias IDs of one effect, rally: +1/+2/both = fixed
multiples of the +0 weight, +0 adds nothing next to them; effects that don't stack with each other). New sheet version: replace `reference/useful_info.xlsx`
and run `--sync`.

## Damage model (`[damage_model]` in each prefs file, `rules.py`)
Physical Attack Up tiers, Improved Melee Attack Power, Strength +n and the two Strength curses are computed, not
weighted by hand: 1 point = `points_per_pct_damage` per 1% damage; Strength uses the game's stat-scaling curves and
the character's stats per level (`reference/game_data.json`, extracted by `build_game_data.py` from the community Attack Power
Calculator, `reference/ap_calculator.xlsx`, not in the repo) for the chosen `weapon`, averaged over `level_weights`, with `two_handed`
share. Weight your other damage effects in the same unit (% damage) so everything is comparable.
`derive_dex = true` (set for Ironeye, Duchess, Executor) computes Dexterity +n and the two Dexterity curses the same way.
A derived stat curse's line in `[curses]`, if present, is added on top and prices the curse's *other* stat (e.g. the
Intelligence half of "Reduced Strength and Intelligence" for Recluse). Scholar and Undertaker have no per-level stats in
the calculator (it predates the DLC), so their model uses the sheet's level-15 stats for every level. Casters use a
low `points_per_pct_damage` because physical damage is a small part of what they deal. Scholar's and Undertaker's
weapons are placeholders: set the one you use.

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

The editor shows each effect's or curse's pairs under its name; a build lists every scoring pair on one of its two
halves ("synergy -4 with All Resistances Down"), and the CLI lists it as "synergy: A + B". Keep & sell's "scores >= 12
on its own" counts a synergy only when the relic holds both halves. Pairs whose value depends on whether "in vicinity"
effects count your own status (Madness curse + Madness in Vicinity Improves Attack Power, etc.) are left out.

`uv run test_solver.py` cross-checks the solver against brute force on random
small inventories and random weights.

## Changing preferences (all in `prefs/<character>.toml`)
- **Effect value**: edit the number on its line (search by name or ID). Negative = actively bad.
- **Stacking**: `[stacking]` counts every copy; `[once]` counts once. Move the line to switch.
- **Derived effects** (marked "derived" in the editor) change via the damage model or the base rally weight.
- **Rally** (Partial HP Restoration upon Post-Damage Attacks): weight +0 in `[once]`; +1, +2 and +1 with +2 are worth
  1.25x, 1.3x and 1.25 x 1.3 = 1.625x of it (`RALLY_VALUE` in `rules.py`). +0 adds nothing next to a tier; duplicates add nothing.
- **Synergies**: `[synergies]` overrides the flat pair bonuses (see "Synergies"); 0 turns one off.
- **Curses**: `[curses]` per copy, plus `curse_count_penalty` per curse of any kind.
- **Vessels**: every character's 11 vessels are listed (colors from the sheet's Chalices tab); comment out a line to exclude it.
- **Mode**: optional top-level `mode = "normal"` makes normal expeditions the CLI default for that character.
- Effects for other characters are inert and score 0 automatically.
- **Normal vs DoN**: one set of weights serves both modes. If an effect is worth less outside Deep of Night (e.g. Night
  Invader kills), that's a judgment the weights don't capture yet.

Relic numbers in the output are acquisition order in the save (`#12`), or Excel row numbers for an export (`row 12`);
`dupes` lists identical relics.
