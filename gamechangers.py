"""Game Changers, lista de baneadas y Brackets de Commander (WotC).

Fuente: anuncios oficiales del 14 de diciembre de 2026 ("Commander Banned and
Restricted Announcement" y "Commander Brackets Beta Update"). Griselbrand y Sylvan
Primordial salen de la lista de baneadas y entran a Game Changers; la lista de Game
Changers queda en 59 cartas sorteadas en 5 categorías; los brackets pasan a
1 Exhibition · 2 Battlecruiser · 3 Clash · 4 High-Power · 5 Unlimited.
Al próximo anuncio oficial: actualizar este archivo (y RULES_DATE).
"""
from __future__ import annotations

import re

RULES_DATE = "2026-12-14"

# Lista oficial de Game Changers por categoría (59 cartas). Una carta puede estar
# en una sola categoría (Tainted Pact figura como tutor; WotC aclara que también
# es pieza de combo).
GAME_CHANGERS_BY_CATEGORY = {
    "disruption": [
        "Aura Shards", "Braids, Cabal Minion", "Cyclonic Rift", "Drannith Magistrate", "Farewell",
        "Fierce Guardianship", "Force of Will", "Glacial Chasm", "Grand Arbiter Augustin IV",
        "Humility", "Narset, Parter of Veils", "Notion Thief", "Opposition Agent",
        "Orcish Bowmasters", "Teferi's Protection", "Tergrid, God of Fright",
        "The Tabernacle at Pendrell Vale",
    ],
    "tutors": [
        "Crop Rotation", "Demonic Consultation", "Demonic Tutor", "Enlightened Tutor", "Entomb",
        "Gamble", "Gifts Ungiven", "Imperial Seal", "Intuition", "Mystical Tutor",
        "Natural Order", "Survival of the Fittest", "Tainted Pact", "Vampiric Tutor",
        "Worldly Tutor",
    ],
    "resource_advantage": [
        "Bolas's Citadel", "Field of the Dead", "Griselbrand", "Jeska's Will", "Mana Drain",
        "Necropotence", "Rhystic Study", "Seedborn Muse", "Smothering Tithe",
        "Sylvan Primordial", "The One Ring",
    ],
    "fast_mana": [   # "Permanent Fast Mana": prohibida en Bracket 3; hasta 3 en Bracket 4
        "Ancient Tomb", "Chrome Mox", "Gaea's Cradle", "Gemstone Caverns", "Grim Monolith",
        "Lion's Eye Diamond", "Mana Vault", "Mishra's Workshop", "Mox Amber", "Mox Diamond",
        "Mox Opal", "Serra's Sanctum",
    ],
    "combo": [
        "Ad Nauseam", "Displacer Kitten", "Thassa's Oracle", "Underworld Breach",
    ],
}

CATEGORY_LABELS = {
    "disruption": "Disrupción",
    "tutors": "Tutores",
    "resource_advantage": "Ventaja de recursos",
    "fast_mana": "Maná rápido permanente",
    "combo": "Piezas de combo",
}

GAME_CHANGERS_RAW = [n for ns in GAME_CHANGERS_BY_CATEGORY.values() for n in ns]

# Legalidad en Commander que cambió y que Scryfall puede tardar en reflejar
# (nombre -> "legal" | "banned"). Se aplica sobre lo que diga Scryfall.
LEGALITY_OVERRIDES = {
    "Griselbrand": "legal",          # desbaneada el 2026-12-14
    "Sylvan Primordial": "legal",    # desbaneada el 2026-12-14
}

# --------------------------------------------------------------------------- #
# Pilares del sistema de brackets (además de los Game Changers).
# El bracket real de WotC mira estas categorías, no sólo la lista de GC:
#   - Negación masiva de tierras (Mass Land Denial)
#   - Turnos extra (sobre todo encadenados)
#   - Tutores (muchos = mazo más consistente/optimizado)
#   - Aceleración explosiva (fast mana, aparte del ubicuo Sol Ring)
# --------------------------------------------------------------------------- #

MASS_LAND_DENIAL_RAW = [
    "Armageddon", "Ravages of War", "Catastrophe", "Cataclysm", "Jokulhaups",
    "Obliterate", "Decree of Annihilation", "Winter Orb", "Static Orb", "Stasis",
    "Blood Moon", "Back to Basics", "Ruination", "Boil", "Boiling Seas",
    "Bend or Break", "Impending Disaster", "Fall of the Thran", "Sunder",
    "Mana Vortex", "Wildfire", "Burning of Xinye", "Tectonic Break",
    "Global Ruin", "Death Cloud", "Contamination",
]

