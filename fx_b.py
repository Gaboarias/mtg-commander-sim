"""Efectos por línea (grupo b): cementerio, exilio, lanzar/jugar desde otras zonas,
contadores de tiempo y suspend. Ver cardfx.py.

Convenciones de este módulo:
  * Las decisiones pasan por `_may` / `_pick` / `_pick_cards`: el HUMANO elige (pending_choice,
    encolado si es turno de un bot) y los bots deciden solos.
  * "Lanzar" es un lanzamiento real (`_cast_free`): pila, disparos de lanzar, la carta va a su
    zona al resolverse. El dueño de una carta ajena se marca con `_owner_pl` (nombre) para que
    vuelva a SU cementerio/exilio (Game.owner_of).
  * "Cards exiled with this": `perm._exiled_with` = [(carta, dueño)] (convención del motor).
  * Permisos para jugar desde el exilio: `Player.exile_play` + `_play_cost` / `_ep_until` /
    `_ep_cond` / `_ep_life` / `_ep_on_play` (Game.play_from_exile).
  * Permisos para jugar desde el cementerio: `card.gy_cast_grant` (Game.gy_play_of).
"""
import copy as _copy
import re  # noqa: F401

from cardfx import line, pattern  # noqa: F401
from engine import Cost, Permanent, Player, StackObject, ReactionPause, parse_cost  # noqa: F401

_PERM_TYPES = {"creature", "artifact", "enchantment", "planeswalker", "land", "battle"}


# --------------------------------------------------------------------------- #
# utilidades
# --------------------------------------------------------------------------- #

def _cdb():
    import cardsdb
    return cardsdb


def _cards():
    import cards
    return cards


def _mv(c):
    """Valor de maná impreso (no el coste temporal de un lanzamiento gratis)."""
    k = c.__dict__.get("_printed_cost") if hasattr(c, "__dict__") else None
    cost = k if k is not None else getattr(c, "cost", None)
    return cost.cmc if cost is not None else 0


def _is_perm_card(c):
    return bool(set(getattr(c, "types", ())) & _PERM_TYPES)


def _human(game, pl):
    return pl is not None and pl is getattr(game, "interactive_human", None)


def _set_owner(card, owner, ctrl=None):
    """Marca el dueño de una carta que va a estar bajo el control de otro."""
    if owner is not None and (ctrl is None or owner is not ctrl or card.__dict__.get("_owner_pl")):
        card._owner_pl = owner.name


def _add_trig(card, key, fn):
    """Suma un disparo (sin pisar el que ya hubiera para la misma clave)."""
    trg = dict(card.triggers or {})
    prev = trg.get(key)
    trg[key] = fn if prev is None else (lambda g, perm, _a=prev, _b=fn, **kw: (_a(g, perm, **kw), _b(g, perm, **kw)))
    card.triggers = trg


def _add_gy_trig(card, key, fn):
    """Disparo que funciona mientras la carta está en el cementerio: fn(game, owner, card, **kw)."""
    trg = dict(getattr(card, "gy_triggers", None) or {})
    prev = trg.get(key)
    trg[key] = fn if prev is None else (lambda g, p, c, _a=prev, _b=fn, **kw: (_a(g, p, c, **kw), _b(g, p, c, **kw)))
    card.gy_triggers = trg


def _add_etb(card, fn):
    prev = card.on_etb
    card.on_etb = fn if prev is None else (lambda g, c, pm, _a=prev, _b=fn: (_a(g, c, pm), _b(g, c, pm)))


def _add_leave(card, fn):
    prev = card.on_leave
    card.on_leave = fn if prev is None else (lambda g, c, pm, _a=prev, _b=fn: (_a(g, c, pm), _b(g, c, pm)))


def _add_ability(card, ab):
    card.activated_abilities = tuple(card.activated_abilities or ()) + (ab,)


def _add_gy_ability(card, ab):
    card.gy_abilities = tuple(getattr(card, "gy_abilities", ()) or ()) + (ab,)


def _set_tag(card, *tags):
    card.tags = set(card.tags or ()) | set(tags)


def _dc(game, obj):
    """deepcopy de una carta sin arrastrar el juego (jugadores/permanentes quedan por referencia)."""
    memo = {id(game): game}
    for pl in game.players:
        memo[id(pl)] = pl
        for pm in pl.battlefield:
            memo[id(pm)] = pm
    return _copy.deepcopy(obj, memo)


def _alive_in(game, perm):
    return perm is not None and perm in perm.controller.battlefield


def _roll(game, ctrl, n):
    r = game.rng.randint(1, n)
    ctrl.last_roll = r
    game.log(f"{ctrl.name} tira un d{n}: sale {r}")
    game.emit("die_roll", player=ctrl, value=r)
    return r


def _seq(items, step, done=None):
    """Recorre `items` llamando step(item, siguiente): cada paso puede esperar una
    decisión del humano antes de seguir (encadenado por callbacks)."""
    items = list(items)

    def nxt(i=0):
        if i >= len(items):
            if done is not None:
                done()
            return
        step(items[i], lambda: nxt(i + 1))
    nxt()


def _may(game, ctrl, prompt, yes, no=None, auto=True):
    """'You may …': humano Sí/No (modal, encolado en turno de un bot); el bot usa `auto`
    (bool o fn() -> bool)."""
    no = no or (lambda: None)
    if _human(game, ctrl):
        cdb = _cdb()
        cdb._route_choice(game, ctrl, lambda: cdb._human_target_choice(
            game, ctrl, "may", prompt, [("Sí", True), ("No", False)], lambda v: yes() if v else no()),
            lambda: None)
        return
    ok = auto() if callable(auto) else auto
    (yes if ok else no)()


def _pick(game, ctrl, prompt, options, fn, allow_none=False, on_none=None, auto=None, kind="etb_target"):
    """Elegir UNA opción de [(etiqueta, objeto)]: humano por modal; bot `auto(objs)` (o la primera)."""
    options = [o for o in options if o is not None]
    if not options:
        if on_none is not None:
            on_none()
        return
    if _human(game, ctrl):
        cdb = _cdb()
        cdb._route_choice(game, ctrl, lambda: cdb._human_target_choice(
            game, ctrl, kind, prompt, options, fn, allow_none=allow_none, on_none=on_none), lambda: None)
        return
    objs = [o for _l, o in options]
    pick = auto(objs) if auto is not None else objs[0]
    if pick is None:
        if on_none is not None:
            on_none()
        return
    fn(pick)


def _pick_cards(game, ctrl, prompt, cards_, n, fn, auto=None, minimum=0, label=None):
    """Elegir hasta `n` objetos (de a uno; el humano puede parar si ya eligió `minimum`).
    `fn(lista)`. Bot: `auto(objs)` -> lista (o los primeros n)."""
    cards_ = list(cards_)
    label = label or (lambda c: f"{c.name} (VM {_mv(c)})")
    if not _human(game, ctrl):
        sel = auto(cards_) if auto is not None else cards_[:n]
        fn(list(sel)[:n])
        return
    chosen = []

    def step():
        rest = [c for c in cards_ if not any(c is x for x in chosen)]
        if len(chosen) >= n or not rest:
            fn(chosen)
            return
        _cdb()._human_target_choice(
            game, ctrl, "exile_pick", f"{prompt} ({len(chosen) + 1} de hasta {n})",
            [(label(c), c) for c in rest],
            lambda c: (chosen.append(c), step()), allow_none=len(chosen) >= minimum,
            on_none=lambda: fn(chosen))
    _cdb()._route_choice(game, ctrl, step, lambda: None)


def _value(c):
    return (_mv(c), (getattr(c, "power", 0) or 0) + (getattr(c, "toughness", 0) or 0))


def _spell_targets(game, ctrl, card, done):
    """Objetivos para LANZAR `card` fuera de la mano: el humano elige (si el hechizo tiene un
    objetivo de tipo conocido), el bot usa su política."""
    spec = getattr(card, "target_spec", None)
    if not spec:
        done(None)
        return
    if _human(game, ctrl):
        ok = type(game)._SPEC_OK.get(spec)
        cands = []
        if ok is not None:
            for pl in game.players:
                if pl.lost:
                    continue
                if ok(pl):
                    cands.append(pl)
                for pm in pl.battlefield:
                    if ok(pm) and game.can_target(ctrl, pm) and not (
                            spec.startswith("opp_") and pm.controller is ctrl) and not (
                            spec.startswith("own_") and pm.controller is not ctrl):
                        cands.append(pm)
        if cands:
            cdb = _cdb()
            opts = [((cdb._tgt_label(game, x) if isinstance(x, Permanent) else f"{x.name} (jugador)"), x)
                    for x in cands]
            cdb._route_choice(game, ctrl, lambda: cdb._human_target_choice(
                game, ctrl, "etb_target", f"Objetivo de {card.name}", opts, lambda t: done([t])),
                lambda: done(game._auto_targets(ctrl, card) or []))
            return
        done(game._auto_targets(ctrl, card) or [])
        return
    pol = getattr(ctrl, "policy", None)
    tg = None
    if pol is not None and hasattr(pol, "choose_targets"):
        try:
            tg = pol.choose_targets(game, ctrl, card)
        except Exception:  # noqa: BLE001
            tg = None
    done(tg if tg is not None else (game._auto_targets(ctrl, card) or []))


def _cast_free(game, ctrl, card, owner=None, zone="exile", exile_after=False, cost=None, life=0,
               copy_spell=False, on_fail=None, on_cast=None, energy=0, extra=None):
    """Lanza `card` (ya fuera de su zona) sin pagar su coste de maná (o pagando `cost`, o
    `life` vida, o `energy` energía). Es un lanzamiento real: va a la pila. `on_fail()` si no
    se pudo lanzar (la carta vuelve a donde diga el llamador)."""
    if card.is_land():
        if on_fail is not None:
            on_fail()
        return
    owner = owner or ctrl
    if owner is not ctrl:
        _set_owner(card, owner, ctrl)
    if copy_spell:
        card._copy_spell = True

    def go(targets):
        orig = card.cost
        if card.__dict__.get("_printed_cost") is None:
            card._printed_cost = orig
        card._cast_zone = zone
        card._exile_after_cast = bool(exile_after)
        if extra is not None:
            extra(card)
        ok = False
        if life:
            ctrl.life -= life
            game.log(f"{ctrl.name} paga {life} de vida para lanzar {card.name}")
        if energy:
            ctrl.energy = getattr(ctrl, "energy", 0) - energy
            game.log(f"{ctrl.name} paga {energy} de energía para lanzar {card.name}")
        try:
            card.cost = cost
            ok = game.cast(ctrl, card, targets=targets)
        except ReactionPause:
            ok = True
            raise
        finally:
            card.cost = orig
            card._cast_zone = None
            card.__dict__.pop("_printed_cost", None)
            if ok is False:
                card._exile_after_cast = False
                if life:
                    ctrl.life += life
                if energy:
                    ctrl.energy = getattr(ctrl, "energy", 0) + energy
                if on_fail is not None:
                    on_fail()
            elif on_cast is not None:
                on_cast(card)
    _spell_targets(game, ctrl, card, go)


def _ep_grant(game, ctrl, card, owner=None, how="normal", until=None, cond=None, on_play=None, kinds=None):
    """Permiso para jugar `card` desde el exilio. `how`: normal | free | any_color | life.
    `until`: turno en que caduca (None = mientras siga exiliada). `kinds`: predicado de lo
    que se puede jugar (si la carta no califica, queda en el exilio sin permiso)."""
    owner = owner or ctrl
    if kinds is not None and not kinds(card):
        if card not in owner.exile:
            owner.exile.append(card)
        return False
    if owner is not ctrl:
        _set_owner(card, owner, ctrl)
        card._ep_owner = owner
    for k in ("_ep_cond", "_ep_life", "_ep_on_play", "_ep_until"):
        card.__dict__.pop(k, None)
    if how == "free":
        card._play_cost = Cost(0, ())
    elif how == "any_color":
        card._play_cost = Cost(_mv(card), ()) if card.cost is not None else None
    elif how == "life":
        card._play_cost = Cost(0, ())
        card._ep_life = _mv(card)
    else:
        card._play_cost = card.cost
    if until is not None:
        card._ep_until = until
    if cond is not None:
        card._ep_cond = cond
    if on_play is not None:
        card._ep_on_play = on_play
    if card in owner.exile:
        owner.exile.remove(card)
    if card not in ctrl.exile_play:
        ctrl.exile_play.append(card)
    return True


def _until_end_of_next_turn(game, ctrl):
    """Condición 'until the end of your next turn'."""
    start = getattr(ctrl, "_own_turns", 0)

    def cond(g, p, c, _s=start):
        n = getattr(ctrl, "_own_turns", 0)
        return n < _s + 1 or (n == _s + 1 and g.ap() is ctrl)
    return cond


def _exile_top(game, pl, n=1):
    out = []
    for _ in range(max(0, n)):
        if not pl.library:
            break
        out.append(pl.library.pop())
    return out


def _exile_until(game, pl, pred):
    """Saca desde el tope hasta encontrar una carta que cumple `pred`. -> (hit, resto)."""
    rest = []
    while pl.library:
        c = pl.library.pop()
        if pred(c):
            return c, rest
        rest.append(c)
    return None, rest


def _bottom_random(game, pl, cards_):
    cs = list(cards_)
    game.rng.shuffle(cs)
    for c in cs:
        pl.library.insert(0, c)


def _gy_remove(game, owner, card):
    if card in owner.graveyard:
        owner.graveyard.remove(card)
        game.emit("leaves_graveyard", player=owner, card=card)
        return True
    return False


def _gy_exile(game, owner, card):
    if _gy_remove(game, owner, card):
        owner.exile.append(card)
        return True
    return False


def _reanimate(game, ctrl, card, owner=None, tapped=False):
    """Pone en el campo bajo el control de `ctrl` una carta del cementerio de `owner`."""
    owner = owner or ctrl
    if not _gy_remove(game, owner, card):
        return None
    if owner is not ctrl:
        _set_owner(card, owner, ctrl)
    pm = game.move_to_battlefield(card, ctrl)
    if pm is not None and tapped:
        pm.tapped = True
    return pm


def _gy_targetable(game):
    """Dennick / Ground Seal: 'cards in graveyards can't be the targets of spells or abilities'."""
    return not any(getattr(pm.card, "gy_untargetable", False) and not pm.abilities_off()
                   for pl in game.players for pm in pl.battlefield)


def _ex_with(perm, card, owner):
    perm._exiled_with = list(getattr(perm, "_exiled_with", None) or []) + [(card, owner)]


def _exiled_with(perm):
    """Cartas exiliadas con `perm` que SIGUEN en el exilio (de su dueño o como permiso de juego)."""
    out = []
    g = getattr(perm, "game", None)
    for c, o in list(getattr(perm, "_exiled_with", None) or []):
        if c in o.exile or (g is not None and any(c in pl.exile_play for pl in g.players)):
            out.append((c, o))
    perm._exiled_with = out
    return out


def _take_from_exile(game, card, owner):
    for z in [owner.exile] + [pl.exile_play for pl in game.players]:
        if card in z:
            z.remove(card)
            return True
    return False


