"""Game-mechanics knowledge applied on top of the weights in prefs/<character>.toml.

Sources: the reference sheet (reference/useful_info.xlsx, "Stackable with self?" + notes) and game params
(reference/game_data.json, from the Attack Power Calculator). Everything here is fact about the game, not preference:
  * ALIASES       - IDs that are the same effect (unique-relic variants); scored as one effect.
  * Rally tiers   - +0 just turns the effect on; +1/+2 override it (so +0 adds nothing next to them); +1 stacks with +2;
                    exact duplicates add nothing. You weight +0; +1, +2 and +1 with +2 are worth RALLY_VALUE times that.
  * EXCLUSIVE     - effects that don't stack with each other; only the best one counts.
  * Damage model  - Physical Attack Up tiers, Improved Melee Attack Power, Strength +n and Strength curses are valued as
                    % damage (points_per_pct_damage per 1%), Strength via the character's real stat scaling across levels.
                    With damage_model.derive_dex, Dexterity +n and the Dexterity curses are derived the same way.
                    A stat curse's [curses] weight, if listed, is added on top: it prices the other stat the curse lowers.
  * Synergies     - flat bonuses/penalties for pairs present together (a status curse with All Resistances Down or its
                    resistance, Dormant Power with its weapon class's effects, ...). SYNERGY_DEFAULTS, overridable in a
                    prefs file's [synergies] table. These are judgment calls, not game facts, kept here with the rules
                    because they're built from effect names.
"""
import csv, json, math, re
from pathlib import Path

GAME_DATA = Path(__file__).with_name("reference") / "game_data.json"
LV15_STATS = Path(__file__).with_name("reference") / "sheets" / "Character_Stats_Level_15.tsv"   # covers the DLC heroes

ALIASES = {
    10001: 7032200, 100000: 7032200,   # Taking attacks improves attack power (three IDs, one effect, doesn't stack)
    7001409: 7001402,                  # Physical Attack Up +2
    7006001: 7006000,                  # Improved Stance-Breaking when Two-Handing
    7006101: 7006100,                  # Improved Stance-Breaking when Wielding Two Armaments
    10000: 7036000,                    # FP Restoration upon Successive Attacks
    7126001: 7126000, 7126002: 7126000,   # Starlight Shards in possession at start of expedition
    7121001: 7121000,                  # Small Pouch in possession at start of expedition
    # unique character relics carry their own copy of a generic effect ID
    10002: 7035900,                    # Fell Omen Fetish: Switching Weapons Boosts Attack Power
    11000: 7033200,                    # The Wylder's Earring: [Wylder] +1 additional Character Skill use
    11002: 7032400,                    # Silver Tear: [Wylder] Art gauge greatly filled when ability is activated
    12002: 7012000, 12003: 7012000,    # Witch's Brooch: [Guardian] Slowly restores nearby allies' HP while Art is active
    16002: 7010900,                    # Old Portrait: [Revenant] Expend own HP to fully heal nearby allies
    17002: 7032900,                    # Bone-Like Stone: [Recluse] Suffer blood loss and increase attack power
    19001: 7036300,                    # Note "My Dear Successor": [Scholar] Allies targeted by Character Skill gain boosted attack
}

RALLY_BASE = 7005600
RALLY_TIERS = (6005600, 6005601)   # +1, +2
RALLY_VALUE = {6005600: 1.25, 6005601: 1.3}   # healing multipliers vs +0; +1 with +2 multiply
RALLY_VALUE["both"] = RALLY_VALUE[6005600] * RALLY_VALUE[6005601]

EXCLUSIVE = {   # name pattern -> why
    r"^Starting armament ": "starting armament element/status effects don't stack with each other",
    r"^Changes compatible armament's ": "one starting armament: only one skill/spell change can apply",
    r"^Dormant Power Helps Discover": "only one preferred weapon class applies",
}

