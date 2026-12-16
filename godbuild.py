"""God build: a profile's best possible build out of every relic the game can make, owned or not.

A random normal relic rolls up to 3 effects from one pool (AttachEffectTableParam 110/210/310; the legacy and expedition
tables are subsets); a random deep relic has up to 3 effects, each "strong" (table 2000000, with a curse from 3000000)
or "plain" (2200000), in every mix. A relic's color doesn't limit its effects. Two effects on one relic never share a
compatibility group (or repeat). Fixed-effect relics (remembrance, Nightlord, shop...) are options too; their colors
must fit the vessel.

The score only sees the multiset of effects and curses, so the search is over effects ("items"): a normal effect, a
deep strong effect with its curse, a deep plain effect, or a whole fixed relic. Packing: n normal effects fit in k
relics iff n <= 3k and no compatibility group occurs more than k times (deal them round-robin); the same for deep.
  1. beam search: builds grown one item at a time (all expansions scored exactly by fast_search.Scorer, the BEAM best
     kept), every build seen remembered;
  2. closure: every one-item change (swap, add, remove) of the best builds, then every two-item change with the
     PAIR_ADD most promising items, repeated until the best build stops changing; then each curse re-picked from all;
  3. the best build that packs into relics is laid out on one of the profile's vessels and scored by relic_opt.score.
Like fast_search it's a search, not a proof: what it reports is exact, but a better build could in principle exist.

CLI:  uv run godbuild.py [--profile Raider] [--normal]
"""
import argparse, collections, itertools, time, tomllib

import numpy as np

import bazaar
import fast_search as fs
import relic_opt as ro
import rules
import sl2_reader

BEAM = 1500
TOP = 40          # builds the closure starts from
PAIR_ADD = 40     # two-item changes: the items with the best single-change gains
NORMAL_TABLES = (110, 210, 310, 100, 200, 300)
STRONG, PLAIN, CURSE = (2000000,), (2200000, 2100000), 3000000
CURSE_CANDS = 6   # curses tried with each strong effect in the search (all of them in the final polish)
COLORS = ["Red", "Green", "Blue", "Yellow"]


def make_prefs(raw):
    """Prefs that know every rollable effect and curse, and every fixed relic; plus those pools."""
    T, compat = bazaar.tables()
    tab = sl2_reader.Tables()
    pool = lambda ts: sorted({rules.canon(e) for t in ts for e, _ in T[t]})
    N, S, P, C = pool(NORMAL_TABLES), pool(STRONG), pool(PLAIN), sorted({c for c, _ in T[CURSE]})
    G = ro.guaranteed_relics([])
    dummy = [dict(effects=[(e, ro.clean(tab.effect(e)), None, None) for e in sorted(set(N) | set(S) | set(P))]),
             dict(effects=[(0, "", c, ro.clean(tab.effect(c))) for c in C])]
    p = ro.Prefs(None, G + dummy, raw)
    cls = {}
    for e, c in compat.items():   # compatibility group of each canonical effect (its own if none)
        cls.setdefault(rules.canon(e), c if c > 0 else None)
    return p, dict(N=N, S=S, P=P, C=C, G=G, cls=cls)