def _token_copy(game, ctrl, src_card, tweak=None):
    """Ficha copia de `src_card` con cambios `tweak(card)` ("except it's …")."""
    c = _dc(game, src_card)
    for k in [k for k in list(c.__dict__) if k.startswith("_")]:
        c.__dict__.pop(k, None)
    if tweak is not None:
        tweak(c)
    return _cards().make_copy_token(game, ctrl, c)


def _first_of_turn(game, player, card, pred):
    """¿`card` es el primer hechizo que cumple `pred` que `player` lanzó este turno?"""
    log = getattr(player, "_cast_log", None)
    if not log or log[0] != game.turn:
        return False
    first = next((c for c in log[1] if pred(c)), None)
    return first is card


def _is_IS(c):
    return bool({"instant", "sorcery"} & set(getattr(c, "types", ())))


def _discard_one(game, pl, then=None, prompt="Descartá una carta"):
    """El jugador descarta una carta (humano elige; bot por su política). then(carta)."""
    if not pl.hand:
        return
    if _human(game, pl):
        def do(c):
            if c in pl.hand:
                pl.hand.remove(c)
                game.discard_card(pl, c)
                if then is not None:
                    then(c)
        _pick(game, pl, prompt, [(c.name, c) for c in pl.hand], do, kind="discard")
        return
    pol = pl.policy
    c = None
    if pol is not None and hasattr(pol, "choose_discard"):
        try:
            c = pol.choose_discard(game, pl)
        except Exception:  # noqa: BLE001
            c = None
    if c not in pl.hand:
        c = min(pl.hand, key=lambda x: (not x.is_land(), _mv(x)))
    pl.hand.remove(c)
    game.discard_card(pl, c)
    if then is not None:
        then(c)


# --------------------------------------------------------------------------- #
# A
# --------------------------------------------------------------------------- #

@line("you may cast spells that have a cycling ability from your graveyard.")
def _abandoned_sarcophagus_cast(card, data, text, m):
    def grant(game, p, c, pm):
        if getattr(c, "cycling", None) is None or c.is_land() or c.cost is None:
            return None
        return {"mode": "gy_cast", "grant": True, "cost": c.cost, "after": "graveyard"}
    card.gy_cast_grant = grant


@line("if a card that has a cycling ability would be put into your graveyard from anywhere and it wasn't cycled, "
      "exile it instead.")
def _abandoned_sarcophagus_replace(card, data, text, m):
    card.gy_replace = ("you", lambda c: getattr(c, "cycling", None) is not None
                       and not getattr(c, "_cycling_now", False))


@line("suspend x—{x}{3}{u}. x can't be 0.")
def _aeon_chronicler_suspend(card, data, text, m):
    card.suspend = {"cost": parse_cost("3U"), "n": 0, "x": True}


@line("for each player, choose up to one target creature card in that player's graveyard. put those cards onto the "
      "battlefield under your control. they're zombies in addition to their other types.")
def _afterlife_from_the_loam(card, data, text, m):
    def eff(game, ctrl, targets=None):
        if not _gy_targetable(game):
            return
        chosen = []

        def step(pl, nxt):
            pool = sorted([c for c in pl.graveyard if c.is_creature()], key=_value, reverse=True)
            if not pool:
                nxt()
                return
            _pick(game, ctrl, f"Afterlife from the Loam: criatura del cementerio de "
                              f"{'vos' if pl is ctrl else pl.name}",
                  [(f"{c.name} (VM {_mv(c)})", c) for c in pool],
                  lambda c: (chosen.append((c, pl)), nxt()), allow_none=True, on_none=nxt, kind="reanimate")

        def done():
            for c, pl in chosen:
                pm = _reanimate(game, ctrl, c, pl)
                if pm is not None:
                    pm.added_subtypes.add("Zombie")
                    game.log(f"{ctrl.name} pone {c.name} en el campo (Zombie)")
        _seq([p for p in game.players if not p.lost], step, done)
    card.on_cast_resolve = eff
    _set_tag(card, "reanimate")


@line("when this creature enters, you get {e}{e}. then if you cast it from your hand, exile cards from the top of "
      "your library until you exile a nonland card. you may cast that card by paying an amount of {e} equal to its "
      "mana value rather than paying its mana cost.")
def _amped_raptor(card, data, text, m):
    def etb(game, ctrl, perm):
        ctrl.energy = getattr(ctrl, "energy", 0) + 2
        game.log(f"{ctrl.name} obtiene {{E}}{{E}}")
        if not (getattr(perm, "_was_cast", False) and getattr(perm, "_cast_from_hand", False)):
            return
        hit, rest = _exile_until(game, ctrl, lambda c: not c.is_land())
        ctrl.exile.extend(rest)
        if hit is None:
            return
        ctrl.exile.append(hit)
        need = _mv(hit)
        game.log(f"{ctrl.name} exilia {hit.name} (Amped Raptor)")
        if getattr(ctrl, "energy", 0) < need:
            return

        def cast():
            if hit in ctrl.exile and getattr(ctrl, "energy", 0) >= need:
                ctrl.exile.remove(hit)
                _cast_free(game, ctrl, hit, energy=need, on_fail=lambda: ctrl.exile.append(hit))
        _may(game, ctrl, f"Amped Raptor: ¿lanzar {hit.name} pagando {need} de energía?", cast)
    _add_etb(card, etb)


@line("whenever ~ enters or attacks, exile up to one target non-aura enchantment card from your graveyard. create a "
      "token that's a copy of that card, except it's a 3/3 black zombie creature in addition to its other types.")
def _anikthea(card, data, text, m):
    def run(game, ctrl, perm):
        if not _gy_targetable(game):
            return
        pool = [c for c in ctrl.graveyard if "enchantment" in c.types
                and "aura" not in {s.lower() for s in c.subtypes}]
        pool.sort(key=_value, reverse=True)

        def do(c):
            if not _gy_exile(game, ctrl, c):
                return

            def tw(x):
                x.types = set(x.types) | {"creature"}
                x.power, x.toughness = 3, 3
                x.colors = {"B"}
                x.subtypes = set(x.subtypes) | {"Zombie"}
            _token_copy(game, ctrl, c, tw)
            game.log(f"{ctrl.name} exilia {c.name} y crea una ficha copia 3/3 Zombie")
        _pick(game, ctrl, "Anikthea: encantamiento no Aura de tu cementerio",
              [(c.name, c) for c in pool], do, allow_none=True, kind="reanimate")
    _add_etb(card, lambda g, c, pm: run(g, c, pm))
    _add_trig(card, "attacks", lambda g, perm, **kw: run(g, perm.controller, perm))


@line("reveal the top x cards of your library. put all land cards from among them onto the battlefield tapped and "
      "the rest on the bottom of your library in a random order.")
def _animists_awakening(card, data, text, m):
    def eff(game, ctrl, targets=None, _card=card):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        top = _exile_top(game, ctrl, x)
        game.log(f"{ctrl.name} revela {len(top)} carta(s): " + ", ".join(c.name for c in top))
        lands = [c for c in top if c.is_land()]
        rest = [c for c in top if not c.is_land()]
        perms = []
        for c in lands:
            pm = game.move_to_battlefield(c, ctrl)
            if pm is not None:
                pm.tapped = True
                perms.append(pm)
        _bottom_random(game, ctrl, rest)
        if getattr(_card, "fxb_spell_mastery_untap", False) and sum(
                1 for c in ctrl.graveyard if _is_IS(c)) >= 2:
            for pm in perms:
                pm.tapped = False
            game.log("Spell mastery: las tierras quedan enderezadas")
    card.on_cast_resolve = eff
    card.x_spell = True
    _set_tag(card, "ramp")


@line("spell mastery — if there are two or more instant and/or sorcery cards in your graveyard, untap those lands.")
def _animists_awakening_mastery(card, data, text, m):
    card.fxb_spell_mastery_untap = True


@line("lord of the pyrrhian legions — whenever ~ attacks, you may cast an artifact spell from your hand or graveyard "
      "by paying life equal to its mana value rather than paying its mana cost.")
def _anrakyr(card, data, text, m):
    def atk(game, perm, **kw):
        ctrl = perm.controller
        pool = [(c, "hand") for c in ctrl.hand if "artifact" in c.types and not c.is_land()] + \
               [(c, "graveyard") for c in ctrl.graveyard if "artifact" in c.types and not c.is_land()]
        pool = [(c, z) for c, z in pool if _mv(c) <= ctrl.life]
        if not pool:
            return

        def do(cz):
            c, z = cz
            src = ctrl.hand if z == "hand" else ctrl.graveyard
            if c not in src or ctrl.life < _mv(c):
                return
            src.remove(c)
            if z == "graveyard":
                game.emit("leaves_graveyard", player=ctrl, card=c)
            _cast_free(game, ctrl, c, zone=z, life=_mv(c), on_fail=lambda: src.append(c))

        def auto(objs):
            ok = [cz for cz in objs if ctrl.life - _mv(cz[0]) >= 10]
            return max(ok, key=lambda cz: _value(cz[0])) if ok else None
        _pick(game, ctrl, "Anrakyr: lanzar un artefacto pagando vida (o ninguno)",
              [(f"{c.name} (VM {_mv(c)}) · {'mano' if z == 'hand' else 'cementerio'}", (c, z)) for c, z in pool],
              do, allow_none=True, auto=auto)
    _add_trig(card, "attacks", atk)


@line("whenever you cast your first instant or sorcery spell each turn, exile an instant or sorcery card at random "
      "from your graveyard. then copy each card exiled with this enchantment. you may cast any number of the copies "
      "without paying their mana costs.")
def _arcane_bombardment(card, data, text, m):
    def on_cast(game, perm, card=None, **kw):
        ctrl = perm.controller
        if card is None or not _first_of_turn(game, ctrl, card, _is_IS):
            return
        pool = [c for c in ctrl.graveyard if _is_IS(c)]
        if pool:
            c = game.rng.choice(pool)
            _gy_exile(game, ctrl, c)
            _ex_with(perm, c, ctrl)
            game.log(f"Arcane Bombardment exilia {c.name} al azar")
        copies = [_dc(game, c) for c, _o in _exiled_with(perm)]

        def step(cp, nxt):
            def go():
                _cast_free(game, ctrl, cp, copy_spell=True)
                nxt()
            _may(game, ctrl, f"Arcane Bombardment: ¿lanzar una copia de {cp.name} gratis?", go, nxt)
        _seq(copies, step)
    _add_trig(card, "cast", on_cast)


@line("at the beginning of your upkeep, if ~ is in your graveyard, roll a four-sided die. if the result is 1, return "
      "~ from your graveyard to the battlefield.")
def _arden_angel(card, data, text, m):
    def gyt(game, owner, c, **kw):
        if c not in owner.graveyard:
            return
        if _roll(game, owner, 4) == 1:
            _reanimate(game, owner, c, owner)
            game.log(f"{c.name} vuelve del cementerio al campo")
    _add_gy_trig(card, "upkeep", gyt)


@line("whenever ~ attacks, you may discard a card. when you do, target creature defending player controls gets -x/-x "
      "until end of turn, where x is the number of artifacts you control plus the number of artifact cards in your "
      "graveyard.")
def _armix(card, data, text, m):
    def atk(game, perm, defender=None, **kw):
        ctrl = perm.controller
        dp = defender if isinstance(defender, Player) else getattr(defender, "controller", None)
        if dp is None or not ctrl.hand:
            return

        def x():
            return sum(1 for pm in ctrl.battlefield if "artifact" in pm.card.types) + \
                sum(1 for c in ctrl.graveyard if "artifact" in c.types)

        def after_discard(_c=None):
            n = x()
            cands = [pm for pm in dp.battlefield if pm.is_creature() and game.can_target(ctrl, pm)]

            def hit(tg):
                if _alive_in(game, tg):
                    tg.temp_pt[0] -= n
                    tg.temp_pt[1] -= n
                    game.log(f"Armix: {tg.name} recibe -{n}/-{n}")
            _pick(game, ctrl, f"Armix: criatura de {dp.name} que recibe -{n}/-{n}",
                  [(_cdb()._tgt_label(game, pm), pm) for pm in cands], hit,
                  auto=lambda objs: max(objs, key=lambda pm: (pm.toughness <= n, pm.power)))
        n0 = x()
        _may(game, ctrl, "Armix: ¿descartar una carta para dar -X/-X?",
             lambda: _discard_one(game, ctrl, after_discard, "Armix: descartá una carta"),
             auto=lambda: any(pm.is_creature() and 0 < pm.toughness <= n0 for pm in dp.battlefield)
             and len(ctrl.hand) >= 2)
    _add_trig(card, "attacks", atk)


@line("~ isn't a creature unless you control three or more permanents you don't own.")
def _arvinox_not_creature(card, data, text, m):
    card.noncreature_if = lambda g, pm: sum(
        1 for x in pm.controller.battlefield if g.owner_of(x.card, pm.controller) is not pm.controller) < 3


@line("at the beginning of your end step, exile the bottom card of each opponent's library face down. for as long as "
      "those cards remain exiled, you may look at them, you may cast permanent spells from among them, and you may "
      "spend mana as though it were mana of any color to cast those spells.")
def _arvinox_end(card, data, text, m):
    def es(game, perm, **kw):
        ctrl = perm.controller
        for o in game.opponents(ctrl):
            if not o.library:
                continue
            c = o.library.pop(0)
            game.log(f"{ctrl.name} exilia boca abajo la carta del fondo de {o.name}")
            _ep_grant(game, ctrl, c, owner=o, how="any_color",
                      kinds=lambda x: _is_perm_card(x) and not x.is_land())
    _add_trig(card, "end_step", es)


@line("the owner of target nonenchantment permanent shuffles it into their library, then exiles the top card of "
      "their library. if it's a land card, they put it onto the battlefield. otherwise, they may cast it without "
      "paying its mana cost.")
def _audacious_swap(card, data, text, m):
    def _swap(game, ctrl, tg):
        if not _alive_in(game, tg):
            return
        holder = tg.controller
        real = getattr(tg.card, "_real", None) or tg.card
        own = game.owner_of(real, holder)
        holder.battlefield.remove(tg)
        game.note_departure(tg, "library")
        game.emit("other_leaves", perm=tg)
        if tg.card.on_leave:
            tg.card.on_leave(game, holder, tg)
        if getattr(tg.card, "_real", None) is not None:
            game._drop_proxy(tg.card)
        if not tg.is_token:
            co = game.commander_owner(real)
            if co is not None:
                co.command.append(real)
            else:
                own.library.append(real)
        game.rng.shuffle(own.library)
        game.log(f"{own.name} baraja {tg.name} en su biblioteca")
        if not own.library:
            return
        c = own.library.pop()
        game.log(f"{own.name} exilia {c.name}")
        if c.is_land():
            game.move_to_battlefield(c, own)
            return
        own.exile.append(c)

        def cast():
            if c in own.exile:
                own.exile.remove(c)
                _cast_free(game, own, c, on_fail=lambda: own.exile.append(c))
        _may(game, own, f"Audacious Swap: ¿lanzar {c.name} gratis?", cast)

    def eff(game, ctrl, targets=None):
        tg = next((t for t in (targets or []) if isinstance(t, Permanent) and "enchantment" not in t.card.types
                   and _alive_in(game, t)), None)
        if tg is not None:
            _swap(game, ctrl, tg)
            return
        cands = [pm for pl in game.players for pm in pl.battlefield
                 if "enchantment" not in pm.card.types and game.can_target(ctrl, pm)]
        _pick(game, ctrl, "Audacious Swap: permanente no encantamiento",
              [(_cdb()._tgt_label(game, pm), pm) for pm in cands], lambda t: _swap(game, ctrl, t),
              auto=lambda objs: max([pm for pm in objs if pm.controller is not ctrl] or [None],
                                    key=lambda pm: (not pm.card.is_land(), _mv(pm.card)) if pm else (0, 0)))
    card.on_cast_resolve = eff
    card.target_spec = "any_perm"
    _set_tag(card, "removal")