# Unconditional damage multipliers (reference sheet), valued as 100*ln(multiplier) % so stacking copies multiply.
DAMAGE_MULT = {7001400: 1.04, 7001401: 1.05, 7001402: 1.06, 6001400: 1.105, 6001401: 1.12,
               7006600: 1.05}   # Improved Melee Attack Power: 1.05x all attack power
STR_EFFECTS = {7000300: 1, 7000301: 2, 7000302: 3}   # Strength +1/2/3 (stat points)
STR_CURSES = {6830000: -3, 6830300: -3}              # Reduced Strength and Intelligence / Faith and Strength
DEX_EFFECTS = {7000400: 1, 7000401: 2, 7000402: 3}   # Dexterity +1/2/3 (only with derive_dex)
DEX_CURSES = {6830100: -3, 6830200: -3}              # Reduced Dexterity and Faith / Dexterity and Intelligence

# Synergies: pairs of effects/curses worth extra points when both are in the build (once per pair, however many copies).
# Flat defaults; a prefs file's [synergies] table overrides any of them (0 turns a rule off). Pairs are built from
# effect names in synergies() below. Rules whose pairs include an exclusive effect (Dormant Power, starting armament)
# must stay >= 0: only the exclusive effect that applies (the best one) scores its synergies.
SYNERGY_DEFAULTS = {
    "status_curse_all_resist_down": -4,   # X buildup curse + All Resistances Down
    "status_curse_resist": 3,             # X buildup curse + Improved X Resistance
    "status_curse_resist_plus1": 2,       # X buildup curse + Improved X Resistance +1
    "dormant_attack_power": 5,            # Dormant Power Helps Discover X + Improved X Attack Power
    "dormant_three_plus": 5,              # ... + Improved Attack Power with 3+ X Equipped
    "dormant_hp_restoration": 2,          # ... + HP Restoration upon X Attacks
    "dormant_fp_restoration": 1,          # ... + FP Restoration upon X Attacks
    "hp_loss_below_max_hp_curse": -3,     # Continuous HP Loss + a "below max HP" curse
    "hp_recovery_below_max_hp_curse": 2,  # Continuous HP Recovery + a "below max HP" curse
    "armament_element_attack_up": 3,      # Starting armament deals <element> damage + <Element> Attack Power Up (any tier)
    "armament_affinity_boost": 3,         # any starting armament element/status + Boosts Attack Power of Added Affinity Attacks
    "armament_poison_vicinity": 2,        # starting poison (armament or skill) + Poison & Rot in Vicinity Increases Attack Power
    "armament_poison_ironeye": 3,         # Starting armament inflicts poison + [Ironeye] skill heavy poison damage
    "armament_frost_conceal": 1,          # Starting armament inflicts frost + Frostbite in Vicinity Conceals Self
}
SYNERGY_DESC = {
    "status_curse_all_resist_down": "Status buildup curse + All Resistances Down",
    "status_curse_resist": "Status buildup curse + Improved Resistance to that status",
    "status_curse_resist_plus1": "Status buildup curse + Improved Resistance +1 to that status",
    "dormant_attack_power": "Dormant Power Helps Discover X + Improved X Attack Power",
    "dormant_three_plus": "Dormant Power Helps Discover X + Improved Attack Power with 3+ X Equipped",
    "dormant_hp_restoration": "Dormant Power Helps Discover X + HP Restoration upon X Attacks",
    "dormant_fp_restoration": "Dormant Power Helps Discover X + FP Restoration upon X Attacks",
    "hp_loss_below_max_hp_curse": "Continuous HP Loss + Lower Attack / Poison / Rot Buildup When Below Max HP",
    "hp_recovery_below_max_hp_curse": "Continuous HP Recovery + Lower Attack / Poison / Rot Buildup When Below Max HP",
    "armament_element_attack_up": "Starting armament deals <element> damage + <Element> Attack Power Up (any tier)",
    "armament_affinity_boost": "Any starting armament element/status + Boosts Attack Power of Added Affinity Attacks",
    "armament_poison_vicinity": "Starting poison (armament, Poisonous Mist, Poison Moth Flight) + Poison & Rot in Vicinity Increases Attack Power",
    "armament_poison_ironeye": "Starting armament inflicts poison + [Ironeye] Character Skill Inflicts Heavy Poison Damage on Poisoned Enemies",
    "armament_frost_conceal": "Starting armament inflicts frost + Frostbite in Vicinity Conceals Self",
}
SYNERGY_EXCLUSIVE = {k for k in SYNERGY_DEFAULTS if k.startswith(("dormant_", "armament_"))}
STATUS_ALIAS = {"Death": "Death Blight"}   # curse status name -> resistance status name

