"""Find the best relic loadout across all vessels for each nightfarer, from a relic export + prefs/<character>.toml.

Usage:
    uv run relic_opt.py                 # optimize every character, relics read from your save in %APPDATA%\\Nightreign
    uv run relic_opt.py --sync          # add new effect/curse IDs to every prefs file (weight 0)
    uv run relic_opt.py SOURCE ...      # SOURCE: a NR0000.sl2 save, or an all_relics_exported_YYYYMMDD.xlsx export
Options: --character PROFILE (default: all; e.g. Raider, "Raider (Mage)"), --mode don|normal (default: each file's `mode`), --prefs FILE,
         --top N, --vessel TEXT (only vessels whose name contains TEXT), --per-vessel N, --slot NAME|N (save slot),
         --owned-only (default: also assume every guaranteed relic you don't have yet)

Modes: "don" (Deep of Night) fills 3 normal + 3 deep slots; "normal" fills only the 3 normal slots, never deep relics.

Model: each relic scores the sum of its effect weights ([stacking]: per copy; [once]: once per build, no
matter how many copies) + its curse weights + curse_count_penalty per curse. Game rules (rules.py) combine rally tiers,
add synergy pairs and the multiplicative synergy of damage multipliers on the same attacks, merge alias IDs and
enforce effects that don't stack with each other. Solved exactly as an integer program (HiGHS), per vessel, with
multiplicative synergy bounded by chords and every build re-scored exactly; next-best builds are found by excluding
each previous relic set.
"""
import argparse, heapq, itertools, json, math, re, sys, time, tomllib
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
import pulp

import rules
import sl2_reader

NONE = 4294967295
COLOR = {"R": "Red", "G": "Green", "B": "Blue", "Y": "Yellow"}
CHAR_TAG = re.compile(r"^\[(\w+)\]")
CHARACTERS = ["Wylder", "Guardian", "Ironeye", "Duchess", "Raider", "Revenant", "Recluse", "Executor", "Scholar", "Undertaker"]
PREFS_DIR = Path(__file__).with_name("prefs")
MODES = ("don", "normal")


def profiles():
    """Profile name -> prefs file. A file is a nightfarer's base profile ("Wylder"), or, with a top-level
    `variant = "Halo Scythe"`, a special build of it ("Wylder (Halo Scythe)") with its own weights. Ordered by
    CHARACTERS, each base before its variants."""
    found = []
    for path in PREFS_DIR.glob("*.toml"):
        p = tomllib.loads(path.read_text(encoding="utf-8"))
        c, v = p.get("character", "Raider"), p.get("variant")
        if c in CHARACTERS:
            found.append((CHARACTERS.index(c), v is not None, v or "", f"{c} ({v})" if v else c, path))
    return {name: path for *_, name, path in sorted(found)}


def prefs_path(profile):
    return profiles().get(profile) or PREFS_DIR / f"{profile.lower()}.toml"


def guaranteed_relics(relics):
    """Every fixed-effect relic in the game (EquipParamAntique names its effects: remembrance rewards, Nightlord and
    event relics, shop relics...) that isn't in `relics`, as relic dicts with negative rows (-relic id). Solves assume
    you have them all; they're never listed to keep or sell (you can't sell them). A relic whose effects match one you
    have or one already added (Witch's Brooch / Cracked Witch's Brooch) is left out."""
    t, out = sl2_reader.Tables(), []
    owned = {r.get("relic_id") for r in relics}
    key = lambda color, deep, effects: (color, deep, tuple(sorted(effects)))
    seen = {key(r["color"], r["deep"], [e for e, *_ in r["effects"]]) for r in relics if t.fixed_effects.get(r.get("relic_id"))}
    for rid in sorted(t.fixed_effects):
        effects = [rules.canon(e) for e in t.fixed_effects[rid]]
        if rid in owned or not effects or rid >= 100000:   # 7xxxxxx: unnamed one-effect test entries, not real relics
            continue
        name, color, deep = t.relic(rid)
        if rid not in t.relic_names:
            continue
        k = key(color, deep, effects)
        if k in seen:
            continue
        seen.add(k)
        out.append(dict(row=-rid, ref="guaranteed ", name=clean(name), color=color, deep=deep, relic_id=rid,
                        salable=False, effects=[(e, clean(t.effect(e)), None, None) for e in effects]))
    return out


def with_guaranteed(relics):
    """`relics` plus every guaranteed relic you don't have (listed first, so an identical copy is credited to it)."""
    return guaranteed_relics(relics) + relics


def clean(s):
    return " ".join(str(s).split())


# ---------------------------------------------------------------- data

