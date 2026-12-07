"""Brute-force cross-check of the MILP and the fast search (fast_search.py) on random small inventories, random
weights, characters and both modes.
Usage: uv run test_solver.py [NR0000.sl2 | all_relics_exported_YYYYMMDD.xlsx | -] [trials]   (default / "-": your save)"""
import itertools, random, sys, tomllib
from pathlib import Path
import numpy as np
import fast_search
import relic_opt as ro


def brute(vessel, types, prefs, deep):
    slots = ro.slots_of(vessel, deep)
    pools = [[None] + [t for t in types if t["deep"] == d and (c == "W" or ro.COLOR[c] == t["color"])] for c, d in slots]
    best = 0.0
    for combo in itertools.product(*pools):
        used = [t for t in combo if t is not None]
        ids = [id(t) for t in used]
        if any(ids.count(i) > len(t["rows"]) for i, t in zip(ids, used)):
            continue
        best = max(best, ro.score(used, prefs)[0])
    return best


def synergy_checks():
    """Synergy pairs on made-up relics: a curse pair, a resistance offsetting its curse, Dormant Power with its weapon
    class, and two Dormant Powers (only one applies), each scored by score() and found by the MILP."""
    t = ro.sl2_reader.Tables()
    filler = 7001100   # Continuous HP Recovery carries the curses (it has synergies of its own only with HP curses)

    def relic(row, color, e, c=None):
        return dict(row=row, ref="test ", name=f"test {row}", color=color, deep=c is not None, relic_id=0, salable=True,
                    effects=[(e, ro.clean(t.effect(e)), c, c and ro.clean(t.effect(c)))])
    madness, ard, resist = relic(1, "Red", filler, 6820400), relic(2, "Red", filler, 6850200), relic(3, "Red", 7003600)
    dormant_gh, gh_ap = relic(4, "Red", 6631300), relic(5, "Red", 7331300)
    dormant_cw, cw_ap = relic(6, "Red", 6632200), relic(7, "Red", 7332300)
    rel = [madness, ard, resist, dormant_gh, gh_ap, dormant_cw, cw_ap]
    raw = tomllib.loads(ro.prefs_path("Raider").read_text(encoding="utf-8"))
    raw["once"]["6631300"] = raw["once"]["6632200"] = 0
    raw["stacking"]["7331300"], raw["stacking"]["7332300"] = 4, 6.5   # [stacking] in raider.toml
    prefs = ro.Prefs(None, rel, raw)
    types = {t["rows"][0]: t for t in ro.relic_types(rel, prefs)}
    alone = lambda *rs: sum(ro.score([types[r["row"]]], prefs)[0] for r in rs)
    pair = lambda *rs: ro.score([types[r["row"]] for r in rs], prefs)[0] - alone(*rs)
    assert abs(pair(madness, ard) + 4) < 1e-9, pair(madness, ard)
    assert abs(pair(madness, resist) - 3) < 1e-9, pair(madness, resist)
    assert abs(pair(dormant_gh, gh_ap) - 5) < 1e-9, pair(dormant_gh, gh_ap)
    assert abs(pair(dormant_gh, gh_ap, dormant_cw, cw_ap) - 5) < 1e-9, "only one Dormant Power applies"
    assert abs(pair(dormant_gh, cw_ap)) < 1e-9
    vessel = dict(name="test", normal="RRR", deep="RRR")
    ts = list(types.values())
    got = next(ro.solutions(vessel, ts, prefs))[0]
    assert abs(got - brute(vessel, ts, prefs, True)) < 1e-6
    print("synergy checks ok")


def mult_checks(relics):
    """Multiplicative synergy: two Physical Attack Up +4 multiply on the physical part (exact formula); a weapon-class
    buff multiplies with Physical Attack Up but not with another class's buff; the MILP (bound + exact re-rank) matches
    brute force on samples rich in damage multipliers."""
    t = ro.sl2_reader.Tables()

    def relic(row, e):
        return dict(row=row, ref="test ", name=f"test {row}", color="Red", deep=False, relic_id=0, salable=True,
                    effects=[(e, ro.clean(t.effect(e)), None, None)])
    up1, up2, gh, cw = relic(1, 6001401), relic(2, 6001401), relic(3, 7331300), relic(4, 7332300)
    raw = tomllib.loads(ro.prefs_path("Raider").read_text(encoding="utf-8"))
    prefs = ro.Prefs(None, [up1, up2, gh, cw], raw)
    types = sorted(ro.relic_types([up1, up2, gh, cw], prefs), key=lambda t: t["rows"][0])   # up (2 rows), gh, cw
    up, ghT, cwT = types
    sc = lambda *ts: ro.score(list(ts), prefs)[0]
    m = prefs.mult
    x, cov = m.members[6001401]
    share = sum(s for s, ms in m.groups if 6001401 in ms)
    assert abs(sc(up, up) - 2 * sc(up) - m.k * share * x * x) < 1e-9          # (1+x)^2 - 1 - 2x = x^2 on its parts
    assert sc(up, ghT) > sc(up) + sc(ghT) + 1e-6                               # overlap: Great Hammer physical hits
    assert abs(sc(ghT, cwT) - sc(ghT) - sc(cwT)) < 1e-9                         # different weapons: no overlap
    vessel = dict(name="test", normal="RRR", deep="")
    assert abs(next(ro.solutions(vessel, types, prefs, False))[0] - brute(vessel, types, prefs, False)) < 1e-6
    rng = random.Random(7)
    for prof in ("Raider", "Duchess", "Executor"):
        raw = tomllib.loads(ro.prefs_path(prof).read_text(encoding="utf-8"))
        prefs = ro.Prefs(None, relics, raw)
        hot = [r for r in relics if any(e in prefs.mult.members or c is not None and -c in prefs.mult.members
                                        for e, _, c, _ in r["effects"])]
        for trial in range(4):
            sample = rng.sample(hot, min(len(hot), 30)) + rng.sample(relics, 15)
            types = ro.relic_types(sample, prefs)
            vessel = rng.choice(raw["vessels"])
            sols = ro.solutions(vessel, types, prefs, True)
            got = [next(sols)[0] for _ in range(3)]
            exp = brute(vessel, ro.relic_types(sample, prefs), prefs, True)
            assert abs(got[0] - exp) < 1e-6 and got == sorted(got, reverse=True), (prof, got, exp)
    print("multiplicative synergy checks ok")