@line("whenever this creature mutates, exile cards from the top of your library until you exile x permanent cards, "
      "where x is the number of times this creature has mutated. put those permanent cards onto the battlefield.")
def _auspicious_starrix(card, data, text, m):
    def om(game, ctrl, perm):
        x = max(1, len(getattr(perm, "_mutate_stack", None) or [None, None]) - 1)
        hits = []
        while ctrl.library and len(hits) < x:
            c = ctrl.library.pop()
            if _is_perm_card(c):
                hits.append(c)
            else:
                ctrl.exile.append(c)
        for c in hits:
            game.move_to_battlefield(c, ctrl)
        game.log(f"Auspicious Starrix: {len(hits)} permanente(s) al campo")
    card.on_mutate = om


# --------------------------------------------------------------------------- #
# B
# --------------------------------------------------------------------------- #

@line("whenever you sacrifice another nontoken artifact or creature, exile it.")
def _bag_of_devouring(card, data, text, m):
    def sac(game, perm, subject=None, player=None, **kw):
        if subject is None or subject is perm or subject.is_token or player is not perm.controller:
            return
        if not ({"artifact", "creature"} & set(subject.card.types)):
            return
        c = getattr(subject.card, "_real", None) or subject.card
        for o in (game.owner_of(c, subject.controller), subject.controller):
            if _gy_exile(game, o, c):
                _ex_with(perm, c, o)
                game.log(f"Bag of Devouring exilia {c.name}")
                break
    _add_trig(card, "sacrificed", sac)


@line("whenever this creature attacks, defending player exiles two permanents they control.")
def _bane_of_bala_ged(card, data, text, m):
    def atk(game, perm, defender=None, **kw):
        dp = defender if isinstance(defender, Player) else getattr(defender, "controller", None)
        if dp is None or dp.lost:
            return

        def done(sel):
            for pm in sel:
                if _alive_in(game, pm):
                    game.exile_permanent(pm, "Bane of Bala Ged")
                    game.log(f"{dp.name} exilia {pm.name} (Bane of Bala Ged)")
        pool = list(dp.battlefield)
        _pick_cards(game, dp, "Bane of Bala Ged: exiliá dos permanentes tuyos", pool, 2, done,
                    auto=lambda objs: game._sacrifice_candidates(dp, "permanent", 2) or objs[:2],
                    minimum=min(2, len(pool)), label=lambda pm: _cdb()._tgt_label(game, pm))
    _add_trig(card, "attacks", atk)


@line("pray — once during each of your turns, you may cast a creature spell from among cards in your graveyard that "
      "were put there from anywhere other than the battlefield this turn.")
def _banon_pray(card, data, text, m):
    def grant(game, p, c, pm):
        if not c.is_creature() or c.cost is None or game.ap() is not p:
            return None
        if getattr(pm, "_pray_turn", None) == game.turn:
            return None
        if getattr(c, "_gy_turn", None) != game.turn or getattr(c, "_left_bf_turn", None) == game.turn:
            return None
        return {"mode": "gy_cast", "grant": True, "cast": True, "cost": c.cost, "after": "graveyard",
                "on_play": lambda g, pl, cc, _pm=pm: setattr(_pm, "_pray_turn", g.turn),
                "on_undo": lambda g, pl, cc, _pm=pm: setattr(_pm, "_pray_turn", None)}
    card.gy_cast_grant = grant


@line("note the mana value of each card as it's put into exile.")
def _bell_borca_note(card, data, text, m):
    def etb(game, ctrl, perm):
        game._track_exile = True
        perm._bb_seq = getattr(game, "_exile_seq", 0)
    _add_etb(card, etb)
    card.notes_exile = True


@line("~'s power is equal to the greatest number noted for it this turn.")
def _bell_borca_power(card, data, text, m):
    def dyn(game, pm):
        game._track_exile = True
        seq = getattr(pm, "_bb_seq", None)
        if seq is None:
            pm._bb_seq = seq = getattr(game, "_exile_seq", 0)
        vals = [_mv(c) for t, s, c in (game.__dict__.get("_exiled_log") or ()) if t == game.turn and s > seq]
        return max(vals, default=0)
    card.dyn_power = dyn


@line("{2}{w}{b}{g}, {t}, exile ~: search your library for any number of creature cards, put them onto the "
      "battlefield, then shuffle. activate only if you have 111 or more life.")
def _bilbo(card, data, text, m):
    def eff(game, ctrl, perm, targets=None):
        pool = sorted([c for c in ctrl.library if c.is_creature()], key=_value, reverse=True)

        def done(sel):
            for c in sel:
                if c in ctrl.library:
                    ctrl.library.remove(c)
                    game.move_to_battlefield(c, ctrl)
            game.rng.shuffle(ctrl.library)
            game.log(f"{ctrl.name} pone {len(sel)} criatura(s) de su biblioteca en el campo")
        _pick_cards(game, ctrl, "Bilbo: criaturas de tu biblioteca al campo", pool, len(pool), done,
                    auto=lambda objs: objs)
    _add_ability(card, {"cost": parse_cost("2WBG"), "tap": True, "exile_self": True,
                        "label": "Buscar criaturas al campo (111+ vida)", "effect": eff,
                        "only_if": lambda g, p: p.life >= 111})


@line("whenever you cast your first spell during each opponent's turn, look at the top card of that player's "
      "library, then exile it face down. you may play that card for as long as it remains exiled, and mana of any "
      "type can be spent to cast it.")
def _blightwing_bandit(card, data, text, m):
    def on_cast(game, perm, card=None, **kw):
        ctrl = perm.controller
        ap = game.ap()
        if card is None or ap is ctrl or ap not in game.opponents(ctrl):
            return
        if not _first_of_turn(game, ctrl, card, lambda c: True) or not ap.library:
            return
        c = ap.library.pop()
        game.log(f"{ctrl.name} exilia boca abajo la carta de arriba de {ap.name}")
        _ep_grant(game, ctrl, c, owner=ap, how="any_color")
    _add_trig(card, "cast", on_cast)