def search(raw, deep=True, relics=None, progress=None):
    """Best build found. Returns a JSON-able dict: relics (relic dicts in slot order), vessel, slots, score, base."""
    progress = progress or (lambda f, m: None)
    t0 = time.time()
    progress(0.0, "Reading the roll tables")
    p, pools = make_prefs(raw)
    N, S, P, C, G, CL = (pools[k] for k in ("N", "S", "P", "C", "G", "cls"))
    vessels = raw["vessels"]
    gtypes = [ro.relic_types([g], p) for g in G]
    G = [g for g, t in zip(G, gtypes) if t and (deep or not g["deep"])]
    gtypes = [t[0] for t in gtypes if t and (deep or not t[0]["deep"])]
    eff = sorted(set(N) | set(S) | set(P))
    pe = [dict(effects=[(e, p.names.get(e, ""), None, None)], keys={e}, linear=p.stack.get(e, 0), rows=[0],
               color="Red", deep=False) for e in eff]
    pc = [dict(effects=[(0, "", c, p.curse_names.get(c, ""))], keys={-c}, linear=p.curse_w(c), rows=[0],
               color="Red", deep=False) for c in C]
    ALL = pe + pc + gtypes
    EA = len(ALL)
    ei = {e: i for i, e in enumerate(eff)}
    ci = {c: len(pe) + i for i, c in enumerate(C)}
    gi0 = len(pe) + len(pc)
    sc = fs.Scorer(ALL, p)
    empty = float(sc(np.full((1, 1), EA))[0])
    one = lambda cols: sc(np.array(cols, np.int64)[:, None]) - empty
    # useful: adds points alone, or is in a rule group / synergy pair with positive weight
    grouped = {k for g, (ids, w, _) in p.groups.items() if w > 0 for k in ids}
    d_e = one([ei[e] for e in eff])
    useful = {e for e, d in zip(eff, d_e) if d > 1e-9 or e in grouped}
    d_c = one([ci[c] for c in C])
    curse_rank = [C[i] for i in np.argsort(-d_c, kind="stable")]
    ccands = list(dict.fromkeys(curse_rank[:CURSE_CANDS] + [c for c in C if -c in grouped]))

    # items: (pseudo-type columns, side, effect group, curse group, fixed relic color)
    gid = {}
    group = lambda e: gid.setdefault(("e", CL.get(e) or ("own", e)), len(gid))
    cgroup = lambda c: gid.setdefault(("c", CL.get(c) or ("own", c)), len(gid))
    items = []
    for e in N:
        if e in useful:
            items.append(([ei[e]], "N", group(e), None, None))
    if deep:
        for e in P:
            if e in useful:
                items.append(([ei[e]], "D", group(e), None, None))
        for e in S:
            if e in useful:
                for c in ccands:
                    items.append(([ei[e], ci[c]], "D", group(e), cgroup(c), None))
    for k, g in enumerate(G):
        items.append(([gi0 + k], "GD" if g["deep"] else "GN", None, None, g["color"]))
    I = len(items)
    progress(0.02, f"{I} candidate effects and relics")
    L = 18 if deep else 9   # most items in a build (all effect items)
    NIL = I                 # empty item
    cols = np.full((I + 1, 2), EA, np.int64)
    for k, (c_, *_rest) in enumerate(items):
        cols[k, :len(c_)] = c_
    side = np.array([it[1] for it in items] + [""])
    f_n, f_d = (side == "N").astype(np.int64), (side == "D").astype(np.int64)
    f_gn, f_gd = (side == "GN").astype(np.int64), (side == "GD").astype(np.int64)
    BIG = 10 ** 6
    g_e = np.array([it[2] if it[2] is not None else -1 for it in items] + [-1])
    g_c = np.array([it[3] if it[3] is not None else -1 for it in items] + [-1])
    col4 = np.zeros((I + 1, 4), np.int64)
    for k, it in enumerate(items):
        if it[4]:
            col4[k, COLORS.index(it[4])] = 1
    masks = np.array([[(m >> b) & 1 for b in range(4)] for m in range(16)])          # 16 x 4
    vs = []
    for v in vessels:
        cnt = lambda s: np.array([sum(ro.COLOR.get(ch) == c for ch in s) for c in COLORS])
        vs.append((cnt(v["normal"]), v["normal"].count("W"), cnt(v["deep"]), v["deep"].count("W")))

    def multiplicity_ok(g, rows, lim, sel):
        """No group (among items where sel) occurs more than lim (per row) times."""
        x = np.where(sel[rows] & (g[rows] >= 0), g[rows], BIG + np.arange(rows.shape[1]))
        x = np.sort(x, 1)
        ok = np.ones(len(rows), bool)
        for m in range(0, 4):   # bad if some group occurs m + 1 times while the limit is m
            if m + 1 > x.shape[1]:
                break
            rep = (x[:, m:] == x[:, :x.shape[1] - m]).any(1) if m else (x < BIG).any(1)
            ok &= ~((lim == m) & rep)
        return ok

    def valid(rows):
        nn, nd = f_n[rows].sum(1), f_d[rows].sum(1)
        ngn, ngd = f_gn[rows].sum(1), f_gd[rows].sum(1)
        ok = (ngn <= 3) & (ngd <= 3) & (nn <= 3 * (3 - ngn)) & (nd <= 3 * (3 - ngd))
        isn, isd = side == "N", side == "D"
        ok &= multiplicity_ok(g_e, rows, 3 - ngn, isn) & multiplicity_ok(g_e, rows, 3 - ngd, isd)
        ok &= multiplicity_ok(g_c, rows, 3 - ngd, isd)
        has_g = (ngn + ngd) > 0
        if has_g.any():
            r = rows[has_g]
            cn = (col4 * f_gn[:, None])[r].sum(1)
            cd = (col4 * f_gd[:, None])[r].sum(1)
            fit = np.zeros(len(r), bool)
            for sn, wn, sd, wd in vs:
                a = ((cn @ masks.T) <= (masks @ sn) + wn).all(1) & ((cd @ masks.T) <= (masks @ sd) + wd).all(1)
                fit |= a
            ok[has_g] &= fit
        return ok

    def score(rows):
        out = np.empty(len(rows))
        for z in range(0, len(rows), 200000):
            out[z:z + 200000] = sc(cols[rows[z:z + 200000]].reshape(min(200000, len(rows) - z), -1))
        return out

    R = np.random.default_rng(0).integers(1, 2 ** 62, I + 1)
    R[NIL] = 0
    keyof = lambda rows: (R[rows]).sum(1)   # multiset hash (wraps; collisions negligible)
    seen = {}

    def remember(rows, s):
        for k_, r_, s_ in zip(keyof(rows).tolist(), rows, s.tolist()):
            if k_ not in seen or s_ > seen[k_][0]:
                seen[k_] = (s_, r_)

    beam = np.full((1, L), NIL)
    remember(beam, score(beam))
    for step in range(L):   # 1. beam search
        progress(0.03 + 0.6 * step / L, f"Growing builds: {step + 1} of up to {L} effects")
        nb = np.repeat(beam, I, 0)
        nb[:, L - 1] = np.tile(np.arange(I), len(beam))   # last position is NIL (rows kept sorted, NIL last)
        nb = np.sort(nb, 1)
        nb = nb[np.unique(keyof(nb), return_index=True)[1]]
        nb = nb[valid(nb)]
        if not len(nb):
            break
        s = score(nb)
        top = np.argsort(-s, kind="stable")[:BEAM * 4]
        remember(nb[top], s[top])
        beam = nb[top[:BEAM]]
        if (beam[:, L - 1] != NIL).all():
            beam = beam[:0]
        beam = beam[beam[:, L - 1] == NIL]
        if not len(beam):
            break

    def best(n):
        return [r for _, r in sorted(seen.values(), key=lambda sr: -sr[0])[:n]]

    def single(b):
        """Every one-item change of build b: replace any position (or NIL) by any item or NIL."""
        out = np.repeat(b[None], L * (I + 1), 0)
        out[np.arange(len(out)), np.repeat(np.arange(L), I + 1)] = np.tile(np.arange(I + 1), L)
        return np.sort(out, 1)

    done1, done2 = set(), set()
    rnd = 0
    while True:   # 2. closure
        rnd += 1
        progress(min(0.9, 0.65 + 0.03 * rnd), f"Trying changes to the best builds (round {rnd})")
        todo = [b for b in best(TOP) if int(keyof(b[None])[0]) not in done1]
        if todo:
            for b in todo:
                done1.add(int(keyof(b[None])[0]))
                nb = single(b)
                nb = nb[valid(nb)]
                remember(nb, score(nb))
            continue
        todo = [b for b in best(3) if int(keyof(b[None])[0]) not in done2]
        if not todo:
            break
        for b in todo:
            done2.add(int(keyof(b[None])[0]))
            nb = single(b)   # promising items: best gains as a single change of b
            ok = valid(nb)
            s = np.where(ok, score(nb), -1e18)
            add_best = np.full(I + 1, -1e18)
            np.maximum.at(add_best, np.tile(np.arange(I + 1), L), s)
            cand = np.argsort(-add_best)[:PAIR_ADD]
            pos = list(itertools.combinations(range(L), 2))
            prs = [(a, c) for a in cand for c in cand if a <= c]
            out = np.repeat(b[None], len(pos) * len(prs), 0)
            pi = np.repeat(np.arange(len(pos)), len(prs))
            qi = np.tile(np.arange(len(prs)), len(pos))
            P_ = np.array(pos)
            Q_ = np.array(prs)
            out[np.arange(len(out)), P_[pi, 0]] = Q_[qi, 0]
            out[np.arange(len(out)), P_[pi, 1]] = Q_[qi, 1]
            out = np.sort(out, 1)
            out = out[np.unique(keyof(out), return_index=True)[1]]
            out = out[valid(out)]
            remember(out, score(out))

    # 3. curses re-picked from all of them, then pack into relics
    progress(0.93, "Choosing curses and laying out the relics")
    for s_, b in sorted(seen.values(), key=lambda sr: -sr[0])[:200]:
        relics_, vessel, slots = _pack(b, items, NIL, eff, C, cols, ci, G, gi0, vessels, deep, p, CL)
        if relics_ is None:
            continue
        # curse polish on the packed relics: each curse, all alternatives (keeping the relic's curses distinct)
        relics_ = _polish_curses(relics_, C, p, CL)
        total = ro.score([t for r in relics_ if r for t in ro.relic_types([r], p)], p)[0]
        base = None
        if relics is not None:
            types = ro.relic_types(relics, p)
            sc0 = fs.Scorer(types, p)
            base = max((fs.top_builds(v, types, p, deep, 1, sc0) or [(0.0, [])])[0][0] for v in vessels)
        progress(1.0, "Done")
        return dict(relics=relics_, vessel=vessel, slots=slots, score=round(total, 2), deep=deep,
                    base=None if base is None else round(base, 2), seconds=round(time.time() - t0), items=I)
    raise RuntimeError("no build could be packed into relics")


