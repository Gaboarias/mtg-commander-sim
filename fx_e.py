"""Efectos por línea (grupo e). Ver cardfx.py.

Cada manejador recibe (card, data, text, m) y modifica la `Card` que armó el parser
genérico. Los efectos se resuelven en juego con las ayudas de cardsdb (elecciones del
humano por `pending_choice`, decisiones automáticas para los bots).
"""
import copy as _copy
import functools
import re

from cardfx import line, pattern  # noqa: F401
from engine import Cost, Permanent, Player, StackObject, parse_cost, _obj_colors  # noqa: F401


def _cdb():
    import cardsdb
    return cardsdb


# --------------------------------------------------------------------------- #
# utilidades
# --------------------------------------------------------------------------- #

def _add_trig(card, ev, fn):
    """Suma un disparo `ev` a la carta sin pisar el que ya tenga."""
    trg = dict(card.triggers or {})
    prev = trg.get(ev)
    if prev is None:
        trg[ev] = fn
    else:
        trg[ev] = (lambda g, perm, _a=prev, _b=fn, **kw: (_a(g, perm, **kw), _b(g, perm, **kw)))
    card.triggers = trg


def _chain(card, attr, fn):
    """Encadena un gancho (on_etb/on_death/on_leave: (game, ctrl, perm))."""
    prev = getattr(card, attr, None)
    if prev is None:
        setattr(card, attr, fn)
    else:
        setattr(card, attr, lambda g, c, p, _a=prev, _b=fn: (_a(g, c, p), _b(g, c, p)))


def _chain_resolve(card, fn):
    prev = card.on_cast_resolve
    if prev is None:
        card.on_cast_resolve = fn
    else:
        card.on_cast_resolve = (lambda g, c, t, _a=prev, _b=fn: (_a(g, c, t), _b(g, c, t)))


def _add_static(card, fn):
    """Suma un modificador estático de P/T (src, target) -> (dP, dT)."""
    prev = card.static_mod
    if prev is None:
        card.static_mod = fn
    else:
        def _sm(src, tgt, _a=prev, _b=fn):
            x = _a(src, tgt) or (0, 0)
            y = _b(src, tgt) or (0, 0)
            return (x[0] + y[0], x[1] + y[1])
        card.static_mod = _sm


def _add_ability(card, ab):
    card.activated_abilities = tuple(card.activated_abilities or ()) + (ab,)


def _human(game, p):
    return p is not None and p is getattr(game, "interactive_human", None)


def _ask(game, ctrl, prompt, options, fn, bot=0, allow_none=False):
    """Elección entre opciones [(etiqueta, valor)]: el humano por modal, el bot la de
    índice `bot` (o `bot(options)` si es callable)."""
    options = list(options)
    if not options:
        return
    if _human(game, ctrl):
        cdb = _cdb()
        cdb._route_choice(game, ctrl, lambda: cdb._human_target_choice(
            game, ctrl, "mode", prompt, options, fn, allow_none=allow_none),
            lambda: fn(options[0][1]))
        return
    v = bot(options) if callable(bot) else options[bot][1]
    if v is not None:
        fn(v)


def _may(game, ctrl, prompt, do, auto=None):
    _cdb()._human_may(game, ctrl, prompt, do, auto=auto)


@functools.lru_cache(maxsize=512)
def _eff(body):
    return _cdb()._effect_any(body)


def _run(body, game, ctrl, *a):
    e = _eff(body)
    if e is not None:
        e(game, ctrl, *a)


def _live(pm):
    return pm is not None and pm.controller is not None and pm in pm.controller.battlefield


def _cmc(c):
    c = getattr(c, "card", c)
    real = getattr(c, "_real", None) or c
    return real.cost.cmc if getattr(real, "cost", None) is not None else 0


def _types(c):
    c = getattr(c, "card", c)
    return set(getattr(c, "types", ()) or ())


def _is_perm_card(c):
    return bool(_types(c) & {"artifact", "creature", "enchantment", "land", "planeswalker", "battle"})


def _modified(pm):
    """Modificada: con contadores, equipada, o encantada por un Aura de su controlador."""
    if any(v > 0 for v in pm.counters.values()):
        return True
    g = pm.game
    if g is None:
        return False
    for pl in g.players:
        for src in pl.battlefield:
            if getattr(src, "enchanting", None) is pm:
                subs = {x.lower() for x in src.card.subtypes}
                if "equipment" in subs or ("aura" in subs and src.controller is pm.controller):
                    return True
    return False


def _steal(game, new_ctrl, pm, why=""):
    if not _live(pm) or pm.controller is new_ctrl:
        return False
    old = pm.controller
    old.battlefield.remove(pm)
    pm.controller = new_ctrl
    new_ctrl.battlefield.append(pm)
    pm.summoning_sick = True
    pm.attacking = None
    pm.blocking = []
    pm.blocked_by = []
    game.log(f"{new_ctrl.name} gana el control de {pm.name}{why}")
    return True


def _leave_to_library(game, pm, where="top", nth=1):
    """Un permanente deja el campo hacia la biblioteca de su dueño (arriba / abajo /
    N-ésima desde arriba). Las fichas dejan de existir; el comandante va a la zona de
    mando de su dueño."""
    if not _live(pm):
        return False
    ctl = pm.controller
    real = getattr(pm.card, "_real", None) or pm.card
    owner = game.owner_of(pm) or ctl
    ctl.battlefield.remove(pm)
    game.note_departure(pm, "library")
    if pm.card.on_leave:
        pm.card.on_leave(game, ctl, pm)
    game.emit("leave", perm=pm)
    game.emit("other_leaves", perm=pm)
    if pm.is_token:
        game.log(f"{pm.name} (ficha) deja de existir")
        return True
    cmd = game.commander_owner(real)
    if cmd is not None:
        cmd.command.append(real)
        game.log(f"{real.name} vuelve a la zona de mando")
        return True
    for extra in (getattr(pm.card, "_extra_cards", None) or ()):
        owner.library.insert(0, extra)
    _card_to_library(owner, real, where, nth)
    pos = "arriba" if where == "top" and nth == 1 else "abajo" if where == "bottom" else f"{nth}ª desde arriba"
    game.log(f"{real.name} va a la biblioteca de {owner.name} ({pos})")
    return True


def _card_to_library(owner, card, where="top", nth=1):
    if where == "bottom":
        owner.library.insert(0, card)
    else:
        idx = max(0, len(owner.library) - (nth - 1))
        owner.library.insert(idx, card)


def _attacking_all(game):
    return [pm for pl in game.players for pm in pl.battlefield if pm.attacking is not None]


def _opp_life_lost_turn(game, p):
    return sum(getattr(o, "life_lost_amt", 0) for o in game.opponents(p)
               if getattr(o, "life_lost_turn", None) == game.turn)


def _cast_log(game, p):
    cl = getattr(p, "_cast_log", None)
    return list(cl[1]) if cl and cl[0] == game.turn else []


def _free_cast(game, ctrl, c):
    """Lanzar `c` (en la mano) sin pagar su coste de maná."""
    if c not in ctrl.hand:
        return False
    c._free_turn, c._free_for = game.turn, ctrl
    ok = False
    try:
        ok = bool(game.cast(ctrl, c))
    finally:
        if not ok:
            c._free_turn = None
    return ok


def _any_target_dmg(game, ctrl, src, n):
    """`src` hace n de daño a cualquier objetivo (el humano lo elige)."""
    if n > 0:
        _run(f"it deals {n} damage to any target.", game, ctrl, src)


def _scry(game, ctrl, n):
    if n > 0:
        _cdb()._scry_surveil_effect(n, False)(game, ctrl)


def _pump(pm, p, t):
    pm.temp_pt[0] += p
    pm.temp_pt[1] += t


def _ctrl_turn(game, p):
    try:
        return game.ap() is p
    except Exception:  # noqa: BLE001
        return False


def _roll(g, ctrl, sides):
    """Tirada de dado (emite die_roll para 'whenever you roll a die')."""
    r = g.rng.randint(1, sides)
    g.emit("die_roll", player=ctrl, result=r, sides=sides)
    return r


def _next_upkeep(g, owner, fn, label="próximo mantenimiento"):
    """'At the beginning of the next upkeep' (de cualquier jugador): disparo retrasado
    de una sola vez."""
    entry = {"event": "each_upkeep", "owner": owner, "until": "once", "turn": g.turn, "label": label}

    def _f(gg, **kw):
        if entry in gg.temp_triggers:
            gg.temp_triggers.remove(entry)
            fn(gg)
    entry["fn"] = _f
    g.temp_triggers.append(entry)


def _until_eot_trigger(g, owner, event, fn, label=""):
    g.add_temp_trigger(event, fn, owner, until="eot", label=label)


# --------------------------------------------------------------------------- #
# A
# --------------------------------------------------------------------------- #

@line("mark of chaos ascendant — during your turn, spells you cast from your hand with mana value x or less have "
      "cascade, where x is the total amount of life your opponents have lost this turn.")
def _abaddon(card, data, text, m):
    def _cast(g, perm, card=None, player=None, **kw):
        ctrl = perm.controller
        if card is None or player is not ctrl or not _ctrl_turn(g, ctrl) or not getattr(card, "_cast_from_hand", False):
            return
        x = _opp_life_lost_turn(g, ctrl)
        if _cmc(card) <= x:
            g.log(f"{perm.name}: {card.name} tiene cascada (X={x})")
            _cdb()._cascade_effect(_cmc(card))(g, ctrl)
    _add_trig(card, "cast", _cast)


@line("you can't win the game and your opponents can't lose the game.")
def _abyssal(card, data, text, m):
    card.cant_win = True
    card.opp_cant_lose = True


@line("whenever you cast a spell, you get an amount of {e} equal to the amount of mana spent to cast that spell.")
def _aetherflux_e(card, data, text, m):
    def _cast(g, perm, card=None, player=None, **kw):
        if card is None or player is not perm.controller:
            return
        n = getattr(card, "_mana_spent", 0) or 0
        if n > 0:
            perm.controller.energy = getattr(perm.controller, "energy", 0) + n
            g.log(f"{perm.name}: {perm.controller.name} obtiene {n} energía (tiene {perm.controller.energy})")
    _add_trig(card, "cast", _cast)


@line("{t}, pay fifty {e}: draw seven cards. you may cast any number of spells from your hand without paying their "
      "mana costs.")
def _aetherflux_act(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        ctrl.draw(7, g)
        _cast_any_free_from_hand(g, ctrl, lambda c: True, f"{perm.name}")
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if "fifty" not in str(ab.get("label", "")).lower())
    _add_ability(card, {"cost": Cost(0, ()), "tap": True, "energy": 50, "label": text.strip(),
                        "effect": _eff_, "target_spec": None})


def _cast_any_free_from_hand(g, ctrl, pred, who):
    """'You may cast any number of spells from your hand without paying their mana
    costs': el humano elige de a uno; el bot lanza todos los hechizos (de mayor coste)."""
    def _pool():
        return sorted([c for c in ctrl.hand if not c.is_land() and c.cost is not None and pred(c)],
                      key=lambda c: -_cmc(c))
    if _human(g, ctrl):
        def _step():
            pool = _pool()
            if not pool:
                return

            def _pick(c):
                _free_cast(g, ctrl, c)
                _step()
            _cdb()._route_choice(g, ctrl, lambda: _cdb()._human_target_choice(
                g, ctrl, "etb_target", f"{who}: ¿qué hechizo lanzás gratis? (o ninguno más)",
                [(f"{c.name} (VM {_cmc(c)})", c) for c in pool], _pick, allow_none=True), lambda: None)
        _step()
        return
    for c in _pool():
        if c in ctrl.hand:
            _free_cast(g, ctrl, c)


@line("for each attacking creature, its owner puts it on their choice of the top or bottom of their library.")
def _aetherspouts(card, data, text, m):
    def _res(g, ctrl, targets):
        for pm in list(_attacking_all(g)):
            owner = g.owner_of(pm) or pm.controller
            _ask(g, owner, f"Aetherspouts: ¿{pm.name} arriba o abajo de tu biblioteca?",
                 [("Arriba", True), ("Abajo", False)],
                 lambda top, _pm=pm: _leave_to_library(g, _pm, "top" if top else "bottom"), bot=0)
    card.on_cast_resolve = _res


@line("revolt — at the beginning of your end step, if a permanent left the battlefield under your control this "
      "turn, reveal the top card of your library. if it's a permanent card, you may put it onto the battlefield. "
      "otherwise, you may put it on the bottom of your library.")
def _aid_cowl(card, data, text, m):
    def _end(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl) or getattr(ctrl, "left_turn", None) != g.turn or not ctrl.library:
            return
        top = ctrl.library[-1]
        g.log(f"{perm.name}: {ctrl.name} revela {top.name}")
        if _is_perm_card(top):
            def _put():
                if ctrl.library and ctrl.library[-1] is top:
                    ctrl.library.pop()
                    g.move_to_battlefield(top, ctrl)
            _may(g, ctrl, f"{perm.name}: ¿poner {top.name} en el campo?", _put)
        else:
            def _bot():
                if ctrl.library and ctrl.library[-1] is top:
                    ctrl.library.pop()
                    ctrl.library.insert(0, top)
                    g.log(f"{perm.name}: {top.name} va al fondo de la biblioteca")
            _may(g, ctrl, f"{perm.name}: ¿poner {top.name} en el fondo de tu biblioteca?", _bot)
    _add_trig(card, "end_step", _end)


@line("whenever one or more modified creatures you control attack, untap all modified creatures you control. after "
      "this phase, there is an additional combat phase. this ability triggers only once each turn.")
def _akki(card, data, text, m):
    def _att(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl) or getattr(perm, "_akki_turn", None) == g.turn:
            return
        decl = [a for a in (getattr(g, "_last_declared", None) or ()) if a.controller is ctrl]
        if not any(_modified(a) for a in decl):
            return
        perm._akki_turn = g.turn
        for pm in ctrl.creatures():
            if _modified(pm):
                pm.tapped = False
        g.extra_combats += 1
        g.log(f"{perm.name}: endereza las criaturas modificadas y hay una fase de combate adicional")
    _add_trig(card, "you_attack", _att)


@line("when this creature enters, an opponent gains control of it.")
def _akroan(card, data, text, m):
    def _etb(g, ctrl, perm):
        opps = [o for o in g.opponents(ctrl) if not o.lost]
        if not opps:
            return
        _ask(g, ctrl, f"{perm.name}: ¿qué rival gana su control?", [(o.name, o) for o in opps],
             lambda o: _steal(g, o, perm), bot=lambda opts: g.rng.choice(opts)[1])
    _chain(card, "on_etb", _etb)


@line("whenever you draw your fifth card each turn, ~ and drakes you control each get +x/+x until end of turn, where "
      "x is the number of cards in your hand.")
def _alandra(card, data, text, m):
    def _draw(g, perm, player=None, count=0, **kw):
        ctrl = perm.controller
        if player is not ctrl or count != 5:
            return
        x = len(ctrl.hand)
        for pm in ctrl.battlefield:
            if pm is perm or (pm.is_creature() and pm.has_subtype("drake")):
                _pump(pm, x, x)
        g.log(f"{perm.name}: ella y tus Dracos reciben +{x}/+{x}")
    _add_trig(card, "draw", _draw)


@line("sense the good — at the beginning of your end step, each player gains control of all creatures they own.")
def _alicia(card, data, text, m):
    def _end(g, perm, player=None, **kw):
        if player not in (None, perm.controller):
            return
        for pl in g.players:
            for pm in list(pl.battlefield):
                if not pm.is_creature():
                    continue
                owner = g.owner_of(pm)
                if owner is not None and owner is not pl and not owner.lost:
                    _steal(g, owner, pm, " (vuelve a su dueño)")
    _add_trig(card, "end_step", _end)


@line("your devotion to each color and each combination of colors is increased by one.")
def _altar_pantheon(card, data, text, m):
    card.devotion_bonus = 1


@line("if a land entering causes a triggered ability of a permanent you control to trigger, that ability triggers "
      "an additional time.")
def _greenwarden(card, data, text, m):
    def _td(g, src, perm, event, kw):
        if perm.controller is not src.controller:
            return False
        if event == "landfall":
            return True
        subj = kw.get("perm") if event == "etb" else kw.get("subject") if event == "self_etb" else None
        return subj is not None and getattr(subj, "card", None) is not None and subj.card.is_land()
    card.trig_double = _td


@line("whenever a creature you control deals combat damage to a player, you and that player each gain that much life.")
def _angel_destiny_life(card, data, text, m):
    def _dmg(g, perm, source=None, target=None, amount=0, combat=False, **kw):
        ctrl = perm.controller
        if not combat or not isinstance(target, Player) or not isinstance(source, Permanent) \
                or source.controller is not ctrl or not source.is_creature() or amount <= 0:
            return
        g.gain_life(ctrl, amount)
        if not target.lost:
            g.gain_life(target, amount)
    _add_trig(card, "__x_damage", _dmg)


@line("at the beginning of your end step, if you have at least 15 life more than your starting life total, each "
      "player this creature attacked this turn loses the game.")
def _angel_destiny_win(card, data, text, m):
    def _end(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl) or ctrl.life < getattr(ctrl, "starting_life", 40) + 15:
            return
        ap = getattr(perm, "_attacked_pl", None)
        for o in (ap[1] if ap and ap[0] == g.turn else ()):
            g.lose_game(o, perm.name)
    _add_trig(card, "end_step", _end)


@line("the first instant or sorcery spell you cast each turn has casualty 2.")
def _anhelo(card, data, text, m):
    def _pred(g, p, c):
        if not ({"instant", "sorcery"} & _types(c)):
            return False
        return not any({"instant", "sorcery"} & _types(x) for x in _cast_log(g, p) if x is not c)
    card.grant_casualty = (2, _pred)


@line("the first nonlegendary artifact spell you cast each turn has casualty 2.")
def _ashad(card, data, text, m):
    def _ok(x):
        return "artifact" in _types(x) and "legendary" not in set(getattr(x, "supertypes", ()) or ())

    def _pred(g, p, c):
        return _ok(c) and not any(_ok(x) for x in _cast_log(g, p) if x is not c)
    card.grant_casualty = (2, _pred)


@line("whenever you discard a card, if it has madness, untap ~.")
def _anje(card, data, text, m):
    def _disc(g, perm, player=None, card=None, **kw):
        if player is not perm.controller or card is None or getattr(card, "madness", None) is None:
            return
        if perm.tapped:
            perm.tapped = False
            g.log(f"{perm.name} se endereza (descartaste {card.name}, con locura)")
    _add_trig(card, "discarded", _disc)


@line("if a triggered ability of a legendary creature you control triggers, that ability triggers an additional time.")
def _annie(card, data, text, m):
    def _td(g, src, perm, event, kw):
        return perm.controller is src.controller and perm.is_creature() and perm.card.is_legendary()
    card.trig_double = _td


def _sub_enter_trigger(card, subs, eff_body, others=False):
    def _etb(g, perm, subject=None, player=None, **kw):
        if subject is None or subject.controller is not perm.controller or not subject.is_creature():
            return
        if others and subject is perm:
            return
        if any(subject.has_subtype(s) for s in subs):
            _run(eff_body, g, perm.controller, perm)
    _add_trig(card, "etb", _etb)


@line("whenever a mutant, ninja, or turtle you control enters, investigate.")
def _april(card, data, text, m):
    _sub_enter_trigger(card, ("mutant", "ninja", "turtle"), "investigate.")


@line("whenever another cat you control attacks, you may pay {1}{g}{w}. if you do, it gains trample and gets +x/+x "
      "until end of turn, where x is its power.")
def _arahbo(card, data, text, m):
    cost = parse_cost("1GW")

    def _att(g, perm, attacker=None, **kw):
        ctrl = perm.controller
        if attacker is None or attacker is perm or attacker.controller is not ctrl or not attacker.has_subtype("cat"):
            return
        if not ctrl.can_pay(cost):
            return

        def _do():
            if not _live(attacker) or not ctrl.pay(cost):
                return
            x = attacker.power
            attacker.temp_keywords.add("trample")
            _pump(attacker, x, x)
            g.log(f"{perm.name}: {attacker.name} gana arrollar y +{x}/+{x}")
        _may(g, ctrl, f"{perm.name}: ¿pagar {{1}}{{G}}{{W}} para que {attacker.name} gane arrollar y +X/+X?", _do)
    _add_trig(card, "creature_attacks", _att)


@line("roll two d8 and choose one result. draw cards equal to that result. then you may cast an instant or sorcery "
      "spell with mana value less than or equal to the other result from your hand without paying its mana cost.")
def _arcane_endeavor(card, data, text, m):
    def _res(g, ctrl, targets):
        a, b = _roll(g, ctrl, 8), _roll(g, ctrl, 8)

        def _go(draw_n):
            other = b if draw_n == a else a
            ctrl.draw(draw_n, g)
            g.log(f"{ctrl.name} roba {draw_n} (dados {a} y {b})")
            pool = sorted([c for c in ctrl.hand if {"instant", "sorcery"} & _types(c) and _cmc(c) <= other],
                          key=lambda c: -_cmc(c))
            if not pool:
                return
            if _human(g, ctrl):
                _cdb()._route_choice(g, ctrl, lambda: _cdb()._human_target_choice(
                    g, ctrl, "etb_target", f"¿Lanzar gratis un instantáneo o conjuro de VM ≤ {other}?",
                    [(f"{c.name} (VM {_cmc(c)})", c) for c in pool], lambda c: _free_cast(g, ctrl, c),
                    allow_none=True), lambda: None)
            else:
                _free_cast(g, ctrl, pool[0])
        if a == b:
            _go(a)
            return
        hi, lo = max(a, b), min(a, b)
        _ask(g, ctrl, f"Arcane Endeavor: sacaste {a} y {b}. ¿Cuántas cartas robás?",
             [(f"Robar {hi} (lanzar VM ≤ {lo})", hi), (f"Robar {lo} (lanzar VM ≤ {hi})", lo)], _go, bot=0)
    card.on_cast_resolve = _res


@line("when a non-angel creature you control dies, transform ~ at the beginning of the next upkeep.")
def _avacyn(card, data, text, m):
    def _death(g, perm, subject=None, player=None, **kw):
        ctrl = perm.controller
        if subject is None or subject is perm or player is not ctrl or subject.has_subtype("angel"):
            return

        def _flip(gg, _pm=perm):
            if _live(_pm) and getattr(_pm, "_dfc_idx", 0) == 0:
                gg.transform(_pm)
        _next_upkeep(g, ctrl, _flip, f"{perm.name}: se transforma")
    _add_trig(card, "death", _death)


def _choose_players_pref(g, ctrl, src):
    return [o for o in g.players if not o.lost]


@line("as this creature enters, each player chooses war or peace.")
def _strife_choose(card, data, text, m):
    def _etb(g, ctrl, perm):
        perm._strife = {}
        for pl in [p for p in g.players if not p.lost]:
            def _set(v, _pl=pl):
                perm._strife[id(_pl)] = v
                g.log(f"{_pl.name} elige {'guerra' if v == 'war' else 'paz'} ({perm.name})")
            # bot: guerra si es quien la controla (atacar con +3/+0), paz si no (defender)
            _ask(g, pl, f"{perm.name}: ¿elegís guerra (+3/+0) o paz (+0/+3) para tus criaturas?",
                 [("Guerra (+3/+0)", "war"), ("Paz (+0/+3)", "peace")], _set,
                 bot=(0 if pl is ctrl else 1))
    _chain(card, "on_etb", _etb)


@line("creatures controlled by players who chose war get +3/+0.")
def _strife_war(card, data, text, m):
    _add_static(card, lambda src, tgt: (3, 0) if (getattr(src, "_strife", None) or {}).get(
        id(tgt.controller)) == "war" else (0, 0))


@line("creatures controlled by players who chose peace get +0/+3.")
def _strife_peace(card, data, text, m):
    _add_static(card, lambda src, tgt: (0, 3) if (getattr(src, "_strife", None) or {}).get(
        id(tgt.controller)) == "peace" else (0, 0))


def _add_tap_rule(card, fn):
    prev = getattr(card, "enter_tap_rule", None)
    if prev is None:
        card.enter_tap_rule = fn
    else:
        def _r(g, src, perm, _a=prev, _b=fn):
            x, y = _a(g, src, perm), _b(g, src, perm)
            return y if y is not None else x
        card.enter_tap_rule = _r


@line("as long as ~ is tapped, other permanents enter tapped.")
def _archelos_t(card, data, text, m):
    _add_tap_rule(card, lambda g, src, perm: True if src.tapped else None)


@line("as long as ~ is untapped, other permanents enter untapped.")
def _archelos_u(card, data, text, m):
    _add_tap_rule(card, lambda g, src, perm: False if not src.tapped else None)


@line("whenever this creature mutates, tap up to x target creatures, where x is the number of times this creature "
      "has mutated. those creatures don't untap during their controller's next untap step.")
def _archipelagore(card, data, text, m):
    def _mut(g, ctrl, pm):
        x = max(1, len(getattr(pm, "_mutate_stack", None) or ()) - 1)
        cands = sorted([c for o in g.opponents(ctrl) for c in o.creatures() if g.can_target(ctrl, c)],
                       key=lambda c: (c.tapped, -c.power))

        def _tap(c):
            c.tapped = True
            c.frozen = True
            g.log(f"{pm.name}: gira {c.name} (no se endereza en su próximo enderezar)")
        _cdb()._choose_tgts(g, ctrl, cands, x, f"{pm.name}: girá hasta {x} criatura(s)", _tap)
    prev = getattr(card, "on_mutate", None)
    card.on_mutate = _mut if prev is None else (lambda g, c, p, _a=prev: (_a(g, c, p), _mut(g, c, p)))