@line("you may have this creature enter as a copy of any creature card in a graveyard.")
def _body_double(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [c for pl in game.players for c in pl.graveyard if c.is_creature()]
        if not pool:
            return
        human = _human(game, ctrl)
        if human:
            perm.temp_pt[1] += 1000          # no muere por SBA mientras el humano elige

        def unguard():
            if human:
                perm.temp_pt[1] -= 1000
                game.sba()

        def become(c):
            if human:
                perm.temp_pt[1] -= 1000
            if not _alive_in(game, perm):
                return
            nc = _cdb()._b34_copy_into(game, perm, c, ctrl)
            game.log(f"{ctrl.name}: {card.name} entra como copia de {c.name}")
            if nc.on_etb:
                nc.on_etb(game, ctrl, perm)
            game.sba()
        _pick(game, ctrl, "Body Double: elegí qué criatura de un cementerio copiar",
              [(f"{c.name} {c.power}/{c.toughness}", c) for c in sorted(pool, key=_value, reverse=True)],
              become, allow_none=True, on_none=unguard, auto=lambda objs: max(objs, key=_value))
    card.on_etb = etb


@line("whenever another goblin you control is put into a graveyard from the battlefield, you may have this "
      "enchantment deal 1 damage to target player or planeswalker.")
def _boggart_shenanigans(card, data, text, m):
    def trig(game, perm, subject=None, player=None, **kw):
        if subject is None or subject is perm or player is not perm.controller or not subject.has_subtype("Goblin"):
            return
        ctrl = perm.controller
        cands = [o for o in game.opponents(ctrl) if not o.lost and not o.has_hexproof()] + \
                [pm for pl in game.players for pm in pl.battlefield if pm.is_planeswalker() and game.can_target(ctrl, pm)]

        def hit(t):
            game.deal_damage(perm, t, 1)
        _pick(game, ctrl, "Boggart Shenanigans: 1 de daño a un jugador o planeswalker (o ninguno)",
              [((_cdb()._tgt_label(game, t) if isinstance(t, Permanent) else f"{t.name} ({t.life} de vida)"), t)
               for t in cands], hit, allow_none=True,
              auto=lambda objs: min([o for o in objs if isinstance(o, Player)] or objs,
                                    key=lambda o: getattr(o, "life", 99)))
    _add_trig(card, "bf_to_gy", trig)


@line("exile up to five target creature cards from graveyards. an opponent separates those cards into two piles. put "
      "all cards from the pile of your choice onto the battlefield under your control and the rest into their "
      "owners' graveyards.")
def _boneyard_parley(card, data, text, m):
    def eff(game, ctrl, targets=None):
        if not _gy_targetable(game):
            return
        pool = sorted([(c, pl) for pl in game.players for c in pl.graveyard if c.is_creature()],
                      key=lambda x: _value(x[0]), reverse=True)
        opps = [o for o in game.opponents(ctrl) if not o.lost]
        if not pool or not opps:
            return

        def chosen(sel):
            ex = []
            for c, pl in sel:
                if _gy_exile(game, pl, c):
                    ex.append((c, pl))
            if not ex:
                return

            def with_opp(opp):
                piles = [[], []]

                def put_piles():
                    def choose(i):
                        for k, pile in enumerate(piles):
                            for c, pl in pile:
                                if c not in pl.exile:
                                    continue
                                pl.exile.remove(c)
                                if k == i:
                                    if pl is not ctrl:
                                        _set_owner(c, pl, ctrl)
                                    game.move_to_battlefield(c, ctrl)
                                else:
                                    pl.graveyard.append(c)
                                    game.emit("to_graveyard", player=pl, card=c)
                        game.log(f"{ctrl.name} se queda con la pila {i + 1}")
                    labels = [", ".join(c.name for c, _p in p) or "(vacía)" for p in piles]
                    _pick(game, ctrl, "Boneyard Parley: elegí una pila", [
                        (f"Pila 1: {labels[0]}", 0), (f"Pila 2: {labels[1]}", 1)], choose,
                        auto=lambda objs: max(objs, key=lambda i: sum(_mv(c) for c, _p in piles[i])))

                if _human(game, opp):
                    def step(it, nxt):
                        _pick(game, opp, f"Boneyard Parley: ¿en qué pila va {it[0].name}?",
                              [("Pila 1", 0), ("Pila 2", 1)], lambda k: (piles[k].append(it), nxt()))
                    _seq(ex, step, put_piles)
                    return
                # el rival arma las pilas lo más parejas posible (en valor)
                for it in sorted(ex, key=lambda x: _mv(x[0]), reverse=True):
                    k = 0 if sum(_mv(c) for c, _p in piles[0]) <= sum(_mv(c) for c, _p in piles[1]) else 1
                    piles[k].append(it)
                put_piles()
            _pick(game, ctrl, "Boneyard Parley: elegí el rival que separa las pilas",
                  [(o.name, o) for o in opps], with_opp)
        _pick_cards(game, ctrl, "Boneyard Parley: criaturas de cementerios a exiliar", pool, 5, chosen,
                    label=lambda x: f"{x[0].name} (VM {_mv(x[0])}) · {x[1].name}")
    card.on_cast_resolve = eff
    _set_tag(card, "reanimate")


def _flicker(game, pm):
    """Exilia `pm` y devuelve (carta, dueño, zona) para regresarla (None si era ficha)."""
    holder = pm.controller
    card = getattr(pm.card, "_real", None) or pm.card
    owner = game.owner_of(card, holder)
    tok = pm.is_token
    game.exile_permanent(pm)
    if tok:
        return None
    for z in (owner.exile, holder.exile, owner.command):
        if card in z:
            return card, owner, z
    return None


def _unflicker(game, info, tapped=False):
    if info is None:
        return None
    card, owner, z = info
    if card not in z or owner.lost:
        return None
    z.remove(card)
    pm = game.move_to_battlefield(card, owner)
    if pm is not None and tapped:
        pm.tapped = True
    return pm


@line("whenever ~ deals combat damage to a player, exile any number of target nonland permanents you control, then "
      "return those cards to the battlefield under their owner's control.")
def _brago(card, data, text, m):
    def cd(game, perm, **kw):
        ctrl = perm.controller
        pool = [pm for pm in ctrl.battlefield if not pm.card.is_land() and game.can_target(ctrl, pm)]

        def done(sel):
            infos = [_flicker(game, pm) for pm in sel if _alive_in(game, pm)]
            for inf in infos:
                _unflicker(game, inf)
            game.log(f"Brago parpadea {len(sel)} permanente(s)")
        _pick_cards(game, ctrl, "Brago: permanentes no tierra a parpadear", pool, len(pool), done,
                    auto=lambda objs: [pm for pm in objs if not pm.is_token and pm is not perm and (
                        pm.card.on_etb is not None or pm.tapped) and not ctrl.is_commander(pm.card)],
                    label=lambda pm: _cdb()._tgt_label(game, pm))
    _add_trig(card, "combat_damage_to_player", cd)


@line("at the beginning of your end step, exile the top card of each opponent's library. you may play those cards "
      "for as long as they remain exiled. if you cast a spell this way, you may spend mana as though it were mana of "
      "any color to cast it.")
def _brainstealer_end(card, data, text, m):
    def es(game, perm, **kw):
        ctrl = perm.controller
        for o in game.opponents(ctrl):
            for c in _exile_top(game, o, 1):
                game.log(f"{ctrl.name} exilia {c.name} de {o.name} (Brainstealer Dragon)")
                _ep_grant(game, ctrl, c, owner=o, how="any_color")
    _add_trig(card, "end_step", es)


@line("whenever a nonland permanent an opponent owns enters the battlefield under your control, they lose life "
      "equal to its mana value.")
def _brainstealer_etb(card, data, text, m):
    def et(game, perm, subject=None, **kw):
        if subject is None or subject.controller is not perm.controller or subject.card.is_land():
            return
        c = getattr(subject.card, "_real", None) or subject.card
        own = game.owner_of(c, subject.controller)
        if own is perm.controller or own not in game.opponents(perm.controller) or subject.is_token:
            return
        n = _mv(c)
        if n:
            own.life -= n
            game.log(f"{own.name} pierde {n} de vida (Brainstealer Dragon)")
    _add_trig(card, "etb", et)


@line("when this creature enters, if you cast it from your hand, tap all nonblue creatures. those creatures don't "
      "untap during their controllers' next untap steps.")
def _breaching_leviathan(card, data, text, m):
    def etb(game, ctrl, perm):
        if not (getattr(perm, "_was_cast", False) and getattr(perm, "_cast_from_hand", False)):
            return
        n = 0
        for pl in game.players:
            for pm in pl.battlefield:
                if pm.is_creature() and "U" not in _obj_colors(pm.card):
                    pm.tapped = True
                    pm.frozen = True
                    n += 1
        game.log(f"Breaching Leviathan gira {n} criatura(s) no azules (no se enderezan)")
    _add_etb(card, etb)


def _obj_colors(card):
    from engine import _obj_colors as oc
    return oc(card)


@line("whenever one or more pirates you control deal damage to your opponents, exile the top card of each of those "
      "opponents' libraries. you may play those cards this turn, and you may spend mana as though it were mana of any "
      "color to cast those spells.")
def _breeches(card, data, text, m):
    def dmg(game, perm, source=None, target=None, amount=0, combat=False, **kw):
        ctrl = perm.controller
        if amount <= 0 or not isinstance(target, Player) or target not in game.opponents(ctrl):
            return
        if not isinstance(source, Permanent) or source.controller is not ctrl or not source.has_subtype("Pirate"):
            return
        key = (game.turn, getattr(game, "_dmg_step", 0)) if combat else (game.turn, getattr(game, "_res_seq", 0))
        done = perm.__dict__.setdefault("_fxb_batch", set())
        if (key, id(target)) in done:
            return
        done.add((key, id(target)))
        for c in _exile_top(game, target, 1):
            game.log(f"{ctrl.name} exilia {c.name} de {target.name} (Breeches)")
            _ep_grant(game, ctrl, c, owner=target, how="any_color", until=game.turn)
    _add_trig(card, "__x_damage", dmg)


@line("whenever ~ attacks or blocks, you may attach to it any number of auras on the battlefield and you may put "
      "onto the battlefield attached to it any number of aura cards that could enchant it from your graveyard and/or "
      "hand.")
def _bruna_light(card, data, text, m):  # noqa: C901
    def can_enchant(c, perm):
        if "aura" not in {s.lower() for s in c.subtypes} or "curse" in (c.tags or ()):
            return False
        ew = getattr(c, "enchant_what", None)
        if ew is None:
            kinds = getattr(c, "aura_enchant_kinds", None)
            return not kinds or "creature" in kinds
        if "creature" not in ew and "permanent" not in ew:
            return False
        if "opponent controls" in ew or "you don't control" in ew:
            return False
        return True

    def run(game, perm):
        ctrl = perm.controller
        if not _alive_in(game, perm):
            return
        on_bf = [pm for pl in game.players for pm in pl.battlefield
                 if "aura" in {s.lower() for s in pm.card.subtypes} and getattr(pm, "enchanting", None) is not perm
                 and can_enchant(pm.card, perm)]
        cards_ = [(c, "graveyard") for c in ctrl.graveyard if can_enchant(c, perm)] + \
                 [(c, "hand") for c in ctrl.hand if can_enchant(c, perm)]

        def move(sel):
            for pm in sel:
                if _alive_in(game, pm) and _alive_in(game, perm):
                    pm.enchanting = perm
                    _cdb()._grant_to_host(game, pm, perm)
                    game.log(f"{pm.name} se anexa a {perm.name}")

            def put(selc):
                for c, z in selc:
                    src = ctrl.graveyard if z == "graveyard" else ctrl.hand
                    if c not in src or not _alive_in(game, perm):
                        continue
                    src.remove(c)
                    if z == "graveyard":
                        game.emit("leaves_graveyard", player=ctrl, card=c)
                    c._on_enter_once = (lambda g, apm, _h=perm: setattr(apm, "_force_host", _h))
                    game.move_to_battlefield(c, ctrl)
                    game.log(f"{c.name} entra anexada a {perm.name}")
            _pick_cards(game, ctrl, "Bruna: Auras de tu cementerio/mano a anexarle", cards_, len(cards_), put,
                        auto=lambda objs: [x for x in objs if "removal" not in (x[0].tags or ())],
                        label=lambda x: f"{x[0].name} · {'cementerio' if x[1] == 'graveyard' else 'mano'}")
        _pick_cards(game, ctrl, "Bruna: Auras del campo a anexarle", on_bf, len(on_bf), move,
                    auto=lambda objs: [pm for pm in objs if pm.controller is ctrl and "removal" not in (pm.card.tags or ())
                                       and getattr(pm, "enchanting", None) is None],
                    label=lambda pm: f"{pm.name} · {pm.controller.name}")
    _add_trig(card, "attacks", lambda g, perm, **kw: run(g, perm))
    _add_trig(card, "blocks", lambda g, perm, **kw: run(g, perm))


@line("descend 8 — when you cast this spell, if there are eight or more permanent cards in your graveyard, copy this "
      "spell twice. you may choose new targets for the copies.")
def _bygone_marvels(card, data, text, m):
    def ct(game, player, _card=card):
        if sum(1 for c in player.graveyard if _is_perm_card(c)) < 8:
            return
        obj = next((o for o in reversed(game.stack) if getattr(o, "source", None) is _card
                    and str(getattr(o, "label", "")).startswith("spell:")), None)
        if obj is None:
            return
        game.copy_spell_on_stack(obj, controller=player)
        game.copy_spell_on_stack(obj, controller=player)
    card.cast_trigger = ct


_CAIRN_KWS = ("flying", "fear", "first_strike", "double_strike", "deathtouch", "haste", "lifelink", "reach",
              "trample", "shroud", "vigilance")


@line("as long as a creature card with flying is in a graveyard, this creature has flying. the same is true for "
      "fear, first strike, double strike, deathtouch, haste, landwalk, lifelink, protection, reach, trample, shroud, "
      "and vigilance.")
def _cairn_wanderer(card, data, text, m):
    def gy_cr(pm):
        return [c for pl in pm.game.players for c in pl.graveyard if c.is_creature()]

    conds = []
    for kw in _CAIRN_KWS:
        conds.append((kw, lambda pm, _k=kw: any(_k in (c.keywords or ()) for c in gy_cr(pm))))
    for kw in ("swampwalk", "islandwalk", "forestwalk", "mountainwalk", "plainswalk", "desertwalk",
               "nonbasic_landwalk", "legendary_landwalk"):
        conds.append((kw, lambda pm, _k=kw: any(_k in (c.keywords or ()) for c in gy_cr(pm))))
    card.cond_keywords = tuple(getattr(card, "cond_keywords", None) or ()) + tuple(conds)
    card.dyn_prot = lambda g, pm: {q for pl in g.players for c in pl.graveyard if c.is_creature()
                                   for q in (getattr(c, "prot_from", ()) or ())}


@line("exile cannon — when this creature enters from a graveyard, exile up to one target nonland permanent.")
def _canoptek_tomb_sentinel(card, data, text, m):
    def etb(game, ctrl, perm):
        if not getattr(perm, "_from_gy", False):
            return
        cands = [pm for pl in game.players for pm in pl.battlefield
                 if not pm.card.is_land() and pm is not perm and game.can_target(ctrl, pm)]

        def ex(t):
            if _alive_in(game, t):
                game.exile_permanent(t, "Canoptek Tomb Sentinel")
                game.log(f"{t.name} es exiliado (Exile Cannon)")
        _pick(game, ctrl, "Exile Cannon: exiliá hasta un permanente no tierra",
              [(_cdb()._tgt_label(game, pm), pm) for pm in cands], ex, allow_none=True,
              auto=lambda objs: max([pm for pm in objs if pm.controller is not ctrl] or [None],
                                    key=lambda pm: _mv(pm.card) if pm else -1))
    _add_etb(card, etb)


@line("at the beginning of your end step, choose target artifact or creature card in an opponent's graveyard that "
      "was put there from their library this turn. put it onto the battlefield under your control.")
def _captain_nghathrod(card, data, text, m):
    def es(game, perm, **kw):
        ctrl = perm.controller
        if not _gy_targetable(game):
            return
        pool = [(c, o) for o in game.opponents(ctrl) for c in o.graveyard
                if ({"artifact", "creature"} & set(c.types)) and getattr(c, "_from_lib_turn", None) == game.turn]
        pool.sort(key=lambda x: _value(x[0]), reverse=True)
        _pick(game, ctrl, "Captain N'ghathrod: carta a poner bajo tu control",
              [(f"{c.name} · {o.name}", (c, o)) for c, o in pool],
              lambda co: _reanimate(game, ctrl, co[0], co[1]), kind="reanimate")
    _add_trig(card, "end_step", es)


@line("whenever ~ attacks, return up to one target permanent card with mana value less than or equal to ~'s power "
      "from your graveyard to the battlefield.")
def _carmen(card, data, text, m):
    def atk(game, perm, **kw):
        ctrl = perm.controller
        if not _gy_targetable(game):
            return
        pw = perm.power
        pool = sorted([c for c in ctrl.graveyard if _is_perm_card(c) and _mv(c) <= pw], key=_value, reverse=True)
        _pick(game, ctrl, f"Carmen: carta de permanente con VM ≤ {pw} al campo",
              [(f"{c.name} (VM {_mv(c)})", c) for c in pool], lambda c: _reanimate(game, ctrl, c),
              allow_none=True, kind="reanimate")
    _add_trig(card, "attacks", atk)


@line("when this creature enters, reveal the top five cards of your library. put a land card from among them onto "
      "the battlefield and the rest into your graveyard.")
def _cavalier_of_thorns_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        top = _exile_top(game, ctrl, 5)
        game.log(f"{ctrl.name} revela " + ", ".join(c.name for c in top))
        lands = [c for c in top if c.is_land()]

        def done(pick=None):
            for c in top:
                if c is pick:
                    game.move_to_battlefield(c, ctrl)
                else:
                    ctrl.graveyard.append(c)
                    game.emit("to_graveyard", player=ctrl, card=c)
        if not lands:
            done()
            return
        _pick(game, ctrl, "Cavalier of Thorns: tierra al campo", [(c.name, c) for c in lands], done,
              auto=lambda objs: objs[0])
    _add_etb(card, etb)


@line("when this creature dies, you may exile it. if you do, put another target card from your graveyard on top of "
      "your library.")
def _cavalier_of_thorns_dies(card, data, text, m):
    def dies(game, perm, self_death=False, **kw):
        if not self_death:
            return
        ctrl = perm.controller
        c = getattr(perm.card, "_real", None) or perm.card
        own = game.owner_of(c, ctrl)
        if c not in own.graveyard:
            return

        def go():
            if not _gy_exile(game, own, c):
                return
            if not _gy_targetable(game):
                return
            pool = sorted([x for x in ctrl.graveyard if x is not c], key=_value, reverse=True)

            def top(x):
                if _gy_remove(game, ctrl, x):
                    ctrl.library.append(x)
                    game.log(f"{ctrl.name} pone {x.name} en la cima de su biblioteca")
            _pick(game, ctrl, "Cavalier of Thorns: carta de tu cementerio a la cima de tu biblioteca",
                  [(x.name, x) for x in pool], top, kind="reanimate")
        _may(game, ctrl, "Cavalier of Thorns: ¿exiliarlo para poner una carta del cementerio arriba?", go,
             auto=lambda: any(x is not c for x in ctrl.graveyard))
    _add_trig(card, "death", dies)


@line("{3}{b}{b}, {t}, sacrifice x other creatures: return x target creature cards from your graveyard to the "
      "battlefield.")
def _champion_of_stray_souls(card, data, text, m):
    def mx(game, perm):
        c = perm.controller
        return min(sum(1 for pm in c.creatures() if pm is not perm), sum(1 for x in c.graveyard if x.is_creature()))

    def auto_x(game, perm):
        c = perm.controller
        fod = [pm for pm in c.creatures() if pm is not perm and (pm.is_token or pm.power <= 1)
               and not c.is_commander(pm.card)]
        return min(len(fod), sum(1 for x in c.graveyard if x.is_creature() and _mv(x) >= 3))

    def pay(game, perm):
        c = perm.controller
        x = getattr(game, "_ability_x", 0) or 0
        pref = game._hpref(c) if hasattr(game, "_hpref") else None
        chosen = [v for v in ((pref or {}).get("sac") or []) if v in c.battlefield and v is not perm][:x]
        rest = sorted([pm for pm in c.creatures() if pm is not perm and pm not in chosen],
                      key=lambda pm: (not pm.is_token, c.is_commander(pm.card), pm.power + pm.toughness))
        for v in (chosen + rest)[:x]:
            game.to_graveyard(v, "coste: sacrificio")

    def eff(game, ctrl, perm, targets=None):
        x = getattr(game, "_ability_x", 0) or 0
        if not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if c.is_creature()], key=_value, reverse=True)
        _pick_cards(game, ctrl, f"Champion of Stray Souls: {x} criatura(s) al campo", pool, x,
                    lambda sel: [_reanimate(game, ctrl, c) for c in sel], minimum=min(x, len(pool)))
    _add_ability(card, {"cost": parse_cost("3BB"), "tap": True, "x_free": mx, "x_auto": auto_x,
                        "can": lambda g, pm: mx(g, pm) >= 1, "pay": pay,
                        "ai": lambda g, me, pm: auto_x(g, pm) >= 1,
                        "label": "Sacrificar X: devolver X criaturas", "effect": eff})


@line("−x: ~ deals x damage to target creature or planeswalker. if a permanent dealt damage this way would die "
      "this turn, exile it instead.")
def _chandra_awakened_minus_x(card, data, text, m):
    from engine import LoyaltyX

    def eff(game, ctrl, perm):
        x = getattr(perm, "_loy_x", 0) or 0
        cands = [pm for pl in game.players for pm in pl.battlefield
                 if (pm.is_creature() or pm.is_planeswalker()) and game.can_target(ctrl, pm)]

        def hit(t):
            if not _alive_in(game, t):
                return
            t._die_exile_turn = game.turn
            game.deal_damage(perm, t, x)
            game.log(f"Chandra hace {x} de daño a {t.name}")
        _pick(game, ctrl, f"Chandra −{x}: criatura o planeswalker", [(_cdb()._tgt_label(game, pm), pm) for pm in cands],
              hit, auto=lambda objs: max([pm for pm in objs if pm.controller is not ctrl] or objs,
                                         key=lambda pm: (pm.toughness - pm.damage <= x if pm.is_creature() else
                                                         pm.counters.get("loyalty", 0) <= x, _mv(pm.card))))

    def x_auto(game, ctrl, perm):
        loy = perm.counters.get("loyalty", 0)
        best = None
        for o in game.opponents(ctrl):
            for pm in o.battlefield:
                if not game.can_target(ctrl, pm):
                    continue
                need = (pm.toughness - pm.damage) if pm.is_creature() else (
                    pm.counters.get("loyalty", 0) if pm.is_planeswalker() else None)
                if need is None or need < 1 or need >= loy:
                    continue
                if best is None or _mv(pm.card) > best[0]:
                    best = (_mv(pm.card), need)
        return best[1] if best else 0
    eff._x_auto = x_auto
    card.loyalty_abilities = tuple(card.loyalty_abilities or ()) + ((LoyaltyX(), eff),)
    card.loyalty_texts = tuple(card.loyalty_texts or ()) + (
        "Chandra deals X damage to target creature or planeswalker. If a permanent dealt damage this way would die "
        "this turn, exile it instead.",)


@line("exile any number of target creatures controlled by different players. for each creature exiled this way, its "
      "controller reveals cards from the top of their library until they reveal a creature card, puts that card "
      "onto the battlefield, then puts the rest on the bottom of their library in a random order.")
