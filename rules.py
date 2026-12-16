"""Game-mechanics knowledge applied on top of the weights in prefs/<character>.toml.

Sources: the reference sheet (reference/useful_info.xlsx, "Stackable with self?" + notes) and game params
(reference/game_data.json, from the Attack Power Calculator). Everything here is fact about the game, not preference:
  * ALIASES       - IDs that are the same effect (unique-relic variants); scored as one effect.
  * Rally tiers   - +0 just turns the effect on; +1/+2 override it (so +0 adds nothing next to them); +1 stacks with +2;
                    exact duplicates add nothing. You weight +0, +1 and +2 (each on its own); +1 with +2 is worth
                    w(+1) x w(+2) / w(+0) (their healing multipliers multiply).
  * EXCLUSIVE     - effects that don't stack with each other; only the best one counts.
  * Multiplicative synergy - damage multipliers (Physical Attack Up, Improved X Attack Power, Strength, ...) that hit the
                    same attacks multiply. Your weights are their linear values; MultSynergy adds what multiplying adds
                    on top (a prefs file's [synergy] table says how your damage splits by source, weapon class and
                    element). See MultSynergy.
  * Synergies     - flat bonuses/penalties for pairs present together (a status curse with All Resistances Down or its
                    resistance, Dormant Power with its weapon class's effects, ...). SYNERGY_DEFAULTS, overridable in a
                    prefs file's [synergies] table. These are judgment calls, not game facts, kept here with the rules
                    because they're built from effect names.
"""
import re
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

ELEMS = ("magic", "fire", "lightning", "holy")
SYNERGY_MODEL_DEFAULTS = dict(points_per_pct_damage=1.0, sources=dict(weapon=0.7, skill=0.15, art=0.1, other=0.05),
                              weapon_classes={}, affinity_weapon=2 / 3, affinity_elemental=0.48,
                              elements={e: 0.25 for e in ELEMS}, skill_art_elemental=0.0)
HITS = ("weapon", "skill", "art")   # attack sources the multipliers below can apply to ("other": items, spells, status)
# Damage multipliers (game values, reference sheet) and the parts of your damage they apply to:
# (name pattern, multiplier from the match, predicate on a part, description).
# A part is dict(src=weapon|skill|art|other, cls=weapon class or None, el=phys|magic|fire|lightning|holy).
PHYS_UP = {None: 1.04, "1": 1.05, "2": 1.06, "3": 1.105, "4": 1.12}
ELEM_UP = {None: 1.045, "1": 1.055, "2": 1.065, "3": 1.105, "4": 1.12}
AFFINITY_UP = {None: 1.05, "1": 1.08, "2": 1.1}
MULT_RULES = [
    (r"^Physical Attack Up(?: \+(\d))?$", lambda m: PHYS_UP[m[1]],
     lambda b, m: b["src"] in HITS and b["el"] == "phys", "physical attacks"),
    (r"^Improved Melee Attack Power$", lambda m: 1.05, lambda b, m: b["src"] in HITS, "all attacks"),
    (r"^(Magic|Fire|Lightning|Holy) Attack Power Up(?: \+(\d))?$", lambda m: ELEM_UP[m[2]],
     lambda b, m: b["src"] in HITS and b["el"] == m[1].lower(), "{0} attacks"),
    (r"^Improved Affinity Attack Power(?: \+(\d))?$", lambda m: AFFINITY_UP[m[1]],
     lambda b, m: b["src"] in HITS and b["el"] in ELEMS, "elemental attacks"),
    (r"^Improved Skill Attack Power$", lambda m: 1.15, lambda b, m: b["src"] == "skill", "Character Skill"),
    (r"^Improved (?!Melee |Skill |Affinity )(.+?) Attack Power$", lambda m: 1.06 if m[1] == "Bow" else 1.09,
     lambda b, m: b["src"] == "weapon" and b["cls"] == m[1], "{0} attacks"),
    # Strength/Dexterity: what a point is worth depends on the character and weapon, which your weight already says:
    # multiplier None = read it off the weight (1 + weight / (points_per_pct_damage x 100 x share it applies to))
    (r"^(Strength|Dexterity) \+(\d)$", None,
     lambda b, m: b["src"] == "weapon" and b["el"] == "phys", "physical weapon attacks"),
]
MULT_CURSE_RULES = [   # stat curses: lower physical weapon damage, by what your weight says
    (r"^Reduced .*\b(Strength|Dexterity)\b", None,
     lambda b, m: b["src"] == "weapon" and b["el"] == "phys", "physical weapon attacks"),
]


