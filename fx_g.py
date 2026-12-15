"""Efectos por línea (grupo g): líneas que la auditoría daba por cubiertas por un falso
positivo (el recordatorio de backup/encore enmascaraba la línea) y que no hacían nada.
Ver cardfx.py."""
from __future__ import annotations

from cardfx import line, pattern  # noqa: F401
from engine import Cost, Permanent, Player, StackObject

import fx_c
import fx_d

_PERM_TYPES = {"creature", "artifact", "enchantment", "land", "planeswalker", "battle"}


def _cdb():
    import cardsdb
    return cardsdb


def _cmc(c):
    c = getattr(c, "card", c)
    return c.cost.cmc if getattr(c, "cost", None) is not None else 0


def _live(pm):
    return pm is not None and pm.controller is not None and pm in pm.controller.battlefield


def _push(game, ctrl, fn, src, label):
    game.stack.append(StackObject(ctrl, fn, source=src, label=label, kind="trigger",
                                  perm=src if isinstance(src, Permanent) else None))


def _def_player(defender):
    if isinstance(defender, Player):
        return defender
    return getattr(defender, "controller", None)


def _is_modified(game, pm):
    """Modificada: con contadores, equipada o encantada por un Aura que controla su controlador."""
    if any(v > 0 for v in (pm.counters or {}).values()):
        return True
    for pl in game.players:
        for src in pl.battlefield:
            if getattr(src, "enchanting", None) is not pm:
                continue
            subs = {x.lower() for x in src.card.subtypes}
            if "equipment" in subs or ("aura" in subs and src.controller is pm.controller):
                return True
    return False


# ── Emergent Woodwurm ──────────────────────────────────────────────────────────
@line("whenever this creature attacks, look at the top x cards of your library, where x is its power. you may put a "
      "permanent card with mana value x or less from among them onto the battlefield. put the rest on the bottom of "
      "your library in a random order.")
def _woodwurm(card, data, text, m):
    def at(g, perm, **kw):
        ctrl = perm.controller
        x = perm.power
        if x <= 0 or not ctrl.library:
            return
        top = [ctrl.library.pop() for _ in range(min(x, len(ctrl.library)))]
        ok = [c for c in top if (_PERM_TYPES & set(c.types)) and _cmc(c) <= x]
        g.log(f"{perm.name}: mira las {len(top)} cartas de arriba")

        def _rest(chosen):
            _cdb()._bottom_random(g, ctrl, [c for c in top if c is not chosen])

        def _put(c):
            if c in top:
                g.move_to_battlefield(c, ctrl)
                g.log(f"{perm.name}: {c.name} entra al campo")
            _rest(c)

        if not ok:
            _rest(None)
            return
        ok.sort(key=lambda c: (not c.is_land(), _cmc(c)), reverse=True)
        fx_c._choose(g, ctrl, f"{perm.name}: ¿qué permanente (valor de maná ≤ {x}) ponés en el campo?",
                     [(f"{c.name} ({_cmc(c)})", c) for c in ok], _put, allow_none=True,
                     on_none=lambda: _rest(None))
    fx_c._add_trig(card, "attacks", at)


# ── Mirror-Style Master ────────────────────────────────────────────────────────
@line("whenever this creature attacks, for each attacking modified creature you control, create a tapped and attacking "
      "token that's a copy of that creature. exile those tokens at end of combat.")
def _mirror_style(card, data, text, m):
    def at(g, perm, **kw):
        ctrl = perm.controller
        mods = [a for a in fx_c._declared(g) if a.controller is ctrl and a.attacking is not None
                and _is_modified(g, a)]
        made = []
        for a in mods:
            made += fx_c._copy_tok(g, ctrl, a.card, attacking=a.attacking)
        if not made:
            return

        def _exile(gg, _toks=tuple(made)):
            for t in _toks:
                if _live(t):
                    gg.exile_permanent(t)
        g.__dict__.setdefault("delayed_eoc", []).append(_exile)
        g.log(f"{perm.name}: {len(made)} copia(s) atacando (se exilian al fin del combate)")
    fx_c._add_trig(card, "attacks", at)


# ── Spellbinding Soprano ───────────────────────────────────────────────────────
@line("whenever this creature attacks, instant and sorcery spells you cast this turn cost {1} less to cast.")
def _soprano(card, data, text, m):
    def at(g, perm, **kw):
        ctrl = perm.controller

        def _disc(gg, pl, c, _t=g.turn):
            return 1 if gg.turn == _t and {"instant", "sorcery"} & set(c.types) else 0
        ctrl.__dict__.setdefault("cost_red_hooks", []).append(_disc)
        g.log(f"{perm.name}: tus instantáneos y conjuros cuestan {{1}} menos este turno")
    fx_c._add_trig(card, "attacks", at)


# ── Rakshasa Debaser ───────────────────────────────────────────────────────────
@line("whenever this creature attacks, put target creature card from defending player's graveyard onto the "
      "battlefield under your control.")