_ARCHON_KINDS = ("artifact", "enchantment", "instant", "sorcery", "planeswalker")


@line("as this creature enters, choose artifact, enchantment, instant, sorcery, or planeswalker.")
def _archon_choose(card, data, text, m):
    def _etb(g, ctrl, perm):
        def _set(k):
            perm._chosen_kind = k
            g.log(f"{perm.name}: se elige {k}")

        def _bot(opts):
            cnt = {k: 0 for k in _ARCHON_KINDS}
            for o in g.opponents(ctrl):
                for c in list(o.graveyard) + [pm.card for pm in o.battlefield]:
                    for k in _ARCHON_KINDS:
                        if k in _types(c):
                            cnt[k] += 1
            mine = {k: sum(1 for c in ctrl.hand if k in _types(c)) for k in _ARCHON_KINDS}
            return max(_ARCHON_KINDS, key=lambda k: (cnt[k] - 2 * mine[k], k == "instant"))
        _ask(g, ctrl, f"{perm.name}: elegí un tipo (nadie podrá lanzar hechizos de ese tipo)",
             [(k.capitalize(), k) for k in _ARCHON_KINDS], _set, bot=_bot)
    _chain(card, "on_etb", _etb)


@line("players can't cast spells of the chosen type.")
def _archon_ban(card, data, text, m):
    card.cast_ban = lambda g, src, pl, c: bool(getattr(src, "_chosen_kind", None)) and src._chosen_kind in _types(c)


def _party_size(p):
    roles = ("cleric", "rogue", "warrior", "wizard")
    crs = [pm for pm in p.creatures()]
    best = 0

    def rec(i, used):
        nonlocal best
        if i == len(roles):
            best = max(best, len(used))
            return
        rec(i + 1, used)
        for pm in crs:
            if pm not in used and pm.has_subtype(roles[i]):
                rec(i + 1, used | {pm})
    rec(0, frozenset())
    return best


@line("~'s power is equal to the number of creatures in your party.")
def _archpriest(card, data, text, m):
    card.dyn_power = lambda g, pm: _party_size(pm.controller)


@line("{r}, {t}, exert this land: add {r}{r}. if any of that mana is spent on a creature spell, it gains haste until "
      "end of turn.")
def _arena_glory(card, data, text, m):
    # en el modelo de maná del motor, esta habilidad aporta lo mismo que "{T}: Add {R}"
    # (paga {R} de otra fuente y devuelve {R}{R}); su diferencia es el agotamiento y la
    # prisa: al usarla para pagar un hechizo de criatura junto con otra fuente roja, el
    # controlador puede agotarla y la criatura gana prisa.
    def _cast(g, perm, card=None, player=None, **kw):
        ctrl = perm.controller
        if card is None or player is not ctrl or not card.is_creature() or getattr(perm, "exerted", False):
            return
        srcs = getattr(card, "_mana_sources", None) or ()
        if perm not in srcs or list(getattr(card, "_colors_spent", ()) or ()).count("R") < 2:
            return

        def _do():
            perm.exerted = True              # no se endereza en tu próximo paso de enderezar
            t0 = g.turn
            prev = card.__dict__.get("_on_enter_once")

            def _haste(gg, apm, _p=prev, _t=t0):
                if _p is not None:
                    _p(gg, apm)
                if gg.turn == _t:            # el hechizo gana prisa hasta el fin del turno: la
                    apm.temp_keywords.add("haste")   # criatura la conserva al entrar (aunque la
            card._on_enter_once = _haste             # tierra ya no esté)
            g.log(f"{perm.name} se agota: {card.name} gana prisa hasta el fin del turno")
        _may(g, ctrl, f"{perm.name}: ¿agotarla para que {card.name} gane prisa?", _do)
    _add_trig(card, "cast", _cast)


@line("whenever you cast a spell, put the cards in your hand on the bottom of your library in any order, then draw "
      "that many cards.")
def _arjun(card, data, text, m):
    def _cast(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player is not ctrl:
            return
        hand = list(ctrl.hand)
        ctrl.hand = []
        for c in hand:
            ctrl.library.insert(0, c)
        ctrl.draw(len(hand), g)
        g.log(f"{perm.name}: {ctrl.name} pone {len(hand)} carta(s) al fondo y roba {len(hand)}")
    _add_trig(card, "cast", _cast)


def _attach(g, eq, host):
    if _live(eq) and _live(host):
        eq.enchanting = host
        _cdb()._grant_to_host(g, eq, host)
        g.log(f"{eq.name} se anexa a {host.name}")


def _is_equipment(pm):
    return "equipment" in {s.lower() for s in pm.card.subtypes} or \
        "equipment" in {s.lower() for s in getattr(pm, "added_subtypes", ())}


def _attach_any_number(g, ctrl, host, pool, prompt):
    items = [(f"{x.name}" + (f" (en {x.enchanting.name})" if getattr(x, "enchanting", None) is not None else ""), x)
             for x in pool if getattr(x, "enchanting", None) is not host]
    if not items:
        return
    _cdb()._multi_pick(g, ctrl, prompt, items, lambda chosen: [_attach(g, x, host) for x in chosen])


@line("vehicles you control become artifact creatures until end of turn. choose a dwarf you control. attach any "
      "number of equipment you control to it.")
def _armed_armored(card, data, text, m):
    def _res(g, ctrl, targets):
        for pm in ctrl.battlefield:
            if pm.has_subtype("vehicle"):
                pm.temp_creature = True
        dwarves = sorted([pm for pm in ctrl.creatures() if pm.has_subtype("dwarf")], key=lambda x: -x.power)

        def _host(d):
            _attach_any_number(g, ctrl, d, [x for x in ctrl.battlefield if _is_equipment(x)],
                               f"Equipos para anexar a {d.name}")
        _cdb()._choose_tgt(g, ctrl, dwarves, "Elegí un Enano que controles", _host)
    card.on_cast_resolve = _res


def _equip_ability(cost_txt, label="Equipar", pick="Equipar"):
    eq = _cdb().build_card_from_data({"name": "Equip Proxy", "type_line": "Artifact — Equipment",
                                      "oracle_text": f"Equip {cost_txt}", "mana_cost": ""})
    ab = next((a for a in (eq.activated_abilities or ()) if str(a.get("label", "")) == pick), None) or \
        next((a for a in (eq.activated_abilities or ()) if str(a.get("label", "")).startswith("Equipar")), None)
    return dict(ab, label=label) if ab else None


def _equipify(card, pred, bonus, equip_costs):
    """'<X> you control are Equipment in addition to their other types and have
    "Equipped creature gets +N/+0" and equip {C}'."""
    abs_ = tuple(x for x in (_equip_ability(*e) for e in equip_costs) if x)
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: pm.controller is src.controller and pred(src, pm), abs_, ("Equipment",)))
    card.static_grants = grants

    def _sm(src, tgt):
        n = sum(1 for x in src.controller.battlefield
                if getattr(x, "enchanting", None) is tgt and pred(src, x))
        return (bonus * n, 0) if n else (0, 0)
    _add_static(card, _sm)


@line('clues you control are equipment in addition to their other types and have "equipped creature gets +2/+0" '
      'and equip {2}.')
def _armed_proof(card, data, text, m):
    _equipify(card, lambda src, pm: pm.has_subtype("clue") or pm.name == "Clue", 2, [("{2}", "Equipar (Pista)")])


@line("whenever ~ and at least one other creature attack, look at the top six cards of your library. you may put a "
      "creature card from among them onto the battlefield tapped and attacking. put the rest on the bottom of your "
      "library in a random order. return that creature to its owner's hand at end of combat.")
def _arthur(card, data, text, m):
    def _att(g, perm, defender=None, **kw):
        ctrl = perm.controller
        decl = [a for a in (getattr(g, "_cur_declared", None) or getattr(g, "_last_declared", None) or ())
                if a.controller is ctrl]
        if len(decl) < 2:
            return
        top = ctrl.library[-6:]
        del ctrl.library[-6:]
        crs = sorted([c for c in top if c.is_creature()], key=lambda c: -(c.power or 0))

        def _put(c):
            if c not in top:
                return
            top.remove(c)
            pm = g.move_to_battlefield(c, ctrl)
            if pm is not None:
                pm.tapped = True
                pm.attacking = perm.attacking if perm.attacking is not None else defender
                cur = getattr(g, "_cur_declared", None)
                if cur is not None and pm not in cur:
                    cur.append(pm)
                g.log(f"{perm.name}: {c.name} entra girada y atacando")
                g.add_temp_trigger("end_combat", lambda gg, _pm=pm, **k: _cdb()._bounce_pm(gg, _pm,
                                                                                          "vuelve a la mano"),
                                   ctrl, until="eot", label=f"{perm.name}: devolver {c.name}")
        try:
            if crs:
                _cdb()._b31_pick_card(g, ctrl, crs, f"{perm.name}: ¿qué criatura entra atacando?", _put)
        finally:
            _cdb()._bottom_random(g, ctrl, top)
    _add_trig(card, "attacks", _att)


@line("{b}, {t}, tap x untapped knights you control: destroy target creature with power x or less.")
def _aryel(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        x = getattr(g, "_ability_x", 0) or 0
        cands = sorted([c for o in g.opponents(ctrl) for c in o.creatures()
                        if c.power <= x and g.can_target(ctrl, c)], key=lambda c: -(c.power + c.toughness))
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: destruí una criatura de fuerza {x} o menos",
                           lambda c: g.destroy(c, perm.name))
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if "power x or less" not in str(ab.get("label", "")).lower())
    _add_ability(card, {"cost": parse_cost("B"), "tap": True, "tap_others": {"type": "knight", "n": "X"},
                        "label": "Destruí una criatura de fuerza X o menos (girá X Caballeros)", "effect": _eff_,
                        "target_spec": None, "target_count": 1})


@line("ruinous ascension — when this creature deals combat damage to a player, sacrifice it. if you do, reveal cards "
      "from the top of your library until you reveal a creature card. put that card onto the battlefield, then "
      "shuffle the rest into your library. if that creature is a demon, it deals damage equal to its power to each "
      "opponent.")
def _aspiring(card, data, text, m):
    def _cd(g, perm, **kw):
        ctrl = perm.controller
        if not _live(perm):
            return
        g.to_graveyard(perm, "sacrificio (Ruinous Ascension)")
        hit, rest = _cdb()._reveal_until(g, ctrl, lambda c: c.is_creature())
        new = g.move_to_battlefield(hit, ctrl) if hit is not None else None
        ctrl.library.extend(rest)
        g.rng.shuffle(ctrl.library)
        if new is not None and new.has_subtype("demon"):
            for o in g.opponents(ctrl):
                g.deal_damage(new, o, max(0, new.power))
    _add_trig(card, "combat_damage_to_player", _cd)


@line("if an opponent would search a library, that player searches the top four cards of that library instead.")
def _mindcensor(card, data, text, m):
    card.opp_search_top = 4


@line("during your turn, each creature assigns combat damage equal to its toughness rather than its power.")
def _baldin_dmg(card, data, text, m):
    card.toughness_damage = "your_turn"


@line("whenever ~ attacks, up to one hundred target creatures each get +0/+x until end of turn, where x is the "
      "number of cards in your hand.")
def _baldin_att(card, data, text, m):
    def _att(g, perm, **kw):
        ctrl = perm.controller
        x = len(ctrl.hand)
        pool = [c for c in ctrl.creatures() if g.can_target(ctrl, c)]
        items = [(f"{c.name} {c.power}/{c.toughness}", c) for c in pool]

        def _done(chosen):
            for c in chosen[:100]:
                if _live(c):
                    _pump(c, 0, x)
            g.log(f"{perm.name}: {len(chosen)} criatura(s) reciben +0/+{x}")
        _cdb()._multi_pick(g, ctrl, f"{perm.name}: criaturas que reciben +0/+{x}", items, _done)
    _add_trig(card, "attacks", _att)


@line("history teacher — sagas you control have read ahead.")
def _barbara(card, data, text, m):
    card.grant_read_ahead = True


@line("whenever a player taps a land for mana, if this creature is tapped, that player adds one mana of any type "
      "that land produced. then that land deals 1 damage to that player.")
def _barbflare(card, data, text, m):
    card.land_tap_bonus = lambda src, land: 1 if src.tapped else 0
    card.land_tap_pain = lambda src, land: bool(src.tapped)


def _shares_color(a, b):
    return bool(_obj_colors(a.card) & _obj_colors(b.card))


def _give_temp_prot(g, pm, qual):
    if getattr(pm, "_temp_prot_turn", None) != g.turn:
        pm._temp_prot = set()
        pm._temp_prot_turn = g.turn
    pm._temp_prot = set(pm._temp_prot) | {qual}


_COLOR_NAME = {"W": "white", "U": "blue", "B": "black", "R": "red", "G": "green"}


def _choose_color(g, ctrl, prompt, fn, bot_pref=None):
    """'Choose a color': el humano elige; el bot el más común entre las criaturas rivales."""
    if _human(g, ctrl):
        _cdb()._human_pick_color(g, ctrl, prompt, fn)
        return
    cnt = {c: 0 for c in "WUBRG"}
    for o in g.opponents(ctrl):
        for pm in o.battlefield:
            for c in _obj_colors(pm.card):
                if c in cnt:
                    cnt[c] += 1
    fn(bot_pref or max("WUBRG", key=lambda c: cnt[c]))


@line("radiance — choose a color. target creature and each other creature that shares a color with it gain "
      "protection from the chosen color until end of turn.")
def _bathe_light(card, data, text, m):
    def _res(g, ctrl, targets):
        tg = next((t for t in (targets or ()) if isinstance(t, Permanent) and _live(t)), None)

        def _with(tgt):
            def _col(c):
                for pm in [x for pl in g.players for x in pl.battlefield if x.is_creature()]:
                    if pm is tgt or _shares_color(pm, tgt):
                        _give_temp_prot(g, pm, _COLOR_NAME[c])
                g.log(f"{card.name}: {tgt.name} y las criaturas que comparten color ganan protección "
                      f"contra el {_cdb()._COLOR_ES[c].lower()}")
            _choose_color(g, ctrl, f"{card.name}: elegí un color", _col)
        if tg is not None:
            _with(tg)
            return
        cands = sorted([c for c in ctrl.creatures() if g.can_target(ctrl, c)], key=lambda c: -c.power)
        _cdb()._choose_tgt(g, ctrl, cands, f"{card.name}: elegí la criatura objetivo", _with)
    card.on_cast_resolve = _res
    card.target_spec = None


@line("when ~ enters, he deals damage equal to his power to each of up to x targets, where x is the number of times "
      "he was kicked.")
def _batroc(card, data, text, m):
    def _etb(g, ctrl, perm):
        x = getattr(perm.card, "_kick_n", 0) or 0
        if x <= 0:
            return
        n = max(0, perm.power)
        cands = sorted([o for o in g.opponents(ctrl) if not o.lost and not o.has_hexproof()],
                       key=lambda o: o.life) + sorted(
            [pm for o in g.opponents(ctrl) for pm in o.battlefield
             if (pm.is_creature() or pm.is_planeswalker()) and g.can_target(ctrl, pm)],
            key=lambda pm: -(pm.power if pm.is_creature() else 0))
        if _human(g, ctrl):
            items = [((o.name if isinstance(o, Player) else _cdb()._tgt_label(g, o)), o) for o in cands]

            def _done(chosen):
                for t in chosen[:x]:
                    g.deal_damage(perm, t, n)
            _cdb()._multi_pick(g, ctrl, f"{perm.name}: hasta {x} objetivo(s) reciben {n} de daño", items, _done)
            return
        # bot: las criaturas rivales que mata, luego rivales
        kill = [c for c in cands if isinstance(c, Permanent) and c.is_creature() and c.toughness - c.damage <= n]
        pls = [c for c in cands if isinstance(c, Player)]
        for t in (kill + pls)[:x]:
            g.deal_damage(perm, t, n)
    _chain(card, "on_etb", _etb)


@line("flashback—tap three untapped white creatures you control.")
def _battle_screech(card, data, text, m):
    card.gy_play = {"mode": "flashback", "cost": Cost(0, ()), "after": "exile",
                    "tap_n": (3, lambda pm: pm.is_creature() and "W" in _obj_colors(pm.card))}


@line("when this creature dies, you may pay an amount of {e} equal to target nonland permanent's mana value. when "
      "you do, destroy that permanent.")
def _behemoth_vault(card, data, text, m):
    def _death(g, ctrl, perm):
        e = getattr(ctrl, "energy", 0)
        cands = sorted([pm for o in g.opponents(ctrl) for pm in o.battlefield
                        if not pm.card.is_land() and _cmc(pm) <= e and g.can_target(ctrl, pm)],
                       key=lambda pm: -_cmc(pm))

        def _pay(pm):
            v = _cmc(pm)
            if getattr(ctrl, "energy", 0) < v or not _live(pm):
                return
            ctrl.energy -= v
            g.log(f"{ctrl.name} paga {v} de energía: {perm.name} destruye {pm.name}")
            g.destroy(pm, perm.name)
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: ¿qué permanente destruís pagando su VM en energía?",
                           _pay, allow_none=True)
    _chain(card, "on_death", _death)


def _kind_grant(card, kws, pred, scope="you", others=False):
    card.kind_grants = tuple(getattr(card, "kind_grants", ()) or ()) + ((pred, set(kws), scope, others),)


@line("creatures you control have skulk.")
def _behind_scenes(card, data, text, m):
    _kind_grant(card, {"skulk"}, lambda pm: pm.is_creature())


@line("master of machines — {t}, tap x untapped creatures you control: look at the top x cards of your library. you "
      "may reveal an artifact card from among them and put it into your hand. put the rest on the bottom of your "
      "library in a random order.")
def _cawl(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        x = getattr(g, "_ability_x", 0) or 0
        if x <= 0:
            return
        top = ctrl.library[-x:]
        del ctrl.library[-x:]
        arts = sorted([c for c in top if "artifact" in _types(c)], key=lambda c: -_cmc(c))

        def _take(c):
            if c in top:
                top.remove(c)
                ctrl.hand.append(c)
                g.log(f"{perm.name}: {ctrl.name} revela {c.name} y lo pone en su mano")
        try:
            _cdb()._b31_pick_card(g, ctrl, arts, f"{perm.name}: ¿qué artefacto ponés en tu mano?", _take)
        finally:
            _cdb()._bottom_random(g, ctrl, top)
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if "top x cards" not in str(ab.get("label", "")).lower())
    _add_ability(card, {"cost": Cost(0, ()), "tap": True, "tap_others": {"type": "creature", "n": "X"},
                        "label": "Mirá las X de arriba y tomá un artefacto (girá X criaturas)", "effect": _eff_,
                        "target_spec": None, "target_count": 1})


@line("equipped creature has base power and toughness 10/10.")
def _belt_giant(card, data, text, m):
    card.aura_pt_set = (10, 10)


@line("cast this spell only before combat or during combat before blockers are declared.")
def _before_blockers(card, data, text, m):
    card.cast_only_if = lambda g, p: (getattr(g, "_combat_done_turn", None) != g.turn
                                      and not getattr(g, "_blocks_done", False))
    card.cast_windows = ("begin_combat", "declare_attackers")


@line("roll two d20 and ignore the lower roll.")
def _berserker(card, data, text, m):
    rows = []
    for ln in (data.get("oracle_text") or "").split("\n"):
        mm = re.match(r"\s*(\d+)\s*[—–-]\s*(\d+)\s*\|\s*(.+)$", ln)
        if mm:
            rows.append((int(mm.group(1)), int(mm.group(2)), mm.group(3).strip().lower()))

    def _res(g, ctrl, targets):
        r = max(_roll(g, ctrl, 20), _roll(g, ctrl, 20))
        g.log(f"{card.name}: resultado {r}")
        row = next((t for lo, hi, t in rows if lo <= r <= hi), "")
        if row.startswith("choose any number of creatures. they block this turn if able"):
            mine = max((c.power for c in ctrl.creatures()), default=0)
            pool = [c for pl in g.players for c in pl.creatures()]
            items = [(_cdb()._tgt_label(g, c), c) for c in pool]
            if _human(g, ctrl):
                _cdb()._multi_pick(g, ctrl, "Elegí criaturas: bloquean este turno si pueden", items,
                                   lambda ch: [setattr(c, "_mb_turn", g.turn) for c in ch])
            else:
                for c in pool:
                    if c.controller is not ctrl and c.toughness <= mine:
                        c._mb_turn = g.turn
        elif row.startswith("you choose which creatures block this turn"):
            # quien lo lanzó elige qué criaturas bloquean este turno y cómo (cada defensor que no
            # sea él): el mismo elector de bloqueos que Odric / "you choose which creatures block"
            import fx_f
            fx_f._set_chooser(g, "block", ("turn", g.turn), ctrl, fx_f._chooser_block(ctrl))
            g.log(f"{ctrl.name} decide qué criaturas bloquean este turno y cómo")
    card.on_cast_resolve = _res


def _cascade_next_spell(g, pl, label):
    """'The next spell they cast this turn has cascade'."""
    entry = {"event": "cast", "owner": pl, "until": "eot", "turn": g.turn, "label": label}

    def _f(gg, player=None, card=None, **kw):
        if player is not pl or card is None or entry not in gg.temp_triggers:
            return
        gg.temp_triggers.remove(entry)
        gg.log(f"{card.name} tiene cascada ({label})")
        _cdb()._cascade_effect(_cmc(card))(gg, pl)
    entry["fn"] = _f
    g.temp_triggers.append(entry)


@line('enchanted permanent has "{t}: target player adds two mana of any one color. the next spell they cast this '
      'turn has cascade."')
def _bigger_inside(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        def _go(pl):
            _cdb()._add_mana_any(g, pl, 2, one_color=True, src_name=perm.name)
            _cascade_next_spell(g, pl, "Bigger on the Inside")
        _cdb()._pick_player(g, ctrl, _go, include_self=True, bot=lambda cands: ctrl)
    ab = {"cost": Cost(0, ()), "tap": True, "label": "Un jugador agrega dos manás; su próximo hechizo tiene cascada",
          "effect": _eff_, "target_spec": None, "target_count": 1}
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: getattr(src, "enchanting", None) is pm, (ab,), ()))
    card.static_grants = grants


@line("whenever another zombie you control enters, you may tap target artifact or creature.")
def _binding_mummy(card, data, text, m):
    def _etb(g, perm, subject=None, **kw):
        ctrl = perm.controller
        if subject is None or subject is perm or subject.controller is not ctrl or not subject.has_subtype("zombie"):
            return
        cands = sorted([pm for o in g.opponents(ctrl) for pm in o.battlefield
                        if (pm.is_creature() or "artifact" in pm.card.types) and not pm.tapped
                        and g.can_target(ctrl, pm)], key=lambda pm: -(pm.power if pm.is_creature() else 0))

        def _tap(pm):
            pm.tapped = True
            g.log(f"{perm.name}: gira {pm.name}")
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: ¿girar un artefacto o criatura?", _tap, allow_none=True)
    _add_trig(card, "etb", _etb)


@line("creatures you control are artifacts in addition to their other types. the same is true for creature spells "
      "you control and creature cards you own that aren't on the battlefield.")
def _biotransference(card, data, text, m):
    def _hook(g, perm):
        ctrl = perm.controller
        marked = perm.__dict__.setdefault("_bio_marked", {})
        want = []
        for zone in (ctrl.hand, ctrl.library, ctrl.graveyard, ctrl.exile, ctrl.command):
            want.extend(c for c in zone if "creature" in getattr(c, "types", ()))
        want.extend(o.source for o in g.stack if getattr(o, "controller", None) is ctrl
                    and hasattr(getattr(o, "source", None), "types") and "creature" in o.source.types)
        want.extend(pm.card for pm in ctrl.battlefield if pm.is_creature())
        wid = {id(c) for c in want}
        for k, c in list(marked.items()):
            if k not in wid:
                c.types = set(c.types) - {"artifact"}
                del marked[k]
        for c in want:
            if "artifact" not in c.types:
                c.types = set(c.types) | {"artifact"}
                marked[id(c)] = c

    def _leave(g, ctrl, perm):
        for c in (perm.__dict__.get("_bio_marked") or {}).values():
            c.types = set(c.types) - {"artifact"}
        perm._bio_marked = {}
    card.sba_hook = _hook
    _chain(card, "on_leave", _leave)


@line("as this enchantment enters, choose two players.")
def _bitter_feud_choose(card, data, text, m):
    def _etb(g, ctrl, perm):
        perm._feud = None
        live = [p for p in g.players if not p.lost]
        if len(live) < 2:
            return

        def _set(a, b):
            perm._feud = (a, b)
            g.log(f"{perm.name}: elige a {a.name} y {b.name}")
        if _human(g, ctrl):
            def _first(a):
                _ask(g, ctrl, f"{perm.name}: elegí el segundo jugador", [(p.name, p) for p in live if p is not a],
                     lambda b: _set(a, b))
            _ask(g, ctrl, f"{perm.name}: elegí el primer jugador", [(p.name, p) for p in live], _first)
            return
        opps = sorted([o for o in live if o is not ctrl], key=lambda o: -sum(c.power for c in o.creatures()))
        # bot: los dos rivales más fuertes (que se peleen entre ellos); con uno solo, vos y él
        _set(*(opps[:2] if len(opps) >= 2 else [ctrl, opps[0]]))
    _chain(card, "on_etb", _etb)
    # el daño entre los dos elegidos se duplica (reemplaza el doblador global del parser)
    if getattr(card, "damage_double", None) == "all":
        card.damage_double = None

    def _dmg(g, src, source, target, amount):
        pair = getattr(src, "_feud", None)
        if not pair or amount <= 0:
            return target, amount
        sctl = source.controller if isinstance(source, Permanent) else getattr(g, "_fx_controller", None)
        tctl = target if isinstance(target, Player) else getattr(target, "controller", None)
        a, b = pair
        if (sctl is a and tctl is b) or (sctl is b and tctl is a):
            return target, amount * 2
        return target, amount
    card.dmg_fn = _dmg


