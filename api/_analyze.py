"""Análisis de un mazo Commander: fortalezas, debilidades, sinergias (heurístico
sobre datos de Scryfall) + combos reales vía Commander Spellbook.

Todo es APROXIMADO: las etiquetas de rol se deducen del oracle text (inglés). Los
combos por nombre sí son exactos porque los da Commander Spellbook. La llamada
externa se aísla: si falla, el resto del análisis igual se devuelve.
"""
import json
import math
import re
import urllib.request

_UA = "mtg-commander-sim/1.0 (https://github.com/Gaboarias/mtg-commander-sim)"
_CS_ENDPOINT = "https://backend.commanderspellbook.com/find-my-combos"

_COLORS = ("W", "U", "B", "R", "G")
_COLOR_ES = {"W": "blanco", "U": "azul", "B": "negro", "R": "rojo", "G": "verde"}


# --------------------------------------------------------------------------- #
# Clasificación de una carta (rol) a partir de su dict de Scryfall
# --------------------------------------------------------------------------- #

def _oracle(card):
    return re.sub(r"\s+", " ", (card.get("oracle_text") or "").lower())


def _roles(card):
    """Conjunto de roles aproximados de una carta (dict tipo Scryfall)."""
    tl = (card.get("type_line") or "").lower()
    if not tl and card.get("card_faces"):
        tl = (card["card_faces"][0].get("type_line") or "").lower()
    ot = _oracle(card)
    r = set()
    # tierra = la CARA FRONTAL es tierra. Las de doble cara con reverso tierra
    # (Legion's Landing, Search for Azcanta, MDFC hechizo // tierra) se juegan
    # como hechizo: antes contaban como tierras e inflaban el conteo.
    front = tl.split("//")[0]
    is_land = bool(re.search(r"\bland\b", front))
    if is_land:
        r.add("land")
    if "creature" in tl:
        r.add("creature")
    if "planeswalker" in tl:
        r.add("planeswalker")
    if "artifact" in tl:
        r.add("artifact")
    if "enchantment" in tl:
        r.add("enchantment")
    if "instant" in tl or "sorcery" in tl:
        r.add("spell")

    # ramp (no tierras): produce maná extra o busca tierras
    if not is_land and (re.search(r"\badd \{", ot)
                        or re.search(r"search your library for .{0,30}land", ot)
                        or "produced_mana" in card and "artifact" in tl and card.get("produced_mana")):
        r.add("ramp")
    # robo / ventaja de cartas
    if re.search(r"draw (a|one|two|three|four|\d+) cards?", ot):
        r.add("draw")
    # remoción puntual (dirigida)
    if (re.search(r"(destroy|exile) target", ot)
            or re.search(r"deals? \d+ damage to (target|any target)", ot)
            or re.search(r"return target .{0,30}(hand|owner)", ot)):
        r.add("removal")
    # barrida
    if (re.search(r"destroy all|exile all|destroy each", ot)
            or re.search(r"all creatures get -\d", ot)
            or re.search(r"deals? \d+ damage to each creature", ot)
            or re.search(r"each player sacrifices", ot)):
        r.add("wipe")
    # contramagia
    if re.search(r"counter target", ot):
        r.add("counter")
    # protección
    if re.search(r"hexproof|indestructible|protection from|can'?t be countered"
                 r"|shroud|phase out|ward", ot):
        r.add("protection")
    # recursión / cementerio
    if "from your graveyard" in ot or "from a graveyard" in ot:
        r.add("recursion")
    # tutores (no de tierra)
    if re.search(r"search your library for a", ot) and "land" not in ot[:120]:
        r.add("tutor")
    return r, is_land


_THEMES = [
    ("tokens", "Fichas / go-wide",
     lambda ot, tl: ("token" in ot and "create" in ot)
     or "creatures you control get" in ot),
    ("counters", "Contadores +1/+1",
     lambda ot, tl: "+1/+1 counter" in ot),
    ("graveyard", "Cementerio / recursión",
     lambda ot, tl: "from your graveyard" in ot or "mill" in ot
     or "into your graveyard" in ot),
    ("sacrifice", "Sacrificio / aristócratas",
     lambda ot, tl: "sacrifice a" in ot or "whenever a creature you control dies" in ot
     or ", sacrifice" in ot),
    ("spellslinger", "Spellslinger (instantáneos/conjuros)",
     lambda ot, tl: "instant or sorcery" in ot
     or "whenever you cast an instant or sorcery" in ot),
    ("lifegain", "Ganancia de vida",
     lambda ot, tl: "gain life" in ot or "whenever you gain life" in ot),
    ("artifacts", "Artefactos importan",
     lambda ot, tl: "artifact" in ot and ("metalcraft" in ot or "affinity" in ot
     or "artifacts you control" in ot or "whenever an artifact" in ot)),
    ("landfall", "Landfall / tierras",
     lambda ot, tl: "landfall" in ot or "whenever a land enters" in ot
     or "whenever a land you control enters" in ot),
    ("blink", "Parpadeo / ETB",
     lambda ot, tl: "exile" in ot and "return" in ot and "battlefield" in ot
     and ("enters the battlefield" in ot or "you may" in ot)),
]