def load_relics(path=None, slot=None):
    """Relics from a save (.sl2, default: the one in %APPDATA%) or a relic-editor .xlsx export. Deep-ness comes from the
    game's relic table (EquipParamAntique.isDeepRelic); `row` is the Excel row, or acquisition order for a save."""
    if path is None or Path(path).suffix.lower() in (".sl2", ".co2"):
        relics, _, _ = sl2_reader.load(path, slot)
        for r in relics:
            r["name"], r["ref"] = clean(r["name"]), "#"
            r["effects"] = [(rules.canon(e), clean(n), c, cn and clean(cn)) for e, n, c, cn in r["effects"]]
        return relics
    tables = sl2_reader.Tables()
    df = pd.read_excel(path)
    relics = []
    for idx, r in df.iterrows():
        effects = []
        for i in (1, 2, 3):
            e = int(r[f"Effect {i} (ID)"])
            if e == NONE:
                continue
            e = rules.canon(e)   # alias IDs of the same effect -> one ID
            c = int(r[f"Sec Effect {i} (ID)"])
            effects.append((e, clean(r[f"Effect {i} (Name)"]),
                            None if c == NONE else c, None if c == NONE else clean(r[f"Sec Effect {i} (Name)"])))
        name = clean(r["Relic Name"])
        rid = int(r["Item ID"]) & 0x00FFFFFF
        deep = tables.relics[rid][1] == "1" if rid in tables.relics else name.startswith("Deep")
        relics.append(dict(row=idx + 2, ref="row ", name=name, color=r["Relic Color"], deep=deep, effects=effects,
                           relic_id=rid, salable=tables.salable.get(rid, True)))
    return relics


REF_PATH = Path(__file__).with_name("reference") / "effect_ref.json"   # built by build_ref.py
# Stacking the reference sheet gives only in its notes ("See Notes"):
REF_KIND_OVERRIDE = {
    7040200: "stack",   # Improved Critical Hits +0: stacks with itself and with +1
    7040201: "once",    # Improved Critical Hits +1: doesn't stack with itself
    6040400: "once",    # Improved Throwing Knife Damage +1: stacks with +0, not with itself (assumed, like Critical Hits)
}


def load_ref():
    return json.loads(REF_PATH.read_text(encoding="utf-8")) if REF_PATH.exists() else {"effects": {}, "curses": {}}


def ref_kind(e, ref):
    """'stack' / 'once' per the reference sheet's "Stackable with self?" column, or None if it doesn't say."""
    if e in REF_KIND_OVERRIDE:
        return REF_KIND_OVERRIDE[e]
    st = ref["effects"].get(str(e), {}).get("stack", "").lower()
    return "stack" if st == "yes" else "once" if st in ("no", "n/a") else None


class Prefs:
    def __init__(self, path, relics, data=None):
        """`data` (an already-parsed prefs dict, e.g. from the web UI) overrides reading `path`."""
        p = data if data is not None else tomllib.loads(Path(path).read_text(encoding="utf-8"))
        self.raw = p
        self.character = p.get("character", "Raider")
        self.variant = p.get("variant")
        self.profile = f"{self.character} ({self.variant})" if self.variant else self.character
        self.mode = p.get("mode", "don")
        if self.mode not in MODES:
            sys.exit(f"prefs: mode must be one of {MODES}, not {self.mode!r}")
        self.curse_count_penalty = p.get("curse_count_penalty", 0)
        self.unknown_curse_weight = p.get("unknown_curse_weight", -5)
        self.vessels = p["vessels"]
        stack = {int(k): v for k, v in p.get("stacking", {}).items()}
        once = {int(k): v for k, v in p.get("once", {}).items()}
        if dup := set(stack) & set(once):
            sys.exit(f"prefs: IDs in both [stacking] and [once]: {sorted(dup)}")
        self.stack, self.once = stack, once
        self.curses = {int(k): v for k, v in p.get("curses", {}).items()}
        self.names, self.curse_names = {}, {}
        for r in relics:
            for e, n, c, cn in r["effects"]:
                self.names[e] = n
                if c is not None:
                    self.curse_names[c] = cn
        # Internal rule structures, filled by rules.apply():
        #   groups: name -> (ids, weight, mode): weight scores once if any ("any") / every ("all") member is equipped
        #   exclusive: list of id sets whose members don't stack with each other (only the best counts)
        self.groups, self.exclusive = {}, []
        rules.apply(self)
        if bad := {e for ids in self.exclusive for e in ids if e in self.stack}:
            sys.exit(f"prefs: effects that are exclusive with each other must be in [once], not [stacking]: {sorted(bad)}")
        ruled = {e for g, (ids, _, _) in self.groups.items() if g not in self.synergies for e in ids}
        self.unknown_effects = sorted(e for e, n in self.names.items() if e not in self.stack and e not in self.once
                                      and e not in ruled and not self.inert(e))
        self.unknown_curses = sorted(c for c in self.curse_names if c not in self.curses)

    def inert(self, e):
        """Effect tagged for another character and not explicitly weighted."""
        m = CHAR_TAG.match(self.names.get(e, ""))
        return bool(m) and m.group(1) != self.character and e not in self.stack and e not in self.once

    def curse_w(self, c):
        return self.curses.get(c, self.unknown_curse_weight) + self.curse_count_penalty


