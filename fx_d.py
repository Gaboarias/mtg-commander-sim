"""Efectos por línea (grupo d): política multijugador y reglas de combate/coste.

Monarca, votaciones (will of the council / council's dilemma / secret council),
monedas, connive, iniciativa y mazmorras, goad, cambios de control, prevención de
daño, restricciones de ataque/bloqueo y costes (adicionales, alternativos,
reducciones). Ver cardfx.py. Los ganchos de motor que usan estas líneas son
genéricos (engine.py no conoce nombres de cartas):

  card.static_goad(game, fuente, perm)              -> goad estático
  card.no_block_pred(game, fuente, bloqueador)      -> "X can't block" global
  card.attack_forbid(game, fuente, atacante, jugador, defensor) -> ataque prohibido
  card.attack_tax_fn(game, fuente, atacante, jugador)            -> {N} para atacar
  card.dmg_replace(game, fuente, src, objetivo, n, combate)      -> prevención/reemplazo
  card.dmg_no_lifeloss(game, fuente, jugador)       -> el daño no hace perder vida
  card.cost_mod_target(game, fuente, quien, hechizo, objetivos)  -> ±{N} según objetivos
  card.ability_cost_mod(game, fuente, quien, perm, hab, objetivos) -> ±{N} a habilidades
  card.cast_forbid(game, fuente, jugador, hechizo)  -> no puede lanzar
  perm.goad_while / perm.attack_forbid_self / perm.block_forbid_self -> sobre ESE permanente
  game.dmg_shields / game.noblock_rules             -> escudos y reglas "este turno"
  eventos: cdmg_player, connives, counters_put, flip_won/flip_lost, votes_done, land_played
"""
import copy

from cardfx import line, pattern  # noqa: F401
from engine import Cost, Permanent, Player, StackObject, parse_cost


def _cd():
    import cardsdb
    return cardsdb


def _cards():
    import cards
    return cards


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _hu(game, p):
    return p is not None and p is getattr(game, "interactive_human", None)


def _chain(card, ev, fn):
    """Suma un disparo `ev` sin pisar el que ya tenga la carta."""
    card.triggers = dict(card.triggers or {})
    old = card.triggers.get(ev)
    if old is None:
        card.triggers[ev] = fn
        return

    def both(game, perm, _a=old, _b=fn, **kw):
        _a(game, perm, **kw)
        _b(game, perm, **kw)
    card.triggers[ev] = both


def _chain_etb(card, fn):
    old = card.on_etb
    if old is None:
        card.on_etb = fn
        return

    def both(game, ctrl, perm, _a=old, _b=fn):
        _a(game, ctrl, perm)
        _b(game, ctrl, perm)
    card.on_etb = both


def _chain_attr(card, attr, fn, combine):
    """Combina un gancho de carta ya existente (otro fx de la misma carta)."""
    old = getattr(card, attr, None)
    setattr(card, attr, fn if old is None else combine(old, fn))


def _or2(a, b):
    return lambda *x: a(*x) or b(*x)


def _sum2(a, b):
    return lambda *x: (a(*x) or 0) + (b(*x) or 0)


def _on_bf(pm):
    return pm is not None and getattr(pm, "controller", None) is not None and pm in pm.controller.battlefield


def _push(game, ctrl, fn, src=None, label="fx"):
    """Encola una disparada reflexiva / retrasada en la pila."""
    game.stack.append(StackObject(ctrl, fn, source=src, label=f"trigger:{label}", kind="trigger"))


def _opp_of(game, pl, x):
    return x is not None and x is not pl and x in game.opponents(pl)


def _pval(pm):
    return ((pm.power + pm.toughness) if pm.is_creature() else 0,
            pm.card.cost.cmc if getattr(pm.card, "cost", None) else 0)


def _choose(game, ctrl, pool, prompt, fn, key=_pval, allow_none=False):
    """Elegir un permanente de `pool`: humano por modal, bot el mejor según key."""
    pool = [x for x in pool if x is not None]
    if not pool:
        return
    if _hu(game, ctrl):
        C = _cd()
        C._route_choice(game, ctrl, lambda: C._human_target_choice(
            game, ctrl, "etb_target", prompt, [(C._tgt_label(game, x), x) for x in pool if _on_bf(x)],
            fn, allow_none=allow_none), lambda: fn(max(pool, key=key)))
        return
    fn(max(pool, key=key))


def _choose_opt(game, ctrl, opts, prompt, fn, bot_idx=0):
    """Elegir entre opciones [(etiqueta, valor)]: humano modal, bot `bot_idx`."""
    if not opts:
        return
    if _hu(game, ctrl):
        C = _cd()
        C._route_choice(game, ctrl, lambda: C._human_target_choice(game, ctrl, "choice", prompt, opts, fn),
                        lambda: fn(opts[bot_idx][1]))
        return
    fn(opts[bot_idx][1])


def _may(game, ctrl, prompt, do, auto=None):
    _cd()._human_may(game, ctrl, prompt, do, auto=auto)


def _any_target(game, ctrl, src, n, prompt, fn=None):
    """'deals N damage to any target': humano elige; bot mata lo mejor o pega al rival."""
    def _hit(o):
        game.deal_damage(src, o, n)
        game.sba()
    fn = fn or _hit
    C = _cd()
    if C._human_any_target(game, ctrl, prompt, fn, include_self=True):
        return
    kill = [pm for o in game.opponents(ctrl) for pm in o.battlefield
            if game.can_target(ctrl, pm) and ((pm.is_creature() and pm.toughness - pm.damage <= n
                                                and not pm.has("indestructible"))
                                               or (pm.is_planeswalker() and pm.counters.get("loyalty", 0) <= n))]
    if kill:
        fn(max(kill, key=_pval))
        return
    opps = [o for o in game.opponents(ctrl) if not o.lost and not o.has_hexproof()]
    if opps:
        fn(min(opps, key=lambda o: o.life))


def _goad(game, pm, by):
    """Goad: la criatura ataca cada combate si puede, y a otro jugador que `by` si puede."""
    if pm is None:
        return
    pm.goaded = True
    gb = pm.__dict__.setdefault("_goaded_by", [])
    if by is not None and by not in gb:
        gb.append(by)
    game.log(f"{getattr(by, 'name', '?')} provoca (goad) a {pm.name}")


def _perma_goad(game, pm, by):
    """'goaded for the rest of the game'."""
    _goad(game, pm, by)
    pm.perma_goad = True


def _goad_target(game, ctrl, pool, prompt="Elegí una criatura para provocar (goad)"):
    pool = [x for x in pool if x.is_creature() and game.can_target(ctrl, x)]
    _choose(game, ctrl, pool, prompt, lambda x: _goad(game, x, ctrl) if _on_bf(x) else None,
            key=lambda x: (x.power, x.toughness))


def _give_control(game, pm, new, temp=False):
    """`new` gana el control de `pm`. temp: hasta el fin del turno (vuelve en la limpieza)."""
    if pm is None or not _on_bf(pm) or pm.controller is new or new is None or new.lost:
        return False
    old = pm.controller
    if pm.__dict__.get("_owner_pl") is None:
        pm._owner_pl = old
    old.battlefield.remove(pm)
    pm.controller = new
    new.battlefield.append(pm)
    pm.attacking = None
    pm.summoning_sick = True             # cambió de controlador: mareo de invocación
    game.log(f"{new.name} gana el control de {pm.name}")
    if temp:
        pm.return_to = old
        game.control_returns.append(pm)
    return True


def _reclaim(game, pm, back):
    """Devuelve el control (fin de un efecto de control con duración)."""
    if pm is None or not _on_bf(pm) or back is None or back.lost or pm.controller is back:
        return
    pm.controller.battlefield.remove(pm)
    pm.controller = back
    back.battlefield.append(pm)
    pm.summoning_sick = True
    pm.attacking = None
    game.log(f"{pm.name} vuelve al control de {back.name}")


def _until_next_turn(game, who, undo):
    """Deshace `undo(game)` al empezar el próximo turno de `who`."""
    state = {"done": False}

    def fn(g, **kw):
        if kw.get("player") is who and not state["done"]:
            state["done"] = True
            undo(g)
    game.add_temp_trigger("upkeep", fn, who, until="next_turn", label="hasta tu próximo turno")


def _until_end_of_next_turn(game, who, undo):
    """Deshace `undo(game)` en la limpieza del PRÓXIMO turno de `who`."""
    start = game.turn

    def fn(g, **kw):
        if kw.get("player") is who and g.turn != start:
            g.delayed_end.append(lambda gg: undo(gg))
    game.add_temp_trigger("upkeep", fn, who, until="next_turn", label="hasta el fin de tu próximo turno")


def _monarch(game):
    return getattr(game, "monarch", None)


def _is_monarch(game, p):
    return p is not None and getattr(game, "monarch", None) is p


def _sub(pm, s):
    return pm.has_subtype(s)


def _is_aura(pm):
    return "aura" in {s.lower() for s in pm.card.subtypes}


def _token_text(game, ctrl, name, type_line, oracle, p=None, t=None, colors=()):
    """Ficha con habilidades: se arma con el parser desde el texto que da la carta."""
    C = _cd()
    d = {"name": name, "type_line": type_line, "oracle_text": oracle, "mana_cost": ""}
    if p is not None:
        d["power"], d["toughness"] = str(p), str(t)
    card = C.build_card_from_data(d)
    card.cost = None
    if colors:
        card.colors = set(colors)
    last = None
    for _ in range(game.token_multiplier(ctrl)):
        last = game.move_to_battlefield(copy.deepcopy(card), ctrl, is_token=True)
    if last is not None:
        game.emit("token_created", player=ctrl, n=1)
    return last


def _cdmg_group(perm, kw, pred, per_player=True):
    """Agrupa 'whenever one or more X you control deal combat damage to a player':
    una vez por paso de daño (y por jugador). True si este evento debe disparar."""
    src, dfn = kw.get("source"), kw.get("defender")
    if src is None or not isinstance(dfn, Player) or not pred(src):
        return False
    key = (kw.get("step"), id(dfn) if per_player else 0)
    seen = perm.__dict__.setdefault("_cdmg_seen", [])
    if key in seen:
        return False
    if len(seen) > 64:
        del seen[:32]
    seen.append(key)
    return True


# --------------------------------------------------------------------------- #
# GOAD
# --------------------------------------------------------------------------- #

@line("whenever one or more faeries you control deal combat damage to a player, "
      "goad target creature that player controls.")
def _alela_goad(card, data, text, m):
    def cb(game, perm, **kw):
        if not _cdmg_group(perm, kw, lambda s: s.controller is perm.controller and _sub(s, "Faerie")):
            return
        _goad_target(game, perm.controller, [x for x in kw["defender"].battlefield if x.is_creature()])
    _chain(card, "cdmg_player", cb)


@line("whenever one or more dragons you control attack an opponent, goad target creature that player controls.")
def _firkraag_goad(card, data, text, m):
    def cb(game, perm, **kw):
        a, d = kw.get("attacker"), kw.get("defender")
        if a is None or not isinstance(d, Player) or not _sub(a, "Dragon") or not _opp_of(game, perm.controller, d):
            return
        key = (getattr(game, "_combat_seq", 0), id(d))
        if perm.__dict__.get("_fk_last") == key:
            return
        perm._fk_last = key
        _goad_target(game, perm.controller, [x for x in d.battlefield if x.is_creature()])
    _chain(card, "creature_attacks", cb)


@line("creatures your opponents control with power less than ~'s power are goaded.")
def _baeloth_static(card, data, text, m):
    def sg(game, src, pm):
        return (pm.is_creature() and pm.controller in game.opponents(src.controller)
                and pm.power < src.power)
    _chain_attr(card, "static_goad", sg, _or2)


