"""Small Jar Bazaar odds: how much one random Scenic Flatstone (600 murk) or Deep Scenic Flatstone (1800 murk) relic is
expected to improve a profile's best build, current shop pools only (not the legacy stones).

Shop odds: the game's regulation.bin, ItemTableParam lots 49020 (Scenic) and 49300 (Deep Scenic): which tables a relic
rolls its effects (and curses) from; ShopLineupParam gives the prices. Colors are 25% each. Effect odds within a table:
AttachEffectTableParam (reference/save_editor/param; chanceWeight_dlc where it isn't -1). Two effects of a relic are
never the same or share a compatibilityId (the game rerolls; here those combinations are dropped and the rest
renormalized).

The new relic r goes in slot s of vessel v; the rest is a build on v without s (a "hole"). Per hole: its top K builds
(fast_search.top_builds) as partial builds B_j.  value(r) = max_j score(B_j + r);  gain = max(0, value - base).
score() is relic_opt.score exactly (fast_search.Scorer); r's effects and curses enter as one-effect pseudo-relics
(same score: it only sees the multiset of effects and curses).
  1. screen: additive per-effect deltas per B_j, plus the largest pairwise interaction over the B_j (and effect x curse,
     curse x curse): an upper bound on the gain; tuples that can't come within MARGIN of the base are skipped;
  2. effects exact per B_j, curses added with their per-B_j deltas (curses with identical deltas form one class);
  3. every (B_j, tuple) that can still beat the base: scored fully exact, curses included.
The reply's `dev` fields check the screen: (exact - screen) over the scored tuples, <= the margin if it bounds them.

CLI:  uv run bazaar.py [--profile Raider] [--normal] [--k 5]
"""
import argparse, collections, csv, itertools, multiprocessing as mp, os, time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

import fast_search as fs
import relic_opt as ro
import rules
import sl2_reader

PARAM = Path(__file__).with_name("reference") / "save_editor" / "param"
COLORS = ["Red", "Green", "Blue", "Yellow"]
CURSE_TABLE = 3000000
MARGIN = 0.5       # screen margin (points); tiers with 3 curses: MARGIN3 (a 3-curse interaction the pairwise bound misses)
MARGIN3 = 5.0

# stone -> template -> (probability, deep, effect tables, curse tables); ItemTableParam lots 49020 / 49300
STONES = {
    "Scenic Flatstone": dict(price=600, deep=False, templates={
        "Delicate (1 effect)": (0.45, [110], []),
        "Polished (2 effects)": (0.35, [210, 110], []),
        "Grand (3 effects)": (0.20, [310, 210, 110], [])}),
    "Deep Scenic Flatstone": dict(price=1800, deep=True, templates={
        "1 strong + curse": (0.05, [2000000], [CURSE_TABLE]),
        "1 plain": (0.05, [2200000], []),
        "1 strong + curse, 1 plain": (0.25, [2000000, 2200000], [CURSE_TABLE]),
        "2 strong + 2 curses": (0.10, [2000000] * 2, [CURSE_TABLE] * 2),
        "2 plain": (0.15, [2200000] * 2, []),
        "1 strong + curse, 2 plain": (0.12, [2000000, 2200000, 2200000], [CURSE_TABLE]),
        "2 strong + 2 curses, 1 plain": (0.08, [2000000, 2000000, 2200000], [CURSE_TABLE] * 2),
        "3 strong + 3 curses": (0.04, [2000000] * 3, [CURSE_TABLE] * 3),
        "3 plain": (0.16, [2200000] * 3, [])}),
}
POOL_TABLES = {False: (110, 210, 310), True: (2000000, 2200000)}   # every effect a normal / deep relic can roll


