"""Which relics to keep: favorite these in game, then sell everything else that isn't favorited.

Reads your save (read-only), including each relic's in-game favorite flag. A relic is worth keeping if it's in
(Deep of Night or Normal):
  * any profile's top --top (3) loadouts overall with the relics you own now, or
  * any profile's best loadout on some vessel (a main's top --main-per-vessel (3)) if you also had every guaranteed
    relic you don't own yet (a fixed-effect relic from a remembrance, a Nightlord, an event or the shop;
    relic_opt.guaranteed_relics), or
  * on its own it scores >= --keep-score (12) for a main.
Ties count: every loadout that scores the same as the last one kept (the 3rd overall, a vessel's best, ...) is kept
too, so which of several equally good loadouts the solver happens to return never decides what you sell.
A profile is a nightfarer (prefs/<name>.toml) or a special build of one (a prefs file with `variant = "..."`).
Only relics you can sell are listed: guaranteed relics take build slots but never need a favorite.
Identical copies count: if a loadout needs 2 copies of a relic and you've favorited 1, one more is listed.
Only relics you haven't favorited yet are listed; with --unfavorite, also favorited relics that no rule keeps (or more
identical copies than needed), so you can sell those too. Uses the weights in prefs/*.toml as they are on disk.
The web UI (relic_ui.py, "Keep & sell" tab) shows the same lists; this writes them to favorites.md.

Usage: uv run favorites.py [save.sl2] [--slot NAME] [--main Raider [--main "Wylder (Halo Scythe)" ...]] [--keep-score 12]
       [--top 3] [--main-per-vessel 3] [--unfavorite] [--exact]
"""
import argparse, os, struct, tomllib
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import fast_search
import relic_opt as ro
import sl2_reader as s

HERE = Path(__file__).parent
MODE_NAME = {"don": "DoN", "normal": "Normal"}
TIE = 1e-6   # scores this close are a tie: every build tied with the last one kept is kept too


def favorites(path, slot=None):
    """Rows (1 = oldest, as in sl2_reader.load) of favorited relics, and the relic count. The favorite flag is byte 12
    of a relic's 14-byte inventory entry."""
    found = []
    for data in s.user_data(path):
        p = s.parse_slot(data)
        if p:
            found.append((p, data))
    if slot is None:
        (_, _), data = max(found, key=lambda f: len(f[0][1]))
    else:
        data = next(d for k, ((name, _), d) in enumerate(found) if str(slot) in (name, str(k)))
    cur, relic_gas = 0x14, set()
    for _ in range(s.STATES):
        ga, _ = struct.unpack_from("<II", data, cur)
        if ga and ga & 0xF0000000 == s.RELIC:
            relic_gas.add(ga)
        cur += s.STATE_SIZE.get(ga & 0xF0000000, 8) if ga else 8
    cur += 0x94 + 0x5B8 + 4
    entries = []
    for _ in range(s.ENTRIES):
        ga, _, acq = struct.unpack_from("<III", data, cur)
        if ga in relic_gas:
            entries.append((acq, data[cur + 12]))
        cur += s.ENTRY_SIZE
    entries.sort()
    return {row for row, (_, fav) in enumerate(entries, 1) if fav}, len(entries)


def load_prefs(profile, rel, raw=None):
    """A profile's Prefs: from `raw` (parsed prefs, e.g. the web UI's unsaved edits) if given, else its file."""
    return ro.Prefs(None, rel, raw or tomllib.loads(ro.prefs_path(profile).read_text(encoding="utf-8")))