def _pack(b, items, NIL, eff, C, cols, ci, G, gi0, vessels, deep, p, CL):
    """Build items b -> relic dicts placed on a vessel: (relics in slot order, vessel name, slot list) or None."""
    tab_names = {**p.names}
    nrm, dp, fixed = [], [], []
    for k in b.tolist():
        if k == NIL:
            continue
        c_, sd, _, _, _ = items[k]
        if sd in ("GN", "GD"):
            fixed.append(G[c_[0] - gi0])
        else:
            e = eff[c_[0]]
            cur = C[c_[1] - (len(eff))] if len(c_) > 1 else None
            (nrm if sd == "N" else dp).append((e, cur))
    gn = [g for g in fixed if not g["deep"]]
    gd = [g for g in fixed if g["deep"]]
    grp = lambda e: ("e", CL.get(e) or e)
    cgrp = lambda c: ("c", CL.get(c) or c)

    def bins(effs, k):
        """Deal effects into k relics: no group twice per relic (backtracking; tiny)."""
        effs = sorted(effs, key=lambda ec: (ec[1] is None, str(grp(ec[0]))))
        out = [[] for _ in range(k)]

        def go(i):
            if i == len(effs):
                return True
            e, c = effs[i]
            for r in out:
                if len(r) < 3 and all(grp(x) != grp(e) for x, _ in r) and (c is None or all(y is None or cgrp(y) != cgrp(c) for _, y in r)):
                    r.append((e, c))
                    if go(i + 1):
                        return True
                    r.pop()
            return False
        return [r for r in out if r] if go(0) else None

    nb = bins(nrm, 3 - len(gn))
    db = bins(dp, 3 - len(gd)) if deep else []
    if nb is None or db is None:
        return None, None, None
    sizes = {1: "Delicate", 2: "Polished", 3: "Grand"}
    rand = lambda r, d: dict(row=0, ref="", note="random: any relic that rolls these", salable=True, deep=d, color=None,
                             name=(f"Deep relic ({len(r)} effect{'s' if len(r) > 1 else ''})" if d else f"{sizes[len(r)]} relic"),
                             effects=[(e, tab_names.get(e, str(e)), c, p.curse_names.get(c) if c else None) for e, c in r])
    for v in vessels:   # first vessel the fixed relics fit
        placed = []
        for want, slots_, d in ((gn, v["normal"], False), (gd, v["deep"] if deep else "", True)):
            free = list(range(len(slots_)))
            got = {}
            for perm in itertools.permutations(free, len(want)):
                if all(slots_[s] == "W" or ro.COLOR[slots_[s]] == g["color"] for g, s in zip(want, perm)):
                    got = dict(zip(perm, want))
                    break
            else:
                if want:
                    got = None
            if got is None:
                placed = None
                break
            placed.append((got, slots_, d))
        if placed is None:
            continue
        out = []
        for (got, slots_, d), rs in zip(placed, (nb, db)):
            rs = list(rs)
            for s in range(len(slots_)):
                if s in got:
                    out.append(dict(got[s], note="fixed relic: always these effects"))
                elif rs:
                    r = rand(rs.pop(0), d)
                    r["color"] = ro.COLOR.get(slots_[s], "Red")
                    out.append(r)
                else:
                    out.append(None)
        return out, v["name"], [(c, False) for c in v["normal"]] + ([(c, True) for c in v["deep"]] if deep else [])
    return None, None, None