# --------------------------------------------------------------------------- #
# Maná: demanda de color (pips) y fuentes
# --------------------------------------------------------------------------- #

def _pips(mana_cost):
    out = {c: 0 for c in _COLORS}
    for sym in re.findall(r"\{([^}]+)\}", mana_cost or ""):
        s = sym.upper()
        for c in _COLORS:
            if c in s:
                out[c] += 1
    return out


# --------------------------------------------------------------------------- #
# Análisis heurístico
# --------------------------------------------------------------------------- #

def analyze(entries, commander_name=None):
    """entries: lista de (qty, name, card_dict|None). Devuelve el reporte."""
    total = lands = 0
    roles = {k: 0 for k in ("ramp", "draw", "removal", "wipe", "counter",
                            "protection", "recursion", "tutor")}
    counts = {k: 0 for k in ("creature", "artifact", "enchantment",
                             "planeswalker", "spell")}
    curve = {str(i): 0 for i in range(8)}   # 0..7 (7 = 7+)
    curve["7"] = 0
    demand = {c: 0 for c in _COLORS}
    sources = {c: 0 for c in _COLORS}
    theme_hits = {k: [] for k, _l, _f in _THEMES}
    cmc_sum = nonland = 0
    unknown = 0

    for qty, name, card in entries:
        total += qty
        if card is None:
            unknown += qty
            continue
        r, is_land = _roles(card)
        tl = (card.get("type_line") or "").lower()
        ot = _oracle(card)

        if is_land:
            lands += qty
            for c, n in _pips_from_produced(card).items():
                sources[c] += qty if n else 0
        else:
            cmc = int(card.get("cmc") or 0)
            curve[str(min(cmc, 7))] += qty
            cmc_sum += cmc * qty
            nonland += qty
            for c, n in _pips(card.get("mana_cost")).items():
                demand[c] += n * qty
            # rocas/dorks que producen color -> fuentes también
            for c, n in _pips_from_produced(card).items():
                sources[c] += qty if n else 0

        for k in roles:
            if k in r:
                roles[k] += qty
        for k in counts:
            if k in r:
                counts[k] += qty
        for key, _lbl, fn in _THEMES:
            try:
                if fn(ot, tl):
                    theme_hits[key].append(card.get("name") or name)
            except Exception:  # noqa: BLE001
                pass

    avg_cmc = round(cmc_sum / nonland, 2) if nonland else 0.0
    ramp_eff = lands + roles["ramp"]     # "fuentes de maná" efectivas aprox

    themes = [{"key": k, "label": lbl, "count": len(theme_hits[k]),
               "cards": sorted(set(theme_hits[k]))[:12]}
              for k, lbl, _f in _THEMES if len(theme_hits[k]) >= 5]
    themes.sort(key=lambda t: t["count"], reverse=True)

    strengths, weaknesses = _judge(total, lands, ramp_eff, roles, counts,
                                   avg_cmc, curve, demand, sources, themes)
    owned = {_norm(n) for _q, n, _c in entries}
    if commander_name:
        owned.add(_norm(commander_name))
    recommendations = _recommend(lands, roles, counts, avg_cmc, demand, sources, owned)
    consistency = _consistency(total, lands, roles, avg_cmc)
    cuts = _cut_candidates(entries, commander_name, lands)

    return {
        "commander": commander_name,
        "total": total,
        "unknown": unknown,
        "counts": {**counts, "land": lands},
        "roles": roles,
        "curve": curve,
        "avg_cmc": avg_cmc,
        "mana": {"demand": demand, "sources": sources},
        "themes": themes,
        "strengths": strengths,
        "weaknesses": weaknesses,
        "recommendations": recommendations,
        "consistency": consistency,
        "cuts": cuts,
    }


def _cut_candidates(entries, commander_name, lands):
    """Cartas 'flojas' que conviene sacar para hacerle lugar a las mejoras. Puntúa
    cada no-tierra: sin rol ni tema y/o CMC alto => mejor candidata a cortar."""
    cmd = _norm(commander_name) if commander_name else None
    scored = []
    for _qty, name, card in entries:
        if card is None or _norm(name) == cmd:
            continue
        tl = (card.get("type_line") or "").lower()
        if "land" in tl:
            continue
        roles, _il = _roles(card)
        themes = _card_themes(card)
        useful = bool(roles & set(_ROLE_ES)) or bool(themes)
        cmc = int(card.get("cmc") or 0)
        cut = (0 if useful else 3) + (2 if cmc >= 6 else 1 if cmc >= 5 else 0)
        if "creature" in tl and not useful and cmc <= 3:
            cut += 1                       # criatura vanilla chica: fácil de cortar
        if cut >= 3:
            why = []
            if not useful:
                why.append("no cubre rol ni tema del mazo")
            if cmc >= 5:
                why.append(f"CMC alto ({cmc})")
            scored.append({"name": card.get("name") or name, "cmc": cmc,
                           "_cut": cut, "reason": ", ".join(why) or "aporte bajo"})
    scored.sort(key=lambda x: (x["_cut"], x["cmc"]), reverse=True)
    return [{"name": s["name"], "cmc": s["cmc"], "reason": s["reason"]}
            for s in scored[:8]]


