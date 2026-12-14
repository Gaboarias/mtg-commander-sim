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