def tables():
    t = collections.defaultdict(list)
    with open(PARAM / "AttachEffectTableParam.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            w, wd = int(r["chanceWeight"]), int(r["chanceWeight_dlc"])
            w = wd if wd != -1 else w
            if w > 0 and int(r["attachEffectId"]) > 0:
                t[int(r["ID"])].append((int(r["attachEffectId"]), w))
    with open(PARAM / "AttachEffectParam.csv", encoding="utf-8") as f:
        compat = {int(r["ID"]): int(r["compatibilityId"]) for r in csv.DictReader(f)}
    return t, compat


_W = {}   # worker state


def _setup(raw, relics):
    """Prefs (knowing every rollable effect's and curse's name) and relic types; in this process."""
    TABLES, compat = tables()
    tab = sl2_reader.Tables()
    allfx = sorted({rules.canon(e) for t in (*POOL_TABLES[False], *POOL_TABLES[True]) for e, _ in TABLES[t]})
    curses = sorted({c for c, _ in TABLES[CURSE_TABLE]})
    dummy = [dict(effects=[(e, ro.clean(tab.effect(e)), None, None) for e in allfx]),
             dict(effects=[(0, "", c, ro.clean(tab.effect(c))) for c in curses])]
    p = ro.Prefs(None, relics + dummy, raw)
    _W.update(TABLES=TABLES, compat=compat, prefs=p, types=ro.relic_types(relics, p), allfx=allfx, curses=curses, K=None)


def _hole(vessel, s):
    v = dict(vessel)
    n = len(v["normal"])
    if s < n:
        v["normal"] = v["normal"][:s] + v["normal"][s + 1:]
    else:
        v["deep"] = v["deep"][:s - n] + v["deep"][s - n + 1:]
    return v


def _hole_job(job):
    vi, deep, s, k = job
    p, types = _W["prefs"], _W["types"]
    if "sc" not in _W:
        _W["sc"] = fs.Scorer(types, p)
    ix = {id(t): i for i, t in enumerate(types)}
    out = fs.top_builds(_hole(p.vessels[vi], s), types, p, deep, k, _W["sc"])
    return job, [(sc, [ix[id(t)] for _, t in b]) for sc, b in out]


def _bshape(m, i, n):
    sh = [1] * m
    sh[i] = n
    return sh


def analyze(raw, relics, deep=True, k=5, progress=None, workers=None):
    """Expected gain of `raw`'s best build (Deep of Night if `deep`, else Normal) from one relic of each stone.
    progress(fraction, message) is called along the way. Returns a JSON-able dict (see the end)."""
    progress = progress or (lambda f, m: None)
    t0 = time.time()
    progress(0.0, "Reading the roll tables")
    _setup(raw, relics)
    TABLES, COMPAT, p, types = _W["TABLES"], _W["compat"], _W["prefs"], _W["types"]
    allfx, curses = _W["allfx"], _W["curses"]
    E0 = len(types)
    pe = [dict(effects=[(e, p.names.get(e, ""), None, None)], keys={e}, linear=p.stack.get(e, 0), rows=[0],
               color="Red", deep=False) for e in allfx]
    pc = [dict(effects=[(0, "", c, p.curse_names.get(c, ""))], keys={-c}, linear=p.curse_w(c), rows=[0],
               color="Red", deep=False) for c in curses]
    ALL = types + pe + pc
    EA = len(ALL)
    fidx = {e: E0 + i for i, e in enumerate(allfx)}
    cidx = {c: E0 + len(pe) + i for i, c in enumerate(curses)}
    scA = fs.Scorer(ALL, p)
    CWt = dict(TABLES[CURSE_TABLE])
    ctot = sum(CWt.values())

    sc0 = fs.Scorer(types, p)
    base = max((fs.top_builds(v, types, p, deep, 1, sc0) or [(0.0, [])])[0][0] for v in p.vessels)
    jobs = [(vi, deep, s, k) for vi, v in enumerate(p.vessels) for s in range(len(ro.slots_of(v, deep)))]
    progress(0.01, f"Best builds without each of {len(jobs)} vessel slots")
    ctx = mp.get_context("spawn")
    with ProcessPoolExecutor(workers or min(12, os.cpu_count() or 4), ctx, _setup, (raw, relics)) as ex:
        H = dict(ex.map(_hole_job, jobs))
    cls = collections.defaultdict(dict)        # (color, deep slot) -> {partial build (type idx tuple): score}
    kth = collections.defaultdict(lambda: -1e9)
    for (vi, _, s, _), out in H.items():
        c, dr = ro.slots_of(p.vessels[vi], deep)[s]
        for color in COLORS:
            if c != "W" and ro.COLOR[c] != color:
                continue
            if len(out) >= k:
                kth[(color, dr)] = max(kth[(color, dr)], out[-1][0])
            for sc_, idx in out:
                cls[(color, dr)][tuple(sorted(idx))] = sc_

    stones = {n: s for n, s in STONES.items() if deep or not s["deep"]}
    weight = lambda fx, cs: 75 if len(cs) >= 3 else 4 if len(fx) == 3 and len(cs) == 2 else 2 if len(fx) == 3 and cs else 1
    total = sum(weight(fx, cs) for s in stones.values() for _, fx, cs in s["templates"].values())
    done_w = 0.0
    IMAX, ICMAX = {}, {}
    out_stones = []
    for item, stone in stones.items():
        sdeep = stone["deep"]
        trows, hits = [], []
        for label, (tprob, fx, cs) in stone["templates"].items():
            ev = phit = unc = maxdev = maxdev3 = 0.0
            ncand = n3 = 0
            m, nc = len(fx), len(cs)
            mg = MARGIN if nc < 3 else MARGIN3
            w = weight(fx, cs)
            for ci_, color in enumerate(COLORS):
                msg = f"{item}: {label}, {color}"
                tick = lambda within: progress(0.03 + 0.97 * (done_w + w * (ci_ + within) / 4) / total, msg)
                tick(0)
                Bd = cls.get((color, sdeep))
                if not Bd:
                    continue
                Bs = list(Bd)
                J = len(Bs)
                Bm = np.full((J, max(1, max(len(b) for b in Bs))), EA, np.int64)
                for j, b in enumerate(Bs):
                    Bm[j, :len(b)] = b
                Cj = scA(Bm) - base

                def delta(ids):
                    rows = np.concatenate([Bm.repeat(len(ids), 0), np.tile(np.array(ids)[:, None], (J, 1))], 1)
                    return scA(rows).reshape(J, len(ids)) - (Cj + base)[:, None]
                Dfx = delta([fidx[e] for e in allfx])
                live = np.abs(Dfx).max(0) > 1e-9
                uni = [allfx[i] for i in np.flatnonzero(live)]
                uix = {e: i for i, e in enumerate(uni)}
                NULL = len(uni)
                Dm = np.hstack([Dfx[:, live], np.zeros((J, 1))])
                gmap = np.array([fidx[e] for e in uni] + [EA])
                slot_ids, slot_p = [], []
                for t in fx:
                    Wt = sum(w_ for _, w_ in TABLES[t])
                    agg = collections.Counter()
                    for e, w_ in TABLES[t]:
                        agg[uix.get(rules.canon(e), NULL)] += w_ / Wt
                    ids = np.array(sorted(agg))
                    slot_ids.append(ids)
                    slot_p.append(np.array([agg[i] for i in ids]))
                Pg = slot_p[0]
                for i in range(1, m):
                    Pg = np.multiply.outer(Pg, slot_p[i])
                compat = np.array([COMPAT.get(e, -1) for e in uni] + [-1])
                for i in range(m):
                    for k2 in range(i + 1, m):
                        a, b = slot_ids[i], slot_ids[k2]
                        same = (a[:, None] == b[None, :]) & (a[:, None] != NULL)
                        ca, cb = compat[a][:, None], compat[b][None, :]
                        same |= (ca == cb) & (ca > 0) & (a[:, None] != NULL)
                        sh = [1] * m
                        sh[i], sh[k2] = len(a), len(b)
                        Pg = Pg * (~same).reshape(sh)
                Pg = Pg / Pg.sum()
                ck = (color, sdeep)
                pool_e = sorted({uix[rules.canon(e)] for t in POOL_TABLES[sdeep] for e, _ in TABLES[t] if rules.canon(e) in uix})
                if ck not in IMAX:   # pairwise interactions among a relic's effects, max over the partial builds
                    M_ = np.zeros((NULL + 1, NULL + 1))
                    if len(pool_e) > 1:
                        pa, pb = np.array([(a, b) for ai, a in enumerate(pool_e) for b in pool_e[ai + 1:]]).T
                        I = np.full(len(pa), -1e9)
                        for j in range(J):
                            rows = np.concatenate([np.repeat(Bm[j:j + 1], len(pa), 0), gmap[pa][:, None], gmap[pb][:, None]], 1)
                            v = np.concatenate([scA(rows[q:q + 100000]) for q in range(0, len(rows), 100000)])
                            I = np.maximum(I, v - base - Cj[j] - Dm[j, pa] - Dm[j, pb])
                        M_[pa, pb] = I
                        M_[pb, pa] = I
                    IMAX[ck] = M_
                Imax = IMAX[ck]
                ICm = np.zeros((NULL + 1, 1))
                ccpair = 0.0
                if nc:
                    Dcu = delta([cidx[c] for c in curses])
                    nC = len(curses)
                    if ck not in ICMAX:   # effect x curse and curse x curse interactions, max over the partial builds
                        us = np.array(pool_e, np.int64)
                        IC = np.full((len(us), nC), -1e9)
                        ca_, cb_ = np.triu_indices(nC, 1)
                        CC = np.full(len(ca_), -1e9)
                        cg = np.array([cidx[c] for c in curses])
                        for j in range(J):
                            if len(us):
                                rows = np.concatenate([np.repeat(Bm[j:j + 1], len(us) * nC, 0),
                                                       np.repeat(gmap[us], nC)[:, None], np.tile(cg, len(us))[:, None]], 1)
                                v = scA(rows).reshape(len(us), nC)
                                IC = np.maximum(IC, v - base - Cj[j] - Dm[j, us][:, None] - Dcu[j][None, :])
                            rows = np.concatenate([np.repeat(Bm[j:j + 1], len(ca_), 0), cg[ca_][:, None], cg[cb_][:, None]], 1)
                            CC = np.maximum(CC, scA(rows) - base - Cj[j] - Dcu[j, ca_] - Dcu[j, cb_])
                        full = np.zeros((NULL + 1, nC))
                        full[us] = IC
                        CCf = np.zeros((nC, nC))
                        CCf[ca_, cb_] = CC
                        CCf[cb_, ca_] = CC
                        ICMAX[ck] = (full, CCf)
                    ICf, CCf = ICMAX[ck]
                    groups = collections.defaultdict(list)   # curse classes: identical deltas and interactions
                    for ci, c in enumerate(curses):
                        groups[(tuple(np.round(Dcu[:, ci], 6)), tuple(np.round(ICf[:, ci], 6)), tuple(np.round(CCf[ci], 6)))].append(ci)
                    ccls = [(Dcu[:, g[0]], sum(CWt[curses[ci]] for ci in g) / ctot, max(g, key=lambda ci: CWt[curses[ci]]))
                            for g in groups.values()]
                    reps = [r for _, _, r in ccls]
                    ICm = ICf[:, reps]
                    CCm = CCf[np.ix_(reps, reps)]
                    combos = []
                    for combo in itertools.product(range(len(ccls)), repeat=nc):
                        cc_ = sum(CCm[a, b] for a, b in itertools.combinations(combo, 2))
                        combos.append((sum(ccls[q][0] for q in combo), np.prod([ccls[q][1] for q in combo]),
                                       [cidx[curses[ccls[q][2]]] for q in combo], list(combo), cc_))
                    cup = np.full(J, Dcu.max() * nc)
                    ccpair = max(0.0, CCm.max()) * (nc * (nc - 1) / 2)
                else:
                    combos = [(np.zeros(J), 1.0, [], [], 0.0)]
                    cup = np.zeros(J)
                # 1. additive screen (optimistic curses per j)
                X = np.full(Pg.shape, -1e9)
                for j in range(J):
                    acc = Cj[j] + cup[j]
                    for i in range(m):
                        acc = acc + Dm[j, slot_ids[i]].reshape(_bshape(m, i, len(slot_ids[i])))
                    X = np.maximum(X, acc)
                for i in range(m):
                    for k2 in range(i + 1, m):
                        sh = [1] * m
                        sh[i], sh[k2] = len(slot_ids[i]), len(slot_ids[k2])
                        X = X + Imax[np.ix_(slot_ids[i], slot_ids[k2])].reshape(sh)
                if nc:
                    icb = np.maximum(ICm.max(1), 0) * nc
                    for i in range(m):
                        X = X + icb[slot_ids[i]].reshape(_bshape(m, i, len(slot_ids[i])))
                    X = X + ccpair
                cand = np.argwhere((X > -mg) & (Pg > 0))
                ncand += len(cand)
                CH = max(1, 300000 // J)
                for st in range(0, len(cand), CH):
                    tick(0.1 + 0.9 * st / len(cand))   # the exact scoring is most of a relic type's time
                    cc = cand[st:st + CH]
                    eff = np.stack([slot_ids[i][cc[:, i]] for i in range(m)], 1)
                    gid = gmap[eff]
                    rows = np.concatenate([np.repeat(Bm, len(cc), 0), np.tile(gid, (J, 1))], 1)
                    V = scA(rows).reshape(J, len(cc)) - base      # 2. effects exact per j, no curses
                    scr = X[tuple(cc.T)] - ((cup.max() + ccpair + sum(np.maximum(ICm.max(1), 0)[eff[:, i]] * nc for i in range(m))) if nc else 0)
                    maxdev = max(maxdev, float((V.max(0) - scr).max()))
                    Vmax = V.max(0)
                    for qn, (cvec, cpr, crep, cq, ccv) in enumerate(combos):
                        if qn % 16 == 0:
                            tick(0.1 + 0.9 * (st + len(cc) * qn / len(combos)) / len(cand))
                        ic = np.full(len(cc), ccv)
                        for q_ in cq:
                            for i in range(m):
                                ic = ic + ICm[eff[:, i], q_]
                        sub = np.flatnonzero(Vmax + cvec.max() + ic > -mg)
                        if not len(sub):
                            continue
                        Ub = V[:, sub] + cvec[:, None] + ic[sub][None, :]   # upper bound per (j, tuple)
                        val = Ub.max(0)
                        jj, qq = np.nonzero(Ub > -mg)
                        if not len(jj):
                            continue
                        g3 = gid[sub[qq]]   # 3. fully exact for the (build, tuple) pairs that can still beat the base
                        if crep:
                            g3 = np.concatenate([g3, np.tile(np.array(crep, np.int64), (len(qq), 1))], 1)
                        rows3 = np.concatenate([Bm[jj], g3], 1)
                        v3 = np.concatenate([scA(rows3[z:z + 200000]) for z in range(0, len(rows3), 200000)]) - base
                        V3 = np.full(len(sub), -1e9)
                        np.maximum.at(V3, qq, v3)
                        n3 += len(qq)
                        near = np.unique(qq)
                        maxdev3 = max(maxdev3, float((V3[near] - val[near]).max()))
                        for q, x in zip(sub[near], V3[near]):
                            row = tuple(cc[q])
                            pr = Pg[row] * cpr / 4
                            if x > 1e-9:
                                ev += pr * x
                                phit += pr
                                names = sorted(p.names.get(uni[slot_ids[i][row[i]]], "?") for i in range(m)
                                               if slot_ids[i][row[i]] != NULL)
                                hits.append((round(float(x), 2), float(pr * tprob), color, label, tuple(names)))
                if kth[(color, sdeep)] > -1e8:   # uncertified: a partial build below some hole's K-th could still win
                    U = np.append(np.maximum(Dm[:, :-1].max(0), 0), 0)
                    Us = 0
                    for i in range(m):
                        Us = Us + U[slot_ids[i]].reshape(_bshape(m, i, len(slot_ids[i])))
                    unc += float((Pg * ((kth[(color, sdeep)] - base + Us + max(cup.max(), 0)) > 1e-9)).sum() / 4)
            done_w += w
            trows.append(dict(template=label, prob=tprob, ev=ev, p=phit, unc=unc, dev=round(maxdev, 2),
                              dev_curse=round(maxdev3, 2), margin=mg, candidates=int(ncand), exact=int(n3)))
        ev = sum(t["prob"] * t["ev"] for t in trows)
        ph = sum(t["prob"] * t["p"] for t in trows)
        buys = 1e6 / stone["price"]
        agg = collections.defaultdict(float)   # same effects (curses differ) and gain: one line
        for x, pr, color, label, names in hits:
            agg[(x, color, label, names)] += pr
        top = sorted(agg.items(), key=lambda kv: -kv[0][0] * kv[1])[:10]
        out_stones.append(dict(
            stone=item, price=stone["price"], deep=sdeep, ev=ev, p=ph, unc=sum(t["prob"] * t["unc"] for t in trows),
            per_million=ev * buys, buys_per_million=buys, p_any_million=1 - (1 - ph) ** buys,
            avg_gain_hit=ev / ph if ph else 0.0, buys_per_hit=1 / ph if ph else None, templates=trows,
            top=[dict(gain=x, p=pr, color=color, template=label, effects=list(names))
                 for (x, color, label, names), pr in top]))
    progress(1.0, "Done")
    return dict(base=round(base, 2), deep=deep, k=k, seconds=round(time.time() - t0), stones=out_stones,
                margin=MARGIN, margin3=MARGIN3)


def run_process(raw, relics, deep, k, q):
    """Entry point for a separate process (the web UI): progress and the result go to queue q. Below-normal CPU
    priority (its workers inherit it), so the page's own solves come first."""
    try:
        import favorites
        favorites.low_priority()
        last = [0.0]

        def progress(f, msg):   # at most 4 updates a second
            if time.time() - last[0] >= 0.25:
                last[0] = time.time()
                q.put(("progress", f, msg))
        r = analyze(raw, relics, deep, k, progress)
        q.put(("done", r))
    except Exception as ex:
        q.put(("error", f"{type(ex).__name__}: {ex}"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("export", nargs="?", help="NR0000.sl2 or .xlsx export (default: your save)")
    ap.add_argument("--slot")
    ap.add_argument("--profile", default="Raider")
    ap.add_argument("--normal", action="store_true", help="Normal expedition (default: Deep of Night)")
    ap.add_argument("--k", type=int, default=5, help="partial builds per vessel slot (5: 2-6 min, 40: 15-40 min)")
    ap.add_argument("--guaranteed", action="store_true", help="also count guaranteed relics you don't own yet")
    a = ap.parse_args()
    import tomllib
    raw = tomllib.loads(ro.prefs_path(a.profile).read_text(encoding="utf-8"))
    relics = ro.load_relics(a.export, a.slot)
    if a.guaranteed:
        relics = ro.with_guaranteed(relics)
    r = analyze(raw, relics, not a.normal, a.k, lambda f, msg: print(f"{f:4.0%} {msg}", flush=True))
    print(f"\nbase {r['base']}  ({r['seconds']} s)")
    for s in r["stones"]:
        print(f"{s['stone']} ({s['price']}): {s['per_million']:.4g} points per 1M murk, "
              f"{s['p_any_million']:.2%} chance of any improvement per 1M; per buy 1 in "
              f"{s['buys_per_hit'] and round(s['buys_per_hit']):,}, avg gain when it hits {s['avg_gain_hit']:.2f}")
        for t in s["templates"]:
            print(f"   {t['template']:30s} {t['prob']:4.0%}  E {t['ev']:.6f}  P {t['p']:.5%}  dev {t['dev']:+.2f}/{t['dev_curse']:+.2f}")


if __name__ == "__main__":
    main()
