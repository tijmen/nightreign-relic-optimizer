"""Relic Optimizer web UI. Four tabs:
  * Builds: edit preference weights in a table, see the top loadouts update live.
  * Keep & sell: the relics to favorite in game before selling the rest (favorites.recommend), for your chosen mains.
  * Expected value: how much a Scenic / Deep Scenic Flatstone is expected to improve the best build
    (bazaar.analyze); minutes of CPU, so it runs only when asked, in its own process.
  * God build: a profile's best possible build out of every relic the game can make (godbuild.search), on request.

Usage:  uv run relic_ui.py [NR0000.sl2 | all_relics_exported_YYYYMMDD.xlsx] [--slot NAME] [--port 8765]
        (default: your save in %APPDATA%\\Nightreign; reload the page after playing to re-read it)

Pick a nightfarer (prefs/<character>.toml) and Deep of Night or normal expedition in the page. Edits are applied in
memory on every change; "Save" writes them back to that character's file (comments and layout kept), so the
command-line relic_opt.py sees the same weights.
"""
import argparse, json, multiprocessing as mp, os, queue, re, subprocess, threading, time, tomllib, webbrowser
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import bazaar
import favorites
import godbuild
import relic_opt as ro
import rules

SYN_LINE = re.compile(r"^(\w+)(\s*=\s*)(-?[\d.]+)(.*)$")
LINE = re.compile(r"^(\d+)\s*=\s*(-?[\d.]+)\s*(?:#\s*(.*))?$")
TABLE = re.compile(r"^\[([\w.]+)\]\s*(#.*)?$")
VESSEL = re.compile(r'^(\s*)(#\s*)?(\{\s*name\s*=\s*"(.+?)",\s*normal\s*=\s*"(\w+)",\s*deep\s*=\s*"(\w+)"\s*\},?.*)$')
KIND = {"stacking": "stack", "once": "once", "curses": "curse"}
TABLE_OF = {v: k for k, v in KIND.items()}
GAME_EFFECTS = Path(__file__).with_name("reference") / "game_effects.json"   # built by build_game_effects.py


def num(w):
    return f"{w:g}"


def parse_lines(text):
    """Entries in file order: (table, category, id, weight, name), plus all vessel lines incl. commented-out ones."""
    entries, vessels, table, cat = [], [], None, ""
    for line in text.splitlines():
        if m := TABLE.match(line):
            table, cat = m.group(1), ""
        elif line.startswith("# --- "):
            cat = line[6:].strip()
        elif (m := LINE.match(line)) and table in KIND:
            entries.append(dict(kind=KIND[table], cat=cat, id=int(m.group(1)), w=float(m.group(2)), name=m.group(3) or ""))
        elif (m := VESSEL.match(line)) and table is None:
            vessels.append(dict(name=m.group(4), normal=m.group(5), deep=m.group(6), on=not m.group(2)))
    return entries, vessels


def toml_value(v):
    if isinstance(v, dict):
        key = lambda k: k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)
        return "{ " + ", ".join(f"{key(k)} = {toml_value(x)}" for k, x in v.items()) + " }" if v else "{}"
    if isinstance(v, bool):
        return "true" if v else "false"
    return json.dumps(v) if isinstance(v, str) else num(float(v))