@line("at the beginning of each player's first main phase, if this artifact is untapped, that player adds {c} for "
      "each artifact they control.")
def _blinkmoth_urn(card, data, text, m):
    def _m1(g, perm, active=None, **kw):
        if active is None or perm.tapped:
            return
        n = sum(1 for pm in active.battlefield if "artifact" in pm.card.types)
        if n:
            txt = active.add_mana("C" * n, g)
            g.log(f"{perm.name}: {active.name} agrega {txt}")
    _add_trig(card, "each_main1", _m1)


@line("when this artifact enters, support x.")
def _blitzball(card, data, text, m):
    def _etb(g, ctrl, perm):
        x = max(0, getattr(g, "spell_x", 0) or 0)
        if x:
            _run(f"support {x}.", g, ctrl, perm)
    _chain(card, "on_etb", _etb)


@line("kicker—tap an untapped vampire you control.")
def _blood_tribute_kick(card, data, text, m):
    card._kicker_tap = (1, lambda pm: pm.is_creature() and pm.has_subtype("vampire"), "un Vampiro que controles")


@line("target opponent loses half their life, rounded up. if this spell was kicked, you gain life equal to the life "
      "lost this way.")
def _blood_tribute(card, data, text, m):
    def _res(g, ctrl, targets):
        tg = next((t for t in (targets or ()) if isinstance(t, Player) and t is not ctrl), None)

        def _go(o):
            before = o.life
            o.life -= (max(0, o.life) + 1) // 2
            lost = max(0, before - o.life)
            g.log(f"{card.name}: {o.name} pierde {lost} de vida")
            if getattr(card, "_kicked", False) and lost:
                g.gain_life(ctrl, lost)
        if tg is not None:
            _go(tg)
        else:
            _cdb()._pick_opponent(g, ctrl, _go)
    card.on_cast_resolve = _res


def _retarget(g, ctrl, obj, only_if=None):
    """'Choose new targets for <spell/ability>': cambia en el lugar los objetivos del
    objeto de la pila por otros legales del mismo tipo. El humano elige cada uno; el bot
    redirige lo que apunta a lo suyo hacia un rival."""
    tg = getattr(obj, "targets", None)
    if not tg:
        return False
    changed = False
    caster = getattr(obj, "controller", None) or ctrl
    for i, t in enumerate(list(tg)):
        if isinstance(t, Player):
            alts = [p for p in g.players if p is not t and not p.lost]
        elif isinstance(t, Permanent):
            def _same(pm, _t=t):
                if _t.is_creature():
                    return pm.is_creature()
                return bool(set(pm.card.types) & set(_t.card.types))
            alts = [pm for pl in g.players for pm in pl.battlefield if pm is not t and _same(pm)
                    and g.can_target(caster, pm)]
        else:
            continue
        if only_if is not None and not only_if(t):
            continue
        if not alts:
            continue
        mine = (t is ctrl) or (isinstance(t, Permanent) and t.controller is ctrl)
        if _human(g, ctrl):
            opts = [("Dejar " + getattr(t, "name", "?"), t)] + [
                ((_cdb()._tgt_label(g, a) if isinstance(a, Permanent) else a.name), a) for a in alts]

            def _set(v, _i=i, _tg=tg):
                if v is not None and _i < len(_tg):
                    _tg[_i] = v
                    g.log(f"nuevo objetivo: {getattr(v, 'name', '?')}")
            _ask(g, ctrl, f"Nuevo objetivo para {getattr(getattr(obj, 'source', None), 'name', 'el hechizo')}",
                 opts, _set)
            changed = True
            continue
        harmful = caster is not ctrl
        if mine and harmful:
            opp_alts = [a for a in alts if (a is not ctrl and not isinstance(a, Permanent))
                        or (isinstance(a, Permanent) and a.controller is not ctrl)]
            if opp_alts:
                new = max(opp_alts, key=lambda a: (a.power + a.toughness) if isinstance(a, Permanent)
                          and a.is_creature() else (_cmc(a) if isinstance(a, Permanent) else -a.life))
                tg[i] = new
                changed = True
                g.log(f"{ctrl.name} redirige un objetivo a {getattr(new, 'name', '?')}")
    return changed


@line("when this creature is turned face up, you may choose new targets for any number of other spells and/or "
      "abilities.")
def _boltbender(card, data, text, m):
    def _up(g, perm, subject=None, player=None, **kw):
        if subject is not perm:
            return
        for obj in list(g.stack):
            if getattr(obj, "source", None) is perm or getattr(obj, "perm", None) is perm:
                continue
            _retarget(g, perm.controller, obj)
    _add_trig(card, "turned_face_up", _up)


@line("whenever you discard a land card, add {b}{b}.")
def _bone_miser(card, data, text, m):
    def _disc(g, perm, player=None, card=None, **kw):
        if player is perm.controller and card is not None and card.is_land():
            perm.controller.add_mana("BB", g)
            g.log(f"{perm.name}: {player.name} agrega {{B}}{{B}}")
    _add_trig(card, "discarded", _disc)


@line("whenever this creature becomes the target of a spell, this creature deals 2 damage to that spell's controller.")
def _bonecrusher(card, data, text, m):
    def _bt(g, perm, caster=None, **kw):
        if caster is not None and not caster.lost:
            g.deal_damage(perm, caster, 2)
    _add_trig(card, "becomes_target_spell", _bt)


# --------------------------------------------------------------------------- #
# B (cont.) – C
# --------------------------------------------------------------------------- #

@line("when this creature enters, each player may discard a card. each player who discarded a card this way may "
      "search their library for a basic land card, reveal it, put it into their hand, then shuffle.")
def _borderland(card, data, text, m):
    def _etb(g, ctrl, perm):
        search = _cdb()._search_library_effect(lambda c: c.is_land() and "basic" in c.supertypes,
                                               label="una tierra básica")
        order = [ctrl] + [o for o in g.opponents(ctrl)]
        for pl in [p for p in order if not p.lost and p.hand]:
            if _human(g, pl):
                def _pick(c, _pl=pl):
                    if c in _pl.hand:
                        _pl.hand.remove(c)
                        g.discard_card(_pl, c)
                        _may(g, _pl, "¿Buscar una tierra básica y ponerla en tu mano?", lambda: search(g, _pl))
                _cdb()._route_choice(g, pl, lambda _pl=pl: _cdb()._human_target_choice(
                    g, _pl, "etb_target", f"{perm.name}: ¿descartás una carta para buscar una tierra básica?",
                    [(c.name, c) for c in _pl.hand], _pick, allow_none=True), lambda: None)
                continue
            lands = sum(1 for x in pl.battlefield if x.card.is_land())
            if lands >= 7 or not any(c.is_land() and "basic" in c.supertypes for c in pl.library):
                continue
            worst = max(pl.hand, key=lambda c: (_cmc(c) - lands if not c.is_land() else -99))
            if not worst.is_land() and _cmc(worst) > lands + 2:
                pl.hand.remove(worst)
                g.discard_card(pl, worst)
                search(g, pl)
    _chain(card, "on_etb", _etb)


@line("choose a color. white creatures you control gain protection from the chosen color until end of turn.")
def _brave_elements(card, data, text, m):
    def _res(g, ctrl, targets):
        def _col(c):
            for pm in ctrl.creatures():
                if "W" in _obj_colors(pm.card):
                    _give_temp_prot(g, pm, _COLOR_NAME[c])
            g.log(f"{card.name}: tus criaturas blancas ganan protección contra el {_cdb()._COLOR_ES[c].lower()}")
        _choose_color(g, ctrl, f"{card.name}: elegí un color", _col)
    card.on_cast_resolve = _res


@line("each creature you control can block an additional creature each combat.")
def _brave_sands(card, data, text, m):
    card.grant_extra_blocks = 1


@line("when enchanted creature deals combat damage to a player, sacrifice it and attach this aura to a creature you "
      "control. if you do, untap all creatures you control and after this phase, there is an additional combat phase.")
def _breath_fury(card, data, text, m):
    def _cd(g, aura, host=None, **kw):
        ctrl = aura.controller
        host = host or getattr(aura, "enchanting", None)
        if host is None or not _live(host):
            return
        g.to_graveyard(host, "sacrificio (Breath of Fury)")
        cands = sorted([c for c in ctrl.creatures() if c is not host], key=lambda c: -c.power)

        def _att(c):
            if not _live(aura) or not _live(c):
                return
            aura.enchanting = c
            g.log(f"{aura.name} se anexa a {c.name}")
            for pm in ctrl.creatures():
                pm.tapped = False
            g.extra_combats += 1
            g.log(f"{aura.name}: se enderezan tus criaturas y hay una fase de combate adicional")
        if not _live(aura):
            return
        _cdb()._choose_tgt(g, ctrl, cands, f"{aura.name}: ¿a qué criatura la anexás?", _att, announce=False)
    card.host_cdmg = True
    _add_trig(card, "combat_damage_to_player", _cd)


@line("you may cast spirit spells as though they had flash.")
def _breath_sleepless(card, data, text, m):
    card.grant_flash = lambda g, src, pl, c: "spirit" in {x.lower() for x in getattr(c, "subtypes", ())} \
        or bool(getattr(c, "changeling", False))


@line("each creature you control that's a food or a golem gets +2/+2 and has trample.")
def _brenard(card, data, text, m):
    def _fg(pm):
        return pm.is_creature() and (pm.has_subtype("food") or pm.has_subtype("golem"))
    _add_static(card, lambda src, tgt: (2, 2) if tgt.controller is src.controller and _fg(tgt) else (0, 0))
    _kind_grant(card, {"trample"}, _fg)


@line("when this creature is turned face up, each opponent skips their next untap step.")
def _brine(card, data, text, m):
    def _up(g, perm, subject=None, **kw):
        if subject is not perm:
            return
        for o in g.opponents(perm.controller):
            o._skip_untap = o.__dict__.get("_skip_untap", 0) + 1
        g.log(f"{perm.name}: cada rival salta su próximo paso de enderezar")
    _add_trig(card, "turned_face_up", _up)


def _cdmg_groups(perm, hits, pred=None):
    """Del resumen de un paso de daño de combate: {jugador: daño total} hecho por
    criaturas del controlador de `perm` que cumplen `pred`."""
    out = {}
    for src, tgt, n in hits:
        if isinstance(tgt, Player) and isinstance(src, Permanent) and src.controller is perm.controller \
                and (pred is None or pred(src)):
            out[tgt] = out.get(tgt, 0) + n
    return out


@line("whenever one or more dragons you control deal combat damage to a player, you may put a permanent card with "
      "mana value less than or equal to that damage from your hand onto the battlefield.")
def _broodcaller(card, data, text, m):
    def _cdd(g, perm, hits=(), **kw):
        ctrl = perm.controller
        for pl, n in _cdmg_groups(perm, hits, lambda s: s.has_subtype("dragon")).items():
            pool = sorted([c for c in ctrl.hand if _is_perm_card(c) and _cmc(c) <= n], key=lambda c: -_cmc(c))

            def _put(c):
                if c in ctrl.hand:
                    ctrl.hand.remove(c)
                    g.move_to_battlefield(c, ctrl)
                    g.log(f"{perm.name}: {ctrl.name} pone {c.name} en el campo")
            _cdb()._b31_pick_card(g, ctrl, pool, f"{perm.name}: ¿qué permanente (VM ≤ {n}) ponés en el campo?", _put)
    _add_trig(card, "combat_damage_done", _cdd)


@pattern(r"encore ((?:\{[^}]+\})+)")
def _encore(card, data, text, m):
    cost = parse_cost(_cdb().mana_cost_to_str(m.group(1)))

    def _eff_(g, ctrl, c):
        for o in [x for x in g.opponents(ctrl) if not x.lost]:
            tok = g.move_to_battlefield(_copy.deepcopy(getattr(c, "_real", None) or c), ctrl, is_token=True)
            if tok is None:
                continue
            tok.temp_keywords.add("haste")
            tok.must_attack = True
            tok._forced_def = (g.turn, o)
            g.delayed_end.append(lambda gg, _t=tok: gg.to_graveyard(_t, "encore") if _live(_t) else None)
        g.log(f"{ctrl.name}: encore de {c.name}")
    card.gy_abilities = tuple(getattr(card, "gy_abilities", ()) or ()) + (
        {"cost": cost, "label": "Encore", "effect": _eff_, "exile_self": True, "sorcery_speed": True},)


@line("whenever you get one or more {e} during your turn, creatures you control get +1/+1 until end of turn.")
def _brotherhood_scribe(card, data, text, m):
    def _en(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player is not ctrl or not _ctrl_turn(g, ctrl):
            return
        for pm in ctrl.creatures():
            _pump(pm, 1, 1)
        g.log(f"{perm.name}: tus criaturas reciben +1/+1")
    _add_trig(card, "energy_gained", _en)


def _animate_eot(g, pm, p, t, kws=(), subs=(), keep_types=True):
    pm._temp_base = (g.turn, (p, t))
    pm.temp_creature = True
    pm.temp_keywords |= set(kws)
    pm.temp_subtypes |= set(subs)


@line("whenever this enchantment or another enchantment you control enters, until end of turn, this enchantment "
      "becomes a legendary 6/6 nightmare god creature with menace and deathtouch. it's still an enchantment.")
def _cacophony(card, data, text, m):
    def _etb(g, perm, subject=None, **kw):
        if subject is None or subject.controller is not perm.controller or "enchantment" not in subject.card.types:
            return
        _animate_eot(g, perm, 6, 6, ("menace", "deathtouch"), ("Nightmare", "God"))
        # "becomes a LEGENDARY 6/6 …" mientras siga siendo ese permanente, hasta el fin del turno
        perm.card.legendary_if = (lambda _pm=perm, _t=g.turn: _pm.game is not None and _pm.game.turn == _t
                                  and _pm in _pm.controller.battlefield)
        g.log(f"{perm.name} se vuelve una criatura legendaria 6/6 hasta el fin del turno")
    _add_trig(card, "etb", _etb)


@line("at the beginning of your upkeep, choose target nonland permanent you control and up to two target nonland "
      "permanents you don't control. destroy one of them at random.")
def _capricious_efreet(card, data, text, m):
    def _upk(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return
        mine = sorted([pm for pm in ctrl.battlefield if not pm.card.is_land() and g.can_target(ctrl, pm)],
                      key=lambda pm: (pm is not perm, _cmc(pm), pm.is_token is False))
        theirs = sorted([pm for o in g.opponents(ctrl) for pm in o.battlefield
                         if not pm.card.is_land() and g.can_target(ctrl, pm)], key=lambda pm: -_cmc(pm))
        if not mine:
            return
        chosen = []

        def _fin():
            if chosen:
                v = g.rng.choice(chosen)
                g.log(f"{perm.name}: se destruye {v.name} (al azar)")
                g.destroy(v, perm.name)

        def _own(pm):
            chosen.append(pm)
            if _human(g, ctrl):
                def _step(k):
                    live = [x for x in theirs if x not in chosen and _live(x)]
                    if k <= 0 or not live:
                        _fin()
                        return
                    _cdb()._human_target_choice(g, ctrl, "etb_target", f"{perm.name}: permanente rival ({3 - k}/2)",
                                                [(_cdb()._tgt_label(g, x), x) for x in live],
                                                lambda x: (chosen.append(x), _step(k - 1)), allow_none=True,
                                                on_none=_fin)
                _step(2)
            else:
                chosen.extend(theirs[:2])
                _fin()
        # bot: su permanente no-tierra más barato (nunca Efreet si hay otro) + los dos mejores rivales
        if _human(g, ctrl):
            _cdb()._route_choice(g, ctrl, lambda: _cdb()._human_target_choice(
                g, ctrl, "etb_target", f"{perm.name}: elegí un permanente no tierra tuyo",
                [(_cdb()._tgt_label(g, x), x) for x in mine], _own), lambda: _own(mine[0]))
        else:
            _own(mine[0])
    _add_trig(card, "upkeep", _upk)


@line("whenever a creature you control becomes tapped during your turn, if it's the first time that creature has "
      "become tapped this turn, untap it.")
def _captain_america(card, data, text, m):
    def _tap(g, perm, subject=None, player=None, **kw):
        ctrl = perm.controller
        if subject is None or subject.controller is not ctrl or not subject.is_creature() or not _ctrl_turn(g, ctrl):
            return
        if getattr(subject, "_first_tap_turn", None) == g.turn:
            return
        subject._first_tap_turn = g.turn
        if subject.tapped:
            subject.tapped = False
            g.log(f"{perm.name}: {subject.name} se endereza")

    def _tapped_now(g, perm, subject=None, **kw):
        _tap(g, perm, subject=subject, **kw)
    _add_trig(card, "perm_tapped", _tapped_now)


@line("cosmic awareness — as long as an opponent has cast a spell this turn, you may cast spells as though they had "
      "flash.")
def _marvell(card, data, text, m):
    card.grant_flash = lambda g, src, pl, c: any(getattr(o, "spells_cast_turn", 0) > 0 for o in g.opponents(pl))


@line("at the beginning of each of your main phases, if you haven't added mana with this ability this turn, you may "
      "add x mana of any one color, where x is the number of islands target opponent controls.")
def _carpet(card, data, text, m):
    def _main(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl) or getattr(perm, "_carpet_turn", None) == g.turn:
            return
        opps = [o for o in g.opponents(ctrl) if not o.lost and not o.has_hexproof()]
        if not opps:
            return

        def _go(o):
            x = sum(1 for pm in o.battlefield if pm.card.is_land() and pm.has_subtype("island"))
            if x <= 0:
                return
            perm._carpet_turn = g.turn
            g.log(f"{perm.name}: {o.name} controla {x} Islas")
            _cdb()._add_mana_any(g, ctrl, x, one_color=True, src_name=perm.name)
        _cdb()._pick_player(g, ctrl, _go, include_self=False,
                            bot=lambda cands: max(cands, key=lambda o: sum(
                                1 for pm in o.battlefield if pm.card.is_land() and pm.has_subtype("island"))))
    _add_trig(card, "main1", _main)
    _add_trig(card, "main2", _main)


@line("whenever you attack with one or more elves, scry 1.")
def _celeborn_scry(card, data, text, m):
    def _att(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return
        if any(a.controller is ctrl and a.has_subtype("elf") for a in (getattr(g, "_last_declared", None) or ())):
            _scry(g, ctrl, 1)
    _add_trig(card, "you_attack", _att)


@line("whenever you scry, ~ gets +1/+1 until end of turn for each card looked at while scrying this way.")
def _celeborn_pump(card, data, text, m):
    def _sc(g, perm, player=None, looked=0, **kw):
        if player is perm.controller and looked:
            _pump(perm, looked, looked)
            g.log(f"{perm.name} recibe +{looked}/+{looked}")
    _add_trig(card, "scry", _sc)


@line("each creature you control with power 4 or greater can't be blocked by more than one creature.")
def _challenger_troll(card, data, text, m):
    card.grant_max_blockers = (1, lambda pm: pm.is_creature() and pm.power >= 4)


@line("full party — whenever you attack with eight or more creatures, those creatures get +4/+4 until end of turn.")
def _champions_full(card, data, text, m):
    def _att(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return
        decl = [a for a in (getattr(g, "_last_declared", None) or ()) if a.controller is ctrl and _live(a)]
        if len(decl) >= 8:
            for a in decl:
                _pump(a, 4, 4)
            g.log(f"{perm.name}: los {len(decl)} atacantes reciben +4/+4")
    _add_trig(card, "you_attack", _att)


@line("−x: ~ deals x damage to each creature.")
def _chandra_flamecaller(card, data, text, m):
    def _eff_(g, ctrl, perm):
        x = getattr(g, "_loyalty_x", 0) or 0
        if x <= 0:
            return
        for pm in [c for pl in g.players for c in pl.battlefield if c.is_creature()]:
            g.deal_damage(perm, pm, x)
        g.log(f"{perm.name} hace {x} de daño a cada criatura")

    def _bot_x(g, perm):
        loy = perm.counters.get("loyalty", 0)
        best, best_v = 0, 0
        for x in range(1, loy + 1):
            v = sum((_cmc(c) + 1) * (1 if c.controller is not perm.controller else -1)
                    for pl in g.players for c in pl.creatures() if c.toughness - c.damage <= x)
            v -= 2 if x == loy else 0
            if v > best_v:
                best, best_v = x, v
        return best
    _eff_._minus_x = _bot_x
    card.loyalty_abilities = tuple(card.loyalty_abilities or ()) + ((0, _eff_),)
    card.loyalty_texts = tuple(card.loyalty_texts or ()) + ("−X: deals X damage to each creature.",)


@pattern(r"replicate ((?:\{[^}]+\})+)")
def _replicate_mana(card, data, text, m):
    syms = re.findall(r"\{([^}]+)\}", m.group(1))
    n = sum(int(x) if x.isdigit() else 1 for x in syms)
    if n > 0 and not getattr(card, "_replicate_cost", 0):
        card._replicate_cost = n


@pattern(r"replicate—tap an untapped ([a-z]+) you control\.?")
def _replicate_tap(card, data, text, m):
    sub = m.group(1)
    card._replicate_tap = lambda pm, _s=sub: pm.is_creature() and pm.has_subtype(_s)


def _return_dead_to_bf(g, dead, new_ctrl):
    """Devuelve la carta de la criatura que murió (si sigue en un cementerio) al campo."""
    real = getattr(dead.card, "_real", None) or dead.card
    if getattr(dead, "is_token", False):
        return None
    for pl in g.players:
        if real in pl.graveyard:
            pl.graveyard.remove(real)
            return g.move_to_battlefield(real, new_ctrl)
    return None


@line("when enchanted creature dies, return it to the battlefield under your control.")
def _changing_loyalty(card, data, text, m):
    def _dies(g, aura, subject=None, **kw):
        h = subject or getattr(g, "_trigger_subject", None)
        if h is not None:
            pm = _return_dead_to_bf(g, h, aura.controller)
            if pm is not None:
                g.log(f"{aura.name}: {pm.name} vuelve al campo bajo el control de {aura.controller.name}")
    _add_trig(card, "enchanted_dies", _dies)


def _destroy_one_random_each_opp(g, ctrl, src):
    """'For each opponent, choose a nonland permanent that player controls. Destroy one
    of them chosen at random.'"""
    chosen = []
    opps = [o for o in g.opponents(ctrl) if not o.lost]

    def _fin():
        if chosen:
            v = g.rng.choice(chosen)
            g.log(f"{src.name}: se destruye {v.name} (al azar)")
            g.destroy(v, src.name)

    def _step(i):
        if i >= len(opps):
            _fin()
            return
        pool = sorted([pm for pm in opps[i].battlefield if not pm.card.is_land()], key=lambda pm: -_cmc(pm))
        if not pool:
            _step(i + 1)
            return
        if _human(g, ctrl):
            _cdb()._human_target_choice(g, ctrl, "etb_target", f"{src.name}: elegí un permanente de {opps[i].name}",
                                        [(_cdb()._tgt_label(g, x), x) for x in pool],
                                        lambda x: (chosen.append(x), _step(i + 1)))
        else:
            chosen.append(pool[0])
            _step(i + 1)
    if _human(g, ctrl):
        _cdb()._route_choice(g, ctrl, lambda: _step(0), lambda: None)
    else:
        _step(0)


@line("battle cannon — when this creature enters or dies, for each opponent, choose a nonland permanent that player "
      "controls. destroy one of them chosen at random.")
def _chaos_defiler(card, data, text, m):
    _chain(card, "on_etb", lambda g, c, p: _destroy_one_random_each_opp(g, c, p))
    _chain(card, "on_death", lambda g, c, p: _destroy_one_random_each_opp(g, c, p))


def _exchange_control(g, a, b):
    if not (_live(a) and _live(b)) or a.controller is b.controller:
        return
    pa, pb = a.controller, b.controller
    _steal(g, pb, a)
    _steal(g, pa, b)


@line("when this creature is turned face up, you may exchange control of target creature you control and target "
      "creature an opponent controls.")
def _chromeshell(card, data, text, m):
    def _up(g, perm, subject=None, **kw):
        if subject is not perm:
            return
        ctrl = perm.controller
        mine = sorted([c for c in ctrl.creatures() if g.can_target(ctrl, c)], key=lambda c: c.power + c.toughness)
        theirs = sorted([c for o in g.opponents(ctrl) for c in o.creatures() if g.can_target(ctrl, c)],
                        key=lambda c: -(c.power + c.toughness))
        if not mine or not theirs:
            return
        if _human(g, ctrl):
            def _pick_mine(a):
                _cdb()._human_target_choice(g, ctrl, "etb_target", f"{perm.name}: criatura rival",
                                            [(_cdb()._tgt_label(g, x), x) for x in theirs],
                                            lambda b: _exchange_control(g, a, b))
            _cdb()._route_choice(g, ctrl, lambda: _cdb()._human_target_choice(
                g, ctrl, "etb_target", f"{perm.name}: ¿intercambiar el control? Elegí tu criatura",
                [(_cdb()._tgt_label(g, x), x) for x in mine], _pick_mine, allow_none=True), lambda: None)
            return
        a, b = mine[0], theirs[0]
        if b.power + b.toughness > a.power + a.toughness:
            _exchange_control(g, a, b)
    _add_trig(card, "turned_face_up", _up)


@line("whenever this land becomes tapped, it deals 1 damage to you.")
def _city_brass(card, data, text, m):
    def _t(g, perm, **kw):
        g.deal_damage(perm, perm.controller, 1)
    _add_trig(card, "becomes_tapped", _t)


@line("impossible girl — if ~ is your commander, choose a color before the game begins. ~ is the chosen color.")
def _clara_color(card, data, text, m):
    def _etb(g, ctrl, perm):
        c = perm.card
        if not ctrl.is_commander(c) or getattr(c, "_clara_color", None):
            return

        def _set(col):
            c._clara_color = col
            c.colors = {col}
            g.log(f"{c.name} es de color {_cdb()._COLOR_ES[col].lower()}")
        cnt = {k: 0 for k in "WUBRG"}
        for x in list(ctrl.library) + list(ctrl.hand):
            for col in _obj_colors(x):
                if col in cnt:
                    cnt[col] += 1
        if _human(g, ctrl):
            _cdb()._human_pick_color(g, ctrl, f"{c.name}: elegí su color", _set)
        else:
            _set(max("WUBRG", key=lambda k: cnt[k]))
    _chain(card, "on_etb", _etb)
    card.clara_choose_color = True


@line("if a triggered ability of a doctor you control triggers, that ability triggers an additional time.")
def _clara_doctor(card, data, text, m):
    card.trig_double = lambda g, src, perm, event, kw: perm.controller is src.controller and perm.has_subtype("doctor")


@line("{6}, roll a d8: monstrosity x, where x is the result.")
def _clay_golem(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        x = _roll(g, ctrl, 8)
        g.log(f"{perm.name}: sale {x} en el d8")
        if getattr(perm, "monstrous", False):
            return
        g.add_counters(perm, "+1/+1", x)
        perm.monstrous = True
        g._push_self_trigger(perm, "monstrous", "se vuelve monstruosa", amount=x)
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if "monstrosity" not in str(ab.get("label", "")).lower())
    _add_ability(card, {"cost": parse_cost("6"), "tap": False, "label": "Tirá un d8: monstruosidad X",
                        "effect": _eff_, "target_spec": None, "target_count": 1})


def _sliver_grant(card, ab_text):
    abs_ = tuple(_cdb()._parse_activated(ab_text, "~"))
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: pm.has_subtype("sliver"), abs_, ()))
    card.static_grants = grants


@line('all slivers have "{2}: regenerate this permanent."')
def _clot_sliver(card, data, text, m):
    _sliver_grant(card, "{2}: Regenerate this permanent.")


@line('all slivers have "{t}: regenerate target sliver."')
def _crypt_sliver(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        cands = sorted([pm for pl in g.players for pm in pl.battlefield if pm.has_subtype("sliver")
                        and g.can_target(ctrl, pm)],
                       key=lambda pm: (pm.controller is not ctrl, -(pm.damage - pm.toughness), -pm.power))

        def _reg(pm):
            pm.regen_shields = getattr(pm, "regen_shields", 0) + 1
            g.log(f"{perm.name}: escudo de regeneración para {pm.name}")
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: regenerá un Sliver", _reg)
    ab = {"cost": Cost(0, ()), "tap": True, "label": "Regenerá un Sliver objetivo", "effect": _eff_,
          "target_spec": None, "target_count": 1}
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: pm.has_subtype("sliver"), (ab,), ()))
    card.static_grants = grants


@line("all slivers have shroud.")
def _crystalline_sliver(card, data, text, m):
    _kind_grant(card, {"shroud"}, lambda pm: pm.has_subtype("sliver"), scope="all")


@line("when this enchantment enters, it becomes an aura with enchant creature. manifest the top card of your library "
      "and attach this enchantment to it.")
def _manifest_aura(card, data, text, m):
    def _etb(g, ctrl, perm):
        perm.card.subtypes = set(perm.card.subtypes) | {"Aura"}
        perm.card._fx_became_aura = True
        mf = g.manifest(ctrl, 1)
        host = mf[0] if mf else None
        if host is not None and _live(host):
            perm.enchanting = host
            g.log(f"{perm.name} se vuelve un Aura y se anexa a la criatura manifestada")

    def _leave(g, ctrl, perm):
        if getattr(perm.card, "_fx_became_aura", False):
            perm.card.subtypes = set(perm.card.subtypes) - {"Aura"}
            perm.card._fx_became_aura = False
    _chain(card, "on_etb", _etb)
    _chain(card, "on_leave", _leave)


@pattern(r"enchanted creature has (flying|hexproof|lifelink|trample|vigilance|haste|deathtouch|menace|reach|first strike)"
         r"(?:,? and (flying|hexproof|lifelink|trample|vigilance|haste|deathtouch|menace|reach|first strike))?\.")
def _enchanted_has(card, data, text, m):
    kws = {k.replace(" ", "_") for k in m.groups() if k}
    card.aura_keywords = set(getattr(card, "aura_keywords", set()) or set()) | kws


@line("join forces — starting with you, each player may pay any amount of mana. each player searches their library "
      "for up to x basic land cards, where x is the total amount of mana paid this way, puts them onto the "
      "battlefield tapped, then shuffles.")
def _collective_voyage(card, data, text, m):
    def _res(g, ctrl, targets):
        order = [ctrl] + [o for o in g.opponents(ctrl) if not o.lost]
        paid = {"x": 0}

        def _fin():
            x = paid["x"]
            g.log(f"{card.name}: se pagó {x} en total")
            for pl in order:
                n = 0
                for c in list(pl.library):
                    if n >= x:
                        break
                    if c.is_land() and "basic" in c.supertypes:
                        pl.library.remove(c)
                        pm = g.move_to_battlefield(c, pl)
                        if pm is not None:
                            pm.tapped = True
                        n += 1
                g.rng.shuffle(pl.library)
                if n:
                    g.log(f"{pl.name} busca {n} tierra(s) básica(s)")

        def _step(i):
            if i >= len(order):
                _fin()
                return
            pl = order[i]
            avail = pl.available_mana()

            def _pay(k, _pl=pl):
                if k and _pl.pay(Cost(k, ())):
                    paid["x"] += k
                _step(i + 1)
            if _human(g, pl):
                _cdb()._human_target_choice(g, pl, "amount", f"{card.name}: ¿cuánto maná pagás?",
                                            [(str(k), k) for k in range(0, avail + 1)], _pay)
            else:
                _pay(avail)
        if any(_human(g, p) for p in order):
            hu = next(p for p in order if _human(g, p))
            _cdb()._route_choice(g, hu, lambda: _step(0), lambda: _step(0))
        else:
            _step(0)
    card.on_cast_resolve = _res


@line("if this creature hasn't been exerted this turn, you may exert it as it attacks. when you do, untap all other "
      "creatures you control and after this phase, there is an additional combat phase.")
def _combat_celebrant(card, data, text, m):
    def _ex(g, ctrl, perm):
        for pm in ctrl.creatures():
            if pm is not perm:
                pm.tapped = False
        g.extra_combats += 1
        g.log(f"{perm.name}: se enderezan tus otras criaturas y hay una fase de combate adicional")
    card.exert_effect = _ex


@line("put target spell or nonland permanent into its owner's library second from the top.")
def _commit(card, data, text, m):
    def _res(g, ctrl, targets):
        tg = next((t for t in (targets or ()) if isinstance(t, Permanent) or hasattr(t, "resolve")), None)
        if tg is None:
            spells = [o for o in g.stack if str(getattr(o, "label", "")).startswith("spell:")
                      and o.controller is not ctrl and getattr(o, "source", None) is not card]
            if spells:
                tg = spells[-1]
            else:
                pool = sorted([pm for o in g.opponents(ctrl) for pm in o.battlefield
                               if not pm.card.is_land() and g.can_target(ctrl, pm)], key=lambda pm: -_cmc(pm))
                if _human(g, ctrl) and pool:
                    _cdb()._route_choice(g, ctrl, lambda: _cdb()._human_target_choice(
                        g, ctrl, "etb_target", f"{card.name}: elegí un permanente no tierra",
                        [(_cdb()._tgt_label(g, x), x) for x in pool], lambda x: _leave_to_library(g, x, "top", 2)),
                        lambda: None)
                    return
                tg = pool[0] if pool else None
        if isinstance(tg, Permanent):
            _leave_to_library(g, tg, "top", 2)
        elif tg is not None and tg in g.stack:
            g.stack.remove(tg)
            c = getattr(tg, "source", None)
            owner = g.owner_of(c) or tg.controller
            if c is not None and hasattr(c, "types") and not str(tg.label).startswith("copy:"):
                _card_to_library(owner, getattr(c, "_real", None) or c, "top", 2)
            g.log(f"{card.name}: {getattr(c, 'name', 'el hechizo')} va a la biblioteca (2ª desde arriba)")
    card.on_cast_resolve = _res


@line("constellation — whenever an enchantment you control enters, you may put a land card from your hand onto the "
      "battlefield tapped. if you control six or more enchantments, instead you may put a creature or land card from "
      "your hand onto the battlefield tapped.")
def _composer(card, data, text, m):
    def _etb(g, perm, subject=None, **kw):
        ctrl = perm.controller
        if subject is None or subject.controller is not ctrl or "enchantment" not in subject.card.types:
            return
        six = sum(1 for pm in ctrl.battlefield if "enchantment" in pm.card.types) >= 6
        pool = sorted([c for c in ctrl.hand if c.is_land() or (six and c.is_creature())],
                      key=lambda c: (c.is_creature(), _cmc(c)), reverse=True)

        def _put(c):
            if c in ctrl.hand:
                ctrl.hand.remove(c)
                pm = g.move_to_battlefield(c, ctrl)
                if pm is not None:
                    pm.tapped = True
                g.log(f"{perm.name}: {ctrl.name} pone {c.name} en el campo girada")
        _cdb()._b31_pick_card(g, ctrl, pool, f"{perm.name}: ¿qué carta ponés en el campo girada?", _put)
    _add_trig(card, "etb", _etb)


def _backup_effect(n):
    def _etb(g, ctrl, perm):
        card = perm.card
        cands = sorted([c for c in ctrl.creatures() if g.can_target(ctrl, c)],
                       key=lambda c: (c is perm, not c.summoning_sick or c.has("haste"), c.power), reverse=False)
        # bot: otra criatura que pueda atacar este turno (gana las habilidades); si no, ella misma
        ready = [c for c in cands if c is not perm and (not c.summoning_sick or c.has("haste"))]
        order = sorted(ready, key=lambda c: -c.power) + [perm] + [c for c in cands if c not in ready and c is not perm]

        def _do(t):
            if not _live(t):
                return
            g.add_counters(t, "+1/+1", n)
            g.log(f"Backup {n}: {t.name} recibe {n} contador(es) +1/+1")
            if t is perm:
                return
            kws = {k for k in card.keywords if k not in ("backup",)}
            t.temp_keywords |= kws
            cd = (card.triggers or {}).get("combat_damage_to_player")
            if cd is not None:
                t._cdmg_this_turn = list(getattr(t, "_cdmg_this_turn", None) or []) + [
                    (g.turn, ctrl, (lambda gg, src, tgt, amt, _cd=cd: gg._run_trigger(
                        _cd, src, {"defender": tgt, "amount": amt})))]
            at = (card.triggers or {}).get("attacks")
            if at is not None:
                def _ta(gg, attacker=None, defender=None, _t=t, _at=at, **kw):
                    if attacker is _t:
                        gg._run_trigger(_at, _t, {"defender": defender}, subject=_t)
                g.add_temp_trigger("tmp_attack", _ta, ctrl, until="eot", label=f"backup {card.name}")
        _cdb()._choose_tgt(g, ctrl, order, f"Backup {n}: elegí una criatura", _do)
    return _etb


@pattern(r"backup (\d+)((?:, backup \d+)*)")
def _backup(card, data, text, m):
    ns = [int(m.group(1))] + [int(x) for x in re.findall(r"backup (\d+)", m.group(2) or "")]
    for n in ns:
        _chain(card, "on_etb", _backup_effect(n))


@line("as long as the top card of your library is a goblin card, this creature has all activated abilities of that "
      "card.")
def _snoop(card, data, text, m):
    def _abs(src, pm):
        lib = src.controller.library
        top = lib[-1] if lib else None
        if top is None or "goblin" not in {s.lower() for s in getattr(top, "subtypes", ())}:
            return ()
        return tuple(top.activated_abilities or ())
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: pm is src, _abs, ()))
    card.static_grants = grants