def _pips_from_produced(card):
    out = {c: 0 for c in _COLORS}
    for c in (card.get("produced_mana") or []):
        if c in out:
            out[c] = 1
    return out


def _judge(total, lands, ramp_eff, roles, counts, avg_cmc, curve,
           demand, sources, themes):
    """Reglas sobre líneas base de Commander (100 cartas)."""
    S, W = [], []

    # tamaño del mazo: si no son ~100 cartas, los consejos por cantidad no aplican
    if total > 101 or total < 90:
        W.append(f"El mazo tiene {total} cartas (Commander lleva 100 con el comandante). "
                 "Revisá la lista: puede haber cantidades duplicadas o una sección "
                 "(sideboard/maybeboard) mezclada.")
    # --- base de maná ---
    if total > 101:
        pass                     # conteo de tierras sin sentido con la lista inflada
    elif lands < 33:
        W.append(f"Pocas tierras ({lands}). En Commander se apunta a ~36–38; "
                 "podés trabarte de maná.")
    elif lands > 42:
        W.append(f"Demasiadas tierras ({lands}); vas a inundarte. Bajá a ~37 y "
                 "sumá hechizos.")
    else:
        S.append(f"Base de maná sana ({lands} tierras).")

    if roles["ramp"] < 8:
        W.append(f"Poco ramp ({roles['ramp']}). Con ~10 acelerás y jugás el "
                 "comandante antes.")
    elif roles["ramp"] >= 10:
        S.append(f"Buen ramp ({roles['ramp']}): arranque rápido.")

    # --- cartas / robo ---
    if roles["draw"] < 8:
        W.append(f"Poco robo ({roles['draw']}). Sin motores de cartas te quedás "
                 "sin recursos a media partida.")
    elif roles["draw"] >= 10:
        S.append(f"Buen motor de cartas ({roles['draw']} fuentes de robo).")

    # --- interacción ---
    if roles["removal"] < 5:
        W.append(f"Poca remoción puntual ({roles['removal']}). Te cuesta "
                 "responder a amenazas rivales.")
    elif roles["removal"] >= 8:
        S.append(f"Mucha interacción ({roles['removal']} remociones).")

    if roles["wipe"] == 0:
        W.append("Sin barridas: te ganan por acumulación (go-wide).")
    elif roles["wipe"] >= 2:
        S.append(f"{roles['wipe']} barridas para reiniciar el tablero.")

    if roles["counter"] >= 4:
        S.append(f"{roles['counter']} counters: podés proteger tu plan y frenar el rival.")

    # --- curva ---
    if avg_cmc >= 3.6:
        W.append(f"Curva alta (CMC promedio {avg_cmc}). Riesgo de manos lentas; "
                 "sumá caídas baratas o más ramp.")
    elif avg_cmc and avg_cmc <= 2.8:
        S.append(f"Curva baja y ágil (CMC promedio {avg_cmc}).")
    top = curve.get("6", 0) + curve.get("7", 0)
    if top >= 12:
        W.append(f"{top} cartas de CMC 6+: cima pesada, difícil de desplegar.")

    # --- vulnerabilidad a barridas ---
    if counts["creature"] >= 28 and roles["protection"] < 3:
        W.append(f"Muchas criaturas ({counts['creature']}) y poca protección: "
                 "una barrida rival te desarma.")

    # --- balance de color ---
    active = [c for c in _COLORS if demand[c] > 0]
    for c in active:
        need = demand[c]
        have = sources[c]
        if need >= 8 and have < max(5, need // 3):
            W.append(f"Base de maná floja para {_COLOR_ES[c]}: mucha demanda "
                     f"({need} símbolos) y pocas fuentes ({have}).")

    # --- consistencia por tutores ---
    if roles["tutor"] >= 4:
        S.append(f"Consistente: {roles['tutor']} tutores para buscar tus piezas.")

    # --- temas ---
    if themes:
        t = themes[0]
        S.append(f"Tema marcado: {t['label']} ({t['count']} cartas) — hay sinergia "
                 "para explotar.")

    if not S:
        S.append("Mazo equilibrado sin picos claros.")
    if not W:
        W.append("No se detectaron debilidades estructurales obvias. ¡Buen mazo!")
    return S, W


# --------------------------------------------------------------------------- #
# Recomendaciones (qué sumar/cortar) y consistencia
# --------------------------------------------------------------------------- #

# staples curados por rol (autocontenido, sin depender de EDHREC)
_STAPLES = {
    "ramp": ["Sol Ring", "Arcane Signet", "Cultivate", "Kodama's Reach", "Fellwar Stone"],
    "draw": ["Rhystic Study", "Phyrexian Arena", "Night's Whisper", "Guardian Project"],
    "removal": ["Swords to Plowshares", "Beast Within", "Generous Gift", "Chaos Warp", "Go for the Throat"],
    "wipe": ["Blasphemous Act", "Damnation", "Wrath of God", "Toxic Deluge"],
    "protection": ["Heroic Intervention", "Teferi's Protection", "Flawless Maneuver"],
}
_FIX = {
    "W": "Plains, duales blancas, Command Tower, fetchlands",
    "U": "Island, duales azules, Command Tower, fetchlands",
    "B": "Swamp, duales negras, Command Tower, fetchlands",
    "R": "Mountain, duales rojas, Command Tower, fetchlands",
    "G": "Forest, duales verdes, Command Tower, fetchlands",
}


def _staples(role, owned):
    """Staples del rol que el deck NO tiene todavía (para no recomendar lo puesto)."""
    return [s for s in _STAPLES[role] if _norm(s) not in (owned or set())][:5]


def _recommend(lands, roles, counts, avg_cmc, demand, sources, owned=None):
    """Sugerencias ACCIONABLES. Devuelve [{text, cards:[nombre...]}]; los precios se
    inyectan después (capa de API, que tiene Scryfall). `owned`: nombres normalizados
    ya en el deck (para no sugerir lo que ya tenés)."""
    owned = owned or set()
    recs = []

    def rec(text, cards=None):
        recs.append({"text": text, "cards": cards or []})

    def tip(base, role):
        recs.append({"text": base, "cards": _staples(role, owned)})

    if lands < 36:
        rec(f"Sumá {36 - lands} tierras (apuntá a ~36–38) para no trabarte.")
    elif 40 < lands <= 60:
        rec(f"Bajá ~{lands - 38} tierras y meté hechizos: te vas a inundar.")
    if roles["ramp"] < 10:
        tip(f"Sumá ~{10 - roles['ramp']} piezas de ramp", "ramp")
    if roles["draw"] < 10:
        tip("Sumá motores de robo", "draw")
    if roles["removal"] < 8:
        tip("Sumá remoción puntual", "removal")
    if roles["wipe"] == 0:
        tip("Meté 1–2 barridas", "wipe")
    if counts["creature"] >= 28 and roles["protection"] < 3:
        tip("Protegé tu tablero de barridas", "protection")
    for c in _COLORS:
        if demand[c] >= 8 and sources[c] < max(5, demand[c] // 3):
            rec(f"Reforzá fuentes de {_COLOR_ES[c]} ({_FIX[c]}).")
    if not recs:
        rec("El mazo está bien balanceado; afiná según tu meta local.")
    return recs


def _consistency(total, lands, roles, avg_cmc):
    """Prob. de una mano inicial jugable (2–5 tierras en 7) + score 0–100.
    Hipergeométrico exacto con math.comb (stdlib)."""
    n = total or 100
    hand = min(7, n)
    prob = 0.0
    if 0 < lands <= n:
        denom = math.comb(n, hand)
        for k in range(2, 6):                       # 2..5 tierras = mano jugable
            if 0 <= k <= lands and 0 <= hand - k <= n - lands:
                prob += math.comb(lands, k) * math.comb(n - lands, hand - k) / denom
    prob = round(prob, 3)

    score = prob * 55                                # peso principal: base de maná
    score += min(roles["ramp"], 10) / 10 * 20        # ramp
    score += min(roles["tutor"], 6) / 6 * 10         # tutores
    score += max(0.0, (3.6 - avg_cmc)) / 1.6 * 15    # curva baja ayuda
    score = max(0, min(100, round(score)))
    return {"land_prob": prob, "score": score}


# --------------------------------------------------------------------------- #
# Sugerencia: ¿en qué deck me sirve una carta?
# --------------------------------------------------------------------------- #

_ROLE_ES = {"ramp": "ramp", "draw": "robo", "removal": "remoción",
            "wipe": "barridas", "counter": "counters", "protection": "protección",
            "recursion": "recursión", "tutor": "tutores"}


def _needs(report):
    """Roles que a un deck le FALTAN, según su reporte de analyze()."""
    roles = report["roles"]
    counts = report["counts"]
    need = set()
    if roles["ramp"] < 10:
        need.add("ramp")
    if roles["draw"] < 10:
        need.add("draw")
    if roles["removal"] < 8:
        need.add("removal")
    if roles["wipe"] == 0:
        need.add("wipe")
    if counts.get("creature", 0) >= 28 and roles["protection"] < 3:
        need.add("protection")
    return need


def _ci_str(colors):
    """Colores WUBRG como texto legible ('incolora' si no hay)."""
    order = ["W", "U", "B", "R", "G"]
    cs = [c for c in order if c in set(colors or [])]
    return "".join(cs) if cs else "incolora"


def _card_themes(craw):
    """Temas (tokens, counters, sacrifice, …) que toca una carta, por su oracle."""
    if not craw:
        return set()
    ot = _oracle(craw)
    tl = (craw.get("type_line") or "").lower()
    return {k for k, _lbl, f in _THEMES if f(ot, tl)}


# umbral "ideal" por rol (para explicar el hueco que cubre)
_ROLE_THRESH = {"ramp": 10, "draw": 10, "removal": 8, "wipe": 1, "protection": 3}

# cartas incoloras siempre legales (se pueden sumar sin importar la identidad)
_COLORLESS_OK = {"sol ring", "arcane signet", "fellwar stone", "command tower"}


def build_test_deck(parsed, cache, cmd, combos, target=99):
    """Arma un DECK DE PRUEBA sumando las recomendaciones de combos y de mejora
    sobre el mazo recibido. Devuelve {ok, text, commander, added_combos,
    added_upgrades, cut, deck_size, note}.

    - combos: completa las piezas que FALTAN (1 carta) de los combos 'casi' que están
      en color (de find_combos()['almost']).
    - mejora: suma staples por rol (ramp/draw/removal/wipe/protección) que el mazo no
      tiene, en color.
    - si se pasa de `target` cartas, corta las más flojas (_cut_candidates), nunca el
      comandante ni lo recién sumado.
    """
    if not cmd:
        return {"ok": False, "reason": "Falta el comandante para armar el mazo de prueba."}

    def craw(name):
        return cache.get(_norm(name))

    # identidad: la del comandante, o la unión de las cartas si no se resolvió
    ident = set((craw(cmd) or {}).get("color_identity") or [])
    if not ident:
        for _q, n in parsed["cards"]:
            ident |= set((craw(n) or {}).get("color_identity") or [])

    owned = {_norm(n) for _q, n in parsed["cards"]}
    owned.add(_norm(cmd))

    def in_color_addable(name):
        k = _norm(name)
        if k in owned:
            return False
        if k in _COLORLESS_OK:
            return True
        c = craw(name)
        if not c:
            return False                       # sin datos: no arriesgar off-color
        return set(c.get("color_identity") or []) <= ident

    # 1) completar combos 'casi' (la carta que falta), en color
    added_combos, seen = [], set()
    for a in (combos or {}).get("almost", []):
        for miss in a.get("missing", []):
            k = _norm(miss)
            if k in seen or not in_color_addable(miss):
                continue
            seen.add(k)
            owned.add(k)
            added_combos.append({"name": miss, "combo": a.get("name") or a.get("desc") or "combo"})
            if len(added_combos) >= 6:
                break
        if len(added_combos) >= 6:
            break

    # 2) mejoras: staples por rol que falten, en color
    added_upg = []
    for role in ("ramp", "draw", "removal", "wipe", "protection"):
        for s in _STAPLES[role]:
            if len(added_upg) >= 10:
                break
            if in_color_addable(s):
                owned.add(_norm(s))
                added_upg.append({"name": s, "role": _ROLE_ES.get(role, role)})
        if len(added_upg) >= 10:
            break

    add_names = [c["name"] for c in added_combos] + [u["name"] for u in added_upg]

    # 3) armar la lista: cartas actuales (menos el comandante) + lo nuevo
    cmd_norm = _norm(cmd)
    base = [(q, n) for q, n in parsed["cards"] if _norm(n) != cmd_norm]
    base_names = {_norm(n) for _q, n in base}
    new_rows = [(1, n) for n in add_names if _norm(n) not in base_names]

    # 4) recortar si nos pasamos de `target` (sin tocar comandante ni lo sumado)
    cut = []
    total = sum(q for q, _n in base) + len(new_rows)
    if total > target:
        protected = {_norm(n) for _q, n in new_rows}
        entries = [(q, n, craw(n)) for q, n in base]
        cands = [c for c in _cut_candidates(entries, cmd, 0)
                 if _norm(c["name"]) not in protected]
        need = total - target
        to_cut = {_norm(c["name"]) for c in cands[:need]}
        cut = [c["name"] for c in cands[:need]]
        base = [(q, n) for q, n in base if _norm(n) not in to_cut]

    # 5) decklist de texto
    lines = ["Commander", f"1 {cmd}", "", "Deck"]
    for q, n in base:
        lines.append(f"{q} {n}")
    for q, n in new_rows:
        lines.append(f"{q} {n}")
    deck_size = 1 + sum(q for q, _n in base) + len(new_rows)

    note = (f"Sumé {len(added_combos)} pieza(s) de combo y {len(added_upg)} mejora(s)."
            + (f" Corté {len(cut)} carta(s) flojas para hacer lugar." if cut else "")
            + (" (Instalá/sincronizá Scryfall para recomendaciones en color más finas.)"
               if not cache else ""))

    return {"ok": True, "text": "\n".join(lines) + "\n",
            "commander": cmd, "identity": _ci_str(ident),
            "added_combos": added_combos, "added_upgrades": added_upg,
            "cut": cut, "deck_size": deck_size, "note": note}


def suggest_decks(card_name, decks, cache):
    """¿En cuáles de `decks` sirve `card_name`, y CUÁNTO aporta? Puro y testeable:
    la resolución de Scryfall se hace afuera y se pasa en `cache` {nombre_norm: dict}.
    `decks`: [{"name", "parsed": {commander, cards:[(qty,name)]}}].
    Cada deck vuelve con: in_color, fills, reasons[], impact (1–5), adds (bool)."""
    craw = cache.get(_norm(card_name))
    all_roles, _ = _roles(craw) if craw else (set(), False)
    need_roles = all_roles & set(_ROLE_ES)            # roles “de necesidad”
    card_colors = set((craw or {}).get("color_identity") or [])
    card_themes = _card_themes(craw)
    resolved = craw is not None

    out = []
    for d in decks:
        parsed = d["parsed"]
        # identidad del deck = la del comandante; si no, unión de las cartas
        ident = set()
        cmd = parsed.get("commander")
        cmd_raw = cache.get(_norm(cmd)) if cmd else None
        if cmd_raw:
            ident = set(cmd_raw.get("color_identity") or [])
        if not ident:
            for _q, cn in parsed["cards"]:
                r = cache.get(_norm(cn))
                if r:
                    ident |= set(r.get("color_identity") or [])
        in_color = card_colors <= ident

        entries = [(q, cn, cache.get(_norm(cn))) for q, cn in parsed["cards"]]
        report = analyze(entries, cmd)
        fills = sorted(need_roles & _needs(report))
        deck_theme_keys = {t["key"] for t in report.get("themes", [])}
        theme_hits = card_themes & deck_theme_keys

        reasons = []
        if not resolved:
            reasons.append("No encontramos la carta (revisá el nombre); análisis limitado.")

        if not in_color:
            reasons.append(
                f"Fuera de la identidad de color del mazo: la carta es {_ci_str(card_colors)} "
                f"y el mazo es {_ci_str(ident)}. No es legal en él.")
            impact = 1
        else:
            reasons.append(
                f"En color: {_ci_str(card_colors)} entra en la identidad {_ci_str(ident)} del mazo.")
            for role in fills:
                have = report["roles"].get(role, 0)
                reasons.append(
                    f"Cubre un hueco de {_ROLE_ES[role]}: el mazo tiene {have}, "
                    f"conviene ~{_ROLE_THRESH.get(role, 8)}+.")
            for k in sorted(theme_hits):
                lbl = next((t["label"] for t in report["themes"] if t["key"] == k), k)
                reasons.append(f"Refuerza el tema «{lbl}» del mazo.")
            impact = 2 + min(2, len(fills)) + (1 if theme_hits else 0)
            impact = min(5, impact)
            if not fills and not theme_hits:
                reasons.append(
                    "Encaja en color pero el mazo ya está cubierto en esos roles: "
                    "aporte marginal, entra solo si querés esta carta puntual.")

        adds = in_color and impact >= 3
        if not in_color:
            verdict = "Fuera de color"
        elif fills or theme_hits:
            parts = [_ROLE_ES[f] for f in fills] + [
                next((t["label"] for t in report["themes"] if t["key"] == k), k)
                for k in sorted(theme_hits)]
            verdict = "Aporta: " + ", ".join(parts)
        else:
            verdict = "Encaja en color (aporte marginal)"

        out.append({"name": d["name"], "in_color": in_color,
                    "fills": [_ROLE_ES[f] for f in fills],
                    "verdict": verdict, "score": impact,
                    "impact": impact, "adds": adds, "reasons": reasons})
    out.sort(key=lambda x: x["impact"], reverse=True)
    return {"card": card_name, "resolved": resolved,
            "roles": sorted(_ROLE_ES[r] for r in need_roles),
            "themes": sorted(card_themes),
            "colors": sorted(card_colors), "decks": out}


_THEME_LABELS = {k: lbl for k, lbl, _f in _THEMES}


def _can_command(craw):
    tl = (craw.get("type_line") or "").lower()
    return "legendary" in tl and ("creature" in tl or "planeswalker" in tl)


def _is_basic_land(craw):
    """Tierra básica (Plains/Island/Swamp/Mountain/Forest/Wastes o supertype Basic)."""
    tl = (craw.get("type_line") or "").lower()
    return "basic" in tl and "land" in tl


def build_from_pool(pool_names, cache, gc_cards=None, commander=None):
    """Asistente por pasos para armar un mazo desde el binder.

    - Sin `commander`: PASO 1 — devuelve los candidatos a comandante (legendarias
      criatura/planeswalker) con su identidad, cobertura y temas.
    - Con `commander`: PASO 2/3 — arma alrededor de ese comandante: afinidad de
      maná, temas con las cartas del pool que van con cada tema, análisis profundo,
      qué falta para ~99, bracket y game changers EN COLOR para subir.
    `gc_cards`: {norm: craw} de los game changers (para su identidad de color)."""
    try:
        import gamechangers as gc
    except Exception:            # noqa: BLE001
        gc = None

    resolved = [(n, cache.get(_norm(n))) for n in (pool_names or [])]
    resolved = [(n, c) for n, c in resolved if c]
    if not resolved:
        return {"ok": False, "reason": "No pudimos resolver ninguna carta del binder."}

    # candidatos a comandante: legendaria criatura/planeswalker con más cobertura
    cands = []
    for n, c in resolved:
        if not _can_command(c):
            continue
        ident = set(c.get("color_identity") or [])
        cov = sum(1 for _n2, c2 in resolved
                  if set(c2.get("color_identity") or []) <= ident)
        themes = _card_themes(c)
        syn = sum(1 for _n2, c2 in resolved if _card_themes(c2) & themes)
        cands.append({"name": n, "identity": sorted(ident), "coverage": cov,
                      "score": cov + syn,
                      "themes": sorted(_THEME_LABELS[k] for k in themes if k in _THEME_LABELS)})
    cands.sort(key=lambda x: (x["score"], x["coverage"]), reverse=True)
    if not cands:
        return {"ok": False, "reason":
                "No hay ningún comandante legal (criatura o planeswalker legendaria) "
                "en el binder. Agregá al menos uno para armar el mazo."}

    # PASO 1: sin comandante elegido -> devolver la lista de candidatos
    if not commander:
        return {"ok": True, "step": "choose_commander",
                "pool_total": len(resolved),
                "candidates": [{"name": c["name"], "identity": c["identity"],
                                "coverage": c["coverage"], "themes": c["themes"]}
                               for c in cands[:12]]}

    # PASO 2/3: armar alrededor del comandante elegido
    chosen = next((c for c in cands if _norm(c["name"]) == _norm(commander)), None)
    if chosen is None:
        return {"ok": False, "reason":
                "Ese comandante no está en el binder o no es legal. Elegí uno de la lista."}
    ident = set(chosen["identity"])
    # las tierras básicas son un dado: no las contamos como cartas del pool
    usable = [(n, c) for n, c in resolved
              if n != chosen["name"] and not _is_basic_land(c)
              and set(c.get("color_identity") or []) <= ident]
    entries = [(1, n, c) for n, c in usable]
    report = analyze(entries, chosen["name"])

    # básicas obviadas: en vez de "sumá N tierras" sugerimos tierras ESPECIALES
    _recs, _land_note = [], False
    for r in report.get("recommendations", []):
        t = r.get("text", "")
        if ("apuntá a ~36" in t) or ("Bajá" in t and "tierras" in t):
            if not _land_note:
                _recs.append({"text":
                    "Asumí ~36 tierras (las básicas son un dado). Sumá tierras "
                    "ESPECIALES de fijado/rampeo: duales, fetch, Command Tower, "
                    "bounce lands, tierras que buscan (p. ej. Fabled Passage).",
                    "cards": []})
                _land_note = True
            continue
        _recs.append(r)
    report["recommendations"] = _recs

    # temas del mazo con las cartas del pool que van con cada tema (paso 2)
    theme_cards = []
    for t in report["themes"]:
        cards = [n for n, c in usable if t["key"] in _card_themes(c)]
        theme_cards.append({"key": t["key"], "label": t["label"],
                            "count": len(cards), "cards": sorted(cards)[:24]})

    # afinidad de maná: demanda de pips por color (del pool usable)
    demand = report["mana"]["demand"]
    affinity = sorted(({"color": c, "pips": demand[c]} for c in demand if demand[c] > 0),
                      key=lambda x: x["pips"], reverse=True)

    off_color = [n for n, c in resolved
                 if n != chosen["name"] and not _is_basic_land(c)
                 and not (set(c.get("color_identity") or []) <= ident)]

    have_norm = {_norm(n) for n, _c in resolved}
    gc_in_pool = [n for n, _c in resolved if gc and gc.is_game_changer(n)]
    gc_sugs = []
    if gc is not None:
        for raw in gc.GAME_CHANGERS_RAW:
            k = _norm(raw)
            if k in have_norm:
                continue
            gcc = (gc_cards or {}).get(k)
            gci = set((gcc or {}).get("color_identity") or []) if gcc else None
            if gci is not None and not (gci <= ident):
                continue          # sólo game changers que entran en tu identidad
            gc_sugs.append(raw)
    pool_names = [n for n, _c in resolved]
    if gc:
        est_b, est_lbl, binfo = gc.estimate_bracket(pool_names)
        bracket_reasons = binfo["reasons"]
        bracket_signals = binfo["found"]
    else:
        est_b, est_lbl = (2, "Battlecruiser")
        bracket_reasons, bracket_signals = [], {}
    if gc is not None:
        # primero las de identidad conocida dentro de tus colores; y si el mazo apunta a
        # Clash (3) o menos, sin las de maná rápido permanente (lo llevarían a High-Power)
        if est_b <= 3:
            gc_sugs = [x for x in gc_sugs if gc.gc_category(x) != "fast_mana"]
        gc_sugs.sort(key=lambda x: (gc_cards or {}).get(_norm(x)) is None)
    thr = {2: 1, 3: 4, 4: 7}
    nxt = None
    if est_b in thr:
        nxt = {"to_bracket": est_b + 1, "need": max(1, thr[est_b] - len(gc_in_pool))}

    return {
        "ok": True,
        "step": "built",
        "commander": {"name": chosen["name"], "identity": chosen["identity"],
                      "coverage": chosen["coverage"], "themes": chosen["themes"]},
        "alternates": [{"name": c["name"], "identity": c["identity"],
                        "coverage": c["coverage"]} for c in cands if c["name"] != chosen["name"]][:4],
        "affinity": affinity,
        "themes": theme_cards,
        "pool_total": len(resolved),
        "usable": len(usable),
        "usable_cards": [n for n, _c in usable],
        "off_color": off_color[:20],
        "deck_size": len(usable) + 1,
        "to_99": max(0, 99 - len(usable)),
        "report": report,
        "bracket": {"estimate": est_b, "label": est_lbl,
                    "game_changers": gc_in_pool, "next": nxt,
                    "reasons": bracket_reasons, "signals": bracket_signals,
                    "suggestions": gc_sugs[:12]},
    }


# --------------------------------------------------------------------------- #
# Commander Spellbook: combos reales por nombre
# --------------------------------------------------------------------------- #

def _names_from_uses(uses):
    out = []
    for u in uses or []:
        c = u.get("card") if isinstance(u, dict) else None
        if isinstance(c, dict):
            out.append(c.get("name"))
        elif isinstance(c, str):
            out.append(c)
        elif isinstance(u, dict) and u.get("name"):
            out.append(u["name"])
    return [n for n in out if n]


def _features(produces):
    out = []
    for p in produces or []:
        f = p.get("feature") if isinstance(p, dict) else None
        if isinstance(f, dict):
            out.append(f.get("name"))
        elif isinstance(p, dict) and p.get("name"):
            out.append(p["name"])
        elif isinstance(p, str):
            out.append(p)
    return [n for n in out if n]


def _variant(v, deck_norm):
    cards = _names_from_uses(v.get("uses"))
    feats = _features(v.get("produces"))
    missing = [c for c in cards if _norm(c) not in deck_norm]
    return {
        "id": str(v.get("id") or ""),
        "cards": cards,
        "produces": feats,
        "missing": missing,
    }


def _norm(name):
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def _cs_post(payload, timeout):
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        _CS_ENDPOINT, data=body, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": _UA,
                 "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _merge_combos(base, extra):
    """Suma combos de `extra` a `base` (included/almost) sin duplicar por conjunto
    de cartas. `base` manda (Commander Spellbook primero)."""
    def key(c):
        return frozenset(_norm(n) for n in c.get("cards", []))
    for bucket in ("included", "almost"):
        seen = {key(c) for c in base[bucket]}
        for c in extra.get(bucket, []):
            k = key(c)
            if k and k not in seen:
                base[bucket].append(c)
                seen.add(k)
    return base


def find_combos(commanders, main, timeout=25, identity=None):
    """Combos del mazo. Junta la base local curada (offline, siempre disponible)
    con Commander Spellbook (si responde). Devuelve {included, almost, error}.
    `identity`: set de colores del mazo (WUBRG) para filtrar los 'almost' locales.

    El detector local corre SIEMPRE, así proponemos combos aunque la API externa
    esté caída o bloqueada; el error de la externa se reporta pero no vacía todo."""
    try:
        import combos as _local_combos
        local = _local_combos.detect((commanders or []) + (main or []), identity)
    except Exception:  # noqa: BLE001
        local = {"included": [], "almost": []}

    cs = [c for c in commanders if c]
    mn = [n for n in main if n]
    payloads = [
        {"commanders": [{"card": c, "quantity": 1} for c in cs],
         "main": [{"card": n, "quantity": 1} for n in mn]},
        {"commanders": cs, "main": mn},
    ]
    data, last_err = None, None
    for payload in payloads:
        try:
            data = _cs_post(payload, timeout)
            break
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)

    if data is None:
        # sin API externa: devolvemos SOLO lo local (más el motivo del fallo)
        return {"included": local["included"][:40], "almost": local["almost"][:30],
                "error": last_err or "sin respuesta", "source": "local"}

    res = data.get("results", data) if isinstance(data, dict) else {}
    deck_norm = {_norm(c) for c in (commanders + main)}
    included = [_variant(v, deck_norm) for v in (res.get("included") or [])]
    almost = [_variant(v, deck_norm) for v in (res.get("almostIncluded") or [])]
    # solo los "casi" a los que les falta exactamente 1 carta (accionable)
    almost = [a for a in almost if len(a["missing"]) == 1]
    merged = _merge_combos({"included": included, "almost": almost}, local)
    return {"included": merged["included"][:40], "almost": merged["almost"][:30],
            "error": None, "source": "spellbook+local"}