def save(path, st):
    """Write weights/kinds/synergy model/globals/vessel toggles back into a prefs file, keeping everything else."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    want = {(e["kind"] == "curse", e["id"]): e for e in st["entries"]}
    vessels_on = {v["name"]: v["on"] for v in st["vessels"]}
    model = st.get("synergy", {})
    out, moved, table = [], [], None
    syn = {k: float(w) for k, w in st.get("synergies", {}).items()}   # written if changed or already in the file
    file_syn = tomllib.loads(Path(path).read_text(encoding="utf-8")).get("synergies", {})
    syn = {k: w for k, w in syn.items() if k in file_syn or w != rules.SYNERGY_DEFAULTS[k]}
    for line in lines:
        if m := TABLE.match(line):
            table = m.group(1)
        elif table == "synergy" and (m := re.match(r"^(\w+)(\s*=\s*)(.*?)(\s+#.*)?$", line)) and m.group(1) in model:
            line = m.group(1) + m.group(2) + toml_value(model[m.group(1)]) + (m.group(4) or "")
        elif (m := LINE.match(line)) and table in KIND:
            e = want.get((table == "curses", int(m.group(1))))
            if e:
                new = f"{e['id']} = {num(e['w']):<5} # {e['name']}"
                if TABLE_OF[e["kind"]] != table:          # stacking <-> once switch: move the line
                    moved.append((e, new))
                    continue
                line = new
        elif table == "synergies" and (m := SYN_LINE.match(line)) and m.group(1) in syn:
            line = m.group(1) + m.group(2) + num(syn.pop(m.group(1))) + m.group(4)
        elif table is None and (m := re.match(r"^(curse_count_penalty\s*=\s*)(-?[\d.]+)(.*)$", line)):
            line = m.group(1) + num(st["curse_count_penalty"]) + m.group(3)
        elif table is None and (m := VESSEL.match(line)) and m.group(4) in vessels_on:
            line = m.group(1) + ("" if vessels_on[m.group(4)] else "# ") + m.group(3)
        out.append(line)
    for e, new in moved:   # insert under the same category header in the destination table (create it if absent)
        dest = TABLE_OF[e["kind"]]
        start = next(i for i, l in enumerate(out) if l.strip() == f"[{dest}]")
        end = next((i for i in range(start + 1, len(out)) if TABLE.match(out[i]) or out[i].startswith("# ====")), len(out))
        hdr = next((i for i in range(start, end) if out[i] == f"# --- {e['cat']}"), None)
        if hdr is None:
            out[start + 1:start + 1] = [f"# --- {e['cat']}", new]
        else:
            out.insert(hdr + 1, new)
    if syn:   # rules not yet in the file: add them to [synergies] (created at the end if absent)
        new = [f"{k} = {num(w):<5} # {rules.SYNERGY_DESC[k]}" for k, w in syn.items()]
        at = next((i for i, l in enumerate(out) if l.strip() == "[synergies]"), None)
        if at is None:
            out += ["", "# Synergy pairs (rules.py SYNERGY_DEFAULTS; docs/details.md \"Synergies\"); 0 = off", "[synergies]"]
            out += new
        else:
            out[at + 1:at + 1] = new
    Path(path).write_text("\n".join(out) + "\n", encoding="utf-8")


class App:
    def __init__(self, export, slot=None):
        self.export, self.slot = export, slot
        self.profiles = ro.profiles()   # profile name ("Raider", "Raider (Mage)") -> prefs file
        self.characters = list(self.profiles)
        if not self.characters:
            raise SystemExit(f"no prefs files in {ro.PREFS_DIR}")
        self.lock = threading.Lock()
        self.pool_ex = ProcessPoolExecutor(min(16, os.cpu_count() or 4))   # vessels solved in parallel (warm workers)
        self.fast_ex = ProcessPoolExecutor(min(12, os.cpu_count() or 4))   # previews, not stuck behind an exact solve
        for ex, n in ((self.pool_ex, min(16, os.cpu_count() or 4)), (self.fast_ex, min(12, os.cpu_count() or 4))):
            for _ in range(n):
                ex.submit(int)   # start the workers now, not on the first solve
        self.keep_lock, self.keep_cache = threading.Lock(), {}
        self.bz_lock, self.bz, self.bz_proc = threading.Lock(), dict(state="idle", result=None), None
        self.mains = ("Raider",) if "Raider" in self.characters else (self.characters[0],)
        self.bg, self.last_used = threading.Event(), time.time()
        self.reload()
        threading.Thread(target=self.keep_loop, daemon=True).start()
        self.prefetch()

    def reload(self):
        """(Re-)read the relics; for a save this picks up whatever the game wrote since."""
        self.relics = ro.load_relics(self.export, self.slot)
        self.pool = ro.with_guaranteed(self.relics)   # solves assume every guaranteed relic; counts use yours only
        self.source = Path(self.export) if self.export else ro.sl2_reader.default_save()
        inv = Counter()
        for r in self.relics:
            for e, _, c, _ in r["effects"]:
                inv[(False, e, r["deep"])] += 1
                if c is not None:
                    inv[(True, c, r["deep"])] += 1
        self.inv = inv
        self.loaded_mtime = self.source.stat().st_mtime
        if hasattr(self, "bg"):
            self.prefetch()   # new relics: redo Keep & sell in the background

    def path(self, character):
        if character not in self.characters:
            raise ValueError(f"no prefs file for {character!r}")
        return self.profiles[character]

    def state(self, character):
        if self.source.stat().st_mtime != self.loaded_mtime:   # the game saved: re-read relics
            with self.lock:
                try:
                    self.reload()
                except Exception as ex:   # e.g. caught mid-write; keep the previous relics, retry next load
                    print(f"re-reading {self.source} failed ({ex}); keeping the previous relics")
        path = self.path(character)
        text = path.read_text(encoding="utf-8")
        raw = tomllib.loads(text)
        entries, vessels = parse_lines(text)
        for e in entries:
            c = e["kind"] == "curse"
            e["n"], e["d"] = self.inv[(c, e["id"], False)], self.inv[(c, e["id"], True)]
        prefs = ro.Prefs(None, self.pool, raw)
        ref = ro.load_ref()
        game = json.loads(GAME_EFFECTS.read_text(encoding="utf-8")) if GAME_EFFECTS.exists() else {}
        for e in entries:   # reference-sheet row for the table, plus its stacking verdict and any game rule
            e["rule"] = prefs.rule_notes.get(-e["id"] if e["kind"] == "curse" else e["id"])
            r = ref["curses" if e["kind"] == "curse" else "effects"].get(str(e["id"]))
            e["ref"] = r and dict(sheet=r["sheet"], row=r["row"], desc=r["desc"], effect=r["effect"],
                                  stack=r["stack"], notes=r["notes"])
            e["ref_kind"] = None if e["kind"] == "curse" else ro.ref_kind(e["id"], ref)
            e["game"] = game.get(str(e["id"]))   # the game's own numbers (build_game_effects.py)
        game = json.loads(rules.GAME_DATA.read_text(encoding="utf-8"))
        classes = sorted({w["cls"] for w in game["weapons"].values()})
        sw = {**rules.SYNERGY_DEFAULTS, **raw.get("synergies", {})}
        pairs = {k: sorted(g[len("synergy: "):] for g, r in prefs.synergy_rule.items() if r == k) for k in sw}
        synergies = [dict(key=k, w=float(sw[k]), default=float(d), desc=rules.SYNERGY_DESC[k], pairs=pairs[k],
                          min=0 if k in rules.SYNERGY_EXCLUSIVE else None) for k, d in rules.SYNERGY_DEFAULTS.items()]
        return dict(export=self.source.name, relic_count=len(self.relics), guaranteed=len(self.pool) - len(self.relics), prefs=f"prefs/{path.name}", character=character,
                    characters=self.characters, mode=prefs.mode, entries=entries, vessels=vessels,
                    synergy=prefs.mult.cfg, classes=classes,
                    curse_count_penalty=raw.get("curse_count_penalty", 0), synergies=synergies,
                    unknown=len(prefs.unknown_effects) + len(prefs.unknown_curses))

    def prefetch(self, mains=None):
        """Work out Keep & sell for `mains` (default: the last ones asked for) in the background, so it's ready."""
        if mains:
            self.mains = tuple(c for c in self.characters if c in mains) or self.mains
        self.bg.set()

    def keep_loop(self):
        """Background thread: recompute Keep & sell (low CPU priority, a quarter of the cores) whenever prefetch()
        asks, and every 30 s while the page is in use (new relics while you play); a no-op if nothing changed."""
        while True:
            if not self.bg.wait(30) and time.time() - self.last_used > 600:
                continue
            time.sleep(1)   # let a burst of triggers settle
            self.bg.clear()
            try:
                self.keep(self.mains, background=True)
            except Exception as ex:
                print(f"background Keep & sell failed: {type(ex).__name__}: {ex}")

    def keep(self, mains, st=None, background=False):
        """favorites.recommend for these mains, with `st` (the Builds tab's unsaved edits of one profile, if any) in
        place of that profile's file. Cached until the save, a prefs file or the edits change."""
        mains = tuple(c for c in self.characters if c in mains)
        if not background and not st:
            self.mains = mains or self.mains
        raws = {st["character"]: self.edited(st)} if st else {}
        # the game rewrites its save every few seconds: key on what's in it (relics, favorite flags), not its time
        rel = ro.load_relics(self.export, self.slot)
        fav = favorites.favorites(self.source, self.slot)[0] if self.source.suffix.lower() in (".sl2", ".co2") else set()
        stamp = (hash((tuple((r["row"], r.get("relic_id"), r["color"], r["deep"], tuple(r["effects"])) for r in rel),
                       frozenset(fav))),
                 tuple(p.stat().st_mtime for p in self.profiles.values()), json.dumps(raws, sort_keys=True))
        with self.keep_lock:   # one at a time: each run already uses all cores
            hit = self.keep_cache.get(mains)
            if hit and hit[0] == stamp:
                return hit[1]
            t0 = time.perf_counter()
            r = favorites.recommend(self.export, self.slot, mains, raws=raws, background=background,
                                    workers=max(2, (os.cpu_count() or 8) // 4) if background else None)
            r["ms"] = round((time.perf_counter() - t0) * 1000)
            r["background"] = background
            r["edited"] = st["character"] if st else None
            self.keep_cache[mains] = (stamp, r)
            return r

    def bazaar_start(self, st, k):
        """Start the Bazaar odds analysis for the page's state (unsaved edits, expedition, guaranteed relics) in its
        own process; one at a time. The page polls bazaar_status()."""
        with self.bz_lock:
            if self.bz["state"] == "running":
                return self.bazaar_status()
            raw, deep = self.edited(st), st.get("expedition", "don") == "don"
            with self.lock:
                relics = self.pool if st.get("guaranteed", True) else self.relics
            ctx = mp.get_context("spawn")
            q = ctx.Queue()
            proc = ctx.Process(target=bazaar.run_process, args=(raw, relics, deep, k, q))
            proc.start()
            self.bz_proc = proc
            self.bz = dict(state="running", progress=0.0, msg="Starting…", started=time.time(), result=self.bz["result"],
                           params=dict(character=st["character"], expedition="don" if deep else "normal", k=k,
                                       guaranteed=bool(st.get("guaranteed", True)), edited=bool(st.get("edited")),
                                       source=self.source.name, sig=st.get("sig")))
            threading.Thread(target=self._bazaar_watch, args=(proc, q), daemon=True).start()
            return self.bazaar_status()

    def _bazaar_watch(self, proc, q):
        while True:
            try:
                msg = q.get(timeout=1)
            except queue.Empty:
                if proc.is_alive():
                    continue
                msg = ("error", f"the analysis stopped (exit code {proc.exitcode})")
            with self.bz_lock:
                if self.bz_proc is not proc:   # cancelled (or superseded): ignore its leftovers
                    return
                if msg[0] == "progress":
                    self.bz.update(progress=msg[1], msg=msg[2])
                    continue
                if msg[0] == "done":
                    self.bz.update(state="done", result=dict(msg[1], params=self.bz["params"], finished=time.time()))
                else:
                    self.bz.update(state="error", error=msg[1])
                self.bz_proc = None
                return

    def bazaar_cancel(self):
        with self.bz_lock:
            proc, self.bz_proc = self.bz_proc, None
            if proc and proc.is_alive():
                if os.name == "nt":   # the whole tree: its search workers too
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
                else:
                    proc.terminate()
            if self.bz["state"] == "running":
                self.bz["state"] = "cancelled"
        return self.bazaar_status()

    def bazaar_status(self):
        b = dict(self.bz)
        if b["state"] == "running":
            b["elapsed"] = round(time.time() - b["started"])
        return b

    def god(self, st):
        """God build for st["character"] in st["expedition"] ("don" or "normal"): saved prefs, or st["edits"] (the
        Builds tab's unsaved edits of that profile)."""
        raw = self.edited(st["edits"]) if st.get("edits") else \
            tomllib.loads(self.path(st["character"]).read_text(encoding="utf-8"))
        with self.lock:
            relics = self.relics
        t0 = time.perf_counter()
        d = st.get("expedition", "don") == "don"
        fut = self.fast_ex.submit(godbuild.search, raw, d, relics)
        p, _ = godbuild.make_prefs(raw)
        r = fut.result()
        build = [(s, t) for s, rel in enumerate(r["relics"]) if rel for t in ro.relic_types([rel], p)]
        res = dict(build=build, vessel=r["vessel"], score=ro.score([t for _, t in build], p)[0], also=[])
        return dict(character=st["character"], edited=bool(st.get("edits")), expedition="don" if d else "normal",
                    build=self.describe(res, p, raw["vessels"], d), base=r["base"],
                    ms=round((time.perf_counter() - t0) * 1000))

    def edited(self, st):
        """A profile's prefs file, parsed, with the page's edits (weights, stacking, synergy model, vessels) applied."""
        raw = tomllib.loads(self.path(st["character"]).read_text(encoding="utf-8"))
        user = st["entries"]
        raw["stacking"] = {str(e["id"]): e["w"] for e in user if e["kind"] == "stack"}
        raw["once"] = {str(e["id"]): e["w"] for e in user if e["kind"] == "once"}
        raw["curses"] = {str(e["id"]): e["w"] for e in user if e["kind"] == "curse"}
        raw["synergy"] = st["synergy"]
        raw["curse_count_penalty"] = st["curse_count_penalty"]
        raw["vessels"] = [v for v in st["vessels"] if v["on"]]
        if "synergies" in st:
            raw["synergies"] = st["synergies"]
        return raw

    def solve(self, st):
        """Best builds for the page's state. st["fast"]: a quick preview without the exact synergy ranking (unless
        the exact answer is cached); the reply's `exact` says which it is."""
        raw = self.edited(st)
        deep = st.get("expedition", "don") == "don"
        t0 = time.perf_counter()
        with self.lock:   # relics can be re-read meanwhile
            pool = self.pool if st.get("guaranteed", True) else self.relics
        prefs = ro.Prefs(None, pool, raw)   # for describe(); the workers build their own
        n = st.get("n", 3)
        top, per_vessel = (0, 1) if st.get("mode") == "per_vessel" else (n, 0)
        fast = bool(st.get("fast")) and not ro.exact_cached(raw, pool, top, per_vessel, deep)
        res, per = ro.best_builds_parallel(self.fast_ex if fast else self.pool_ex, raw, pool, top, per_vessel, deep, fast)
        if per_vessel:
            res = sorted((p[0] for p in per.values() if p), key=lambda r: -r["score"])[:n]
        return dict(builds=[self.describe(r, prefs, raw["vessels"], deep) for r in res], exact=not fast,
                    ms=round((time.perf_counter() - t0) * 1000))

    def describe(self, res, prefs, vessels, deep=True):
        v = next(x for x in vessels if x["name"] == res["vessel"])
        colors = v["normal"] + v["deep"]
        seen, slots = set(), []
        present = {k for _, t in res["build"] for k in t["keys"]}
        losers, active = ro.active_rules(present, prefs)
        counts = ro.mult_counts([t for _, t in res["build"]], prefs, losers)
        mult_total, mult = prefs.mult.value(counts)   # multiplicative synergy per scoring copy

        def groups(k):
            """Active rule groups (not synergy pairs) with member k not yet shown: (weight, note text)."""
            w, note = 0, ""
            for g in active:
                ids, gw, mode = prefs.groups[g]
                if k in ids and g not in seen and g not in prefs.synergies:
                    seen.add(g)
                    w += gw
                    note += f" + {g} {'mechanic' if mode == 'any' else 'bonus'} {num(gw)}"
            return w, note

        # synergy pairs: their own sticker, the pair's points shared equally by every effect / curse of it in the build
        where = defaultdict(list)   # active pair -> [(slot, effect index, "e" | "c")]
        for si, (_, t) in enumerate(res["build"]):
            for ei, (e, _, c, _) in enumerate(t["effects"]):
                for g in active:
                    if g in prefs.synergies:
                        ids = prefs.groups[g][0]
                        if e in ids:
                            where[g].append((si, ei, "e"))
                        if c is not None and -c in ids:
                            where[g].append((si, ei, "c"))
        pair, pair_why = defaultdict(float), defaultdict(list)
        for g, spots in where.items():
            ids, gw, _ = prefs.groups[g]
            for spot in spots:
                si, ei, kind = spot
                e, _, c, _ = res["build"][si][1]["effects"][ei]
                k = e if kind == "e" else -c
                pair[spot] += gw / len(spots)
                others = " + ".join(rules.label(prefs, o) for o in sorted(ids - {k}))
                pair_why[spot].append(f"synergy {gw:+g} with {others}" + (f", shared by {len(spots)}" if len(spots) > 1 else ""))

        for s, t in res["build"]:
            effs = []
            for e, name, c, cn in t["effects"]:
                if e in prefs.stack:
                    w, note = prefs.stack[e], "per copy"
                elif prefs.inert(e):
                    w, note = 0, f"inert: not {prefs.character}"
                else:
                    w, note = prefs.once.get(e, 0), "once"
                    if w and e in seen:
                        w, note = 0, "duplicate: already counted"
                    elif w and e in losers:
                        w, note = 0, "exclusive: a better effect of the same group counts instead"
                    seen.add(e)
                gw, gnote = groups(e)
                mw = mult.get(e, 0.0) if w or e in prefs.stack else 0.0   # 0 on copies that don't score
                si, ei = len(slots), len(effs)
                curse = None
                if c is not None:
                    cw, _ = groups(-c)
                    curse = dict(id=c, name=cn, w=prefs.curse_w(c) + cw, pair=pair[(si, ei, "c")],
                                 syn="; ".join(pair_why[(si, ei, "c")]), mult=mult.get(-c, 0.0),
                                 mult_why=prefs.mult.why.get(-c, ""))
                effs.append(dict(id=e, name=name, w=w + gw, note=note + gnote, pair=pair[(si, ei, "e")],
                                 syn="; ".join(pair_why[(si, ei, "e")]), curse=curse, mult=mw,
                                 mult_why=prefs.mult.why.get(e, "")))
            slots.append(dict(label=f"{'D' if t['deep'] else 'N'}{s + 1}", color=colors[s], rows=t["rows"], ref=t["ref"],
                              name=t["name"], effects=effs, note=t.get("note")))
        return dict(score=round(res["score"], 2), mult=round(mult_total, 2), vessel=res["vessel"], normal=v["normal"], deep=v["deep"] if deep else "",
                    also=res["also"], slots=slots)


def make_handler(app):
    page = Path(__file__).with_name("relic_ui.html")   # re-read per request so page edits need no restart

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, body, ctype="application/json", code=200):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/":
                self.send(page.read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/api/state":
                c = parse_qs(url.query).get("character", [""])[0]
                self.send(app.state(c if c in app.characters else
                                    "Raider" if "Raider" in app.characters else app.characters[0]))
            elif url.path == "/api/bazaar":
                with app.bz_lock:
                    self.send(app.bazaar_status())
            elif self.path == "/favicon.ico":
                self.send(b"", "image/x-icon", 204)
            else:
                self.send(b"not found", "text/plain", 404)

        def do_POST(self):
            st = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            app.last_used = time.time()
            try:
                if self.path == "/api/solve":
                    self.send(app.solve(st))
                elif self.path == "/api/keep":   # {mains: [...], edits: Builds-tab state or null}
                    self.send(app.keep(st["mains"], st.get("edits")))
                elif self.path == "/api/save":
                    with app.lock:
                        save(app.path(st["character"]), st)
                    app.prefetch()   # the saved prefs change Keep & sell
                    self.send(dict(ok=True))
                elif self.path == "/api/bazaar":   # {action: "start", ...Builds-tab state} | {action: "cancel"}
                    if st.get("action") == "cancel":
                        self.send(app.bazaar_cancel())
                    else:
                        self.send(app.bazaar_start(st, 5))   # 5 partial builds per slot: 40 found ~2% more, at 5-8x the time
                elif self.path == "/api/god":   # {character, expedition, edits: Builds-tab state of that profile or null}
                    self.send(app.god(st))
                elif self.path == "/api/prefetch":   # {mains}: the page's mains, to have Keep & sell ready
                    app.prefetch(st.get("mains"))
                    self.send(dict(ok=True))
                else:
                    self.send(b"not found", "text/plain", 404)
            except ConnectionError:   # the page dropped the request (e.g. a newer edit superseded this solve)
                pass
            except Exception as ex:   # surface errors in the page instead of killing the request silently
                self.send(dict(error=f"{type(ex).__name__}: {ex}"), code=500)

    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("export", nargs="?", help="NR0000.sl2 or .xlsx export (default: your save in %%APPDATA%%\\Nightreign)")
    ap.add_argument("--slot", help="save slot: player name or index (default: the one with the most relics)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    app = App(a.export, a.slot)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(app))
    url = f"http://127.0.0.1:{a.port}/"
    print(f"Relic Optimizer at {url}  (Ctrl+C to stop)")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    finally:
        app.bazaar_cancel()   # else exit waits for a running Bazaar odds analysis


if __name__ == "__main__":
    main()