@line("whenever one or more creatures you control deal combat damage to one or more players, proliferate.")
def _contaminant(card, data, text, m):
    def _cdd(g, perm, hits=(), **kw):
        if _cdmg_groups(perm, hits):
            _cdb()._proliferate(g, perm.controller)
    _add_trig(card, "combat_damage_done", _cdd)


@line("whenever this creature attacks, each player chooses a card name. then each player reveals the top card of their "
      "library. if the card a player revealed has the name they chose, that player puts it into their hand. if it "
      "doesn't, that player puts it on the bottom of their library.")
def _conundrum(card, data, text, m):
    def _att(g, perm, **kw):
        for pl in [p for p in g.players if not p.lost]:
            names = {}
            for c in pl.library:
                names[c.name] = names.get(c.name, 0) + 1

            def _resolve(nm, _pl=pl):
                if not _pl.library:
                    return
                top = _pl.library.pop()
                g.log(f"{_pl.name} nombra {nm!r} y revela {top.name}")
                if top.name == nm:
                    _pl.hand.append(top)
                else:
                    _pl.library.insert(0, top)
            if not names:
                continue
            ranked = sorted(names, key=lambda k: -names[k])
            if _human(g, pl):
                _cdb()._route_choice(g, pl, lambda _pl=pl, _r=ranked: _cdb()._human_target_choice(
                    g, _pl, "mode", f"{perm.name}: nombrá una carta", [(n, n) for n in _r[:40]],
                    lambda nm, __pl=_pl: _resolve(nm, __pl)), lambda: None)
            else:
                _resolve(ranked[0])
    _add_trig(card, "attacks", _att)


@line("no more than two creatures can attack you each combat.")
def _crawlspace(card, data, text, m):
    card.max_attackers_you = 2


@line("no more than one creature can attack you each combat.")
def _judoon(card, data, text, m):
    card.max_attackers_you = 1


@line("target creature becomes red and gains haste until end of turn.")
def _crimson_wisps(card, data, text, m):
    def _res(g, ctrl, targets):
        tg = next((t for t in (targets or ()) if isinstance(t, Permanent) and _live(t)), None)

        def _go(t):
            had = "colors" in t.card.__dict__
            old = t.card.__dict__.get("colors")
            t.card.colors = {"R"}
            t.temp_keywords.add("haste")
            g.log(f"{t.name} se vuelve roja y gana prisa")
            g.delayed_end.append(lambda gg, _c=t.card, _h=had, _o=old: (
                setattr(_c, "colors", _o) if _h else _c.__dict__.pop("colors", None)))
        if tg is not None:
            _go(tg)
        else:
            cands = sorted([c for c in ctrl.creatures() if g.can_target(ctrl, c)],
                           key=lambda c: (not c.summoning_sick, -c.power))
            _cdb()._choose_tgt(g, ctrl, cands, f"{card.name}: elegí una criatura", _go)
    _chain_resolve(card, _res)


@line("whenever ~ deals combat damage to a player, you may pay {2}{b}. if you do, choose a color, then that player "
      "reveals their hand and discards all cards of that color.")
def _crosis(card, data, text, m):
    cost = parse_cost("2B")

    def _cd(g, perm, defender=None, **kw):
        ctrl = perm.controller
        if defender is None or not ctrl.can_pay(cost):
            return

        def _do():
            if not ctrl.pay(cost):
                return

            def _col(c):
                hit = [x for x in list(defender.hand) if c in _obj_colors(x)]
                g.log(f"{defender.name} revela su mano y descarta {len(hit)} carta(s) "
                      f"{_cdb()._COLOR_ES[c].lower()}(s)")
                for x in hit:
                    if x in defender.hand:
                        defender.hand.remove(x)
                        g.discard_card(defender, x)
            cnt = {k: sum(1 for x in defender.hand if k in _obj_colors(x)) for k in "WUBRG"}
            if _human(g, ctrl):
                _cdb()._human_pick_color(g, ctrl, f"{perm.name}: elegí un color", _col)
            else:
                _col(max("WUBRG", key=lambda k: cnt[k]))
        _may(g, ctrl, f"{perm.name}: ¿pagar {{2}}{{B}} para que {defender.name} descarte un color?", _do,
             auto=(_do if defender.hand else (lambda: None)))
    _add_trig(card, "combat_damage_to_player", _cd)


@line("whenever this creature or another creature or planeswalker you control dies, each opponent loses 1 life and you "
      "gain 1 life.")
def _cruel_celebrant(card, data, text, m):
    def _drain(g, perm, **kw):
        ctrl = perm.controller
        for o in g.opponents(ctrl):
            o.life -= 1
        g.gain_life(ctrl, 1)

    def _death(g, perm, subject=None, player=None, self_death=False, **kw):
        if self_death or (player is perm.controller):
            _drain(g, perm)

    def _pw(g, perm, subject=None, player=None, **kw):
        if player is perm.controller:
            _drain(g, perm)
    _add_trig(card, "death", _death)
    _add_trig(card, "pw_dies", _pw)


@line("choose target player and another target player. the first player controls the second player during the second "
      "player's next turn, and the second player controls the first player during the first player's next turn.")
def _cruel_entertainment(card, data, text, m):
    def _res(g, ctrl, targets):
        live = [p for p in g.players if not p.lost]
        if len(live) < 2:
            return

        def _set(a, b):
            b.__dict__["_mindslaved_by"] = a
            a.__dict__["_mindslaved_by"] = b
            g.log(f"{card.name}: {a.name} controla el próximo turno de {b.name} y viceversa")
        if _human(g, ctrl):
            def _first(a):
                _ask(g, ctrl, f"{card.name}: segundo jugador", [(p.name, p) for p in live if p is not a],
                     lambda b: _set(a, b))
            _ask(g, ctrl, f"{card.name}: primer jugador", [(p.name, p) for p in live], _first)
            return
        opps = sorted([o for o in live if o is not ctrl], key=lambda o: -sum(c.power for c in o.creatures()))
        _set(ctrl, opps[0]) if len(opps) < 2 else _set(opps[0], opps[1])
    card.on_cast_resolve = _res


@line("whenever this creature attacks, you may have other attacking creatures get +x/+x until end of turn, where x is "
      "this creature's power.")
def _cultivator(card, data, text, m):
    def _att(g, perm, **kw):
        x = perm.power
        others = [a for a in (getattr(g, "_cur_declared", None) or getattr(g, "_last_declared", None) or ())
                  if a is not perm and a.attacking is not None and _live(a)]
        if not others or x <= 0:
            return

        def _do():
            for a in others:
                _pump(a, x, x)
            g.log(f"{perm.name}: los otros atacantes reciben +{x}/+{x}")
        _may(g, perm.controller, f"{perm.name}: ¿los otros atacantes reciben +{x}/+{x}?", _do)
    _add_trig(card, "attacks", _att)


@line("whenever enchanted player draws a card, they lose 2 life and you gain 2 life.")
def _curse_fools_wisdom(card, data, text, m):
    def _d(g, perm, drawer=None, **kw):
        if drawer is None or drawer is not getattr(perm, "enchanting_player", None):
            return
        drawer.life -= 2
        g.gain_life(perm.controller, 2)
        g.log(f"{perm.name}: {drawer.name} pierde 2 y {perm.controller.name} gana 2")
    _add_trig(card, "opp_draw", _d)


@line("creatures enchanted player controls attack each combat if able.")
def _curse_nightly_hunt(card, data, text, m):
    card.forced_attack = "enchanted"


@line("turn target creature face down. it's a 2/2 cyberman artifact creature.")
def _cyber_conversion(card, data, text, m):
    def _res(g, ctrl, targets):
        tg = next((t for t in (targets or ()) if isinstance(t, Permanent) and _live(t)), None)

        def _go(t):
            if not _live(t) or getattr(t.card, "_real", None) is not None:
                return
            px = g._face_down_proxy(t.card, g.owner_of(t) or t.controller, "cyber")
            px.types = {"artifact", "creature"}
            px.subtypes = {"Cyberman"}
            t.card = px
            for k in [k for k in t.counters if k not in ("+1/+1", "-1/-1")]:
                pass
            g.log(f"{card.name}: {px._real.name} queda boca abajo como un Cyberman 2/2")
        if tg is not None:
            _go(tg)
            return
        cands = sorted([c for o in g.opponents(ctrl) for c in o.creatures() if g.can_target(ctrl, c)
                        and getattr(c.card, "_real", None) is None], key=lambda c: -(_cmc(c) + c.power))
        _cdb()._choose_tgt(g, ctrl, cands, f"{card.name}: elegí una criatura", _go)
    card.on_cast_resolve = _res


@line("whenever this creature attacks and isn't blocked, it gets +x/+0 until end of turn, where x is the number of "
      "attacking artifact creatures.")
def _cybermat(card, data, text, m):
    def _ub(g, perm, **kw):
        x = sum(1 for pl in g.players for a in pl.battlefield
                if a.attacking is not None and a.is_creature() and "artifact" in a.card.types)
        _pump(perm, x, 0)
        g.log(f"{perm.name} recibe +{x}/+0")
    _add_trig(card, "unblocked", _ub)


@line("nonlegendary artifact creatures you control have myriad.")
def _cybermen_squadron(card, data, text, m):
    _kind_grant(card, {"myriad"}, lambda pm: pm.is_creature() and "artifact" in pm.card.types
                and not pm.card.is_legendary())


@line("whenever this vehicle deals combat damage to a player, put the top two cards of that player's library onto the "
      "battlefield face down under your control. they're 2/2 cyberman artifact creatures.")
def _cybership(card, data, text, m):
    def _cd(g, perm, defender=None, **kw):
        if defender is None:
            return
        for _ in range(2):
            if not defender.library:
                break
            c = defender.library.pop()
            px = g._face_down_proxy(c, defender, "cyber")
            px.types = {"artifact", "creature"}
            px.subtypes = {"Cyberman"}
            g.move_to_battlefield(px, perm.controller)
        g.log(f"{perm.name}: dos cartas de {defender.name} entran boca abajo como Cybermen 2/2")
    _add_trig(card, "combat_damage_to_player", _cd)


@line('noncreature, non-equipment artifacts you control are equipment in addition to their other types and have '
      '"equipped creature gets +1/+0" and equip {1}.')
def _dan_lewis(card, data, text, m):
    _equipify(card, lambda src, pm: "artifact" in pm.card.types and not pm.is_creature()
              and "equipment" not in {s.lower() for s in pm.card.subtypes}, 1, [("{1}", "Equipar")])


@line("when this land enters, sacrifice it unless you return a non-lair land you control to its owner's hand.")
def _lair_land(card, data, text, m):
    def _etb(g, ctrl, perm):
        pool = sorted([pm for pm in ctrl.battlefield if pm.card.is_land() and pm is not perm
                       and not pm.has_subtype("lair")], key=lambda pm: (not pm.tapped, "basic" not in pm.card.supertypes))

        def _ret(pm):
            _cdb()._bounce_pm(g, pm, "vuelve a la mano")
        if not pool:
            g.to_graveyard(perm, "sacrificio (sin tierra para devolver)")
            return
        if _human(g, ctrl):
            _cdb()._route_choice(g, ctrl, lambda: _cdb()._human_target_choice(
                g, ctrl, "etb_target", f"{perm.name}: devolvé una tierra no Guarida (o sacrificala)",
                [(_cdb()._tgt_label(g, x), x) for x in pool], _ret, allow_none=True,
                on_none=lambda: g.to_graveyard(perm, "sacrificio")), lambda: _ret(pool[0]))
        else:
            _ret(pool[0])
    _chain(card, "on_etb", _etb)


@line("constellation — whenever this enchantment or another enchantment you control enters, this enchantment becomes "
      "a 5/5 demon creature with flying and haste in addition to its other types until end of turn.")
def _daxos_torment(card, data, text, m):
    def _etb(g, perm, subject=None, **kw):
        if subject is None or subject.controller is not perm.controller or "enchantment" not in subject.card.types:
            return
        _animate_eot(g, perm, 5, 5, ("flying", "haste"), ("Demon",))
        g.log(f"{perm.name} se vuelve un Demonio 5/5 hasta el fin del turno")
    _add_trig(card, "etb", _etb)


@line("whenever a creature an opponent controls attacks one of your opponents, double its power until end of turn.")
def _death_kiss(card, data, text, m):
    def _att(g, perm, attacker=None, defender=None, **kw):
        ctrl = perm.controller
        if attacker is None or attacker.controller is ctrl:
            return
        dpl = defender if isinstance(defender, Player) else getattr(defender, "controller", None)
        if dpl is None or dpl is ctrl or not isinstance(defender, Player):
            return
        if attacker.power > 0:
            attacker.temp_pt[0] += attacker.power
            g.log(f"{perm.name}: se duplica la fuerza de {attacker.name}")
    _add_trig(card, "any_creature_attacks", _att)


@line("mold earth — whenever one or more lands enter under an opponent's control without being played, you may search "
      "your library for a plains card, put it onto the battlefield tapped, then shuffle. do this only once each turn.")
def _terramancer(card, data, text, m):
    def _etb(g, perm, subject=None, **kw):
        ctrl = perm.controller
        if subject is None or subject.controller is ctrl or not subject.card.is_land() \
                or getattr(subject, "_played_turn", None) == g.turn or getattr(perm, "_mold_turn", None) == g.turn:
            return
        if not any(c.is_land() and "plains" in {s.lower() for s in c.subtypes} for c in ctrl.library):
            return
        perm._mold_turn = g.turn
        eff = _cdb()._search_library_effect(lambda c: c.is_land() and "plains" in {s.lower() for s in c.subtypes},
                                            to_battlefield=True, tapped=True, label="una Llanura")
        _may(g, ctrl, f"{perm.name}: ¿buscar una Llanura y ponerla en el campo girada?", lambda: eff(g, ctrl))
    _add_trig(card, "etb", _etb)


