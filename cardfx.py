"""Efectos por LÍNEA de oráculo que el parser genérico (cardsdb) no cubre.

Cada módulo `fx_*.py` registra manejadores para líneas concretas de oráculo:

    from cardfx import line, pattern

    @line("whenever a rat dies, put a +1/+1 counter on each cat you control.")
    def _hungry_lynx_rats(card, data, text, m):
        ...                      # modifica `card` (triggers, on_etb, static…)

`line(...)` compara contra la línea normalizada (minúsculas, el nombre propio de
la carta -> "~", espacios colapsados, comillas rectas). `pattern(rx)` hace
`re.fullmatch` sobre esa misma línea normalizada y pasa el match como `m`.

`apply(card, data)` corre al final de `cardsdb.build_card_from_data`, después
del parser genérico: el manejador puede completar o REEMPLAZAR lo que el
genérico armó para esa línea. Un manejador que falla deja la carta como estaba
(nunca rompe la carga de un mazo).
"""
from __future__ import annotations

import glob
import importlib
import os
import re

_EXACT: dict = {}
_REGEX: list = []
_LOADED = False

# módulos de efectos (fx_*.py junto a este archivo). La lista explícita mantiene
# el orden estable; los que aparezcan por glob se suman al final.
_MODULES = ["fx_a", "fx_b", "fx_c", "fx_d", "fx_e", "fx_f", "fx_g", "fx_h"]


def norm(text: str, name: str = "") -> str:
    """Línea normalizada para comparar contra los registros."""
    t = (text or "").strip().lower()
    t = t.replace("’", "'").replace("“", '"').replace("”", '"')
    if name:
        import cardsdb
        for n in sorted(cardsdb._self_names(name), key=len, reverse=True):
            if n and len(n) >= 3:
                t = re.sub(r"(?<![\w])" + re.escape(n) + r"(?![\w])", "~", t)
    return re.sub(r"\s+", " ", t)


def line(*texts):
    """Registra un manejador para una o más líneas exactas (ya normalizadas)."""
    def deco(fn):
        for t in texts:
            _EXACT[norm(t)] = fn
        return fn
    return deco


def pattern(rx, flags=0):
    """Registra un manejador por regex (fullmatch sobre la línea normalizada)."""
    def deco(fn):
        _REGEX.append((re.compile(rx, flags), fn))
        return fn
    return deco


def _load():
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    here = os.path.dirname(os.path.abspath(__file__))
    mods = list(_MODULES)
    for p in sorted(glob.glob(os.path.join(here, "fx_*.py"))):
        m = os.path.splitext(os.path.basename(p))[0]
        if m not in mods:
            mods.append(m)
    for m in mods:
        if os.path.exists(os.path.join(here, m + ".py")):
            importlib.import_module(m)


def lookup(text: str, name: str = ""):
    """(fn, match) del manejador para esa línea, o (None, None)."""
    _load()
    t = norm(text, name)
    fn = _EXACT.get(t)
    if fn is not None:
        return fn, None
    for rx, f in _REGEX:
        m = rx.fullmatch(t)
        if m:
            return f, m
    return None, None


def apply(card, data: dict):
    """Aplica a `card` los manejadores de cada línea de su oráculo."""
    import cardsdb
    _load()
    text = data.get("oracle_text") or ""
    if not text and data.get("card_faces"):
        text = (data["card_faces"][0] or {}).get("oracle_text") or ""
    lines = cardsdb._ability_lines(cardsdb._strip_reminder(text))
    # ¿tiene habilidades impresas? ("creatures with no abilities": Ruxa, Muraganda Petroglyphs)
    card.printed_abilities = bool(lines)
    if not (_EXACT or _REGEX):
        return card
    name = data.get("name") or getattr(card, "name", "") or ""
    for ln in lines:
        fn, m = lookup(ln, name)
        if fn is None:
            continue
        try:
            fn(card, data, ln, m)
        except Exception:  # noqa: BLE001 - un efecto roto no tumba el mazo
            if os.environ.get("CARDFX_STRICT"):
                raise
    return card