def solve(job):
    """[(reason, Counter(head row of each owned relic type used))] for one profile and mode:
      * its top `top` loadouts overall from the relics you own now, and
      * its best loadout on every vessel (a main's top `per_vessel`) if you also had every guaranteed relic you don't
        own yet (those take slots but never count as kept, so a relic one of them would displace isn't kept for it).
    Each vessel's solutions are computed once and shared. exact: the MILP (relic_opt.solutions) instead of the fast
    search (fast_search.top_builds): ~20x less CPU and not guaranteed, but checked against the MILP build for build
    (top 3 + ties on every vessel, profile, mode and pool) it found all of them on a full save, and all but 1 in ~17,000
    on random subsets of it (a #2 tied with #3, of mostly other relics than #1)."""
    profile, mode, top, per_vessel, main, path, slot, raw, exact = job
    rel = ro.load_relics(path, slot)
    pool = ro.with_guaranteed(rel)
    p = load_prefs(profile, pool, raw)
    deep, out, m = mode == "don", [], MODE_NAME[mode]
    used = lambda build: Counter(t["rows"][0] for _, t in build if t["rows"][0] > 0)

    def note(build):
        assumed = [t["name"] for _, t in build if t["rows"][0] < 0]
        return f" (with guaranteed {', '.join(assumed)})" if assumed else ""

    class Streams:   # solved builds per vessel, each computed once and shared
        def __init__(self, relics, k):
            types = ro.relic_types(relics, p)
            if exact:   # lazily, as far as asked
                self.it = {v["name"]: ro.solutions(v, types, p, deep) for v in p.vessels}
                self.got = {n: [] for n in self.it}
            else:       # the top k + ties: all that's asked of a vessel (a build in the top k overall is in its top k)
                sc = fast_search.Scorer(types, p)
                self.got = {v["name"]: fast_search.top_builds(v, types, p, deep, k, sc) for v in p.vessels}
                self.it = {n: iter(()) for n in self.got}

        def nth(self, n, i):   # i-th best (score, build) on vessel n, or None
            while len(self.got[n]) <= i:
                x = next(self.it[n], None)
                if x is None:
                    return None
                self.got[n].append(x)
            return self.got[n][i]

    own = Streams(rel, top)
    plus = Streams(pool, per_vessel if main else 1)
    for n in plus.it:
        k, i = per_vessel if main else 1, 0
        while (x := plus.nth(n, i)) is not None:
            if i >= k and x[0] < plus.nth(n, k - 1)[0] - TIE:
                break
            rank = "best" if i == 0 else f"#{i + 1}"
            tie = f" (tied with {'best' if k == 1 else f'#{k}'})" if i >= k else ""
            out.append((f"{profile} {m} {rank} on {n}{tie}{note(x[1])}", used(x[1])))
            i += 1
    # top N overall from owned relics; the same relics on several vessels count once (as in relic_opt.best_builds)
    nxt, seen, cut = {n: 0 for n in own.it}, set(), None
    while True:
        cands = [(x[0], n) for n in own.it if (x := own.nth(n, nxt[n]))]
        if not cands:
            break
        sc, n = max(cands)
        if cut is not None and sc < cut - TIE:
            break
        u = used(own.got[n][nxt[n]][1])
        nxt[n] += 1
        key = frozenset(u.items())
        if key not in seen:
            seen.add(key)
            tie = f" (tied with #{top})" if len(seen) > top else ""
            out.append((f"{profile} {m} #{len(seen)} overall{tie}", u))
            if len(seen) == top:
                cut = sc
    return out


def standalone_scores(rel, chars, raws=None):
    """row -> {character: score of that relic alone}. `raws`: {profile: parsed prefs} to use instead of its file."""
    sc = defaultdict(dict)
    for c in chars:
        p = load_prefs(c, rel, (raws or {}).get(c))
        for t in ro.relic_types(rel, p):
            v = ro.score([t], p)[0]   # synergies count only if the relic holds both halves
            for row in t["rows"]:
                sc[row][c] = v
    return sc


def low_priority():
    """Pool initializer for background runs: below-normal CPU priority, so solves you're waiting on come first."""
    try:
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            k.SetPriorityClass(k.GetCurrentProcess(), 0x4000)   # BELOW_NORMAL_PRIORITY_CLASS
        else:
            os.nice(10)
    except Exception:
        pass