DEFAULT_MODEL = dict(points_per_pct_damage=1.0, weapon="Raider's Greataxe", two_handed=0.0,
                     level_weights={"5": 1, "9": 2, "13": 2, "15": 3}, derive_dex=False)


def canon(e):
    return ALIASES.get(e, e)


def synergies(prefs):
    """[(rule key, a, b)]: synergy pairs among the effects/curses in prefs' relics. Members are effect IDs, or -ID for a
    curse. Effects for another character are left out; Dormant Power pairs only where the payoff weight is positive."""
    eff = {e: n for e, n in prefs.names.items() if not prefs.inert(e)}
    find = lambda pat: [e for e, n in eff.items() if re.search(pat, n)]
    curse = lambda pat: [-c for c, n in prefs.curse_names.items() if re.search(pat, n)]
    weight = lambda e: prefs.stack.get(e, prefs.once.get(e, 0))
    out = []
    pair = lambda key, xs, ys: out.extend((key, x, y) for x in xs for y in ys)

    below = curse(r"^(Lower Attack|Poison Buildup|Rot Buildup) When Below Max HP$")
    for c, n in prefs.curse_names.items():   # A: status curses vs resistances
        m = re.match(r"^Taking Damage Causes (.+) Buildup$", n) or re.match(r"^(Poison|Rot) Buildup When Below Max HP$", n)
        if m:
            s = re.escape(STATUS_ALIAS.get(m[1], m[1]))
            pair("status_curse_all_resist_down", [-c], curse(r"^All Resistances Down$"))
            pair("status_curse_resist", [-c], find(rf"^Improved {s} Resistance$"))
            pair("status_curse_resist_plus1", [-c], find(rf"^Improved {s} Resistance \+1$"))
    for d, n in eff.items():                 # B: Dormant Power vs its weapon class
        if m := re.match(r"^Dormant Power Helps Discover (.+)$", n):
            p = m[1]
            s = re.escape(p[:-1] if p.endswith("s") else p)
            p = re.escape(p)
            for key, pat in (("dormant_attack_power", rf"^Improved {s} Attack Power( \+\d)?$"),
                             ("dormant_three_plus", rf"^Improved Attack Power with 3\+ {p} Equipped$"),
                             ("dormant_hp_restoration", rf"^HP Restoration upon {s} Attacks$"),
                             ("dormant_fp_restoration", rf"^FP Restoration upon {s} Attacks$")):
                pair(key, [d], [e for e in find(pat) if weight(e) > 0])
    pair("hp_loss_below_max_hp_curse", curse(r"^Continuous HP Loss$"), below)              # C
    pair("hp_recovery_below_max_hp_curse", find(r"^Continuous HP Recovery$"), below)
    for el in ("magic", "fire", "lightning", "holy"):                                      # D
        pair("armament_element_attack_up", find(rf"^Starting armament deals {el} damage$"),
             find(rf"^{el.capitalize()} Attack Power Up( \+\d)?$"))
    pair("armament_affinity_boost", find(r"^Starting armament (deals|inflicts) "),
         find(r"^Boosts Attack Power of Added Affinity Attacks$"))
    pair("armament_poison_vicinity", find(r"^(Starting armament inflicts poison|Changes compatible armament's skill to "
                                          r"(Poisonous Mist|Poison Moth Flight) at start of expedition)$"),
         find(r"^Poison & Rot in Vicinity Increases Attack Power$"))
    pair("armament_poison_ironeye", find(r"^Starting armament inflicts poison$"),
         find(r"^\[Ironeye\] Character Skill Inflicts Heavy Poison Damage on Poisoned Enemies$"))
    pair("armament_frost_conceal", find(r"^Starting armament inflicts frost$"), find(r"^Frostbite in Vicinity Conceals Self$"))
    return out