def _polish_curses(relics, C, p, CL):
    """Each curse on a random deep relic: the best of all curses (others fixed), repeated until nothing changes."""
    real = [r for r in relics if r]
    cgrp = lambda c: CL.get(c) or c
    def total():
        ts = [t for r in real for t in ro.relic_types([r], p)]
        return ro.score(ts, p)[0]
    cur = total()
    changed = True
    while changed:
        changed = False
        for r in real:
            if r.get("note", "").startswith("fixed"):
                continue
            for i, (e, n, c, cn) in enumerate(r["effects"]):
                if c is None:
                    continue
                others = {cgrp(x[2]) for j, x in enumerate(r["effects"]) if j != i and x[2] is not None}
                for c2 in C:
                    if c2 == c or cgrp(c2) in others:
                        continue
                    r["effects"][i] = (e, n, c2, p.curse_names.get(c2))
                    s = total()
                    if s > cur + 1e-9:
                        cur, c, changed = s, c2, True
                    else:
                        r["effects"][i] = (e, n, c, cn)
    return relics


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--profile", default="Raider")
    ap.add_argument("--normal", action="store_true", help="Normal expedition (default: Deep of Night)")
    a = ap.parse_args()
    raw = tomllib.loads(ro.prefs_path(a.profile).read_text(encoding="utf-8"))
    r = search(raw, not a.normal, ro.load_relics(), lambda f, m: print(f"{f:4.0%} {m}", flush=True))
    print(f"\nGod build {r['score']} (your best now {r['base']}) on {r['vessel']}  ({r['seconds']} s, {r['items']} items)")
    for (c, d), rel in zip(r["slots"], r["relics"]):
        if rel is None:
            print(f"  {'D' if d else 'N'} {c}: (empty)")
            continue
        print(f"  {'D' if d else 'N'} {c}: {rel['name']}" + (f" [{rel['note']}]" if rel.get("note") else ""))
        for e, n, cu, cn in rel["effects"]:
            print(f"        {n}" + (f"   (curse: {cn})" if cu else ""))


if __name__ == "__main__":
    main()