@line("whenever an opponent draws their second card each turn, this creature becomes prepared.")
def _defacing(card, data, text, m):
    def _d(g, perm, drawer=None, **kw):
        if drawer is None or drawer is perm.controller or getattr(drawer, "draws_this_turn", 0) != 2:
            return
        perm._prepared = True
        g.log(f"{perm.name} queda preparada")
    _add_trig(card, "opp_draw", _d)


@line("you may choose new targets for target spell or ability.")
def _deflecting_swat(card, data, text, m):
    def _res(g, ctrl, targets):
        tg = next((t for t in (targets or ()) if hasattr(t, "resolve") and t in g.stack), None)
        if tg is None:
            cands = [o for o in reversed(g.stack) if getattr(o, "targets", None)
                     and getattr(o, "source", None) is not card]
            tg = next((o for o in cands if o.controller is not ctrl), cands[0] if cands else None)
        if tg is not None:
            _retarget(g, ctrl, tg)
    card.on_cast_resolve = _res


@line("this vehicle can't be blocked except by vehicles.")
def _deluxe_dragster(card, data, text, m):
    card.unblock_except_sub = "vehicle"


@line("once during each of your turns, you may cast an enchantment spell by paying life equal to its mana value "
      "rather than paying its mana cost.")
def _demon_fate(card, data, text, m):
    def _ga(g, src, pl, c):
        if pl is not src.controller or not _ctrl_turn(g, pl) or "enchantment" not in _types(c) \
                or getattr(src, "_fate_turn", None) == g.turn or c.cost is None:
            return None
        n = c.cost.cmc
        if n <= 0 or pl.life <= n + (0 if _human(g, pl) else 6):
            return None
        return (("life", None, n), Cost(0, ()))

    def _cast(g, perm, card=None, player=None, **kw):
        if card is not None and getattr(card, "_alt_src", None) is perm and isinstance(getattr(card, "_alt_kind", None),
                                                                                         tuple):
            perm._fate_turn = g.turn
            card._alt_src = None
    card.grant_alt_cost = _ga
    _add_trig(card, "cast", _cast)


@line("whenever one or more creatures you control deal combat damage to a player, you may sacrifice one of them. if "
      "you do, reveal cards from the top of your library until you reveal a creature card that shares a creature type "
      "with the sacrificed creature. put that card onto the battlefield and the rest on the bottom of your library in a "
      "random order.")
def _descendants_fury(card, data, text, m):
    def _cdd(g, perm, hits=(), **kw):
        ctrl = perm.controller
        groups = {}
        for src, tgt, n in hits:
            if isinstance(tgt, Player) and isinstance(src, Permanent) and src.controller is ctrl:
                groups.setdefault(tgt, []).append(src)
        for pl, srcs in groups.items():
            pool = sorted({id(s): s for s in srcs if _live(s) and s.card.subtypes}.values(), key=lambda s: _cmc(s))

            def _sac(s):
                if not _live(s):
                    return
                types_ = {x.lower() for x in s.card.subtypes} | ({"*"} if getattr(s.card, "changeling", False) else set())
                g.to_graveyard(s, f"sacrificio ({perm.name})")
                hit, rest = _cdb()._reveal_until(
                    g, ctrl, lambda c: c.is_creature() and ("*" in types_ or getattr(c, "changeling", False)
                                                            or bool(types_ & {x.lower() for x in c.subtypes})))
                if hit is not None:
                    g.move_to_battlefield(hit, ctrl)
                    g.log(f"{perm.name}: {hit.name} entra al campo")
                _cdb()._bottom_random(g, ctrl, rest)
            _cdb()._choose_tgt(g, ctrl, pool, f"{perm.name}: ¿sacrificar una de ellas?", _sac, allow_none=True)
    _add_trig(card, "combat_damage_done", _cdd)


@line("{t}: this land deals 1 damage to target attacking creature. activate only during the end of combat step.")
def _desert(card, data, text, m):
    # la ventana de esta habilidad es el paso de fin de combate: al llegar, su controlador
    # decide si la activa (gira el Desierto) contra una criatura que estaba atacando
    def _eoc(g, perm, attackers=(), **kw):
        ctrl = perm.controller
        if perm.tapped:
            return
        cands = [a for a in attackers if _live(a) and a.controller is not ctrl and g.can_target(ctrl, a)]
        if not cands:
            return
        if _human(g, ctrl):
            return                       # el humano la activa en su ventana de fin de combate
        kill = [a for a in cands if a.toughness - a.damage <= 1]
        if kill:
            perm.tapped = True
            g.deal_damage(perm, max(kill, key=lambda a: _cmc(a)), 1)
    _add_trig(card, "end_combat", _eoc)

    # la habilidad activada de verdad: el humano la usa en la ventana del paso de fin de
    # combate (la capa interactiva la abre si la tiene disponible); los bots, por el disparo
    def _eff(g, ctrl, perm, targets=None):
        for t in targets or ():
            if _live(t) and t.attacking is not None:
                g.deal_damage(perm, t, 1)
    _add_ability(card, {"cost": None, "tap": True, "timing": "end_combat",
                        "label": "1 de daño a una criatura atacante (fin de combate)",
                        "target_spec": "attacking_creature", "target_count": 1, "effect": _eff,
                        "ai": lambda g, me, pm: False})


@line("as long as you have the city's blessing, detectives you control can't be blocked.")
def _detective_month(card, data, text, m):
    _kind_grant(card, {"unblockable"}, lambda pm: pm.is_creature() and pm.has_subtype("detective")
                and getattr(pm.controller, "citys_blessing", False))


@line("all creatures gain fear until end of turn.")
def _dirge_fear(card, data, text, m):
    def _res(g, ctrl, targets):
        for pl in g.players:
            for pm in pl.creatures():
                pm.temp_keywords.add("fear")
        g.log(f"{card.name}: todas las criaturas ganan miedo")
    _chain_resolve(card, _res)


@line("when you cycle this card, you may have target creature gain fear until end of turn.")
def _dirge_cycle(card, data, text, m):
    def _cy(g, p):
        cands = sorted([c for c in p.creatures() if g.can_target(p, c)], key=lambda c: -c.power)

        def _f(c):
            c.temp_keywords.add("fear")
            g.log(f"{c.name} gana miedo")
        _cdb()._choose_tgt(g, p, cands, "Elegí una criatura que gana miedo", _f, allow_none=True)
    prev = getattr(card, "cycle_trigger", None)
    card.cycle_trigger = _cy if prev is None else (lambda g, p, _a=prev: (_a(g, p), _cy(g, p)))


@line("whenever you cast an instant or sorcery spell with mana value 5 or greater from your hand, this creature "
      "becomes prepared.")
def _dirgur(card, data, text, m):
    def _cast(g, perm, card=None, player=None, **kw):
        if card is None or player is not perm.controller or not ({"instant", "sorcery"} & _types(card)):
            return
        if _cmc(card) >= 5 and getattr(card, "_cast_from_hand", False):
            perm._prepared = True
            g.log(f"{perm.name} queda preparada")
    _add_trig(card, "cast", _cast)


def _historic(pm):
    c = pm.card
    return "artifact" in c.types or c.is_legendary() or "saga" in {s.lower() for s in c.subtypes}


@line("as a historic permanent you control enters, it becomes a 7/7 dinosaur creature in addition to its other types.")
def _displaced_dinos(card, data, text, m):
    def _em(g, src, perm):
        if perm.controller is src.controller and _historic(perm):
            perm.animated = True
            perm.set_base_pt = (7, 7)
            perm.added_subtypes = set(perm.added_subtypes) | {"Dinosaur"}
            g.log(f"{perm.name} entra como una criatura Dinosaurio 7/7")
    card.enter_mod = _em


def _dice_rows(data):
    rows = []
    for ln in (data.get("oracle_text") or "").split("\n"):
        mm = re.match(r"\s*(\d+)(?:\s*[—–-]\s*(\d+)|(\+))?\s*\|\s*(.+)$", ln)
        if mm:
            lo = int(mm.group(1))
            hi = 999 if mm.group(3) else (int(mm.group(2)) if mm.group(2) else lo)
            rows.append((lo, hi, mm.group(4).strip().lower()))
    return rows


@line("roll a d20 and add the number of cards in your hand.")
def _diviners_portent(card, data, text, m):
    rows = _dice_rows(data)

    def _res(g, ctrl, targets):
        x = max(0, getattr(g, "spell_x", 0) or 0)
        r = _roll(g, ctrl, 20) + len(ctrl.hand)
        g.log(f"{card.name}: resultado {r}")
        row = next((t for lo, hi, t in rows if lo <= r <= hi), "")
        if row.startswith("scry x"):
            _scry(g, ctrl, x)
        if "draw x cards" in row:
            ctrl.draw(x, g)
    card.on_cast_resolve = _res


@line("15+ | scry x, then draw x cards.")
def _diviners_portent_hi(card, data, text, m):
    card.dice_high_row = "scry x, then draw x cards"


@line("each creature you control but don't own gets +2/+2, has menace and deathtouch, and is a pirate in addition to "
      "its other types.")
def _don_andres(card, data, text, m):
    def _stolen(pm):
        g = pm.game
        return g is not None and pm.is_creature() and g.owner_of(pm) is not pm.controller
    _add_static(card, lambda src, tgt: (2, 2) if tgt.controller is src.controller and _stolen(tgt) else (0, 0))
    _kind_grant(card, {"menace", "deathtouch"}, _stolen)
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: pm.controller is src.controller and _stolen(pm), (), ("Pirate",)))
    card.static_grants = grants


@line("whenever ~ or a creature it's paired with is dealt damage, ~ deals that much damage to target opponent.")
def _donna_noble(card, data, text, m):
    def _dmg(g, perm, target=None, amount=0, **kw):
        if amount <= 0 or not isinstance(target, Permanent):
            return
        if target is not perm and target is not getattr(perm, "_paired", None):
            return
        _cdb()._pick_opponent(g, perm.controller, lambda o: g.deal_damage(perm, o, amount))
    _add_trig(card, "__x_damage", _dmg)


@line("sacrifice an eldrazi scion: tap target creature.")
def _drowner(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        cands = sorted([c for o in g.opponents(ctrl) for c in o.creatures() if not c.tapped and g.can_target(ctrl, c)],
                       key=lambda c: -c.power)

        def _tap(c):
            c.tapped = True
            g.log(f"{perm.name}: gira {c.name}")
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: girá una criatura", _tap)
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if "tap target creature" not in str(ab.get("label", "")).lower())
    _add_ability(card, {"cost": Cost(0, ()), "tap": False, "sacrifice_other": {"type": "scion", "count": 1},
                        "label": "Sacrificá un Eldrazi Vástago: girá una criatura", "effect": _eff_,
                        "target_spec": None, "target_count": 1})


def _zone_subtype_hook(attr, pred_card, subs):
    """sba_hook: agrega `subs` a las cartas (fuera del campo) del dueño que cumplen
    `pred_card`; los revierte al salir el permanente."""
    def _hook(g, perm):
        ctrl = perm.controller
        marked = perm.__dict__.setdefault(attr, {})
        want = [c for z in (ctrl.hand, ctrl.library, ctrl.graveyard, ctrl.exile, ctrl.command) for c in z
                if pred_card(c)]
        wid = {id(c) for c in want}
        for k, (c, added) in list(marked.items()):
            if k not in wid:
                c.subtypes = set(c.subtypes) - added
                del marked[k]
        for c in want:
            if id(c) in marked:
                continue
            added = {s for s in subs if s not in c.subtypes}
            if added:
                c.subtypes = set(c.subtypes) | added
                marked[id(c)] = (c, added)

    def _leave(g, ctrl, perm):
        for c, added in (perm.__dict__.get(attr) or {}).values():
            c.subtypes = set(c.subtypes) - added
        perm.__dict__[attr] = {}
    return _hook, _leave


@line("lands you control and land cards you own that aren't on the battlefield are deserts in addition to their other "
      "types.")
def _dune_chanter(card, data, text, m):
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: pm.controller is src.controller and pm.card.is_land(), (), ("Desert",)))
    card.static_grants = grants
    hook, leave = _zone_subtype_hook("_dune_marked", lambda c: c.is_land(), ("Desert",))
    card.sba_hook = hook
    _chain(card, "on_leave", leave)


# --------------------------------------------------------------------------- #
# D (cont.) – F
# --------------------------------------------------------------------------- #

@line("whenever a creature you control with base power and toughness 2/2 attacks, it gets +3/+3 until end of turn.")
def _duskana(card, data, text, m):
    def _att(g, perm, attacker=None, **kw):
        if attacker is None or attacker.controller is not perm.controller:
            return
        if tuple(attacker._base_pt()) == (2, 2):
            _pump(attacker, 3, 3)
            g.log(f"{perm.name}: {attacker.name} recibe +3/+3")
    _add_trig(card, "creature_attacks", _att)


@line("at the beginning of your upkeep, each player reveals the top card of their library, loses life equal to that "
      "card's mana value, then puts it into their hand.")
def _duskmantle(card, data, text, m):
    def _upk(g, perm, player=None, **kw):
        if player not in (None, perm.controller):
            return
        for pl in [p for p in g.players if not p.lost]:
            if not pl.library:
                continue
            c = pl.library.pop()
            n = _cmc(c)
            g.log(f"{perm.name}: {pl.name} revela {c.name} y pierde {n}")
            if n:
                pl.life -= n
            pl.hand.append(c)
    _add_trig(card, "upkeep", _upk)


@line("when equipped creature deals combat damage to a player, unattach ~, then transform it.")
def _elbrus(card, data, text, m):
    def _cd(g, eq, **kw):
        if not _live(eq):
            return
        eq.enchanting = None
        g.log(f"{eq.name} se desanexa")
        g.transform(eq)
    card.host_cdmg = True
    _add_trig(card, "combat_damage_to_player", _cd)


@line("when this creature enters, until end of turn, whenever another creature dies, this creature deals 1 damage to "
      "each non-wall creature.")
def _electric_seaweed(card, data, text, m):
    def _etb(g, ctrl, perm):
        def _d(gg, perm=None, **kw):
            dying = perm
            if dying is None or dying is src:
                return
            for pm in [c for pl in gg.players for c in pl.battlefield if c.is_creature() and not c.has_subtype("wall")]:
                gg.deal_damage(src, pm, 1)
        src = perm
        g.add_temp_trigger("death", _d, ctrl, until="eot", label=f"{perm.name}")
    _chain(card, "on_etb", _etb)


@line("landfall — whenever a land you control enters, you may have target land you control become a 3/3 elemental "
      "creature with haste until end of turn. it's still a land.")
def _embodiment_insight(card, data, text, m):
    def _lf(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return
        cands = sorted([pm for pm in ctrl.battlefield if pm.card.is_land() and not pm.is_creature()
                        and g.can_target(ctrl, pm)], key=lambda pm: pm.tapped)

        def _go(pm):
            _animate_eot(g, pm, 3, 3, ("haste",), ("Elemental",))
            g.log(f"{perm.name}: {pm.name} se vuelve una criatura 3/3 con prisa")
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: ¿qué tierra se vuelve criatura?", _go, allow_none=True)
    _add_trig(card, "landfall", _lf)


@line("reveal the player you chose: choose new targets for target spell or ability if it's controlled by the chosen "
      "player and if it targets you or a permanent you control. activate only once.")
def _emissary_grudges(card, data, text, m):
    def _choose(g, ctrl, perm):
        if getattr(perm, "chosen_opp", None) is None:
            opps = [o for o in g.opponents(ctrl) if not o.lost]
            if opps:
                _ask(g, ctrl, f"{perm.name}: elegí en secreto un rival", [(o.name, o) for o in opps],
                     lambda o: setattr(perm, "chosen_opp", o),
                     bot=lambda opts: max(opts, key=lambda kv: sum(c.power for c in kv[1].creatures()))[1])

    def _hits_me(obj, ctrl):
        return any(t is ctrl or (isinstance(t, Permanent) and t.controller is ctrl) for t in (obj.targets or ()))

    def _objs(g, ctrl, perm):
        ch = getattr(perm, "chosen_opp", None)
        return [o for o in reversed(g.stack) if o.controller is ch and getattr(o, "targets", None) and _hits_me(o, ctrl)]

    def _alts(g, obj, t):
        caster = getattr(obj, "controller", None)
        if isinstance(t, Player):
            return [p for p in g.players if p is not t and not p.lost]
        if isinstance(t, Permanent):
            return [pm for pl in g.players for pm in pl.battlefield if pm is not t and (
                pm.is_creature() if t.is_creature() else bool(set(pm.card.types) & set(t.card.types)))
                and g.can_target(caster, pm)]
        return []

    def _ask_new(g, perm, ans):
        # humano: elige los nuevos objetivos al activar (la habilidad resuelve enseguida)
        ctrl = perm.controller
        objs = _objs(g, ctrl, perm)
        if not objs:
            return None
        obj = objs[0]
        for i, t in enumerate(list(obj.targets or ())):
            if f"t{i}" in ans or not (t is ctrl or getattr(t, "controller", None) is ctrl):
                continue
            alts = _alts(g, obj, t)
            if alts:
                nm = getattr(getattr(obj, "source", None), "name", "el hechizo")
                return (f"t{i}", f"{perm.name}: nuevo objetivo para {nm} (ahora: {getattr(t, 'name', '?')})",
                        [(f"Dejar {getattr(t, 'name', '?')}", t)] + [
                            ((_cdb()._tgt_label(g, a) if isinstance(a, Permanent) else a.name), a) for a in alts])
        return None

    def _eff_(g, ctrl, perm, targets):
        ch = getattr(perm, "chosen_opp", None)
        objs = _objs(g, ctrl, perm)
        if objs and not getattr(perm, "_grudge_used", False):
            perm._grudge_used = True
            g.log(f"{perm.name}: revela a {ch.name}")
            hp = ((g._hpref(ctrl) or {}).get("pay") or {}) if hasattr(g, "_hpref") else {}
            picks = {k: v for k, v in hp.items() if k.startswith("t")}
            if picks:
                tg = objs[0].targets
                for k, v in picks.items():
                    i = int(k[1:])
                    if i < len(tg) and v is not tg[i]:
                        tg[i] = v
                        g.log(f"nuevo objetivo: {getattr(v, 'name', '?')}")
                return
            _retarget(g, ctrl, objs[0], only_if=lambda t: t is ctrl or getattr(t, "controller", None) is ctrl)

    def _auto(g, perm, caster=None, card=None, **kw):
        # el bot la activa en cuanto el jugador elegido apunta a algo suyo
        ctrl = perm.controller
        if _human(g, ctrl) or getattr(perm, "_grudge_used", False) or caster is not getattr(perm, "chosen_opp", None):
            return
        _eff_(g, ctrl, perm, [])
    _chain(card, "on_etb", _choose)
    def _resp(g, perm, obj):
        # la ventana de reacción del humano se abre cuando el jugador elegido apunta a él o a lo suyo
        return getattr(obj, "controller", None) is getattr(perm, "chosen_opp", None) and bool(
            getattr(obj, "targets", None)) and _hits_me(obj, perm.controller)
    _add_ability(card, {"cost": Cost(0, ()), "tap": False, "once": True, "label": "Revelá al jugador elegido: "
                        "nuevos objetivos", "effect": _eff_, "target_spec": None, "target_count": 1,
                        "respond_to": _resp, "pay_ask": _ask_new, "ai": lambda g, me, pm: False})
    _add_trig(card, "opp_cast", _auto)


@line("sacrifice x zombies, then reveal cards from the top of your library until you reveal a number of zombie creature "
      "cards equal to the number of zombies sacrificed this way. put those cards onto the battlefield and the rest on "
      "the bottom of your library in a random order.")
def _empty_lab(card, data, text, m):
    def _res(g, ctrl, targets):
        x = max(0, getattr(g, "spell_x", 0) or 0)
        zs = sorted([pm for pm in ctrl.battlefield if pm.has_subtype("zombie")], key=lambda pm: (not pm.is_token, pm.power))
        n = 0
        for pm in zs[:x]:
            g.to_graveyard(pm, f"sacrificio ({card.name})")
            n += 1
        found, rest = [], []
        while ctrl.library and len(found) < n:
            c = ctrl.library.pop()
            (found if c.is_creature() and "zombie" in {s.lower() for s in c.subtypes} else rest).append(c)
        for c in found:
            g.move_to_battlefield(c, ctrl)
        _cdb()._bottom_random(g, ctrl, rest)
        g.log(f"{card.name}: sacrifica {n} Zombi(s) y pone {len(found)} en el campo")
    card.on_cast_resolve = _res


@line("when enchanted creature dies, if that creature was a horror, return this card to its owner's hand.")
def _endless_evil(card, data, text, m):
    def _dies(g, aura, subject=None, **kw):
        h = subject or getattr(g, "_trigger_subject", None)
        if h is None or not h.has_subtype("horror"):
            return
        c = getattr(aura.card, "_real", None) or aura.card
        owner = g.owner_of(c) or aura.controller
        for pl in g.players:
            if c in pl.graveyard:
                pl.graveyard.remove(c)
                owner.hand.append(c)
                g.log(f"{c.name} vuelve a la mano de {owner.name}")
                return
        if _live(aura):
            _cdb()._bounce_pm(g, aura)
    _add_trig(card, "enchanted_dies", _dies)


@pattern(r"squad ((?:\{[^}]+\})+)")
def _squad(card, data, text, m):
    if getattr(card, "squad_cost", None) is None:
        card.squad_cost = parse_cost(_cdb().mana_cost_to_str(m.group(1)))


@line("when you control seven or more thrulls, sacrifice ~.")
def _endrek(card, data, text, m):
    def _hook(g, perm):
        if sum(1 for pm in perm.controller.battlefield if pm.has_subtype("thrull")) >= 7 and _live(perm):
            g.log(f"{perm.name}: controlás siete o más Thrulls")
            g.to_graveyard(perm, "sacrificio (siete Thrulls)")
    card.sba_hook = _hook


@line("you may look at an additional two cards each time you surveil.")
def _enhanced_surveillance(card, data, text, m):
    card.surveil_extra = 2


@line("whenever you investigate for the first time each turn, investigate an additional time.")
def _erdwal(card, data, text, m):
    def _inv(g, perm, player=None, nth=0, **kw):
        if player is perm.controller and nth == 1:
            _run("investigate.", g, perm.controller, perm)
    _add_trig(card, "investigated", _inv)


@line("metalcraft — this creature has protection from each color as long as you control three or more artifacts.")
def _etched_champion(card, data, text, m):
    card.cond_prot = (("white", "blue", "black", "red", "green"),
                      lambda pm: sum(1 for x in pm.controller.battlefield if "artifact" in x.card.types) >= 3)


@line("{1}, sacrifice a creature of the chosen type: target creature you control gains indestructible until end of "
      "turn.")
def _etchings(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        cands = sorted([c for c in ctrl.creatures() if g.can_target(ctrl, c)],
                       key=lambda c: (-(c.damage >= c.toughness), -(c.power + c.toughness)))
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: criatura que gana indestructible",
                           lambda c: (c.temp_keywords.add("indestructible"), g.log(f"{c.name} gana indestructible")))
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if "indestructible" not in str(ab.get("label", "")).lower())
    _add_ability(card, {"cost": parse_cost("1"), "tap": False,
                        "sacrifice_other": {"type": "@chosen_type", "count": 1},
                        "label": "Sacrificá una criatura del tipo elegido: indestructible", "effect": _eff_,
                        "target_spec": None, "target_count": 1})


@line("target opponent chooses x cards from their hand. look at those cards. you may cast a spell from among them "
      "without paying its mana cost.")
def _extract_brain(card, data, text, m):
    def _res(g, ctrl, targets):
        x = max(0, getattr(g, "spell_x", 0) or 0)

        def _go(o):
            n = min(x, len(o.hand))
            if n <= 0:
                return
            if _human(g, o):
                chosen = []

                def _step(k):
                    left = [c for c in o.hand if c not in chosen]
                    if k <= 0 or not left:
                        _cast_from(chosen)
                        return
                    _cdb()._human_target_choice(g, o, "etb_target", f"{card.name}: elegí {n} carta(s) de tu mano "
                                                f"({n - k + 1} de {n})", [(c.name, c) for c in left],
                                                lambda c: (chosen.append(c), _step(k - 1)))
                _cdb()._route_choice(g, o, lambda: _step(n), lambda: None)
                return
            # el rival elige lo que menos le duele: tierras y lo más barato
            chosen = sorted(o.hand, key=lambda c: (not c.is_land(), _cmc(c)))[:n]
            _cast_from(chosen)

        def _cast_from(chosen):
            opp = next((p for p in g.players if any(c in p.hand for c in chosen)), None)
            g.log(f"{ctrl.name} mira {', '.join(c.name for c in chosen)}")
            pool = sorted([c for c in chosen if not c.is_land() and c.cost is not None], key=lambda c: -_cmc(c))

            def _take(c):
                if opp is not None and c in opp.hand:
                    opp.hand.remove(c)
                    _cdb()._b31_free_cast(g, ctrl, c, owner=opp)
            _cdb()._b31_pick_card(g, ctrl, pool, f"{card.name}: ¿qué hechizo lanzás gratis?", _take)
        tg = next((t for t in (targets or ()) if isinstance(t, Player) and t is not ctrl), None)
        if tg is not None:
            _go(tg)
        else:
            _cdb()._pick_player(g, ctrl, _go, include_self=False, bot=lambda cands: max(cands, key=lambda o: len(o.hand)))
    card.on_cast_resolve = _res


