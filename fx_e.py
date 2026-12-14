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
            perm.exerted = True
            card._fx_haste_turn = g.turn
            g.log(f"{perm.name} se agota: {card.name} ganará prisa")
        _may(g, ctrl, f"{perm.name}: ¿agotarla para que {card.name} gane prisa?", _do)

    def _etb(g, perm, subject=None, **kw):
        if subject is not None and getattr(subject.card, "_fx_haste_turn", None) == g.turn \
                and subject.controller is perm.controller:
            subject.card._fx_haste_turn = None
            subject.temp_keywords.add("haste")
    _add_trig(card, "cast", _cast)
    _add_trig(card, "etb", _etb)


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


def _equip_ability(cost_txt, label="Equipar"):
    eq = _cdb().build_card_from_data({"name": "Equip Proxy", "type_line": "Artifact — Equipment",
                                      "oracle_text": f"Equip {cost_txt}", "mana_cost": ""})
    ab = next((a for a in (eq.activated_abilities or ()) if str(a.get("label", "")).startswith("Equipar")), None)
    return dict(ab, label=label) if ab else None


def _equipify(card, pred, bonus, equip_costs):
    """'<X> you control are Equipment in addition to their other types and have
    "Equipped creature gets +N/+0" and equip {C}'."""
    abs_ = tuple(x for x in (_equip_ability(c, lab) for c, lab in equip_costs) if x)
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
            # quien lo lanzó decide los bloqueos de este turno: si ataca, elige que no bloquee
            # ninguna criatura; si defiende, sus bloqueos ya los decide él
            if _ctrl_turn(g, ctrl):
                g.no_block_turn = True
            g.log(f"{ctrl.name} decide qué criaturas bloquean este turno")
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
            pl.mana_pool += 2
            g.log(f"{pl.name} agrega dos manás de un color ({perm.name})")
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
            active.mana_pool += n
            g.log(f"{perm.name}: {active.name} agrega {n} maná incoloro")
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
            perm.controller.mana_pool += 2
            g.log(f"{perm.name}: {player.name} agrega {{B}}{{B}}")
    _add_trig(card, "discarded", _disc)


@line("whenever this creature becomes the target of a spell, this creature deals 2 damage to that spell's controller.")
def _bonecrusher(card, data, text, m):
    def _bt(g, perm, caster=None, **kw):
        if caster is not None and not caster.lost:
            g.deal_damage(perm, caster, 2)
    _add_trig(card, "becomes_target_spell", _bt)