@line("whenever a goaded attacking or blocking creature dies, you create a treasure token.")
def _baeloth_treasure(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("subject")
        if s is None or s is perm or not s.goaded or not (s.attacking is not None or s.blocking):
            return
        _cards().make_resource_token(game, perm.controller, "treasure")
        game.log(f"{perm.name}: {perm.controller.name} crea un Treasure")
    _chain(card, "death", cb)


@line("goaded creatures your opponents control can't block.")
def _quasit(card, data, text, m):
    _chain_attr(card, "no_block_pred",
                lambda game, src, b: b.goaded and b.controller in game.opponents(src.controller), _or2)


@line("enchanted creature is goaded.")
def _sound_of_drums(card, data, text, m):
    _chain_attr(card, "static_goad", lambda game, src, pm: getattr(src, "enchanting", None) is pm, _or2)


@line("at the beginning of your end step, goad each creature your opponents control that's enchanted "
      "by an aura you control. put a +1/+1 counter on ~ for each creature goaded this way.")
def _kaima(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        hosts = []
        for a in me.battlefield:
            h = getattr(a, "enchanting", None)
            if _is_aura(a) and isinstance(h, Permanent) and h.is_creature() \
                    and h.controller in game.opponents(me) and h not in hosts and _on_bf(h):
                hosts.append(h)
        for h in hosts:
            _goad(game, h, me)
        if hosts and _on_bf(perm):
            game.add_counters(perm, "+1/+1", len(hosts))
    _chain(card, "end_step", cb)


@line("whenever an enchantment you control enters, tap up to one target creature and goad it.")
def _killian_mentor(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("subject")
        if s is None or s.controller is not perm.controller or "enchantment" not in s.card.types:
            return
        me = perm.controller
        pool = [x for o in game.opponents(me) for x in o.battlefield if x.is_creature() and game.can_target(me, x)]

        def do(x):
            if _on_bf(x):
                x.tapped = True
                _goad(game, x, me)
        _choose(game, me, pool, f"{perm.name}: girá y provocá una criatura (o ninguna)", do,
                key=lambda x: (x.power, x.toughness), allow_none=True)
    _chain(card, "etb", cb)


@line("at the beginning of combat on each player's turn, you may tap two untapped creatures you control. "
      "when you do, target creature that player controls gets +2/+2 and gains trample until end of turn. "
      "goad that creature.")
def _kitt_kanto(card, data, text, m):
    def cb(game, perm, **kw):
        act = kw.get("active")
        me = perm.controller
        if act is None or act.lost:
            return
        mine = [x for x in me.creatures() if not x.tapped]
        tgts = [x for x in act.battlefield if x.is_creature() and game.can_target(me, x)]
        if len(mine) < 2 or not tgts:
            return

        def go():
            pool = sorted([x for x in me.creatures() if not x.tapped],
                          key=lambda x: (not x.summoning_sick, not x.is_token, x.power))
            if len(pool) < 2:
                return
            for x in pool[:2]:
                x.tapped = True
            game.log(f"{me.name} gira {pool[0].name} y {pool[1].name} ({perm.name})")

            def eff(g, _act=act):
                ts = [x for x in _act.battlefield if x.is_creature() and g.can_target(me, x)]

                def do(x):
                    if _on_bf(x):
                        x.temp_pt[0] += 2
                        x.temp_pt[1] += 2
                        x.temp_keywords = set(x.temp_keywords) | {"trample"}
                        _goad(g, x, me)
                _choose(g, me, ts, f"{perm.name}: +2/+2, arrolladora y goad", do,
                        key=lambda x: (x.power, x.toughness))
            _push(game, me, eff, perm, perm.name)

        if _hu(game, me):
            _may(game, me, f"{perm.name}: ¿girar dos criaturas tuyas?", go)
            return
        # bot: en su turno, si tiene dos criaturas que no van a atacar (mareadas o sin fuerza);
        # en el turno de un rival, solo fichas y si hay otro rival al que mandar el ataque
        spare = [x for x in mine if x.summoning_sick or x.power <= 0 or (act is not me and x.is_token)]
        others = [o for o in game.opponents(me) if o is not act and not o.lost]
        if len(spare) >= 2 and (act is me or others):
            go()
    _chain(card, "each_combat", cb)


@line("whenever you put one or more counters on a creature you don't control, tap that creature and goad it. "
      "it gains trample until your next turn.")
def _kros_goad(card, data, text, m):
    def cb(game, perm, **kw):
        s, by = kw.get("subject"), kw.get("by")
        me = perm.controller
        if s is None or by is not me or s.controller is me or not s.is_creature() or not _on_bf(s):
            return
        key = (game.turn, getattr(game, "_res_seq", 0), id(s))
        if perm.__dict__.get("_kros_last") == key:
            return
        perm._kros_last = key
        s.tapped = True
        _goad(game, s, me)
        s.perma_keywords = set(s.perma_keywords) | {"trample"}
        _until_next_turn(game, me, lambda g, _s=s: setattr(_s, "perma_keywords", set(_s.perma_keywords) - {"trample"}))
    _chain(card, "counters_put", cb)


@line("at the beginning of your upkeep, put a shield counter on target creature an opponent controls.")
def _kros_shield(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        pool = [x for o in game.opponents(me) for x in o.battlefield if x.is_creature() and game.can_target(me, x)]
        # bot: la más grande (con Kros queda provocada y ataca a otro)
        _choose(game, me, pool, f"{perm.name}: contador escudo sobre una criatura rival",
                lambda x: game.add_counters(x, "shield", 1) if _on_bf(x) else None,
                key=lambda x: (x.power, x.toughness))
    _chain(card, "upkeep", cb)


@line("when this creature enters, if it's not a token, each opponent creates a token that's a copy of it. "
      "the tokens are goaded for the rest of the game.")
def _life_of_party(card, data, text, m):
    def etb(game, ctrl, perm):
        if perm.is_token:
            return
        for o in game.opponents(ctrl):
            if o.lost:
                continue
            tk = _cards().make_copy_token(game, o, perm.card)
            if tk is not None:
                _perma_goad(game, tk, ctrl)
    _chain_etb(card, etb)


@line("whenever one or more faeries you control deal combat damage to a player, that player creates a 4/2 red "
      "pirate creature token with \"this token can't block.\" the token is goaded for the rest of the game.")
def _nettling(card, data, text, m):
    def cb(game, perm, **kw):
        if not _cdmg_group(perm, kw, lambda s: s.controller is perm.controller and _sub(s, "Faerie")):
            return
        dfn = kw["defender"]
        tk = _cards().make_token(game, dfn, "Pirate", 4, 2, subtypes=("Pirate",), colors=("R",))
        if tk is not None:
            tk.cant_block = True
            _perma_goad(game, tk, perm.controller)
    _chain(card, "cdmg_player", cb)


@line("whenever one or more goaded creatures deal combat damage to one of your opponents, create a treasure token.")
def _puppet_master(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        if not _opp_of(game, me, kw.get("defender")) or not _cdmg_group(perm, kw, lambda s: s.goaded):
            return
        _cards().make_resource_token(game, me, "treasure")
    _chain(card, "cdmg_player", cb)


_CARD_TYPES = ("artifact", "battle", "creature", "enchantment", "instant", "kindred", "land", "planeswalker",
               "sorcery", "tribal")


def _ntypes(c):
    return len({t for t in getattr(c, "types", ()) if t in _CARD_TYPES})


def _birds_goaded(game, ctrl):
    for pl in [p for p in game.players if not p.lost]:
        tk = _cards().make_token(game, pl, "Bird", 2, 2, kw=("flying",), subtypes=("Bird",), colors=("B",))
        if tk is not None:
            tk.tapped = True
            _perma_goad(game, tk, ctrl)


@line("when ~ enters and whenever you play a card with two or more card types, each player creates a tapped 2/2 "
      "black bird creature token with flying. the tokens are goaded for the rest of the game.")
def _rendmaw(card, data, text, m):
    _chain_etb(card, lambda game, ctrl, perm: _birds_goaded(game, ctrl))

    def on_play(game, perm, **kw):
        c = kw.get("card")
        if kw.get("player") is perm.controller and c is not None and _ntypes(c) >= 2:
            _birds_goaded(game, perm.controller)
    _chain(card, "cast", on_play)
    _chain(card, "land_played", on_play)


@line("sliver creatures you control have \"when this creature enters, goad target creature an opponent controls.\"")
def _taunting_sliver(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("subject")
        if s is None or s.controller is not perm.controller or not s.is_creature() or not _sub(s, "Sliver"):
            return
        me = s.controller
        _goad_target(game, me, [x for o in game.opponents(me) for x in o.battlefield if x.is_creature()])
    _chain(card, "etb", cb)


@line("deal with the black guardian — when ~ enters, you may have an opponent gain control of it. "
      "if you do, it's goaded for as long as they control it.")
def _vislor(card, data, text, m):
    def etb(game, ctrl, perm):
        opps = [o for o in game.opponents(ctrl) if not o.lost]
        if not opps:
            return

        def give(o):
            if _give_control(game, perm, o):
                perm.goad_while = (lambda pm, _o=o, _me=ctrl: [_me] if pm.controller is _o else [])
                game.log(f"{perm.name} queda provocado mientras lo controle {o.name}")

        def do():
            _choose_opt(game, ctrl, [(o.name, o) for o in opps], f"{perm.name}: ¿qué rival gana el control?",
                        give, bot_idx=opps.index(max(opps, key=lambda o: o.life)))
        # bot: lo regala (su fin de turno hace perder vida a quien lo controle)
        _may(game, ctrl, f"{perm.name}: ¿un rival gana el control (provocado)?", do)
    _chain_etb(card, etb)


@line("~ enters under the control of an opponent of your choice.")
def _xantcha_enter(card, data, text, m):
    def etb(game, ctrl, perm):
        opps = [o for o in game.opponents(ctrl) if not o.lost]
        if not opps:
            return
        # bot: al rival con más vida (su habilidad le hace perder vida a quien la controle)
        _choose_opt(game, ctrl, [(o.name, o) for o in opps], f"{perm.name}: ¿bajo el control de qué rival entra?",
                    lambda o: _give_control(game, perm, o),
                    bot_idx=opps.index(max(opps, key=lambda o: o.life)))
    _chain_etb(card, etb)


@line("~ attacks each combat if able and can't attack its owner or planeswalkers its owner controls.")
def _xantcha_attack(card, data, text, m):
    card.attacks_each_combat = True
    _chain_attr(card, "attack_forbid", lambda game, src, att, dpl, d: att is src and dpl is (
        src.__dict__.get("_owner_pl") or src.controller), _or2)


@line("return target creature card from an opponent's graveyard to the battlefield under their control with a "
      "duty counter on it. for as long as that creature has a duty counter on it, it is goaded, can't attack you "
      "or a permanent you control, and can't block creatures you control.")
def _immortal_obligation(card, data, text, m):
    def eff(game, ctrl, targets):
        pool = [(o, c) for o in game.opponents(ctrl) for c in o.graveyard if c.is_creature()]
        if not pool:
            return

        def do(oc):
            o, c = oc
            if c not in o.graveyard:
                return
            o.graveyard.remove(c)
            pm = game.move_to_battlefield(c, o)
            if pm is None:
                return
            pm.counters["duty"] = pm.counters.get("duty", 0) + 1

            def duty(x):
                return x.counters.get("duty", 0) > 0
            pm.goad_while = lambda x, _me=ctrl: [_me] if duty(x) else []
            pm.attack_forbid_self = lambda g, x, dpl, d, _me=ctrl: duty(x) and dpl is _me
            pm.block_forbid_self = lambda g, x, att, _me=ctrl: duty(x) and att.controller is _me
            game.log(f"{c.name} vuelve al campo de {o.name} con un contador de deber")
        # bot: la criatura más grande de un rival (provocada, ataca a otros)
        pool.sort(key=lambda oc: -((oc[1].power or 0) + (oc[1].toughness or 0)))
        _cd()._choose_gy_card(game, ctrl, pool, "Elegí la criatura a devolver (con contador de deber)", do)
    card.on_cast_resolve = eff
    card.target_spec = None


# --------------------------------------------------------------------------- #
# RESTRICCIONES DE ATAQUE / BLOQUEO
# --------------------------------------------------------------------------- #

def _atk_rule(card, fn):
    _chain_attr(card, "attack_forbid", fn, _or2)


def _blk_rule(card, fn):
    _chain_attr(card, "no_block_pred", fn, _or2)


@line("each opponent who cast a spell this turn can't attack with creatures.")
def _arbiter_attack(card, data, text, m):
    _atk_rule(card, lambda game, src, att, dpl, d: att.controller in game.opponents(src.controller)
              and getattr(att.controller, "spells_cast_turn", 0) > 0)


@line("each opponent who attacked with a creature this turn can't cast spells.")
def _arbiter_cast(card, data, text, m):
    card.cast_forbid = lambda game, src, pl, sp: pl in game.opponents(src.controller) and \
        getattr(pl, "attacked_turn", None) == game.turn


@line("creatures can't attack you.")
def _blazing_archon(card, data, text, m):
    _atk_rule(card, lambda game, src, att, dpl, d: isinstance(d, Player) and d is src.controller)


@line("this creature can't attack a player it has already attacked this turn.",
      "~ can't attack a player it has already attacked this turn.")
def _no_reattack(card, data, text, m):
    def af(game, src, att, dpl, d):
        if att is not src or not isinstance(d, Player):
            return False
        ap = src.__dict__.get("_attacked_players")
        return bool(ap) and ap[0] == game.turn and id(d) in ap[1]
    _atk_rule(card, af)


@line("inklings can't attack you or planeswalkers you control.")
def _calligrapher(card, data, text, m):
    _atk_rule(card, lambda game, src, att, dpl, d: dpl is src.controller and _sub(att, "Inkling"))


@line("sculptures you control can't attack or block.")
def _doomed_artisan_lock(card, data, text, m):
    _atk_rule(card, lambda game, src, att, dpl, d: att.controller is src.controller and _sub(att, "Sculpture"))
    _blk_rule(card, lambda game, src, b: b.controller is src.controller and _sub(b, "Sculpture"))


@line("at the beginning of your end step, create a colorless sculpture artifact creature token with \"this token's "
      "power and toughness are each equal to the number of sculptures you control.\"")
def _doomed_artisan_token(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        tk = _cards().make_token(game, me, "Sculpture", 0, 0, subtypes=("Sculpture",), extra_types=("artifact",))
        if tk is not None:
            def sm(src, tgt):
                if tgt is not src:
                    return (0, 0)
                n = sum(1 for x in src.controller.battlefield if x.has_subtype("Sculpture"))
                return (n, n)
            tk.card.static_mod = sm
    _chain(card, "end_step", cb)


@line("each creature that's enchanted by an aura you control can't attack you or planeswalkers you control.")
def _eriette(card, data, text, m):
    def af(game, src, att, dpl, d):
        me = src.controller
        return dpl is me and any(getattr(a, "enchanting", None) is att and _is_aura(a) for a in me.battlefield)
    _atk_rule(card, af)


@line("creatures with bribery counters on them can't attack or block.")
def _gwafa(card, data, text, m):
    _atk_rule(card, lambda game, src, att, dpl, d: att.counters.get("bribery", 0) > 0)
    _blk_rule(card, lambda game, src, b: b.counters.get("bribery", 0) > 0)


@line("creatures your opponents control with counters on them can't attack or block.")
def _kulrath(card, data, text, m):
    def has_c(pm):
        return any(v > 0 for v in pm.counters.values())
    _atk_rule(card, lambda game, src, att, dpl, d: att.controller in game.opponents(src.controller) and has_c(att))
    _blk_rule(card, lambda game, src, b: b.controller in game.opponents(src.controller) and has_c(b))


@line("this creature can't attack unless you control a 1/1 creature.")
def _lovestruck(card, data, text, m):
    card.cant_attack_if = lambda pm: not any(x.is_creature() and x.power == 1 and x.toughness == 1
                                             for x in pm.controller.battlefield)


@line("whenever ~ attacks, each opponent can't block with more than one creature this combat.")
def _mirri_block(card, data, text, m):
    def cb(game, perm, **kw):
        for o in game.opponents(perm.controller):
            o._block_cap = (game.turn, 1, getattr(game, "_combat_seq", 0))
        game.log(f"{perm.name}: cada rival bloquea con una sola criatura este combate")
    _chain(card, "attacks", cb)


@line("as long as ~ is tapped, no more than one creature can attack you each combat.")
def _mirri_cap(card, data, text, m):
    def af(game, src, att, dpl, d):
        if not src.tapped or not isinstance(d, Player) or d is not src.controller:
            return False
        acc = getattr(game, "_atk_accepted", None) or []
        return any(x is not att and dd is d for x, dd in acc)
    _atk_rule(card, af)


@line("each creature with one or more counters on it can't attack you or planeswalkers you control unless its "
      "controller pays {x}, where x is the number of counters on that creature.")
def _nils(card, data, text, m):
    def tax(game, src, att, dpl):
        if dpl is not src.controller:
            return 0
        return sum(v for v in att.counters.values() if v > 0)
    _chain_attr(card, "attack_tax_fn", tax, _sum2)


@line("as long as you're the monarch, creatures with power 2 or less can't attack you.")
def _ramonda(card, data, text, m):
    _atk_rule(card, lambda game, src, att, dpl, d: isinstance(d, Player) and d is src.controller
              and _is_monarch(game, src.controller) and att.power <= 2)


@line("survivors your opponents control can't block, and they can't attack you or planeswalkers you control.")
def _varchild_lock(card, data, text, m):
    _atk_rule(card, lambda game, src, att, dpl, d: dpl is src.controller and _sub(att, "Survivor")
              and att.controller in game.opponents(src.controller))
    _blk_rule(card, lambda game, src, b: _sub(b, "Survivor") and b.controller in game.opponents(src.controller))


@line("whenever ~ deals combat damage to a player, that player creates that many 1/1 red survivor creature tokens.")
def _varchild_tokens(card, data, text, m):
    def cb(game, perm, **kw):
        d, n = kw.get("defender"), int(kw.get("amount") or 0)
        if not isinstance(d, Player) or d.lost:
            return
        for _ in range(min(n, 30)):
            _cards().make_token(game, d, "Survivor", 1, 1, subtypes=("Survivor",), colors=("R",))
        game.log(f"{d.name} crea {n} ficha(s) Survivor 1/1")
    _chain(card, "combat_damage_to_player", cb)


@line("when ~ leaves the battlefield, gain control of all survivors.")
def _varchild_leave(card, data, text, m):
    old = card.on_leave

    def leave(game, ctrl, perm, _o=old):
        if _o:
            _o(game, ctrl, perm)
        for pl in game.players:
            for x in list(pl.battlefield):
                if _sub(x, "Survivor") and pl is not ctrl:
                    _give_control(game, x, ctrl)
    card.on_leave = leave


@line("at the beginning of combat on your turn, each player rolls a d20. if one or more opponents had the highest "
      "result, this creature can't attack those players or planeswalkers they control this combat.")
def _chaos_dragon(card, data, text, m):
    def cb(game, perm, **kw):
        rolls = []
        for pl in [p for p in game.players if not p.lost]:
            r = game.rng.randint(1, 20)
            rolls.append((pl, r))
            game.log(f"{pl.name} tira un d20: {r}")
        top = max(r for _p, r in rolls)
        hi = [pl for pl, r in rolls if r == top and pl in game.opponents(perm.controller)]
        perm._chaos_ban = (getattr(game, "_combat_seq", 0), hi)
    _chain(card, "begin_combat", cb)
    _atk_rule(card, lambda game, src, att, dpl, d: att is src and bool(src.__dict__.get("_chaos_ban"))
              and src._chaos_ban[0] == getattr(game, "_combat_seq", 0) and dpl in src._chaos_ban[1])


def _combat_pay_or_ban(game, perm, payer, x, prompt, ban, want):
    """`payer` puede pagar {x}; si no paga, `ban()`. Humano elige; bot según `want()`."""
    cost = Cost(x, ())

    def pay():
        if payer.pay(cost):
            game.log(f"{payer.name} paga {{{x}}} ({perm.name})")
        else:
            ban()
    if not payer.can_pay(cost):
        ban()
        return
    if _hu(game, payer):
        C = _cd()
        C._route_choice(game, payer, lambda: C._human_target_choice(
            game, payer, "may", prompt, [("Pagar", True), ("No pagar", False)],
            lambda v: pay() if v else ban()), ban)
        return
    pay() if want() else ban()


@line("at the beginning of combat on each opponent's turn, if you're the monarch, that opponent may pay {x}, "
      "where x is the number of cards in their hand. if they don't, they can't attack you this combat.")
def _champions_minas(card, data, text, m):
    def cb(game, perm, **kw):
        act, me = kw.get("active"), perm.controller
        if act is None or act not in game.opponents(me) or not _is_monarch(game, me):
            return
        x = len(act.hand)

        def ban():
            perm._minas_ban = (getattr(game, "_combat_seq", 0), act)
            game.log(f"{act.name} no paga {{{x}}}: no puede atacar a {me.name} este combate")
        _combat_pay_or_ban(game, perm, act, x, f"{perm.name}: ¿pagás {{{x}}} para poder atacar a {me.name}?",
                           ban, lambda: any(c.can_attack() and c.power > 0 for c in act.creatures())
                           and x <= max(2, act.available_mana() // 2))
    _chain(card, "each_combat", cb)
    _atk_rule(card, lambda game, src, att, dpl, d: isinstance(d, Player) and d is src.controller
              and bool(src.__dict__.get("_minas_ban")) and src._minas_ban[0] == getattr(game, "_combat_seq", 0)
              and src._minas_ban[1] is att.controller)


@line("at the beginning of combat on enchanted opponent's turn, that player may pay {1} for each artifact they "
      "control. if they don't, creatures can't attack this combat.")
def _overencumbered_combat(card, data, text, m):
    def cb(game, perm, **kw):
        act = kw.get("active")
        if act is None or getattr(perm, "enchanting_player", None) is not act:
            return
        x = sum(1 for a in act.battlefield if "artifact" in a.card.types)

        def ban():
            perm._enc_ban = getattr(game, "_combat_seq", 0)
            game.log(f"{act.name} no paga {{{x}}}: las criaturas no pueden atacar este combate")
        _combat_pay_or_ban(game, perm, act, x, f"{perm.name}: ¿pagás {{{x}}} para que se pueda atacar?", ban,
                           lambda: any(c.can_attack() and c.power > 0 for c in act.creatures()))
    _chain(card, "each_combat", cb)
    _atk_rule(card, lambda game, src, att, dpl, d: src.__dict__.get("_enc_ban") == getattr(game, "_combat_seq", 0))


@line("when this aura enters, enchanted opponent creates a clue token, a food token, and a junk token.")
def _overencumbered_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        o = getattr(perm, "enchanting_player", None)
        if o is None:
            return
        for k in ("clue", "food"):
            _cards().make_resource_token(game, o, k)
        _token_text(game, o, "Junk", "Token Artifact — Junk",
                    "{T}, Sacrifice this token: Exile the top card of your library. You may play that card this "
                    "turn. Activate only as a sorcery.")
        game.log(f"{o.name} crea un Clue, una Food y un Junk")
    _chain_etb(card, etb)


@line("whenever you attack, choose odd or even. creatures with mana value of that quality can't block this turn.")
def _twins(card, data, text, m):
    def mv(pm):
        return pm.card.cost.cmc if getattr(pm.card, "cost", None) else 0

    def cb(game, perm, **kw):
        me = perm.controller
        defs = []
        for x in me.battlefield:
            if x.attacking is not None:
                d = x.attacking if isinstance(x.attacking, Player) else getattr(x.attacking, "controller", None)
                if d is not None and d not in defs:
                    defs.append(d)

        def apply(par):
            game.__dict__.setdefault("noblock_rules", []).append(
                (game.turn, lambda pm, _p=par: (mv(pm) % 2) == _p))
            game.log(f"{perm.name}: las criaturas de valor de maná {'impar' if par else 'par'} no pueden bloquear")
        cnt = [0, 0]
        for o in defs:
            for b in o.creatures():
                if not b.tapped:
                    cnt[mv(b) % 2] += b.power + b.toughness
        _choose_opt(game, me, [("Par", 0), ("Impar", 1)], f"{perm.name}: elegí par o impar", apply,
                    bot_idx=1 if cnt[1] > cnt[0] else 0)
    _chain(card, "you_attack", cb)


@line("creatures with power greater than this creature's power can't block it.")
def _silumgar_assassin(card, data, text, m):
    card.unblock_power_gt_self = True


@line("this creature can't be blocked by creatures the monarch controls.")
def _azure_admiral(card, data, text, m):
    card.unblock_by_pred = lambda b: getattr(b.game, "monarch", None) is b.controller


# --------------------------------------------------------------------------- #
# MONARCA
# --------------------------------------------------------------------------- #

@line("when your commander deals combat damage to a player, if there is no monarch, you become the monarch.")
def _archivist_cmdr(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("source")
        me = perm.controller
        if s is None or not isinstance(kw.get("defender"), Player):
            return
        real = getattr(s.card, "_real", None) or s.card
        if not me.is_commander(real) or _monarch(game) is not None:
            return
        _push(game, me, lambda g: g.set_monarch(me) if _monarch(g) is None else None, perm, perm.name)
    _chain(card, "cdmg_player", cb)


@line("at the beginning of the monarch's end step, that player draws a card.")
def _archivist_draw(card, data, text, m):
    def cb(game, perm, **kw):
        act = kw.get("active")
        if act is not None and _is_monarch(game, act):
            act.draw(1, game)
            game.log(f"{perm.name}: {act.name} (monarca) roba una carta")
    _chain(card, "each_end_step", cb)


@line("as long as you're the monarch, damage doesn't cause you to lose life.")
def _archon_coronation(card, data, text, m):
    card.dmg_no_lifeloss = lambda game, src, pl: pl is src.controller and _is_monarch(game, pl)


@line("whenever you become the monarch, target player sacrifices a creature of their choice.")
def _custodi_lich(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        if kw.get("player") is not me:
            return
        opps = [o for o in game.opponents(me) if not o.lost and o.creatures() and not o.has_hexproof()]
        if not opps:
            return

        def do(o):
            _cd()._human_or_auto_sacrifice(game, o, f"{perm.name}: sacrificá una criatura")
        # bot: el rival cuya criatura más débil es la más grande
        best = max(opps, key=lambda o: min(c.power + c.toughness for c in o.creatures()))
        _choose_opt(game, me, [(o.name, o) for o in opps], f"{perm.name}: ¿qué jugador sacrifica?", do,
                    bot_idx=opps.index(best))
    _chain(card, "become_monarch", cb)


def _target_player_monarch(game, ctrl, src):
    pls = [p for p in game.players if not p.lost]
    _choose_opt(game, ctrl, [("Vos" if p is ctrl else p.name, p) for p in pls],
                f"{src.name}: ¿qué jugador se vuelve el monarca?", lambda p: game.set_monarch(p),
                bot_idx=pls.index(ctrl) if ctrl in pls else 0)


@line("{3}{r}, {t}, sacrifice ~: target player becomes the monarch. ~ deals 3 damage to any target.")
def _denethor(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        _target_player_monarch(game, ctrl, perm)
        _any_target(game, ctrl, perm, 3, f"{perm.name}: 3 de daño a cualquier objetivo")
    card.activated_abilities = tuple(card.activated_abilities or ()) + (
        {"cost": parse_cost("3R"), "tap": True, "sacrifice_self": True, "label": "monarca + 3 de daño",
         "effect": eff, "target_spec": None, "target_count": 1},)


@line("when ~ enters, target player becomes the monarch. ~ deals damage equal to its power to any target.")
def _eomer(card, data, text, m):
    def etb(game, ctrl, perm):
        _target_player_monarch(game, ctrl, perm)
        _any_target(game, ctrl, perm, max(0, perm.power), f"{perm.name}: {perm.power} de daño a cualquier objetivo")
    _chain_etb(card, etb)


@line("whenever a legendary creature you control with mana value 4 or greater enters, you become the monarch.")
def _faramir(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("subject")
        if s is None or s.controller is not perm.controller or not s.is_creature() \
                or "legendary" not in s.card.supertypes or not s.card.cost or s.card.cost.cmc < 4:
            return
        game.set_monarch(perm.controller)
    _chain(card, "etb", cb)


@line("whenever one or more creatures you control deal combat damage to one or more players this turn, "
      "you become the monarch.")
def _forth_eorlingas(card, data, text, m):
    old = card.on_cast_resolve

    def eff(game, ctrl, targets, _o=old):
        if _o:
            _o(game, ctrl, targets)
        seen = []

        def fn(g, **kw):
            s = kw.get("source")
            if s is None or s.controller is not ctrl or kw.get("step") in seen:
                return
            seen.append(kw.get("step"))
            g.set_monarch(ctrl)
        game.add_temp_trigger("cdmg_player", fn, ctrl, until="eot", label="te volvés el monarca")
    card.on_cast_resolve = eff


# Ginger, Queen of Sweets / Cloud Key / Skrelv's Hive: ya cableadas por nombre en cardsdb
# (_wire_jace / Cloud Key); no se duplican acá.


@line("whenever an opponent becomes the monarch, if you were the monarch as the turn began, that player loses 2 "
      "life and you gain 2 life.")
def _knights_black_rose(card, data, text, m):
    def cb(game, perm, **kw):
        me, who = perm.controller, kw.get("player")
        if who is None or who not in game.opponents(me):
            return
        log = game.__dict__.get("_monarch_log") or []
        before = [p for t, p in log if t < game.turn]
        if not before or before[-1] is not me:
            return
        who.life -= 2
        game.gain_life(me, 2)
        game.log(f"{perm.name}: {who.name} pierde 2 y {me.name} gana 2")
    _chain(card, "become_monarch", cb)


@line("at the beginning of your end step, if there is no monarch, target opponent becomes the monarch.")
def _mbaku_end(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        if _monarch(game) is not None:
            return
        opps = [o for o in game.opponents(me) if not o.lost and not o.has_hexproof()]
        if not opps:
            return
        # bot: el rival al que más fácil le quita la corona (menos bloqueadores)
        best = min(opps, key=lambda o: sum(c.power + c.toughness for c in o.creatures()))
        _choose_opt(game, me, [(o.name, o) for o in opps], f"{perm.name}: ¿qué rival se vuelve el monarca?",
                    lambda o: game.set_monarch(o) if _monarch(game) is None else None, bot_idx=opps.index(best))
    _chain(card, "end_step", cb)


@line("whenever a creature attacks one of your opponents, if that player is the monarch, that creature gets +1/+1 "
      "and gains trample until end of turn.")
def _mbaku_pump(card, data, text, m):
    def cb(game, perm, **kw):
        a, d = kw.get("attacker"), kw.get("defender")
        if a is None or not isinstance(d, Player) or not _opp_of(game, perm.controller, d) \
                or not _is_monarch(game, d) or not _on_bf(a):
            return
        a.temp_pt[0] += 1
        a.temp_pt[1] += 1
        a.temp_keywords = set(a.temp_keywords) | {"trample"}
    _chain(card, "any_creature_attacks", cb)


@line("whenever you tap a land for mana while you're the monarch, add an additional one mana of any color.")
def _regal_behemoth(card, data, text, m):
    card.your_land_bonus_fn = lambda game, src: 1 if _is_monarch(game, src.controller) else 0


@line("sliver creatures you control have \"when this creature enters, slivers you control get +1/+1 until end of "
      "turn if you're the monarch. otherwise, you become the monarch.\"")
def _regal_sliver(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("subject")
        if s is None or s.controller is not perm.controller or not s.is_creature() or not _sub(s, "Sliver"):
            return
        me = s.controller
        if _is_monarch(game, me):
            for x in me.battlefield:
                if x.is_creature() and _sub(x, "Sliver"):
                    x.temp_pt[0] += 1
                    x.temp_pt[1] += 1
        else:
            game.set_monarch(me)
    _chain(card, "etb", cb)


@line("the monarch controls enchanted creature.")
def _fealty(card, data, text, m):
    def sync(game, perm):
        h, mon = getattr(perm, "enchanting", None), _monarch(game)
        if not isinstance(h, Permanent) or not _on_bf(h) or not _on_bf(perm) or mon is None or h.controller is mon:
            return
        if h.__dict__.get("_fealty_back") is None:
            h._fealty_back = h.controller
        _give_control(game, h, mon)

    _chain_etb(card, lambda game, ctrl, perm: sync(game, perm))
    _chain(card, "become_monarch", lambda game, perm, **kw: sync(game, perm))
    old = card.on_leave

    def leave(game, ctrl, perm, _o=old):
        if _o:
            _o(game, ctrl, perm)
        h = getattr(perm, "enchanting", None)
        if isinstance(h, Permanent) and h.__dict__.get("_fealty_back") is not None:
            _reclaim(game, h, h._fealty_back)
            h._fealty_back = None
    card.on_leave = leave


# --------------------------------------------------------------------------- #
# PREVENCIÓN Y REEMPLAZO DE DAÑO
# --------------------------------------------------------------------------- #

def _dr(card, fn):
    def comb(a, b):
        return lambda g, s, src, t, n, c: b(g, s, src, t, a(g, s, src, t, n, c), c)
    _chain_attr(card, "dmg_replace", fn, comb)


@line("if damage would be dealt to this creature while it has a +1/+1 counter on it, prevent that damage, remove "
      "that many +1/+1 counters from it, then give each player a rad counter for each +1/+1 counter removed "
      "this way.")
def _bloatfly(card, data, text, m):
    def fn(game, src, source, target, n, combat):
        if target is not src or src.counters.get("+1/+1", 0) <= 0:
            return n
        k = min(n, src.counters["+1/+1"])
        src.counters["+1/+1"] -= k
        for p in game.players:
            if not p.lost:
                p.rad = getattr(p, "rad", 0) + k
        game.log(f"{src.name}: se previene el daño, pierde {k} contador(es) +1/+1 y cada jugador recibe {k} rad")
        return 0
    _dr(card, fn)


@line("prevent all noncombat damage that would be dealt to spirits you control.")
def _drogskol(card, data, text, m):
    _dr(card, lambda g, s, src, t, n, c: 0 if (not c and isinstance(t, Permanent) and t.controller is s.controller
                                              and t.is_creature() and _sub(t, "Spirit")) else n)


@line("prevent all damage that would be dealt to creature tokens you control.")
def _emmara(card, data, text, m):
    _dr(card, lambda g, s, src, t, n, c: 0 if (isinstance(t, Permanent) and t.controller is s.controller
                                              and t.is_creature() and t.is_token) else n)


@line("prevent all damage that would be dealt to attacking creatures you control.")
def _iroas(card, data, text, m):
    _dr(card, lambda g, s, src, t, n, c: 0 if (isinstance(t, Permanent) and t.controller is s.controller
                                              and t.is_creature() and t.attacking is not None) else n)


@line("prevent all combat damage that would be dealt to attacking artifact creatures you control.")
def _losheel(card, data, text, m):
    _dr(card, lambda g, s, src, t, n, c: 0 if (c and isinstance(t, Permanent) and t.controller is s.controller
                                              and t.is_creature() and "artifact" in t.card.types
                                              and t.attacking is not None) else n)


def _full_party(p):
    """Party completa: un Cleric, un Rogue, un Warrior y un Wizard distintos."""
    roles = ("cleric", "rogue", "warrior", "wizard")
    crs = list(p.creatures())
    used = []

    def assign(i):
        if i == len(roles):
            return True
        for x in crs:
            if x not in used and x.has_subtype(roles[i]):
                used.append(x)
                if assign(i + 1):
                    return True
                used.remove(x)
        return False
    return assign(0)


@line("as long as you have a full party, prevent all damage that would be dealt to equipped creature.")
def _baldric(card, data, text, m):
    _dr(card, lambda g, s, src, t, n, c: 0 if (t is not None and t is getattr(s, "enchanting", None)
                                              and _full_party(s.controller)) else n)


def _dmg_to_counters(game, pm, n):
    game.add_counters(pm, "+1/+1", n)
    game.log(f"se previene el daño a {pm.name}: recibe {n} contador(es) +1/+1")


@line("if equipped creature would be dealt damage, prevent that damage and put that many +1/+1 counters on it.")
def _panther_habit(card, data, text, m):
    def fn(game, src, source, target, n, combat):
        if target is None or target is not getattr(src, "enchanting", None):
            return n
        _dmg_to_counters(game, target, n)
        return 0
    _dr(card, fn)


@line("as long as an artifact creature you control is attacking, prevent all damage that would be dealt to ~.")
def _sanwell(card, data, text, m):
    _dr(card, lambda g, s, src, t, n, c: 0 if (t is s and any(
        x.is_creature() and "artifact" in x.card.types and x.attacking is not None
        for x in s.controller.battlefield)) else n)


@line("if a source would deal damage to another dinosaur you control, prevent all but 1 of that damage.")
def _temple_altisaur(card, data, text, m):
    _dr(card, lambda g, s, src, t, n, c: min(n, 1) if (isinstance(t, Permanent) and t is not s and t.is_creature()
                                                      and t.controller is s.controller and _sub(t, "Dinosaur")) else n)


@line("prevent all noncombat damage that would be dealt to you and other permanents you control.")
def _wanderer(card, data, text, m):
    _dr(card, lambda g, s, src, t, n, c: 0 if (not c and (t is s.controller or (
        isinstance(t, Permanent) and t is not s and t.controller is s.controller))) else n)


@line("as long as this artifact is untapped, if a creature would deal combat damage to you, prevent 1 of that damage.")
def _thunderstaff(card, data, text, m):
    _dr(card, lambda g, s, src, t, n, c: max(0, n - 1) if (c and not s.tapped and t is s.controller
                                                          and isinstance(src, Permanent) and src.is_creature()) else n)


@line("if this creature would be dealt damage, prevent that damage and remove a +1/+1 counter from it.")
def _unbreathing(card, data, text, m):
    def fn(game, src, source, target, n, combat):
        if target is not src:
            return n
        if src.counters.get("+1/+1", 0) > 0:
            src.counters["+1/+1"] -= 1
        game.log(f"{src.name} previene el daño y pierde un contador +1/+1")
        return 0
    _dr(card, fn)


@line("if damage would be dealt to another creature you control, prevent that damage. put a +1/+1 counter on that "
      "creature for each 1 damage prevented this way.")
def _vigor(card, data, text, m):
    def fn(game, src, source, target, n, combat):
        if not isinstance(target, Permanent) or target is src or target.controller is not src.controller \
                or not target.is_creature():
            return n
        _dmg_to_counters(game, target, n)
        return 0
    _dr(card, fn)


@line("if this creature would deal combat damage to a creature, prevent that damage and that creature's owner "
      "shuffles it into their library.")
def _weeping_angel_dmg(card, data, text, m):
    def fn(game, src, source, target, n, combat):
        if not combat or source is not src or not isinstance(target, Permanent) or not target.is_creature():
            return n
        owner = target.__dict__.get("_owner_pl") or target.controller
        if _on_bf(target):
            target.controller.battlefield.remove(target)
            game.note_departure(target, "shuffled")
            game.emit("other_leaves", perm=target)
            if not target.is_token:
                cmd_owner = game.commander_owner(target.card)
                if cmd_owner is not None:
                    cmd_owner.command.append(target.card)
                else:
                    owner.library.append(getattr(target.card, "_real", None) or target.card)
                    game.rng.shuffle(owner.library)
            game.log(f"{src.name}: se previene el daño y {target.name} se baraja en la biblioteca de {owner.name}")
        return 0
    _dr(card, fn)


@line("whenever an opponent casts a creature spell, this creature isn't a creature until end of turn.")
def _weeping_angel_cast(card, data, text, m):
    def cb(game, perm, **kw):
        c, caster = kw.get("card"), kw.get("caster")
        if c is None or not c.is_creature() or caster not in game.opponents(perm.controller):
            return
        perm._not_creature_turn = game.turn
        game.log(f"{perm.name} deja de ser una criatura hasta el fin del turno")
    _chain(card, "opp_cast", cb)


def _add_shield(game, shield):
    game.__dict__.setdefault("dmg_shields", []).append(shield)


def _drop_shield(game, shield):
    sh = game.__dict__.get("dmg_shields") or []
    if shield in sh:
        sh.remove(shield)


@line("the next time a source of your choice would deal damage to you this turn, prevent that damage. if damage is "
      "prevented this way, ~ deals that much damage to that source's controller.")
def _deflecting_palm(card, data, text, m):
    def eff(game, ctrl, targets):
        srcs = [x for o in game.opponents(ctrl) for x in o.battlefield
                if x.is_creature() or x.is_planeswalker()]
        if not srcs:
            return
        name = card.name

        def setup(chosen):
            turn = game.turn

            def shield(g, source, target, n, combat, _c=chosen):
                if g.turn != turn:
                    _drop_shield(g, shield)
                    return None
                if target is not ctrl or source is not _c:
                    return None
                _drop_shield(g, shield)
                g.log(f"{name}: se previenen {n} de daño de {_c.name}")
                who = _c.controller
                g.stack.append(StackObject(ctrl, lambda gg, _w=who, _n=n: (gg.deal_damage(None, _w, _n), gg.sba()),
                                           source=None, label=f"trigger:{name}", kind="trigger"))
                return 0
            _add_shield(game, shield)
            game.log(f"{ctrl.name} elige {chosen.name} como fuente ({name})")
        # bot: la fuente rival más peligrosa (atacando, o la de más fuerza)
        _choose(game, ctrl, srcs, f"{name}: elegí la fuente", setup,
                key=lambda x: (x.attacking is not None, x.power if x.is_creature() else 0))
    card.on_cast_resolve = eff
    card.target_spec = None


@line("when ~ enters, choose target creature you control. if damage would be dealt to that creature this turn, "
      "prevent that damage and put that many +1/+1 counters on it.")
def _gatta_luzzu(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [x for x in ctrl.creatures() if game.can_target(ctrl, x)]

        def setup(x):
            turn = game.turn

            def shield(g, source, target, n, combat):
                if g.turn != turn:
                    _drop_shield(g, shield)
                    return None
                if target is not x:
                    return None
                _dmg_to_counters(g, x, n)
                return 0
            _add_shield(game, shield)
            game.log(f"{perm.name}: el daño a {x.name} se convierte en contadores este turno")
        # bot: la que está en combate o la más grande
        _choose(game, ctrl, pool, f"{perm.name}: elegí una criatura tuya", setup,
                key=lambda x: (x.attacking is not None or bool(x.blocking), x.power + x.toughness))
    _chain_etb(card, etb)


# --------------------------------------------------------------------------- #
# VOTACIONES (will of the council / council's dilemma / secret council)
# --------------------------------------------------------------------------- #

def _extra_votes(game, p):
    return sum(1 for x in p.battlefield if getattr(x.card, "extra_vote", False) and not x.abilities_off())


def _vote(game, caster, options_for, bot_pick, prompt, done, secret=False):
    """Votación: empezando por `caster`, en orden de turno, cada jugador vota (más
    los votos adicionales de Tivit / The Valeyard). `options_for(votante)` ->
    [(etiqueta, valor)]; `bot_pick(votante, opciones)` -> valor. Al final
    `done(votos)` con votos = [(jugador, valor)] y se emite 'votes_done'."""
    alive = [p for p in game.players if not p.lost]
    if not alive:
        return
    i = alive.index(caster) if caster in alive else 0
    order = []
    for p in alive[i:] + alive[:i]:
        order.append((p, False))
        order += [(p, True)] * _extra_votes(game, p)
    votes = []
    C = _cd()

    def finish():
        tally = {}
        for _p, v in votes:
            tally[id(v)] = tally.get(id(v), 0) + 1
        game.log("Votación" + (" secreta" if secret else "") + ": " +
                 ", ".join(f"{p.name}→{getattr(v, 'name', v)}" for p, v in votes))
        done(votes)
        game.emit("votes_done", votes=list(votes), caster=caster)

    def step(k):
        while k < len(order):
            v, extra = order[k]
            opts = options_for(v)
            if not opts or v.lost:
                k += 1
                continue
            if _hu(game, v):
                def got(o, _v=v, _k=k):
                    votes.append((_v, o))
                    step(_k + 1)

                def _ask(_v=v, _o=opts, _e=extra, _k=k):
                    C._human_target_choice(game, _v, "vote", ("Voto adicional (opcional): " if _e else "Votá: ")
                                           + prompt, _o, got, allow_none=_e, on_none=lambda: step(_k + 1))
                C._route_choice(game, v, _ask, lambda _v=v, _o=opts, _k=k: got(bot_pick(_v, _o)))
                return
            votes.append((v, bot_pick(v, opts)))
            k += 1
        finish()
    step(0)


def _most_voted(votes):
    """Valores con más votos (o empatados en más)."""
    cnt, objs = {}, {}
    for _p, v in votes:
        cnt[id(v)] = cnt.get(id(v), 0) + 1
        objs[id(v)] = v
    if not cnt:
        return []
    top = max(cnt.values())
    seen, out = set(), []
    for _p, v in votes:
        if cnt[id(v)] == top and id(v) not in seen:
            seen.add(id(v))
            out.append(v)
    return out


@line("will of the council — starting with you, each player votes for a nonland permanent you don't control. "
      "exile each permanent with the most votes or tied for most votes.")
def _councils_judgment(card, data, text, m):
    def eff(game, ctrl, targets):
        def opts(v):
            pool = [x for pl in game.players for x in pl.battlefield
                    if x.controller is not ctrl and not x.card.is_land()]
            return [(_cd()._tgt_label(game, x), x) for x in pool]

        def bot(v, o):
            pool = [x for _l, x in o]
            # cada uno vota la amenaza más grande que no sea suya (el lanzador, la mejor rival)
            others = [x for x in pool if x.controller is not v] or pool
            return max(others, key=_pval)

        def done(votes):
            for x in _most_voted(votes):
                if _on_bf(x):
                    game.exile_permanent(x, "Will of the council")
            game.sba()
        _vote(game, ctrl, opts, bot, "un permanente no-tierra que el lanzador no controle", done)
    card.on_cast_resolve = eff
    card.target_spec = None


@line("will of the council — when this creature enters, starting with you, each player votes for an artifact, "
      "creature, or enchantment card in your graveyard. return each card with the most votes or tied for most "
      "votes to your hand.")
def _custodi_squire(card, data, text, m):
    def etb(game, ctrl, perm):
        def opts(v):
            return [(c.name, c) for c in ctrl.graveyard if {"artifact", "creature", "enchantment"} & c.types]

        def bot(v, o):
            val = (lambda c: c.cost.cmc if c.cost else 0)
            pool = [c for _l, c in o]
            return max(pool, key=val) if v is ctrl else min(pool, key=val)

        def done(votes):
            for c in _most_voted(votes):
                if c in ctrl.graveyard:
                    ctrl.graveyard.remove(c)
                    ctrl.hand.append(c)
                    game.log(f"{c.name} vuelve a la mano de {ctrl.name}")
        _vote(game, ctrl, opts, bot, "un artefacto, criatura o encantamiento del cementerio del lanzador", done)
    _chain_etb(card, etb)


@line("whenever players finish voting, you and each opponent who voted for a choice you voted for may scry 2.")
def _model_of_unity(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        votes = kw.get("votes") or []
        mine = [v for p, v in votes if p is me]
        who = [me] if mine else []
        for p, v in votes:
            if p in game.opponents(me) and any(v is x or v == x for x in mine) and p not in who:
                who.append(p)
        for p in who:
            _may(game, p, f"{perm.name}: ¿adivinar 2 (scry 2)?",
                 lambda _p=p: _cd()._scry_surveil_effect(2, False)(game, _p))
    _chain(card, "votes_done", cb)


@line("will of the planeswalkers — starting with you, each player votes for planeswalk or chaos. if planeswalk gets "
      "more votes, planeswalk. if chaos gets more votes or the vote is tied, chaos ensues.")
def _will_of_planeswalkers(card, data, text, m):
    old = card.on_cast_resolve

    def eff(game, ctrl, targets, _o=old):
        if _o:
            _o(game, ctrl, targets)
        opts = [("Planeswalk", "planeswalk"), ("Caos", "chaos")]

        def done(votes):
            pw = sum(1 for _p, v in votes if v == "planeswalk")
            ch = len(votes) - pw
            # sin mazo planar (Commander normal) planeswalk y el caos no hacen nada (regla 901)
            game.log(f"Will of the Planeswalkers: {'planeswalk' if pw > ch else 'caos'} "
                     f"({pw}-{ch}); sin mazo planar no ocurre nada")
        _vote(game, ctrl, lambda v: opts, lambda v, o: "planeswalk", "planeswalk o caos", done)
    card.on_cast_resolve = eff


@line("discard all the cards in your hand. add {r} for each card discarded this way, then draw that many cards "
      "plus one.")
def _path_pyromancer(card, data, text, m):
    old = card.on_cast_resolve

    def eff(game, ctrl, targets, _o=old):
        n = len(ctrl.hand)
        for c in list(ctrl.hand):
            ctrl.hand.remove(c)
            game.discard_card(ctrl, c)
        ctrl.mana_pool += n
        game.log(f"{ctrl.name} descarta {n} carta(s) y agrega {{R}}×{n}")
        ctrl.draw(n + 1, game)
        if _o:
            _o(game, ctrl, targets)
    card.on_cast_resolve = eff


@line("council's dilemma — starting with you, each player votes for wild or free. reveal cards from the top of your "
      "library until you reveal a creature card for each wild vote. put those creature cards onto the battlefield, "
      "then shuffle the rest into your library. you may put a permanent card from your hand onto the battlefield "
      "for each free vote.")
def _selvalas_stampede(card, data, text, m):
    def eff(game, ctrl, targets):
        opts = [("Salvaje (wild)", "wild"), ("Libre (free)", "free")]
        perms_in_hand = sum(1 for c in ctrl.hand if c.types & {"creature", "artifact", "enchantment",
                                                                "planeswalker", "land", "battle"})

        def bot(v, o):
            if v is ctrl:
                return "free" if perms_in_hand and any(
                    (c.cost.cmc if c.cost else 0) >= 5 for c in ctrl.hand if not c.is_land()) else "wild"
            return "wild" if len(ctrl.hand) >= 3 else "free"

        def done(votes):
            wild = sum(1 for _p, v in votes if v == "wild")
            free = len(votes) - wild
            found, rest = [], []
            while len(found) < wild and ctrl.library:
                c = ctrl.library.pop()
                (found if c.is_creature() else rest).append(c)
            for c in found:
                game.move_to_battlefield(c, ctrl)
            ctrl.library.extend(rest)
            game.rng.shuffle(ctrl.library)
            game.log(f"{ctrl.name}: {wild} voto(s) salvaje -> {len(found)} criatura(s); {free} voto(s) libre")
            _put_from_hand(game, ctrl, free)
        _vote(game, ctrl, lambda v: opts, bot, "salvaje o libre", done)
    card.on_cast_resolve = eff
    card.target_spec = None


def _put_from_hand(game, ctrl, n):
    """'You may put a permanent card from your hand onto the battlefield' n veces."""
    if n <= 0:
        return
    pool = [c for c in ctrl.hand if c.types & {"creature", "artifact", "enchantment", "planeswalker", "land",
                                                "battle"}]
    if not pool:
        return

    def put(c):
        if c in ctrl.hand:
            ctrl.hand.remove(c)
            game.move_to_battlefield(c, ctrl)
            game.log(f"{ctrl.name} pone {c.name} en el campo")
        _put_from_hand(game, ctrl, n - 1)
    pool.sort(key=lambda c: -(c.cost.cmc if c.cost else 0))
    _cd()._b31_pick_card(game, ctrl, pool, "Podés poner un permanente de tu mano en el campo", put,
                         allow_none=True)


@line("council's dilemma — whenever ~ enters or deals combat damage to a player, starting with you, each player "
      "votes for evidence or bribery. for each evidence vote, investigate. for each bribery vote, create a "
      "treasure token.")
def _tivit_dilemma(card, data, text, m):
    def dilemma(game, ctrl):
        opts = [("Evidencia (investigar)", "evidence"), ("Soborno (Treasure)", "bribery")]

        def bot(v, o):
            if v is ctrl:
                return "evidence" if sum(1 for x in ctrl.battlefield if x.card.is_land()) >= 6 else "bribery"
            return "evidence"                 # el Clue cuesta {2} usarlo: lo más lento para el rival

        def done(votes):
            for _p, v in votes:
                _cards().make_resource_token(game, ctrl, "clue" if v == "evidence" else "treasure")
        _vote(game, ctrl, lambda v: opts, bot, "evidencia o soborno", done)
    _chain_etb(card, lambda game, ctrl, perm: dilemma(game, ctrl))
    card.triggers = dict(card.triggers or {})
    card.triggers["combat_damage_to_player"] = lambda game, perm, **kw: dilemma(game, perm.controller)


@line("while voting, you may vote an additional time.")
def _extra_vote(card, data, text, m):
    card.extra_vote = True


@line("secret council — each player secretly votes for a creature you don't control, then those votes are revealed. "
      "for each creature with one or more votes, put that many stun counters on it, then tap it.")
def _trap_trespassers(card, data, text, m):
    def eff(game, ctrl, targets):
        def opts(v):
            return [(_cd()._tgt_label(game, x), x) for pl in game.players for x in pl.battlefield
                    if x.is_creature() and x.controller is not ctrl]

        def bot(v, o):
            pool = [x for _l, x in o]
            others = [x for x in pool if x.controller is not v] or pool
            return max(others, key=_pval)

        def done(votes):
            cnt = {}
            for _p, x in votes:
                cnt[id(x)] = (x, cnt.get(id(x), (x, 0))[1] + 1)
            for x, n in cnt.values():
                if _on_bf(x):
                    x.counters["stun"] = x.counters.get("stun", 0) + n
                    x.tapped = True
                    game.log(f"{x.name} recibe {n} contador(es) de aturdimiento y se gira")
        _vote(game, ctrl, opts, bot, "una criatura que el lanzador no controle", done, secret=True)
    card.on_cast_resolve = eff
    card.target_spec = None


@line("secret council — each player secretly votes for ~, then those votes are revealed. you draw "
      "cards equal to the number of truth votes. then choose an opponent at random. ~ deals 3 damage to that player "
      "for each consequences vote.")
def _truth_or_consequences(card, data, text, m):
    def eff(game, ctrl, targets):
        opts = [("Verdad", "truth"), ("Consecuencias", "consequences")]

        def bot(v, o):
            if v is ctrl:
                return "truth"
            # un rival: si hay más rivales, las consecuencias le pegan a otro con más probabilidad
            others = [x for x in game.opponents(ctrl) if not x.lost]
            return "consequences" if len(others) >= 3 or v.life > 20 else "truth"

        def done(votes):
            t = sum(1 for _p, v in votes if v == "truth")
            c = len(votes) - t
            if t:
                ctrl.draw(t, game)
            opps = [o for o in game.opponents(ctrl) if not o.lost]
            if opps and c:
                o = game.rng.choice(opps)
                game.deal_damage(None, o, 3 * c)
                game.log(f"{card.name}: {3 * c} de daño a {o.name} (al azar)")
            game.sba()
        _vote(game, ctrl, lambda v: opts, bot, "verdad o consecuencias", done, secret=True)
    card.on_cast_resolve = eff
    card.target_spec = None


# --- elección villana (The Valeyard / Midnight Crusader Shuttle) ----------

def _villainous(game, src_ctrl, facing, opt_a, opt_b, bot_pick):
    """`facing` enfrenta una elección villana entre opt_a=(etiqueta, fn) y opt_b. The
    Valeyard (`card.villain_extra`) de un rival suyo le agrega otra vez la elección."""
    reps = 1 + sum(1 for o in game.opponents(facing) for x in o.battlefield
                   if getattr(x.card, "villain_extra", False) and not x.abilities_off())

    def once(k):
        if k >= reps or facing.lost:
            return
        opts = [(opt_a[0], 0), (opt_b[0], 1)]

        def pick(i):
            (opt_a if i == 0 else opt_b)[1]()
            once(k + 1)
        _choose_opt(game, facing, opts, "Elección villana", pick, bot_idx=bot_pick())
    once(0)


@line("if an opponent would face a villainous choice, they face that choice an additional time.")
def _valeyard(card, data, text, m):
    card.villain_extra = True


@line("midnight entity — whenever this vehicle attacks, defending player faces a villainous choice — that player "
      "sacrifices a creature of their choice, or you gain control of a creature of your choice that player "
      "controls until end of turn. if you gain control of a creature this way, tap it, and it's attacking that "
      "player.")
def _midnight_shuttle(card, data, text, m):
    def cb(game, perm, **kw):
        d = kw.get("defender")
        dpl = d if isinstance(d, Player) else getattr(d, "controller", None)
        me = perm.controller
        if dpl is None or dpl.lost:
            return

        def sac():
            _cd()._human_or_auto_sacrifice(game, dpl, f"{perm.name}: sacrificá una criatura")

        def steal():
            pool = [x for x in dpl.creatures()]

            def take(x):
                if _give_control(game, x, me, temp=True):
                    x.tapped = True
                    x.attacking = dpl
                    dec = getattr(game, "_cur_declared", None)
                    if dec is not None and x not in dec:
                        dec.append(x)
                    game.log(f"{x.name} ataca a {dpl.name}")
            _choose(game, me, pool, f"{perm.name}: elegí la criatura a robar", take)

        def bot():
            crs = sorted(dpl.creatures(), key=lambda x: x.power + x.toughness)
            if not crs:
                return 0
            # sacrificar la más chica si es poca cosa; si no, prestar la más grande un turno
            return 0 if len(crs) > 1 and crs[0].power + crs[0].toughness <= 3 else 1
        _villainous(game, me, dpl, ("Sacrificás una criatura", sac),
                    (f"{me.name} gana el control de una criatura tuya hasta el fin del turno", steal), bot)
    _chain(card, "attacks", cb)


# --------------------------------------------------------------------------- #
# MONEDAS
# --------------------------------------------------------------------------- #

@line("if you would flip a coin, instead flip two coins and ignore one.")
def _krarks_thumb(card, data, text, m):
    card.flip_twice = True


def _flip_until_lose(game, p):
    n = 0
    while n < 50 and game.flip_coin(p):
        n += 1
        game.resolve_stack()
    game.resolve_stack()
    return n


@line("at the beginning of combat on your turn, flip a coin until you lose a flip.")
def _flip_until(card, data, text, m):
    _chain(card, "begin_combat", lambda game, perm, **kw: _flip_until_lose(game, perm.controller))


@line("whenever a player wins a coin flip, double ~'s power and toughness until end of turn.")
def _okaun_double(card, data, text, m):
    def cb(game, perm, **kw):
        if not _on_bf(perm):
            return
        p, t = perm.power, perm.toughness
        perm.temp_pt[0] += p
        perm.temp_pt[1] += t
        game.log(f"{perm.name} duplica su fuerza y resistencia ({p * 2}/{t * 2})")
    _chain(card, "flip_won", cb)


@line("whenever you lose a coin flip, this creature deals 1 damage to any target of an opponent's choice.")
def _karplusan(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        if kw.get("player") is not me:
            return
        opps = [o for o in game.opponents(me) if not o.lost]
        if not opps:
            return

        def chooser(o):
            # el rival elige: mata una criatura de 1 de resistencia del dueño o le pega a él
            if _hu(game, o):
                _cd()._human_any_target(game, o, f"{perm.name}: elegí a qué hacerle 1 de daño",
                                        lambda t: (game.deal_damage(perm, t, 1), game.sba()), include_self=True)
                return
            kill = [x for x in me.battlefield if x.is_creature() and x.toughness - x.damage <= 1
                    and not x.has("indestructible")]
            t = max(kill, key=_pval) if kill else me
            game.deal_damage(perm, t, 1)
            game.sba()
        _choose_opt(game, me, [(o.name, o) for o in opps], f"{perm.name}: ¿qué rival elige el objetivo?",
                    chooser, bot_idx=0)
    _chain(card, "flip_lost", cb)


@line("whenever a player casts a spell, that player flips a coin. if they lose the flip, counter that spell.")
def _planar_chaos(card, data, text, m):
    def cb(game, perm, **kw):
        caster, c = kw.get("caster"), kw.get("card")
        if caster is None or c is None:
            return
        obj = next((o for o in reversed(game.stack) if getattr(o, "source", None) is c
                    and str(getattr(o, "label", "")).startswith("spell:")), None)
        if not game.flip_coin(caster) and obj is not None:
            if game.counter_spell(obj):
                game.log(f"{perm.name}: se contrarresta {c.name}")
    _chain(card, "any_cast", cb)


@line("at the beginning of each player's upkeep, that player gains control of this enchantment.")
def _risky_move_pass(card, data, text, m):
    def cb(game, perm, **kw):
        act = kw.get("active")
        if act is not None and act is not perm.controller and not act.lost:
            old = perm.controller
            if _give_control(game, perm, act):
                f = getattr(perm.card, "on_control_gained", None)
                if f is not None:
                    f(game, perm, old)
    _chain(card, "each_upkeep", cb)


@line("when you gain control of this enchantment from another player, choose a creature you control and an "
      "opponent. flip a coin. if you lose the flip, that opponent gains control of that creature.")
def _risky_move_flip(card, data, text, m):
    def gained(game, perm, old):
        me = perm.controller
        crs = list(me.creatures())
        opps = [o for o in game.opponents(me) if not o.lost]
        if not crs or not opps:
            return

        def with_cr(x):
            def with_opp(o):
                if not game.flip_coin(me) and _on_bf(x):
                    _give_control(game, x, o)
            _choose_opt(game, me, [(o.name, o) for o in opps], "Risky Move: elegí un rival", with_opp,
                        bot_idx=opps.index(min(opps, key=lambda o: o.life)))
        # bot: arriesga la criatura de menos valor
        _choose(game, me, crs, "Risky Move: elegí una criatura tuya", with_cr,
                key=lambda x: (-(x.power + x.toughness), x.is_token))

    def trig(game, perm, old):
        _push(game, perm.controller, lambda g: gained(g, perm, old), perm, perm.name)
    card.on_control_gained = trig


@line("whenever a vehicle you control deals combat damage to a player, flip a coin.")
def _setzer(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("source")
        if s is None or s.controller is not perm.controller or not _sub(s, "Vehicle"):
            return
        game.flip_coin(perm.controller)
    _chain(card, "cdmg_player", cb)


@line("at the beginning of your upkeep, if there are four or more creature cards exiled with this artifact, flip a "
      "coin. if you lose the flip, sacrifice this artifact and return a card exiled with it at random to its "
      "owner's hand.")
def _neg_zone_portal(card, data, text, m):
    # registrar lo que exilia su propia habilidad ("exiled with this artifact")
    abs_ = []
    for ab in (card.activated_abilities or ()):
        eff = ab.get("effect")
        if eff is None:
            abs_.append(ab)
            continue

        def wrap(g, c, perm, tg, _e=eff):
            before = {id(x) for pl in g.players for x in pl.exile}
            r = _e(g, c, perm, tg)
            for pl in g.players:
                for x in pl.exile:
                    if id(x) not in before:
                        perm._exiled_with = list(getattr(perm, "_exiled_with", None) or []) + [(x, pl)]
            return r
        abs_.append(dict(ab, effect=wrap))
    card.activated_abilities = tuple(abs_)

    def cb(game, perm, **kw):
        me = perm.controller
        ex = [(c, o) for c, o in (getattr(perm, "_exiled_with", None) or []) if c in o.exile]
        if sum(1 for c, _o in ex if c.is_creature()) < 4:
            return
        if game.flip_coin(me):
            return
        game.to_graveyard(perm, "sacrificio")
        if ex:
            c, o = game.rng.choice(ex)
            o.exile.remove(c)
            o.hand.append(c)
            game.log(f"{c.name} vuelve a la mano de {o.name}")
    _chain(card, "upkeep", cb)


@line("all slivers have \"{0}: if this permanent is on the battlefield, flip a coin. if you win the flip, exile this "
      "permanent and return it to the battlefield under its owner's control at the beginning of the next end step. "
      "if you lose the flip, sacrifice it.\"")
def _frenetic_sliver(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        if not _on_bf(perm):
            return
        owner = perm.__dict__.get("_owner_pl") or perm.controller
        if game.flip_coin(ctrl):
            c = perm.card
            if game.exile_permanent(perm, "Frenetic") and not perm.is_token:
                def back(g, _c=c, _o=owner):
                    for zone in (_o.exile, ctrl.exile):
                        if _c in zone:
                            zone.remove(_c)
                            g.move_to_battlefield(_c, _o)
                            g.log(f"{_c.name} vuelve al campo")
                            return
                game.delayed_end.append(back)
        else:
            game.to_graveyard(perm, "sacrificio")

    def ok(game, pm):
        return any(getattr(x.card, "frenetic_grant", False) and not x.abilities_off()
                   for pl in game.players for x in pl.battlefield)
    ab = {"cost": parse_cost("0"), "tap": False, "label": "{0}: moneda (gana: parpadea; pierde: sacrificar)",
          "effect": eff, "target_spec": None, "target_count": 1, "grant_ok": ok, "fx_grant": "frenetic",
          "bot_skip": True}
    card.frenetic_grant = True

    def grant(game, pm):
        if pm.has_subtype("Sliver") and not any(a.get("fx_grant") == "frenetic"
                                               for a in (pm.card.activated_abilities or ())):
            pm.card.activated_abilities = tuple(pm.card.activated_abilities or ()) + (ab,)

    def on_etb(game, perm, **kw):
        if kw.get("subject") is perm:
            for pl in game.players:
                for x in pl.battlefield:
                    grant(game, x)
        elif kw.get("subject") is not None:
            grant(game, kw["subject"])
    _chain(card, "etb", on_etb)


# --------------------------------------------------------------------------- #
# CONNIVE
# --------------------------------------------------------------------------- #

def _connive(game, pm, n=1):
    _cd()._do_connive(game, pm, n)


@line("whenever another villain you control enters, you may have it connive. do this only once each turn.")
def _baron_strucker(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("subject")
        if s is None or s is perm or s.controller is not perm.controller or not _sub(s, "Villain"):
            return
        if perm.__dict__.get("_bs_turn") == game.turn:
            return

        def do():
            perm._bs_turn = game.turn
            _connive(game, s)
        _may(game, perm.controller, f"{perm.name}: ¿{s.name} connive?", do)
    _chain(card, "etb", cb)


@line("each of x target creatures you control connive. you may have any number of them phase out.")
def _change_of_plans(card, data, text, m):
    def eff(game, ctrl, targets):
        x = max(0, int(getattr(game, "spell_x", 0) or 0))
        pool = [t for t in (targets or []) if isinstance(t, Permanent) and t.controller is ctrl] or \
            sorted(ctrl.creatures(), key=lambda pm: -(pm.power + pm.toughness))
        chosen = pool[:x]
        for pm in chosen:
            _connive(game, pm)
        live = [pm for pm in chosen if _on_bf(pm)]
        if not live:
            return
        if _hu(game, ctrl):
            _cd()._multi_pick(game, ctrl, "Elegí cuáles quedan fuera de fase",
                              [(pm.name, pm) for pm in live],
                              lambda sel: [game.phase_out(pm) for pm in sel])
        else:
            # bot: protege sus criaturas si hay una barrida/remoción rival en la pila
            if any(o.controller is not ctrl for o in game.stack):
                for pm in live:
                    game.phase_out(pm)
    card.on_cast_resolve = eff
    card.target_spec = None


@line("whenever a creature you control connives, put a +1/+1 counter on that creature and a plan counter on this "
      "enchantment.")
def _glorious_purpose_counters(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("subject")
        if s is None or s.controller is not perm.controller:
            return
        if _on_bf(s):
            game.add_counters(s, "+1/+1", 1)
        if _on_bf(perm):
            game.add_counters(perm, "plan", 1)
    _chain(card, "connives", cb)


@line("when the sixth plan counter is put on this enchantment, sacrifice it. if you do, exile the top four cards of "
      "your library. you may cast any number of spells from among them without paying their mana costs. put the "
      "rest into your hand.")
def _glorious_purpose_sixth(card, data, text, m):
    def cb(game, perm, **kw):
        if kw.get("subject") is not perm or kw.get("kind") != "plan":
            return
        now = perm.counters.get("plan", 0)
        if not (now - int(kw.get("n") or 0) < 6 <= now) or perm.__dict__.get("_gp_done"):
            return
        perm._gp_done = True
        me = perm.controller

        def resolve(g):
            if not _on_bf(perm):
                return
            g.to_graveyard(perm, "sacrificio")
            top = me.library[-4:][::-1]
            del me.library[-4:]
            me.exile.extend(top)
            g.log(f"{me.name} exilia {', '.join(c.name for c in top)} ({perm.name})")
            for c in [c for c in top if not c.is_land()]:
                if c in me.exile:
                    _cast_free(g, me, c, me.exile)
            for c in top:
                if c in me.exile:
                    me.exile.remove(c)
                    me.hand.append(c)
        _push(game, me, resolve, perm, perm.name)
    _chain(card, "counters_put", cb)


def _cast_free(game, ctrl, card, zone=None):
    """Lanzar `card` sin pagar su coste de maná (de verdad: va a la pila)."""
    from engine import ReactionPause
    if zone is not None and card in zone:
        zone.remove(card)
    card._free_turn, card._free_for = game.turn, ctrl
    ok = False
    try:
        ok = bool(game.cast(ctrl, card, targets=game._auto_targets(ctrl, card)))
        if ok:
            game.resolve_stack()
    except ReactionPause:
        ok = True
        raise
    finally:
        card._free_turn = None
        if not ok and zone is not None and card not in zone:
            zone.append(card)
    return ok


@line("whenever a creature you control connives, put a +1/+1 counter on each villain you control.")
def _iron_monger(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("subject")
        me = perm.controller
        if s is None or s.controller is not me:
            return
        for x in list(me.battlefield):
            if x.is_creature() and _sub(x, "Villain"):
                game.add_counters(x, "+1/+1", 1)
    _chain(card, "connives", cb)


@line("whenever a creature you control connives, you may pay {1}. if you do, create a 2/2 colorless robot villain "
      "artifact creature token.")
def _ultron(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("subject")
        me = perm.controller
        if s is None or s.controller is not me or not me.can_pay(Cost(1, ())):
            return

        def do():
            if me.pay(Cost(1, ())):
                _cards().make_token(game, me, "Robot Villain", 2, 2, subtypes=("Robot", "Villain"),
                                    extra_types=("artifact",))
        _may(game, me, f"{perm.name}: ¿pagar {{1}} por un Robot Villain 2/2?", do)
    _chain(card, "connives", cb)


@line("choose three. you may choose the same mode more than once. • until end of turn, target creature loses all "
      "abilities and has base power and toughness 1/1. • target creature connives. • target player returns a "
      "creature card from their graveyard to their hand.")
def _obscura_confluence(card, data, text, m):
    def eff(game, ctrl, targets):
        def m_shrink():
            pool = [x for o in game.opponents(ctrl) for x in o.creatures() if game.can_target(ctrl, x)] or \
                   [x for x in ctrl.creatures()]

            def do(x):
                if _on_bf(x):
                    x._abil_off_turn = game.turn
                    x.set_base_pt = (1, 1)
                    x._eot_revert = (lambda g, pm: setattr(pm, "set_base_pt", None))
                    game.log(f"{x.name} pierde sus habilidades y es 1/1 hasta el fin del turno")
            _choose(game, ctrl, pool, "Confluence: criatura que pierde habilidades (1/1)", do)

        def m_connive():
            pool = [x for x in ctrl.creatures()] or [x for pl in game.players for x in pl.creatures()
                                                     if game.can_target(ctrl, x)]
            _choose(game, ctrl, pool, "Confluence: criatura que connive", lambda x: _connive(game, x))

        def m_return():
            pls = [p for p in game.players if not p.lost and any(c.is_creature() for c in p.graveyard)]
            if not pls:
                return

            def do(p):
                crs = sorted([c for c in p.graveyard if c.is_creature()],
                             key=lambda c: -(c.cost.cmc if c.cost else 0))
                if not crs:
                    return

                def ret(c):
                    if c in p.graveyard:
                        p.graveyard.remove(c)
                        p.hand.append(c)
                        game.log(f"{p.name} devuelve {c.name} a su mano")
                if _hu(game, p):
                    _cd()._b31_pick_card(game, p, crs, "Devolvé una criatura de tu cementerio", ret, allow_none=False)
                else:
                    ret(crs[0])
            _choose_opt(game, ctrl, [(p.name, p) for p in pls], "Confluence: ¿qué jugador?", do,
                        bot_idx=pls.index(ctrl) if ctrl in pls else 0)
        modes = [("Pierde habilidades y es 1/1", m_shrink), ("Connive", m_connive),
                 ("Devolver criatura del cementerio a la mano", m_return)]

        def bot_mode(k):
            threat = any(x.power >= 4 for o in game.opponents(ctrl) for x in o.creatures())
            gy = sum(1 for c in ctrl.graveyard if c.is_creature())
            plan = ([0] if threat else []) + [2] * min(gy, 2) + [1, 1, 1]
            if not ctrl.creatures():
                plan = [i for i in plan if i != 1] + [0, 2]
            return plan[k]

        def pick(k):
            if k >= 3:
                return
            _choose_opt(game, ctrl, [(lbl, i) for i, (lbl, _f) in enumerate(modes)],
                        f"Confluence: modo {k + 1} de 3", lambda i: (modes[i][1](), pick(k + 1)),
                        bot_idx=bot_mode(k))
        pick(0)
    card.on_cast_resolve = eff
    card.target_spec = None
    card.modes = ()


# --------------------------------------------------------------------------- #
# INICIATIVA / MAZMORRAS
# --------------------------------------------------------------------------- #

@line("room abilities of dungeons you own trigger an additional time.")
def _hama_pashar(card, data, text, m):
    card.room_extra = True


@line("whenever this artifact becomes untapped, venture into the dungeon.")
def _immovable_rod(card, data, text, m):
    _chain(card, "untapped", lambda game, perm, **kw: game.venture(perm.controller))


@line("whenever you attack the player who has the initiative, create a treasure token.")
def _loot_dispute_attack(card, data, text, m):
    def cb(game, perm, **kw):
        if kw.get("attacker") is perm.controller and getattr(kw.get("defender"), "initiative", False):
            _cards().make_resource_token(game, perm.controller, "treasure")
    _chain(card, "player_attacks", cb)


@line("loud ruckus — whenever you complete a dungeon, create a 5/5 red dragon creature token with flying.")
def _loot_dispute_dragon(card, data, text, m):
    _chain(card, "dungeon_completed", lambda game, perm, **kw: _cards().make_token(
        game, perm.controller, "Dragon", 5, 5, kw=("flying",), subtypes=("Dragon",), colors=("R",)))


@line("whenever one or more creature cards are put into your graveyard from anywhere, venture into the dungeon. "
      "this ability triggers only once each turn.")
def _sefris_venture(card, data, text, m):
    def cb(game, perm, **kw):
        c = kw.get("card")
        if kw.get("player") is not perm.controller or c is None or not c.is_creature() \
                or perm.__dict__.get("_sefris_turn") == game.turn:
            return
        perm._sefris_turn = game.turn
        game.venture(perm.controller)
    _chain(card, "to_graveyard", cb)


@line("create undead — whenever you complete a dungeon, return target creature card from your graveyard to the "
      "battlefield.")
def _sefris_undead(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        pool = sorted([c for c in me.graveyard if c.is_creature()], key=lambda c: -(c.cost.cmc if c.cost else 0))

        def ret(c):
            if c in me.graveyard:
                me.graveyard.remove(c)
                game.move_to_battlefield(c, me)
        _cd()._b31_pick_card(game, me, pool, f"{perm.name}: criatura a devolver al campo", ret, allow_none=False)
    _chain(card, "dungeon_completed", cb)


# --------------------------------------------------------------------------- #
# CAMBIOS DE CONTROL
# --------------------------------------------------------------------------- #

def _steal_eot(game, ctrl, x):
    if _give_control(game, x, ctrl, temp=True):
        x.tapped = False
        _haste(x)


def _haste(x):
    x.temp_keywords = set(x.temp_keywords) | {"haste"}


@line("at the beginning of your upkeep, you may gain control of target permanent until end of turn. if you do, "
      "untap it and it gains haste until end of turn.")
def _dominus_fealty(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        pool = [x for o in game.opponents(me) for x in o.battlefield
                if game.can_target(me, x) and not x.card.is_land()]
        _choose(game, me, pool, f"{perm.name}: robá un permanente hasta el fin del turno",
                lambda x: _steal_eot(game, me, x), allow_none=True)
    _chain(card, "upkeep", cb)


@line("when this aura enters and at the beginning of your upkeep, gain control of enchanted permanent until end of "
      "turn. untap that permanent. it gains haste until end of turn.")
def _frenzied_fugue(card, data, text, m):
    def do(game, perm):
        h = getattr(perm, "enchanting", None)
        if isinstance(h, Permanent) and _on_bf(h):
            if h.controller is not perm.controller:
                _give_control(game, h, perm.controller, temp=True)
            h.tapped = False
            _haste(h)
    _chain_etb(card, lambda game, ctrl, perm: do(game, perm))
    _chain(card, "upkeep", lambda game, perm, **kw: do(game, perm))


@line("at the beginning of combat on your turn, if two or more players have lost the game, gain control of all "
      "goaded and/or suspected creatures until end of turn. untap them. they gain haste until end of turn.")
def _hot_pursuit(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        if sum(1 for p in game.players if p.lost) < 2:
            return
        for pl in game.players:
            for x in list(pl.battlefield):
                if x.is_creature() and (x.goaded or getattr(x, "suspected", False)):
                    if x.controller is not me:
                        _give_control(game, x, me, temp=True)
                    x.tapped = False
                    _haste(x)
    _chain(card, "begin_combat", cb)


@line("whenever you expend 6, gain control of up to one target artifact for as long as you control this creature.")
def _pyreswipe_hawk(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        pool = [x for o in game.opponents(me) for x in o.battlefield
                if "artifact" in x.card.types and game.can_target(me, x)]

        def take(x):
            old = x.controller
            if _give_control(game, x, me):
                perm.__dict__.setdefault("_hawk_stolen", []).append((x, old, me))
        _choose(game, me, pool, f"{perm.name}: ganá el control de un artefacto (o ninguno)", take,
                key=lambda x: (x.card.cost.cmc if x.card.cost else 0), allow_none=True)
    _chain(card, "expend6", cb)
    old = card.on_leave

    def leave(game, ctrl, perm, _o=old):
        if _o:
            _o(game, ctrl, perm)
        for x, back, _me in perm.__dict__.get("_hawk_stolen") or ():
            _reclaim(game, x, back)
        perm._hawk_stolen = []
    card.on_leave = leave


@line("whenever one or more villains you control deal combat damage to a player, gain control of target "
      "noncreature, nonland permanent that player controls until the end of your next turn. it gains \"this "
      "permanent can't be sacrificed\" until the end of your next turn.")
def _stilt_man(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        if not _cdmg_group(perm, kw, lambda s: s.controller is me and _sub(s, "Villain")):
            return
        d = kw["defender"]
        pool = [x for x in d.battlefield if not x.is_creature() and not x.card.is_land() and game.can_target(me, x)]

        def take(x):
            if _give_control(game, x, me):
                x._no_sac = True

                def undo(g, _x=x, _d=d):
                    _x._no_sac = False
                    _reclaim(g, _x, _d)
                _until_end_of_next_turn(game, me, undo)
        _choose(game, me, pool, f"{perm.name}: robá un permanente no criatura, no tierra", take)
    _chain(card, "cdmg_player", cb)


@line("gain control of each noncommander creature with mana value 3 or less.")
def _subjugate_hobbits(card, data, text, m):
    def eff(game, ctrl, targets):
        for pl in game.players:
            if pl is ctrl:
                continue
            for x in list(pl.battlefield):
                real = getattr(x.card, "_real", None) or x.card
                if x.is_creature() and game.commander_owner(real) is None and \
                        (x.card.cost.cmc if x.card.cost else 0) <= 3:
                    _give_control(game, x, ctrl)
    card.on_cast_resolve = eff
    card.target_spec = None


@line("whenever an opponent attacks with one or more creatures, if ~ is tapped, you may have that opponent gain "
      "control of ~ until end of combat. if you do, choose a player or planeswalker that opponent is attacking. ~ "
      "is attacking that player or planeswalker.")
def _tahngarth(card, data, text, m):
    def cb(game, perm, **kw):
        me, opp = perm.controller, kw.get("attacker")
        if opp is None or opp not in game.opponents(me) or not perm.tapped or not _on_bf(perm):
            return
        key = getattr(game, "_combat_seq", 0)
        if perm.__dict__.get("_tg_seq") == key:
            return
        perm._tg_seq = key
        defs = []
        for x in getattr(game, "_cur_declared", None) or []:
            if x.controller is opp and x.attacking is not None and x.attacking not in defs:
                defs.append(x.attacking)
        if not defs:
            return

        def go(d):
            if not _give_control(game, perm, opp):
                return
            perm.summoning_sick = False
            perm.attacking = d
            dec = getattr(game, "_cur_declared", None)
            if dec is not None and perm not in dec:
                dec.append(perm)
            game.log(f"{perm.name} ataca a {d.name} para {opp.name}")
            game.__dict__.setdefault("end_of_combat_fx", []).append(lambda g: _reclaim(g, perm, me))

        others = [d for d in defs if (d if isinstance(d, Player) else d.controller) is not me]
        if _hu(game, me):
            _may(game, me, f"{perm.name}: ¿{opp.name} gana su control hasta el fin del combate?",
                 lambda: _choose_opt(game, me, [(d.name, d) for d in defs], f"{perm.name}: ¿a quién ataca?", go))
            return
        if others:                        # bot: solo si ataca a otro (no a mí)
            go(min(others, key=lambda d: getattr(d, "life", 99)))
    _chain(card, "player_attacks", cb)


@line("whenever an opponent taps an artifact for mana, gain control of that artifact until the end of your next turn.")
def _treasure_nabber(card, data, text, m):
    def cb(game, perm, **kw):
        me, who, x = perm.controller, kw.get("player"), kw.get("subject")
        if who not in game.opponents(me) or x is None or "artifact" not in x.card.types:
            return

        def take(g):
            if _give_control(g, x, me):
                _until_end_of_next_turn(g, me, lambda gg, _x=x, _w=who: _reclaim(gg, _x, _w))
        _push(game, me, take, perm, perm.name)
    _chain(card, "tapped_for_mana", cb)


# --------------------------------------------------------------------------- #
# COSTES: reducciones e impuestos
# --------------------------------------------------------------------------- #

def _mv(c):
    return c.cost.cmc if getattr(c, "cost", None) else 0


def _pips_of(c):
    return {x for pp in (getattr(getattr(c, "cost", None), "pips", None) or ()) for x in str(pp).upper()
            if x in "WUBRG"}


def _subs(c):
    return {s.lower() for s in getattr(c, "subtypes", ())}


def _disc(card, amt, filt, wp=False):
    """spell_discount (monto fijo o callable(game, jugador, hechizo, fuente)) con filtro."""
    f = (lambda c, pl, g, _f=filt: _f(c, pl, g)) if wp else (lambda c, _f=filt: _f(c))
    if wp:
        f._wp = True
    old = getattr(card, "spell_discount", None)
    if old:
        oa, of = old

        def both_amt(g, pl, c, pm, _oa=oa, _of=of, _na=amt, _nf=f):
            tot = 0
            okf = (_of(c, pl, g) if getattr(_of, "_wp", False) else _of(c, pm) if getattr(_of, "_pm", False)
                   else _of(c)) if callable(_of) else False
            if okf:
                tot += _oa(g, pl, c, pm) if callable(_oa) else _oa
            if (_nf(c, pl, g) if wp else _nf(c)):
                tot += _na(g, pl, c, pm) if callable(_na) else _na
            return tot
        card.spell_discount = (both_amt, (lambda c, pl, g: True))
        card.spell_discount[1]._wp = True
        return
    card.spell_discount = (amt, f)


def _self_red(card, fn):
    """'This spell costs {N} less to cast for each …' (fn(game, jugador) -> N)."""
    _chain_attr(card, "cost_reduction_fn", fn, _sum2)


@line("dualcast — the second spell you cast each turn costs {2} less to cast.")
def _alisaie(card, data, text, m):
    _disc(card, 2, lambda c, pl, g: getattr(pl, "spells_cast_turn", 0) == 1, wp=True)


@line("each spell you cast that's a demon, horror, or nightmare costs {1} less to cast.")
def _cellarspawn_disc(card, data, text, m):
    _disc(card, 1, lambda c: bool(_subs(c) & {"demon", "horror", "nightmare"}))


@line("whenever you cast a spell, if the amount of mana spent to cast it was less than its mana value, target "
      "opponent loses life equal to the difference.")
def _cellarspawn_drain(card, data, text, m):
    def cb(game, perm, **kw):
        c = kw.get("card")
        if c is None:
            return
        printed = c.__dict__.get("_mc_printed", c.cost)
        mv = printed.cmc if printed is not None else 0
        spent = getattr(c, "_mana_spent", mv)
        d = mv - spent
        if d <= 0:
            return
        me = perm.controller
        opps = [o for o in game.opponents(me) if not o.lost and not o.has_hexproof()]
        if not opps:
            return

        def hit(o):
            o.life -= d
            game.log(f"{perm.name}: {o.name} pierde {d} de vida")
        _choose_opt(game, me, [(o.name, o) for o in opps], f"{perm.name}: ¿qué rival pierde {d}?", hit,
                    bot_idx=opps.index(min(opps, key=lambda o: o.life)))
    _chain(card, "cast", cb)


@line("instant and sorcery spells cost {2} less to cast.")
def _arcane_melee(card, data, text, m):
    card.spell_tax = ((lambda g, src, pl, c: -2 if {"instant", "sorcery"} & c.types else 0), "any", "all")


@line("each enchantment card in your hand has miracle. its miracle cost is equal to its mana cost reduced by {4}.")
def _aminatou(card, data, text, m):
    def grant(game, src, p, c):
        if "enchantment" not in c.types or c.cost is None:
            return None
        return Cost(generic=max(0, c.cost.generic - 4), pips=c.cost.pips)
    card.miracle_grant = grant


@line("goblin spells and rogue spells you cast cost {1} less to cast.")
def _frogtosser(card, data, text, m):
    _disc(card, 1, lambda c: bool(_subs(c) & {"goblin", "rogue"}))


@line("merfolk spells and wizard spells you cast cost {1} less to cast.")
def _stonybrook(card, data, text, m):
    _disc(card, 1, lambda c: bool(_subs(c) & {"merfolk", "wizard"}))


@line("blue spells and red spells you cast cost {1} less to cast.")
def _nightscape(card, data, text, m):
    _disc(card, 1, lambda c: bool(_pips_of(c) & {"U", "R"}))


@line("as this artifact enters, choose two colors.")
def _seal_choose(card, data, text, m):
    def etb(game, ctrl, perm):
        tally = {}
        for c in list(ctrl.hand) + list(ctrl.library):
            for x in _pips_of(c):
                tally[x] = tally.get(x, 0) + 1
        order = sorted("WUBRG", key=lambda x: -tally.get(x, 0))
        chosen = []

        def pick(col):
            chosen.append(col)
            if len(chosen) < 2:
                _cd()._human_pick_color(game, ctrl, f"{perm.name}: elegí el segundo color", pick,
                                        exclude=tuple(chosen), suggest=[x for x in order if x not in chosen][0])
            else:
                perm.chosen_colors = tuple(chosen)
                game.log(f"{perm.name}: colores elegidos {chosen[0]} y {chosen[1]}")
        _cd()._human_pick_color(game, ctrl, f"{perm.name}: elegí el primer color", pick, suggest=order[0])
    _chain_etb(card, etb)


@line("each spell you cast costs {1} less to cast for each of the chosen colors it is.")
def _seal_disc(card, data, text, m):
    def amt(g, pl, c, pm):
        return len(_pips_of(c) & set(getattr(pm, "chosen_colors", ()) or ()))
    _disc(card, amt, lambda c: True)


@line("spells of the chosen type you cast cost {w}{u}{b}{r}{g} less to cast. this effect reduces only the amount "
      "of colored mana you pay.")
def _morophon(card, data, text, m):
    def pd(game, src, pl, c):
        ct = getattr(src, "chosen_type", None)
        if not ct or (ct.lower() not in _subs(c) and not getattr(c, "changeling", False)):
            return ()
        return ("W", "U", "B", "R", "G")
    card.spell_pip_discount = pd


@line("creature spells you cast cost {x} less to cast, where x is the amount of life you gained this turn.")
def _ezzaroot(card, data, text, m):
    def amt(g, pl, c, pm):
        ga = getattr(pl, "gained_amt", None)
        return ga[1] if ga and ga[0] == g.turn else 0
    _disc(card, amt, lambda c: c.is_creature())


@line("spells you cast but don't own cost {1} less to cast.")
def _gonti_disc(card, data, text, m):
    _disc(card, 1, lambda c, pl, g: c.__dict__.get("_owner_pl") not in (None, pl), wp=True)


@line("whenever one or more creatures you control deal combat damage to a player, look at the top card of that "
      "player's library, then exile it face down. you may play that card for as long as it remains exiled, and "
      "mana of any type can be spent to cast that spell.")
def _gonti_steal(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        if not _cdmg_group(perm, kw, lambda s: s.controller is me):
            return
        d = kw["defender"]
        if not d.library:
            return
        c = d.library.pop()
        c._owner_pl = d
        c._ep_owner = d
        c._ep_until = None
        c._any_mana = True
        me.exile_play.append(c)
        game.log(f"{me.name} exilia boca abajo la carta de arriba de {d.name} ({perm.name})")
    _chain(card, "cdmg_player", cb)


@line("the first face-down creature spell you cast each turn costs {3} less to cast.")
def _kadena(card, data, text, m):
    _disc(card, 3, lambda c, pl, g: "face_down" in getattr(c, "tags", ()) and
          (pl.__dict__.get("_fd_cast") or (None, 0))[0] != g.turn, wp=True)

    def cb(game, perm, **kw):
        c = kw.get("card")
        if c is not None and "face_down" in getattr(c, "tags", ()):
            perm.controller._fd_cast = (game.turn, 1)
    _chain(card, "cast", cb)


@line("face-down creature spells you cast cost {1} less to cast.")
def _obscuring_aether(card, data, text, m):
    _disc(card, 1, lambda c: "face_down" in getattr(c, "tags", ()))


def _tmod(card, fn):
    _chain_attr(card, "cost_mod_target", fn, _sum2)


def _amod(card, fn):
    _chain_attr(card, "ability_cost_mod", fn, _sum2)


@line("spells you cast that target a creature cost {2} less to cast.")
def _killian_ink(card, data, text, m):
    _tmod(card, lambda g, src, pl, c, tg: -2 if pl is src.controller and any(
        isinstance(t, Permanent) and t.is_creature() for t in tg) else 0)


@line("spells you cast that target this creature cost {2} less to cast.")
def _elderwood(card, data, text, m):
    _tmod(card, lambda g, src, pl, c, tg: -2 if pl is src.controller and src in tg else 0)


@line("spells your opponents cast that target ~ cost {2} more to cast.")
def _syr_elenora(card, data, text, m):
    _tmod(card, lambda g, src, pl, c, tg: 2 if pl in g.opponents(src.controller) and src in tg else 0)


@line("spells your opponents cast that target a merfolk you control cost {2} more to cast.")
def _kopala_spells(card, data, text, m):
    _tmod(card, lambda g, src, pl, c, tg: 2 if pl in g.opponents(src.controller) and any(
        isinstance(t, Permanent) and t.controller is src.controller and t.has_subtype("Merfolk") for t in tg) else 0)


@line("abilities your opponents activate that target a merfolk you control cost {2} more to activate.")
def _kopala_abils(card, data, text, m):
    _amod(card, lambda g, src, who, pm, ab, tg: 2 if who in g.opponents(src.controller) and any(
        isinstance(t, Permanent) and t.controller is src.controller and t.has_subtype("Merfolk") for t in tg) else 0)


def _is_equip(ab):
    return str(ab.get("label", "")).startswith("Equipar") or bool(ab.get("equip"))


@line("equip abilities you activate that target this creature cost {2} less to activate.")
def _helitrooper(card, data, text, m):
    _amod(card, lambda g, src, who, pm, ab, tg: -2 if who is src.controller and _is_equip(ab)
          and src in tg else 0)


@line("equip abilities you activate that target enchanted creature cost {3} less to activate.")
def _strong_back_equip(card, data, text, m):
    _amod(card, lambda g, src, who, pm, ab, tg: -3 if who is src.controller and _is_equip(ab)
          and getattr(src, "enchanting", None) is not None and getattr(src, "enchanting", None) in tg else 0)


@line("aura spells you cast that target enchanted creature cost {3} less to cast.")
def _strong_back_aura(card, data, text, m):
    # el motor anexa las auras al resolver: el descuento fija ese objetivo (el huésped de Strong Back)
    def ok(c, pl, g):
        if "aura" not in _subs(c) or c is card:
            return False
        return any(getattr(x.card, "spell_discount", None) is not None and getattr(x, "enchanting", None)
                   is not None and x.card is not c and _sb_host(x) for x in pl.battlefield)

    def amt(g, pl, c, pm):
        h = _sb_host(pm)
        if h is None:
            return 0
        c._aura_host_pref = h
        return 3
    _disc(card, amt, ok, wp=True)


def _sb_host(pm):
    h = getattr(pm, "enchanting", None)
    return h if isinstance(h, Permanent) and _on_bf(h) and h.controller is pm.controller else None


@line("during your turn, spells your opponents cast cost {1} more to cast and abilities your opponents activate "
      "cost {1} more to activate unless they're mana abilities.")
def _tithe_taker(card, data, text, m):
    card.spell_tax = ((lambda g, src, pl, c: 1 if g.ap() is src.controller else 0), "any", "opponents")
    _amod(card, lambda g, src, who, pm, ab, tg: 1 if g.ap() is src.controller and who in g.opponents(
        src.controller) and not ab.get("mana_ab") else 0)


@line("activated abilities of foods you control cost {1} less to activate.")
def _sam(card, data, text, m):
    _amod(card, lambda g, src, who, pm, ab, tg: -1 if pm.controller is src.controller and pm.has_subtype("Food")
          else 0)


def _first_each_turn(card, cond, amount, key, my_turn=False):
    """'The first activated ability … each turn costs {N} less' (Tezzeret, Hojo)."""
    def mod(g, src, who, pm, ab, tg):
        if who is not src.controller or src.__dict__.get(key) == g.turn or (my_turn and g.ap() is not who):
            return 0
        return -amount if cond(g, src, who, pm, ab, tg) else 0

    def paid(g, src, who, pm, ab):
        src.__dict__[key] = g.turn
    _amod(card, mod)
    _chain_attr(card, "ability_cost_paid", paid, lambda a, b: (lambda *x: (a(*x), b(*x))))


@line("the first activated ability of an artifact you activate each turn costs {2} less to activate.")
def _tezzeret(card, data, text, m):
    _first_each_turn(card, lambda g, src, who, pm, ab, tg: "artifact" in pm.card.types, 2, "_tz_used")


@line("the first activated ability you activate during your turn that targets a creature you control costs {2} "
      "less to activate.")
def _hojo(card, data, text, m):
    _first_each_turn(card, lambda g, src, who, pm, ab, tg: any(
        isinstance(t, Permanent) and t.is_creature() and t.controller is who for t in tg), 2, "_hojo_used",
        my_turn=True)


@line("boast abilities you activate cost {1} less to activate for each dragon you control.")
def _dragonkin(card, data, text, m):
    _amod(card, lambda g, src, who, pm, ab, tg: -sum(1 for x in who.battlefield if x.is_creature()
                                                      and x.has_subtype("Dragon"))
          if who is src.controller and ab.get("boast") else 0)


def _smod(card, fn):
    def comb(a, b):
        return lambda g, s, p, c, k, cost: b(g, s, p, c, k, a(g, s, p, c, k, cost) or cost)
    _chain_attr(card, "special_cost_mod", fn, comb)


def _less(cost, n):
    return Cost(generic=max(0, cost.generic - n), pips=cost.pips)


@line("cycling abilities you activate cost {2} less to activate.")
def _fluctuator(card, data, text, m):
    _smod(card, lambda g, s, p, c, k, cost: _less(cost, 2) if k == "cycling" else cost)


@line("you may pay {0} rather than pay the cycling cost of the first card you cycle each turn.")
def _gavi(card, data, text, m):
    def mod(g, s, p, c, k, cost):
        cy = getattr(p, "_cycles", None)
        if k == "cycling" and not (cy and cy[0] == g.turn and cy[1] > 0):
            return Cost(0, ())
        return cost
    _smod(card, mod)


@line("plotting cards from your hand costs {2} less.")
def _doc_aurlock(card, data, text, m):
    _smod(card, lambda g, s, p, c, k, cost: _less(cost, 2) if k == "plot" else cost)


@line("the first card you foretell each turn costs {0} to foretell.")
def _ranar(card, data, text, m):
    _smod(card, lambda g, s, p, c, k, cost: Cost(0, ()) if k == "foretell"
          and s.__dict__.get("_ranar_turn") != g.turn else cost)

    def paid(g, s, p, c, k):
        if k == "foretell":
            s._ranar_turn = g.turn
    card.special_cost_paid = paid


def _cmdr_casts(p):
    return sum(getattr(p, "cmdr_taxes", [0])) // 2


@line("each creature spell you cast with mana value 4 or greater has blitz. the blitz cost is equal to its mana cost.")
def _henzie_grant(card, data, text, m):
    card.blitz_grant = lambda g, s, p, c: c.cost if c.is_creature() and _mv(c) >= 4 else None


@line("blitz costs you pay cost {1} less for each time you've cast your commander from the command zone this game.")
def _henzie_red(card, data, text, m):
    _smod(card, lambda g, s, p, c, k, cost: _less(cost, _cmdr_casts(p)) if k == "blitz" else cost)


@line("your commander costs {1} less to cast for each time it's been cast from the command zone this game.")
def _myth_unbound(card, data, text, m):
    _disc(card, lambda g, pl, c, pm: pl.tax_for(c) // 2 if pl.is_commander(c) else 0,
          lambda c, pl, g: pl.is_commander(c), wp=True)


def _first_x_spell(pl, g):
    xs = getattr(pl, "_x_spells", None)
    return not (xs and xs[0] == g.turn and xs[1] > 0)


@line("the first spell you cast with {x} in its mana cost each turn costs {1} less to cast for each +1/+1 counter "
      "on ~.")
def _zimone_disc(card, data, text, m):
    _disc(card, lambda g, pl, c, pm: pm.counters.get("+1/+1", 0),
          lambda c, pl, g: getattr(c, "x_spell", False) and _first_x_spell(pl, g), wp=True)


def _on_first_x(card, fn):
    def cb(game, perm, **kw):
        c = kw.get("card")
        if c is not None and getattr(c, "x_spell", False) and getattr(c, "_x_nth", 0) == 1:
            fn(game, perm, c)
    _chain(card, "cast", cb)


@line("whenever you cast your first spell with {x} in its mana cost each turn, put two +1/+1 counters on ~.")
def _zimone_ctr(card, data, text, m):
    _on_first_x(card, lambda g, perm, c: g.add_counters(perm, "+1/+1", 2) if _on_bf(perm) else None)


@line("whenever you cast your first spell with {x} in its mana cost each turn, put x +1/+1 counters on ~.")
def _nev(card, data, text, m):
    _on_first_x(card, lambda g, perm, c: g.add_counters(perm, "+1/+1", int(getattr(c, "_cast_x", 0) or 0))
                if _on_bf(perm) and getattr(c, "_cast_x", 0) else None)


@line("whenever you cast your first spell with {x} in its mana cost each turn, you may copy it. you may choose new "
      "targets for the copy.")
def _owlin(card, data, text, m):
    def do(g, perm, c):
        obj = next((o for o in reversed(g.stack) if getattr(o, "source", None) is c
                    and str(getattr(o, "label", "")).startswith("spell:")), None)
        if obj is not None:
            _may(g, perm.controller, f"{perm.name}: ¿copiar {c.name}?",
                 lambda: g.copy_spell_on_stack(obj, controller=perm.controller))
    _on_first_x(card, do)


@line("whenever you cast a permanent spell with a mana cost that contains {x}, double the value of x.")
def _unbound_flourishing(card, data, text, m):
    def xm(g, src, pl, c, x):
        if pl is not src.controller or not (c.types & {"creature", "artifact", "enchantment", "planeswalker",
                                                         "land", "battle"}):
            return x
        g.log(f"{src.name}: X se duplica ({x} → {x * 2})")
        return x * 2
    card.x_mod = xm


@line("this spell costs {1} less to cast for each {e} you've paid or lost this turn.")
def _blaster_hulk_red(card, data, text, m):
    _self_red(card, lambda g, p: (p.__dict__.get("_energy_lost") or (None, 0))[1]
              if (p.__dict__.get("_energy_lost") or (None,))[0] == g.turn else 0)


@line("this spell costs {x} less to cast, where x is the greatest number of artifacts an opponent controls.")
def _cavern_hoard(card, data, text, m):
    _self_red(card, lambda g, p: max((sum(1 for x in o.battlefield if "artifact" in x.card.types)
                                      for o in g.opponents(p) if not o.lost), default=0))


@line("this spell costs {2} less to cast for each different mana value among instant and sorcery cards in your "
      "graveyard.")
def _eris(card, data, text, m):
    _self_red(card, lambda g, p: 2 * len({_mv(c) for c in p.graveyard if {"instant", "sorcery"} & c.types}))


@line("this spell costs {1} less to cast for each 1 life you gained this turn.")
def _licia(card, data, text, m):
    _self_red(card, lambda g, p: (getattr(p, "gained_amt", None) or (None, 0))[1]
              if (getattr(p, "gained_amt", None) or (None,))[0] == g.turn else 0)


@line("this spell costs {1} less to cast for each counter among players and permanents.")
def _megasloth(card, data, text, m):
    def n(g, p):
        tot = sum(v for pl in g.players for x in pl.battlefield for v in x.counters.values() if v > 0)
        for pl in g.players:
            if not pl.lost:
                tot += max(0, pl.poison) + max(0, getattr(pl, "energy", 0)) + max(0, getattr(pl, "rad", 0)) + \
                    max(0, getattr(pl, "experience", 0) or 0)
        return tot
    _self_red(card, n)


@line("this spell costs {x} less to cast, where x is the total mana value of noncreature enchantments you control.")
def _nyxborn(card, data, text, m):
    _self_red(card, lambda g, p: sum(_mv(x.card) for x in p.battlefield
                                     if "enchantment" in x.card.types and not x.is_creature()))


@line("this spell costs {1} less to cast for each different mana value among cards in your graveyard.")
def _oskar_red(card, data, text, m):
    _self_red(card, lambda g, p: len({_mv(c) for c in p.graveyard}))


def _attacking_you(g, p):
    return sum(1 for o in g.players for x in o.battlefield if x.attacking is not None and (
        x.attacking is p or getattr(x.attacking, "controller", None) is p))


@line("this spell costs {1} less to cast for each creature attacking you.")
def _sentry_red(card, data, text, m):
    _self_red(card, lambda g, p: _attacking_you(g, p))


@line("when this creature enters, you get {e} for each creature attacking you.")
def _sentry_energy(card, data, text, m):
    def etb(game, ctrl, perm):
        n = _attacking_you(game, ctrl)
        ctrl.energy = getattr(ctrl, "energy", 0) + n
        game.log(f"{ctrl.name} obtiene {n} de energía")
    _chain_etb(card, etb)


@line("this spell costs {1} less to cast for each modified creature you control.")
def _skyscraper(card, data, text, m):
    def modified(g, pm, p):
        if any(v > 0 for v in pm.counters.values()):
            return True
        return any(getattr(x, "enchanting", None) is pm and (
            "equipment" in _subs(x.card) or ("aura" in _subs(x.card) and x.controller is p))
            for pl in g.players for x in pl.battlefield)
    _self_red(card, lambda g, p: sum(1 for x in p.creatures() if modified(g, x, p)))


@line("dynastic command node — as long as you control your commander, activated abilities of cards in your graveyard "
      "cost {2} less to activate. this effect can't reduce the mana in that ability's activation cost to less than "
      "one mana.")
def _convergence(card, data, text, m):
    def mod(g, src, p, c, ab, cost):
        if p is not src.controller or not any(p.is_commander(getattr(x.card, "_real", None) or x.card)
                                              for x in p.battlefield):
            return cost
        total = cost.generic + len(cost.pips)
        if total <= 1:
            return cost
        return Cost(generic=max(0, cost.generic - min(2, total - 1)), pips=cost.pips)
    card.gy_ability_cost_mod = mod


@line("{4}{b}{b}: return this card from your graveyard to the battlefield with a +1/+1 counter on it. this ability "
      "costs {4} less to activate if an opponent controls four or more nonbasic lands.")
def _razorlash(card, data, text, m):
    def eff(g, p, c):
        if c in p.graveyard:
            p.graveyard.remove(c)
            pm = g.move_to_battlefield(c, p)
            if pm is not None:
                g.add_counters(pm, "+1/+1", 1)
            g.log(f"{c.name} vuelve del cementerio con un contador +1/+1")

    def cost_fn(g, p, c):
        cheap = any(sum(1 for x in o.battlefield if x.card.is_land() and "basic" not in x.card.supertypes) >= 4
                    for o in g.opponents(p))
        return parse_cost("BB") if cheap else parse_cost("4BB")
    card.gy_abilities = tuple(getattr(card, "gy_abilities", ()) or ()) + (
        {"cost": parse_cost("4BB"), "cost_fn": cost_fn, "label": "Volver al campo con +1/+1", "effect": eff,
         "exile_self": False},)


# --------------------------------------------------------------------------- #
# COSTES ADICIONALES / OPCIONALES
# --------------------------------------------------------------------------- #

def _opt(card, fn):
    old = getattr(card, "opt_cost", None)
    if old is None:
        card.opt_cost = fn
        return

    def both(g, p, c, cost, _a=old, _b=fn):
        ra = _a(g, p, c, cost)
        if ra is None:
            return None
        cost2 = Cost(generic=max(0, cost.generic + ra[0]), pips=cost.pips)
        rb = _b(g, p, c, cost2)
        if rb is None:
            return None
        pfs = [f for f in (ra[1], rb[1]) if f is not None]
        return ra[0] + rb[0], (lambda: [f() for f in pfs])
    card.opt_cost = both


def _reveal_colorless(key):
    def oc(g, p, c, cost):
        pool = [x for x in p.hand if x is not c and x.is_creature() and not _pips_of(x)
                and not (set(getattr(x, "color_id", ()) or ()) & set("WUBRG") and x.cost is None)]
        if not pool:
            return None
        best = max(pool, key=key)

        def pay():
            c._revealed = best
            g.log(f"{p.name} revela {best.name}")
        return 0, pay
    return oc


@line("as an additional cost to cast this spell, reveal a colorless creature card from your hand.")
def _reveal_colorless_cost(card, data, text, m):
    # Calamity compara valor de maná; Titan's Presence, fuerza: se revela el mejor para ese uso
    by_power = "power" in (data.get("oracle_text") or "").lower()
    _opt(card, _reveal_colorless((lambda x: x.power or 0) if by_power else _mv))


@line("exile each creature and planeswalker with mana value less than the revealed card's mana value.")
def _calamity(card, data, text, m):
    def eff(game, ctrl, targets):
        rv = getattr(card, "_revealed", None)
        n = _mv(rv) if rv is not None else 0
        for pl in game.players:
            for x in list(pl.battlefield):
                if (x.is_creature() or x.is_planeswalker()) and _mv(x.card) < n:
                    game.exile_permanent(x, card.name)
        game.sba()
    card.on_cast_resolve = eff
    card.target_spec = None


@line("exile target creature if its power is less than or equal to the revealed card's power.")
def _titans_presence(card, data, text, m):
    def eff(game, ctrl, targets):
        rv = getattr(card, "_revealed", None)
        n = (rv.power or 0) if rv is not None else -1
        for t in list(targets or []):
            if isinstance(t, Permanent) and _on_bf(t) and t.is_creature() and t.power <= n:
                game.exile_permanent(t, card.name)
        game.sba()
    card.on_cast_resolve = eff
    card.target_spec = card.target_spec or "opp_creature"


@line("as an additional cost to cast creature spells, you may pay any amount of mana. if you do, that creature "
      "enters with that many additional +1/+1 counters on it.")
def _chorus(card, data, text, m):
    def soc(g, src, p, c, cost):
        if p is not src.controller or not c.is_creature():
            return 0, None
        spare = p.available_mana() - cost.cmc
        if spare <= 0:
            return 0, None
        # bot: vuelca el maná sobrante si no le queda otro hechizo jugable en la mano
        others = [x for x in p.hand if x is not c and not x.is_land() and x.cost is not None
                  and x.cost.cmc <= spare]
        n = 0 if others else spare
        if not n:
            return 0, None

        def pay(_n=n):
            c._etb_extra_counters = {"+1/+1": _n}
            g.log(f"{p.name} paga {{{_n}}} extra: {c.name} entrará con {_n} contador(es) +1/+1")
        return n, pay
    card.spell_opt_cost = soc


def _sac_x_cost(kind_word):
    def oc(g, p, c, cost):
        mine = sorted([x for x in p.creatures() if not p.is_commander(getattr(x.card, "_real", None) or x.card)],
                      key=lambda x: (not x.is_token, x.power + x.toughness))
        if kind_word == "creatures":
            theirs = sorted([x for o in g.opponents(p) for x in o.creatures() if g.can_target(p, x)],
                            key=lambda x: -(x.power + x.toughness))
        else:
            theirs = sorted([x for o in g.opponents(p) for x in o.battlefield
                             if not x.card.is_land() and g.can_target(p, x)], key=lambda x: -_mv(x.card))
        # bot: canjea sus criaturas más chicas por amenazas rivales más grandes
        val = (lambda x: (x.power + x.toughness) if x.is_creature() else _mv(x.card) * 2)
        n = 0
        while n < len(mine) and n < len(theirs) and val(theirs[n]) > (mine[n].power + mine[n].toughness):
            n += 1
        if n == 0:
            return None
        victims = mine[:n]

        def pay():
            c._sac_x = n
            for v in victims:
                if _on_bf(v):
                    g.to_graveyard(v, "coste: sacrificio")
            g.log(f"{p.name} sacrifica {n} criatura(s) (X = {n})")
        return 0, pay
    return oc


@line("as an additional cost to cast this spell, sacrifice x creatures.")
def _sacrifice_x(card, data, text, m):
    low = (data.get("oracle_text") or "").lower()
    kind = "nonland permanents" if "nonland permanents" in low else "creatures"
    _opt(card, _sac_x_cost(kind))

    def eff(game, ctrl, targets):
        n = int(getattr(card, "_sac_x", 0) or 0)
        if kind == "creatures":
            pool = [x for o in game.opponents(ctrl) for x in o.creatures() if game.can_target(ctrl, x)]
        else:
            pool = [x for o in game.opponents(ctrl) for x in o.battlefield
                    if not x.card.is_land() and game.can_target(ctrl, x)]
        chosen = [t for t in (targets or []) if t in pool][:n]

        def finish():
            for t in chosen:
                if _on_bf(t):
                    game.destroy(t, card.name)
            game.sba()

        def pick_more():
            rest = [x for x in pool if x not in chosen and _on_bf(x)]
            if len(chosen) >= n or not rest:
                finish()
                return
            _choose(game, ctrl, rest, f"{card.name}: objetivo {len(chosen) + 1} de {n}",
                    lambda x: (chosen.append(x), pick_more()))
        pick_more()
    card.on_cast_resolve = eff
    card.target_spec = None


@line("as an additional cost to cast this spell, you may exile any number of creature cards from your graveyard. "
      "this spell costs {2} less to cast for each card exiled this way.")
def _gorex_cost(card, data, text, m):
    def oc(g, p, c, cost):
        pool = sorted([x for x in p.graveyard if x.is_creature() and x is not c], key=_mv)
        n = min(len(pool), (cost.generic + 1) // 2)
        if n <= 0:
            return 0, None
        chosen = pool[:n]

        def pay():
            ex = []
            for x in chosen:
                if x in p.graveyard:
                    p.graveyard.remove(x)
                    p.exile.append(x)
                    ex.append((x, p))
            c._gorex_exiled = ex
            g.log(f"{p.name} exilia {len(ex)} criatura(s) del cementerio ({c.name})")
        return -2 * n, pay
    _opt(card, oc)

    def etb(game, ctrl, perm):
        perm._exiled_with = list(getattr(perm, "_exiled_with", None) or []) + list(
            card.__dict__.pop("_gorex_exiled", None) or [])
    _chain_etb(card, etb)


@line("whenever ~ attacks or dies, choose a card at random exiled with ~ and put that card into its owner's hand.")
def _gorex_return(card, data, text, m):
    def go(game, perm, **kw):
        ex = [(c, o) for c, o in (getattr(perm, "_exiled_with", None) or []) if c in o.exile]
        if not ex:
            return
        c, o = game.rng.choice(ex)
        o.exile.remove(c)
        o.hand.append(c)
        perm._exiled_with = [(x, y) for x, y in ex if x is not c]
        game.log(f"{perm.name}: {c.name} vuelve a la mano de {o.name}")
    _chain(card, "attacks", go)
    _chain(card, "death", lambda game, perm, **kw: go(game, perm) if kw.get("subject") is perm
           or kw.get("self_death") else None)


@line("frenzied metabolism — as an additional cost to cast this spell, you may remove any number of +1/+1 counters "
      "from among creatures you control. this spell costs {2} less to cast for each counter removed this way.")
def _bio_titan(card, data, text, m):
    def oc(g, p, c, cost):
        have = sum(x.counters.get("+1/+1", 0) for x in p.creatures())
        need = (cost.generic + 1) // 2
        if have <= 0 or need <= 0:
            return 0, None
        # bot: solo lo necesario para poder lanzarla (o lo máximo útil)
        n = 0
        while n < min(have, need) and not p.can_pay(Cost(generic=max(0, cost.generic - 2 * n), pips=cost.pips)):
            n += 1
        if n == 0 or not p.can_pay(Cost(generic=max(0, cost.generic - 2 * n), pips=cost.pips)):
            return 0, None

        def pay(_n=n):
            left = _n
            for x in sorted(p.creatures(), key=lambda x: -x.counters.get("+1/+1", 0)):
                k = min(left, x.counters.get("+1/+1", 0))
                x.counters["+1/+1"] = x.counters.get("+1/+1", 0) - k
                left -= k
                if left <= 0:
                    break
            g.log(f"{p.name} quita {_n} contador(es) +1/+1 ({c.name})")
        return -2 * n, pay
    _opt(card, oc)


@line("as an additional cost to cast this spell, discard a land card.")
def _magmatic_insight(card, data, text, m):
    def oc(g, p, c, cost):
        lands = [x for x in p.hand if x is not c and x.is_land()]
        if not lands:
            return None

        def pay():
            x = lands[0]
            if x in p.hand:
                p.hand.remove(x)
                g.discard_card(p, x)
        return 0, pay
    _opt(card, oc)


@line("as an additional cost to cast this spell, you may sacrifice one or more creatures. when you do, copy this "
      "spell for each creature sacrificed this way.")
def _plumb(card, data, text, m):
    def oc(g, p, c, cost):
        pool = [x for x in p.creatures() if x.is_token and x.power <= 1
                and not p.is_commander(getattr(x.card, "_real", None) or x.card)]
        n = min(len(pool), max(0, (p.life - 10) // 2))
        if n <= 0:
            return 0, None

        def pay():
            k = 0
            for v in pool[:n]:
                if _on_bf(v):
                    g.to_graveyard(v, "coste: sacrificio")
                    k += 1
            c._fx_copies = k
            g.log(f"{p.name} sacrifica {k} criatura(s): {k} copia(s) de {c.name}")
        return 0, pay
    _opt(card, oc)


@line("if the {1}{b} cost was paid, an opponent draws a card.")
def _baleful(card, data, text, m):
    old = card.on_cast_resolve

    def eff(game, ctrl, targets, _o=old):
        if _o:
            _o(game, ctrl, targets)
        if getattr(card, "_alt_paid", None) is None:
            return
        opps = [o for o in game.opponents(ctrl) if not o.lost]
        if opps:
            _choose_opt(game, ctrl, [(o.name, o) for o in opps], f"{card.name}: ¿qué rival roba?",
                        lambda o: o.draw(1, game), bot_idx=opps.index(min(opps, key=lambda o: o.life)))
    card.on_cast_resolve = eff


@line("when you cast this spell, remove all counters from up to one target permanent or opponent. the next spell "
      "you cast this turn costs {1} less to cast for each counter removed this way.")
def _mutated_cultist(card, data, text, m):
    def ct(game, ctrl):
        perms = [x for pl in game.players for x in pl.battlefield if any(v > 0 for v in x.counters.values())
                 and game.can_target(ctrl, x)]
        opps = [o for o in game.opponents(ctrl) if not o.lost and (o.poison or getattr(o, "energy", 0)
                                                                   or getattr(o, "rad", 0))]

        def count(x):
            if isinstance(x, Player):
                return x.poison + getattr(x, "energy", 0) + getattr(x, "rad", 0)
            return sum(v for v in x.counters.values() if v > 0)

        def do(x):
            n = count(x)
            if isinstance(x, Player):
                x.poison, x.energy, x.rad = 0, 0, 0
            else:
                x.counters = {k: v for k, v in x.counters.items() if v <= 0}
            ctrl._cultist = (game.turn, n, getattr(ctrl, "spells_cast_turn", 0))
            hooks = ctrl.__dict__.setdefault("cost_red_hooks", [])
            if _cultist_disc not in hooks:
                hooks.append(_cultist_disc)
            game.log(f"{card.name}: se quitan {n} contador(es) de {x.name}")
        # bot: los contadores que más le sirven al rival (+1/+1 rivales, lealtad), o los -1/-1 propios
        good = [x for x in perms if x.controller is not ctrl] + opps
        if not good:
            return
        _choose(game, ctrl, good, f"{card.name}: quitá todos los contadores de…", do,
                key=lambda x: count(x), allow_none=True)
    card.cast_trigger = ct


def _cultist_disc(g, pl, c):
    """El PRÓXIMO hechizo de este turno (aún no contado en spells_cast_turn al calcular su coste)."""
    cu = getattr(pl, "_cultist", None)
    return cu[1] if cu and cu[0] == g.turn and getattr(pl, "spells_cast_turn", 0) == cu[2] else 0


@line("when the master of keys enters, put x +1/+1 counters on it and mill twice x cards.",
      "when ~ enters, put x +1/+1 counters on it and mill twice x cards.")
def _master_keys_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        x = int(getattr(perm.card, "_cast_x", 0) or 0)
        if x:
            game.add_counters(perm, "+1/+1", x)
        _cards().mill(game, ctrl, 2 * x)
    _chain_etb(card, etb)


@line("each enchantment card in your graveyard has escape. the escape cost is equal to the card's mana cost plus "
      "exile three other cards from your graveyard.")
def _master_keys_escape(card, data, text, m):
    card.gy_play_grant = lambda g, s, p, c: ({"mode": "escape", "cost": c.cost, "after": "battlefield",
                                              "exile_n": 3}
                                             if "enchantment" in c.types and c.cost is not None else None)


@line("during your turn, each instant and sorcery card in your graveyard has flashback. its flashback cost is equal "
      "to its mana cost.")
def _return_the_past(card, data, text, m):
    card.gy_play_grant = lambda g, s, p, c: ({"mode": "flashback", "cost": c.cost, "after": "exile"}
                                             if {"instant", "sorcery"} & c.types and c.cost is not None
                                             and g.ap() is p else None)


@line("whenever ~ attacks, target creature card in your graveyard that's an artifact or that has mana value 3 or less "
      "gains escape until end of turn. the escape cost is equal to its mana cost plus exile two other cards from your "
      "graveyard.")
def _desdemona(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        pool = sorted([c for c in me.graveyard if c.is_creature() and ("artifact" in c.types or _mv(c) <= 3)
                       and c.cost is not None], key=lambda c: -_mv(c))

        def give(c):
            c._gy_play_tmp = (game.turn, me, {"mode": "escape", "cost": c.cost, "after": "battlefield",
                                              "exile_n": 2})
            game.log(f"{c.name} gana escape hasta el fin del turno")
        _cd()._b31_pick_card(game, me, pool, f"{perm.name}: criatura que gana escape", give, allow_none=False)
    _chain(card, "attacks", cb)


@line("when ~ dies, you may cast it from your graveyard as an adventure until the end of your next turn.")
def _hildibrand(card, data, text, m):
    def cb(game, perm, **kw):
        if not (kw.get("self_death") or kw.get("subject") is perm):
            return
        me = perm.controller
        c = getattr(perm.card, "_real", None) or perm.card
        adv = getattr(c, "adventure", None)
        if not adv:
            return
        # hasta el fin de tu PRÓXIMO turno (los turnos se numeran por asiento)
        n = len(game.players)
        d = (game.players.index(me) - game.active_index) % n
        until = game.turn + (d or n)
        c._gy_play_tmp = (until, me, {"mode": "adventure_gy", "cost": adv["cost"], "after": "exile_adventure",
                                       "adventure": True})
        game.log(f"{c.name} se puede lanzar como aventura desde el cementerio hasta el fin de tu próximo turno")
    _chain(card, "death", cb)


@line("whenever you discard a nonland card, you may cast it from your graveyard.")
def _oskar_cast(card, data, text, m):
    def cb(game, perm, **kw):
        c, me = kw.get("card"), perm.controller
        if c is None or c.is_land() or kw.get("player") is not me:
            return

        def do(g):
            if c in me.graveyard and c.cost is not None:
                if me.can_pay(g.effective_cost(me, c)):
                    _may(g, me, f"{perm.name}: ¿lanzar {c.name} desde el cementerio?",
                         lambda: _cast_from_zone(g, me, c, me.graveyard))
        _push(game, me, do, perm, perm.name)
    _chain(card, "discarded", cb)


def _cast_from_zone(game, ctrl, card, zone):
    """Lanzar `card` pagando su coste normal desde `zone` (vuelve ahí si no se pudo)."""
    from engine import ReactionPause
    if card not in zone:
        return False
    zone.remove(card)
    ok = False
    try:
        ok = bool(game.cast(ctrl, card, targets=game._auto_targets(ctrl, card)))
    except ReactionPause:
        ok = True
        raise
    finally:
        if not ok and card not in zone:
            zone.append(card)
    return ok


@line("each vampire creature card you own that isn't on the battlefield has madness. the madness cost is equal to its "
      "mana cost.")
def _falkenrath(card, data, text, m):
    card.madness_grant = lambda g, s, p, c: c.cost if c.is_creature() and "vampire" in _subs(c) else None


@line("when this creature enters, if its madness cost was paid, you may return target creature card from a graveyard "
      "to its owner's hand.")
def _grave_scrabbler(card, data, text, m):
    def etb(game, ctrl, perm):
        c = getattr(perm.card, "_real", None) or perm.card
        if not c.__dict__.pop("_madness_paid", False):
            return
        pairs = sorted([(o, x) for o in game.players for x in o.graveyard if x.is_creature()],
                       key=lambda ox: (ox[0] is not ctrl, -_mv(ox[1])))

        def ret(ox):
            o, x = ox
            if x in o.graveyard:
                o.graveyard.remove(x)
                o.hand.append(x)
                game.log(f"{x.name} vuelve a la mano de {o.name}")
        _cd()._choose_gy_card(game, ctrl, pairs, f"{perm.name}: criatura a devolver a la mano", ret,
                              allow_none=True)
    _chain_etb(card, etb)


def _rep_grant(card, pred):
    card.replicate_grant = lambda g, s, p, c: c.cost if c.cost is not None and pred(c) else None


@line("each instant and sorcery spell you cast has replicate. the replicate cost is equal to its mana cost.")
def _djinn(card, data, text, m):
    _rep_grant(card, lambda c: bool({"instant", "sorcery"} & c.types))


@line("each sliver spell you cast has replicate. the replicate cost is equal to its mana cost.")
def _hatchery_grant(card, data, text, m):
    _rep_grant(card, lambda c: "sliver" in _subs(c))


@line("replicate {1}{g}")
def _hatchery_own(card, data, text, m):
    card.replicate_full = parse_cost("1G")


@line("science teacher — each saga spell you cast has replicate. the replicate cost is equal to its mana cost.")
def _ian(card, data, text, m):
    _rep_grant(card, lambda c: "saga" in _subs(c))


def _alt(card, fn, used=None):
    card.alt_cost_grant = fn
    if used is not None:
        card.alt_cost_used = used


def _once_turn_used(g, src, p, c):
    src._alt_used_turn = g.turn


@line("once each turn, you may pay {0} rather than pay the mana cost for a spell you cast with mana value x or less, "
      "where x is the number of time counters on this enchantment.")
def _as_foretold(card, data, text, m):
    _alt(card, lambda g, s, p, c: Cost(0, ()) if s.__dict__.get("_alt_used_turn") != g.turn
         and _mv(c) <= s.counters.get("time", 0) else None, _once_turn_used)


@line("once each turn, you may pay {0} rather than pay the mana cost for a colorless spell you cast from your hand.")
def _darksteel_monolith(card, data, text, m):
    _alt(card, lambda g, s, p, c: Cost(0, ()) if s.__dict__.get("_alt_used_turn") != g.turn
         and not _pips_of(c) and c in p.hand else None, _once_turn_used)


@line("you may pay {w}{u}{b}{r}{g} rather than pay the mana cost for spells you cast.")
def _fist_of_suns(card, data, text, m):
    _alt(card, lambda g, s, p, c: parse_cost("WUBRG"))


@line("you may pay eight {e} rather than pay the mana cost for permanent spells you cast.")
def _nissa_energy(card, data, text, m):
    def grant(g, s, p, c):
        if getattr(p, "energy", 0) < 8 or not (c.types & {"creature", "artifact", "enchantment", "planeswalker",
                                                          "land", "battle"}):
            return None
        # el bot gasta la energía solo si no puede pagar el coste normal
        return Cost(0, ()) if not p.can_pay(c.cost) else None

    def used(g, s, p, c):
        p.energy = getattr(p, "energy", 0) - 8
        g.log(f"{p.name} paga ocho {{E}} en lugar del coste de {c.name}")
    _alt(card, grant, used)


@line("you may pay {0} rather than pay the mana cost for zombie creature spells you cast.")
def _rooftop_storm(card, data, text, m):
    _alt(card, lambda g, s, p, c: Cost(0, ()) if c.is_creature() and "zombie" in _subs(c) else None)


@line("once each turn, you may pay {0} rather than pay the mana cost for a creature spell you cast from exile.")
def _tlincalli(card, data, text, m):
    _alt(card, lambda g, s, p, c: Cost(0, ()) if s.__dict__.get("_alt_used_turn") != g.turn and c.is_creature()
         and (c in p.exile or c in getattr(p, "exile_play", ()) or getattr(c, "_cast_zone", None) == "exile")
         else None, _once_turn_used)


def _encore_ab(c):
    def eff(g, p, card):
        import copy as _cp
        for o in g.opponents(p):
            if o.lost:
                continue
            tok = g.move_to_battlefield(_cp.deepcopy(card), p, is_token=True)
            if tok is None:
                continue
            tok.temp_keywords.add("haste")
            tok.summoning_sick = False
            tok.must_attack = True
            tok.attack_forbid_self = (lambda gg, x, dpl, d, _o=o: dpl is not _o and not _o.lost)
            g.delayed_end.append(lambda gg, _t=tok: gg.to_graveyard(_t, "encore") if _on_bf(_t) else None)
        g.log(f"{p.name}: encore de {card.name}")
    return {"cost": c.cost, "label": "Encore", "exile_self": True, "effect": eff, "sorcery_speed": True}


@line("each artifact creature card in your graveyard has encore. its encore cost is equal to its mana cost.")
def _wire_surgeons(card, data, text, m):
    card.gy_ability_grant = lambda g, s, p, c: [_encore_ab(c)] if (
        c.is_creature() and "artifact" in c.types and c.cost is not None) else []


def _scavenge_ab(c):
    def eff(g, p, card):
        n = max(0, getattr(card, "power", 0) or 0)
        pool = [x for x in p.creatures()]
        if not pool or not n:
            return
        _choose(g, p, pool, f"Scavenge: {n} contadores +1/+1",
                lambda x: g.add_counters(x, "+1/+1", n) if _on_bf(x) else None,
                key=lambda x: (x.has("flying") or x.has("trample"), x.power))
    return {"cost": c.cost, "label": "Scavenge", "exile_self": True, "effect": eff, "sorcery_speed": True}


@line("each creature card in your graveyard has scavenge. the scavenge cost is equal to its mana cost.")
def _young_deathclaws(card, data, text, m):
    card.gy_ability_grant = lambda g, s, p, c: [_scavenge_ab(c)] if c.is_creature() and c.cost is not None else []


@line("when this aura enters, enchanted opponent creates a clue token, a food token, and a junk token.")
def _overencumbered_tag(card, data, text, m):
    _overencumbered_etb(card, data, text, m)
    card.tags = set(card.tags) | {"gives_opp_tokens"}


# --------------------------------------------------------------------------- #
# VARIOS
# --------------------------------------------------------------------------- #

@line("whenever a player attacks you, you may attach this aura to that player.")
def _archnemesis(card, data, text, m):
    def cb(game, perm, **kw):
        a, d = kw.get("attacker"), kw.get("defender")
        me = perm.controller
        if a is None or d is not me:
            return
        who = a.controller
        key = (getattr(game, "_combat_seq", 0), id(who))
        if perm.__dict__.get("_an_last") == key or who not in game.opponents(me) \
                or getattr(perm, "enchanting_player", None) is who:
            return
        perm._an_last = key

        def move():
            if _on_bf(perm) and not who.lost:
                perm.enchanting_player = who
                game.log(f"{perm.name} se anexa a {who.name}")
        _may(game, me, f"{perm.name}: ¿anexarla a {who.name}?", move)
    _chain(card, "attacks_you", cb)


@line("at the beginning of your end step, put a coin counter on another target creature.")
def _athreos_coin(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        pool = [x for pl in game.players for x in pl.battlefield
                if x is not perm and x.is_creature() and game.can_target(me, x)]
        # bot: la mejor criatura rival sin moneda (si muere o se exilia, vuelve bajo su control)
        _choose(game, me, pool, f"{perm.name}: contador moneda sobre otra criatura",
                lambda x: game.add_counters(x, "coin", 1) if _on_bf(x) else None,
                key=lambda x: (x.controller is not me, not x.counters.get("coin"), x.power + x.toughness))
    _chain(card, "end_step", cb)


@line("whenever a creature with a coin counter on it dies or is put into exile, return that card to the battlefield "
      "under your control.")
def _athreos_return(card, data, text, m):
    def cb(game, perm, **kw):
        s = kw.get("subject")
        if s is None or s is perm or s.is_token or not s.counters.get("coin") or not s.card.is_creature():
            return
        c = getattr(s.card, "_real", None) or s.card
        me = perm.controller

        def ret(g):
            for pl in g.players:
                for zone in (pl.graveyard, pl.exile):
                    if c in zone:
                        zone.remove(c)
                        pm = g.move_to_battlefield(c, me)
                        if pm is not None and pl is not me:
                            pm._owner_pl = pl
                        g.log(f"{perm.name}: {c.name} vuelve al campo bajo el control de {me.name}")
                        return
        _push(game, me, ret, perm, perm.name)
    _chain(card, "other_leaves", cb)


def _divide_damage(game, ctrl, src, n, cap):
    """'N damage divided as you choose among up to `cap` targets'."""
    opps = [o for o in game.opponents(ctrl) if not o.lost and not o.has_hexproof()]
    perms = [x for o in game.opponents(ctrl) for x in o.battlefield
             if (x.is_creature() or x.is_planeswalker()) and game.can_target(ctrl, x)]
    if _hu(game, ctrl):
        _cd()._human_divide(game, ctrl, src, n, cap, perms, opps)
        return
    left, used = n, 0
    for x in sorted([x for x in perms if x.is_creature()], key=lambda x: -(x.power + x.toughness)):
        need = max(1, x.toughness - x.damage)
        if x.has("indestructible") or need > left or used >= cap:
            continue
        game.deal_damage(src, x, need)
        left -= need
        used += 1
    if left > 0 and opps and used < cap:
        game.deal_damage(src, min(opps, key=lambda o: o.life), left)
    game.sba()


@line("whenever this creature attacks, you get {e}{e}, then you may pay eight {e}. when you do, this creature deals "
      "8 damage divided as you choose among up to eight targets.")
def _blaster_hulk_attack(card, data, text, m):
    def cb(game, perm, **kw):
        me = perm.controller
        me.energy = getattr(me, "energy", 0) + 2
        if me.energy < 8:
            return

        def pay():
            if me.energy >= 8:
                me.energy -= 8
                _push(game, me, lambda g: _divide_damage(g, me, perm, 8, 8), perm, perm.name)
        _may(game, me, f"{perm.name}: ¿pagar ocho {{E}} para repartir 8 de daño?", pay)
    _chain(card, "attacks", cb)


@line("when this creature enters, you may pay {2}{r} any number of times. when you pay this cost one or more times, "
      "put that many +1/+1 counters on this creature, then exile up to that many target instant and/or sorcery cards "
      "with mana value 3 or less from your graveyard and copy them. you may cast any number of the copies without "
      "paying their mana costs.")
def _bloodthirsty_adversary(card, data, text, m):
    unit = parse_cost("2R")

    def etb(game, ctrl, perm):
        k = 0
        while k < 10 and ctrl.can_pay(Cost(unit.generic * (k + 1), tuple(unit.pips) * (k + 1))):
            k += 1
        elig = [c for c in ctrl.graveyard if {"instant", "sorcery"} & c.types and _mv(c) <= 3]
        if k == 0:
            return

        def do(n):
            if n <= 0 or not ctrl.pay(Cost(unit.generic * n, tuple(unit.pips) * n)):
                return
            game.log(f"{ctrl.name} paga {{2}}{{R}} ×{n} ({perm.name})")

            def reflex(g):
                if _on_bf(perm):
                    g.add_counters(perm, "+1/+1", n)
                pool = sorted([c for c in ctrl.graveyard if {"instant", "sorcery"} & c.types and _mv(c) <= 3],
                              key=lambda c: -_mv(c))[:n]
                for c in pool:
                    ctrl.graveyard.remove(c)
                    ctrl.exile.append(c)
                    g.log(f"{ctrl.name} exilia {c.name} y lo copia")
                for c in pool:
                    cp = copy.deepcopy(c)
                    cp._spell_copy = True
                    _cast_free(g, ctrl, cp)
            _push(game, ctrl, reflex, perm, perm.name)
        if _hu(game, ctrl):
            _choose_opt(game, ctrl, [(f"{i} {'vez' if i == 1 else 'veces'}", i) for i in range(0, k + 1)],
                        f"{perm.name}: ¿cuántas veces pagás {{2}}{{R}}?", do)
            return
        do(min(k, max(1, len(elig))))
    _chain_etb(card, etb)


@line("when this creature is turned face up, counter target spell. if that spell is countered this way, exile it "
      "instead of putting it into its owner's graveyard. you may cast that card without paying its mana cost for as "
      "long as it remains exiled.")
def _kheru(card, data, text, m):
    def cb(game, perm, **kw):
        if kw.get("subject") is not perm:
            return
        me = perm.controller
        objs = [o for o in game.stack if str(getattr(o, "label", "")).startswith("spell:")
                and getattr(o, "source", None) is not None and o.controller is not me]
        if not objs:
            return

        def counter(o):
            c, owner = o.source, o.controller
            if not game.counter_spell(o):
                return
            if c in owner.graveyard:
                owner.graveyard.remove(c)
            elif c in owner.exile:
                owner.exile.remove(c)
            else:
                return                    # comandante (volvió a la zona de mando) o copia
            c._owner_pl = owner
            c._ep_owner = owner
            c._ep_until = None
            c._play_cost = Cost(0, ())
            me.exile_play.append(c)
            game.log(f"{perm.name}: contrarresta y exilia {c.name}; {me.name} puede lanzarlo gratis")
        opts = [(f"{o.source.name} ({o.controller.name})", o) for o in objs]
        best = max(range(len(objs)), key=lambda i: _mv(objs[i].source))
        _choose_opt(game, me, opts, f"{perm.name}: ¿qué hechizo contrarrestás?", counter, bot_idx=best)
    _chain(card, "turned_face_up", cb)


@line("you may have this creature enter as a copy of a creature an opponent controls, except it has \"other "
      "creatures with the same name as this creature are goaded.\"")
def _mocking_doppelganger(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [x for o in game.opponents(ctrl) for x in o.battlefield if x.is_creature() and x is not perm]
        if not pool:
            return
        human = _hu(game, ctrl)
        if human:
            perm.temp_pt[1] += 1000        # el 0/0 no muere mientras el humano elige

        def become(tg):
            if human:
                perm.temp_pt[1] -= 1000
            new = _cd()._copy_card(tg.card)
            new.static_goad = (lambda g, src, pm: pm is not src and pm.is_creature() and pm.name == src.name)
            perm.card = new
            game._any_static_goad = True
            game.log(f"{ctrl.name}: {perm.name} entra como copia de {tg.name} (las otras {tg.name} quedan provocadas)")
            if new.on_etb:
                new.on_etb(game, ctrl, perm)
            game.sba()

        def none():
            if human:
                perm.temp_pt[1] -= 1000
                game.sba()
        if human:
            C = _cd()
            C._human_target_choice(game, ctrl, "etb_target", f"{perm.name}: elegí qué copiar",
                                   [(C._tgt_label(game, x), x) for x in pool], become, allow_none=True,
                                   on_none=none)
            return
        become(max(pool, key=_pval))
    _chain_etb(card, etb)


@line("when this creature enters, each opponent creates a 1/1 red pirate creature token with \"this token can't "
      "block\" and \"creatures you control attack each combat if able.\"")
def _pursued_whale(card, data, text, m):
    def etb(game, ctrl, perm):
        for o in game.opponents(ctrl):
            if o.lost:
                continue
            tk = _cards().make_token(game, o, "Pirate", 1, 1, subtypes=("Pirate",), colors=("R",))
            if tk is not None:
                tk.card.cant_block_static = True
                tk.card.forced_attack = "own"
    _chain_etb(card, etb)
