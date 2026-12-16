"""What each relic effect and curse does in the game, in numbers, read from the installed game's regulation.bin.

Usage: uv run --with zstandard build_game_effects.py [path/to/regulation.bin]
Writes reference/game_effects.json: {effect/curse id: text}, e.g. "×1.12 physical damage" or "damage taken ×1.35 for
15 s". The Builds tab shows it under each effect.

regulation.bin is AES-256-CBC (key from Smithbox's SoulsFormats; IV = first 16 bytes), then DCX (zstd), then a BND4
archive of params. A relic effect ID is an AttachEffectParam row; its passiveSpEffectId_1..3 (and the effects those
trigger) are SpEffectParam rows holding the numbers. Row layouts are Smithbox's paramdefs (PARAM/NR/Defs, GPL-3.0),
downloaded at build time (cached in your temp folder), not copied into this repo. Only fields we understand become
text; an effect whose numbers live elsewhere (e.g. starting items, weapon-class triggers) gets none.
"""
import json, re, struct, sys, tempfile, urllib.request, xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

REG = Path(r"C:/Program Files (x86)/Steam/steamapps/common/ELDEN RING NIGHTREIGN/Game/regulation.bin")
KEY = bytes.fromhex("9a8ee90c4c01a43168a17d9d75e4a7d02107ebcf43d5acb0554f941601b57918")
DEFS_URL = "https://raw.githubusercontent.com/vawser/Smithbox/main/src/Smithbox.Data/Assets/PARAM/NR/Defs/{}.xml"
CACHE = Path(tempfile.gettempdir()) / "relic_opt_paramdefs"
OUT = Path(__file__).with_name("reference") / "game_effects.json"