# ---------------------------------------------------------------- scoring

def relic_types(relics, prefs):
    """Collapse identical relics (same color, deep-ness, effects and curses) into one type with a row list,
    and drop types that can never add points (an empty slot is always allowed)."""
    types = {}
    for r in relics:
        key = (r["color"], r["deep"], tuple(sorted((e, c or 0) for e, _, c, _ in r["effects"])))
        types.setdefault(key, dict(r, rows=[]))["rows"].append(r["row"])
    out = []
    for t in types.values():
        ids = [e for e, *_ in t["effects"]]
        t["keys"] = set(ids) | {-c for _, _, c, _ in t["effects"] if c is not None}   # rule-group members: -ID = curse
        t["linear"] = (sum(prefs.stack.get(e, 0) for e in ids)
                       + sum(prefs.curse_w(c) for _, _, c, _ in t["effects"] if c is not None))
        t["once_ids"] = {e for e in ids if prefs.once.get(e, 0)}
        t["groups"] = {g for g, (gids, w, mode) in prefs.groups.items() if w and gids & t["keys"]}
        upside = t["linear"] + sum(max(prefs.once[e], 0) for e in t["once_ids"]) \
            + sum(max(prefs.groups[g][1], 0) for g in t["groups"])
        if upside > 1e-9:
            out.append(t)
    return out


def mult_counts(build, prefs, losers=frozenset()):
    """Copies of each damage multiplier (rules.MultSynergy member) that score in a build of relic types."""
    counts, members = Counter(), prefs.mult.members
    for t in build:
        for e, n, c, cn in t["effects"]:
            if e in members and e not in losers and (e in prefs.stack or prefs.once.get(e, 0)):
                counts[e] = counts[e] + 1 if e in prefs.stack else 1
            if c is not None and -c in members:
                counts[-c] += 1
    return counts


def score(build, prefs):
    """Authoritative score of a list of relic types, with a per-effect breakdown (multiplicative synergy under
    "~ name")."""
    parts = Counter()
    present = set()
    for t in build:
        present |= t["keys"]
        for e, n, c, cn in t["effects"]:
            if e in prefs.stack:
                parts[n] += prefs.stack[e]
            if c is not None:
                parts[f"<<{cn}>>"] += prefs.curse_w(c)
    losers, active = active_rules(present, prefs)
    for e in present - losers:
        if e > 0 and prefs.once.get(e, 0):
            parts[prefs.names[e]] += prefs.once[e]
    for g in active:
        parts[g if g in prefs.synergies else f"{g} (group)"] += prefs.groups[g][1]
    counts = mult_counts(build, prefs, losers)
    for k, v in prefs.mult.value(counts)[1].items():
        parts["~ " + rules.label(prefs, k)] += v * counts[k]
    return sum(parts.values()), parts


def active_rules(present, prefs):
    """(losers, active groups) for the set of present effects (and -curse IDs). Losers score nothing because a better
    member of the same exclusive group is equipped; a member's value is its once weight plus its positive synergies.
    Active groups: rule groups that score (none with a loser in it)."""
    groups = prefs.groups
    sat = [g for g, (ids, w, mode) in groups.items() if w and (ids & present if mode == "any" else ids <= present)]
    losers = set()
    for ids in prefs.exclusive:
        val = {e: max(prefs.once.get(e, 0), 0) + sum(groups[g][1] for g in sat if e in groups[g][0] and groups[g][1] > 0)
               for e in ids & present}
        pos = sorted((e for e in val if val[e] > 0), key=lambda e: (-val[e], e))
        losers.update(pos[1:])
    return losers, [g for g in sat if not groups[g][0] & losers]


# ---------------------------------------------------------------- MILP

def slots_of(vessel, deep):
    """(color, is_deep) per slot; outside Deep of Night only the 3 normal slots exist."""
    return [(c, False) for c in vessel["normal"]] + ([(c, True) for c in vessel["deep"]] if deep else [])


def arrange(used, slots):
    """[(slot, type)] for relic types `used`: the valid placement that is smallest by save row, slot by slot.
    The solver places relics that fit several slots arbitrarily; this makes the order depend only on the relics."""
    fits = lambda t, s: t["deep"] == slots[s][1] and (slots[s][0] == "W" or COLOR[slots[s][0]] == t["color"])
    best = None
    for perm in itertools.permutations(range(len(slots)), len(used)):
        if all(fits(t, s) for t, s in zip(used, perm)):
            key = [float("inf")] * len(slots)
            for t, s in zip(used, perm):
                key[s] = t["rows"][0]
            if best is None or key < best[0]:
                best = key, perm
    return sorted(zip(best[1], used), key=lambda st: st[0])