def _chaos_mutation(card, data, text, m):
    def eff(game, ctrl, targets=None):
        sel = []

        def step(pl, nxt):
            cands = [pm for pm in pl.battlefield if pm.is_creature() and game.can_target(ctrl, pm)]
            if not cands:
                nxt()
                return
            _pick(game, ctrl, f"Chaos Mutation: criatura de {'vos' if pl is ctrl else pl.name} (o ninguna)",
                  [(_cdb()._tgt_label(game, pm), pm) for pm in cands], lambda pm: (sel.append(pm), nxt()),
                  allow_none=True, on_none=nxt,
                  auto=((lambda objs: max(objs, key=lambda pm: (pm.power + pm.toughness, _mv(pm.card))))
                        if pl is not ctrl else (lambda objs: None)))

        def done():
            for pm in sel:
                if not _alive_in(game, pm):
                    continue
                owner_ctrl = pm.controller
                game.exile_permanent(pm, "Chaos Mutation")
                hit, rest = _exile_until(game, owner_ctrl, lambda c: c.is_creature())
                if hit is not None:
                    game.move_to_battlefield(hit, owner_ctrl)
                    game.log(f"{owner_ctrl.name} revela {hit.name} y lo pone en el campo")
                _bottom_random(game, owner_ctrl, rest)
        _seq([p for p in game.players if not p.lost], step, done)
    card.on_cast_resolve = eff
    _set_tag(card, "removal")


@line("whenever a creature with toughness 4 or greater is put into your graveyard from the battlefield, you may "
      "exile it.")
def _colfenors_urn_exile(card, data, text, m):
    def trig(game, perm, subject=None, player=None, **kw):
        ctrl = perm.controller
        if subject is None or subject.is_token or not subject.is_creature() or subject.toughness < 4:
            return
        c = getattr(subject.card, "_real", None) or subject.card
        own = game.owner_of(c, player)
        if own is not ctrl or c not in own.graveyard:
            return

        def go():
            if _gy_exile(game, own, c):
                _ex_with(perm, c, own)
                game.log(f"Colfenor's Urn exilia {c.name}")
        _may(game, ctrl, f"Colfenor's Urn: ¿exiliar {c.name}?", go)
    _add_trig(card, "bf_to_gy", trig)


@line("at the beginning of the end step, if three or more cards have been exiled with this artifact, sacrifice it. "
      "if you do, return those cards to the battlefield under their owner's control.")
def _colfenors_urn_return(card, data, text, m):
    def es(game, perm, **kw):
        if len(_exiled_with(perm)) < 3 or not _alive_in(game, perm):
            return
        cs = list(_exiled_with(perm))
        game.to_graveyard(perm, "sacrificio (Colfenor's Urn)")
        for c, o in cs:
            if _take_from_exile(game, c, o):
                game.move_to_battlefield(c, o)
        game.log(f"Colfenor's Urn devuelve {len(cs)} carta(s) al campo")
    _add_trig(card, "each_end_step", es)


@line("whenever one or more creature cards are put into your graveyard from your library, put one of them onto the "
      "battlefield.")
def _colossal_grave_reaver(card, data, text, m):
    def trig(game, perm, card=None, player=None, **kw):
        ctrl = perm.controller
        if card is None or player is not ctrl or not card.is_creature() or \
                getattr(card, "_from_lib_turn", None) != game.turn:
            return
        b = getattr(card, "_evt_batch", None)
        done = perm.__dict__.setdefault("_fxb_batch", set())
        if b in done:
            return
        done.add(b)
        pool = [c for c in ctrl.graveyard if c.is_creature() and getattr(c, "_evt_batch", None) == b
                and getattr(c, "_from_lib_turn", None) == game.turn]
        _pick(game, ctrl, "Colossal Grave-Reaver: criatura al campo", [(c.name, c) for c in pool],
              lambda c: _reanimate(game, ctrl, c), auto=lambda objs: max(objs, key=_value), kind="reanimate")
    _add_trig(card, "to_graveyard", trig)


@line("whenever you discard one or more nonland cards, you may exile one of them from your graveyard. if you do, you "
      "may cast it this turn.")
def _conspiracy_theorist(card, data, text, m):
    def trig(game, perm, card=None, player=None, **kw):
        ctrl = perm.controller
        if card is None or card.is_land() or player is not ctrl:
            return
        b = getattr(card, "_evt_batch", None)
        done = perm.__dict__.setdefault("_fxb_batch", set())
        if b in done:
            return
        done.add(b)
        pool = [c for c in ctrl.graveyard if not c.is_land() and getattr(c, "_evt_batch", None) == b
                and getattr(c, "_discarded_turn", None) == game.turn]

        def go(c):
            if _gy_exile(game, ctrl, c):
                _ep_grant(game, ctrl, c, until=game.turn)
                game.log(f"{ctrl.name} exilia {c.name}: puede lanzarla este turno")
        _pick(game, ctrl, "Conspiracy Theorist: exiliá una (podés lanzarla este turno)",
              [(c.name, c) for c in pool], go, allow_none=True, auto=lambda objs: max(objs, key=_value))
    _add_trig(card, "discarded", trig)


@line("choose up to four target creature cards in your graveyard that were put there from the battlefield this "
      "turn. return them to the battlefield.")
def _continue(card, data, text, m):
    def eff(game, ctrl, targets=None):
        if not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if c.is_creature() and getattr(c, "_left_bf_turn", None) == game.turn],
                      key=_value, reverse=True)
        _pick_cards(game, ctrl, "Continue?: criaturas que vuelven al campo", pool, 4,
                    lambda sel: [_reanimate(game, ctrl, c) for c in sel])
    card.on_cast_resolve = eff
    _set_tag(card, "reanimate")


@line("if a permanent you control would be put into a graveyard from the battlefield this turn, exile it instead. "
      "return it to the battlefield under its owner's control at the beginning of the next end step.")
def _cosmic_intervention(card, data, text, m):
    def eff(game, ctrl, targets=None):
        def back(g, c, owner):
            def ret(gg, _c=c, _o=owner):
                if _c in _o.exile and not _o.lost:
                    _o.exile.remove(_c)
                    gg.move_to_battlefield(_c, _o)
                    gg.log(f"{_c.name} vuelve al campo (Cosmic Intervention)")
            g.delayed_end.append(ret)
        ctrl._bf_gy_exile = (game.turn, back)
        game.log(f"{ctrl.name}: este turno sus permanentes se exilian en vez de ir al cementerio")
    card.on_cast_resolve = eff
    _set_tag(card, "protection")


@line("when this creature enters, if you cast it, the next instant or sorcery spell you cast this turn has storm.")
def _crackling_spellslinger(card, data, text, m):
    def etb(game, ctrl, perm):
        if getattr(perm, "_was_cast", False):
            ctrl._storm_next = game.turn
            game.log(f"{ctrl.name}: su próximo instantáneo o conjuro este turno tiene storm")
    _add_etb(card, etb)


@pattern(r"enchant ((?:creature|land|artifact|planeswalker|player|opponent|permanent|enchantment|vehicle|"
         r"forest|plains|island|swamp|mountain|nonbasic|basic|[a-z]+ creature)[a-z ,']*)")
def _enchant_what(card, data, text, m):
    """La línea "Enchant …" de un Aura: qué puede encantar (Bruna, Gryff's Boon…). "Enchant creature an
    opponent controls / you don't control": el huésped se elige entre las criaturas de los rivales."""
    card.enchant_what = m.group(1)
    if re.fullmatch(r"creature (?:an opponent controls|you don't control)", m.group(1)) and card.on_etb is not None:
        orig = card.on_etb

        def etb(game, ctrl, perm, _o=orig):
            if perm.__dict__.get("_force_host") is not None:
                _o(game, ctrl, perm)
                return
            cands = [pm for o in game.opponents(ctrl) for pm in o.battlefield
                     if pm.is_creature() and game.can_target(ctrl, pm)]
            if not cands:
                _o(game, ctrl, perm)
                return

            def host(h):
                perm._force_host = h
                _o(game, ctrl, perm)
            if _human(game, ctrl) and len(cands) > 1:
                perm._awaiting_host = True
            _pick(game, ctrl, f"{perm.name}: elegí a qué criatura rival anexarla",
                  [(_cdb()._tgt_label(game, pm), pm) for pm in cands], host,
                  auto=lambda objs: max(objs, key=lambda pm: (pm.power, pm.toughness)))
        card.on_etb = etb


# --------------------------------------------------------------------------- #
# habilidades prestadas ("has all activated abilities of …")
# --------------------------------------------------------------------------- #

def _sync_shared(game, src, targets, source_cards, mana=False):
    """`src` (permanente) otorga a cada permanente de `targets` las habilidades activadas de
    `source_cards`. Las entradas llevan `fxb_share=(uid fuente, id carta, i)` y `grant_ok`, así
    que dejan de servir solas si la fuente se va o la carta deja de calificar."""
    want_keys = set()
    for tgt in targets:
        want = []
        for c in source_cards:
            for i, ab in enumerate(getattr(c, "activated_abilities", ()) or ()):
                if ab.get("fxb_share") is not None or ab.get("granted_by") is not None:
                    continue
                key = (src.uid, id(c), i)
                want.append((key, ab))
                want_keys.add((tgt.uid, key))
        cur = list(tgt.card.activated_abilities or ())
        keep = [a for a in cur if not (a.get("fxb_share") and a["fxb_share"][0] == src.uid
                                       and (tgt.uid, a["fxb_share"]) not in want_keys)]
        have = {a["fxb_share"] for a in keep if a.get("fxb_share")}
        for key, ab in want:
            if key in have:
                continue
            keep.append(dict(ab, fxb_share=key, fxb_target=tgt.uid,
                             grant_ok=(lambda g, pm, _s=src, _k=key: _alive_in(g, _s) and
                                       (pm.uid, _k) in getattr(_s, "_fxb_share_keys", ()))))
        if len(keep) != len(cur) or any(a is not b for a, b in zip(keep, cur)):
            tgt.card.activated_abilities = tuple(keep)
        if mana:
            _grant_mana(game, src, tgt, source_cards)
    src._fxb_share_keys = want_keys


def _grant_mana(game, src, tgt, source_cards):
    """Habilidades de maná de tierras prestadas a un permanente (Steward of the Harvest)."""
    lands = [c for c in source_cards if getattr(c, "produces", None) is not None]
    card = tgt.card
    base = card.__dict__.get("_fxb_base_produces", card.produces)
    if "_fxb_base_produces" not in card.__dict__:
        card._fxb_base_produces = card.produces
        card._fxb_base_cond = getattr(card, "_cond_mana", False)

    def prod(perm, pl, _b=base, _s=src, _ls=tuple(lands), _uid=tgt.uid):
        out = dict(_b(perm, pl) or {}) if _b is not None else {}
        g = getattr(perm, "game", None) if perm is not None else None
        if perm is not None and perm.uid == _uid and g is not None and _alive_in(g, _s) and perm.controller is _s.controller:
            for c in _ls:
                try:
                    for k, v in (c.produces(perm, pl) or {}).items():
                        out[k] = max(out.get(k, 0), v)
                except Exception:  # noqa: BLE001
                    pass
        return out
    card.produces = prod
    card._cond_mana = True


# --------------------------------------------------------------------------- #
# C (cont.) / D / E / F
# --------------------------------------------------------------------------- #

@line("shuffle your library, then reveal cards from the top of it until you reveal a nonland card. exile that card "
      "and put the rest on the bottom of your library in a random order. you may cast the exiled card without paying "
      "its mana cost.")
def _creative_technique(card, data, text, m):
    def eff(game, ctrl, targets=None):
        game.rng.shuffle(ctrl.library)
        hit, rest = _exile_until(game, ctrl, lambda c: not c.is_land())
        _bottom_random(game, ctrl, rest)
        if hit is None:
            return
        ctrl.exile.append(hit)
        game.log(f"{ctrl.name} exilia {hit.name} (Creative Technique)")

        def cast():
            if hit in ctrl.exile:
                ctrl.exile.remove(hit)
                _cast_free(game, ctrl, hit, on_fail=lambda: ctrl.exile.append(hit))
        _may(game, ctrl, f"Creative Technique: ¿lanzar {hit.name} gratis?", cast)
    card.on_cast_resolve = eff


@line("whenever a face-down creature you control dies, exile it if it's an instant or sorcery card. you may cast "
      "that card until the end of your next turn.")
def _cryptic_pursuit(card, data, text, m):
    def died(game, perm, subject=None, player=None, **kw):
        ctrl = perm.controller
        if subject is None or player is not ctrl or getattr(subject.card, "_fd_kind", None) is None:
            return
        real = getattr(subject.card, "_real", None)
        if real is None or not _is_IS(real):
            return
        own = game.owner_of(real, ctrl)
        if _gy_exile(game, own, real):
            _ep_grant(game, ctrl, real, owner=own, cond=_until_end_of_next_turn(game, ctrl))
            game.log(f"{real.name} se exilia: {ctrl.name} puede lanzarla hasta el fin de su próximo turno")
    _add_trig(card, "death", died)


@line('{1}{u}, exile another nontoken artifact creature you control: ~ becomes a copy of the exiled creature, except '
      'it has "whenever this creature deals combat damage to a player, draw cards equal to its base power."')
def _curie(card, data, text, m):
    def pool(game, perm):
        return [pm for pm in perm.controller.battlefield if pm is not perm and not pm.is_token
                and pm.is_creature() and "artifact" in pm.card.types]

    def pay(game, perm):
        cands = pool(game, perm)
        if not cands:
            return
        best = max(cands, key=lambda pm: ((getattr(pm.card, "_real", None) or pm.card).power, _mv(pm.card)))
        real = getattr(best.card, "_real", None) or best.card
        perm._curie_src = real
        game.exile_permanent(best, "coste (Curie)")

    def eff(game, ctrl, perm, targets=None):
        src = perm.__dict__.pop("_curie_src", None)
        if src is None or not _alive_in(game, perm):
            return
        nc = _cdb()._b34_copy_into(game, perm, src, ctrl)

        def cd(g, pm, **kw):
            base = getattr(pm.card, "power", 0) or 0
            if base > 0:
                pm.controller.draw(base, g)
                g.log(f"{pm.controller.name} roba {base} (poder base de {pm.name})")
        _add_trig(nc, "combat_damage_to_player", cd)
        game.log(f"{perm.name}: Curie se convierte en copia de {src.name}")
    _add_ability(card, {"cost": parse_cost("1U"), "label": "Exiliar artefacto criatura: copiarlo",
                        "can": lambda g, pm: bool(pool(g, pm)), "pay": pay, "effect": eff,
                        "ai": lambda g, me, pm: any((getattr(x.card, "_real", None) or x.card).power >= 3
                                                    for x in pool(g, pm))})


@line("whenever a nontoken creature enchanted player controls dies, exile it and you create a 1/2 green spider "
      "creature token with reach.")
def _curse_of_clinging_webs(card, data, text, m):
    def died(game, perm, subject=None, player=None, **kw):
        ep = getattr(perm, "enchanting_player", None)
        if subject is None or ep is None or player is not ep or subject.is_token:
            return
        real = getattr(subject.card, "_real", None) or subject.card
        _gy_exile(game, game.owner_of(real, player), real)
        _cards().make_token(game, perm.controller, "Spider", 1, 2, kw=("reach",), subtypes=("Spider",), colors=("G",))
    _add_trig(card, "death", died)