@line("non-elf creatures get -2/-2 until end of turn.")
def _eyeblight_massacre(card, data, text, m):
    def _res(g, ctrl, targets):
        for pm in [c for pl in g.players for c in pl.creatures()]:
            if not pm.has_subtype("elf"):
                _pump(pm, -2, -2)
        g.sba()
        g.log(f"{card.name}: las criaturas no Elfo reciben -2/-2")
    card.on_cast_resolve = _res


@line("~ is all colors. this ability doesn't affect its color identity.")
def _fallaji(card, data, text, m):
    card.colors = {"W", "U", "B", "R", "G"}


@line("creatures enter tapped.")
def _false_floor(card, data, text, m):
    _add_tap_rule(card, lambda g, src, perm: True if perm.is_creature() else None)


@line("morph—return two islands you control to their owner's hand.")
def _fathom_seer(card, data, text, m):
    def _check(g, p, perm):
        return sum(1 for pm in p.battlefield if pm.card.is_land() and pm.has_subtype("island")) >= 2

    def _pay(g, p, perm):
        isl = sorted([pm for pm in p.battlefield if pm.card.is_land() and pm.has_subtype("island")],
                     key=lambda pm: not pm.tapped)[:2]
        for pm in isl:
            _cdb()._bounce_pm(g, pm, "vuelve a la mano (morph)")
    card.morph_alt = (_check, _pay)


@pattern(r"devour ([a-z]+) (\d+)")
def _devour_kind(card, data, text, m):
    kind, mult = m.group(1), int(m.group(2))

    def _etb(g, ctrl, perm):
        fodder = [pm for pm in list(ctrl.battlefield) if pm is not perm and pm.has_subtype(kind)]
        if not fodder:
            return

        def _done(chosen):
            n = 0
            for pm in chosen:
                if _live(pm):
                    g.to_graveyard(pm, "devorada")
                    n += 1
            if n:
                g.add_counters(perm, "+1/+1", mult * n)
                g.log(f"{perm.name} devora {n} {kind}(s): +{mult * n} contadores")
        _cdb()._multi_pick(g, ctrl, f"{perm.name}: ¿qué {kind}s devora?", [(x.name, x) for x in fodder], _done)
    _chain(card, "on_etb", _etb)


@line("whenever one or more cats you control deal combat damage to a player, destroy up to one target artifact or "
      "enchantment that player controls.")
def _feline_sovereign(card, data, text, m):
    def _cdd(g, perm, hits=(), **kw):
        ctrl = perm.controller
        for pl in _cdmg_groups(perm, hits, lambda s: s.has_subtype("cat")):
            cands = sorted([pm for pm in pl.battlefield if ({"artifact", "enchantment"} & pm.card.types)
                            and g.can_target(ctrl, pm)], key=lambda pm: -_cmc(pm))
            _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: destruí un artefacto o encantamiento de {pl.name}",
                               lambda pm: g.destroy(pm, perm.name), allow_none=True)
    _add_trig(card, "combat_damage_done", _cdd)


@line("if a creature you control dealing combat damage to a player causes a triggered ability of a permanent you "
      "control to trigger, that ability triggers an additional time.")
def _felix(card, data, text, m):
    def _td(g, src, perm, event, kw):
        me = src.controller
        if perm.controller is not me:
            return False
        if event in ("combat_damage_to_player", "group_combat_damage"):
            s = kw.get("source")
            return s is None or (getattr(s, "controller", None) is me)
        if event == "damage":
            s, t = kw.get("source"), kw.get("target")
            return bool(kw.get("combat")) and isinstance(t, Player) and isinstance(s, Permanent) \
                and s.controller is me and s.is_creature()
        if event == "combat_damage_done":
            return any(isinstance(t, Player) and isinstance(s, Permanent) and s.controller is me and s.is_creature()
                       for s, t, n in kw.get("hits", ()))
        return False
    card.trig_double = _td


@line('equipped creature has "whenever you gain life, this creature gets +x/+x until end of turn, where x is the '
      'amount of life you gained."')
def _frying_pan(card, data, text, m):
    def _gl(g, eq, player=None, amount=0, **kw):
        host = getattr(eq, "enchanting", None)
        if host is None or not _live(host) or player is not host.controller or amount <= 0:
            return
        _pump(host, amount, amount)
        g.log(f"{host.name} recibe +{amount}/+{amount}")
    _add_trig(card, "gain_life", _gl)


@line("~ deals 3 damage to each creature without flying if {r} was spent to cast this spell and 3 damage to each "
      "creature with flying if {g} was spent to cast this spell.")
def _firespout(card, data, text, m):
    def _res(g, ctrl, targets):
        cols = set(getattr(card, "_colors_spent", None) or ())
        crs = [c for pl in g.players for c in pl.creatures()]
        for c in crs:
            if ("R" in cols and not c.has("flying")) or ("G" in cols and c.has("flying")):
                g.deal_damage(None, c, 3)
        g.log(f"{card.name}: maná gastado {sorted(cols)}")
    card.on_cast_resolve = _res


@line('all slivers have "{1}, sacrifice this permanent: target sliver creature gets +2/+2 until end of turn."')
def _firewake(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        cands = sorted([c for pl in g.players for c in pl.creatures() if c.has_subtype("sliver") and _live(c)
                        and g.can_target(ctrl, c)], key=lambda c: (c.controller is not ctrl, -c.power))
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: Sliver que recibe +2/+2",
                           lambda c: (_pump(c, 2, 2), g.log(f"{c.name} recibe +2/+2")))
    ab = {"cost": parse_cost("1"), "tap": False, "sacrifice_self": True,
          "label": "Sacrificalo: un Sliver recibe +2/+2", "effect": _eff_, "target_spec": None, "target_count": 1}
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: pm.has_subtype("sliver"), (ab,), ()))
    card.static_grants = grants


@line("{t}: add two mana in any combination of colors. spend this mana only to cast elemental spells or activate "
      "abilities of elemental sources.")
def _flamebraider(card, data, text, m):
    card.produces = lambda perm, pl: {"W": 2, "U": 2, "B": 2, "R": 2, "G": 2}
    card.mana_any_combo = True          # "two mana in any combination of colors"

    def _ok(x):
        c = getattr(x, "card", x)
        return "elemental" in {s.lower() for s in getattr(c, "subtypes", ())} or bool(getattr(c, "changeling", False))
    card.mana_only_for = _ok


@line("creatures your opponents control have base power and toughness 0/1 until end of turn.")
def _flatline(card, data, text, m):
    def _res(g, ctrl, targets):
        for o in g.opponents(ctrl):
            for pm in o.creatures():
                pm._temp_base = (g.turn, (0, 1))
        g.sba()
        g.log(f"{card.name}: las criaturas rivales son 0/1 base este turno")
    card.on_cast_resolve = _res


@line("gravestorm")
def _gravestorm(card, data, text, m):
    def _ct(g, p, _prev=getattr(card, "cast_trigger", None)):
        if _prev is not None:
            _prev(g, p)
        gb = getattr(g, "_gy_from_bf", None)
        n = gb[1] if gb and gb[0] == g.turn else 0
        obj = next((o for o in reversed(g.stack) if getattr(o, "source", None) is card
                    and str(getattr(o, "label", "")).startswith("spell:")), None)
        if obj is None or n <= 0:
            return
        g.log(f"Gravestorm: {card.name} se copia {n} vez(ces)")
        for _ in range(n):
            g.copy_spell_on_stack(obj, controller=p)
    card.cast_trigger = _ct


@line("whenever one or more pirates you control deal damage to a player, ~ explores.")
def _francisco(card, data, text, m):
    def _explore(g, perm):
        _cdb()._explore_effect()(g, perm.controller, perm)

    def _dmg(g, perm, source=None, target=None, amount=0, combat=False, **kw):
        if combat or not isinstance(target, Player) or amount <= 0 or not isinstance(source, Permanent):
            return
        if source.controller is perm.controller and source.has_subtype("pirate"):
            _explore(g, perm)

    def _cdd(g, perm, hits=(), **kw):
        for _pl in _cdmg_groups(perm, hits, lambda s: s.has_subtype("pirate")):
            _explore(g, perm)
    _add_trig(card, "__x_damage", _dmg)
    _add_trig(card, "combat_damage_done", _cdd)


@line("fish you control have haste and can't be blocked by humans.")
def _lure_fish(card, data, text, m):
    _kind_grant(card, {"haste"}, lambda pm: pm.is_creature() and pm.has_subtype("fish"))
    card.grant_block_ban = lambda src, a, b: a.has_subtype("fish") and b.has_subtype("human")


@line("insatiable hunger — ~ attacks an opponent with the most life among your opponents each combat if able "
      "unless you control a creature named silver surfer, ~'s herald.")
def _galactus(card, data, text, m):
    def _hook(g, perm):
        ctrl = perm.controller
        if any(pm.name == "Silver Surfer, Galactus's Herald" and pm.is_creature() for pm in ctrl.battlefield):
            perm.must_attack = False
            perm.__dict__.pop("_forced_def", None)
            return
        opps = [o for o in g.opponents(ctrl) if not o.lost]
        if not opps:
            return
        top = max(o.life for o in opps)
        cur = perm.__dict__.get("_forced_def")
        if not (cur and cur[0] == g.turn and cur[1] in opps and cur[1].life == top):
            perm._forced_def = (g.turn, next(o for o in opps if o.life == top))
        perm.must_attack = True
    card.sba_hook = _hook


@line('you may cast aura and equipment spells from the top of your library. when you cast an equipment spell this way, '
      'it gains "when this equipment enters, attach it to target creature you control."')
def _galea(card, data, text, m):
    card.cast_top = "sub:Aura|Equipment"

    def _cast(g, perm, card=None, player=None, **kw):
        if card is not None and player is perm.controller and getattr(card, "_cast_top_via", None) is perm \
                and "equipment" in {s.lower() for s in card.subtypes} \
                and (getattr(g, "_casting_from_top", None) is card or getattr(card, "_cast_top_turn", None) == g.turn):
            card._fx_attach_turn = g.turn

    def _etb(g, perm, subject=None, **kw):
        if subject is None or getattr(subject.card, "_fx_attach_turn", None) != g.turn:
            return
        subject.card._fx_attach_turn = None
        ctrl = subject.controller
        cands = sorted([c for c in ctrl.creatures() if g.can_target(ctrl, c)], key=lambda c: -c.power)
        _cdb()._choose_tgt(g, ctrl, cands, f"{subject.name}: ¿a qué criatura se anexa?",
                           lambda c: _attach(g, subject, c))
    _add_trig(card, "cast", _cast)
    _add_trig(card, "etb", _etb)


@line("at the beginning of your upkeep, you may put a doctor creature card from your hand onto the battlefield. then if "
      "you control thirteen or more doctors, you win the game.")
def _gallifrey(card, data, text, m):
    def _upk(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return
        docs = sorted([c for c in ctrl.hand if c.is_creature() and "doctor" in {s.lower() for s in c.subtypes}],
                      key=lambda c: -_cmc(c))

        def _put(c):
            if c in ctrl.hand:
                ctrl.hand.remove(c)
                g.move_to_battlefield(c, ctrl)

        def _check():
            if sum(1 for pm in ctrl.battlefield if pm.has_subtype("doctor")) >= 13:
                g.win_game(ctrl, perm.name)
        _cdb()._b31_pick_card(g, ctrl, docs, f"{perm.name}: ¿qué Doctor ponés en el campo?",
                              lambda c: (_put(c), _check()), on_none=_check)
    _add_trig(card, "upkeep", _upk)


@line("whenever this creature attacks, each creature you control named ~ gets +1/+0 until end of turn.")
def _gary_clone(card, data, text, m):
    def _att(g, perm, **kw):
        for pm in perm.controller.battlefield:
            if pm.is_creature() and pm.name == "Gary Clone":
                _pump(pm, 1, 0)
    _add_trig(card, "attacks", _att)


@line('treasures you control are equipment in addition to their other types and have "equipped creature gets +2/+0," '
      'equip pirate {1}, and equip {3}.')
def _gemcutter(card, data, text, m):
    _equipify(card, lambda src, pm: pm.has_subtype("treasure"), 2,
              [("Pirate {1}", "Equipar (Pirata)", "Equipar (Pirate)"), ("{3}", "Equipar")])


@line("when you cycle this card, you may have target player lose life equal to the number of zombies on the battlefield.")
def _gempalm_polluter(card, data, text, m):
    def _cy(g, p):
        n = sum(1 for pl in g.players for pm in pl.battlefield if pm.has_subtype("zombie"))
        if n <= 0:
            return

        def _go(o):
            o.life -= n
            g.log(f"{card.name}: {o.name} pierde {n}")
        _may(g, p, f"{card.name}: ¿un jugador pierde {n}?", lambda: _cdb()._pick_player(g, p, _go, include_self=False))
    prev = getattr(card, "cycle_trigger", None)
    card.cycle_trigger = _cy if prev is None else (lambda g, p, _a=prev: (_a(g, p), _cy(g, p)))


@line("three autostubs — whenever another source you control deals exactly 1 damage to a permanent or player, ~ deals "
      "2 damage to that permanent or player.")
def _ghyrson(card, data, text, m):
    def _dmg(g, perm, source=None, target=None, amount=0, **kw):
        if amount != 1 or source is perm or target is None:
            return
        sctl = source.controller if isinstance(source, Permanent) else getattr(g, "_fx_controller", None)
        if sctl is not perm.controller:
            return
        if isinstance(target, Permanent) and not _live(target):
            return
        if isinstance(target, Player) and target.lost:
            return
        g.deal_damage(perm, target, 2)
    _add_trig(card, "__x_damage", _dmg)


@line("choose a creature or planeswalker you control. all damage that would be dealt this turn to you and permanents "
      "you control is dealt to the chosen permanent instead.")
def _gideons_sacrifice(card, data, text, m):
    def _res(g, ctrl, targets):
        pool = sorted([pm for pm in ctrl.battlefield if pm.is_creature() or pm.is_planeswalker()],
                      key=lambda pm: (pm.is_token is False, ctrl.is_commander(pm.card), pm.toughness))

        def _set(pm):
            ctrl._dmg_redirect = (g.turn, pm)
            g._any_dmg_mod = True
            g.log(f"{card.name}: el daño a {ctrl.name} y sus permanentes va a {pm.name}")
        _cdb()._choose_tgt(g, ctrl, pool, f"{card.name}: elegí una criatura o planeswalker", _set)
    card.on_cast_resolve = _res


@line("morph—sacrifice another creature.")
def _gift_doom_morph(card, data, text, m):
    def _check(g, p, perm):
        return any(pm is not perm and pm.is_creature() for pm in p.battlefield)

    def _pay(g, p, perm):
        pool = [pm for pm in p.battlefield if pm is not perm and pm.is_creature()]
        if pool:
            v = min(pool, key=lambda pm: (not pm.is_token, pm.power + pm.toughness))
            g.to_graveyard(v, "sacrificio (morph)")
    card.morph_alt = (_check, _pay)


@line("as this aura is turned face up, you may attach it to a creature.")
def _gift_doom_attach(card, data, text, m):
    def _up(g, p, pm):
        cands = sorted([c for pl in g.players for c in pl.creatures() if c is not pm],
                       key=lambda c: (c.controller is not p, -c.power))

        def _att(c):
            pm.enchanting = c
            g.log(f"{pm.name} se anexa a {c.name}")
        _cdb()._choose_tgt(g, p, cands, f"{pm.name}: ¿a qué criatura se anexa?", _att, allow_none=True, announce=False)
    prev = getattr(card, "on_turn_face_up", None)
    card.on_turn_face_up = _up if prev is None else (lambda g, p, pm, _a=prev: (_a(g, p, pm), _up(g, p, pm)))


@line("when this creature enters, if you control no face-down permanents, return this creature to its owner's hand "
      "and manifest dread.")
def _glitch_interpreter(card, data, text, m):
    def _etb(g, ctrl, perm):
        if any(getattr(pm.card, "_real", None) is not None and getattr(pm.card, "_fd_kind", None)
               for pm in ctrl.battlefield):
            return
        _cdb()._bounce_pm(g, perm, "vuelve a la mano")
        g.manifest(ctrl, 1, dread=True)
    _chain(card, "on_etb", _etb)


@line("{1}{g}, sacrifice another nonland permanent: this creature gets +2/+2 until end of turn.")
def _gluttonous_troll(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        _pump(perm, 2, 2)
        g.log(f"{perm.name} recibe +2/+2")
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if "+2/+2" not in str(ab.get("label", "")))
    _add_ability(card, {"cost": parse_cost("1G"), "tap": False, "sacrifice_other": {"type": "nonland", "count": 1},
                        "label": "Sacrificá otro permanente no tierra: +2/+2", "effect": _eff_,
                        "target_spec": None, "target_count": 1})


def _remove_from_combat(pm):
    for a in list(getattr(pm, "blocking", None) or ()):
        if pm in a.blocked_by:
            a.blocked_by.remove(pm)
    for b in list(getattr(pm, "blocked_by", None) or ()):
        if pm in b.blocking:
            b.blocking.remove(pm)
    pm.blocking, pm.blocked_by, pm.attacking = [], [], None


@line("whenever this creature blocks or becomes blocked, target opponent gains control of it.")
def _goblin_cadets(card, data, text, m):
    def _bb(g, perm, **kw):
        if not _live(perm):
            return
        opps = [o for o in g.opponents(perm.controller) if not o.lost]
        if not opps:
            return

        def _give(o):
            _remove_from_combat(perm)
            _steal(g, o, perm)
        _cdb()._pick_player(g, perm.controller, _give, include_self=False)
    _add_trig(card, "blocks", _bb)
    _add_trig(card, "becomes_blocked", _bb)


_GOLLUM = "Gollum, Obsessed Stalker"


@line("at the beginning of your end step, each opponent dealt combat damage this game by a creature named ~ loses "
      "life equal to the amount of life you gained this turn.")
def _gollum(card, data, text, m):
    def _dmg(g, perm, source=None, target=None, amount=0, combat=False, **kw):
        if combat and isinstance(target, Player) and isinstance(source, Permanent) and source.name == _GOLLUM:
            g.__dict__.setdefault("_gollum_hit", set()).add(id(target))

    def _end(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return
        ga = getattr(ctrl, "gained_amt", None)
        n = ga[1] if ga and ga[0] == g.turn else 0
        if n <= 0:
            return
        hit = g.__dict__.get("_gollum_hit") or set()
        for o in g.opponents(ctrl):
            if id(o) in hit:
                o.life -= n
                g.log(f"{perm.name}: {o.name} pierde {n}")
    _add_trig(card, "__x_damage", _dmg)
    _add_trig(card, "end_step", _end)


@line("gates you control enter untapped.")
def _gond_gate(card, data, text, m):
    _add_tap_rule(card, lambda g, src, perm: False if (perm.controller is src.controller and perm.has_subtype("gate"))
                  else None)


@line("juggernauts you control attack each combat if able.")
def _graaz_attack(card, data, text, m):
    def _hook(g, perm):
        for pm in perm.controller.battlefield:
            if pm.is_creature() and pm.has_subtype("juggernaut"):
                pm.must_attack = True
    prev = getattr(card, "sba_hook", None)
    card.sba_hook = _hook if prev is None else (lambda g, p, _a=prev: (_a(g, p), _hook(g, p)))


@line("juggernauts you control can't be blocked by walls.")
def _graaz_walls(card, data, text, m):
    card.grant_block_ban = lambda src, a, b: a.has_subtype("juggernaut") and b.has_subtype("wall")


@line("other creatures you control have base power and toughness 5/3 and are juggernauts in addition to their other "
      "creature types.")
def _graaz_base(card, data, text, m):
    card.base_pt_static = (lambda src, pm: pm is not src and pm.controller is src.controller and pm.is_creature(),
                           (5, 3))
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: pm is not src and pm.controller is src.controller and pm.is_creature(), (),
                   ("Juggernaut",)))
    card.static_grants = grants


@line("whenever equipped creature attacks, you may have target creature block it this turn if able.")
def _grappling_hook(card, data, text, m):
    def _att(g, eq, defender=None, subject=None, **kw):
        host = subject or getattr(eq, "enchanting", None)
        if host is None or not _live(host):
            return
        dpl = defender if isinstance(defender, Player) else getattr(defender, "controller", None)
        if dpl is None:
            return
        ctrl = eq.controller
        cands = sorted([c for c in dpl.creatures() if not c.tapped and g.can_target(ctrl, c)
                        and g._can_block_evasion(host, c)], key=lambda c: (c.toughness - c.damage, -c.power))

        def _mb(c):
            c._must_block = host
            g.log(f"{eq.name}: {c.name} debe bloquear a {host.name}")
        _cdb()._choose_tgt(g, ctrl, cands, f"{eq.name}: ¿qué criatura debe bloquear a {host.name}?", _mb,
                           allow_none=True)
    _add_trig(card, "attacks", _att)


@line("creatures without flying get -2/-0.")
def _grav_shift(card, data, text, m):
    if "creatures with flying get +2/+0" in (data.get("oracle_text") or "").lower():
        return                          # la carta completa ya la arma cardsdb (los dos modificadores juntos)
    _add_static(card, lambda src, tgt: (0, 0) if tgt.has("flying") else (-2, 0))


def _blue_any(ab):
    """'You may spend blue mana as though it were mana of any color to activate those
    abilities': el coste queda igual; al pagarlo el motor deja que el maná azul (de
    tierras o flotante) pague cualquier símbolo de color (`spend_as_any`)."""
    return dict(ab, spend_as_any="U")


@line("aberrant tinkering — when this creature enters and at the beginning of your upkeep, each horror you control "
      "gains all activated abilities of target artifact an opponent controls until end of turn. you may spend blue "
      "mana as though it were mana of any color to activate those abilities.")
def _grell(card, data, text, m):
    def _pick(g, ctrl, perm):
        cands = sorted([pm for o in g.opponents(ctrl) for pm in o.battlefield if "artifact" in pm.card.types
                        and pm.card.activated_abilities and g.can_target(ctrl, pm)],
                       key=lambda pm: -len(pm.card.activated_abilities))

        def _set(a):
            perm._grell = (g.turn, a)
            g.sba()
            g.log(f"{perm.name}: tus Horrores ganan las habilidades de {a.name}")
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: elegí un artefacto rival", _set)

    def _abs(src, pm):
        gr = getattr(src, "_grell", None)
        if not gr or gr[0] != getattr(src.game, "turn", None) or not _live(gr[1]):
            return ()
        return tuple(_blue_any(a) for a in (gr[1].card.activated_abilities or ()) if a.get("_sgrant") is None)
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: pm.controller is src.controller and pm.has_subtype("horror"), _abs, ()))
    card.static_grants = grants
    _chain(card, "on_etb", _pick)
    _add_trig(card, "upkeep", lambda g, perm, player=None, **kw: _pick(g, perm.controller, perm)
              if player in (None, perm.controller) else None)


@line("as long as ~ isn't on the battlefield, it's a 1/1 insect creature in addition to its other types.")
def _grist(card, data, text, m):
    card.types = set(card.types) | {"creature"}
    card.subtypes = set(card.subtypes) | {"Insect"}
    card.power, card.toughness = 1, 1
    card.creature_off_bf = True


@line('other creatures have "whenever this creature attacks, you may have it fight ~."')
def _grothama_fight(card, data, text, m):
    def _att(g, perm, attacker=None, **kw):
        if attacker is None or attacker is perm or not _live(perm) or not _live(attacker):
            return
        ac = attacker.controller
        gro_left = perm.toughness - perm.damage

        def _fight():
            if not (_live(perm) and _live(attacker)):
                return
            g.log(f"{attacker.name} pelea con {perm.name}")
            a_pow, g_pow = max(0, attacker.power), max(0, perm.power)
            g.deal_damage(attacker, perm, a_pow)
            g.deal_damage(perm, attacker, g_pow)
        kills = attacker.power >= gro_left or attacker.has("deathtouch")
        survives = attacker.toughness - attacker.damage > perm.power or attacker.has("indestructible")
        want = (ac is not perm.controller and (kills or survives)) or (ac is perm.controller and survives)
        _may(g, ac, f"¿{attacker.name} pelea con {perm.name}?", _fight, auto=(_fight if want else (lambda: None)))
    _add_trig(card, "any_creature_attacks", _att)


@line("when ~ leaves the battlefield, each player draws cards equal to the amount of damage dealt to ~ this turn by "
      "sources they controlled.")
def _grothama_leave(card, data, text, m):
    def _dmg(g, perm, source=None, target=None, amount=0, **kw):
        if target is not perm or amount <= 0:
            return
        sctl = source.controller if isinstance(source, Permanent) else getattr(g, "_fx_controller", None)
        if sctl is None:
            return
        rec = perm.__dict__.get("_groth")
        if not rec or rec[0] != g.turn:
            rec = perm._groth = (g.turn, {})
        rec[1][sctl] = rec[1].get(sctl, 0) + amount

    def _leave(g, ctrl, perm):
        rec = perm.__dict__.get("_groth")
        if not rec or rec[0] != g.turn:
            return
        for pl, n in rec[1].items():
            if not pl.lost and n > 0:
                pl.draw(n, g)
                g.log(f"{perm.name}: {pl.name} roba {n}")
    _add_trig(card, "__x_damage", _dmg)
    _chain(card, "on_leave", _leave)


def _protect_from_player(g, obj, pl):
    cur = obj.__dict__.get("_prot_pl")
    obj._prot_pl = (g.turn, (set(cur[1]) if cur and cur[0] == g.turn else set()) | {pl})


@line("reveal the player you chose: you and target permanent you control each gain protection from the chosen player "
      "until end of turn. activate only once.")