def vessel_bound(vessel, types, prefs, deep=True):
    """Cheap upper bound on a vessel's best score: its best score without multiplicative synergy (a plain MILP) plus
    the most synergy any of its builds could add."""
    return _model(vessel, types, prefs, deep, bound_only=True)


def solutions(vessel, types, prefs, deep=True):
    """Yield (score, build) for one vessel, best first, by exact score (multiplicative synergy included).

    The MILP objective is exact except for multiplicative synergy, where it is an upper bound (chords over a convex
    curve, mult_bound). Solutions come out in bound order; each is scored exactly and held until no later solution can
    beat it (its exact score >= the current bound), so builds are yielded in exact-score order."""
    prob, solver, slots, x, b, _ = _model(vessel, types, prefs, deep)
    held, tick = [], itertools.count()
    while True:
        if prob.solve(solver) != pulp.LpStatusOptimal:
            break
        bound = pulp.value(prob.objective)
        while held and -held[0][0] >= bound - 1e-7:
            sc, _, build = heapq.heappop(held)
            yield -sc, build
        chosen = [i for i in b if b[i].value() > .5]
        used = [types[i] for (i, s), v in x.items() if v.value() > .5]
        heapq.heappush(held, (-score(used, prefs)[0], next(tick), arrange(used, slots)))
        prob += _exclude(b, chosen)   # exactly this set of relic types next time
    while held:
        sc, _, build = heapq.heappop(held)
        yield -sc, build


def _exclude(b, chosen):
    """Constraint excluding exactly this set of relic types."""
    return pulp.lpSum(b[i] for i in chosen) - pulp.lpSum(b[i] for i in b if i not in chosen) <= len(chosen) - 1


def _model(vessel, types, prefs, deep, bound_only=False, plain=False):
    """The vessel's MILP: (problem, solver, slots, placement vars x, type-used vars b, objective expression); plain:
    without multiplicative synergy; bound_only: the vessel_bound value instead."""
    slots = slots_of(vessel, deep)
    prob = pulp.LpProblem("relics", pulp.LpMaximize)
    x = {}
    for i, t in enumerate(types):
        for s, (c, deep) in enumerate(slots):
            if t["deep"] == deep and (c == "W" or COLOR[c] == t["color"]):
                x[i, s] = pulp.LpVariable(f"x_{i}_{s}", cat="Binary")
    by_t, by_s = defaultdict(list), defaultdict(list)
    for (i, s), v in x.items():
        by_t[i].append(v)
        by_s[s].append(v)
    for vs in by_s.values():
        prob += pulp.lpSum(vs) <= 1
    u = {i: pulp.lpSum(vs) for i, vs in by_t.items()}
    b = {i: pulp.LpVariable(f"b_{i}", cat="Binary") for i in by_t}
    for i in by_t:
        prob += u[i] <= min(len(types[i]["rows"]), len(by_t[i])) * b[i]
        prob += b[i] <= u[i]

    obj = [types[i]["linear"] * u[i] for i in by_t]
    # once-effects and groups: indicator y = "present in build"
    holders, yv, zv = defaultdict(list), {}, {}
    for i in by_t:
        for e in types[i]["once_ids"]:
            holders[("e", e)].append(i)
        for g in types[i]["groups"]:
            if prefs.groups[g][2] == "any":
                holders[("g", g)].append(i)
    for g, (ids, w, mode) in prefs.groups.items():   # "all": z = every member present
        if mode != "all" or not w:
            continue
        per = [[i for i in by_t if m in types[i]["keys"]] for m in ids]
        if not all(per):
            continue
        z = zv[g] = pulp.LpVariable(f"z_{len(obj)}", 0, 1)
        if w > 0:
            for idxs in per:
                prob += z <= pulp.lpSum(b[i] for i in idxs)
        else:
            for combo in itertools.product(*per):
                prob += z >= pulp.lpSum(b[i] for i in combo) - (len(ids) - 1)
        obj.append(w * z)
    for k, idxs in holders.items():
        w = prefs.once[k[1]] if k[0] == "e" else prefs.groups[k[1]][1]
        y = yv[k] = pulp.LpVariable(f"y_{k[0]}_{k[1]}", 0, 1)
        if w > 0:
            prob += y <= pulp.lpSum(b[i] for i in idxs)
        else:
            for i in idxs:
                prob += y >= b[i]
        obj.append(w * y)
    for n, ids in enumerate(prefs.exclusive):   # one member of an exclusive group applies: its once weight and synergies
        members = {}
        for e in ids:
            vs = [yv[("e", e)]] if ("e", e) in yv and prefs.once[e] > 0 else []
            vs += [z for g, z in zv.items() if e in prefs.groups[g][0] and prefs.groups[g][1] > 0]
            if vs:
                members[e] = vs
        if len(members) > 1:
            ds = []
            for e, vs in members.items():
                d = pulp.LpVariable(f"d_{n}_{e}", 0, 1)
                ds.append(d)
                for v in vs:
                    prob += v <= d
            prob += pulp.lpSum(ds) <= 1
    solver = pulp.HiGHS(msg=False, gapRel=0)   # exactly optimal, so equal scores really are ties (favorites.solve)
    if bound_only:
        prob += pulp.lpSum(obj)
        if prob.solve(solver) != pulp.LpStatusOptimal:
            return 0.0
        best = pulp.value(prob.objective)
        return max(best, 0.0) + mult_bound(prob, prefs, types, by_t, u, yv, len(slots), ranges_only=True)
    if not plain:
        obj += mult_bound(prob, prefs, types, by_t, u, yv, len(slots))
    expr = pulp.lpSum(obj)
    prob += expr
    return [prob, solver, slots, x, b, expr]


