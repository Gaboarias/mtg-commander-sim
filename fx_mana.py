"""Efectos por línea de la reserva de maná flotante (regla 106.4 / 500.4).

El motor vacía la reserva al terminar cada paso y fase (`Game.empty_mana_pools`) y
expone ganchos genéricos que estas líneas usan:
  card.mana_keep(perm, unit) -> bool   "you don't lose unspent <color> mana …"
  card.mana_keep_all = True             "players don't lose unspent mana …"
  card.mana_lost_becomes = "C"          "if you would lose unspent mana, that mana becomes … instead"
"""
from __future__ import annotations

from cardfx import line, pattern  # noqa: F401

_COLOR_WORD = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G", "colorless": "C"}


def _add_static(card, fn):
    prev = card.static_mod
    if prev is None:
        card.static_mod = fn
    else:
        def _sm(src, tgt, _a=prev, _b=fn):
            x = _a(src, tgt) or (0, 0)
            y = _b(src, tgt) or (0, 0)
            return (x[0] + y[0], x[1] + y[1])
        card.static_mod = _sm


def _unspent(pl, color=None) -> int:
    return sum(1 for u in (getattr(pl, "pool", None) or ()) if color is None or u.color == color)


@pattern(r"you don't lose unspent (white|blue|black|red|green|colorless) mana as steps and phases end\.")
def _keep_color_mana(card, data, text, m):
    col = _COLOR_WORD[m.group(1)]
    card.mana_keep = lambda perm, unit, _c=col: unit.color == _c       # Leyline Tyrant, Omnath (Locus of Mana)


@line("players don't lose unspent mana as steps and phases end.")
def _upwelling(card, data, text, m):
    card.mana_keep_all = True


@pattern(r"if you would lose unspent mana, that mana becomes (white|blue|black|red|green|colorless) instead\.")
def _mana_becomes(card, data, text, m):
    card.mana_lost_becomes = _COLOR_WORD[m.group(1)]                 # Kruphix, Omnath (Locus of the Void / of All)


@pattern(r"~ gets \+1/\+1 for each unspent (?:(white|blue|black|red|green) )?mana you have\.")
def _omnath_unspent(card, data, text, m):
    col = _COLOR_WORD.get(m.group(1) or "")

    def _sm(src, tgt, _c=col):
        if src is not tgt:
            return None
        n = _unspent(src.controller, _c)
        return (n, n) if n else None
    _add_static(card, _sm)


@line("at the beginning of each of your postcombat main phases, add {r} for each 1 life your opponents have lost "
      "this turn.")
def _neheb_eternal(card, data, text, m):
    def _m2(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return
        n = sum(getattr(o, "life_lost_amt", 0) for o in g.players if o is not ctrl
                and getattr(o, "life_lost_turn", None) == g.turn)
        if n > 0:
            txt = ctrl.add_mana("R" * n, g)
            g.log(f"{perm.name}: {ctrl.name} agrega {txt} ({n} de vida perdida por sus rivales)")
    trg = dict(card.triggers or {})
    trg["main2"] = _m2
    card.triggers = trg


@line("whenever one or more creatures you control attack, add that much mana in any combination of {r} and/or {g}. "
      "until end of turn, you don't lose this mana as steps and phases end.")
def _radha(card, data, text, m):
    def _att(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return
        n = sum(1 for a in (getattr(g, "_last_declared", None) or ()) if a.controller is ctrl)
        if n > 0:
            import cardsdb
            cardsdb._add_mana_any(g, ctrl, n, one_color=False, allowed="RG", keep_eot=True, src_name=perm.name)
    trg = {k: v for k, v in (card.triggers or {}).items() if k not in ("you_attack", "__x_you_attack")}
    trg["you_attack"] = _att
    card.triggers = trg