@line("at the beginning of enchanted player's upkeep, that player reveals cards from the top of their library until "
      "they reveal a creature card. put that card onto the battlefield under your control. that player puts the rest "
      "of the revealed cards into their graveyard.")
def _curse_of_unbinding(card, data, text, m):
    def up(game, perm, active=None, **kw):
        ep = getattr(perm, "enchanting_player", None)
        if ep is None or active is not ep:
            return
        hit, rest = _exile_until(game, ep, lambda c: c.is_creature())
        for c in rest:
            ep.graveyard.append(c)
            c._from_lib_turn = game.turn
            game.emit("to_graveyard", player=ep, card=c)
        if hit is not None:
            _set_owner(hit, ep, perm.controller)
            game.move_to_battlefield(hit, perm.controller)
            game.log(f"{perm.controller.name} pone {hit.name} de {ep.name} bajo su control")
    _add_trig(card, "each_upkeep", up)


@line("return up to x target artifact and/or non-aura enchantment cards each with mana value x or less from your "
      "graveyard to the battlefield. if x is 6 or more, those permanents are 4/4 creatures in addition to their "
      "other types.")
def _dance_of_the_manse(card, data, text, m):
    def eff(game, ctrl, targets=None):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        if not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if _mv(c) <= x and (
            "artifact" in c.types or ("enchantment" in c.types and "aura" not in {s.lower() for s in c.subtypes}))],
            key=_value, reverse=True)

        def done(sel):
            for c in sel:
                pm = _reanimate(game, ctrl, c)
                if pm is not None and x >= 6:
                    _cdb()._animate(pm, 4, 4)
        _pick_cards(game, ctrl, f"Dance of the Manse: hasta {x} artefactos/encantamientos", pool, x, done)
    card.on_cast_resolve = eff
    card.x_spell = True
    _set_tag(card, "reanimate")


@line("shuffle your library. as many times as you choose, you may exile the top card of your library. if the total "
      "mana value of the cards exiled this way is 13 or less, you may cast any number of spells from among those "
      "cards without paying their mana costs.")
def _dance_with_calamity(card, data, text, m):
    def eff(game, ctrl, targets=None):
        game.rng.shuffle(ctrl.library)
        ex = []

        def finish():
            tot = sum(_mv(c) for c in ex)
            game.log(f"{ctrl.name} exilia {len(ex)} carta(s) (VM total {tot})")
            if tot > 13:
                return

            def step(c, nxt):
                if c.is_land() or c not in ctrl.exile:
                    nxt()
                    return

                def go():
                    ctrl.exile.remove(c)
                    _cast_free(game, ctrl, c, on_fail=lambda: ctrl.exile.append(c))
                    nxt()
                _may(game, ctrl, f"Dance with Calamity: ¿lanzar {c.name} gratis?", go, nxt)
            _seq(sorted(ex, key=_mv, reverse=True), step)

        def more():
            if not ctrl.library:
                finish()
                return
            tot = sum(_mv(c) for c in ex)

            def take():
                c = ctrl.library.pop()
                ctrl.exile.append(c)
                ex.append(c)
                more()
            _may(game, ctrl, f"Dance with Calamity: VM exiliado {tot}. ¿Exiliar otra carta?", take, finish,
                 auto=lambda: tot <= 6)
        more()
    card.on_cast_resolve = eff


@line("15+ | return up to two creature cards put into graveyards this way to the battlefield under your control.")
def _danse_macabre(card, data, text, m):
    def eff(game, ctrl, targets=None):
        sacked = []

        def step(pl, nxt):
            pool = [pm for pm in pl.creatures() if not pm.is_token]
            if not pool:
                nxt()
                return

            def sac(pm):
                if _alive_in(game, pm):
                    real = getattr(pm.card, "_real", None) or pm.card
                    sacked.append((pl, pm, real, pm.toughness))
                    game.to_graveyard(pm, "sacrificio (Danse Macabre)")
                nxt()
            _pick(game, pl, "Danse Macabre: sacrificá una criatura no ficha",
                  [(_cdb()._tgt_label(game, pm), pm) for pm in pool], sac,
                  auto=lambda objs: min(objs, key=lambda pm: (pm.power + pm.toughness, _mv(pm.card))))

        def done():
            mine = next((t for pl, _pm, _c, t in sacked if pl is ctrl), 0)
            r = _roll(game, ctrl, 20) + mine
            pool = [(c, game.owner_of(c, pl)) for pl, _pm, c, _t in sacked
                    if c.is_creature() and c in game.owner_of(c, pl).graveyard]
            pool.sort(key=lambda x: _value(x[0]), reverse=True)
            n, mn = (2, 0) if r >= 15 else (1, 1)
            _pick_cards(game, ctrl, f"Danse Macabre ({r}): criaturas al campo bajo tu control", pool, n,
                        lambda sel: [_reanimate(game, ctrl, c, o) for c, o in sel], minimum=min(mn, len(pool)),
                        label=lambda x: f"{x[0].name} · {x[1].name}")
        _seq([p for p in game.players if not p.lost], step, done)
    card.on_cast_resolve = eff


def _track_exiles(fn, perm_of=None):
    """Envuelve un efecto para anotar en el permanente fuente las cartas que exilió ("cards exiled with it")."""
    def wrapped(game, ctrl, *a, **kw):
        before = {id(c) for pl in game.players for c in list(pl.exile) + list(pl.exile_play)}
        out = fn(game, ctrl, *a, **kw)
        src = perm_of(game, a) if perm_of is not None else (a[0] if a and isinstance(a[0], Permanent) else None)
        if src is not None:
            for pl in game.players:
                for c in list(pl.exile) + list(pl.exile_play):
                    if id(c) not in before:
                        _ex_with(src, c, game.owner_of(c, pl))
        return out
    return wrapped


@line("this creature has all activated abilities of all creature cards exiled with it.")
def _dark_impostor(card, data, text, m):
    def exile_eff(game, ctrl, perm, targets=None):
        tg = next((t for t in (targets or []) if isinstance(t, Permanent) and t.is_creature()
                   and _alive_in(game, t)), None)

        def go(t):
            if _alive_in(game, t):
                real = getattr(t.card, "_real", None) or t.card
                own = game.owner_of(real, t.controller)
                tok = t.is_token
                game.exile_permanent(t, perm.name)
                if not tok and real in own.exile:
                    _ex_with(perm, real, own)
            if _alive_in(game, perm):
                game.add_counters(perm, "+1/+1", 1)
        if tg is not None:
            go(tg)
            return
        cands = [pm for pl in game.players for pm in pl.battlefield if pm.is_creature() and pm is not perm
                 and game.can_target(ctrl, pm)]
        _pick(game, ctrl, "Dark Impostor: criatura a exiliar", [(_cdb()._tgt_label(game, pm), pm) for pm in cands],
              go, auto=lambda objs: max([pm for pm in objs if pm.controller is not ctrl] or objs,
                                        key=lambda pm: (pm.power + pm.toughness, _mv(pm.card))))
    abs_ = list(card.activated_abilities or ())
    for i, ab in enumerate(abs_):
        if (ab.get("label") or "").lower().startswith("exile target creature"):
            abs_[i] = dict(ab, effect=exile_eff, target_spec="opp_creature", target_count=1)
    card.activated_abilities = tuple(abs_)

    def sync(game, perm):
        cs = [c for c, _o in _exiled_with(perm) if c.is_creature()]
        _sync_shared(game, perm, [perm], cs)
    card.sba_sync = sync


@line("when this enchantment leaves the battlefield, sacrifice all dragons you control. then return the exiled cards "
      "to the battlefield under your control.")
def _day_of_the_dragons(card, data, text, m):
    if card.on_etb is not None:
        card.on_etb = _track_exiles(card.on_etb)

    def leave(game, ctrl, perm):
        for pm in [x for x in ctrl.battlefield if x.has_subtype("Dragon")]:
            game.to_graveyard(pm, "sacrificio (Day of the Dragons)")
        for c, o in _exiled_with(perm):
            if _take_from_exile(game, c, o):
                if o is not ctrl:
                    _set_owner(c, o, ctrl)
                game.move_to_battlefield(c, ctrl)
        perm._exiled_with = []
    _add_leave(card, leave)


@line("when enchanted creature dies, exile cards equal to its power from the top of its owner's library. you may "
      "cast spells from among those cards for as long as they remain exiled, and mana of any type can be spent to "
      "cast them.")
def _dead_mans_chest(card, data, text, m):
    def died(game, perm, subject=None, **kw):
        if subject is None:
            return
        real = getattr(subject.card, "_real", None) or subject.card
        own = game.owner_of(real, subject.controller)
        n = max(0, subject.power)
        for c in _exile_top(game, own, n):
            _ep_grant(game, perm.controller, c, owner=own, how="any_color", kinds=lambda x: not x.is_land())
        game.log(f"Dead Man's Chest: {perm.controller.name} exilia {n} de {own.name}")
    _add_trig(card, "enchanted_dies", died)


@line("merfolk and druid cards in your graveyard have retrace.")
def _deeproot_historian(card, data, text, m):
    def grant(game, p, c, pm):
        if c.is_land() or c.cost is None or not ({"merfolk", "druid"} & {s.lower() for s in c.subtypes}
                                                  or getattr(c, "changeling", False)):
            return None
        return {"mode": "retrace", "grant": True, "cost": c.cost, "discard": "land", "after": "graveyard"}
    card.gy_cast_grant = grant


_CARD_TYPES = ("artifact", "battle", "creature", "enchantment", "instant", "kindred", "tribal", "land",
               "planeswalker", "sorcery")


def _gy_types(pl):
    ts = set()
    for c in pl.graveyard:
        ts |= {t for t in c.types if t in _CARD_TYPES}
    if "tribal" in ts:
        ts.discard("tribal")
        ts.add("kindred")
    return len(ts)


@line("all creatures get -x/-x until end of turn, where x is the number of card types among cards in your "
      "graveyard.")
def _deluge_of_doom(card, data, text, m):
    def eff(game, ctrl, targets=None):
        x = _gy_types(ctrl)
        for pl in game.players:
            for pm in pl.battlefield:
                if pm.is_creature():
                    pm.temp_pt[0] -= x
                    pm.temp_pt[1] -= x
        game.log(f"Deluge of Doom: todas las criaturas -{x}/-{x}")
    card.on_cast_resolve = eff
    _set_tag(card, "wipe")


@line("cards in graveyards can't be the targets of spells or abilities.")
def _ground_seal(card, data, text, m):
    card.gy_untargetable = True


@line("at the beginning of your upkeep, reveal the top card of your library. if it's a creature card that shares a "
      "creature type with a creature you control, you may cast it without paying its mana cost. if you don't cast "
      "it, put it on the bottom of your library.")
def _descendants_path(card, data, text, m):
    def up(game, perm, **kw):
        ctrl = perm.controller
        if not ctrl.library:
            return
        top = ctrl.library[-1]
        game.log(f"{ctrl.name} revela {top.name} (Descendants' Path)")

        def shares():
            if not top.is_creature():
                return False
            subs = {s.lower() for s in top.subtypes}
            if getattr(top, "changeling", False):
                return any(pm.is_creature() for pm in ctrl.battlefield)
            return any(pm.is_creature() and any(pm.has_subtype(s) for s in subs) for pm in ctrl.battlefield)

        def bottom():
            if ctrl.library and ctrl.library[-1] is top:
                ctrl.library.pop()
                ctrl.library.insert(0, top)
        if not shares():
            bottom()
            return

        def cast():
            if ctrl.library and ctrl.library[-1] is top:
                ctrl.library.pop()
                _cast_free(game, ctrl, top, zone="library", on_fail=lambda: ctrl.library.insert(0, top))
        _may(game, ctrl, f"Descendants' Path: ¿lanzar {top.name} gratis?", cast, bottom)
    _add_trig(card, "upkeep", up)


def _delayed_my_end_step(game, ctrl, fn, label=""):
    """'At the beginning of your next end step, …' (dura aunque la fuente se vaya)."""
    entry = {}

    def run(g, player=None, **kw):
        if player is not ctrl or entry.get("done"):
            return
        entry["done"] = True
        if entry.get("rec") in g.temp_triggers:
            g.temp_triggers.remove(entry["rec"])
        fn(g)
    game.add_temp_trigger("end_step", run, ctrl, until="never", label=label)
    entry["rec"] = game.temp_triggers[-1]


@line("whenever you sacrifice a desert and whenever a desert card is put into your graveyard from your hand or "
      "library, put that card onto the battlefield under your control at the beginning of your next end step.")
def _desert_warfare(card, data, text, m):
    def schedule(game, ctrl, c):
        def back(g, _c=c, _p=ctrl):
            own = g.owner_of(_c, _p)
            if _c in own.graveyard:
                _reanimate(g, _p, _c, own)
                g.log(f"{_c.name} vuelve al campo (Desert Warfare)")
        _delayed_my_end_step(game, ctrl, back, "Desert Warfare")

    def sac(game, perm, subject=None, player=None, **kw):
        if subject is None or player is not perm.controller or subject.is_token or not subject.has_subtype("Desert"):
            return
        schedule(game, perm.controller, getattr(subject.card, "_real", None) or subject.card)

    def tg(game, perm, card=None, player=None, **kw):
        if card is None or player is not perm.controller or "desert" not in {s.lower() for s in card.subtypes}:
            return
        from_hand = getattr(card, "_discarded_turn", None) == game.turn and \
            getattr(card, "_bf_batch", None) != getattr(card, "_evt_batch", None)
        from_lib = getattr(card, "_from_lib_turn", None) == game.turn and \
            getattr(card, "_bf_batch", None) != getattr(card, "_evt_batch", None)
        if from_hand or from_lib:
            schedule(game, perm.controller, card)
    _add_trig(card, "sacrificed", sac)
    _add_trig(card, "to_graveyard", tg)


@line("at the beginning of combat on your turn, if you control five or more deserts, create that many 1/1 red, "
      "green, and white sand warrior creature tokens. they gain haste.")
def _desert_warfare_tokens(card, data, text, m):
    def bc(game, perm, **kw):
        ctrl = perm.controller
        n = sum(1 for pm in ctrl.battlefield if pm.has_subtype("Desert"))
        if n < 5:
            return
        for _ in range(n):
            t = _cards().make_token(game, ctrl, "Sand Warrior", 1, 1, subtypes=("Sand", "Warrior"),
                                    colors=("R", "G", "W"))
            if t is not None:
                t.temp_keywords.add("haste")
    _add_trig(card, "begin_combat", bc)


@line("when the creature put onto the battlefield with this enchantment dies, exile it and return this enchantment "
      "to its owner's hand.")