def main():
    relics = ro.load_relics(sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] != "-" else None)
    trials = int(sys.argv[2]) if len(sys.argv) > 2 else 30
    files = list(ro.profiles().values())
    rng = random.Random(1)
    for trial in range(trials):
        base = tomllib.loads(rng.choice(files).read_text(encoding="utf-8"))
        deep = rng.random() < 0.5
        raw = dict(base)
        # random weights, including negatives, on every effect/curse/group
        raw["stacking"] = {k: rng.choice([0, 0, rng.uniform(-3, 8)]) for k in base["stacking"]}
        raw["once"] = {k: rng.choice([0, 0, rng.uniform(-3, 8)]) for k in base["once"]}
        raw["curses"] = {k: rng.uniform(-6, 0) for k in base["curses"]}
        raw["once"][str(ro.rules.RALLY_BASE)] = rng.uniform(0, 10)
        raw["synergies"] = {k: rng.choice([0, rng.uniform(0 if k in ro.rules.SYNERGY_EXCLUSIVE else -6, 8)])
                            for k in ro.rules.SYNERGY_DEFAULTS}
        raw["synergy"] = dict(base.get("synergy", {}), points_per_pct_damage=rng.uniform(0.2, 2))
        prefs = ro.Prefs(None, relics, raw)
        for ids in prefs.exclusive:            # exclusive effects: positive weights so they compete
            for e in ids:
                prefs.once[e] = rng.uniform(1, 8)
        vessel = rng.choice(base["vessels"])
        # small sample, biased toward relics with group members so groups/exclusives are exercised
        grouped = {e for ids, _, _ in prefs.groups.values() for e in ids}
        hot = [r for r in relics if any(e in grouped or c is not None and -c in grouped for e, _, c, _ in r["effects"])]
        sample = rng.sample(relics, 40) + rng.sample(hot, 20)
        sample += [dict(r) for r in rng.sample(sample, 5)]      # duplicates (same effects, different rows)
        for k, r in enumerate(sample[-5:]):
            r["row"] = 100000 + k
        types = ro.relic_types(sample, prefs)
        got = next(ro.solutions(vessel, types, prefs, deep), (0.0, []))[0]
        exp = brute(vessel, ro.relic_types(sample, prefs), prefs, deep)
        fast = fast_search.top_builds(vessel, types, prefs, deep, 1)[0][0]
        sc = fast_search.Scorer(types, prefs)   # vectorized score() on random builds (index len(types): no relic)
        builds = np.array([[rng.randrange(len(types) + 1) for _ in range(6)] for _ in range(300)])
        ref = [ro.score([types[i] for i in b if i < len(types)], prefs)[0] for b in builds]
        assert np.allclose(sc(builds), ref, rtol=0, atol=1e-9), "fast_search.Scorer disagrees with score()"
        status = "ok" if abs(got - exp) < 1e-6 and abs(fast - exp) < 1e-6 else "MISMATCH"
        print(f"trial {trial:2} {'DoN' if deep else 'normal':6} {vessel['name']:32} milp {got:7.2f}  fast {fast:7.2f}  "
              f"brute {exp:7.2f}  {status}")
        if status != "ok":
            sys.exit(1)
    print("all trials match")
    synergy_checks()
    mult_checks(relics)
    owned = {r.get("relic_id") for r in relics}
    extra = ro.guaranteed_relics(relics)   # not owned, never a real row, named, not sellable, no duplicates
    for r in extra:
        assert r["row"] < 0 and r["relic_id"] not in owned and not r["salable"], r
        assert not r["name"].startswith("Unknown") and not any(n.startswith("Unknown") for _, n, _, _ in r["effects"]), r
    keys = [(r["color"], r["deep"], tuple(sorted(e for e, *_ in r["effects"]))) for r in extra]
    assert len(keys) == len(set(keys)), "duplicate guaranteed relics"
    print(f"{len(extra)} guaranteed relics ok")


if __name__ == "__main__":
    main()
