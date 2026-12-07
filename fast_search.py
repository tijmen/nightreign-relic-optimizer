"""Fast per-vessel search for the best relic builds: a heuristic stand-in for relic_opt.solutions (the exact MILP).

Every build it reports is scored exactly (relic_opt.score); only *which* builds get looked at is heuristic:
  1. beam search: builds grown one relic at a time, keeping the BEAM best at each size (no relic in more than SHARE
     of them, so builds that get a great relic's effects from other relics aren't crowded out);
  2. closure: every one-relic change of the best builds found, then two-relic changes, repeated until the best builds
     stop changing.
The score is mostly additive (synergy is a correction on top), so the next-best builds sit next to the best ones; the
closure finds them, ties included. Candidates are rated in bulk by Scorer, a vectorized relic_opt.score.
"""
import itertools

import numpy as np

import relic_opt as ro

TIE = 1e-6        # scores this close are a tie (as favorites.TIE)
BEAM = 96         # beam width
SHARE = 0.5       # at most this share of the beam may hold any one relic (else one great relic crowds out builds
                  # that get its effects from others)
MARGIN = 4        # single-slot closure covers this many builds beyond the top k + ties
PAIR_TOP = 2      # two-slot closure covers this many builds beyond the top k + ties
PAIR_CANDS = 12   # two-relic changes: with both relics out, the PAIR_CANDS best to put in (by adding one) pair up
KEEP = 400        # candidate builds kept between rounds


class Scorer:
    """relic_opt.score for many builds at once. A build is a row of type indexes, one per slot; len(types) = empty."""

    def __init__(self, types, prefs):
        self.types, self.E = types, len(types)
        groups = [(ids, w, mode) for ids, w, mode in prefs.groups.values() if w]
        once = {e for t in types for e in t["keys"] if e > 0 and prefs.once.get(e, 0)}
        keys = sorted(once.union(*(ids for ids, _, _ in groups), *prefs.exclusive))
        col = {k: j for j, k in enumerate(keys)}
        self.P = np.zeros((self.E + 1, len(keys)), bool)            # type has key (effect / -curse)
        for i, t in enumerate(types):
            for k in t["keys"]:
                if k in col:
                    self.P[i, col[k]] = True
        self.lin = np.array([t["linear"] for t in types] + [0.0])
        self.once_w = np.array([prefs.once.get(k, 0) if k > 0 else 0.0 for k in keys], float)
        self.Gm = np.zeros((len(keys), len(groups)))
        for g, (ids, _, _) in enumerate(groups):
            for k in ids:
                self.Gm[col[k], g] = 1
        self.gw = np.array([w for _, w, _ in groups], float)
        self.gsize = np.array([len(ids) for ids, _, _ in groups], float)
        self.gall = np.array([mode != "any" for _, _, mode in groups], bool)
        self.excl = []   # per exclusive set: member columns (by ID), max(once, 0), positive group weights per member
        for ids in prefs.exclusive:
            ms = sorted(e for e in ids if e in col)
            if len(ms) > 1:
                cols = [col[e] for e in ms]
                gpos = self.Gm[cols].T * np.where(self.gw > 0, self.gw, 0)[:, None]
                self.excl.append((cols, np.array([max(prefs.once.get(e, 0), 0) for e in ms], float), gpos))
        mult = prefs.mult
        mk = sorted(mult.members)
        mi = {k: j for j, k in enumerate(mk)}
        self.O = np.zeros((self.E + 1, len(mk)))   # copies of each counted multiplier per type
        self.once_m = []                           # once multipliers: (member index, key column), counted if present
        for k in mk:
            if k > 0 and k not in prefs.stack:
                if k in col:
                    self.once_m.append((mi[k], col[k]))
                continue
            for i, t in enumerate(types):
                self.O[i, mi[k]] = sum(1 for e, _, c, _ in t["effects"] if (e == k if k > 0 else c == -k))
        # multiplicative synergy per group: K (prod (1 + x)^n - 1 - sum n x) with 2+ copies, as matrices member x group
        G = len(mult.groups)
        self.mK = np.array([mult.k * share for share, _ in mult.groups])
        self.mIn, self.mLn, self.mX = (np.zeros((len(mk), G)) for _ in range(3))
        for g, (_, ms) in enumerate(mult.groups):
            for k in ms:
                x = mult.members[k][0]
                self.mIn[mi[k], g], self.mLn[mi[k], g], self.mX[mi[k], g] = 1, np.log1p(x), x

    def __call__(self, idx):
        n = len(idx)
        if not n:
            return np.zeros(0)
        Pb = self.P[idx].any(1)
        live = Pb.astype(float)
        cnt = live @ self.Gm
        sat = np.where(self.gall, cnt == self.gsize, cnt > 0)
        active = sat.astype(float)
        for cols, mo, gpos in self.excl:   # exclusive effects: only the most valuable one present counts
            r = np.flatnonzero(Pb[:, cols].sum(1) >= 2)   # (rare: rows with 2+ of them)
            if not len(r):
                continue
            val = mo + active[r] @ gpos   # (active is still sat here)
            ok = Pb[r][:, cols] & (val > 0)
            lost = ok.copy()
            lost[np.arange(len(r)), np.where(ok, val, -np.inf).argmax(1)] = False
            if lost.any():
                rr, cc = np.nonzero(lost)
                live[r[rr], np.asarray(cols)[cc]] = 0
        if (dead := np.flatnonzero((live != Pb).any(1))).size:   # groups with a losing member don't score
            active[dead] *= ((Pb[dead] & (live[dead] == 0)) @ self.Gm) == 0
        s = self.lin[idx].sum(1) + live @ self.once_w + active @ self.gw
        if len(self.mK):
            C = self.O[idx].sum(1)
            for m, c in self.once_m:
                C[:, m] = live[:, c]
            ok = C @ self.mIn >= 2
            s += (np.where(ok, np.exp(C @ self.mLn) - 1 - C @ self.mX, 0.0) * self.mK).sum(1)
        return s