def _guardian_archon(card, data, text, m):
    def _choose(g, ctrl, perm):
        if getattr(perm, "chosen_opp", None) is None:
            opps = [o for o in g.opponents(ctrl) if not o.lost]
            if opps:
                _ask(g, ctrl, f"{perm.name}: elegí en secreto un rival", [(o.name, o) for o in opps],
                     lambda o: setattr(perm, "chosen_opp", o),
                     bot=lambda opts: max(opts, key=lambda kv: sum(c.power for c in kv[1].creatures()))[1])

    def _eff_(g, ctrl, perm, targets, tgt=None):
        ch = getattr(perm, "chosen_opp", None)
        if ch is None or getattr(perm, "_archon_used", False):
            return
        perm._archon_used = True
        g.log(f"{perm.name}: revela a {ch.name}")
        _protect_from_player(g, ctrl, ch)
        if tgt is None and targets:
            tgt = targets[0]             # objetivo elegido al activar (humano)
        cands = sorted([pm for pm in ctrl.battlefield], key=lambda pm: -(_cmc(pm) + (pm.power if pm.is_creature() else 0)))
        if tgt is not None and tgt in cands and targets:
            _protect_from_player(g, tgt, ch)
            return
        if tgt is not None and tgt in cands:
            cands = [tgt] + [x for x in cands if x is not tgt]
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: permanente que gana protección contra {ch.name}",
                           lambda pm: _protect_from_player(g, pm, ch))

    def _auto(g, perm, caster=None, card=None, **kw):
        ctrl = perm.controller
        if _human(g, ctrl) or getattr(perm, "_archon_used", False) or caster is not getattr(perm, "chosen_opp", None):
            return
        obj = next((o for o in reversed(g.stack) if getattr(o, "source", None) is card), None)
        tg = [t for t in (getattr(obj, "targets", None) or ()) if t is ctrl or getattr(t, "controller", None) is ctrl]
        if tg:
            _eff_(g, ctrl, perm, [], tgt=next((t for t in tg if isinstance(t, Permanent)), None))
    _chain(card, "on_etb", _choose)
    def _resp(g, perm, obj):
        ctrl = perm.controller
        return getattr(obj, "controller", None) is getattr(perm, "chosen_opp", None) and any(
            t is ctrl or getattr(t, "controller", None) is ctrl for t in (getattr(obj, "targets", None) or ()))
    _add_ability(card, {"cost": Cost(0, ()), "tap": False, "once": True,
                        "label": "Revelá al jugador elegido: protección contra él", "effect": _eff_,
                        "target_spec": "own_perm", "target_count": 1, "respond_to": _resp,
                        "ai": lambda g, me, pm: False})
    _add_trig(card, "opp_cast", _auto)


@line("when this creature enters, any number of other target creatures you control phase out.")
def _guardian_faith(card, data, text, m):
    def _etb(g, ctrl, perm):
        pool = [c for c in ctrl.creatures() if c is not perm and g.can_target(ctrl, c)]
        if not pool:
            return
        if _human(g, ctrl):
            _cdb()._multi_pick(g, ctrl, f"{perm.name}: criaturas que salen de fase",
                               [(_cdb()._tgt_label(g, c), c) for c in pool],
                               lambda ch: [g.phase_out(c) for c in ch if _live(c)])
            return
        # bot: las que están en peligro (dañadas, atacadas, o hay una barrida en la pila)
        danger = bool(g.stack) or any(c.damage > 0 for c in pool)
        if danger:
            for c in pool:
                g.phase_out(c)
    _chain(card, "on_etb", _etb)


@line("{3}, {t}, pay x {e}, sacrifice this land: destroy target nonland permanent with mana value x. activate only as "
      "a sorcery.")
def _helios_one(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        e = getattr(ctrl, "energy", 0)
        cands = sorted([pm for o in g.opponents(ctrl) for pm in o.battlefield if not pm.card.is_land()
                        and _cmc(pm) <= e and g.can_target(ctrl, pm)], key=lambda pm: -_cmc(pm))

        def _go(pm):
            x = _cmc(pm)
            if getattr(ctrl, "energy", 0) < x:
                return
            ctrl.energy -= x
            g.log(f"{ctrl.name} paga {x} de energía")
            g.destroy(pm, perm.name)
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: destruí un permanente no tierra (pagás su VM en energía)", _go)
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if "nonland permanent with mana value" not in str(ab.get("label", "")).lower())
    _add_ability(card, {"cost": parse_cost("3"), "tap": True, "sacrifice_self": True, "sorcery_speed": True,
                        "label": "Pagá X energía y sacrificala: destruí un permanente no tierra de VM X",
                        "effect": _eff_, "target_spec": None, "target_count": 1,
                        "only_if": lambda g, c: any(not pm.card.is_land() and _cmc(pm) <= getattr(c, "energy", 0)
                                                    for o in g.opponents(c) for pm in o.battlefield)})


@line("whenever you cast a spell, return up to one target nonland permanent an opponent controls with mana value less "
      "than or equal to that spell's mana value to its owner's hand.")
def _hammerhead(card, data, text, m):
    def _cast(g, perm, card=None, player=None, **kw):
        ctrl = perm.controller
        if card is None or player is not ctrl:
            return
        n = _cmc(card)
        cands = sorted([pm for o in g.opponents(ctrl) for pm in o.battlefield if not pm.card.is_land()
                        and _cmc(pm) <= n and g.can_target(ctrl, pm)], key=lambda pm: -_cmc(pm))
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: devolvé un permanente rival (VM ≤ {n})",
                           lambda pm: _cdb()._bounce_pm(g, pm), allow_none=True)
    _add_trig(card, "cast", _cast)


@line("when this enchantment enters, each player gains 5 life and draws a card.")
def _happily_ever_after(card, data, text, m):
    def _etb(g, ctrl, perm):
        for pl in [p for p in g.players if not p.lost]:
            g.gain_life(pl, 5)
        for pl in [p for p in g.players if not p.lost]:
            pl.draw(1, g)
    _chain(card, "on_etb", _etb)


@line("when this creature enters, you may return target tapped creature an opponent controls to its owner's hand.")
def _harbinger_tides(card, data, text, m):
    def _etb(g, ctrl, perm):
        cands = sorted([c for o in g.opponents(ctrl) for c in o.creatures() if c.tapped and g.can_target(ctrl, c)],
                       key=lambda c: -(_cmc(c) + c.power))
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: ¿devolver una criatura girada rival?",
                           lambda c: _cdb()._bounce_pm(g, c), allow_none=True)
    _chain(card, "on_etb", _etb)


@line("if a triggered ability of a shaman or another wizard you control triggers, that ability triggers an additional "
      "time.")
def _harmonic_prodigy(card, data, text, m):
    card.trig_double = lambda g, src, perm, event, kw: perm.controller is src.controller and (
        perm.has_subtype("shaman") or (perm is not src and perm.has_subtype("wizard")))


@line("non-archon creatures have base power and toughness 3/3.")
def _harmonious_archon(card, data, text, m):
    card.base_pt_static = (lambda src, pm: pm.is_creature() and not pm.has_subtype("archon"), (3, 3))


@line('commander creatures you own have "whenever this creature becomes tapped, it and other creatures you control '
      'that share a creature type with it each get +2/+0 and gain undying until end of turn."')
def _haunted_one(card, data, text, m):
    def _tap(g, perm, subject=None, **kw):
        me = perm.controller
        if subject is None or not subject.is_creature() or not me.is_commander(getattr(subject.card, "_real", None)
                                                                                 or subject.card):
            return
        if g.owner_of(subject) is not me:
            return
        ctl = subject.controller
        subs = {s.lower() for s in subject.card.subtypes}
        group = [subject] + [c for c in ctl.creatures() if c is not subject
                             and (getattr(c.card, "changeling", False) or subs & {s.lower() for s in c.card.subtypes})]
        for c in group:
            _pump(c, 2, 0)
            c.temp_keywords.add("undying")
        g.log(f"{perm.name}: {subject.name} y {len(group) - 1} más reciben +2/+0 y persistencia (undying)")
    _add_trig(card, "perm_tapped", _tap)


@line("when this creature enters, you may attach any number of auras and equipment you control to it.")
def _heavenly_blademaster(card, data, text, m):
    def _etb(g, ctrl, perm):
        pool = [x for x in ctrl.battlefield if x is not perm and (
            _is_equipment(x) or "aura" in {s.lower() for s in x.card.subtypes})
            and getattr(x, "enchanting_player", None) is None]
        if _human(g, ctrl):
            _attach_any_number(g, ctrl, perm, pool, f"{perm.name}: Auras y Equipos para anexarle")
            return
        # bot: solo lo que está en sus propias criaturas o suelto (no quita auras de control a rivales)
        for x in pool:
            h = getattr(x, "enchanting", None)
            if h is None or (h.controller is ctrl and h is not perm):
                _attach(g, x, perm)
    _chain(card, "on_etb", _etb)


@line("when this creature enters, you may put a commander you own from the command zone onto the battlefield. it "
      "gains haste. return it to the command zone at the beginning of the next end step.")
def _hellkite_courser(card, data, text, m):
    def _etb(g, ctrl, perm):
        cmds = [c for c in ctrl.command if ctrl.is_commander(c) and _is_perm_card(c)]

        def _put(c):
            if c not in ctrl.command:
                return
            ctrl.command.remove(c)
            pm = g.move_to_battlefield(c, ctrl)
            if pm is None:
                return
            pm.temp_keywords.add("haste")
            pm.perma_keywords.add("haste")

            def _back(gg, _pm=pm, _c=c):
                if _live(_pm):
                    _pm.controller.battlefield.remove(_pm)
                    gg.note_departure(_pm, "bounced")
                    if _pm.card.on_leave:
                        _pm.card.on_leave(gg, _pm.controller, _pm)
                    ctrl.command.append(_c)
                    gg.log(f"{_c.name} vuelve a la zona de mando")
            g.delayed_end.append(_back)
            g.log(f"{perm.name}: {c.name} entra al campo con prisa")
        _cdb()._b31_pick_card(g, ctrl, cmds, f"{perm.name}: ¿qué comandante ponés en el campo?", _put)
    _chain(card, "on_etb", _etb)


@line('all slivers have "pay 2 life: return this permanent to its owner\'s hand."')
def _hibernation_sliver(card, data, text, m):
    _sliver_grant(card, "Pay 2 life: Return this permanent to its owner's hand.")


@line("when this creature enters, for each opponent, choose a creature with the greatest power among creatures that "
      "player controls. destroy those creatures.")
def _highcliff(card, data, text, m):
    def _etb(g, ctrl, perm):
        victims = []
        for o in g.opponents(ctrl):
            crs = o.creatures()
            if not crs:
                continue
            top = max(c.power for c in crs)
            best = [c for c in crs if c.power == top]
            if len(best) > 1 and _human(g, ctrl):
                _cdb()._route_choice(g, ctrl, lambda _b=best: _cdb()._human_target_choice(
                    g, ctrl, "etb_target", f"{perm.name}: elegí cuál destruir", [(_cdb()._tgt_label(g, x), x)
                                                                                for x in _b],
                    lambda x: g.destroy(x, perm.name)), lambda _b=best: g.destroy(_b[0], perm.name))
            else:
                victims.append(max(best, key=lambda c: _cmc(c)))
        for v in victims:
            g.destroy(v, perm.name)
    _chain(card, "on_etb", _etb)


# --------------------------------------------------------------------------- #
# H (cont.) – M
# --------------------------------------------------------------------------- #

@line("this artifact can't be sacrificed.")
def _hithlain_rope(card, data, text, m):
    card.no_sacrifice = True


@line("whenever equipped creature deals combat damage, you may put an aura card from your hand onto the battlefield "
      "attached to it.")
def _holy_avenger(card, data, text, m):
    def _dmg(g, eq, source=None, amount=0, combat=False, **kw):
        host = getattr(eq, "enchanting", None)
        if not combat or source is None or source is not host or amount <= 0:
            return
        key = (g.turn, getattr(g, "_dmg_step", 0))
        if getattr(eq, "_ha_step", None) == key:
            return                       # una vez por paso de daño (aunque golpee a varios)
        eq._ha_step = key
        ctrl = eq.controller
        auras = sorted([c for c in ctrl.hand if "aura" in {s.lower() for s in c.subtypes}], key=lambda c: -_cmc(c))

        def _put(c):
            if c not in ctrl.hand or not _live(host):
                return
            ctrl.hand.remove(c)
            c._mutate_onto = None
            pm = g.move_to_battlefield(c, ctrl)
            if pm is not None:
                pm.enchanting = host
                pm.__dict__.pop("_awaiting_host", None)
                _cdb()._grant_to_host(g, pm, host)
                g.log(f"{eq.name}: {c.name} entra anexada a {host.name}")
        _cdb()._b31_pick_card(g, ctrl, auras, f"{eq.name}: ¿qué Aura ponés anexada a {host.name}?", _put)
    _add_trig(card, "__x_damage", _dmg)


def _untap_self_ab(card, kind, label):
    def _eff_(g, ctrl, perm, targets):
        if perm.tapped:
            perm.tapped = False
            g.log(f"{perm.name} se endereza")
    _add_ability(card, {"cost": Cost(0, ()), "tap": False, "tap_others": {"type": kind, "n": 1},
                        "label": label, "effect": _eff_, "target_spec": None, "target_count": 1})


@line("tap an untapped legendary permanent you control: untap this artifact.")
def _honor_worn_shaku(card, data, text, m):
    _untap_self_ab(card, "legendary", "Girá un permanente legendario: enderezalo")


@line("tap an untapped legendary creature you control: untap this artifact.")
def _leyline_dowser(card, data, text, m):
    _untap_self_ab(card, "legendary_creature", "Girá una criatura legendaria: enderezalo")


@line("whenever one or more zombies you control deal combat damage to one or more of your opponents, you may draw "
      "cards equal to the number of opponents dealt damage this way. if you do, discard that many cards.")
def _hordewing(card, data, text, m):
    def _cdd(g, perm, hits=(), **kw):
        ctrl = perm.controller
        n = len([o for o in _cdmg_groups(perm, hits, lambda s: s.has_subtype("zombie")) if o is not ctrl])
        if n <= 0:
            return

        def _do():
            ctrl.draw(n, g)
            _cdb()._human_or_auto_discard(g, ctrl, n)
        _may(g, ctrl, f"{perm.name}: ¿robar {n} y descartar {n}?", _do)
    _add_trig(card, "combat_damage_done", _cdd)


@line("whenever ~ attacks, you may pay {r}{g}{w}{u}. if you do, until end of turn, whenever he deals combat damage to "
      "an opponent, he deals that much damage to each other opponent.")
def _human_torch(card, data, text, m):
    cost = parse_cost("RGWU")

    def _att(g, perm, **kw):
        ctrl = perm.controller
        if not ctrl.can_pay(cost):
            return

        def _do():
            if not ctrl.pay(cost):
                return

            def _splash(gg, src, tgt, amt, _p=perm):
                if isinstance(tgt, Player) and tgt is not _p.controller:
                    for o in gg.opponents(_p.controller):
                        if o is not tgt and not o.lost:
                            gg.deal_damage(_p, o, amt)
            perm._cdmg_this_turn = list(getattr(perm, "_cdmg_this_turn", None) or []) + [(g.turn, ctrl, _splash)]
            g.log(f"{perm.name}: su daño de combate a un rival se repite al resto este turno")
        _may(g, ctrl, f"{perm.name}: ¿pagar {{R}}{{G}}{{W}}{{U}}?", _do)
    _add_trig(card, "attacks", _att)


@line("if this spell was kicked, untap all forests put onto the battlefield this way. they become 3/3 green creatures "
      "with haste that are still lands.")
def _hunting_wilds(card, data, text, m):
    prev = card.on_cast_resolve

    def _res(g, ctrl, targets):
        before = {id(pm) for pm in ctrl.battlefield}
        if prev is not None:
            prev(g, ctrl, targets)
        if not getattr(card, "_kicked", False):
            return
        for pm in ctrl.battlefield:
            if id(pm) not in before and pm.card.is_land() and pm.has_subtype("forest"):
                pm.tapped = False
                pm.animated = True
                pm.set_base_pt = (3, 3)
                pm.perma_keywords.add("haste")
                pm.card.colors = {"G"}
                g.log(f"{pm.name} se vuelve una criatura 3/3 verde con prisa")
    card.on_cast_resolve = _res


@line("whenever ~ attacks, if it's modified, you may have it deal damage equal to its power to you and any target.")
def _ian(card, data, text, m):
    def _att(g, perm, **kw):
        if not _modified(perm):
            return
        ctrl = perm.controller
        n = max(0, perm.power)
        if n <= 0:
            return

        def _do():
            g.deal_damage(perm, ctrl, n)
            _any_target_dmg(g, ctrl, perm, n)
        _may(g, ctrl, f"{perm.name}: ¿hacer {n} de daño a vos y a cualquier objetivo?", _do,
             auto=(_do if ctrl.life > n + 10 else (lambda: None)))
    _add_trig(card, "attacks", _att)


@line("if you would roll one or more planar dice, instead roll that many planar dice plus one and ignore one.")
def _ichor_elixir(card, data, text, m):
    card.planar_dice_extra = 1          # sin Planechase en el motor: no hay dados planares que tirar


@line("{t}: roll the planar die. activate only as a sorcery.")
def _roll_planar_die(card, data, text, m):
    # Commander sin Planechase: tirar el dado planar no tiene efecto (ni caos ni planeswalk).
    # La habilidad existe (el humano puede activarla) pero el bot no gira la fuente por nada.
    def eff(game, ctrl, perm, targets=None):
        game.log(f"{perm.name}: dado planar sin mazo planar — no ocurre nada")
    card.activated_abilities = tuple(
        dict(ab, effect=eff, ai_if=(lambda g, pm: False)) if "planar die" in str(ab.get("label", "")).lower()
        else ab for ab in (card.activated_abilities or ()))


@line('enchanted creature has "whenever this creature attacks alone, it gets +x/+x until end of turn, where x is the '
      'number of nonland permanents you control."')
def _idolized(card, data, text, m):
    def _alone(g, aura, subject=None, **kw):
        host = getattr(aura, "enchanting", None)
        if host is None or subject is not host:
            return
        x = sum(1 for pm in host.controller.battlefield if not pm.card.is_land())
        _pump(host, x, x)
        g.log(f"{host.name} ataca sola: +{x}/+{x}")
    _add_trig(card, "attacks_alone", _alone)


@line("cast this spell only during the declare blockers step on an opponent's turn.")
def _illusionists_gambit(card, data, text, m):
    card.cast_only_if = lambda g, p: (getattr(g, "_blocks_done", False) and getattr(g, "_combat_on", False)
                                      and not _ctrl_turn(g, p))


@line("paradox — ~ deals x damage to each opponent and each creature they control, where x is 1 plus the number of "
      "spells you've cast from anywhere other than your hand this turn.")
def _impending_flux(card, data, text, m):
    def _res(g, ctrl, targets):
        x = 1 + sum(1 for c in _cast_log(g, ctrl) if not getattr(c, "_cast_from_hand", False))
        for o in g.opponents(ctrl):
            g.deal_damage(None, o, x)
            for c in list(o.creatures()):
                g.deal_damage(None, c, x)
        g.log(f"{card.name}: {x} de daño a cada rival y sus criaturas")
    card.on_cast_resolve = _res


@line("each player may discard their hand and draw cards equal to the greatest mana value of a commander they own on "
      "the battlefield or in the command zone.")
def _imposing_grandeur(card, data, text, m):
    def _res(g, ctrl, targets):
        for pl in [p for p in g.players if not p.lost]:
            mvs = [_cmc(c) for c in pl.command if pl.is_commander(c)] + \
                [_cmc(pm) for q in g.players for pm in q.battlefield if pl.is_commander(getattr(pm.card, "_real", None)
                                                                                         or pm.card)]
            n = max(mvs, default=0)

            def _do(_pl=pl, _n=n):
                hand = list(_pl.hand)
                for c in hand:
                    if c in _pl.hand:
                        _pl.hand.remove(c)
                        g.discard_card(_pl, c)
                _pl.draw(_n, g)
                g.log(f"{_pl.name} descarta {len(hand)} y roba {_n}")
            _may(g, pl, f"{card.name}: ¿descartar tu mano y robar {n}?", _do,
                 auto=(_do if n > len(pl.hand) else (lambda: None)))
    card.on_cast_resolve = _res


@line("enchanted creature's controller may have it assign its combat damage as though it weren't blocked.")
def _indomitable_might(card, data, text, m):
    card.aura_keywords = set(getattr(card, "aura_keywords", set()) or set()) | {"assign_unblocked"}


@line("at the beginning of your end step, you may sacrifice a creature. if you do, look at the top x cards of your "
      "library, where x is that creature's mana value. you may put a creature card from among them onto the "
      "battlefield. put the rest on the bottom of your library in a random order.")