def params(reg):
    """{param file name: bytes} from regulation.bin."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    import zstandard
    raw = reg.read_bytes()
    d = Cipher(algorithms.AES(KEY), modes.CBC(raw[:16])).decryptor()
    dec = d.update(raw[16:]) + d.finalize()
    assert dec[:4] == b"DCX\0", "not a DCX file: wrong key or file?"
    usize = struct.unpack(">I", dec[0x1C:0x20])[0]
    bnd = zstandard.ZstdDecompressor().decompress(dec[dec.index(b"\x28\xb5\x2f\xfd"):], max_output_size=usize)
    assert bnd[:4] == b"BND4"
    n, hsize = struct.unpack_from("<i", bnd, 0x0C)[0], struct.unpack_from("<q", bnd, 0x20)[0]
    out = {}
    for i in range(n):
        o = 0x40 + i * hsize
        size = struct.unpack_from("<q", bnd, o + 8)[0]
        doff, _, noff = struct.unpack_from("<Iii", bnd, o + 0x18)
        end = noff
        while bnd[end:end + 2] != b"\0\0":
            end += 2
        name = bnd[noff:end].decode("utf-16-le").replace("\\", "/").split("/")[-1]
        out[name] = bnd[doff:doff + size]
    return out


def paramdef(name):
    CACHE.mkdir(exist_ok=True)
    p = CACHE / f"{name}.xml"
    if not p.exists():
        with urllib.request.urlopen(DEFS_URL.format(name), timeout=60) as r:
            p.write_bytes(r.read())
    fields = []
    for f in ET.parse(p).getroot().iter("Field"):
        m = re.match(r"(\w+)\s+(\w+)(?:\[(\d+)\])?(?::(\d+))?", f.get("Def").strip())
        fields.append((m.group(1), m.group(2), int(m.group(3) or 0), int(m.group(4) or 0),
                       int(f.get("FirstVersion") or 0), int(f.get("RemovedVersion") or 10 ** 12)))
    return fields


FMT = {"s8": "b", "u8": "B", "s16": "h", "u16": "H", "s32": "i", "u32": "I", "f32": "f", "f64": "d", "b32": "i",
       "angle32": "f", "dummy8": "B"}


def parse_row(data, fields):
    row, o, unit, utype, pos = {}, 0, 0, None, 0
    for t, n, arr, bits in fields:
        if bits and t not in ("fixstr", "fixstrW"):
            base = "u8" if t == "dummy8" else t
            size = struct.calcsize(FMT[base])
            if utype != base or pos + bits > size * 8:
                if utype:
                    o += struct.calcsize(FMT[utype])
                unit, utype, pos = struct.unpack_from("<" + FMT[base], data, o)[0], base, 0
            row[n] = (unit >> pos) & ((1 << bits) - 1)
            pos += bits
            continue
        if utype:
            o, utype, pos = o + struct.calcsize(FMT[utype]), None, 0
        if t in ("fixstr", "fixstrW"):
            o += arr * (2 if t == "fixstrW" else 1)
        elif t == "dummy8":
            o += arr or 1
        else:
            size = struct.calcsize(FMT[t])
            v = struct.unpack_from("<" + FMT[t] * (arr or 1), data, o)
            row[n] = list(v) if arr else v[0]
            o += size * (arr or 1)
    if utype:
        o += struct.calcsize(FMT[utype])
    return row, o


def load(files, param, defname=None):
    b = files[f"{param}.param"]
    nrows = struct.unpack_from("<H", b, 0x0A)[0]
    if b[0x2D] & 4:
        ents = [struct.unpack_from("<iiqq", b, 0x40 + i * 0x18) for i in range(nrows)]
        ents = [(e[0], e[2]) for e in ents]
    else:
        ents = [struct.unpack_from("<iII", b, 0x30 + i * 0xC)[:2] for i in range(nrows)]
    offs = sorted({o for _, o in ents})
    rsize = offs[1] - offs[0]
    allf = paramdef(defname or param)
    for v in sorted({0} | {f[4] for f in allf} | {f[5] for f in allf if f[5] < 10 ** 12}, reverse=True):
        fields = [f[:4] for f in allf if f[4] <= v < f[5]]   # the newest layout that fits the rows
        try:
            if parse_row(b[offs[0]:offs[0] + rsize], fields)[1] == rsize:
                break
        except struct.error:
            pass
    else:
        raise SystemExit(f"{param}: no paramdef version fits its {rsize}-byte rows")
    return {rid: parse_row(b[o:o + rsize], fields)[0] for rid, o in ents}


# ---------------------------------------------------------------- numbers -> text

ELEM = [("physics", "physical"), ("magic", "magic"), ("fire", "fire"), ("thunder", "lightning"), ("dark", "holy")]
CUT = {"slash": "physical", "blow": "physical", "thrust": "physical", "neutral": "physical", "magic": "magic",
       "fire": "fire", "thunder": "lightning", "dark": "holy"}
STATS = {"LifeForce": "Vigor", "Willpower": "Mind", "Endure": "Endurance", "Strength": "Strength",
         "Dexterity": "Dexterity", "Magic": "Intelligence", "Faith": "Faith", "Luck": "Arcane"}
RESIST = {"Poison": "poison", "Disease": "rot", "Blood": "bleed", "Curse": "death blight", "Freeze": "frost",
          "Sleep": "sleep", "Madness": "madness"}
BUILDUP = {"poizon": "poison", "disease": "rot", "blood": "bleed", "curse": "death blight", "freeze": "frost",
           "sleep": "sleep", "madness": "madness"}
RATES = {"maxHpRate": "max HP", "maxMpRate": "max FP", "maxStaminaRate": "max stamina", "soulRate": "runes",
         "changeHpEstusFlaskCorrectRate": "flask HP restoration", "changeMpEstusFlaskCorrectRate": "flask FP restoration",
         "regainRate": "HP regained by attacking after taking damage", "toughnessDamageCutRate": "poise damage taken",
         "ultimateArtGaugeRate": "Ultimate Art gauge gain", "characterSkillCooldownReduction": "Character Skill cooldown"}
x = lambda v: f"×{round(v, 3):g}"


def phrases(r):
    out = []
    atk = {lab: r.get(f"{k}AttackRate", 1.0) for k, lab in ELEM}
    atk = {k: v for k, v in atk.items() if abs(v - 1) > 1e-4}
    if atk:
        if len(atk) == 5 and len(set(atk.values())) == 1:
            out.append(f"{x(next(iter(atk.values())))} damage")
        else:
            for v in sorted(set(atk.values())):
                out.append(f"{x(v)} {'/'.join(k for k, w in atk.items() if w == v)} damage")
    cut = {}
    for k, lab in CUT.items():
        v = r.get(f"{k}DamageCutRate", 1.0)
        if abs(v - 1) > 1e-4:
            cut.setdefault(lab, set()).add(round(v, 4))
    if cut:
        vals = {lab: min(s) for lab, s in cut.items()}
        if len(vals) == 5 and len(set(vals.values())) == 1:
            out.append(f"damage taken {x(next(iter(vals.values())))}")
        else:
            for v in sorted(set(vals.values())):
                labs = [k for k, w in vals.items() if w == v]
                lab = "elemental" if set(labs) == {"magic", "fire", "lightning", "holy"} else "/".join(labs)
                out.append(f"{lab} damage taken {x(v)}")
    for f, lab in RATES.items():
        v = r.get(f, 1.0)
        if abs(v - 1) > 1e-4:
            out.append(f"{lab} {x(v)}")
    st = [(lab, r.get(f"add{k}Status", 0)) for k, lab in STATS.items() if r.get(f"add{k}Status", 0)]
    for v in sorted({v for _, v in st}):
        out.append(f"{v:+d} {' and '.join(lab for lab, w in st if w == v)}".replace("-", "−"))
    rs = {lab: r.get(f"change{k}ResistPoint", 0) for k, lab in RESIST.items() if r.get(f"change{k}ResistPoint", 0)}
    if rs:
        if len(rs) == 7 and len(set(rs.values())) == 1:
            out.append(f"{next(iter(rs.values())):+d} to every status resistance".replace("-", "−"))
        else:
            out += [f"{v:+d} {lab} resistance".replace("-", "−") for lab, v in rs.items()]
    for k, lab in BUILDUP.items():
        v = r.get(f"{k}AttackPower", 0)
        if v > 0:
            out.append(f"{v} {lab} buildup")
    hp, mp, every = r.get("changeHpPoint", 0), r.get("changeMpPoint", 0), r.get("motionInterval", 0)
    tick = f" every {every:g} s" if every > 0 else ""
    if hp:
        out.append(f"{'+' if hp < 0 else '−'}{abs(hp)} HP{tick}")
    if mp:
        out.append(f"{'+' if mp < 0 else '−'}{abs(mp)} FP{tick}")
    return out


def describe(sid, SP, depth=0, seen=None):
    """Text for one SpEffect and the effects it triggers (2 levels)."""
    seen = seen if seen is not None else set()
    if sid <= 0 or sid in seen or sid not in SP:
        return []
    seen.add(sid)
    r = SP[sid]
    ph = phrases(r)
    if ph:   # one phrase per SpEffect: its condition and duration cover all of its numbers
        ph = [", ".join(ph)]
        c = r.get("conditionHp", -1)
        if 0 < c < 100:
            ph[0] += f" while HP is below {round(c + 0.01):g}%"
        d = r.get("effectEndurance", -1)
        if depth and d >= 1:
            ph[0] += f" for {d:g} s"
    out = list(ph)
    if depth < 2:
        for f in ("replaceSpEffectId", "cycleOccurrenceSpEffectId", "accumuOverFireId", "atkOccurrenceSpEffectId"):
            v = r.get(f, -1)
            if isinstance(v, int) and v > 0:
                out += describe(v, SP, depth + 1, seen)
    return out


def build(reg=REG):
    files = params(Path(reg))
    AE, SP = load(files, "AttachEffectParam"), load(files, "SpEffectParam")
    out = {}
    for eid, a in AE.items():
        ph = []
        for k in ("passiveSpEffectId_1", "passiveSpEffectId_2", "passiveSpEffectId_3", "permanentSpEffectId"):
            for p in describe(a.get(k, -1), SP):
                if p not in ph:
                    ph.append(p)
        if ph:
            out[str(eid)] = "; ".join(ph)
    OUT.write_text(json.dumps(out, indent=0, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return out


if __name__ == "__main__":
    out = build(sys.argv[1] if len(sys.argv) > 1 else REG)
    print(f"{len(out)} effects -> {OUT}")