def label(prefs, k):
    return prefs.curse_names.get(-k, str(-k)) if k < 0 else prefs.names.get(k, str(k))


class DamageModel:
    """% physical attack-power change from a Strength/Dexterity delta, averaged over character levels (and 1H/2H share)."""

    def __init__(self, cfg, character):
        game = json.loads(GAME_DATA.read_text(encoding="utf-8"))
        self.cfg = {**DEFAULT_MODEL, **cfg}
        self.ppp = float(self.cfg["points_per_pct_damage"])
        if self.cfg["weapon"] not in game["weapons"]:
            raise ValueError(f"damage_model.weapon {self.cfg['weapon']!r} not in reference/game_data.json")
        self.wep = game["weapons"][self.cfg["weapon"]]
        self.curve = game["curves"][self.wep["curve"]]
        self.levels = {int(k): float(v) for k, v in self.cfg["level_weights"].items() if float(v) > 0}
        self.note = ""
        if character in game["heroes"]:
            self.stats = {L: game["heroes"][character][str(L)] for L in self.levels}
        else:   # no per-level data (calculator predates the DLC): the sheet's level-15 stats stand in for every level
            with LV15_STATS.open(encoding="utf-8") as f:
                row = next(r for r in csv.DictReader(f, delimiter="	") if r["Name"] == character)
            self.levels = {15: 1.0}
            self.stats = {15: dict(strength=int(float(row["Strength"])), dexterity=int(float(row["Dexterity"])))}
            self.note = f"; level 15 only: no per-level stats for {character}"
        self.two = min(max(float(self.cfg["two_handed"]), 0.0), 1.0)

    def ap(self, strength, dex, two_hand):
        if two_hand and self.wep["two_hand_bonus"]:
            strength = int(strength * 1.5)
        g = lambda s: self.curve[max(1, min(int(s), len(self.curve) - 1))]
        return self.wep["base"] * (1 + self.wep["str"] / 100 * g(strength) / 100 + self.wep["dex"] / 100 * g(dex) / 100)

    def stat_pct(self, stat, delta):
        """Level-weighted mean of 100*ln(AP with `stat` + delta / AP without), in % damage."""
        ds, dd = (delta, 0) if stat == "strength" else (0, delta)
        tot = sum(self.levels.values())
        out = 0.0
        for L, wt in self.levels.items():
            s, d = self.stats[L]["strength"], self.stats[L]["dexterity"]
            for two, share in ((False, 1 - self.two), (True, self.two)):
                if share:
                    out += wt * share * 100 * math.log(self.ap(s + ds, d + dd, two) / self.ap(s, d, two))
        return out / tot

    def mult_pct(self, m):
        return 100 * math.log(m)