def _industrial_adv(card, data, text, m):
    def _end(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return
        crs = sorted([c for c in ctrl.creatures() if not g._unsacrificable(c)],
                     key=lambda c: (c.is_token is False, _cmc(c) - c.power))

        def _sac(c):
            if not _live(c):
                return
            x = _cmc(c)
            g.to_graveyard(c, f"sacrificio ({perm.name})")
            top = ctrl.library[-x:] if x else []
            if x:
                del ctrl.library[-x:]
            pool = sorted([k for k in top if k.is_creature()], key=lambda k: -_cmc(k))

            def _put(k):
                if k in top:
                    top.remove(k)
                    g.move_to_battlefield(k, ctrl)
            try:
                _cdb()._b31_pick_card(g, ctrl, pool, f"{perm.name}: ¿qué criatura ponés en el campo?", _put)
            finally:
                _cdb()._bottom_random(g, ctrl, top)
        if _human(g, ctrl):
            _cdb()._choose_tgt(g, ctrl, crs, f"{perm.name}: ¿sacrificar una criatura?", _sac, allow_none=True)
        else:
            cheap = [c for c in crs if c.is_token or (_cmc(c) >= 3 and c.power <= 2)]
            if cheap:
                _sac(cheap[0])
    _add_trig(card, "end_step", _end)


@line("at the beginning of your end step, you may untap all lands you control. if you do, you can't cast spells until "
      "your next turn.")
def _innocuous(card, data, text, m):
    def _end(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return

        def _do():
            for pm in ctrl.lands():
                pm.tapped = False
            ctrl.__dict__["_no_cast_lock"] = True
            g.log(f"{perm.name}: {ctrl.name} endereza sus tierras y no puede lanzar hechizos hasta su próximo turno")
        _may(g, ctrl, f"{perm.name}: ¿enderezar tus tierras (sin lanzar hechizos hasta tu próximo turno)?", _do,
             auto=lambda: None)
    _add_trig(card, "end_step", _end)


@line("choose an opponent. untap all nonland permanents you control and all nonland permanents that player controls.")
def _intellectual_untap(card, data, text, m):
    if "you and that player each draw three cards" in (data.get("oracle_text") or "").lower():
        return                          # la carta completa ya la arma cardsdb (las dos partes)

    def _res(g, ctrl, targets):
        def _go(o):
            for pl in (ctrl, o):
                for pm in pl.battlefield:
                    if not pm.card.is_land():
                        pm.tapped = False
            g.log(f"{card.name}: se enderezan los permanentes no tierra de {ctrl.name} y {o.name}")
        _cdb()._pick_opponent(g, ctrl, _go)
    _chain_resolve(card, _res)


@line("you may cast spells from the top of your library by sacrificing a nonland permanent in addition to paying their "
      "other costs.")
def _into_the_pit(card, data, text, m):
    card.cast_top = "any"

    def _can(g, p):
        return any(not pm.card.is_land() and not g._unsacrificable(pm) for pm in p.battlefield)

    def _pay(g, p):
        pool = sorted([pm for pm in p.battlefield if not pm.card.is_land() and not g._unsacrificable(pm)],
                      key=lambda pm: (not pm.is_token, p.is_commander(pm.card), _cmc(pm)))
        if _human(g, p):
            _cdb()._route_choice(g, p, lambda: _cdb()._human_target_choice(
                g, p, "etb_target", "Into the Pit: sacrificá un permanente no tierra",
                [(_cdb()._tgt_label(g, x), x) for x in pool], lambda x: g.to_graveyard(x, "sacrificio (Into the Pit)")),
                lambda: None)
        elif pool:
            g.to_graveyard(pool[0], "sacrificio (Into the Pit)")
    card.cast_top_extra = (_can, _pay)


@line("for each aura and equipment you control, you may attach it to a creature you control.")
def _inventory_mgmt(card, data, text, m):
    def _res(g, ctrl, targets):
        items = [x for x in ctrl.battlefield if (_is_equipment(x) or "aura" in {s.lower() for s in x.card.subtypes})
                 and getattr(x, "enchanting_player", None) is None]
        crs = sorted(ctrl.creatures(), key=lambda c: -(c.power + c.toughness))
        if not crs:
            return
        if _human(g, ctrl):
            def _step(i):
                if i >= len(items):
                    return
                x = items[i]
                _cdb()._human_target_choice(g, ctrl, "etb_target", f"{card.name}: ¿a qué criatura anexás {x.name}?",
                                            [(_cdb()._tgt_label(g, c), c) for c in crs],
                                            lambda c: (_attach(g, x, c), _step(i + 1)), allow_none=True,
                                            on_none=lambda: _step(i + 1))
            _cdb()._route_choice(g, ctrl, lambda: _step(0), lambda: None)
            return
        for x in items:
            h = getattr(x, "enchanting", None)
            if h is None or h.controller is ctrl:
                if h is None or h is not crs[0]:
                    _attach(g, x, crs[0])
    card.on_cast_resolve = _res


@line("at the beginning of combat on your turn, switch the power and toughness of each of any number of target "
      "creatures until end of turn.")
def _inversion_behemoth(card, data, text, m):
    def _bc(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return

        def _switch(c):
            if not g.announce_target(ctrl, c):   # objetivo anunciado (Frost Titan…)
                return
            g.switch_pt(c)                       # capa 7e hasta el fin del turno
            g.log(f"{perm.name}: {c.name} intercambia fuerza y resistencia ({c.power}/{c.toughness})")
        pool = [c for pl in g.players for c in pl.creatures() if g.can_target(ctrl, c)]
        if _human(g, ctrl):
            _cdb()._multi_pick(g, ctrl, f"{perm.name}: criaturas que intercambian F/R",
                               [(_cdb()._tgt_label(g, c), c) for c in pool], lambda ch: [_switch(c) for c in ch])
            return
        for c in pool:
            if c.controller is ctrl and c.toughness > c.power + 1 and not c.summoning_sick:
                _switch(c)
            elif c.controller is not ctrl and c.power > c.toughness and c.toughness - c.damage <= 2 and c.power >= 3:
                pass
        g.sba()
    _add_trig(card, "begin_combat", _bc)


@line("count the number of cards in your library. your life total becomes that number.")
def _invincible_hymn(card, data, text, m):
    def _res(g, ctrl, targets):
        n = len(ctrl.library)
        if n > ctrl.life:
            g.gain_life(ctrl, n - ctrl.life)
        else:
            ctrl.life = n
        g.log(f"{card.name}: la vida de {ctrl.name} pasa a {ctrl.life}")
    card.on_cast_resolve = _res


@line("lieutenant — at the beginning of combat on your turn, if you control your commander, target nonlegendary "
      "creature you control gains myriad until end of turn.")
def _ironwill(card, data, text, m):
    def _bc(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl) or not any(ctrl.is_commander(getattr(pm.card, "_real", None) or pm.card)
                                                 for pm in ctrl.battlefield):
            return
        cands = sorted([c for c in ctrl.creatures() if not c.card.is_legendary() and g.can_target(ctrl, c)],
                       key=lambda c: (c.summoning_sick and not c.has("haste"), -c.power))
        _cdb()._choose_tgt(g, ctrl, cands, f"{perm.name}: criatura que gana miríada",
                           lambda c: (c.temp_keywords.add("myriad"), g.log(f"{c.name} gana miríada")))
    _add_trig(card, "begin_combat", _bc)


@line("{2}, {t}: scry 1, then you may reveal the top card of your library. if a basic land card is revealed this way, "
      "put it onto the battlefield tapped. activate only if an opponent controls at least two more lands than you.")
def _isolated_watchtower(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        _scry(g, ctrl, 1)

        def _rev():
            if ctrl.library and ctrl.library[-1].is_land() and "basic" in ctrl.library[-1].supertypes:
                c = ctrl.library.pop()
                pm = g.move_to_battlefield(c, ctrl)
                if pm is not None:
                    pm.tapped = True
                g.log(f"{perm.name}: {c.name} entra girada")
        if _human(g, ctrl):
            g.choice_queue.append(lambda: _may(g, ctrl, f"{perm.name}: ¿revelar la carta de arriba?", _rev))
        else:
            _rev()
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if "scry 1" not in str(ab.get("label", "")).lower())
    _add_ability(card, {"cost": parse_cost("2"), "tap": True, "label": "Adiviná 1 y revelá: tierra básica al campo",
                        "effect": _eff_, "target_spec": None, "target_count": 1,
                        "only_if": lambda g, c: any(len(o.lands()) >= len(c.lands()) + 2 for o in g.opponents(c))})


@line("if you would get one or more {e}, you get that many plus one {e} instead.")
def _generatorium_plus(card, data, text, m):
    card.energy_plus = True


@line("{t}: draw a card. activate only if you've paid or lost four or more {e} this turn.")
def _generatorium_draw(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        ctrl.draw(1, g)

    def _ok(g, c):
        el = c.__dict__.get("_energy_lost")
        return bool(el and el[0] == g.turn and el[1] >= 4)
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if str(ab.get("label", "")).lower() != "draw a card.")
    _add_ability(card, {"cost": Cost(0, ()), "tap": True, "label": "Robá una carta (pagaste/perdiste 4+ {E})",
                        "effect": _eff_, "target_spec": None, "target_count": 1, "only_if": _ok})


@line("{t}, tap an untapped creature you control: add one mana of any color.")
def _jaspera(card, data, text, m):
    card.produces = lambda perm, pl: {"W": 1, "U": 1, "B": 1, "R": 1, "G": 1}
    card.mana_tap_other = True


@line("~ deals x damage to each of up to three targets.")
def _jaya_inferno(card, data, text, m):
    def _res(g, ctrl, targets):
        x = max(0, getattr(g, "spell_x", 0) or 0)
        if x <= 0:
            return
        cands = sorted([o for o in g.opponents(ctrl) if not o.lost and not o.has_hexproof()], key=lambda o: o.life) + \
            sorted([pm for o in g.opponents(ctrl) for pm in o.battlefield
                    if (pm.is_creature() or pm.is_planeswalker()) and g.can_target(ctrl, pm)],
                   key=lambda pm: -(_cmc(pm) + (pm.power if pm.is_creature() else 0)))
        if _human(g, ctrl):
            items = [((o.name if isinstance(o, Player) else _cdb()._tgt_label(g, o)), o) for o in cands]
            _cdb()._multi_pick(g, ctrl, f"{card.name}: hasta tres objetivos reciben {x}", items,
                               lambda ch: [g.deal_damage(None, t, x) for t in ch[:3]])
            return
        kill = [c for c in cands if isinstance(c, Permanent) and (c.is_planeswalker() or c.toughness - c.damage <= x)]
        pls = [c for c in cands if isinstance(c, Player)]
        for t in (kill + pls)[:3]:
            g.deal_damage(None, t, x)
    card.on_cast_resolve = _res


@line("companion — no card in your starting deck has more than one of the same mana symbol in its mana cost.")
def _jegantha(card, data, text, m):
    def _ok(deck):
        for c in deck:
            pips = [str(p) for p in (getattr(getattr(c, "cost", None), "pips", None) or ())]
            if any(pips.count(p) > 1 for p in set(pips)):
                return False
        return True
    card.companion_cond = _ok


@line("when enchanted creature dies, return it to the battlefield under your control, then return this card to the "
      "battlefield transformed under your control.")
def _journey_eternity(card, data, text, m):
    def _dies(g, aura, subject=None, **kw):
        ctrl = aura.controller
        h = subject or getattr(g, "_trigger_subject", None)
        if h is not None:
            _return_dead_to_bf(g, h, ctrl)
        c = getattr(aura.card, "_real", None) or aura.card
        for pl in g.players:
            if c in pl.graveyard:
                pl.graveyard.remove(c)
                pm = g.move_to_battlefield(c, ctrl)
                if pm is not None and getattr(pm.card, "back_face", None) is not None:
                    pm.enchanting = None
                    g.transform(pm)
                break
    _add_trig(card, "enchanted_dies", _dies)


@line("for each {b} in a cost, you may pay 2 life rather than pay that mana.")
def _krrik(card, data, text, m):
    card.phyrexian_color = "B"


@line("whenever an opponent draws a card, if you control a red permanent, you may have this creature deal 1 damage to "
      "that player.")
def _kederekt(card, data, text, m):
    def _d(g, perm, drawer=None, **kw):
        ctrl = perm.controller
        if drawer is None or drawer is ctrl or drawer not in g.opponents(ctrl):
            return
        if not any("R" in _obj_colors(pm.card) for pm in ctrl.battlefield):
            return
        _may(g, ctrl, f"{perm.name}: ¿1 de daño a {drawer.name}?", lambda: g.deal_damage(perm, drawer, 1))
    _add_trig(card, "opp_draw", _d)


@line("as long as ~'s power is even, you may cast noncreature spells as though they had flash.")
def _kianne_even(card, data, text, m):
    prev = getattr(card, "grant_flash", None)

    def _gf(g, src, pl, c, _p=prev):
        if callable(_p) and _p(g, src, pl, c):
            return True
        return src.power % 2 == 0 and not c.is_creature()
    card.grant_flash = _gf


@line("as long as ~'s power is odd, you may cast creature spells as though they had flash.")
def _kianne_odd(card, data, text, m):
    prev = getattr(card, "grant_flash", None)

    def _gf(g, src, pl, c, _p=prev):
        if callable(_p) and _p(g, src, pl, c):
            return True
        return src.power % 2 == 1 and c.is_creature()
    card.grant_flash = _gf


@line("whenever you tap a nonland permanent for mana, add one mana of any type that permanent produced.")
def _kinnan(card, data, text, m):
    card.tap_bonus = "nonland"


@line("whenever ~ attacks, add x mana in any combination of colors, where x is the total power of attacking creatures. "
      "spend this mana only to cast spells. until end of turn, you don't lose this mana as steps and phases end.")
def _klauth(card, data, text, m):
    def _att(g, perm, **kw):
        ctrl = perm.controller
        x = sum(max(0, a.power) for a in (getattr(g, "_cur_declared", None) or getattr(g, "_last_declared", None) or ())
                if a.controller is ctrl and a.attacking is not None)
        if x > 0:   # solo para lanzar hechizos; no se pierde hasta el fin del turno
            from engine import Card as _Card
            _cdb()._add_mana_any(g, ctrl, x, one_color=False, only=lambda o: isinstance(o, _Card), keep_eot=True,
                                 src_name=perm.name)
    _add_trig(card, "attacks", _att)


@line("when this creature enters, reveal the top x cards of your library. you may put any number of aura cards with "
      "mana value x or less from among them onto the battlefield. then put all cards revealed this way that weren't put "
      "onto the battlefield on the bottom of your library in a random order.")
def _knickknack(card, data, text, m):
    def _etb(g, ctrl, perm):
        x = max(0, getattr(g, "spell_x", 0) or 0)
        if x <= 0:
            return
        top = ctrl.library[-x:]
        del ctrl.library[-x:]
        g.log(f"{perm.name}: revela {', '.join(c.name for c in top)}")
        auras = [c for c in top if "aura" in {s.lower() for s in c.subtypes} and _cmc(c) <= x]

        def _done(ch):
            for c in ch:
                if c in top:
                    top.remove(c)
                    g.move_to_battlefield(c, ctrl)
            _cdb()._bottom_random(g, ctrl, top)
        if auras:
            _cdb()._multi_pick(g, ctrl, f"{perm.name}: Auras para poner en el campo", [(c.name, c) for c in auras], _done)
        else:
            _done([])
    _chain(card, "on_etb", _etb)


@line("frenzied rampage — at the beginning of combat on your turn, choose an opponent at random. this creature attacks "
      "that player this combat if able.")
def _knight_rampager(card, data, text, m):
    def _bc(g, perm, player=None, **kw):
        ctrl = perm.controller
        if player not in (None, ctrl):
            return
        opps = [o for o in g.opponents(ctrl) if not o.lost]
        if not opps:
            return
        o = g.rng.choice(opps)
        perm._forced_def = (g.turn, o)
        perm.must_attack = True
        g.log(f"{perm.name} debe atacar a {o.name} este combate")
    _add_trig(card, "begin_combat", _bc)


@line("each other multicolored creature you control gets +1/+1 for each of its colors.")
def _knight_new_alara(card, data, text, m):
    def _sm(src, tgt):
        if tgt is src or tgt.controller is not src.controller:
            return (0, 0)
        n = len(_obj_colors(tgt.card) & set("WUBRG"))
        return (n, n) if n >= 2 else (0, 0)
    _add_static(card, _sm)


@line("when this creature enters, you may discard your hand and draw cards equal to the damage dealt to target "
      "opponent this turn.")
def _knollspine(card, data, text, m):
    def _etb(g, ctrl, perm):
        def _taken(o):
            dt = o.__dict__.get("_dmg_taken")
            return dt[1] if dt and dt[0] == g.turn else 0

        def _go(o):
            n = _taken(o)

            def _do():
                for c in list(ctrl.hand):
                    ctrl.hand.remove(c)
                    g.discard_card(ctrl, c)
                ctrl.draw(n, g)
                g.log(f"{perm.name}: {ctrl.name} descarta su mano y roba {n}")
            _may(g, ctrl, f"{perm.name}: ¿descartar tu mano y robar {n}?", _do,
                 auto=(_do if n > len(ctrl.hand) else (lambda: None)))
        _cdb()._pick_player(g, ctrl, _go, include_self=False, bot=lambda cands: max(cands, key=_taken))
    _chain(card, "on_etb", _etb)


@line("creatures you control get +x/+x, where x is the number of cards you've drawn this turn.")
def _knowledge_power(card, data, text, m):
    def _sm(src, tgt):
        if tgt.controller is not src.controller:
            return (0, 0)
        dn = src.controller.__dict__.get("_drawn_n")
        g = src.game
        x = dn[1] if dn and g is not None and dn[0] == g.turn else 0
        return (x, x)
    _add_static(card, _sm)


@line("whenever another permanent you control enters, if it wasn't put onto the battlefield with this ability, you may "
      "put a permanent card with equal or lesser mana value from your hand onto the battlefield.")
def _kodama_east(card, data, text, m):
    def _etb(g, perm, subject=None, **kw):
        ctrl = perm.controller
        if subject is None or subject is perm or subject.controller is not ctrl or getattr(subject, "_kodama_put", False):
            return
        n = _cmc(subject)
        pool = sorted([c for c in ctrl.hand if _is_perm_card(c) and _cmc(c) <= n], key=lambda c: -_cmc(c))

        def _put(c):
            if c in ctrl.hand:
                ctrl.hand.remove(c)
                pm = g.move_to_battlefield(c, ctrl)
                if pm is not None:
                    pm._kodama_put = True
        _cdb()._b31_pick_card(g, ctrl, pool, f"{perm.name}: ¿qué permanente (VM ≤ {n}) ponés en el campo?", _put)
    _add_trig(card, "etb", _etb)


@line("vehicles you control have crew 2.")
def _kotori(card, data, text, m):
    v = _cdb().build_card_from_data({"name": "Crew Proxy", "type_line": "Artifact — Vehicle", "oracle_text": "Crew 2",
                                     "mana_cost": "", "power": "1", "toughness": "1"})
    abs_ = tuple(dict(a, label="Tripular 2 (Kotori)") for a in (v.activated_abilities or ())
                 if str(a.get("label", "")).startswith("Tripular"))
    grants = list(getattr(card, "static_grants", None) or [])
    grants.append((lambda src, pm: pm.controller is src.controller and pm.has_subtype("vehicle"), abs_, ()))
    card.static_grants = grants


@line("when you cast this spell, if you have fewer than seven cards in hand, draw cards equal to the difference.")
def _kozilek(card, data, text, m):
    prev = getattr(card, "cast_trigger", None)

    def _ct(g, p, _prev=prev):
        if _prev is not None:
            _prev(g, p)
        n = 7 - len(p.hand)
        if n > 0:
            p.draw(n, g)
            g.log(f"{card.name}: {p.name} roba {n}")
    card.cast_trigger = _ct


@line("{t}, tap ten untapped elves you control: each opponent loses 10 life and you gain 10 life.")
def _lathril(card, data, text, m):
    def _eff_(g, ctrl, perm, targets):
        for o in g.opponents(ctrl):
            o.life -= 10
        g.gain_life(ctrl, 10)
        g.log(f"{perm.name}: cada rival pierde 10 y {ctrl.name} gana 10")
    card.activated_abilities = tuple(ab for ab in (card.activated_abilities or ())
                                     if "loses 10 life" not in str(ab.get("label", "")).lower())
    _add_ability(card, {"cost": Cost(0, ()), "tap": True, "tap_others": {"type": "elf", "n": 10},
                        "label": "Girá diez Elfos: cada rival pierde 10, ganás 10", "effect": _eff_,
                        "target_spec": None, "target_count": 1})


@line('sliver creatures you control have "when this creature enters, it deals 1 damage to target player or '
      'planeswalker and you gain 1 life."')
def _lavabelly(card, data, text, m):
    def _etb(g, perm, subject=None, **kw):
        ctrl = perm.controller
        if subject is None or subject.controller is not ctrl or not subject.is_creature() \
                or not subject.has_subtype("sliver"):
            return
        cands = [o for o in g.opponents(ctrl) if not o.lost and not o.has_hexproof()] + \
            [pm for o in g.opponents(ctrl) for pm in o.battlefield if pm.is_planeswalker() and g.can_target(ctrl, pm)]
        if not cands:
            return

        def _hit(t):
            g.deal_damage(subject, t, 1)
            g.gain_life(ctrl, 1)
        if _human(g, ctrl):
            _cdb()._route_choice(g, ctrl, lambda: _cdb()._human_target_choice(
                g, ctrl, "etb_target", f"{subject.name}: 1 de daño a un jugador o planeswalker",
                [((t.name if isinstance(t, Player) else _cdb()._tgt_label(g, t)), t) for t in cands], _hit),
                lambda: None)
        else:
            _hit(min([c for c in cands if isinstance(c, Player)] or cands, key=lambda o: getattr(o, "life", 99)))
    _add_trig(card, "etb", _etb)


@line("you and permanents you control gain hexproof until end of turn.")
def _lazotep(card, data, text, m):
    def _res(g, ctrl, targets):
        ctrl._hexproof_turn = g.turn
        for pm in ctrl.battlefield:
            pm.temp_keywords.add("hexproof")
        g.log(f"{card.name}: {ctrl.name} y sus permanentes ganan antimaleficio")
    _chain_resolve(card, _res)


@line("decimate — when ~ enters, each opponent sacrifices a tenth of the creatures they control of their choice, "
      "rounded up.")
def _legate(card, data, text, m):
    def _etb(g, ctrl, perm):
        for o in g.opponents(ctrl):
            n = (len(o.creatures()) + 9) // 10
            for v in g._sacrifice_candidates(o, "creature", n):
                g.to_graveyard(v, f"sacrificio ({perm.name})")
            if n:
                g.log(f"{perm.name}: {o.name} sacrifica {n} criatura(s)")
    _chain(card, "on_etb", _etb)


@line("players can't search libraries. any player may pay {2} for that player to ignore this effect until end of turn.")
def _leonin_arbiter(card, data, text, m):
    card.search_tax = Cost(2, ())


@line("you may activate equip abilities any time you could cast an instant.")
def _leonin_shikari(card, data, text, m):
    card.instant_equip = True


@line("when this creature dies, you may pay any amount of {r}. when you do, it deals that much damage to any target.")
def _leyline_tyrant_death(card, data, text, m):
    def _death(g, ctrl, perm):
        n = 0
        while n < 20 and ctrl.can_pay(Cost(0, ("R",) * (n + 1))):
            n += 1
        if n <= 0:
            return

        def _go(k):
            if k and ctrl.pay(Cost(0, ("R",) * k)):
                g.log(f"{perm.name}: paga {k} {{R}}")
                _any_target_dmg(g, ctrl, perm, k)
        _ask(g, ctrl, f"{perm.name}: ¿cuánto {{R}} pagás?", [(str(k), k) for k in range(n, -1, -1)], _go, bot=0)
    _chain(card, "on_death", _death)


@line("you get {e}, then you may pay one or more {e}. if you do, each creature you control with power equal to the "
      "amount of {e} paid this way gains indestructible until end of turn.")
def _localized_destruction(card, data, text, m):
    prev = card.on_cast_resolve

    def _res(g, ctrl, targets):
        ctrl.energy = getattr(ctrl, "energy", 0) + 1
        e = getattr(ctrl, "energy", 0)
        opts = [k for k in range(1, e + 1)]

        def _pay(k):
            if k and getattr(ctrl, "energy", 0) >= k:
                ctrl.energy -= k
                for c in ctrl.creatures():
                    if c.power == k:
                        c.temp_keywords.add("indestructible")
                g.log(f"{card.name}: paga {k} energía; sus criaturas de fuerza {k} son indestructibles")

        def _bot(_o):
            best = max(opts, key=lambda k: sum(_cmc(c) + c.power for c in ctrl.creatures() if c.power == k), default=0)
            return best if best and any(c.power == best for c in ctrl.creatures()) else None
        if opts:
            _ask(g, ctrl, f"{card.name}: ¿cuánta energía pagás?", [("Nada", 0)] + [(str(k), k) for k in opts], _pay,
                 bot=_bot)
        if prev is not None:
            prev(g, ctrl, targets)
    card.on_cast_resolve = _res


@line("wraiths you control have protection from ring-bearers.")
def _nazgul(card, data, text, m):
    card.prot_grants = tuple(getattr(card, "prot_grants", ()) or ()) + (
        (lambda pm: pm.has_subtype("wraith"), ("ring-bearers",)),)


@line("other zombie creatures get +1/+1.")
def _lord_undead(card, data, text, m):
    _add_static(card, lambda src, tgt: (1, 1) if tgt is not src and tgt.has_subtype("zombie") else (0, 0))


@line("put target nonland historic permanent into its owner's library fourth from the top.")
def _lost_to_legend(card, data, text, m):
    def _res(g, ctrl, targets):
        tg = next((t for t in (targets or ()) if isinstance(t, Permanent) and _live(t)), None)
        if tg is not None:
            _leave_to_library(g, tg, "top", 4)
            return
        cands = sorted([pm for o in g.opponents(ctrl) for pm in o.battlefield if not pm.card.is_land() and _historic(pm)
                        and g.can_target(ctrl, pm)], key=lambda pm: -_cmc(pm))
        _cdb()._choose_tgt(g, ctrl, cands, f"{card.name}: elegí un permanente histórico",
                           lambda pm: _leave_to_library(g, pm, "top", 4))
    card.on_cast_resolve = _res


@line("when this land enters, sacrifice two lands.")
def _lotus_field(card, data, text, m):
    def _etb(g, ctrl, perm):
        pool = sorted(ctrl.lands(), key=lambda pm: (pm is perm, "basic" not in pm.card.supertypes, not pm.tapped))
        if _human(g, ctrl):
            def _step(k):
                live = [x for x in ctrl.lands() if _live(x)]
                if k <= 0 or not live:
                    return
                _cdb()._human_target_choice(g, ctrl, "etb_target", f"{perm.name}: sacrificá una tierra ({3 - k}/2)",
                                            [(_cdb()._tgt_label(g, x), x) for x in live],
                                            lambda x: (g.to_graveyard(x, "sacrificio"), _step(k - 1)))
            _cdb()._route_choice(g, ctrl, lambda: _step(2), lambda: None)
            return
        for x in pool[:2]:
            g.to_graveyard(x, f"sacrificio ({perm.name})")
    _chain(card, "on_etb", _etb)


@line("whenever enchanted player casts a noncreature spell, roll a d6. this aura deals damage to that player equal to "
      "the result. then attach this aura to another one of your opponents chosen at random.")
def _maddening_hex(card, data, text, m):
    def _oc(g, perm, caster=None, card=None, **kw):
        tgt = getattr(perm, "enchanting_player", None)
        if caster is None or caster is not tgt or card is None or card.is_creature():
            return
        r = _roll(g, perm.controller, 6)
        g.deal_damage(perm, tgt, r)
        others = [o for o in g.opponents(perm.controller) if o is not tgt and not o.lost]
        if others:
            perm.enchanting_player = g.rng.choice(others)
            g.log(f"{perm.name} pasa a encantar a {perm.enchanting_player.name}")
    _add_trig(card, "opp_cast", _oc)


@line("whenever this creature deals combat damage to a player, you may cast a spell from your hand without paying its "
      "mana cost.")
def _maelstrom_archangel(card, data, text, m):
    def _cd(g, perm, **kw):
        ctrl = perm.controller
        pool = sorted([c for c in ctrl.hand if not c.is_land() and c.cost is not None], key=lambda c: -_cmc(c))
        _cdb()._b31_pick_card(g, ctrl, pool, f"{perm.name}: ¿qué hechizo lanzás gratis?", lambda c: _free_cast(g, ctrl, c))
    _add_trig(card, "combat_damage_to_player", _cd)


@line("the first spell you cast each turn has cascade.")
def _maelstrom_nexus(card, data, text, m):
    def _cast(g, perm, card=None, player=None, **kw):
        if card is None or player is not perm.controller or getattr(card, "_cast_n", 0) != 1:
            return
        g.log(f"{perm.name}: {card.name} tiene cascada")
        _cdb()._cascade_effect(_cmc(card))(g, player)
    _add_trig(card, "cast", _cast)


@line("whenever equipped creature attacks, it deals damage equal to its power to the player or planeswalker it's "
      "attacking.")
def _mage_slayer(card, data, text, m):
    def _att(g, eq, defender=None, subject=None, **kw):
        host = subject or getattr(eq, "enchanting", None)
        if host is None or defender is None:
            return
        g.deal_damage(host, defender, max(0, host.power))
    _add_trig(card, "attacks", _att)


@line("at the beginning of each player's first main phase, that player adds {g}{g}.")
def _magus_vineyard(card, data, text, m):
    def _m1(g, perm, active=None, **kw):
        if active is not None and not active.lost:
            active.add_mana("GG", g)
            g.log(f"{perm.name}: {active.name} agrega {{G}}{{G}}")
    _add_trig(card, "each_main1", _m1)


_MYRIARCH_KWS = ("flying", "first_strike", "double_strike", "deathtouch", "haste", "hexproof", "indestructible",
                 "lifelink", "menace", "reach", "trample", "vigilance")


@line("at the beginning of each combat, this creature gains flying until end of turn if you control a creature with "
      "flying. the same is true for first strike, double strike, deathtouch, haste, hexproof, indestructible, lifelink, "
      "menace, reach, trample, and vigilance.")
def _myriarch(card, data, text, m):
    def _bc(g, perm, **kw):
        crs = [c for c in perm.controller.creatures()]
        got = [k for k in _MYRIARCH_KWS if any(c.has(k) for c in crs)]
        perm.temp_keywords |= set(got)
        if got:
            g.log(f"{perm.name} gana {', '.join(got)}")
    _add_trig(card, "each_combat", _bc)