class _Vessel:
    """Candidate builds for one vessel and the best found so far. A build is a row of S relic types (E = none) in no
    particular slot: it fits if its relics can be placed (per deep-ness, each color's relics beyond its own slots go in
    white slots), so swapping one relic for another is one move, even if others have to move to other slots for it."""

    def __init__(self, vessel, types, prefs, deep, scorer):
        self.sc, self.E = scorer, scorer.E
        self.slots = ro.slots_of(vessel, deep)
        S = self.S = len(self.slots)
        colors = sorted(set(ro.COLOR.values()))
        self.cap = np.zeros(8)    # slots per (deep, color) class
        self.white = np.zeros(2)  # white slots per deep-ness
        for c, d in self.slots:
            if c == "W":
                self.white[int(d)] += 1
            else:
                self.cap[4 * d + colors.index(ro.COLOR[c])] += 1
        self.onehot = np.zeros((self.E + 1, 8))
        for i, t in enumerate(types):
            self.onehot[i, 4 * t["deep"] + colors.index(t["color"])] = 1
        has = self.cap + np.repeat(self.white, 4) > 0
        self.cand = np.array([i for i in range(self.E) if has[self.onehot[i].argmax()]], np.int64)
        self.copies = np.array([len(t["rows"]) for t in types] + [S])
        self.base = self.E + 1
        self.exact_key = self.base ** S < 2 ** 63
        self.keys = np.zeros(0, np.int64)
        self.scores = np.zeros(0)
        self.builds = np.zeros((0, S), np.int64)

    def key(self, idx):
        """One int64 per build, the same for the same relics in any order: exact while (E + 1)^S fits in 63 bits
        (up to ~1600 relic types), else a hash (wrapping arithmetic)."""
        k = np.zeros(len(idx), np.int64)
        with np.errstate(over="ignore"):
            for c in np.sort(idx, 1).T:
                k = k * self.base + c if self.exact_key else (k * 1000003) ^ (c + 1)
        return k

    def feasible(self, idx):
        same = (idx[:, :, None] == idx[:, None, :]).sum(2)   # copies of each type in the build
        ok = ((same <= self.copies[idx]) | (idx == self.E)).all(1)
        over = np.maximum(self.onehot[idx].sum(1) - self.cap, 0)   # relics beyond their color's slots
        return ok & (over[:, :4].sum(1) <= self.white[0]) & (over[:, 4:].sum(1) <= self.white[1])

    def add(self, idx):
        """Score candidate builds, merge them into the kept best; returns their scores (-inf if they don't fit)."""
        ok = self.feasible(idx)
        s = np.full(len(idx), -np.inf)
        s[ok] = self.sc(idx[ok])
        idx, sk = idx[ok], s[ok]
        if len(idx):
            keys = np.concatenate([self.keys, self.key(idx)])
            scores = np.concatenate([self.scores, sk])
            builds = np.concatenate([self.builds, idx])
            _, first = np.unique(keys, return_index=True)   # each multiset of relics once
            order = first[np.argsort(-scores[first], kind="stable")][:KEEP]
            self.keys, self.scores, self.builds = keys[order], scores[order], builds[order]
        return s

    def single(self, b):
        """Every build with one relic of b swapped for another, added or removed."""
        pos = [j for j in range(self.S) if b[j] != self.E]
        pos += [j for j in range(self.S) if b[j] == self.E][:1]   # empty positions are all alike
        P = np.concatenate([np.full(len(self.cand) + (b[j] != self.E), j) for j in pos])
        V = np.concatenate([np.append(self.cand, self.E) if b[j] != self.E else self.cand for j in pos])
        nb = np.repeat(b[None], len(P), 0)
        nb[np.arange(len(P)), P] = V
        return nb

    def pairs(self, b):
        """Builds with two relics of b changed: for each two positions, take both relics out, rate every relic put back
        alone, and pair up the PAIR_CANDS best (taking two out first finds pairs that only help together, e.g. two
        relics whose once-effects the old pair already had)."""
        E = self.E
        full = [j for j in range(self.S) if b[j] != E]
        free = [j for j in range(self.S) if b[j] == E][:2]
        out = []
        for a, c in itertools.combinations(full + free, 2):
            b0 = b.copy()
            b0[a] = b0[c] = E
            opts = np.append(self.cand, E)
            nb = np.repeat(b0[None], len(opts), 0)
            nb[:, a] = opts
            s = np.full(len(nb), -np.inf)
            ok = self.feasible(nb)
            s[ok] = self.sc(nb[ok])
            top = opts[np.argsort(-s, kind="stable")[:PAIR_CANDS]]
            x, y = np.triu_indices(len(top))
            nb = np.repeat(b0[None], len(x), 0)
            nb[:, a], nb[:, c] = top[x], top[y]
            out.append(nb)
        return np.concatenate(out) if out else np.zeros((0, self.S), np.int64)

    def head(self, k):
        """How many of the kept builds are in the top k (by distinct relic set) or tied with the k-th."""
        sets, last = [], None
        for n, b in enumerate(self.builds):
            st = frozenset(int(i) for i in b if i != self.E)
            if st in sets:
                continue
            sets.append(st)
            if len(sets) == k:
                last = self.scores[n]
            elif last is not None and self.scores[n] < last - TIE:
                return n
        return len(self.builds)