def _diabolic_servitude_dies(card, data, text, m):
    def etb(game, ctrl, perm):
        if not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if c.is_creature()], key=_value, reverse=True)

        def ret(c):
            pm = _reanimate(game, ctrl, c)
            if pm is not None:
                perm._servitude = pm
                game.log(f"Diabolic Servitude devuelve {c.name}")
        _pick(game, ctrl, "Diabolic Servitude: criatura de tu cementerio al campo",
              [(f"{c.name} (VM {_mv(c)})", c) for c in pool], ret, kind="reanimate")
    card.on_etb = etb

    def died(game, perm, subject=None, player=None, **kw):
        if subject is None or subject is not getattr(perm, "_servitude", None):
            return
        real = getattr(subject.card, "_real", None) or subject.card
        _gy_exile(game, game.owner_of(real, player), real)
        perm._servitude = None
        if _alive_in(game, perm):
            own = game.owner_of(perm.card, perm.controller)
            perm.controller.battlefield.remove(perm)
            game.note_departure(perm, "bounced")
            if perm.card.on_leave:
                perm.card.on_leave(game, perm.controller, perm)
            own.hand.append(perm.card)
            game.log("Diabolic Servitude vuelve a la mano")
    _add_trig(card, "death", died)


@line("when this enchantment leaves the battlefield, exile the creature put onto the battlefield with this "
      "enchantment.")
def _diabolic_servitude_leave(card, data, text, m):
    def leave(game, ctrl, perm):
        tg = getattr(perm, "_servitude", None)
        if tg is not None and _alive_in(game, tg):
            game.exile_permanent(tg, "Diabolic Servitude")
    _add_leave(card, leave)


@line("whenever a lhurgoyf permanent card is put into your graveyard from anywhere other than the battlefield, put it "
      "onto the battlefield.")
def _disa_lhurgoyf(card, data, text, m):
    def tg(game, perm, card=None, player=None, **kw):
        ctrl = perm.controller
        if card is None or player is not ctrl or "lhurgoyf" not in {s.lower() for s in card.subtypes}:
            return
        if not _is_perm_card(card) or getattr(card, "_bf_batch", None) == getattr(card, "_evt_batch", None):
            return
        if card in ctrl.graveyard:
            _reanimate(game, ctrl, card)
            game.log(f"Disa pone {card.name} en el campo")
    _add_trig(card, "to_graveyard", tg)


_TARMOGOYF_TEXT = ("Tarmogoyf's power is equal to the number of card types among cards in all graveyards and its "
                   "toughness is equal to that number plus 1.")


@line("whenever one or more creatures you control deal combat damage to a player, create a tarmogoyf token.")
def _disa_tarmogoyf(card, data, text, m):
    def cd(game, perm, **kw):
        def ex(c):
            c.cda_pt = (lambda g, p: (len({t for pl in g.players for x in pl.graveyard for t in x.types
                                           if t in _CARD_TYPES}),
                                      len({t for pl in g.players for x in pl.graveyard for t in x.types
                                           if t in _CARD_TYPES}) + 1))
        _cdb()._tok_from_text(game, perm.controller, "Tarmogoyf", "Token Creature — Lhurgoyf", "", 0, 1,
                              colors=("G",), extra=ex)
    _add_trig(card, "group_combat_damage", cd)


@line("whenever an opponent draws their second card each turn, you may return this card from your graveyard to your "
      "hand.")
def _dogged_detective(card, data, text, m):
    def gyt(game, owner, c, drawer=None, **kw):
        if drawer is None or drawer not in game.opponents(owner) or getattr(drawer, "draws_this_turn", 0) != 2:
            return
        if c not in owner.graveyard:
            return

        def go():
            if _gy_remove(game, owner, c):
                owner.hand.append(c)
                game.log(f"{c.name} vuelve a la mano de {owner.name}")
        _may(game, owner, f"{c.name}: ¿volver del cementerio a tu mano?", go)
    _add_gy_trig(card, "opp_draw", gyt)


@line("until end of turn, if one or more creatures would enter from exile or after being cast from exile, their "
      "owners shuffle them into their libraries instead.")
def _dont_blink(card, data, text, m):
    def eff(game, ctrl, targets=None):
        game._exile_enter_shuffle_turn = game.turn
        game.log("Hasta el fin del turno, las criaturas que entrarían desde el exilio se barajan en su biblioteca")
    card.on_cast_resolve = eff


@line("~'s power is equal to the greatest mana value among noncreature permanents you control and noncreature cards "
      "in your graveyard.")
def _dragon_man_power(card, data, text, m):
    card.dyn_power = lambda g, pm: max(
        [_mv(x.card) for x in pm.controller.battlefield if not x.is_creature()] +
        [_mv(c) for c in pm.controller.graveyard if not c.is_creature()] + [0])


@line("you may cast this card from your graveyard by discarding a card in addition to paying its other costs.")
def _dragon_man_gy(card, data, text, m):
    if card.cost is not None:
        card.gy_play = {"mode": "gy_cast", "grant": True, "cost": card.cost, "discard": "any", "after": "graveyard"}


@line("exile any number of target creatures you control. return those cards to the battlefield under their owner's "
      "control at the beginning of the next end step.")
def _eerie_interlude(card, data, text, m):
    def eff(game, ctrl, targets=None):
        pool = [pm for pm in ctrl.creatures() if game.can_target(ctrl, pm)]

        def done(sel):
            infos = [_flicker(game, pm) for pm in sel if _alive_in(game, pm)]

            def back(g, _i=infos):
                for inf in _i:
                    _unflicker(g, inf)
            game.delayed_end.append(back)
            game.log(f"{ctrl.name} exilia {len(sel)} criatura(s) hasta el próximo paso final")
        threatened = [pm for pm in pool if not pm.is_token and (pm.damage > 0 or pm.card.on_etb is not None)]
        _pick_cards(game, ctrl, "Eerie Interlude: criaturas tuyas a exiliar", pool, len(pool), done,
                    auto=lambda objs: threatened or [pm for pm in objs if not pm.is_token],
                    label=lambda pm: _cdb()._tgt_label(game, pm))
    card.on_cast_resolve = eff
    _set_tag(card, "protection")


@line("you may cast noncreature spells from the top of your library. if you cast a spell this way, you may cast it "
      "as though it had flash.")
def _elsha(card, data, text, m):
    card.cast_top = "noncreature"
    card.cast_top_flash = True


@line("whenever one or more opponents lose life, you may cast target instant or sorcery card from your graveyard. if "
      "that spell would be put into your graveyard, exile it instead. do this only once each turn.")
def _emet_selch(card, data, text, m):
    def ll(game, perm, player=None, **kw):
        ctrl = perm.controller
        if player is None or player not in game.opponents(ctrl) or getattr(perm, "_emet_turn", None) == game.turn:
            return
        if not _gy_targetable(game):
            return
        pool = [c for c in ctrl.graveyard if _is_IS(c) and c.cost is not None]

        def cast(c):
            cost = game.effective_cost(ctrl, c)
            if c not in ctrl.graveyard or not ctrl.can_pay(cost):
                return
            perm._emet_turn = game.turn
            _gy_remove(game, ctrl, c)
            _cast_free(game, ctrl, c, zone="graveyard", exile_after=True, cost=c.cost,
                       on_fail=lambda: ctrl.graveyard.append(c))
        payable = [c for c in pool if ctrl.can_pay(game.effective_cost(ctrl, c))]
        _pick(game, ctrl, "Emet-Selch: lanzar un instantáneo/conjuro de tu cementerio (o ninguno)",
              [(f"{c.name} (VM {_mv(c)})", c) for c in payable], cast, allow_none=True,
              auto=lambda objs: max(objs, key=_value) if objs else None)
    _add_trig(card, "opp_loses_life", ll)


@line("when this creature enters, up to one target player puts all the cards from their graveyard on the bottom of "
      "their library in a random order.")
def _endurance_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        cands = [p for p in game.players if not p.lost and (p is ctrl or not p.has_hexproof())]

        def go(pl):
            cs = list(pl.graveyard)
            pl.graveyard.clear()
            _bottom_random(game, pl, cs)
            if cs:
                game.emit("leaves_graveyard", player=pl, card=cs[0])
            game.log(f"{pl.name} pone su cementerio ({len(cs)}) en el fondo de su biblioteca")
        _pick(game, ctrl, "Endurance: jugador cuyo cementerio va al fondo (o ninguno)",
              [(f"{p.name} ({len(p.graveyard)} en el cementerio)", p) for p in cands], go, allow_none=True,
              auto=lambda objs: max([o for o in objs if o is not ctrl and len(o.graveyard) >= 5] or [None],
                                    key=lambda o: len(o.graveyard) if o else -1))
    _add_etb(card, etb)


@pattern(r"evoke—exile an? (white|blue|black|red|green) card from your hand\.")
def _pitch_evoke(card, data, text, m):
    col = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}[m.group(1)]
    card.evoke_cost = Cost(0, ())
    card.evoke_exile = col

    def ai(game, me, _c=card):
        if col == "R":                       # Fury: matar criaturas rivales chicas
            return sum(1 for o in game.opponents(me) for pm in o.battlefield
                       if pm.is_creature() and pm.toughness - pm.damage <= 4) >= 1
        return any(len(o.graveyard) >= 10 for o in game.opponents(me))
    card.evoke_ai = ai


@line("when this creature is put into your graveyard from the battlefield, put it into your library third from the "
      "top.")
def _enigma_sphinx(card, data, text, m):
    def tg(game, perm, **kw):
        real = getattr(perm.card, "_real", None) or perm.card
        own = game.owner_of(real, perm.controller)
        if own is not perm.controller or real not in own.graveyard:
            return
        _gy_remove(game, own, real)
        own.library.insert(max(0, len(own.library) - 2), real)
        game.log(f"{real.name} va a la biblioteca, tercera desde arriba")
    _add_trig(card, "self_to_gy", tg)


@line("each opponent faces a villainous choice — they exile cards from the top of their library until they exile a "
      "nonland card, then you may cast that card without paying its mana cost, or that player exiles the top four "
      "cards of their library and ~ deals damage equal to the total mana value of those exiled cards to that "
      "player.")
def _ensnared_by_the_mara(card, data, text, m):
    def eff(game, ctrl, targets=None):
        def step(o, nxt):
            def opt_a():
                hit, rest = _exile_until(game, o, lambda c: not c.is_land())
                o.exile.extend(rest)
                if hit is None:
                    nxt()
                    return
                o.exile.append(hit)

                def cast():
                    if hit in o.exile:
                        o.exile.remove(hit)
                        _cast_free(game, ctrl, hit, owner=o, on_fail=lambda: o.exile.append(hit))
                    nxt()
                _may(game, ctrl, f"Ensnared by the Mara: ¿lanzar {hit.name} gratis?", cast, nxt)

            def opt_b():
                ex = _exile_top(game, o, 4)
                o.exile.extend(ex)
                n = sum(_mv(c) for c in ex)
                game.deal_damage(None, o, n)
                game.log(f"Ensnared by the Mara: {o.name} exilia {len(ex)} y recibe {n} de daño")
                nxt()
            _pick(game, o, "Ensnared by the Mara: elegí (elección villana)",
                  [("Exiliar hasta una no-tierra: el rival puede lanzarla gratis", "a"),
                   ("Exiliar las cuatro de arriba y recibir daño igual a su VM total", "b")],
                  lambda k: opt_a() if k == "a" else opt_b(),
                  auto=lambda objs: "b" if o.life >= 20 else "a", kind="villainous")
        _seq([o for o in game.opponents(ctrl) if not o.lost], step)
    card.on_cast_resolve = eff


@line("when this creature enters, if you cast it, target opponent takes an extra turn after this one. until your "
      "next turn, you and planeswalkers you control gain protection from that player.")
def _eon_frolicker(card, data, text, m):
    def etb(game, ctrl, perm):
        if not getattr(perm, "_was_cast", False):
            return
        opps = [o for o in game.opponents(ctrl) if not o.lost and not o.has_hexproof()]

        def go(o):
            game.extra_turns.append(o)
            pp = dict(ctrl.__dict__.get("_prot_players") or {})
            pp[o.name] = getattr(ctrl, "_own_turns", 0)
            ctrl._prot_players = pp
            ctrl._prot_players_pw = True
            game.log(f"{o.name} toma un turno extra; {ctrl.name} tiene protección de {o.name}")
        _pick(game, ctrl, "Eon Frolicker: rival que toma un turno extra",
              [(f"{o.name} ({o.life} de vida)", o) for o in opps], go,
              auto=lambda objs: min(objs, key=lambda o: sum(pm.power for pm in o.creatures())))
    _add_etb(card, etb)


@line("exile each opponent's graveyard. when you do, choose up to one target creature card exiled this way. create a "
      "token that's a copy of that card, except it's an artifact and it loses all other card types.")
def _espers_to_magicite(card, data, text, m):
    def eff(game, ctrl, targets=None):
        ex = []
        for o in game.opponents(ctrl):
            cs = list(o.graveyard)
            for c in cs:
                if _gy_exile(game, o, c):
                    ex.append(c)
        if not ex:
            return
        cr = sorted([c for c in ex if c.is_creature()], key=_value, reverse=True)

        def mk(c):
            def tw(x):
                x.types = {"artifact"}
            _token_copy(game, ctrl, c, tw)
            game.log(f"{ctrl.name} crea una ficha copia artefacto de {c.name}")
        _pick(game, ctrl, "Espers to Magicite: criatura exiliada a copiar como artefacto",
              [(c.name, c) for c in cr], mk, allow_none=True,
              auto=lambda objs: max(objs, key=lambda c: (bool(c.activated_abilities) or bool(c.triggers), _mv(c))))
    card.on_cast_resolve = eff


@line('you may have this enchantment enter as a copy of an enchantment you control, except it has "at the beginning '
      'of your upkeep, you may exile this enchantment. if you do, return it to the battlefield under its owner\'s '
      'control."')