class MultSynergy:
    """Compounding of damage multipliers that hit the same attacks, on top of their (linear) weights.

    Your damage is split into parts (source x weapon class x element, shares from the [synergy] table). Each damage
    multiplier (game value, MULT_RULES; Strength/Dexterity and stat curses: read off your weight) applies to some parts. Your weight stays the effect's value on its own; in each
    part the multipliers present multiply, and the extra over adding them up, share x (product - 1 - sum of (m - 1)) x
    100 x points_per_pct_damage, is the synergy (shared out per copy: see value()). An effect weighted 0 takes no part.
    Parts hit by the same set of effects are merged ("groups")."""

    def __init__(self, prefs):
        cfg = {**SYNERGY_MODEL_DEFAULTS, **prefs.raw.get("synergy", {})}
        self.cfg = cfg
        self.k = 100 * float(cfg["points_per_pct_damage"])
        src = {k: max(float(cfg["sources"].get(k, 0)), 0) for k in (*HITS, "other")}
        tot = sum(src.values()) or 1
        cls = {k: float(v) for k, v in cfg["weapon_classes"].items() if float(v) > 0}
        ct = sum(cls.values())
        cls = {k: v / ct for k, v in cls.items()} if ct else {None: 1.0}
        ew = {e: max(float(cfg["elements"].get(e, 0)), 0) for e in ELEMS}
        et = sum(ew.values()) or 1
        split = lambda frac: [("phys", 1 - frac)] + [(e, frac * ew[e] / et) for e in ELEMS]
        wel = float(cfg["affinity_weapon"]) * float(cfg["affinity_elemental"])
        parts = []
        for c, cs in cls.items():
            parts += [dict(src="weapon", cls=c, el=e, share=src["weapon"] / tot * cs * es) for e, es in split(wel)]
        for s_ in ("skill", "art"):
            parts += [dict(src=s_, cls=None, el=e, share=src[s_] / tot * es) for e, es in split(float(cfg["skill_art_elemental"]))]
        parts.append(dict(src="other", cls=None, el="phys", share=src["other"] / tot))
        parts = [b for b in parts if b["share"] > 1e-12]
        # members: effect ID (or -curse ID) -> (multiplier - 1, covered part indexes, description)
        weight = lambda e: prefs.stack.get(e, prefs.once.get(e, 0))
        cand = [(e, n, weight(e), MULT_RULES) for e, n in prefs.names.items() if not n.startswith("[")]
        cand += [(-c, n, prefs.curses.get(c, 0), MULT_CURSE_RULES) for c, n in prefs.curse_names.items()]
        self.members, self.why = {}, {}
        for k, n, w, rules_ in cand:
            for pat, mult, pred, desc in rules_:
                if (m := re.search(pat, n)) and w:
                    cov = [i for i, b in enumerate(parts) if pred(b, m)]
                    c = sum(parts[i]["share"] for i in cov)
                    if c > 1e-9:
                        x = mult(m) - 1 if mult else min(max(w / (self.k * c), -0.5), 0.5)
                        self.members[k] = (x, cov)
                        self.why[k] = f"x{1 + x:.3f} on {desc.format(*[g.lower() for g in m.groups() if g])} ({c:.0%} of your damage)"
                    break
        sets = {}
        for i, b in enumerate(parts):
            key = frozenset(k for k, (_, cov) in self.members.items() if i in cov)
            if len(key) and key:
                sets[key] = sets.get(key, 0) + b["share"]
        self.groups = [(share, sorted(key)) for key, share in sets.items()]   # [(share, [member, ...])]

    def value(self, counts):
        """(total synergy points, {member: points per copy}) for member counts (copies that score).

        In a group, synergy = product of (1 + x) over the copies - 1 - sum of x = the sum, over every set of 2+ copies,
        of the product of their x. Each such term is shared equally by the copies in it (the Shapley value), so
        identical copies get equal shares and a buff next to a curse gets a negative share. Per copy t that is
        x_t * (integral over z in [0, 1] of the product over the other copies of (1 + x z) dz - 1)."""
        total, per = 0.0, {}
        for share, ms in self.groups:
            ns = [(k, counts.get(k, 0), self.members[k][0]) for k in ms if counts.get(k, 0)]
            if sum(c for _, c, _ in ns) < 2:
                continue
            K = self.k * share
            for k, c, x in ns:
                poly = [1.0]   # product over the other copies of (1 + x z), coefficients by power of z
                for k2, c2, x2 in ns:
                    for _ in range(c2 - (k2 == k)):
                        poly = [a + x2 * b for a, b in zip(poly + [0.0], [0.0] + poly)]
                phi = K * x * (sum(a / (j + 1) for j, a in enumerate(poly)) - 1)
                per[k] = per.get(k, 0) + phi
                total += phi * c
        return total, per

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


def apply(prefs):
    """Fill prefs' effective tables from its user weights + the rules above. Sets prefs.rule_notes and prefs.mult."""
    notes = {}

    # Rally: scored as the value of the set of tiers present (+0 counts only without a tier). The +0 weight is an "any"
    # group (the mechanic), each tier adds its own weight over +0, and an "all" group adds what +1 with +2 is worth
    # beyond that: w(+1) x w(+2) / w(+0), since their healing multipliers multiply.
    w = prefs.once.pop(RALLY_BASE, 0)
    val = {e: prefs.once.pop(e, prefs.stack.pop(e, RALLY_VALUE[e] * w)) for e in RALLY_TIERS}
    both = val[RALLY_TIERS[0]] * val[RALLY_TIERS[1]] / w if w else sum(val.values())
    prefs.groups["rally"] = ({RALLY_BASE, *RALLY_TIERS}, w, "any")
    note = (f"Rally: +0 / +1 / +2 / +1 with +2 = {w:g} / " + " / ".join(f"{v:.3g}" for v in val.values())
            + f" / {both:.3g} (+1 with +2 = w(+1) x w(+2) / w(+0)); +0 adds nothing next to a tier, duplicates add nothing")
    for e, v in val.items():
        prefs.once[e] = v - w
        notes[e] = note
    notes[RALLY_BASE] = note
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
    prefs.mult = MultSynergy(prefs)
    for k, why in prefs.mult.why.items():
        notes[k] = (notes.get(k, "") + f" Multiplies with other damage multipliers on the same attacks: {why}.").strip()
    prefs.rule_notes = notes