def _rakshasa(card, data, text, m):
    def at(g, perm, defender=None, **kw):
        ctrl = perm.controller
        dp = _def_player(defender if defender is not None else getattr(perm, "attacking", None))
        if dp is None:
            return
        cands = [c for c in dp.graveyard if c.is_creature()]
        if not cands:
            return
        cands.sort(key=lambda c: (_cmc(c), getattr(c, "power", 0)), reverse=True)

        def _do(c):
            if c not in dp.graveyard:
                return
            dp.graveyard.remove(c)
            if c.__dict__.get("_owner_pl") is None:
                c.__dict__["_owner_pl"] = dp           # sigue siendo de su dueño
            g.move_to_battlefield(c, ctrl)
            g.log(f"{perm.name}: {c.name} entra desde el cementerio de {dp.name} bajo control de {ctrl.name}")
        fx_c._choose(g, ctrl, f"{perm.name}: elegí una criatura del cementerio de {dp.name}",
                     [(f"{c.name} ({_cmc(c)})", c) for c in cands], _do)
    fx_c._add_trig(card, "attacks", at)


# ── Subterfuge ─────────────────────────────────────────────────────────────────
@line('when this creature enters, target creature gains flying and "whenever this creature deals combat damage to a '
      'player, draw that many cards" until end of turn.')
def _subterfuge(card, data, text, m):
    def etb(g, ctrl, perm):
        pool = [c for pl in g.players for c in pl.creatures() if g.can_target(ctrl, c)]
        if not pool:
            return
        # bot: su criatura que puede atacar ya y más pega
        pool.sort(key=lambda c: (c.controller is ctrl, not c.summoning_sick or c.has("haste"), c.power), reverse=True)

        def _do(t):
            if not _live(t):
                return
            t.temp_keywords.add("flying")

            def _cd(gg, src, tgt, amt):
                if amt > 0 and _live(src):
                    src.controller.draw(amt, gg)
                    gg.log(f"{src.name}: {src.controller.name} roba {amt}")
            t._cdmg_this_turn = list(getattr(t, "_cdmg_this_turn", None) or []) + [(g.turn, ctrl, _cd)]
            g.log(f"{perm.name}: {t.name} gana vuelo y roba al hacer daño de combate este turno")
        fx_c._choose(g, ctrl, f"{perm.name}: elegí la criatura objetivo",
                     [(fx_c._lbl(g, c), c) for c in pool], _do)
    fx_c._add_etb(card, etb)


# ── Komainu Battle Armor ───────────────────────────────────────────────────────
@line("whenever this creature or equipped creature deals combat damage to a player, goad each creature that player "
      "controls.")
def _komainu(card, data, text, m):
    def cd(g, perm, defender=None, **kw):
        dp = _def_player(defender)
        if dp is None or dp.lost:
            return
        for c in list(dp.creatures()):
            fx_d._goad(g, c, perm.controller)
    fx_c._add_trig(card, "combat_damage_to_player", cd)
    card.host_cdmg = True


# ── Sliver Gravemother ─────────────────────────────────────────────────────────
@line('the "legend rule" doesn\'t apply to slivers you control.')
def _gravemother_legend(card, data, text, m):
    card.legend_exempt = lambda pm: pm.has_subtype("sliver")


@line("each sliver creature card in your graveyard has encore {x}, where x is its mana value.")
def _gravemother_encore(card, data, text, m):
    def grant(g, src, p, c):
        if not c.is_creature() or not ("sliver" in {x.lower() for x in c.subtypes} or getattr(c, "changeling", False)):
            return []
        ab = dict(fx_d._encore_ab(c))
        ab["cost"] = Cost(_cmc(c), ())
        return [ab]
    card.gy_ability_grant = grant


# ── Warbriar Blessing ──────────────────────────────────────────────────────────
@line("when this aura enters, enchanted creature fights up to one target creature you don't control.")
def _warbriar(card, data, text, m):
    def etb(g, ctrl, perm):
        def _res(gg, _p=perm, _c=ctrl):
            host = getattr(_p, "enchanting", None)
            if host is None or not _live(host) or not host.is_creature():
                return
            pool = [c for o in gg.opponents(_c) for c in o.creatures() if gg.can_target(_c, c)]
            if not pool:
                return
            hp = host.power
            # bot: lo que mata sobreviviendo, después lo que mata, por valor
            pool.sort(key=lambda c: (c.toughness - c.damage <= hp, host.toughness - host.damage > c.power,
                                     _cmc(c), c.power), reverse=True)

            def _fight(t):
                if not (_live(t) and _live(host)):
                    return
                gg.log(f"{host.name} pelea con {t.name}")
                gg.deal_damage(host, t, host.power, combat=False)
                gg.deal_damage(t, host, t.power, combat=False)
                gg.note_fight(host, t)
                gg.sba()
            fx_c._choose(gg, _c, f"{_p.name}: ¿con qué criatura pelea {host.name}?",
                         [(fx_c._lbl(gg, c), c) for c in pool], _fight, allow_none=True)
        _push(g, ctrl, _res, perm, f"etb:{perm.name}")
    fx_c._add_etb(card, etb)