def _diverse(ranked, E):
    """The first BEAM of `ranked` builds, skipping any that would put one relic in more than SHARE of them."""
    cap, held, out = max(1, int(BEAM * SHARE)), {}, []
    for n, b in enumerate(ranked):
        rs = set(b.tolist()) - {E}
        if all(held.get(r, 0) < cap for r in rs):
            out.append(n)
            for r in rs:
                held[r] = held.get(r, 0) + 1
            if len(out) == BEAM:
                break
    return ranked[out]


def top_builds(vessel, types, prefs, deep=True, k=3, scorer=None):
    """[(score, [(slot, type)])] best first: one vessel's top k builds (distinct relic-type sets, as
    relic_opt.solutions) plus every build tied with the k-th. Scores are exact (relic_opt.score)."""
    sc = scorer or Scorer(types, prefs)
    v = _Vessel(vessel, types, prefs, deep, sc)
    E, S = v.E, v.S
    empty = np.full(S, E)
    beam = empty[None]
    v.add(beam)   # no relics at all is a build too (all there is if nothing fits)
    for _ in range(S):   # grow every kept build by one relic, keep the BEAM best
        nb = np.repeat(beam, len(v.cand), 0)
        nb[:, S - 1] = np.tile(v.cand, len(beam))   # (the last position is empty: builds are kept sorted, E last)
        nb = np.sort(nb, 1)
        nb = nb[np.unique(v.key(nb), return_index=True)[1]]   # the same build from two parents: once
        sc_ = v.add(nb)
        ok = np.flatnonzero(np.isfinite(sc_))
        beam = _diverse(nb[ok[np.argsort(-sc_[ok], kind="stable")]], E)
        if not len(beam):
            break
    done1, done2 = set(), set()
    while True:
        n = v.head(k)
        todo = [(b, int(kk)) for b, kk in zip(v.builds[:n + MARGIN], v.keys[:n + MARGIN]) if kk not in done1]
        if todo:
            for b, kk in todo:
                done1.add(kk)
                v.add(v.single(b))
            continue
        todo = [(b, int(kk)) for b, kk in zip(v.builds[:n + PAIR_TOP], v.keys[:n + PAIR_TOP]) if kk not in done2]
        if not todo:
            break
        for b, kk in todo:
            done2.add(kk)
            v.add(v.pairs(b))
    # exact scores, one build per relic-type set (the best), top k + ties
    best = {}
    for b in v.builds[:v.head(k) + MARGIN]:
        used = [types[i] for i in b if i != E]
        st = frozenset(id(t) for t in used)
        sc_ = ro.score(used, prefs)[0]
        if st not in best or sc_ > best[st][0]:
            best[st] = (sc_, used)
    ranked = sorted(best.values(), key=lambda r: -r[0])
    out = []
    for sc_, used in ranked:
        if len(out) >= k and sc_ < out[k - 1][0] - TIE:
            break
        out.append((sc_, ro.arrange(used, v.slots)))
    return out