EXTRA_TURNS_RAW = [
    "Time Warp", "Temporal Manipulation", "Capture of Jingzhou", "Time Stretch",
    "Walk the Aeons", "Temporal Mastery", "Nexus of Fate", "Part the Waterveil",
    "Karn's Temporal Sundering", "Alrund's Epiphany", "Temporal Trespass",
    "Time Sieve", "Timestream Navigator", "Seedtime", "Beacon of Tomorrows",
    "Savor the Moment", "Ugin's Nexus", "Notorious Throng", "Last Chance",
    "Final Fortune", "Plea for Power", "Emrakul, the Aeons Torn",
]

TUTORS_RAW = [
    "Demonic Tutor", "Vampiric Tutor", "Imperial Seal", "Grim Tutor",
    "Diabolic Tutor", "Diabolic Intent", "Beseech the Mirror", "Scheming Symmetry",
    "Wishclaw Talisman", "Enlightened Tutor", "Mystical Tutor", "Worldly Tutor",
    "Personal Tutor", "Sylvan Tutor", "Gamble", "Tainted Pact", "Demonic Consultation",
    "Green Sun's Zenith", "Chord of Calling", "Finale of Devastation",
    "Survival of the Fittest", "Fabricate", "Whir of Invention", "Tinker",
    "Gifts Ungiven", "Intuition", "Fauna Shaman", "Eldritch Evolution",
    "Natural Order", "Tooth and Nail", "Idyllic Tutor", "Steelshaper's Gift",
    "Stoneforge Mystic", "Recruiter of the Guard", "Imperial Recruiter",
]

# Fast mana explosiva; NO incluye Sol Ring (ubicuo, no restringido por WotC).
FAST_MANA_RAW = [
    "Mana Crypt", "Mana Vault", "Grim Monolith", "Jeweled Lotus", "Chrome Mox",
    "Mox Diamond", "Mox Opal", "Mox Amber", "Mox Jet", "Mox Ruby", "Mox Sapphire",
    "Mox Pearl", "Mox Emerald", "Lotus Petal", "Lion's Eye Diamond", "Black Lotus",
    "Dark Ritual", "Cabal Ritual", "Rite of Flame", "Pyretic Ritual",
    "Desperate Ritual", "Lotus Bloom", "Simian Spirit Guide", "Elvish Spirit Guide",
    "Ancient Tomb", "Gaea's Cradle", "Serra's Sanctum", "Mishra's Workshop",
]


def _norm(name):
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _mkset(raw):
    return {_norm(n) for n in raw}


GAME_CHANGERS = _mkset(GAME_CHANGERS_RAW)
MASS_LAND_DENIAL = _mkset(MASS_LAND_DENIAL_RAW)
EXTRA_TURNS = _mkset(EXTRA_TURNS_RAW)
TUTORS = _mkset(TUTORS_RAW)
FAST_MANA = _mkset(FAST_MANA_RAW)


def is_game_changer(name):
    return _norm(name) in GAME_CHANGERS


def find_in(names):
    """Devuelve los nombres (tal cual entraron) que son Game Changers."""
    return _found_in(names, GAME_CHANGERS)


def _found_in(names, table):
    """Nombres (tal cual entraron) presentes en `table` (set normalizado), únicos."""
    seen = set()
    out = []
    for n in names:
        k = _norm(n)
        if k in table and k not in seen:
            seen.add(k)
            out.append(n)
    return out


GC_FAST_MANA = _mkset(GAME_CHANGERS_BY_CATEGORY["fast_mana"])
_GC_CATEGORY = {_norm(n): k for k, ns in GAME_CHANGERS_BY_CATEGORY.items() for n in ns}
_LEGALITY = {_norm(k): v for k, v in LEGALITY_OVERRIDES.items()}


def gc_category(name):
    """Categoría oficial del Game Changer (o None)."""
    return _GC_CATEGORY.get(_norm(name))


def legality_override(name):
    """'legal' / 'banned' si el anuncio oficial cambió su estado; si no, None."""
    return _LEGALITY.get(_norm(name))


def bracket_hint(gc_count):
    """Estimación GRUESA sólo por cantidad de Game Changers (compatibilidad); la
    estimación real es estimate_bracket(names)."""
    if gc_count == 0:
        return 2, _LABELS[2]
    if gc_count <= 3:
        return 3, _LABELS[3]
    if gc_count <= 6:
        return 4, _LABELS[4]
    return 5, _LABELS[5]


