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
    """La línea "Enchant …" de un Aura: qué puede encantar (Bruna, Gryff's Boon…)."""
    card.enchant_what = m.group(1)