SEG = 0.2         # chord width (in ln of a part's damage multiplier) bounding multiplicative synergy
FINE = 0.03       # ... near the best build without synergy
SLACK_PTS = 0.5   # a group whose synergy can't exceed this many points gets one chord (no binaries)


def mult_bound(prob, prefs, types, by_t, u, yv, nslots, ranges_only=False, base=None, solver=None):
    """Objective terms bounding multiplicative synergy from above, exact at chord breakpoints.

    For a group of parts with share s, synergy = K s (exp(L) - 1 - sum n_i x_i) with L = sum n_i ln(1 + x_i) linear in
    the copy counts n_i. exp is convex, so its chords over [Lmin, Lmax] lie above it; maximizing a convex piecewise
    function needs binaries (segment k may fill only once k-1 is full). Breakpoints are dense (FINE apart) around L of
    the best build without synergy (the `base` objective), where the best builds with synergy are found, and SEG
    apart elsewhere: the bound is valid everywhere and nearly exact where it matters."""
    mult = prefs.mult
    upper = 0.0
    if not mult.groups:
        return upper if ranges_only else []
    n, nmax = {}, {}
    for k, (x, _) in mult.members.items():
        if k > 0 and k not in prefs.stack:      # once: counts at most 1, via its presence indicator
            if ("e", k) in yv:
                n[k], nmax[k] = yv[("e", k)], 1
            continue
        terms, cap = [], 0
        for i in by_t:
            c = sum(1 for e, _, cu, _ in types[i]["effects"] if (e == k if k > 0 else cu == -k))
            if c:
                terms.append(c * u[i])
                cap += c * min(len(types[i]["rows"]), len(by_t[i]))
        if terms:
            n[k], nmax[k] = pulp.lpSum(terms), min(cap, nslots)   # an effect appears at most once per relic
    out, focus = [], {}
    if base is not None and n:
        prob.setObjective(pulp.lpSum(base))
        if prob.solve(solver) == pulp.LpStatusOptimal:
            focus = {k: pulp.value(v) or 0.0 for k, v in n.items()}
        prob.objective = None
    for gi, (share, ms) in enumerate(mult.groups):
        ms = [k for k in ms if k in n]
        if len(ms) < 2 and not (ms and nmax[ms[0]] > 1):
            continue
        K = mult.k * share
        lnm = {k: math.log1p(mult.members[k][0]) for k in ms}
        def extreme(sign):   # largest |L| reachable, counting copies only: at most 3 effects per relic
            room, tot = 3 * nslots, 0.0
            for k in sorted((k for k in ms if lnm[k] * sign > 0), key=lambda k: -abs(lnm[k])):
                c = min(nmax[k], room)
                tot, room = tot + c * lnm[k], room - c
            return tot
        lo, hi = extreme(-1), extreme(1)
        big = K * max(math.exp(hi) - 1 - hi, math.exp(lo) - 1 - lo)   # roughly the most synergy this group can add
        if big >= SLACK_PTS or ranges_only:   # worth binaries: tighten [lo, hi] with the LP relaxation of the relic choice
            L = pulp.lpSum(lnm[k] * n[k] for k in ms)
            for sense in (1, -1):
                prob.setObjective(sense * L)
                if prob.solve(pulp.HiGHS(msg=False, mip=False)) == pulp.LpStatusOptimal:
                    v = pulp.value(L) + sense * 1e-6
                    hi, lo = (min(hi, v), lo) if sense > 0 else (hi, max(lo, v))
            prob.objective = None
            lo, hi = min(lo, 0.0), max(hi, 0.0)   # the empty build (L = 0) is always possible
        if hi - lo <= 1e-12:
            continue
        if big < SLACK_PTS:
            bp = [lo, hi]
        else:
            segs = max(1, math.ceil((hi - lo) / SEG))
            bp = {lo + (hi - lo) * j / segs for j in range(segs + 1)}
            if focus:
                L0 = sum(lnm[k] * focus.get(k, 0) for k in ms)
                bp |= {L0 + FINE * j for j in range(-3, 4)}
            bp = sorted(v for v in bp if lo <= v <= hi)
            bp = [v for i, v in enumerate(bp) if i == 0 or v - bp[i - 1] > 1e-6]
            if bp[-1] < hi:
                bp.append(hi)
        if ranges_only:
            upper += K * max(math.exp(hi) - 1 - hi, math.exp(lo) - 1 - lo)   # synergy <= K (e^L - 1 - L): x >= ln(1+x)
            continue
        wd = [b2 - b1 for b1, b2 in zip(bp, bp[1:])]
        d = [pulp.LpVariable(f"md_{gi}_{j}", 0, w) for j, w in enumerate(wd)]
        for j in range(len(wd) - 1):   # fill in order: segment j+1 only once j is full
            z = pulp.LpVariable(f"mz_{gi}_{j}", cat="Binary")
            prob += d[j] >= wd[j] * z
            prob += d[j + 1] <= wd[j + 1] * z
        prob += pulp.lpSum(d) == pulp.lpSum(lnm[k] * n[k] for k in ms) - lo
        pts = [math.exp(v) for v in bp]
        out.append(K * (pts[0] - 1))
        out += [K * (pts[j + 1] - pts[j]) / wd[j] * d[j] for j in range(len(wd))]
        out += [-K * mult.members[k][0] * n[k] for k in ms]
    return upper if ranges_only else out