def _estrids_invocation(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [pm for pm in ctrl.battlefield if pm is not perm and "enchantment" in pm.card.types]

        def become(src):
            if not _alive_in(game, perm) or not _alive_in(game, src):
                return
            nc = _cdb()._b34_copy_into(game, perm, getattr(src.card, "_real", None) or src.card, ctrl)

            def up(g, pm, **kw):
                def go():
                    inf = _flicker(g, pm)
                    _unflicker(g, inf)
                _may(g, pm.controller, f"{pm.name}: ¿exiliarla y devolverla al campo?", go)
            _add_trig(nc, "upkeep", up)
            game.log(f"Estrid's Invocation entra como copia de {src.name}")
            if nc.on_etb:
                nc.on_etb(game, ctrl, perm)
        _pick(game, ctrl, "Estrid's Invocation: encantamiento a copiar (o ninguno)",
              [(pm.name, pm) for pm in pool], become, allow_none=True,
              auto=lambda objs: max(objs, key=lambda pm: (pm.card.on_etb is not None, _mv(pm.card))))
    card.on_etb = etb


@line("whenever this creature attacks, you may return an instant or sorcery card exiled with this creature to its "
      "owner's hand.")
def _ethereal_forager(card, data, text, m):
    def etb(game, ctrl, perm):
        for c in list(getattr(perm.card, "_delved", None) or []):
            _ex_with(perm, c, game.owner_of(c, ctrl))
    _add_etb(card, etb)

    def atk(game, perm, **kw):
        ctrl = perm.controller
        pool = [(c, o) for c, o in _exiled_with(perm) if _is_IS(c)]

        def back(co):
            c, o = co
            if _take_from_exile(game, c, o):
                o.hand.append(c)
                game.log(f"{c.name} vuelve a la mano de {o.name} (Ethereal Forager)")
        _pick(game, ctrl, "Ethereal Forager: instantáneo/conjuro exiliado a la mano (o ninguno)",
              [(c.name, (c, o)) for c, o in pool], back, allow_none=True,
              auto=lambda objs: max(objs, key=lambda co: _value(co[0])))
    _add_trig(card, "attacks", atk)


@line("whenever you sacrifice a nontoken permanent, exile the top card of your library.")
def _evendo_exile(card, data, text, m):
    def sac(game, perm, subject=None, player=None, **kw):
        ctrl = perm.controller
        if subject is None or subject.is_token or player is not ctrl:
            return
        for c in _exile_top(game, ctrl, 1):
            ctrl.exile.append(c)
            _ex_with(perm, c, ctrl)
            game.log(f"Evendo Brushrazer exilia {c.name}")
            if getattr(perm.card, "fxb_evendo_play", False):
                _ep_grant(game, ctrl, c, cond=(lambda g, p, cc, _pm=perm: _alive_in(g, _pm) and g.ap() is p
                                               and getattr(p, "_ntsac_turn", None) == g.turn))
    _add_trig(card, "sacrificed", sac)


@line("during your turn, as long as you've sacrificed a nontoken permanent this turn, you may play cards exiled with "
      "this creature.")
def _evendo_play(card, data, text, m):
    card.fxb_evendo_play = True

    def sync(game, perm):
        ctrl = perm.controller
        for c, o in _exiled_with(perm):
            if c in o.exile and o is ctrl:
                _ep_grant(game, ctrl, c, cond=(lambda g, p, cc, _pm=perm: _alive_in(g, _pm) and g.ap() is p
                                               and getattr(p, "_ntsac_turn", None) == g.turn))
    card.sba_sync = sync


def _hideaway(game, ctrl, perm, n):
    top = _exile_top(game, ctrl, n)
    if not top:
        return

    def keep(c):
        ctrl.exile.append(c)
        _ex_with(perm, c, ctrl)
        _bottom_random(game, ctrl, [x for x in top if x is not c])
        game.log(f"{ctrl.name} exilia una carta boca abajo (hideaway)")
    _pick(game, ctrl, "Hideaway: elegí la carta a exiliar boca abajo", [(c.name, c) for c in top], keep,
          auto=lambda objs: max(objs, key=lambda c: (not c.is_land(), _mv(c))), kind="look_take")


@line("hideaway 3, hideaway 3")
def _evercoat_hideaway(card, data, text, m):
    def etb(game, ctrl, perm):
        _hideaway(game, ctrl, perm, 3)
        _hideaway(game, ctrl, perm, 3)
    _add_etb(card, etb)


def _play_free_now(game, ctrl, c, owner, zone="exile"):
    """'You may play that card without paying its mana cost' durante la resolución."""
    if c.is_land():
        if ctrl.lands_played >= game.land_limit(ctrl):
            return False
        _take_from_exile(game, c, owner)
        if owner is not ctrl:
            _set_owner(c, owner, ctrl)
        ctrl.lands_played += 1
        game.move_to_battlefield(c, ctrl)
        game.log(f"{ctrl.name} juega {c.name}")
        return True
    _take_from_exile(game, c, owner)
    _cast_free(game, ctrl, c, owner=owner, zone=zone, on_fail=lambda: owner.exile.append(c))
    return True


@line("whenever this creature deals combat damage to a player, if there are cards exiled with it, you may play one "
      "of them without paying its mana cost.")
def _evercoat_play(card, data, text, m):
    def cd(game, perm, **kw):
        ctrl = perm.controller
        pool = _exiled_with(perm)
        if not pool:
            return
        _pick(game, ctrl, "Evercoat Ursine: jugá una carta exiliada gratis (o ninguna)",
              [(c.name, (c, o)) for c, o in pool], lambda co: _play_free_now(game, ctrl, co[0], co[1]),
              allow_none=True, auto=lambda objs: max([co for co in objs if not co[0].is_land()] or objs,
                                                     key=lambda co: _mv(co[0])))
    _add_trig(card, "combat_damage_to_player", cd)


@line("look at the top card of each player's library, then exile those cards face down. you may play them without "
      "paying their mana costs for as long as they remain exiled.")
def _extract_power(card, data, text, m):
    def eff(game, ctrl, targets=None):
        for pl in game.players:
            if pl.lost:
                continue
            for c in _exile_top(game, pl, 1):
                _ep_grant(game, ctrl, c, owner=pl, how="free")
        game.log(f"{ctrl.name} exilia la carta de arriba de cada biblioteca (Extract Power)")
    card.on_cast_resolve = eff


@line("you may play lands and cast spells from among cards in your graveyard you've surveilled this turn. if you cast "
      "a spell this way, you pay life equal to its mana value rather than paying its mana cost.")
def _eye_of_duskmantle(card, data, text, m):
    def grant(game, p, c, pm):
        if getattr(c, "_surveil_turn", None) != game.turn or getattr(c, "_surveil_by", None) != p.name:
            return None
        if c.is_land():
            return {"mode": "gy_cast", "grant": True, "land": True, "after": "graveyard"}
        if c.cost is None:
            return None
        return {"mode": "gy_cast", "grant": True, "cost": Cost(0, ()), "life_cost": _mv(c), "after": "graveyard",
                "ai": lambda g, pl, cc: pl.life - _mv(cc) >= 12}
    card.gy_cast_grant = grant


@line("whenever a nontoken artifact you control is put into a graveyard from the battlefield, create a colorless "
      "artifact token named scrap.")
def _farid(card, data, text, m):
    def tg(game, perm, subject=None, player=None, **kw):
        if subject is None or subject.is_token or player is not perm.controller or "artifact" not in subject.card.types:
            return
        from engine import Card
        tok = Card(name="Scrap", types={"artifact"}, cost=None, tags={"token"})
        _cards().make_copy_token(game, perm.controller, tok)
        game.log(f"{perm.controller.name} crea una ficha Scrap")
    _add_trig(card, "bf_to_gy", tg)


@line("delirium — whenever a source you control deals noncombat damage to an opponent, if there are four or more "
      "card types among cards in your graveyard, this creature deals that amount of damage to target creature that "
      "player controls.")
def _fear_of_burning_alive(card, data, text, m):
    def dmg(game, perm, source=None, target=None, amount=0, combat=False, src_ctrl=None, **kw):
        ctrl = perm.controller
        if combat or amount <= 0 or src_ctrl is not ctrl or not isinstance(target, Player) \
                or target not in game.opponents(ctrl) or _gy_types(ctrl) < 4:
            return
        cands = [pm for pm in target.battlefield if pm.is_creature() and game.can_target(ctrl, pm)]
        _pick(game, ctrl, f"Fear of Burning Alive: {amount} de daño a una criatura de {target.name}",
              [(_cdb()._tgt_label(game, pm), pm) for pm in cands], lambda t: game.deal_damage(perm, t, amount),
              auto=lambda objs: max(objs, key=lambda pm: (pm.toughness - pm.damage <= amount, pm.power)))
    _add_trig(card, "__x_damage", dmg)


@line("whenever this creature deals combat damage to a player, you may return to your hand all creature cards that "
      "were put into your graveyard from the battlefield this turn.")
def _fell_shepherd(card, data, text, m):
    def cd(game, perm, **kw):
        ctrl = perm.controller
        pool = [c for c in ctrl.graveyard if c.is_creature() and getattr(c, "_left_bf_turn", None) == game.turn]
        if not pool:
            return

        def go():
            for c in pool:
                if _gy_remove(game, ctrl, c):
                    ctrl.hand.append(c)
            game.log(f"{ctrl.name} devuelve {len(pool)} criatura(s) a su mano (Fell Shepherd)")
        _may(game, ctrl, f"Fell Shepherd: ¿devolver {len(pool)} criatura(s) a tu mano?", go)
    _add_trig(card, "combat_damage_to_player", cd)


@line("each opponent exiles cards from the top of their library until they exile a nonland card. you may cast any "
      "number of spells from among those nonland cards without paying their mana costs.")
def _fevered_suspicion(card, data, text, m):
    def eff(game, ctrl, targets=None):
        hits = []
        for o in game.opponents(ctrl):
            if o.lost:
                continue
            hit, rest = _exile_until(game, o, lambda c: not c.is_land())
            o.exile.extend(rest)
            if hit is not None:
                o.exile.append(hit)
                hits.append((hit, o))

        def step(ho, nxt):
            c, o = ho

            def go():
                if c in o.exile:
                    o.exile.remove(c)
                    _cast_free(game, ctrl, c, owner=o, on_fail=lambda: o.exile.append(c))
                nxt()
            _may(game, ctrl, f"Fevered Suspicion: ¿lanzar {c.name} gratis?", go, nxt)
        _seq(hits, step)
    card.on_cast_resolve = eff


@line("whenever this creature deals combat damage to a player, that player exiles a card from their hand. you may "
      "play that card for as long as it remains exiled.")
def _fiend_of_the_shadows(card, data, text, m):
    def cd(game, perm, defender=None, **kw):
        ctrl = perm.controller
        if not isinstance(defender, Player) or not defender.hand:
            return

        def ex(c):
            if c in defender.hand:
                defender.hand.remove(c)
                _ep_grant(game, ctrl, c, owner=defender)
                game.log(f"{defender.name} exilia {c.name} de su mano (Fiend of the Shadows)")
        _pick(game, defender, "Fiend of the Shadows: exiliá una carta de tu mano",
              [(c.name, c) for c in defender.hand], ex,
              auto=lambda objs: min(objs, key=lambda c: (not c.is_land(), _mv(c))), kind="discard")
    _add_trig(card, "combat_damage_to_player", cd)


@line("whenever this vehicle attacks, you may pay {e}{e}. when you do, target instant or sorcery card in your "
      "graveyard gains jump-start until end of turn.")
def _filigree_racer(card, data, text, m):
    def atk(game, perm, **kw):
        ctrl = perm.controller
        if getattr(ctrl, "energy", 0) < 2 or not _gy_targetable(game):
            return
        pool = [c for c in ctrl.graveyard if _is_IS(c) and c.cost is not None]
        if not pool:
            return

        def pick(c):
            ctrl.energy -= 2
            t = game.turn

            def grant(g, p, cc, _c=c, _t=t):
                if cc is not _c or g.turn != _t:
                    return None
                return {"mode": "jump-start", "grant": True, "cost": _c.cost, "discard": "any", "after": "exile"}
            ctrl._gy_grants = [f for f in (ctrl.__dict__.get("_gy_grants") or [])] + [grant]
            game.log(f"{c.name} gana jump-start hasta el fin del turno")
        _pick(game, ctrl, "Filigree Racer: pagar {E}{E} — instantáneo/conjuro que gana jump-start (o ninguno)",
              [(c.name, c) for c in pool], pick, allow_none=True,
              auto=lambda objs: max(objs, key=_value) if len(ctrl.hand) >= 2 else None)
    _add_trig(card, "attacks", atk)


@line("you may cast up to one target instant card and/or up to one target sorcery card from your graveyard each with "
      "mana value x or less without paying their mana costs. if a spell cast this way would be put into your "
      "graveyard, exile it instead. if x is 10 or more, copy each of those spells twice. you may choose new targets "
      "for the copies.")
def _finale_of_promise(card, data, text, m):
    def eff(game, ctrl, targets=None):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        if not _gy_targetable(game):
            return
        picks = []

        def choose(kind, nxt):
            pool = sorted([c for c in ctrl.graveyard if kind in c.types and _mv(c) <= x], key=_value, reverse=True)
            _pick(game, ctrl, f"Finale of Promise: {('instantáneo' if kind == 'instant' else 'conjuro')} "
                              f"con VM ≤ {x} (o ninguno)", [(c.name, c) for c in pool],
                  lambda c: (picks.append(c), nxt()), allow_none=True, on_none=nxt)

        def cast_all():
            def step(c, nxt):
                def go():
                    if _gy_remove(game, ctrl, c):
                        _cast_free(game, ctrl, c, zone="graveyard", exile_after=True,
                                   extra=(lambda cc: setattr(cc, "_copies_on_cast", 2)) if x >= 10 else None,
                                   on_fail=lambda: ctrl.graveyard.append(c))
                    nxt()
                _may(game, ctrl, f"Finale of Promise: ¿lanzar {c.name} gratis?", go, nxt)
            _seq([c for c in picks if c in ctrl.graveyard], step)
        _seq(["instant", "sorcery"], choose, cast_all)
    card.on_cast_resolve = eff
    card.x_spell = True


@line("at the beginning of each of your postcombat main phases, look at the top x cards of your library, where x is "
      "the total amount of life your opponents lost this turn. exile one of those cards and put the rest on the "
      "bottom of your library in a random order. you may play the exiled card this turn.")
def _florian(card, data, text, m):
    def m2(game, perm, **kw):
        ctrl = perm.controller
        x = sum(getattr(o, "life_lost_amt", 0) for o in game.opponents(ctrl)
                if getattr(o, "life_lost_turn", None) == game.turn)
        top = _exile_top(game, ctrl, x)
        if not top:
            return

        def keep(c):
            _bottom_random(game, ctrl, [y for y in top if y is not c])
            _ep_grant(game, ctrl, c, until=game.turn)
            game.log(f"{ctrl.name} exilia {c.name}: puede jugarla este turno (Florian)")
        _pick(game, ctrl, f"Florian: elegí una de las {len(top)} cartas para exiliar", [(c.name, c) for c in top], keep,
              auto=lambda objs: max(objs, key=lambda c: (ctrl.can_pay(c.cost) if c.cost else c.is_land()
                                                         and ctrl.lands_played < game.land_limit(ctrl), _mv(c))),
              kind="look_take")
    _add_trig(card, "main2", m2)


@line("when this vehicle enters, each player chooses two nontoken, non-vehicle creatures they control. exile them "
      "until this vehicle leaves the battlefield.")
def _foreboding_steamboat(card, data, text, m):
    def etb(game, ctrl, perm):
        def step(pl, nxt):
            pool = [pm for pm in pl.creatures() if not pm.is_token and not pm.has_subtype("Vehicle")]

            def done(sel):
                for pm in sel:
                    if _alive_in(game, pm):
                        real = getattr(pm.card, "_real", None) or pm.card
                        own = game.owner_of(real, pl)
                        game.exile_permanent(pm, "Foreboding Steamboat")
                        if real in own.exile:
                            _ex_with(perm, real, own)
                nxt()
            _pick_cards(game, pl, "Foreboding Steamboat: elegí dos criaturas tuyas a exiliar", pool, 2, done,
                        auto=lambda objs: sorted(objs, key=lambda pm: (pm.power + pm.toughness, _mv(pm.card)))[:2],
                        minimum=min(2, len(pool)), label=lambda pm: _cdb()._tgt_label(game, pm))
        _seq([p for p in game.players if not p.lost], step)
    _add_etb(card, etb)

    def leave(game, ctrl, perm):
        for c, o in _exiled_with(perm):
            if _take_from_exile(game, c, o) and not o.lost:
                game.move_to_battlefield(c, o)
        perm._exiled_with = []
    _add_leave(card, leave)