def recommend(path=None, slot=None, mains=("Raider",), keep_score=12.0, top=3, main_per_vessel=3, workers=None, raws=None,
              background=False, exact=False):
    """The relics to favorite, and the favorited ones you could unfavorite and sell. `path`: a save (default: yours) or
    an .xlsx export (no favorite flags: none counted). Returns dict(keep=[relic dict + reasons], unfavorite=[same],
    total, favorited, unsellable, sell, mains, keep_score, top, source, has_favorites). `sell` counts sellable relics
    that are neither favorited nor listed; unfavoriting the `unfavorite` list adds those to it. `raws`: {profile: parsed
    prefs} used instead of those profiles' files (the web UI's unsaved edits). background: run at low CPU priority.
    exact: solve with the MILP instead of the fast search (see solve)."""
    src = Path(path) if path else s.default_save()
    rel = ro.load_relics(str(src), slot)
    if src.suffix.lower() in (".sl2", ".co2"):
        fav, n = favorites(src, slot)
        assert n == len(rel), (n, len(rel))
    else:
        fav = set()
    chars = list(ro.profiles())
    mains = [c for c in mains if c in chars]
    raws = raws or {}
    jobs = [(c, m, top, main_per_vessel, c in mains, str(src), slot, raws.get(c), exact) for c in chars for m in ro.MODES]
    with ProcessPoolExecutor(min(workers or os.cpu_count() or 8, len(jobs)), initializer=low_priority if background else None) as ex:
        results = [x for out in ex.map(solve, jobs) for x in out]

    need, reasons = defaultdict(int), defaultdict(list)   # head row -> copies needed / why
    for why, used in results:
        for r, x in used.items():
            need[r] = max(need[r], x)
            reasons[r].append(why)
    sellable = [r for r in rel if r.get("salable", True)]   # guaranteed relics can't be sold: nothing to decide
    sc = standalone_scores(sellable, mains, raws)
    key = lambda r: (r["color"], r["deep"], tuple(sorted((x, c or 0) for x, _, c, _ in r["effects"])))
    groups = defaultdict(list)
    for r in sellable:
        groups[key(r)].append(r["row"])
    keep, unfav = {}, {}
    for rows in groups.values():
        head, why = rows[0], list(reasons[rows[0]])
        n_need = need[head]
        best = max(((v, c) for c, v in sc[head].items() if v >= keep_score), default=None)
        if best:
            why.insert(0, f"Scores {best[0]:.1f} for {best[1]}")
            n_need = max(n_need, 1)
        faved = [x for x in rows if x in fav]
        for x in [x for x in rows if x not in fav][:max(0, n_need - len(faved))]:
            keep[x] = why
        for x in faved[n_need:]:   # surplus favorites (rows are oldest first: keep the oldest copies favorited)
            unfav[x] = ["Not in any kept build"] if not n_need else \
                [f"{len(faved)} identical copies favorited; {n_need} needed"] + why
    byrow = {r["row"]: r for r in rel}
    listed = lambda d: [dict(row=row, name=byrow[row]["name"], color=byrow[row]["color"], deep=byrow[row]["deep"],
                             effects=[dict(name=nm, curse=cn) for _, nm, _, cn in byrow[row]["effects"]], reasons=d[row])
                        for row in sorted(d)]
    sell = sum(r["row"] not in fav and r["row"] not in keep for r in sellable)
    return dict(keep=listed(keep), unfavorite=listed(unfav), total=len(rel), favorited=len(fav),
                unsellable=len(rel) - len(sellable), sell=sell, mains=mains, keep_score=keep_score, top=top,
                source=src.name, has_favorites=src.suffix.lower() in (".sl2", ".co2"))


def table(rows):
    out = ["| Row | Relic | Color | Effects | Reason |", "|---|---|---|---|---|"]
    for k in rows:
        e = "; ".join(x["name"] + (f" (curse: {x['curse']})" if x["curse"] else "") for x in k["effects"])
        why = k["reasons"][0] + (f" (+{len(k['reasons']) - 1} more)" if len(k["reasons"]) > 1 else "")
        out.append(f"| {k['row']} | {k['name']} | {k['color']}{' deep' if k['deep'] else ''} | {e} | {why} |")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("save", nargs="?", help="NR0000.sl2 (default: your save in %%APPDATA%%\\Nightreign)")
    ap.add_argument("--slot", help="save slot: player name or index (default: the one with the most relics)")
    ap.add_argument("--main", action="append", choices=list(ro.profiles()),
                    help="your main profile(s), e.g. Raider or 'Raider (Mage)' (default: Raider)")
    ap.add_argument("--keep-score", type=float, default=12.0, help="a main's standalone score that keeps a relic")
    ap.add_argument("--top", type=int, default=3, help="keep relics in every profile's top N loadouts overall")
    ap.add_argument("--main-per-vessel", type=int, default=3, help="keep relics in a main's top N loadouts per vessel")
    ap.add_argument("--unfavorite", action="store_true", help="also list favorited relics you no longer need")
    ap.add_argument("--exact", action="store_true", help="solve with the exact MILP (slow) instead of the fast search")
    ap.add_argument("--out", default=str(HERE / "favorites.md"))
    a = ap.parse_args()

    r = recommend(a.save, a.slot, a.main or ["Raider"], a.keep_score, a.top, a.main_per_vessel, exact=a.exact)
    sell = r["sell"] + (len(r["unfavorite"]) if a.unfavorite else 0)
    unf = f"{len(r['unfavorite'])} to unfavorite, " if a.unfavorite else ""
    summary = (f"{len(r['keep'])} to favorite, {unf}{sell} to sell ({r['favorited']} already favorited, "
               f"{r['unsellable']} can't be sold, {r['total']} total)")
    lines = ["# Relics to favorite, in order found (oldest first)\n",
             f"{summary}. Mains: {', '.join(r['mains'])}; keep score {a.keep_score:g}; every profile's top {a.top} "
             f"overall with owned relics; best per vessel (mains' top {a.main_per_vessel}) with every guaranteed "
             f"relic.\n", *table(r["keep"])]
    if a.unfavorite:
        lines += ["\n# Relics to unfavorite (then sell)\n", *table(r["unfavorite"])]
    Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{r['total']} relics: {summary}")
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