def best_builds(types, prefs, vessels, top, per_vessel, deep=True):
    """Lazily merge per-vessel solution streams into a global top list; identical relic sets across vessels merge."""
    streams, pending = {}, []
    heap, results, seen, per, tick = [], [], {}, defaultdict(list), itertools.count()

    def advance(name):
        if name not in streams:
            streams[name] = solutions(next(v for v in vessels if v["name"] == name), types, prefs, deep)
        for sc, build in streams[name]:
            heapq.heappush(heap, (-sc, next(tick), name, build))
            return

    if per_vessel or not prefs.mult.groups:
        for v in vessels:
            advance(v["name"])
    else:   # top overall only: open a vessel's (costly) stream only once its cheap bound could beat what's queued
        pending = sorted(((vessel_bound(v, types, prefs, deep), v["name"]) for v in vessels), reverse=True)
    while True:
        while pending and (not heap or pending[0][0] > -heap[0][0] - 1e-7):
            advance(pending.pop(0)[1])
        if not (heap and (len(results) < top or any(len(per[v["name"]]) < per_vessel for v in vessels))):
            break
        neg, _, name, build = heapq.heappop(heap)
        key = frozenset(Counter(id(t) for _, t in build).items())
        if key in seen:
            seen[key]["also"].append(name)
        else:
            res = dict(score=-neg, vessel=name, build=build, also=[])
            seen[key] = res
            if len(results) < top:
                results.append(res)
            per[name].append(res)
        if len(per[name]) < max(per_vessel, top):
            advance(name)
    return results, per


_JOB_CACHE = {}   # (prefs, relics, vessel, mode, n, fast) -> builds: an unchanged vessel isn't solved again
FAST_SPARE = 2    # fast solves: this many extra builds without synergy, re-ranked with it


def _vessel_job(job):
    """Worker: one vessel's best n builds (score, [(slot, relic type)]) for parsed prefs `raw` over `relics`.
    fast: the best n + FAST_SPARE builds without multiplicative synergy, scored exactly and re-ranked: near-instant
    and usually right, but a build that only wins through synergy can be missed."""
    raw, relics, vessel, deep, n, fast = job
    prefs = Prefs(None, relics, raw)
    types = relic_types(relics, prefs)
    if not fast:
        return list(itertools.islice(solutions(vessel, types, prefs, deep), n))
    prob, solver, slots, x, b, _ = _model(vessel, types, prefs, deep, plain=True)
    out = []
    for _ in range(n + FAST_SPARE):
        if prob.solve(solver) != pulp.LpStatusOptimal:
            break
        used = [types[i] for (i, s), v in x.items() if v.value() > .5]
        out.append((score(used, prefs)[0], arrange(used, slots)))
        prob += _exclude(b, [i for i in b if b[i].value() > .5])
    return sorted(out, key=lambda r: -r[0])[:n]


def _job_key(raw, relics, deep, fast):
    rk = (json.dumps({k: v for k, v in raw.items() if k != "vessels"}, sort_keys=True, default=str),
          tuple((r["row"], r.get("relic_id"), tuple(e for e, *_ in r["effects"])) for r in relics))
    return lambda v, n: (rk, json.dumps(v, sort_keys=True), deep, n, fast)


def exact_cached(raw, relics, top, per_vessel, deep=True):
    """Whether best_builds_parallel (exact) would answer from the cache alone."""
    ck = _job_key(raw, relics, deep, False)
    return all(ck(v, max(top, per_vessel)) in _JOB_CACHE for v in raw["vessels"])