def two_card_combos(names):
    """Combos de DOS cartas completos en el mazo (base curada de combos.py)."""
    try:
        import combos
    except Exception:  # noqa: BLE001
        return []
    try:
        found = combos.detect(list(names)).get("included") or []
    except Exception:  # noqa: BLE001
        return []
    return [c for c in found if len(c.get("cards") or ()) == 2]


def scan(names):
    """Detecta qué pilares del sistema de brackets están presentes en `names`."""
    gcs = find_in(names)
    return {
        "game_changers": gcs,
        "gc_fast_mana": [n for n in gcs if _norm(n) in GC_FAST_MANA],
        "mass_land_denial": _found_in(names, MASS_LAND_DENIAL),
        "extra_turns": _found_in(names, EXTRA_TURNS),
        "tutors": _found_in(names, TUTORS),
        "fast_mana": _found_in(names, FAST_MANA),
        "two_card_combos": [" + ".join(c["cards"]) for c in two_card_combos(names)],
    }


_LABELS = {
    1: "Exhibition",
    2: "Battlecruiser",
    3: "Clash",
    4: "High-Power",
    5: "Unlimited",
}


def estimate_bracket(names):
    """Bracket MÍNIMO cuyas expectativas cumple el mazo (reglas del 2026-12-14):

    - 1 Exhibition / 2 Battlecruiser: sin Game Changers, sin intención de más de un
      turno extra, sin combos de dos cartas, sin negación masiva de tierras. (1 se
      distingue por tema, no por cartas: se estima 2.)
    - 3 Clash: hasta 3 Game Changers, ninguno de "Permanent Fast Mana", sin combos de
      dos cartas, sin más de un turno extra, sin negación masiva de tierras.
    - 4 High-Power: hasta 6 Game Changers (hasta 3 de maná rápido permanente), sin
      negación masiva de tierras.
    - 5 Unlimited: sin restricciones.

    Devuelve (bracket:int, label:str, info:dict) con las cartas que dispararon cada
    señal y los motivos legibles."""
    s = scan(names)
    n_gc = len(s["game_changers"])
    n_gfm = len(s["gc_fast_mana"])
    n_mld = len(s["mass_land_denial"])
    n_turns = len(s["extra_turns"])
    n_tutors = len(s["tutors"])
    n_combo = len(s["two_card_combos"])

    why5, why4, why3 = [], [], []
    if n_mld:
        why5.append("negación masiva de tierras (" + ", ".join(s["mass_land_denial"]) + ")")
    if n_gc > 6:
        why5.append(f"{n_gc} Game Changers (más de 6)")
    if n_gfm > 3:
        why5.append(f"{n_gfm} Game Changers de maná rápido (más de 3)")
    if n_gc > 3:
        why4.append(f"{n_gc} Game Changers (más de 3)")
    if n_gfm:
        why4.append("Game Changers de maná rápido permanente (" + ", ".join(s["gc_fast_mana"]) + ")")
    if n_combo:
        why4.append("combos de dos cartas (" + "; ".join(s["two_card_combos"]) + ")")
    if n_turns > 1:
        why4.append(f"{n_turns} cartas de turno extra (intención de más de un turno extra)")
    if n_gc:
        why3.append(f"{n_gc} Game Changer" + ("s" if n_gc > 1 else ""))

    reasons = []
    if why5:
        bracket = 5
        reasons.append("Unlimited por: " + ", ".join(why5) + ".")
    elif why4:
        bracket = 4
        reasons.append("High-Power por: " + ", ".join(why4) + ".")
    elif why3:
        bracket = 3
        reasons.append("Clash por: " + ", ".join(why3) + ".")
    else:
        bracket = 2
        reasons.append("Sin Game Changers, combos de dos cartas, turnos extra encadenados ni "
                       "negación masiva de tierras: Battlecruiser (o Exhibition si es temático).")

    # matices informativos (no cambian el bracket)
    if n_turns == 1 and bracket <= 3:
        reasons.append("Tiene una carta de turno extra (permitido: no hay intención de más de uno).")
    if n_tutors and bracket <= 3:
        reasons.append(f"Tiene {n_tutors} tutor" + ("es" if n_tutors > 1 else "") +
                       " fuera de la lista de Game Changers (no sube el bracket).")

    label = _LABELS[bracket]
    info = {
        "counts": {"game_changers": n_gc, "gc_fast_mana": n_gfm, "mass_land_denial": n_mld,
                   "extra_turns": n_turns, "tutors": n_tutors, "two_card_combos": n_combo,
                   "fast_mana": len(s["fast_mana"])},
        "found": s,
        "reasons": reasons,
        "rules_date": RULES_DATE,
    }
    return bracket, label, info