def apply(prefs):
    """Fill prefs' effective tables from its user weights + the rules above. Sets prefs.derived / prefs.rule_notes."""
    model = DamageModel(prefs.raw.get("damage_model", {}), prefs.character)
    derived, notes = {}, {}

    def put(table, e, w, why):
        prefs.once.pop(e, None); prefs.stack.pop(e, None)
        table[e] = w
        derived[("e", e)] = (w, why)

    for e, m in DAMAGE_MULT.items():
        pct = model.mult_pct(m)
        put(prefs.stack, e, model.ppp * pct, f"{m}x damage = {pct:.2f}% (stacks multiplicatively)")
    stats = [("strength", "Str", STR_EFFECTS, STR_CURSES)]
    if model.cfg["derive_dex"]:
        stats.append(("dexterity", "Dex", DEX_EFFECTS, DEX_CURSES))
    src = f"with {model.cfg['weapon']} (level-weighted{model.note})"
    for stat, short, effects, curses in stats:
        for e, d in effects.items():
            pct = model.stat_pct(stat, d)
            put(prefs.stack, e, model.ppp * pct, f"+{d} {short} = {pct:+.2f}% damage {src}")
        for c, d in curses.items():
            pct = model.stat_pct(stat, d)
            other = prefs.curses.get(c, 0)   # listed weight = the curse's other stat
            prefs.curses[c] = model.ppp * pct + other
            derived[("c", c)] = (prefs.curses[c], f"{d} {short} = {pct:+.2f}% damage {src}"
                                 + (f"; {other:+g} from [curses] for the other stat" if other else ""))

    # Rally: scored as the value of the set of tiers present (+0 counts only without a tier). The +0 weight is an "any"
    # group (the mechanic), each tier adds its value over +0, and an "all" group adds what +1 with +2 is worth beyond that.
    w = prefs.once.pop(RALLY_BASE, 0)
    val = {e: RALLY_VALUE[e] * w for e in RALLY_TIERS}
    both = RALLY_VALUE["both"] * w
    prefs.groups["rally"] = ({RALLY_BASE, *RALLY_TIERS}, w, "any")
    notes[RALLY_BASE] = (f"Rally: +0 / +1 / +2 / +1 with +2 = {w:g} / " + " / ".join(f"{v:.3g}" for v in val.values())
                         + f" / {both:.3g} (fixed multiples of this weight); +0 adds nothing next to a tier, duplicates add nothing")
    for e, v in val.items():
        put(prefs.once, e, v - w, f"{v:.3g} on its own ({RALLY_VALUE[e]:.3g}x rally weight {w:g}); +0 adds nothing next to it")
    prefs.groups["rally +1 & +2"] = (set(RALLY_TIERS), both - sum(val.values()) + w, "all")

    for pat, why in EXCLUSIVE.items():
        ids = {e for e, n in prefs.names.items() if re.search(pat, n)}
        if ids:
            prefs.exclusive.append(ids)
            for e in ids:
                notes[e] = f"Exclusive: {why}; only the best one counts"
    for a, c in ALIASES.items():
        notes[c] = (notes.get(c, "") + f" Also covers ID {a}.").strip()

    # Synergies: an "all" group per pair; notes are keyed by member (-ID for a curse).
    sw = {**SYNERGY_DEFAULTS, **prefs.raw.get("synergies", {})}
    if bad := set(sw) - set(SYNERGY_DEFAULTS):
        raise ValueError(f"[synergies]: unknown rule(s) {sorted(bad)}; known: {', '.join(SYNERGY_DEFAULTS)}")
    if bad := {k for k in SYNERGY_EXCLUSIVE if sw[k] < 0}:
        raise ValueError(f"[synergies]: {sorted(bad)} must be >= 0 (their pairs include effects that don't stack)")
    prefs.synergies, prefs.synergy_rule, partners = set(), {}, {}
    for key, a, b in synergies(prefs):
        w = float(sw[key])
        name = f"synergy: {label(prefs, a)} + {label(prefs, b)}"
        prefs.synergy_rule.setdefault(name, key)   # every pair, including rules set to 0 (the editor lists them)
        if not w or name in prefs.groups:
            continue
        prefs.groups[name] = ({a, b}, w, "all")
        prefs.synergies.add(name)
        for x, y in ((a, b), (b, a)):
            partners.setdefault(x, {}).setdefault(w, []).append(label(prefs, y))
    for k, by_w in partners.items():
        txt = "; ".join(f"{w:+g} with " + ", ".join(sorted(ys)) for w, ys in sorted(by_w.items()))
        notes[k] = (notes.get(k, "") + f" Synergy (once per pair, rules.py / [synergies]): {txt}.").strip()
    prefs.derived, prefs.rule_notes, prefs.model = derived, notes, model