def best_builds_parallel(executor, raw, relics, top, per_vessel, deep=True, fast=False):
    """best_builds with every vessel solved in parallel on `executor` (a process pool): same results. Each vessel
    contributes its best max(top, per_vessel) builds, merged in score order (ties in vessel order); identical relic
    sets across vessels merge as in best_builds (a vessel left short by that gets more, sequentially).
    fast: a quick preview instead (see _vessel_job), not guaranteed best."""
    vessels = raw["vessels"]
    want = max(top, per_vessel)
    ns = [want] * len(vessels)
    ck = _job_key(raw, relics, deep, fast)
    todo = [v for v in vessels if ck(v, want) not in _JOB_CACHE]
    for v, sols in zip(todo, executor.map(_vessel_job, [(raw, relics, v, deep, want, fast) for v in todo])):
        _JOB_CACHE[ck(v, want)] = sols
    while len(_JOB_CACHE) > 2000:   # oldest first
        del _JOB_CACHE[next(iter(_JOB_CACHE))]
    lists = [_JOB_CACHE[ck(v, want)] for v in vessels]
    while True:
        order = sorted(((-sc, vi, k, build) for vi, sols in enumerate(lists) for k, (sc, build) in enumerate(sols)),
                       key=lambda r: r[:3])
        results, seen, per = [], {}, defaultdict(list)
        for neg, vi, k, build in order:
            name = vessels[vi]["name"]
            key = frozenset(Counter(t["rows"][0] for _, t in build).items())
            if key in seen:
                seen[key]["also"].append(name)
            elif len(per[name]) < want:
                res = dict(score=-neg, vessel=name, build=build, also=[])
                seen[key] = res
                if len(results) < top:
                    results.append(res)
                per[name].append(res)
        short = [vi for vi, v in enumerate(vessels) if len(per[v["name"]]) < want and len(lists[vi]) == ns[vi]]
        if not short:
            break
        for vi in short:   # duplicates of earlier vessels' builds used up this vessel's list: fetch more
            ns[vi] += 2
            lists[vi] = _vessel_job((raw, relics, vessels[vi], deep, ns[vi], fast))
    return results, per


# ---------------------------------------------------------------- output

def fmt_relic(slot, t, prefs, vessel):
    colors = vessel["normal"] + vessel["deep"]
    label = f"{'D' if t['deep'] else 'N'}{slot + 1}"
    eff = " | ".join(n + (f" <<{cn}>>" if cn else "") for _, n, _, cn in t["effects"])
    rows = "guaranteed" if t["rows"][0] < 0 else \
        f"{t['ref']}{t['rows'][0]}" + (f" (dupes: {', '.join(map(str, t['rows'][1:]))})" if len(t["rows"]) > 1 else "")
    return f"  {label} [{colors[slot]}] {rows:<10} {t['name']}: {eff}"


def print_build(rank, res, prefs, vessels, deep=True):
    vessel = next(v for v in vessels if v["name"] == res["vessel"])
    total, parts = score([t for _, t in res["build"]], prefs)
    assert abs(total - res["score"]) < 1e-6, (total, res["score"])
    also = f"  (same relics also fit: {', '.join(res['also'])})" if res["also"] else ""
    colors = f"{vessel['normal']} | {vessel['deep']}" if deep else vessel["normal"]
    print(f"#{rank}  {total:.1f}  {res['vessel']} [{colors}]{also}")
    for s, t in res["build"]:
        print(fmt_relic(s, t, prefs, vessel))
    pos = ", ".join(f"{k} {v:+.1f}" for k, v in sorted(parts.items(), key=lambda kv: -kv[1]) if v > 0)
    neg = ", ".join(f"{k} {v:+.1f}" for k, v in sorted(parts.items(), key=lambda kv: kv[1]) if v < 0)
    print(f"     + {pos}")
    if neg:
        print(f"     - {neg}")
    print()


def stacking_mismatches(prefs, ref):
    """(id, prefs table, reference kind) for effects whose [stacking]/[once] placement disagrees with the sheet."""
    out = []
    for table, ids in (("stack", prefs.stack), ("once", prefs.once)):
        for e in ids:
            k = ref_kind(e, ref)
            if k and k != table and e in prefs.names:
                out.append((e, table, k))
    return out


