"""Líneas de habilidad SIN efecto en las cartas de los precons y presets.

    python3 scripts/audit_decks.py                 # resumen por carta
    python3 scripts/audit_decks.py --cards lista.txt   # solo esas cartas (una por línea)
    python3 scripts/audit_decks.py --json out.json --jobs 4
"""
import collections
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts")]
os.chdir(ROOT)

import audit_coverage as a  # noqa: E402


def deck_card_names():
    names = collections.Counter()
    for f in glob.glob("data/precons/decks/*.txt") + glob.glob("presets/*.md"):
        for ln in open(f, encoding="utf-8"):
            m = re.match(r"^\s*(\d+)x?\s+(.+?)\s*$", ln)
            if m:
                names[m.group(2).split(" (")[0].strip()] += 1
    return names


def subset(db, names):
    low = {k.lower(): k for k in db}
    out = {}
    for n in names:
        k = low.get(n.lower())
        if k is None and " // " in n:
            k = low.get(n.split(" // ")[0].lower())
        if k is None:
            k = next((x for x in db if x.lower().startswith(n.lower() + " //")), None)
        if k:
            out[k] = db[k]
    return out


def main(argv):
    jobs = int(argv[argv.index("--jobs") + 1]) if "--jobs" in argv else 1
    if "--cards" in argv:
        names = [x.strip() for x in open(argv[argv.index("--cards") + 1], encoding="utf-8") if x.strip()]
    else:
        names = list(deck_card_names())
    db = subset(a.load_db(True), names)
    res = a.audit_parallel(db, jobs) if jobs > 1 else a.audit(db)
    bad = res["bad_by_card"]
    for n in sorted(bad):
        print(n)
        for ln in bad[n]:
            print("   -", ln)
    print(f"\ncartas={len(db)} con_lineas_sin_efecto={len(bad)} "
          f"lineas_sin_efecto={res['lines_bad']}/{res['lines_total']}")
    if "--json" in argv:
        json.dump(bad, open(argv[argv.index("--json") + 1], "w"), ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