def sync(prefs_path, prefs, export):
    import build_ref
    if Path(build_ref.DEFAULT_REF).exists():
        build_ref.build(export)              # refresh reference/effect_ref.json for any new IDs
    ref = load_ref()
    text = Path(prefs_path).read_text(encoding="utf-8")
    tag = f"# --- new in {Path(export).name if export else 'save'} {time.strftime('%Y-%m-%d')} (weight 0, review)"
    for table, hdr in (("stack", "\n[stacking]\n"), ("once", "\n[once]\n")):
        new = [e for e in prefs.unknown_effects if (ref_kind(e, ref) or "once") == table]
        if new:
            lines = "\n".join(f"{e} = 0     # {prefs.names[e]}" for e in new)
            text = text.replace(hdr, f"{hdr}{tag}\n{lines}\n", 1)
    if prefs.unknown_curses:
        lines = "\n".join(f"{c} = {prefs.unknown_curse_weight:<5} # {prefs.curse_names[c]}" for c in prefs.unknown_curses)
        text = text.replace("\n[curses]\n", f"\n[curses]\n{tag}\n{lines}\n", 1)
    Path(prefs_path).write_text(text, encoding="utf-8")
    print(f"added {len(prefs.unknown_effects)} effects, {len(prefs.unknown_curses)} curses to {prefs_path}")


def run(export, relics, path, a):
    prefs = Prefs(path, relics)
    if a.sync:
        return sync(path, prefs, export)
    deep = (a.mode or prefs.mode) == "don"
    mode_name = "Deep of Night" if deep else "normal expedition"
    print("#" * 20, f"{prefs.profile} - {mode_name} - {path}", "#" * 20, "\n")
    if prefs.unknown_effects or prefs.unknown_curses:
        print(f"WARNING: {len(prefs.unknown_effects)} effects scored 0 and {len(prefs.unknown_curses)} curses scored "
              f"{prefs.unknown_curse_weight} because they're not in prefs. Run with --sync to add them:")
        for e in prefs.unknown_effects:
            print(f"   effect {e}: {prefs.names[e]}")
        for c in prefs.unknown_curses:
            print(f"   curse  {c}: {prefs.curse_names[c]}")
        print()
    if bad := stacking_mismatches(prefs, load_ref()):
        print(f"WARNING: {len(bad)} effects stack differently from the reference sheet (prefs wins):")
        for e, table, k in bad:
            print(f"   {e}: {prefs.names[e]}  (prefs: {table}, reference: {k})")
        print()

    vessels = [v for v in prefs.vessels if not a.vessel or a.vessel.lower() in v["name"].lower()]
    top = a.top if a.top is not None else prefs.raw.get("top", 10)
    per_vessel = a.per_vessel if a.per_vessel is not None else prefs.raw.get("per_vessel", 1)
    types = relic_types(relics, prefs)
    results, per = best_builds(types, prefs, vessels, top, per_vessel, deep)

    print(f"{len(relics)} relics ({len(types)} distinct useful), {len(vessels)} vessels\n")
    print("=" * 30, f"TOP {top} OVERALL", "=" * 30)
    for k, res in enumerate(results, 1):
        print_build(k, res, prefs, vessels, deep)
    if per_vessel:
        print("=" * 30, f"BEST {per_vessel} PER VESSEL", "=" * 30)
        for v in sorted(vessels, key=lambda v: -max((r["score"] for r in per[v["name"]]), default=0)):
            for k, res in enumerate(per[v["name"]][:per_vessel], 1):
                print_build(k, res, prefs, vessels, deep)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export", nargs="?", help="NR0000.sl2 or .xlsx export (default: your save in %%APPDATA%%\\Nightreign)")
    ap.add_argument("--slot", help="save slot: player name or index (default: the one with the most relics)")
    ap.add_argument("--character", default="all",
                    help="one profile, e.g. Raider or 'Raider (Mage)', or 'all' (every prefs/*.toml)")
    ap.add_argument("--prefs", help="use this prefs file instead of prefs/<character>.toml")
    ap.add_argument("--mode", choices=MODES, help="don = 3 normal + 3 deep slots; normal = 3 normal slots only")
    ap.add_argument("--top", type=int)
    ap.add_argument("--per-vessel", type=int)
    ap.add_argument("--vessel", help="only vessels whose name contains this text")
    ap.add_argument("--sync", action="store_true", help="append unknown effect/curse IDs to prefs and exit")
    ap.add_argument("--owned-only", action="store_true",
                    help="only relics you own (default: also every guaranteed relic you don't have yet)")
    a = ap.parse_args()

    have = profiles()
    if a.prefs:
        paths = [Path(a.prefs)]
    elif a.character.lower() == "all":
        paths = list(have.values())
    else:
        name = next((c for c in have if c.lower() == a.character.lower()), None)
        if not name:
            sys.exit(f"no prefs file for {a.character!r}; have: {', '.join(have)}")
        paths = [have[name]]
    owned = load_relics(a.export, a.slot)
    relics = owned if a.owned_only else with_guaranteed(owned)
    print(f"{len(owned)} relics from {a.export or sl2_reader.default_save()}"
          + ("" if a.owned_only else f", plus {len(relics) - len(owned)} guaranteed relics you don't have (assumed; shown "
                                     f"as 'guaranteed'; --owned-only for the builds you can make now)") + "\n")
    for path in paths:
        run(a.export, relics, path, a)


if __name__ == "__main__":
    main()
