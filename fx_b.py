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
    k = c.__dict__.get("_fxb_pcost") if hasattr(c, "__dict__") else None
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


def _pay_pref(game, perm, key):
    """Elección del HUMANO para un coste no-maná de esta activación (la arma la capa
    interactiva con `pay_ask`); None para bots o si no eligió."""
    hp = game._hpref(perm.controller) if hasattr(game, "_hpref") else None
    return ((hp or {}).get("pay") or {}).get(key)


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
    if kind in ("etb_target", "player_target"):
        fn = _cdb()._announced(game, ctrl, fn, opp_only=True)   # disparos: anuncian su objetivo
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
        if card.__dict__.get("_fxb_pcost") is None:
            card._fxb_pcost = orig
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
            card.__dict__.pop("_fxb_pcost", None)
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
    """Saca una carta del cementerio (el motor avisa "leaves_graveyard" una vez por tanda)."""
    if card in owner.graveyard:
        owner.graveyard.remove(card)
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
    return game.gy_targetable()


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
        best = _pay_pref(game, perm, "exile")
        if best not in cands:
            best = max(cands, key=lambda pm: ((getattr(pm.card, "_real", None) or pm.card).power, _mv(pm.card)))
        real = getattr(best.card, "_real", None) or best.card
        perm._curie_src = real
        game.exile_permanent(best, "coste (Curie)")

    def ask(game, perm, ans):
        if "exile" in ans:
            return None
        return ("exile", f"{perm.name}: elegí qué artefacto criatura no ficha exiliar (se convierte en su copia).",
                [(f"{pm.name} {pm.power}/{pm.toughness}", pm) for pm in pool(game, perm)])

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
                        "can": lambda g, pm: bool(pool(g, pm)), "pay": pay, "pay_ask": ask, "effect": eff,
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


# --------------------------------------------------------------------------- #
# F (cont.) / G / H / I / J / K
# --------------------------------------------------------------------------- #

@line("at the beginning of each end step, enchanted player mills x cards, where x is the number of cards put into "
      "their graveyard from anywhere this turn.")
def _fraying_sanity(card, data, text, m):
    def es(game, perm, **kw):
        ep = getattr(perm, "enchanting_player", None)
        if ep is None or ep.lost:
            return
        n = ep.__dict__.get("_gy_in")
        x = n[1] if n and n[0] == game.turn else 0
        if x:
            _cards().mill(game, ep, x)
    _add_trig(card, "each_end_step", es)


@line("reveal the top x cards of your library. you may put any number of permanent cards with mana value x or less "
      "from among them onto the battlefield. then put all cards revealed this way that weren't put onto the "
      "battlefield into your graveyard.")
def _genesis_wave(card, data, text, m):
    def eff(game, ctrl, targets=None):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        top = _exile_top(game, ctrl, x)
        game.log(f"{ctrl.name} revela {len(top)} carta(s)")
        ok = [c for c in top if _is_perm_card(c) and _mv(c) <= x]

        def done(sel):
            for c in sel:
                game.move_to_battlefield(c, ctrl)
            for c in top:
                if not any(c is s_ for s_ in sel):
                    c._from_lib_turn = game.turn
                    ctrl.graveyard.append(c)
                    game.emit("to_graveyard", player=ctrl, card=c)
        _pick_cards(game, ctrl, "Genesis Wave: permanentes al campo", ok, len(ok), done, auto=lambda objs: objs)
    card.on_cast_resolve = eff
    card.x_spell = True
    _set_tag(card, "ramp")


@line("when ~ dies, exile it and return to the battlefield all artifact and creature cards in your graveyard that "
      "were put there from the battlefield this turn.")
def _gerrard(card, data, text, m):
    def died(game, perm, self_death=False, **kw):
        if not self_death:
            return
        ctrl = perm.controller
        real = getattr(perm.card, "_real", None) or perm.card
        _gy_exile(game, game.owner_of(real, ctrl), real)
        back = [c for c in ctrl.graveyard if ({"artifact", "creature"} & set(c.types))
                and getattr(c, "_left_bf_turn", None) == game.turn]
        for c in back:
            _reanimate(game, ctrl, c)
        game.log(f"Gerrard devuelve {len(back)} carta(s) al campo")
    _add_trig(card, "death", died)


@line("whenever ~ deals combat damage to a player, choose up to one target card in a graveyard that was discarded or "
      "put there from a library this turn. put that card into its owner's hand.")
def _ghost_of_ramirez(card, data, text, m):
    def cd(game, perm, **kw):
        ctrl = perm.controller
        if not _gy_targetable(game):
            return
        pool = [(c, pl) for pl in game.players for c in pl.graveyard
                if getattr(c, "_discarded_turn", None) == game.turn or getattr(c, "_from_lib_turn", None) == game.turn]
        pool.sort(key=lambda x: (x[1] is ctrl, _value(x[0])), reverse=True)

        def take(co):
            c, pl = co
            if _gy_remove(game, pl, c):
                pl.hand.append(c)
                game.log(f"{c.name} vuelve a la mano de {pl.name}")
        _pick(game, ctrl, "Ghost of Ramirez: carta descartada/molida este turno a la mano de su dueño (o ninguna)",
              [(f"{c.name} · {pl.name}", (c, pl)) for c, pl in pool], take, allow_none=True,
              auto=lambda objs: next((o for o in objs if o[1] is ctrl), None))
    _add_trig(card, "combat_damage_to_player", cd)


def _decayed(game, pm):
    """Decayed: no puede bloquear; cuando ataca, se sacrifica al final del combate."""
    pm.cant_block = True
    pm.perma_keywords.add("decayed")

    def atk(g, perm, **kw):
        def sac(gg, _p=perm):
            if _alive_in(gg, _p):
                gg.to_graveyard(_p, "sacrificio (decayed)")
        g.__dict__.setdefault("delayed_eoc", []).append(sac)
    pm._gained_triggers = list(pm.__dict__.get("_gained_triggers") or []) + [("attacks", atk, None)]


@line("for each player, choose a creature card in that player's graveyard. put those cards onto the battlefield "
      "under your control. they're black zombies in addition to their other colors and types and they gain decayed.")
def _ghouls_night_out(card, data, text, m):
    def eff(game, ctrl, targets=None):
        chosen = []

        def step(pl, nxt):
            pool = sorted([c for c in pl.graveyard if c.is_creature()], key=_value, reverse=True)
            if not pool:
                nxt()
                return
            _pick(game, ctrl, f"Ghouls' Night Out: criatura del cementerio de {'vos' if pl is ctrl else pl.name}",
                  [(f"{c.name} (VM {_mv(c)})", c) for c in pool], lambda c: (chosen.append((c, pl)), nxt()),
                  kind="reanimate")

        def done():
            for c, pl in chosen:
                pm = _reanimate(game, ctrl, c, pl)
                if pm is None:
                    continue
                pm.added_subtypes.add("Zombie")
                pm.card.__dict__["_bf_add_colors"] = {"B"}   # negras además de sus otros colores
                _decayed(game, pm)
        _seq([p for p in game.players if not p.lost], step, done)
    card.on_cast_resolve = eff
    _set_tag(card, "reanimate")


def _once_turn_grant(pred, key, after="graveyard", extra=None):
    """'Once during each of your turns, you may cast a <X> spell from your graveyard' (Karador, Gisa…)."""
    def grant(game, p, c, pm):
        if c.cost is None or c.is_land() or game.ap() is not p or not pred(c):
            return None
        if getattr(pm, key, None) == game.turn:
            return None
        gp = {"mode": "gy_cast", "grant": True, "cost": c.cost, "after": after,
              "on_play": lambda g, pl, cc, _pm=pm: setattr(_pm, key, g.turn),
              "on_undo": lambda g, pl, cc, _pm=pm: setattr(_pm, key, None)}
        if extra:
            gp.update(extra)
        return gp
    return grant


@line("once during each of your turns, you may cast a zombie creature spell from your graveyard.")
def _gisa_and_geralf(card, data, text, m):
    card.gy_cast_grant = _once_turn_grant(lambda c: c.is_creature() and (
        "zombie" in {s.lower() for s in c.subtypes} or getattr(c, "changeling", False)), "_gisa_turn")


@line("at the beginning of your end step, if you both own and control ~ and a creature named bruna, the fading light, "
      "exile them, then meld them into brisela, voice of nightmares.")
def _gisela_meld(card, data, text, m):
    def es(game, perm, **kw):
        ctrl = perm.controller
        gis = getattr(perm.card, "_real", None) or perm.card
        if game.owner_of(gis, ctrl) is not ctrl:
            return
        bru = next((pm for pm in ctrl.battlefield if pm.name == "Bruna, the Fading Light" and pm.is_creature()
                    and game.owner_of(getattr(pm.card, "_real", None) or pm.card, ctrl) is ctrl), None)
        if bru is None:
            return
        row = _cdb().local_card("Brisela, Voice of Nightmares")
        if row is None:
            return
        bcard = getattr(bru.card, "_real", None) or bru.card
        game.exile_permanent(perm, "meld")
        game.exile_permanent(bru, "meld")
        for c in (gis, bcard):
            if c in ctrl.exile:
                ctrl.exile.remove(c)
        bri = _cdb().build_card_from_data(row)
        bri._real = gis
        bri._extra_cards = [bcard]
        bri._fd_kind = "meld"
        game._proxies.append(bri)
        game.move_to_battlefield(bri, ctrl)
        game.log(f"{ctrl.name} funde a Gisela y Bruna en Brisela, Voice of Nightmares")
    _add_trig(card, "end_step", es)


@line("whenever this creature deals combat damage to a player, you may reveal that many cards from the top of your "
      "library. put an artifact card revealed this way into your hand and the rest into your graveyard.")
def _glint_raker(card, data, text, m):
    def cd(game, perm, amount=0, **kw):
        ctrl = perm.controller

        def go():
            top = _exile_top(game, ctrl, amount)
            arts = [c for c in top if "artifact" in c.types]

            def done(pick=None):
                for c in top:
                    if c is pick:
                        ctrl.hand.append(c)
                    else:
                        c._from_lib_turn = game.turn
                        ctrl.graveyard.append(c)
                        game.emit("to_graveyard", player=ctrl, card=c)
            if not arts:
                done()
                return
            _pick(game, ctrl, "Glint Raker: artefacto a la mano", [(c.name, c) for c in arts], done,
                  auto=lambda objs: max(objs, key=_value), kind="look_take")
        _may(game, ctrl, f"Glint Raker: ¿revelar {amount} carta(s)?", go)
    _add_trig(card, "combat_damage_to_player", cd)


@line("when this creature enters, you may exile any number of non-angel creatures you control until this creature "
      "leaves the battlefield.")
def _glorious_protector(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [pm for pm in ctrl.creatures() if pm is not perm and not pm.has_subtype("Angel")]

        def done(sel):
            for pm in sel:
                if not _alive_in(game, pm):
                    continue
                real = getattr(pm.card, "_real", None) or pm.card
                own = game.owner_of(real, ctrl)
                tok = pm.is_token
                game.exile_permanent(pm, "Glorious Protector")
                if not tok and real in own.exile:
                    _ex_with(perm, real, own)
        threatened = [pm for pm in pool if not pm.is_token and (pm.damage > 0 or pm.card.on_etb is not None)]
        _pick_cards(game, ctrl, "Glorious Protector: criaturas no Ángel a exiliar", pool, len(pool), done,
                    auto=lambda objs: threatened, label=lambda pm: _cdb()._tgt_label(game, pm))
    _add_etb(card, etb)

    def leave(game, ctrl, perm):
        for c, o in _exiled_with(perm):
            if _take_from_exile(game, c, o) and not o.lost:
                game.move_to_battlefield(c, o)
        perm._exiled_with = []
    _add_leave(card, leave)


@line("when ~ enters, sacrifice any number of other permanents, then draw that many cards.")
def _bontu_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [pm for pm in ctrl.battlefield if pm is not perm]

        def done(sel):
            n = 0
            for pm in sel:
                if _alive_in(game, pm):
                    game.to_graveyard(pm, "sacrificio (Bontu)")
                    n += 1
            if n:
                ctrl.draw(n, game)
            game.log(f"{ctrl.name} sacrifica {n} permanente(s) y roba {n}")
        lands = [pm for pm in pool if pm.card.is_land()]

        def auto(objs):
            fod = [pm for pm in objs if pm.is_token and not pm.is_creature()]
            fod += [pm for pm in objs if pm.is_token and pm.is_creature() and pm.power <= 1]
            extra = max(0, len(lands) - 8)
            fod += sorted([pm for pm in lands if pm.tapped], key=lambda pm: len(pm.card.produces(pm, ctrl) or {})
                          if pm.card.produces else 0)[:extra]
            return fod
        _pick_cards(game, ctrl, "Bontu: permanentes a sacrificar", pool, len(pool), done, auto=auto,
                    label=lambda pm: _cdb()._tgt_label(game, pm))
    _add_etb(card, etb)


def _third_from_top_may(game, ctrl, card_, prompt):
    own = game.owner_of(card_, ctrl)

    def go():
        for z in (own.graveyard, own.exile):
            if card_ in z:
                z.remove(card_)
                own.library.insert(max(0, len(own.library) - 2), card_)
                game.log(f"{card_.name} va a la biblioteca de {own.name}, tercera desde arriba")
                return
    if any(card_ in z for z in (own.graveyard, own.exile)):
        _may(game, ctrl, prompt, go)


@line("when ~ dies or is put into exile from the battlefield, you may put her into her owner's library third from "
      "the top.")
def _bontu_third(card, data, text, m):
    def leave(game, ctrl, perm):
        real = getattr(perm.card, "_real", None) or perm.card
        if perm.is_token:
            return

        def res(g, _c=real, _p=ctrl, _creature=perm.is_creature()):
            own = g.owner_of(_c, _p)
            in_gy = _c in own.graveyard
            if (in_gy and _creature) or _c in own.exile:
                _third_from_top_may(g, _p, _c, f"{_c.name}: ¿ponerla tercera desde arriba en la biblioteca?")
        game.stack.append(StackObject(ctrl, res, source=perm, label=f"trigger:{perm.name}:leave", kind="trigger"))
    _add_leave(card, leave)


@line("at the beginning of combat on your turn, you may exile a creature card from your graveyard. if you do, create "
      "a token that's a copy of that card, except it's a 4/4 black zombie. it gains haste until end of turn.")
def _god_pharaohs_gift(card, data, text, m):
    def bc(game, perm, **kw):
        ctrl = perm.controller
        pool = sorted([c for c in ctrl.graveyard if c.is_creature()], key=_value, reverse=True)

        def go(c):
            if not _gy_exile(game, ctrl, c):
                return

            def tw(x):
                x.power, x.toughness = 4, 4
                x.colors = {"B"}
                x.subtypes = {"Zombie"}
            tok = _token_copy(game, ctrl, c, tw)
            if tok is not None:
                tok.temp_keywords.add("haste")
        _pick(game, ctrl, "God-Pharaoh's Gift: criatura del cementerio a copiar 4/4 (o ninguna)",
              [(c.name, c) for c in pool], go, allow_none=True, kind="reanimate")
    _add_trig(card, "begin_combat", bc)


_OUTLAWS = {"assassin", "mercenary", "pirate", "rogue", "warlock"}


@line("each outlaw creature card in your graveyard has encore {x}, where x is its mana value.")
def _graywaters_fixer(card, data, text, m):
    def encore(game, ctrl, c):
        import copy as _cp
        for o in game.opponents(ctrl):
            if o.lost:
                continue
            tok = game.move_to_battlefield(_cp.deepcopy(c), ctrl, is_token=True)
            if tok is None:
                continue
            tok.temp_keywords.add("haste")
            tok.summoning_sick = False
            tok.must_attack = True
            tok._forced_def = (game.turn, o)   # "attacks THAT opponent this turn if able"
            game.delayed_end.append(lambda g, _t=tok: (g.to_graveyard(_t, "encore")
                                                     if _t in _t.controller.battlefield else None))
        game.log(f"{ctrl.name}: encore de {c.name}")

    def sync(game, perm):
        ctrl = perm.controller
        for c in list(ctrl.graveyard):
            ok = c.is_creature() and (_OUTLAWS & {s.lower() for s in c.subtypes} or getattr(c, "changeling", False))
            have = [a for a in (getattr(c, "gy_abilities", ()) or ()) if a.get("fxb_share") == perm.uid]
            if ok and not have:
                c.gy_abilities = tuple(getattr(c, "gy_abilities", ()) or ()) + ({
                    "cost": Cost(_mv(c), ()), "label": f"Encore {{{_mv(c)}}}", "exile_self": True,
                    "sorcery_speed": True, "fxb_share": perm.uid, "effect": encore,
                    "can": (lambda g, p, cc, _s=perm: _alive_in(g, _s) and _s.controller is p),
                    "ai": (lambda g, p, cc: cc.power >= 3)},)
    card.sba_sync = sync


@line("{3}{w}: return this card from your graveyard to the battlefield attached to target creature. activate only as "
      "a sorcery.")
def _gryffs_boon(card, data, text, m):
    def eff(game, ctrl, c):
        cands = [pm for pl in game.players for pm in pl.battlefield if pm.is_creature() and game.can_target(ctrl, pm)]
        if not cands:
            return
        if c in ctrl.exile:
            ctrl.exile.remove(c)

        def put(host):
            c._on_enter_once = (lambda g, apm, _h=host: setattr(apm, "_force_host", _h))
            game.move_to_battlefield(c, ctrl)
            game.log(f"{c.name} vuelve anexada a {host.name}")
        _pick(game, ctrl, "Gryff's Boon: criatura a la que se anexa", [(_cdb()._tgt_label(game, pm), pm) for pm in cands],
              put, auto=lambda objs: max([pm for pm in objs if pm.controller is ctrl] or objs,
                                         key=lambda pm: (pm.power, pm.toughness)))
    _add_gy_ability(card, {"cost": parse_cost("3W"), "label": "Volver al campo anexada a una criatura",
                           "exile_self": True, "sorcery_speed": True, "effect": eff,
                           "can": lambda g, p, c: any(pm.is_creature() and g.can_target(p, pm)
                                                      for pl in g.players for pm in pl.battlefield),
                           "ai": lambda g, p, c: bool(p.creatures())})


@line("for each player, choose target nonenchantment, nonland permanent that player controls. those permanents' "
      "owners shuffle them into their libraries. each player who controlled one of those permanents exiles cards "
      "from the top of their library until they exile a nonland card, then puts the rest on the bottom of their "
      "library in a random order. each player may cast the nonland card they exiled without paying its mana cost.")
def _guff_rewrites_history(card, data, text, m):
    def eff(game, ctrl, targets=None):
        chosen = []

        def step(pl, nxt):
            cands = [pm for pm in pl.battlefield if not pm.card.is_land() and "enchantment" not in pm.card.types
                     and game.can_target(ctrl, pm)]
            if not cands:
                nxt()
                return
            auto = (lambda objs: max(objs, key=lambda pm: (_mv(pm.card), pm.power))) if pl is not ctrl else \
                (lambda objs: min(objs, key=lambda pm: (_mv(pm.card), pm.power)))
            _pick(game, ctrl, f"Guff Rewrites History: permanente de {'vos' if pl is ctrl else pl.name}",
                  [(_cdb()._tgt_label(game, pm), pm) for pm in cands], lambda pm: (chosen.append(pm), nxt()),
                  auto=auto)

        def done():
            ctrls = []
            for pm in chosen:
                if not _alive_in(game, pm):
                    continue
                holder = pm.controller
                real = getattr(pm.card, "_real", None) or pm.card
                own = game.owner_of(real, holder)
                tok = pm.is_token
                holder.battlefield.remove(pm)
                game.note_departure(pm, "library")
                game.emit("other_leaves", perm=pm)
                if pm.card.on_leave:
                    pm.card.on_leave(game, holder, pm)
                if getattr(pm.card, "_real", None) is not None:
                    game._drop_proxy(pm.card)
                if not tok:
                    co = game.commander_owner(real)
                    (co.command if co is not None else own.library).append(real)
                game.rng.shuffle(own.library)
                ctrls.append(holder)
            hits = []
            for holder in ctrls:
                hit, rest = _exile_until(game, holder, lambda c: not c.is_land())
                _bottom_random(game, holder, rest)
                if hit is not None:
                    holder.exile.append(hit)
                    hits.append((holder, hit))

            def cast_step(hc, nxt):
                holder, hit = hc

                def go():
                    if hit in holder.exile:
                        holder.exile.remove(hit)
                        _cast_free(game, holder, hit, on_fail=lambda: holder.exile.append(hit))
                    nxt()
                _may(game, holder, f"Guff Rewrites History: ¿lanzar {hit.name} gratis?", go, nxt)
            _seq(hits, cast_step)
        _seq([p for p in game.players if not p.lost], step, done)
    card.on_cast_resolve = eff


@line("you may cast this card from your graveyard, but not from anywhere else.")
def _haakon_self(card, data, text, m):
    if card.cost is not None:
        card.gy_play = {"mode": "gy_cast", "grant": True, "cost": card.cost, "after": "graveyard"}
    _c = card
    prev = getattr(card, "cast_only_if", None)
    card.cast_only_if = (lambda g, p, _p=prev: getattr(_c, "_cast_zone", None) == "graveyard"
                         and (_p is None or _p(g, p)))


@line("as long as ~ is on the battlefield, you may cast knight spells from your graveyard.")
def _haakon_knights(card, data, text, m):
    def grant(game, p, c, pm):
        if c.cost is None or c.is_land() or not ("knight" in {s.lower() for s in c.subtypes}
                                                 or getattr(c, "changeling", False)):
            return None
        return {"mode": "gy_cast", "grant": True, "cost": c.cost, "after": "graveyard"}
    card.gy_cast_grant = grant


@line("when this creature enters, you may pay {x}. when you do, you may cast target instant or sorcery card with mana "
      "value x from a graveyard without paying its mana cost. if that spell would be put into a graveyard, exile it "
      "instead.")
def _halo_forager(card, data, text, m):
    def etb(game, ctrl, perm):
        if not _gy_targetable(game):
            return
        avail = ctrl.available_mana()
        pool = [(c, pl) for pl in game.players for c in pl.graveyard if _is_IS(c) and _mv(c) <= avail]
        pool.sort(key=lambda x: _value(x[0]), reverse=True)

        def go(co):
            c, pl = co
            x = _mv(c)
            if c not in pl.graveyard or not ctrl.can_pay(Cost(x, ())):
                return
            ctrl.pay(Cost(x, ()))
            game.log(f"{ctrl.name} paga {{{x}}} (Halo Forager)")
            _gy_remove(game, pl, c)
            _cast_free(game, ctrl, c, owner=pl, zone="graveyard", exile_after=True,
                       on_fail=lambda: pl.graveyard.append(c))
        _pick(game, ctrl, "Halo Forager: pagar {X} y lanzar un instantáneo/conjuro de VM X (o ninguno)",
              [(f"{c.name} (X={_mv(c)}) · {pl.name}", (c, pl)) for c, pl in pool], go, allow_none=True,
              auto=lambda objs: objs[0] if objs else None)
    _add_etb(card, etb)


def _track_exiles_trig(fn):
    """Igual que _track_exiles para un disparo fn(game, perm, **kw)."""
    def wrapped(game, perm, **kw):
        before = {id(c) for pl in game.players for c in list(pl.exile) + list(pl.exile_play)}
        out = fn(game, perm, **kw)
        for pl in game.players:
            for c in list(pl.exile) + list(pl.exile_play):
                if id(c) not in before:
                    _ex_with(perm, c, game.owner_of(c, pl))
        return out
    return wrapped


@line("foods you control have all activated abilities of all creature cards exiled with this creature.")
def _hazels_brewmaster(card, data, text, m):
    if card.on_etb is not None:
        card.on_etb = _track_exiles(card.on_etb)
    if (card.triggers or {}).get("attacks") is not None:
        trg = dict(card.triggers)
        trg["attacks"] = _track_exiles_trig(trg["attacks"])
        card.triggers = trg

    def sync(game, perm):
        cs = [c for c, _o in _exiled_with(perm) if c.is_creature()]
        foods = [pm for pm in perm.controller.battlefield if pm.has_subtype("Food")]
        _sync_shared(game, perm, foods, cs)
    card.sba_sync = sync


@line("you may play desert lands from your graveyard.")
def _hazezon_play(card, data, text, m):
    def grant(game, p, c, pm):
        if not c.is_land() or "desert" not in {s.lower() for s in c.subtypes}:
            return None
        return {"mode": "gy_cast", "grant": True, "land": True, "after": "graveyard"}
    card.gy_cast_grant = grant


@line("whenever a desert you control enters, create two 1/1 red, green, and white sand warrior creature tokens.")
def _hazezon_tokens(card, data, text, m):
    def et(game, perm, subject=None, **kw):
        if subject is None or subject.controller is not perm.controller or not subject.has_subtype("Desert"):
            return
        for _ in range(2):
            _cards().make_token(game, perm.controller, "Sand Warrior", 1, 1, subtypes=("Sand", "Warrior"),
                                colors=("R", "G", "W"))
    _add_trig(card, "etb", et)


def _trove_etb(card):
    def etb(game, ctrl, perm):
        opps = [o for o in game.opponents(ctrl) if not o.lost and not o.has_hexproof()]

        def go(o):
            for c in list(o.graveyard):
                if _gy_exile(game, o, c):
                    _ex_with(perm, c, o)
            game.log(f"Hedonist's Trove exilia el cementerio de {o.name}")
        _pick(game, ctrl, "Hedonist's Trove: rival cuyo cementerio exiliás", [(o.name, o) for o in opps], go,
              auto=lambda objs: max(objs, key=lambda o: len(o.graveyard)))
    card.on_etb = etb

    def sync(game, perm):
        ctrl = perm.controller
        for c, o in _exiled_with(perm):
            if c not in o.exile:
                continue
            land_ok = getattr(perm.card, "fxb_trove_lands", False)
            spell_ok = getattr(perm.card, "fxb_trove_spells", False)
            if (c.is_land() and not land_ok) or (not c.is_land() and not spell_ok):
                continue

            def cond(g, p, cc, _pm=perm):
                return _alive_in(g, _pm) and p is _pm.controller and (
                    cc.is_land() or getattr(_pm, "_trove_turn", None) != g.turn)

            def onp(g, p, cc, _pm=perm):
                if not cc.is_land():
                    _pm._trove_turn = g.turn
            _ep_grant(game, ctrl, c, owner=o, cond=cond, on_play=onp)
    card.sba_sync = sync


@line("you may play lands from among cards exiled with this enchantment.")
def _hedonists_trove_lands(card, data, text, m):
    card.fxb_trove_lands = True
    _trove_etb(card)


@line("you may cast spells from among cards exiled with this enchantment. you can't cast more than one spell this way "
      "each turn.")
def _hedonists_trove_spells(card, data, text, m):
    card.fxb_trove_spells = True
    _trove_etb(card)


@line("sarcophagus — you may cast this card from your graveyard by exiling another creature card from your graveyard "
      "in addition to paying its other costs.")
def _helbrute(card, data, text, m):
    if card.cost is not None:
        card.gy_play = {"mode": "gy_cast", "grant": True, "cost": card.cost, "after": "graveyard",
                        "exile_other": (1, lambda c: c.is_creature())}


@line("exile x target creature cards from your graveyard. for each card exiled this way, create a token that's a copy "
      "of that card, except it's a 4/4 black zombie.")
def _hour_of_eternity(card, data, text, m):
    def eff(game, ctrl, targets=None):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        if not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if c.is_creature()], key=_value, reverse=True)

        def done(sel):
            for c in sel:
                if _gy_exile(game, ctrl, c):
                    def tw(t):
                        t.power, t.toughness = 4, 4
                        t.colors = {"B"}
                        t.subtypes = {"Zombie"}
                    _token_copy(game, ctrl, c, tw)
        _pick_cards(game, ctrl, f"Hour of Eternity: {x} criatura(s) a eternizar", pool, x, done,
                    minimum=min(x, len(pool)))
    card.on_cast_resolve = eff
    card.x_spell = True
    card.x_count = 2


def _copy_until_eot(game, perm, src_card, owner):
    nc = _cdb()._b34_copy_into(game, perm, src_card, owner)
    orig = nc._real

    def back(g, _p=perm, _nc=nc, _o=orig):
        if _p.card is _nc:
            g._drop_proxy(_nc)
            _p.card = _o
    game.delayed_end.append(back)
    return nc


@line("whenever this creature attacks, you may exile another target nontoken creature. if you do, this creature "
      "becomes a copy of that creature until end of turn. return the exiled card to the battlefield under its "
      "owner's control at the beginning of the next end step.")
def _identity_thief(card, data, text, m):
    def atk(game, perm, **kw):
        ctrl = perm.controller
        cands = [pm for pl in game.players for pm in pl.battlefield if pm.is_creature() and not pm.is_token
                 and pm is not perm and game.can_target(ctrl, pm)]

        def go(t):
            if not _alive_in(game, t):
                return
            real = getattr(t.card, "_real", None) or t.card
            inf = _flicker(game, t)
            if inf is None:
                return
            if _alive_in(game, perm):
                _copy_until_eot(game, perm, real, ctrl)
                game.log(f"Identity Thief se convierte en copia de {real.name} hasta el fin del turno")
            game.delayed_end.append(lambda g, _i=inf: _unflicker(g, _i))
        _pick(game, ctrl, "Identity Thief: criatura no ficha a exiliar (o ninguna)",
              [(_cdb()._tgt_label(game, pm), pm) for pm in cands], go, allow_none=True,
              auto=lambda objs: max([pm for pm in objs if pm.controller is not ctrl] or [None],
                                    key=lambda pm: (pm.power + pm.toughness) if pm else -1))
    _add_trig(card, "attacks", atk)


@line("imprint — when ~ enters, exile another artifact you control until ~ leaves the battlefield.")
def _idris_imprint(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [pm for pm in ctrl.battlefield if pm is not perm and "artifact" in pm.card.types]

        def go(t):
            if not _alive_in(game, t):
                return
            real = getattr(t.card, "_real", None) or t.card
            own = game.owner_of(real, ctrl)
            tok = t.is_token
            game.exile_permanent(t, "Idris")
            if not tok and real in own.exile:
                _ex_with(perm, real, own)
                perm._idris_card = real
        _pick(game, ctrl, "Idris: artefacto tuyo a exiliar", [(_cdb()._tgt_label(game, pm), pm) for pm in pool], go,
              auto=lambda objs: max(objs, key=lambda pm: (_mv(pm.card), bool(pm.card.activated_abilities))))
    _add_etb(card, etb)

    def leave(game, ctrl, perm):
        base = perm.card.__dict__.pop("_idris_base_trig", None)
        if base is not None:
            perm.card.triggers = base
        for c, o in _exiled_with(perm):
            if _take_from_exile(game, c, o) and not o.lost:
                game.move_to_battlefield(c, o)
        perm._exiled_with = []
    _add_leave(card, leave)


@line("~ has all activated and triggered abilities of the exiled card and gets +x/+x, where x is the exiled card's "
      "mana value.")
def _idris_static(card, data, text, m):
    def ex_card(pm):
        c = getattr(pm, "_idris_card", None)
        if c is None:
            cs = [x for x, _o in (getattr(pm, "_exiled_with", None) or [])]
            c = cs[0] if cs else None
        return c

    def sm(src, tgt):
        if tgt is not src:
            return (0, 0)
        c = ex_card(src)
        if c is None or not any(c is x for x, _o in _exiled_with(src)):
            return (0, 0)
        return (_mv(c), _mv(c))
    prev = card.static_mod
    card.static_mod = sm if prev is None else (lambda s, t, _a=prev, _b=sm: tuple(
        x + y for x, y in zip(_a(s, t) or (0, 0), _b(s, t) or (0, 0))))

    def sync(game, perm):
        c = ex_card(perm)
        live = c is not None and any(c is x for x, _o in _exiled_with(perm))
        _sync_shared(game, perm, [perm], [c] if live else [])
        base = perm.card.__dict__.get("_idris_base_trig")
        if base is None:
            base = perm.card._idris_base_trig = dict(perm.card.triggers or {})
        want = dict(base)
        if live:
            for k, cb in (c.triggers or {}).items():
                want[k] = cb if k not in want else (lambda g, pm, _a=want[k], _b=cb, **kw: (_a(g, pm, **kw),
                                                                                         _b(g, pm, **kw)))
        if perm.__dict__.get("_idris_trig_for") is not (c if live else None):
            perm.card.triggers = want
            perm._idris_trig_for = c if live else None
    card.sba_sync = sync


@line("phaeron — whenever one or more artifact cards leave your graveyard, create two 2/2 black necron warrior "
      "artifact creature tokens.")
def _imotekh_phaeron(card, data, text, m):
    def lg(game, perm, player=None, card=None, cards=None, **kw):
        if player is not perm.controller:
            return
        cs = list(cards or ([card] if card is not None else []))
        if not any("artifact" in getattr(c, "types", ()) for c in cs):
            return
        for _ in range(2):
            _cards().make_token(game, perm.controller, "Necron Warrior", 2, 2, subtypes=("Necron", "Warrior"),
                                extra_types=("artifact",), colors=("B",))
    _add_trig(card, "leaves_graveyard", lg)


@line("grand strategist — at the beginning of combat on your turn, another target artifact creature you control gets "
      "+2/+2 and gains menace until end of turn.")
def _imotekh_strategist(card, data, text, m):
    def bc(game, perm, **kw):
        ctrl = perm.controller
        cands = [pm for pm in ctrl.creatures() if pm is not perm and "artifact" in pm.card.types
                 and game.can_target(ctrl, pm)]

        def go(t):
            if _alive_in(game, t):
                t.temp_pt[0] += 2
                t.temp_pt[1] += 2
                t.temp_keywords.add("menace")
        _pick(game, ctrl, "Imotekh: artefacto criatura que recibe +2/+2 y menace",
              [(_cdb()._tgt_label(game, pm), pm) for pm in cands], go,
              auto=lambda objs: max(objs, key=lambda pm: pm.power))
    _add_trig(card, "begin_combat", bc)


@line("when this creature enters, create a food token, then you may exile three cards from your graveyard. if you "
      "do, repeat this process.")
def _insatiable_frugivore(card, data, text, m):
    def etb(game, ctrl, perm):
        def loop():
            _cards().make_resource_token(game, ctrl, "food")
            if len(ctrl.graveyard) < 3:
                return

            def exile3(sel):
                if len(sel) < 3:
                    return
                for c in sel:
                    _gy_exile(game, ctrl, c)
                loop()

            def go():
                _pick_cards(game, ctrl, "Insatiable Frugivore: exiliá tres cartas de tu cementerio",
                            list(ctrl.graveyard), 3, exile3, minimum=3,
                            auto=lambda objs: sorted(objs, key=lambda c: (not c.is_land(), c.is_creature(), _mv(c)))[:3])
            junk = [c for c in ctrl.graveyard if c.is_land() or (_is_IS(c) and not getattr(c, "gy_play", None))]
            _may(game, ctrl, "Insatiable Frugivore: ¿exiliar tres cartas de tu cementerio para repetir?", go,
                 auto=lambda: len(junk) >= 3)
        loop()
    _add_etb(card, etb)


def _attack_in(game, ctrl, pm, defender):
    """Pone `pm` atacando a `defender` (entra 'tapped and attacking': no se declaró)."""
    pm.tapped = True
    pm.summoning_sick = False
    pm.attacking = defender
    dl = getattr(game, "_cur_declared", None)
    if dl is not None and pm not in dl:
        dl.append(pm)


@line("whenever you attack with one or more legendary creatures, you may pay {2}{b}. if you do, return this card from "
      "your graveyard to the battlefield tapped and attacking.")
def _interceptor(card, data, text, m):
    def gyt(game, owner, c, **kw):
        decl = [a for a in (getattr(game, "_last_declared", None) or []) if a.controller is owner
                and a.card.is_legendary()]
        if not decl or c not in owner.graveyard:
            return
        cost = parse_cost("2B")
        if not owner.can_pay(cost):
            return

        def go():
            if c not in owner.graveyard or not owner.can_pay(cost):
                return
            owner.pay(cost)
            pm = _reanimate(game, owner, c)
            if pm is not None:
                _attack_in(game, owner, pm, decl[0].attacking)
                game.log(f"{c.name} vuelve girada y atacando")
        _may(game, owner, f"{c.name}: ¿pagar {{2}}{{B}} y volver atacando?", go)
    _add_gy_trig(card, "you_attack", gyt)


def _sac_cost_gy(pred_groups, ai=None):
    """Coste 'Sacrifice A and B' de una habilidad desde el cementerio: (can, pay)."""
    def pick(game, p):
        used, out = set(), []
        for pred in pred_groups:
            cands = sorted([pm for pm in p.battlefield if id(pm) not in used and pred(pm)],
                           key=lambda pm: (pm.is_creature(), not pm.tapped, _mv(pm.card)))
            if not cands:
                return None
            used.add(id(cands[0]))
            out.append(cands[0])
        return out

    def can(game, p, c):
        return pick(game, p) is not None

    def pay(game, p, c):
        for pm in pick(game, p) or []:
            game.to_graveyard(pm, "coste: sacrificio")
    return can, pay


@line("sacrifice a swamp and a forest: return this card from your graveyard to your hand.")
def _jarad(card, data, text, m):
    can, pay = _sac_cost_gy([lambda pm: pm.card.is_land() and pm.has_subtype("Swamp"),
                             lambda pm: pm.card.is_land() and pm.has_subtype("Forest")])

    def eff(game, ctrl, c):
        if c in ctrl.graveyard:
            _gy_remove(game, ctrl, c)
            ctrl.hand.append(c)
            game.log(f"{c.name} vuelve a la mano")
    _add_gy_ability(card, {"cost": None, "label": "Sacrificar un Pantano y un Bosque: volver a la mano",
                           "can": can, "pay": pay, "effect": eff,
                           "ai": lambda g, p, c: sum(1 for pm in p.battlefield if pm.card.is_land()) >= 8})


@line("when ~ enters, each player exiles the top x cards of their library, where x is the amount of mana spent to "
      "cast ~.")
def _jeleva_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        x = getattr(perm.card, "_mana_spent", 0) if getattr(perm, "_was_cast", False) else 0
        for pl in game.players:
            if pl.lost:
                continue
            for c in _exile_top(game, pl, x):
                pl.exile.append(c)
                _ex_with(perm, c, pl)
        game.log(f"Jeleva: cada jugador exilia {x} carta(s)")
    _add_etb(card, etb)


@line("whenever ~ attacks, you may cast an instant or sorcery spell from among cards exiled with ~ without paying its "
      "mana cost.")
def _jeleva_attack(card, data, text, m):
    def atk(game, perm, **kw):
        ctrl = perm.controller
        pool = [(c, o) for c, o in _exiled_with(perm) if _is_IS(c) and c in o.exile]

        def go(co):
            c, o = co
            if c in o.exile:
                o.exile.remove(c)
                _cast_free(game, ctrl, c, owner=o, on_fail=lambda: o.exile.append(c))
        _pick(game, ctrl, "Jeleva: lanzar gratis un instantáneo/conjuro exiliado (o ninguno)",
              [(f"{c.name} · {o.name}", (c, o)) for c, o in pool], go, allow_none=True,
              auto=lambda objs: max(objs, key=lambda co: _mv(co[0])) if objs else None)
    _add_trig(card, "attacks", atk)


@line("when this creature deals combat damage to a player, exile it and the top card of your library in a face-down "
      "pile, shuffle that pile, then manifest those cards.")
def _jeskai_infiltrator(card, data, text, m):
    def cd(game, perm, **kw):
        ctrl = perm.controller
        if not _alive_in(game, perm):
            return
        real = getattr(perm.card, "_real", None) or perm.card
        tok = perm.is_token
        game.exile_permanent(perm, "Jeskai Infiltrator")
        pile = []
        if not tok and real in ctrl.exile:
            ctrl.exile.remove(real)
            pile.append(real)
        if ctrl.library:
            pile.append(ctrl.library.pop())
        game.rng.shuffle(pile)
        for c in pile:
            px = game._face_down_proxy(c, ctrl, "manifest")
            game.move_to_battlefield(px, ctrl)
        game.log(f"{ctrl.name} manifiesta {len(pile)} carta(s) (Jeskai Infiltrator)")
    _add_trig(card, "combat_damage_to_player", cd)


@line("whenever you attack with your commander, if this card is in your graveyard, you may return it to the "
      "battlefield tapped and attacking.")
def _jocasta(card, data, text, m):
    def gyt(game, owner, c, **kw):
        decl = [a for a in (getattr(game, "_last_declared", None) or []) if a.controller is owner
                and owner.is_commander(getattr(a.card, "_real", None) or a.card)]
        if not decl or c not in owner.graveyard:
            return

        def go():
            pm = _reanimate(game, owner, c)
            if pm is not None:
                _attack_in(game, owner, pm, decl[0].attacking)
        _may(game, owner, f"{c.name}: ¿volver girada y atacando?", go)
    _add_gy_trig(card, "you_attack", gyt)


@line("choose up to one target artifact or creature card in your graveyard. you get {e}{e}. then you may pay an "
      "amount of {e} equal to that card's mana value. if you do, return it from your graveyard to the battlefield.")
def _jolted_awake(card, data, text, m):
    def eff(game, ctrl, targets=None):
        pool = sorted([c for c in ctrl.graveyard if {"artifact", "creature"} & set(c.types)], key=_value, reverse=True)
        if not _gy_targetable(game):
            pool = []

        def after(c=None):
            ctrl.energy = getattr(ctrl, "energy", 0) + 2
            if c is None:
                return
            need = _mv(c)
            if ctrl.energy < need:
                return

            def pay():
                if c in ctrl.graveyard and ctrl.energy >= need:
                    ctrl.energy -= need
                    _reanimate(game, ctrl, c)
            _may(game, ctrl, f"Jolted Awake: ¿pagar {need} de energía para devolver {c.name}?", pay)
        energy = getattr(ctrl, "energy", 0) + 2
        _pick(game, ctrl, "Jolted Awake: artefacto o criatura de tu cementerio (o ninguno)",
              [(f"{c.name} (VM {_mv(c)})", c) for c in pool], after, allow_none=True, on_none=after,
              auto=lambda objs: next((c for c in objs if _mv(c) <= energy), None))
    card.on_cast_resolve = eff


@line("once during each of your turns, you may cast a creature spell from your graveyard.")
def _karador(card, data, text, m):
    card.gy_cast_grant = _once_turn_grant(lambda c: c.is_creature(), "_karador_turn")


@line("at the beginning of your end step, exile a card at random from each opponent's graveyard. you may cast any "
      "number of spells from among cards exiled this way without paying their mana costs. then each player who owns "
      "a spell you cast this way loses life equal to its mana value.")
def _kefka(card, data, text, m):
    def es(game, perm, **kw):
        ctrl = perm.controller
        ex = []
        for o in game.opponents(ctrl):
            if o.graveyard:
                c = game.rng.choice(list(o.graveyard))
                if _gy_exile(game, o, c):
                    ex.append((c, o))
        cast = []

        def step(co, nxt):
            c, o = co
            if c.is_land():
                nxt()
                return

            def go():
                if c in o.exile:
                    o.exile.remove(c)
                    _cast_free(game, ctrl, c, owner=o, on_fail=lambda: o.exile.append(c),
                               on_cast=lambda cc, _o=o: cast.append((cc, _o)))
                nxt()
            _may(game, ctrl, f"Kefka: ¿lanzar {c.name} gratis?", go, nxt)

        def done():
            for c, o in cast:
                n = _mv(c)
                if n:
                    o.life -= n
                    game.log(f"{o.name} pierde {n} de vida (Kefka)")
        _seq(ex, step, done)
    _add_trig(card, "end_step", es)


@line("{t}, sacrifice three other artifacts and/or creatures: look at the top three cards of your library. put two of "
      "them into your hand and the other into your graveyard.")
def _keskit(card, data, text, m):
    def fodder(game, perm):
        return [pm for pm in perm.controller.battlefield if pm is not perm and
                (pm.is_creature() or "artifact" in pm.card.types)]

    def pay(game, perm):
        c = perm.controller
        pref = game._hpref(c) if hasattr(game, "_hpref") else None
        chosen = [v for v in ((pref or {}).get("sac") or []) if v in c.battlefield and v is not perm][:3]
        rest = sorted([pm for pm in fodder(game, perm) if pm not in chosen],
                      key=lambda pm: (not pm.is_token, c.is_commander(pm.card), pm.is_creature() and pm.power, _mv(pm.card)))
        for v in (chosen + rest)[:3]:
            game.to_graveyard(v, "coste: sacrificio")

    def eff(game, ctrl, perm, targets=None):
        top = _exile_top(game, ctrl, 3)
        if not top:
            return

        def put(bad):
            for c in top:
                if c is bad:
                    c._from_lib_turn = game.turn
                    ctrl.graveyard.append(c)
                    game.emit("to_graveyard", player=ctrl, card=c)
                else:
                    ctrl.hand.append(c)
        if len(top) < 3:
            put(None)
            return
        _pick(game, ctrl, "Keskit: la carta que va al cementerio (las otras dos a tu mano)",
              [(c.name, c) for c in top], put, auto=lambda objs: min(objs, key=_value), kind="look_take")
    _add_ability(card, {"cost": None, "tap": True, "label": "Sacrificar tres: mirar 3, dos a la mano",
                        "can": lambda g, pm: len(fodder(g, pm)) >= 3, "pay": pay, "effect": eff,
                        "ai": lambda g, me, pm: sum(1 for x in fodder(g, pm) if x.is_token) >= 3})


@line("once during each of your turns, you may cast an instant or sorcery spell from your graveyard. if a spell cast "
      "this way would be put into your graveyard, exile it instead.")
def _kess(card, data, text, m):
    card.gy_cast_grant = _once_turn_grant(_is_IS, "_kess_turn", after="exile")


@line("whenever this creature deals combat damage to a player, that player exiles a card from their hand face down.")
def _kheru_exile(card, data, text, m):
    def cd(game, perm, defender=None, **kw):
        if not isinstance(defender, Player) or not defender.hand:
            return

        def ex(c):
            if c in defender.hand:
                defender.hand.remove(c)
                defender.exile.append(c)
                _ex_with(perm, c, defender)
                game.log(f"{defender.name} exilia una carta de su mano boca abajo (Kheru Mind-Eater)")
        _pick(game, defender, "Kheru Mind-Eater: exiliá una carta de tu mano boca abajo",
              [(c.name, c) for c in defender.hand], ex,
              auto=lambda objs: min(objs, key=lambda c: (not c.is_land(), _mv(c))), kind="discard")
    _add_trig(card, "combat_damage_to_player", cd)


@line("you may look at cards exiled with this creature, and you may play lands and cast spells from among those "
      "cards.")
def _kheru_play(card, data, text, m):
    def sync(game, perm):
        ctrl = perm.controller
        for c, o in _exiled_with(perm):
            if c in o.exile:
                _ep_grant(game, ctrl, c, owner=o, cond=(lambda g, p, cc, _pm=perm: _alive_in(g, _pm)
                                                         and _pm.controller is p))
    card.sba_sync = sync


def _from_exile_triggers(card, fn):
    """'Whenever you play a card from exile' / 'cast a spell from exile': fn(game, perm, card)."""
    def on_cast(game, perm, card=None, **kw):
        if card is not None and getattr(card, "_cast_from", None) == "exile":
            fn(game, perm, card)

    def on_land(game, perm, card=None, **kw):
        if card is not None:
            fn(game, perm, card)
    _add_trig(card, "cast", on_cast)
    _add_trig(card, "land_from_exile", on_land)


@line("whenever you play a card from exile, ~ gains indestructible until end of turn.")
def _klaw_indestructible(card, data, text, m):
    _from_exile_triggers(card, lambda g, perm, c: perm.temp_keywords.add("indestructible"))


@line("whenever ~ deals combat damage to a player, look at the top card of that player's library, then exile it face "
      "down. you may play it for as long as it remains exiled. mana of any type can be spent to cast a spell this "
      "way.")
def _klaw_steal(card, data, text, m):
    def cd(game, perm, defender=None, **kw):
        if not isinstance(defender, Player):
            return
        for c in _exile_top(game, defender, 1):
            _ep_grant(game, perm.controller, c, owner=defender, how="any_color")
            game.log(f"{perm.controller.name} exilia boca abajo la carta de arriba de {defender.name}")
    _add_trig(card, "combat_damage_to_player", cd)


@line("once during each of your turns, you may cast a creature spell from your graveyard by exiling three other "
      "cards from your graveyard in addition to paying its other costs.")
def _kotis(card, data, text, m):
    card.gy_cast_grant = _once_turn_grant(lambda c: c.is_creature(), "_kotis_turn",
                                          extra={"exile_other": (3, None)})


def _exile_return_transformed(game, perm):
    """'Exile ~, then return it to the battlefield transformed under its owner's control'."""
    if not _alive_in(game, perm):
        return None
    real = getattr(perm.card, "_real", None) or perm.card
    back = getattr(real, "back_face", None)
    holder = perm.controller
    own = game.owner_of(real, holder)
    game.exile_permanent(perm, "transformar")
    zone = next((z for z in (own.exile, holder.exile, own.command) if real in z), None)
    if zone is None or back is None:
        return None
    zone.remove(real)
    px = _copy.copy(back)
    px._real = real
    px._fd_kind = "transformed"
    game._proxies.append(px)
    pm = game.move_to_battlefield(px, own)
    if pm is not None:
        pm._dfc_faces = [real, back]
        pm._dfc_idx = 1
        game.log(f"{real.name} vuelve transformada en {back.name}")
    return pm


@line("at end of combat, if ~ and at least two other creatures attacked this combat, exile ~, then return him to the "
      "battlefield transformed under his owner's control.")
def _kytheon(card, data, text, m):
    def eoc(game, perm, attackers=None, **kw):
        att = list(attackers or [])
        if perm not in att or len([a for a in att if a is not perm]) < 2:
            return
        _exile_return_transformed(game, perm)
    _add_trig(card, "end_combat", eoc)


# --------------------------------------------------------------------------- #
# L / M / N / O / P / R
# --------------------------------------------------------------------------- #

@line("whenever you cast your first instant, sorcery, or villain spell each turn, exile it, then exile cards from the "
      "top of your library until you exile a nonland card. ~ deals damage to each opponent equal to the difference "
      "between that spell's mana value and that nonland card's mana value. you may cast that card without paying "
      "its mana cost.")
def _lady_loki(card, data, text, m):
    def pred(c):
        return _is_IS(c) or "villain" in {s.lower() for s in c.subtypes}

    def on_cast(game, perm, card=None, **kw):
        ctrl = perm.controller
        if card is None or not _first_of_turn(game, ctrl, card, pred):
            return
        obj = next((o for o in game.stack if getattr(o, "source", None) is card
                    and str(getattr(o, "label", "")).startswith("spell:")), None)
        if obj is not None:
            game.stack.remove(obj)
            if not getattr(card, "_copy_spell", False):
                co = game.commander_owner(card)
                (co.command if co is not None else game.owner_of(card, ctrl).exile).append(card)
            game.log(f"Lady Loki exilia {card.name} de la pila")
        hit, rest = _exile_until(game, ctrl, lambda c: not c.is_land())
        ctrl.exile.extend(rest)
        if hit is None:
            return
        ctrl.exile.append(hit)
        d = abs(_mv(card) - _mv(hit))
        for o in game.opponents(ctrl):
            game.deal_damage(perm, o, d)

        def go():
            if hit in ctrl.exile:
                ctrl.exile.remove(hit)
                _cast_free(game, ctrl, hit, on_fail=lambda: ctrl.exile.append(hit))
        _may(game, ctrl, f"Lady Loki: ¿lanzar {hit.name} gratis?", go)
    _add_trig(card, "cast", on_cast)


@line("exile the top card of each player's library. until the end of your next turn, you may play those cards, and "
      "mana of any type can be spent to cast those spells.")
def _lidless_gaze(card, data, text, m):
    def eff(game, ctrl, targets=None):
        for pl in game.players:
            if pl.lost:
                continue
            for c in _exile_top(game, pl, 1):
                _ep_grant(game, ctrl, c, owner=pl, how="any_color", cond=_until_end_of_next_turn(game, ctrl))
    card.on_cast_resolve = eff


@line("whenever another nontoken creature you control dies, exile ~, then return her to the battlefield transformed "
      "under her owner's control. if you do, create a 2/2 black zombie creature token.")
def _liliana_heretical(card, data, text, m):
    def died(game, perm, subject=None, player=None, self_death=False, **kw):
        if self_death or subject is None or subject is perm or subject.is_token or player is not perm.controller:
            return
        ctrl = perm.controller
        if _exile_return_transformed(game, perm) is not None:
            _cards().make_token(game, ctrl, "Zombie", 2, 2, subtypes=("Zombie",), colors=("B",))
    _add_trig(card, "death", died)


@line("whenever ~ attacks, for each card you've discarded this turn, create a token that's a copy of ~, except the "
      "token isn't legendary. the tokens enter tapped and attacking. exile the tokens at the beginning of the next "
      "end step.")
def _living_laser(card, data, text, m):
    def atk(game, perm, defender=None, **kw):
        ctrl = perm.controller
        dn = ctrl.__dict__.get("_disc_n")
        n = dn[1] if dn and dn[0] == game.turn else 0
        src = getattr(perm.card, "_real", None) or perm.card
        for _ in range(n):
            tok = _token_copy(game, ctrl, src, lambda c: setattr(c, "supertypes", set(c.supertypes) - {"legendary"}))
            if tok is None:
                continue
            _attack_in(game, ctrl, tok, defender)
            game.delayed_end.append(lambda g, _t=tok: g.exile_permanent(_t, "fin de turno") if _alive_in(g, _t) else None)
    _add_trig(card, "attacks", atk)


@line("as this creature enters, exile an instant or sorcery card from your graveyard.")
def _living_lore_enter(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [c for c in ctrl.graveyard if _is_IS(c)]

        def go(c):
            if _gy_exile(game, ctrl, c):
                _ex_with(perm, c, ctrl)
                perm._lore = c
                if getattr(perm.card, "fxb_lore_pt", False):
                    perm.set_base_pt = (_mv(c), _mv(c))
        if _human(game, ctrl):
            perm.temp_pt[1] += 1000

            def go_h(c):
                perm.temp_pt[1] -= 1000
                go(c)
                game.sba()
            _pick(game, ctrl, "Living Lore: instantáneo/conjuro de tu cementerio a exiliar",
                  [(f"{c.name} (VM {_mv(c)})", c) for c in pool], go_h,
                  on_none=lambda: (perm.temp_pt.__setitem__(1, perm.temp_pt[1] - 1000), game.sba()))
            if not pool:
                perm.temp_pt[1] -= 1000
            return
        if pool:
            go(max(pool, key=lambda c: (_mv(c), c.on_cast_resolve is not None)))
    _add_etb(card, etb)


@line("~'s power and toughness are each equal to the exiled card's mana value.")
def _living_lore_pt(card, data, text, m):
    card.fxb_lore_pt = True
    card.dyn_power = lambda g, pm: _mv(pm._lore) if getattr(pm, "_lore", None) is not None else 0


@line("whenever this creature deals combat damage, you may sacrifice it. if you do, you may cast the exiled card "
      "without paying its mana cost.")
def _living_lore_cast(card, data, text, m):
    def cd(game, perm, **kw):
        ctrl = perm.controller
        c = getattr(perm, "_lore", None)
        if perm.__dict__.get("_lore_cd_turn") == (game.turn, getattr(game, "_dmg_step", 0)) or not _alive_in(game, perm):
            return
        perm._lore_cd_turn = (game.turn, getattr(game, "_dmg_step", 0))

        def go():
            if not _alive_in(game, perm):
                return
            game.to_graveyard(perm, "sacrificio (Living Lore)")
            if c is not None and c in ctrl.exile:
                def cast():
                    if c in ctrl.exile:
                        ctrl.exile.remove(c)
                        _cast_free(game, ctrl, c, on_fail=lambda: ctrl.exile.append(c))
                _may(game, ctrl, f"Living Lore: ¿lanzar {c.name} gratis?", cast)
        _may(game, ctrl, "Living Lore: ¿sacrificarla para lanzar la carta exiliada?", go,
             auto=lambda: c is not None and c.on_cast_resolve is not None and _mv(c) >= 3)
    _add_trig(card, "combat_damage_to_player", cd)
    _add_trig(card, "combat_damage_creature", cd)


@line("when this creature enters, you may discard one or more land cards. when you do, return up to that many target "
      "nonland permanent cards from your graveyard to your hand.")
def _loamcrafter_faun(card, data, text, m):
    def etb(game, ctrl, perm):
        lands = [c for c in ctrl.hand if c.is_land()]
        if not lands:
            return

        def disc(sel):
            n = 0
            for c in sel:
                if c in ctrl.hand:
                    ctrl.hand.remove(c)
                    game.discard_card(ctrl, c)
                    n += 1
            if not n or not _gy_targetable(game):
                return
            pool = sorted([c for c in ctrl.graveyard if _is_perm_card(c) and not c.is_land()], key=_value, reverse=True)
            _pick_cards(game, ctrl, f"Loamcrafter Faun: hasta {n} carta(s) de permanente no tierra a la mano", pool, n,
                        lambda s2: [(_gy_remove(game, ctrl, c), ctrl.hand.append(c)) for c in s2])
        onbf = sum(1 for pm in ctrl.battlefield if pm.card.is_land())
        _pick_cards(game, ctrl, "Loamcrafter Faun: tierras de tu mano a descartar", lands, len(lands), disc,
                    auto=lambda objs: objs[:max(0, len(objs) - (0 if onbf >= 6 else 1))])
    _add_etb(card, etb)


@line("when ~ enters, look at the top card of each opponent's library and exile those cards face down.")
def _lobelia(card, data, text, m):
    def etb(game, ctrl, perm):
        for o in game.opponents(ctrl):
            for c in _exile_top(game, o, 1):
                o.exile.append(c)
                _ex_with(perm, c, o)
        game.log("Lobelia exilia boca abajo la carta de arriba de cada rival")
    _add_etb(card, etb)


@line("whenever a creature card is put into an opponent's graveyard from anywhere, you may pay life equal to its mana "
      "value. if you do, put it onto the battlefield under your control. it's a warlock in addition to its other "
      "types.")
def _lorcan(card, data, text, m):
    def tg(game, perm, card=None, player=None, **kw):
        ctrl = perm.controller
        if card is None or player is None or player not in game.opponents(ctrl) or not card.is_creature():
            return
        n = _mv(card)
        if card not in player.graveyard or ctrl.life < n:
            return

        def go():
            if card in player.graveyard and ctrl.life >= n:
                ctrl.life -= n
                pm = _reanimate(game, ctrl, card, player)
                if pm is not None:
                    pm.added_subtypes.add("Warlock")
        _may(game, ctrl, f"Lorcan: ¿pagar {n} de vida para quedarte con {card.name}?", go,
             auto=lambda: ctrl.life - n >= 15 and n >= 2)
    _add_trig(card, "to_graveyard", tg)


@line("at the beginning of your upkeep, if there are three or more artifact and/or creature cards in your graveyard, "
      "this creature becomes prepared.")
def _lorehold_archivist(card, data, text, m):
    def up(game, perm, **kw):
        if sum(1 for c in perm.controller.graveyard if {"artifact", "creature"} & set(c.types)) >= 3:
            perm._prepared = True
            game.log(f"{perm.name} queda preparada")
    _add_trig(card, "upkeep", up)


@line("whenever this enchantment or another nonland permanent you control is put into a graveyard from the "
      "battlefield, each opponent sacrifices a permanent of their choice that shares a card type with it.")
def _martyrs_bond(card, data, text, m):
    def punish(game, ctrl, dead):
        ts = set(dead.card.types) & _PERM_TYPES
        for o in game.opponents(ctrl):
            pool = [pm for pm in o.battlefield if set(pm.card.types) & ts]
            _pick(game, o, f"Martyr's Bond: sacrificá un permanente que comparta tipo con {dead.name}",
                  [(_cdb()._tgt_label(game, pm), pm) for pm in pool],
                  lambda pm: game.to_graveyard(pm, "sacrificio (Martyr's Bond)") if _alive_in(game, pm) else None,
                  auto=lambda objs: min(objs, key=lambda pm: (_mv(pm.card), pm.is_creature() and pm.power)),
                  kind="sacrifice")

    def other(game, perm, subject=None, player=None, **kw):
        if subject is None or subject is perm or player is not perm.controller or subject.card.is_land():
            return
        punish(game, perm.controller, subject)
    _add_trig(card, "bf_to_gy", other)
    _add_trig(card, "self_to_gy", lambda g, perm, **kw: punish(g, perm.controller, perm))


@line("sacrifice this creature: draw a card. activate only if an opponent has eight or more cards in their "
      "graveyard.")
def _merfolk_windrobber(card, data, text, m):
    _add_ability(card, {"cost": None, "sacrifice_self": True, "label": "Sacrificarla: robar una carta",
                        "effect": lambda g, c, pm, t=None: c.draw(1, g),
                        "only_if": lambda g, p: any(len(o.graveyard) >= 8 for o in g.opponents(p)),
                        "ai": lambda g, me, pm: True})


@line("sacrifice two artifacts: return this card from your graveyard to your hand.")
def _metalwork_colossus(card, data, text, m):
    art = lambda pm: "artifact" in pm.card.types  # noqa: E731
    can, pay = _sac_cost_gy([art, art])

    def eff(game, ctrl, c):
        if _gy_remove(game, ctrl, c):
            ctrl.hand.append(c)
    _add_gy_ability(card, {"cost": None, "label": "Sacrificar dos artefactos: volver a la mano", "can": can,
                           "pay": pay, "effect": eff,
                           "ai": lambda g, p, c: sum(1 for pm in p.battlefield if pm.is_token and "artifact"
                                                     in pm.card.types) >= 2})


@line("whenever this creature attacks, exile the top card of each player's library. you may play those cards this "
      "turn, and you may spend mana as though it were mana of any color to cast those spells.")
def _mezzio_mugger(card, data, text, m):
    def atk(game, perm, **kw):
        ctrl = perm.controller
        for pl in game.players:
            if pl.lost:
                continue
            for c in _exile_top(game, pl, 1):
                _ep_grant(game, ctrl, c, owner=pl, how="any_color", until=game.turn)
    _add_trig(card, "attacks", atk)


@line("whenever this creature mutates, exile the top card of each opponent's library face down. you may look at and "
      "play those cards for as long as they remain exiled.")
def _mindleecher(card, data, text, m):
    def om(game, ctrl, perm):
        for o in game.opponents(ctrl):
            for c in _exile_top(game, o, 1):
                _ep_grant(game, ctrl, c, owner=o)
    card.on_mutate = om


@line("for each creature attacking you or a planeswalker you control, create a token that's a copy of that creature "
      "and that's blocking that creature. exile those tokens at end of combat.")
def _mirror_match(card, data, text, m):
    def attackers_of(game, ctrl):
        return [pm for pl in game.opponents(ctrl) for pm in pl.battlefield
                if pm.attacking is ctrl or (isinstance(pm.attacking, Permanent) and pm.attacking.controller is ctrl)]

    def eff(game, ctrl, targets=None):
        toks = []
        for a in attackers_of(game, ctrl):
            src = getattr(a.card, "_real", None) or a.card
            tok = _token_copy(game, ctrl, src)
            if tok is None:
                continue
            game._apply_block_pairs([a], [(a, tok)])
            toks.append(tok)

        def ex(g, _t=toks):
            for t in _t:
                if _alive_in(g, t):
                    g.exile_permanent(t, "fin del combate")
        game.__dict__.setdefault("delayed_eoc", []).append(ex)
    card.on_cast_resolve = eff
    prev = getattr(card, "cast_only_if", None)
    # "cast this spell only during the declare blockers step" (y que alguien me ataque)
    card.cast_only_if = lambda g, p, _p=prev: g.in_step("declare_blockers") and bool(
        attackers_of(g, p)) and (_p is None or _p(g, p))

    def ai(game, me):
        # el bot lo lanza si lo atacan con bastante: cada copia bloquea (y suele matar) a su original
        atk = attackers_of(game, me)
        return len(atk) >= 2 or sum(max(0, a.power) for a in atk) >= 5
    card.ai_cast_now = ai


@line("whenever this creature becomes tapped, exile up to one target nonland, nontoken permanent. return that card to "
      "the battlefield under its owner's control at the beginning of the next end step.")
def _mistmeadow_vanisher(card, data, text, m):
    def tapped(game, perm, **kw):
        ctrl = perm.controller
        cands = [pm for pl in game.players for pm in pl.battlefield if not pm.card.is_land() and not pm.is_token
                 and game.can_target(ctrl, pm)]

        def go(t):
            inf = _flicker(game, t)
            game.delayed_end.append(lambda g, _i=inf: _unflicker(g, _i))
        _pick(game, ctrl, "Mistmeadow Vanisher: permanente a exiliar hasta el paso final (o ninguno)",
              [(_cdb()._tgt_label(game, pm), pm) for pm in cands], go, allow_none=True,
              auto=lambda objs: max([pm for pm in objs if pm.controller is not ctrl and pm.is_creature()] or [None],
                                    key=lambda pm: (pm.power + pm.toughness) if pm else -1))
    _add_trig(card, "becomes_tapped", tapped)


@line("whenever ~ deals combat damage to a player, return to the battlefield target creature card in your graveyard "
      "that was put there from the battlefield this turn.")
def _moira(card, data, text, m):
    def cd(game, perm, **kw):
        ctrl = perm.controller
        if not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if c.is_creature() and getattr(c, "_left_bf_turn", None) == game.turn],
                      key=_value, reverse=True)
        _pick(game, ctrl, "Moira: criatura que murió este turno al campo", [(c.name, c) for c in pool],
              lambda c: _reanimate(game, ctrl, c), kind="reanimate")
    _add_trig(card, "combat_damage_to_player", cd)


_PERM_KINDS = ("artifact", "battle", "creature", "enchantment", "land", "planeswalker")


@line("during each of your turns, you may play a land and cast a permanent spell of each permanent type from your "
      "graveyard.")
def _muldrotha(card, data, text, m):
    def used(game, pm):
        u = getattr(pm, "_muld", None)
        if not u or u[0] != game.turn:
            u = pm._muld = (game.turn, set())
        return u[1]

    def grant(game, p, c, pm):
        if game.ap() is not p or not _is_perm_card(c):
            return None
        u = used(game, pm)
        if c.is_land():
            if "land" in u:
                return None
            return {"mode": "gy_cast", "grant": True, "land": True, "after": "graveyard",
                    "on_play": lambda g, pl, cc, _pm=pm: used(g, _pm).add("land")}
        free = [t for t in _PERM_KINDS if t != "land" and t in c.types and t not in u]
        if not free or c.cost is None:
            return None
        return {"mode": "gy_cast", "grant": True, "cost": c.cost, "after": "graveyard",
                "on_play": lambda g, pl, cc, _pm=pm, _t=free[0]: used(g, _pm).add(_t),
                "on_undo": lambda g, pl, cc, _pm=pm, _t=free[0]: used(g, _pm).discard(_t)}
    card.gy_cast_grant = grant


@line("{1}{g}, return two lands you control to their owner's hand: return this card from your graveyard to your "
      "hand.")
def _multani(card, data, text, m):
    def lands(p):
        return sorted([pm for pm in p.battlefield if pm.card.is_land()], key=lambda pm: (not pm.tapped, pm.is_token))

    def pay(game, p, c):
        for pm in lands(p)[:2]:
            if _alive_in(game, pm):
                p.battlefield.remove(pm)
                game.note_departure(pm, "bounced")
                if not pm.is_token:
                    game.owner_of(pm.card, p).hand.append(getattr(pm.card, "_real", None) or pm.card)

    def eff(game, ctrl, c):
        if _gy_remove(game, ctrl, c):
            ctrl.hand.append(c)
    _add_gy_ability(card, {"cost": parse_cost("1G"), "label": "Devolver dos tierras: volver a la mano",
                           "can": lambda g, p, c: len(lands(p)) >= 2, "pay": pay, "effect": eff,
                           "ai": lambda g, p, c: len(lands(p)) >= 7})


@line("this creature must be blocked by exactly one creature if able.")
def _nacatl_block(card, data, text, m):
    card.must_be_blocked = True
    card.max_blockers = 1


@line("whenever this creature attacks, create x tokens that are copies of it and that are tapped and attacking, "
      "where x is the number of creatures defending player controls. exile the tokens at the beginning of the next "
      "end step.")
def _nacatl_tokens(card, data, text, m):
    def atk(game, perm, defender=None, **kw):
        ctrl = perm.controller
        dp = defender if isinstance(defender, Player) else getattr(defender, "controller", None)
        if dp is None:
            return
        n = sum(1 for pm in dp.battlefield if pm.is_creature())
        src = getattr(perm.card, "_real", None) or perm.card
        for _ in range(n):
            tok = _token_copy(game, ctrl, src)
            if tok is None:
                continue
            _attack_in(game, ctrl, tok, defender)
            game.delayed_end.append(lambda g, _t=tok: g.exile_permanent(_t, "fin de turno") if _alive_in(g, _t) else None)
    _add_trig(card, "attacks", atk)


@line("whenever you cast a spell from exile, copy it. you may choose new targets for the copy. if it's a permanent "
      "spell, the copy gains haste and \"at the beginning of the end step, sacrifice this permanent.\"")
def _nalfeshnee(card, data, text, m):
    def fx(game, perm, c):
        ctrl = perm.controller
        obj = next((o for o in reversed(game.stack) if getattr(o, "source", None) is c
                    and str(getattr(o, "label", "")).startswith("spell:")), None)
        if _is_perm_card(c):
            def res(g, _c=c, _p=ctrl):
                tok = _token_copy(g, _p, _c)
                if tok is None:
                    return
                tok.perma_keywords.add("haste")

                def sac(gg, _t=tok):
                    if _alive_in(gg, _t):
                        gg.to_graveyard(_t, "sacrificio (fin de turno)")
                g.delayed_end.append(sac)
            game.stack.append(StackObject(ctrl, res, source=c, label=f"copy:{c.name}"))
            game.log(f"Nalfeshnee copia {c.name}")
        elif obj is not None:
            game.copy_spell_on_stack(obj, controller=ctrl)
    _from_exile_triggers_cast_only(card, fx)


def _from_exile_triggers_cast_only(card, fn):
    def on_cast(game, perm, card=None, **kw):
        if card is not None and getattr(card, "_cast_from", None) == "exile":
            fn(game, perm, card)
    _add_trig(card, "cast", on_cast)


@line("whenever ~ deals combat damage to a player, exile the top card of each player's library. until end of turn, "
      "you may play one of those cards. if you cast a spell this way, pay life equal to its mana value rather than "
      "paying its mana cost.")
def _nashi(card, data, text, m):
    def cd(game, perm, **kw):
        ctrl = perm.controller
        group = []
        for pl in game.players:
            if pl.lost:
                continue
            for c in _exile_top(game, pl, 1):
                group.append((c, pl))

        def onp(g, p, cc, _grp=group):
            for c, o in _grp:
                if c is not cc and c in p.exile_play:
                    p.exile_play.remove(c)
                    o.exile.append(c)
        for c, pl in group:
            _ep_grant(game, ctrl, c, owner=pl, how="life", until=game.turn, on_play=onp)
    _add_trig(card, "combat_damage_to_player", cd)


@line("whenever ~ attacks, exile a number of cards from the top of your library equal to the number of differently "
      "named tokens you control. during any turn you attacked with a commander, you may play those cards.")
def _neriv(card, data, text, m):
    def atk(game, perm, **kw):
        ctrl = perm.controller
        n = len({pm.name for pm in ctrl.battlefield if pm.is_token})
        for c in _exile_top(game, ctrl, n):
            _ep_grant(game, ctrl, c, cond=lambda g, p, cc: getattr(p, "_cmdr_attack_turn", None) == g.turn)
    _add_trig(card, "attacks", atk)


@line("whenever one or more tokens you control attack a player, exile the top card of your library. during any turn "
      "you attacked with a token, you may play that card.")
def _neyali(card, data, text, m):
    def ya(game, perm, **kw):
        ctrl = perm.controller
        toks = [a for a in (getattr(game, "_last_declared", None) or []) if a.controller is ctrl and a.is_token
                and isinstance(a.attacking, Player)]
        if not toks:
            return
        for c in _exile_top(game, ctrl, 1):
            _ep_grant(game, ctrl, c, cond=lambda g, p, cc: getattr(p, "_token_attack_turn", None) == g.turn)
    _add_trig(card, "you_attack", ya)


@line("rogue trader — whenever ~ deals combat damage to a player, you may have that player return target permanent "
      "card from their graveyard to their hand. if you do, that player chooses a permanent card in your graveyard, "
      "then you put it onto the battlefield under your control.")
def _neyam(card, data, text, m):
    def cd(game, perm, defender=None, **kw):
        ctrl = perm.controller
        if not isinstance(defender, Player) or not _gy_targetable(game):
            return
        theirs = sorted([c for c in defender.graveyard if _is_perm_card(c)], key=_value)
        mine = [c for c in ctrl.graveyard if _is_perm_card(c)]
        if not theirs:
            return

        def ret(c):
            if not _gy_remove(game, defender, c):
                return
            defender.hand.append(c)
            game.log(f"{defender.name} devuelve {c.name} a su mano (Neyam)")
            pool = [x for x in ctrl.graveyard if _is_perm_card(x)]
            _pick(game, defender, f"Neyam Shai Murad: elegí una carta de permanente del cementerio de {ctrl.name}",
                  [(x.name, x) for x in pool], lambda x: _reanimate(game, ctrl, x),
                  auto=lambda objs: min(objs, key=_value), kind="reanimate")
        _pick(game, ctrl, f"Neyam Shai Murad: carta de permanente que {defender.name} devuelve a su mano (o ninguna)",
              [(c.name, c) for c in theirs], ret, allow_none=True,
              auto=lambda objs: objs[0] if len(mine) >= 2 and min(_mv(x) for x in mine) >= 2 else None)
    _add_trig(card, "combat_damage_to_player", cd)


@line("{1}, exile two creature cards from a single graveyard: create a 1/1 green saproling creature token.")
def _night_soil(card, data, text, m):
    def gy_of(game, perm):
        ok = [pl for pl in game.players if sum(1 for c in pl.graveyard if c.is_creature()) >= 2]
        ok.sort(key=lambda pl: pl is perm.controller)
        return ok[0] if ok else None

    def gys(game):
        return [pl for pl in game.players if sum(1 for c in pl.graveyard if c.is_creature()) >= 2]

    def pay(game, perm):
        pl = _pay_pref(game, perm, "gy")
        picked = [c for c in (_pay_pref(game, perm, "c1"), _pay_pref(game, perm, "c2")) if c is not None]
        if pl not in gys(game) or len(picked) != 2 or any(c not in pl.graveyard for c in picked):
            pl = gy_of(game, perm)
            if pl is None:
                return
            picked = sorted([c for c in pl.graveyard if c.is_creature()], key=_value,
                            reverse=pl is not perm.controller)[:2]
        for c in picked:
            _gy_exile(game, pl, c)

    def ask(game, perm, ans):
        if "gy" not in ans:
            return ("gy", f"{perm.name}: ¿de qué cementerio exiliás dos cartas de criatura?",
                    [(f"{pl.name} ({sum(1 for c in pl.graveyard if c.is_creature())} criaturas)", pl)
                     for pl in gys(game)])
        pl = ans["gy"]
        for key, n in (("c1", "primera"), ("c2", "segunda")):
            if key not in ans:
                return (key, f"{perm.name}: {n} carta de criatura del cementerio de {pl.name} a exiliar.",
                        [(c.name, c) for c in pl.graveyard if c.is_creature() and c is not ans.get("c1")])
        return None
    _add_ability(card, {"cost": parse_cost("1"), "label": "Exiliar dos criaturas de un cementerio: Saproling",
                        "can": lambda g, pm: gy_of(g, pm) is not None, "pay": pay, "pay_ask": ask,
                        "effect": lambda g, c, pm, t=None: _cards().make_token(g, c, "Saproling", 1, 1,
                                                                               subtypes=("Saproling",), colors=("G",)),
                        "ai": lambda g, me, pm: any(sum(1 for c in o.graveyard if c.is_creature()) >= 2
                                                    for o in g.opponents(me))})


@line("this creature and enchanted creature each get +x/+x, where x is the number of creature cards in all "
      "graveyards.")
def _nighthowler(card, data, text, m):
    def sm(src, tgt):
        g = src.game
        if g is None:
            return (0, 0)
        if tgt is not src and tgt is not getattr(src, "enchanting", None):
            return (0, 0)
        if tgt is src and getattr(src, "enchanting", None) is not None:
            return (0, 0)
        x = sum(1 for pl in g.players for c in pl.graveyard if c.is_creature())
        return (x, x)
    prev = card.static_mod
    card.static_mod = sm if prev is None else (lambda s, t, _a=prev, _b=sm: tuple(
        x + y for x, y in zip(_a(s, t) or (0, 0), _b(s, t) or (0, 0))))


@line("whenever a land you control enters, if you control seven or more lands, exile ~, then return her to the "
      "battlefield transformed under her owner's control.")
def _nissa_vastwood(card, data, text, m):
    def lf(game, perm, **kw):
        if sum(1 for pm in perm.controller.battlefield if pm.card.is_land()) >= 7:
            _exile_return_transformed(game, perm)
    _add_trig(card, "landfall", lf)


@line("put target card from a graveyard on top of its owner's library.")
def _noxious_revival(card, data, text, m):
    def eff(game, ctrl, targets=None):
        if not _gy_targetable(game):
            return
        pool = [(c, pl) for pl in game.players for c in pl.graveyard]
        pool.sort(key=lambda x: (x[1] is ctrl, _value(x[0])), reverse=True)

        def go(co):
            c, pl = co
            if _gy_remove(game, pl, c):
                pl.library.append(c)
                game.log(f"{c.name} vuelve a la cima de la biblioteca de {pl.name}")
        _pick(game, ctrl, "Noxious Revival: carta de un cementerio a la cima de la biblioteca de su dueño",
              [(f"{c.name} · {pl.name}", (c, pl)) for c, pl in pool], go)
    card.on_cast_resolve = eff


@line("at the beginning of each player's upkeep, that player chooses target player who controls more creatures than "
      "they do and is their opponent. the first player may reveal cards from the top of their library until they "
      "reveal a creature card. if the first player does, that player puts that card onto the battlefield and all "
      "other cards revealed this way into their graveyard.")
def _oath_of_druids(card, data, text, m):
    def up(game, perm, active=None, **kw):
        p = active
        if p is None or p.lost:
            return
        mine = sum(1 for pm in p.battlefield if pm.is_creature())
        if not any(sum(1 for pm in o.battlefield if pm.is_creature()) > mine and not o.has_hexproof()
                   for o in game.opponents(p)):
            return

        def go():
            hit, rest = _exile_until(game, p, lambda c: c.is_creature())
            for c in rest:
                c._from_lib_turn = game.turn
                p.graveyard.append(c)
                game.emit("to_graveyard", player=p, card=c)
            if hit is not None:
                game.move_to_battlefield(hit, p)
                game.log(f"Oath of Druids: {p.name} pone {hit.name} en el campo")
        _may(game, p, "Oath of Druids: ¿revelar hasta una criatura y ponerla en el campo?", go,
             auto=lambda: len(p.library) >= 15)
    _add_trig(card, "each_upkeep", up)


@line("when you cast this spell, reveal cards from the top of your library until you reveal x creature cards. put all "
      "creature cards revealed this way into your graveyard, then put the rest on the bottom of your library in a "
      "random order.")
def _old_stickfingers(card, data, text, m):
    def ct(game, player, _card=card):
        x = getattr(_card, "_cast_x", 0) or 0
        cr, rest = [], []
        while player.library and len(cr) < x:
            c = player.library.pop()
            (cr if c.is_creature() else rest).append(c)
        for c in cr:
            c._from_lib_turn = game.turn
            player.graveyard.append(c)
            game.emit("to_graveyard", player=player, card=c)
        _bottom_random(game, player, rest)
        game.log(f"Old Stickfingers: {len(cr)} criatura(s) al cementerio")
    card.cast_trigger = ct


@line("{2}{r}{w}, tap an untapped rebel you control: return this card from your graveyard to the battlefield tapped.")
def _otharri(card, data, text, m):
    def rebels(p):
        return [pm for pm in p.battlefield if not pm.tapped and pm.has_subtype("Rebel")]

    def pay(game, p, c):
        r = sorted(rebels(p), key=lambda pm: pm.power)[:1]
        for pm in r:
            pm.tapped = True

    def eff(game, ctrl, c):
        _reanimate(game, ctrl, c, tapped=True)
    _add_gy_ability(card, {"cost": parse_cost("2RW"), "label": "Girar un Rebelde: volver al campo girada",
                           "can": lambda g, p, c: bool(rebels(p)), "pay": pay, "effect": eff})


@line("exile ~: each creature you control that's an artifact or human gains indestructible until end of turn.")
def _paladin_danse(card, data, text, m):
    def eff(game, ctrl, perm, targets=None):
        for pm in ctrl.creatures():
            if "artifact" in pm.card.types or pm.has_subtype("Human"):
                pm.temp_keywords.add("indestructible")
    _add_ability(card, {"cost": None, "exile_self": True, "label": "Exiliarlo: indestructible a artefactos y Humanos",
                        "effect": eff,
                        "ai": lambda g, me, pm: any("wipe" in (getattr(getattr(o, "source", None), "tags", None) or ())
                                                    for o in g.stack)})


@line("commander creatures you own have \"whenever you cast a spell from exile, this creature deals damage equal to "
      "that spell's mana value to target opponent.\"")
def _passionate_archaeologist(card, data, text, m):
    def fx(game, perm, c):
        ctrl = perm.controller
        n = _mv(c)
        for cm in [pm for pm in ctrl.battlefield if pm.is_creature() and ctrl.is_commander(
                getattr(pm.card, "_real", None) or pm.card) and game.owner_of(pm.card, ctrl) is ctrl]:
            opps = [o for o in game.opponents(ctrl) if not o.lost and not o.has_hexproof()]
            _pick(game, ctrl, f"{cm.name}: {n} de daño a un rival", [(o.name, o) for o in opps],
                  lambda o, _cm=cm: game.deal_damage(_cm, o, n), auto=lambda objs: min(objs, key=lambda o: o.life))
    _from_exile_triggers_cast_only(card, fx)


@line("whenever this creature attacks, create a tapped and attacking token that's a copy of the exiled card, except "
      "it's an illusion in addition to its other types. sacrifice that token at end of combat.")
def _phantom_steed(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [pm for pm in ctrl.creatures() if pm is not perm and game.can_target(ctrl, pm)]

        def go(t):
            real = getattr(t.card, "_real", None) or t.card
            own = game.owner_of(real, ctrl)
            tok = t.is_token
            game.exile_permanent(t, "Phantom Steed")
            if not tok and real in own.exile:
                _ex_with(perm, real, own)
        _pick(game, ctrl, "Phantom Steed: otra criatura tuya a exiliar", [(_cdb()._tgt_label(game, pm), pm)
                                                                          for pm in pool], go,
              auto=lambda objs: max(objs, key=lambda pm: (not pm.is_token, pm.card.on_etb is not None, pm.power)))
    card.on_etb = etb

    def leave(game, ctrl, perm):
        for c, o in _exiled_with(perm):
            if _take_from_exile(game, c, o) and not o.lost:
                game.move_to_battlefield(c, o)
        perm._exiled_with = []
    card.on_leave = leave

    def atk(game, perm, defender=None, **kw):
        ctrl = perm.controller
        for c, o in _exiled_with(perm)[:1]:
            tok = _token_copy(game, ctrl, c, lambda x: setattr(x, "subtypes", set(x.subtypes) | {"Illusion"}))
            if tok is None:
                continue
            _attack_in(game, ctrl, tok, defender)
            game.__dict__.setdefault("delayed_eoc", []).append(
                lambda g, _t=tok: g.to_graveyard(_t, "sacrificio (fin del combate)") if _alive_in(g, _t) else None)
    _add_trig(card, "attacks", atk)


@line("this creature gets +x/+y, where x is the exiled creature card's power and y is its toughness.")
def _phyrexian_ingester(card, data, text, m):
    def etb(game, ctrl, perm):
        cands = [pm for pl in game.players for pm in pl.battlefield if pm.is_creature() and not pm.is_token
                 and pm is not perm and game.can_target(ctrl, pm)]

        def go(t):
            real = getattr(t.card, "_real", None) or t.card
            own = game.owner_of(real, t.controller)
            game.exile_permanent(t, "Phyrexian Ingester")
            if real in own.exile:
                _ex_with(perm, real, own)
                perm._ingested = real
        _pick(game, ctrl, "Phyrexian Ingester: criatura no ficha a exiliar (o ninguna)",
              [(_cdb()._tgt_label(game, pm), pm) for pm in cands], go, allow_none=True,
              auto=lambda objs: max([pm for pm in objs if pm.controller is not ctrl] or [None],
                                    key=lambda pm: (pm.power + pm.toughness) if pm else -1))
    card.on_etb = etb

    def sm(src, tgt):
        c = getattr(src, "_ingested", None)
        if tgt is not src or c is None:
            return (0, 0)
        return (c.power or 0, c.toughness or 0)
    prev = card.static_mod
    card.static_mod = sm if prev is None else (lambda s, t, _a=prev, _b=sm: tuple(
        x + y for x, y in zip(_a(s, t) or (0, 0), _b(s, t) or (0, 0))))


@line("at the beginning of your upkeep, each player exiles cards from the top of their library until they exile a "
      "nonland card. an opponent chooses a nonland card exiled this way. you may cast up to two spells from among "
      "the other cards exiled this way without paying their mana costs.")
def _plargg_and_nassari(card, data, text, m):
    def up(game, perm, **kw):
        ctrl = perm.controller
        hits = []
        for pl in game.players:
            if pl.lost:
                continue
            hit, rest = _exile_until(game, pl, lambda c: not c.is_land())
            pl.exile.extend(rest)
            if hit is not None:
                pl.exile.append(hit)
                hits.append((hit, pl))
        opps = [o for o in game.opponents(ctrl) if not o.lost]
        if not hits or not opps:
            return

        def after_veto(veto):
            rest = [(c, o) for c, o in hits if c is not veto[0]]

            def casts(sel):
                for c, o in sel:
                    if c in o.exile:
                        o.exile.remove(c)
                        _cast_free(game, ctrl, c, owner=o, on_fail=lambda _c=c, _o=o: _o.exile.append(_c))
            _pick_cards(game, ctrl, "Plargg and Nassari: hasta dos hechizos a lanzar gratis", rest, 2, casts,
                        auto=lambda objs: sorted(objs, key=lambda co: _mv(co[0]), reverse=True)[:2],
                        label=lambda co: f"{co[0].name} (VM {_mv(co[0])}) · {co[1].name}")
        chooser = min(opps, key=lambda o: o.life) if not any(_human(game, o) for o in opps) else \
            next(o for o in opps if _human(game, o))
        _pick(game, chooser, "Plargg and Nassari: elegí la carta que NO se lanza",
              [(f"{c.name} (VM {_mv(c)})", (c, o)) for c, o in hits], after_veto,
              auto=lambda objs: max(objs, key=lambda co: _mv(co[0])))
    _add_trig(card, "upkeep", up)


@line("whenever one or more cards are put into your graveyard from your library, each opponent loses 1 life for each "
      "card type among those cards.")
def _polluted_cistern(card, data, text, m):
    def tg(game, perm, card=None, player=None, **kw):
        ctrl = perm.controller
        if card is None or player is not ctrl or getattr(card, "_from_lib_turn", None) != game.turn:
            return
        b = getattr(card, "_evt_batch", None)
        done = perm.__dict__.setdefault("_fxb_batch", set())
        if b in done:
            return
        done.add(b)
        cs = [c for c in ctrl.graveyard if getattr(c, "_evt_batch", None) == b
              and getattr(c, "_from_lib_turn", None) == game.turn]
        n = len({t for c in cs for t in c.types if t in _CARD_TYPES})
        for o in game.opponents(ctrl):
            o.life -= n
        game.log(f"Polluted Cistern: cada rival pierde {n}")
    _add_trig(card, "to_graveyard", tg)


@line("until end of turn, creatures you control gain menace and \"whenever this creature deals combat damage to a "
      "player, exile the top card of that player's library face down. you may look at and play that card for as long "
      "as it remains exiled, and you may spend mana as though it were mana of any color to cast that spell.\"")
def _predators_hour(card, data, text, m):
    def cd(game, perm, defender=None, **kw):
        if isinstance(defender, Player):
            for c in _exile_top(game, defender, 1):
                _ep_grant(game, perm.controller, c, owner=defender, how="any_color")

    def eff(game, ctrl, targets=None):
        for pm in ctrl.creatures():
            pm.temp_keywords.add("menace")
            pm._gained_triggers = list(pm.__dict__.get("_gained_triggers") or []) + [
                ("combat_damage_to_player", cd, game.turn)]
    card.on_cast_resolve = eff


@line("if this creature would enter and it wasn't cast or no mana was spent to cast it, exile it instead.")
def _primeval_spawn(card, data, text, m):
    card.enter_only_if_paid = True


@line("exile a face-down permanent you control face up: you may play that card this turn.")
def _primordial_mist(card, data, text, m):
    def fds(perm):
        return [pm for pm in perm.controller.battlefield if getattr(pm.card, "_fd_kind", None) in (
            "manifest", "morph", "disguise", "cloak", "face_down", "megamorph")]

    def pay(game, perm):
        pool = fds(perm)
        if not pool:
            return
        t = _pay_pref(game, perm, "fd")
        if t not in pool:
            t = max(pool, key=lambda pm: _mv(pm.card._real))
        real = t.card._real
        game.exile_permanent(t, "coste (Primordial Mist)")
        perm._mist_card = real

    def ask(game, perm, ans):
        if "fd" in ans:
            return None
        return ("fd", f"{perm.name}: elegí qué permanente boca abajo exiliar boca arriba (lo podés jugar este turno).",
                [(f"{pm.card._real.name} (boca abajo)", pm) for pm in fds(perm)])

    def eff(game, ctrl, perm, targets=None):
        c = perm.__dict__.pop("_mist_card", None)
        if c is not None and c in ctrl.exile:
            _ep_grant(game, ctrl, c, until=game.turn)
    _add_ability(card, {"cost": None, "label": "Exiliar boca arriba un permanente boca abajo: jugarlo este turno",
                        "can": lambda g, pm: bool(fds(pm)), "pay": pay, "pay_ask": ask, "effect": eff,
                        "ai": lambda g, me, pm: any(me.can_pay(x.card._real.cost) for x in fds(pm)
                                                    if x.card._real.cost is not None and not x.card._real.is_creature())})


@line("pact boon — whenever you play a card from exile, create a treasure token.")
def _prosper(card, data, text, m):
    _from_exile_triggers(card, lambda g, perm, c: _cards().make_resource_token(g, perm.controller, "treasure"))


@line("when this creature enters or becomes monstrous, exile up to two target artifacts and/or enchantments "
      "controlled by different players.")
def _protector_of_the_wastes(card, data, text, m):
    def run(game, ctrl, perm):
        sel = []

        def step(pl, nxt):
            if len(sel) >= 2:
                nxt()
                return
            cands = [pm for pm in pl.battlefield if ({"artifact", "enchantment"} & set(pm.card.types))
                     and game.can_target(ctrl, pm)]
            _pick(game, ctrl, f"Protector of the Wastes: artefacto/encantamiento de {pl.name} (o ninguno)",
                  [(_cdb()._tgt_label(game, pm), pm) for pm in cands], lambda pm: (sel.append(pm), nxt()),
                  allow_none=True, on_none=nxt,
                  auto=(lambda objs: max(objs, key=lambda pm: _mv(pm.card))) if pl is not ctrl else (lambda o: None))

        def done():
            for pm in sel:
                if _alive_in(game, pm):
                    game.exile_permanent(pm, "Protector of the Wastes")
        _seq([p for p in game.players if not p.lost], step, done)
    _add_etb(card, lambda g, c, pm: run(g, c, pm))
    _add_trig(card, "monstrous", lambda g, perm, **kw: run(g, perm.controller, perm))


def _imprint_from_hand(card, pred, label):
    """'Imprint — When this artifact enters, you may exile a <X> card from your hand' + '{X}, {T}: Create a token
    that's a copy of the exiled card. X is the mana value of that card.'"""
    def etb(game, ctrl, perm):
        pool = [c for c in ctrl.hand if pred(c)]

        def go(c):
            if c in ctrl.hand:
                ctrl.hand.remove(c)
                ctrl.exile.append(c)
                _ex_with(perm, c, ctrl)
                perm._imprinted = c
                game.log(f"{ctrl.name} imprime {c.name}")
        _pick(game, ctrl, f"{perm.name}: {label} de tu mano a exiliar (o ninguna)", [(c.name, c) for c in pool], go,
              allow_none=True, auto=lambda objs: max(objs, key=_value), kind="discard")
    card.on_etb = etb

    def cost_of(perm):
        c = getattr(perm, "_imprinted", None)
        return Cost(_mv(c), ()) if c is not None else None

    def can(game, perm):
        c = getattr(perm, "_imprinted", None)
        return c is not None and c in game.owner_of(c, perm.controller).exile and perm.controller.can_pay(cost_of(perm))

    def pay(game, perm):
        perm.controller.pay(cost_of(perm))

    def eff(game, ctrl, perm, targets=None):
        c = getattr(perm, "_imprinted", None)
        if c is not None:
            _token_copy(game, ctrl, c)
    abs_ = [ab for ab in (card.activated_abilities or ()) if not (ab.get("tap") and "cop" in (ab.get("label") or "").lower())]
    card.activated_abilities = tuple(abs_) + ({"cost": None, "tap": True, "label": "{X}: ficha copia de la carta impresa",
                                               "can": can, "pay": pay, "effect": eff},)


@line("imprint — when this artifact enters, you may exile an artifact card from your hand.")
def _prototype_portal(card, data, text, m):
    _imprint_from_hand(card, lambda c: "artifact" in c.types, "artefacto")


@line("imprint — when this artifact enters, you may exile a creature card from your hand.")
def _soul_foundry(card, data, text, m):
    _imprint_from_hand(card, lambda c: c.is_creature(), "criatura")


@line("whenever another nontoken elf is put into your graveyard from the battlefield, you may create a 1/1 green elf "
      "warrior creature token.")
def _prowess_of_the_fair(card, data, text, m):
    def tg(game, perm, subject=None, player=None, **kw):
        ctrl = perm.controller
        if subject is None or subject is perm or subject.is_token or not subject.has_subtype("Elf"):
            return
        if game.owner_of(getattr(subject.card, "_real", None) or subject.card, player) is not ctrl:
            return
        _may(game, ctrl, "Prowess of the Fair: ¿crear un Elf Warrior 1/1?",
             lambda: _cards().make_token(game, ctrl, "Elf Warrior", 1, 1, subtypes=("Elf", "Warrior"), colors=("G",)))
    _add_trig(card, "bf_to_gy", tg)


@line("harbinger of despair — whenever this creature or another nontoken artifact you control is put into a "
      "graveyard from the battlefield or is put into exile from the battlefield, target opponent loses 1 life and "
      "you gain 1 life.")
def _psychomancer(card, data, text, m):
    def drain(game, ctrl):
        opps = [o for o in game.opponents(ctrl) if not o.lost and not o.has_hexproof()]

        def go(o):
            o.life -= 1
            game.gain_life(ctrl, 1)
        _pick(game, ctrl, "Psychomancer: rival que pierde 1", [(o.name, o) for o in opps], go,
              auto=lambda objs: min(objs, key=lambda o: o.life))

    def other(game, perm, subject=None, player=None, **kw):
        ctrl = perm.controller
        subj = subject
        if subj is None or subj is perm or subj.is_token or "artifact" not in subj.card.types:
            return
        if (player or subj.controller) is not ctrl:
            return
        drain(game, ctrl)
    _add_trig(card, "bf_to_gy", other)
    _add_trig(card, "leave", lambda g, perm, subject=None, **kw: other(g, perm, subject=subject,
                                                                         player=getattr(subject, "controller", None)))

    def self_leave(game, ctrl, perm):
        real = getattr(perm.card, "_real", None) or perm.card

        def res(g, _c=real, _p=ctrl):
            own = g.owner_of(_c, _p)
            if _c in own.graveyard or _c in own.exile:
                drain(g, _p)
        if not perm.is_token:
            game.stack.append(StackObject(ctrl, res, source=perm, label=f"trigger:{perm.name}", kind="trigger"))
    _add_leave(card, self_leave)


@line("you may cast this card from your graveyard by paying {2}{w} rather than paying its mana cost.")
def _raffines_guidance(card, data, text, m):
    card.gy_play = {"mode": "gy_cast", "grant": True, "cost": parse_cost("2W"), "after": "graveyard"}


@line("whenever one or more pirates you control deal combat damage to a player, exile the top card of that player's "
      "library. you may cast that card for as long as it remains exiled.")
def _ramirez_pillager(card, data, text, m):
    def dmg(game, perm, source=None, target=None, amount=0, combat=False, **kw):
        ctrl = perm.controller
        if not combat or amount <= 0 or not isinstance(target, Player) or not isinstance(source, Permanent) \
                or source.controller is not ctrl or not source.has_subtype("Pirate"):
            return
        key = (game.turn, getattr(game, "_dmg_step", 0), id(target))
        done = perm.__dict__.setdefault("_fxb_batch", set())
        if key in done:
            return
        done.add(key)
        for c in _exile_top(game, target, 1):
            _ep_grant(game, ctrl, c, owner=target, kinds=lambda x: not x.is_land())
    _add_trig(card, "__x_damage", dmg)


@line("each noncreature spell you cast from exile has conspire.")
def _rassilon(card, data, text, m):
    card.grant_conspire = lambda g, p, c: not c.is_creature() and getattr(c, "_cast_zone", None) == "exile"


@line("once during each of your turns, you may cast a spell from among cards in your graveyard that were milled this "
      "turn.")
def _raul(card, data, text, m):
    base = _once_turn_grant(lambda c: True, "_raul_turn")

    def grant(game, p, c, pm):
        if getattr(c, "_milled_turn", None) != game.turn or c.is_land():
            return None
        return base(game, p, c, pm)
    card.gy_cast_grant = grant


@line("plasma incinerator — whenever this creature attacks, if a card is exiled with it, it gets +x/+x until end of "
      "turn, where x is the power of the exiled card.")
def _redemptor_dreadnought(card, data, text, m):
    def ct(game, player, _card=card):
        pool = [c for c in player.graveyard if c.is_creature()]
        if not pool:
            return

        def go(c):
            if _gy_exile(game, player, c):
                _card._fallen = c
        _pick(game, player, "Fallen Warrior: exiliar una criatura de tu cementerio (o ninguna)",
              [(f"{c.name} ({c.power}/{c.toughness})", c) for c in pool], go, allow_none=True,
              auto=lambda objs: max(objs, key=lambda c: c.power) if max(c.power for c in objs) >= 3 else None)
    card.cast_trigger = ct
    if (card.additional_cost or {}).get("exile_gy"):     # el coste opcional lo paga ct (recuerda qué exilió)
        card.additional_cost = {k: v for k, v in card.additional_cost.items() if k != "exile_gy"}

    def etb(game, ctrl, perm):
        c = perm.card.__dict__.pop("_fallen", None)
        if c is not None and getattr(perm, "_was_cast", False):
            _ex_with(perm, c, ctrl)
    _add_etb(card, etb)

    def atk(game, perm, **kw):
        ex = _exiled_with(perm)
        if ex:
            x = ex[0][0].power or 0
            perm.temp_pt[0] += x
            perm.temp_pt[1] += x
    _add_trig(card, "attacks", atk)


@line("choose target creature. when that creature dies this turn, return a creature card from its owner's graveyard "
      "to the battlefield under the control of that creature's owner.")
def _reincarnation(card, data, text, m):
    def eff(game, ctrl, targets=None):
        tg = next((t for t in (targets or []) if isinstance(t, Permanent) and t.is_creature()), None)

        def arm(t):
            def watch(g, subject, _t=t):
                if subject is not _t:
                    return
                real = getattr(_t.card, "_real", None) or _t.card
                own = g.owner_of(real, _t.controller)
                pool = sorted([c for c in own.graveyard if c.is_creature()], key=_value, reverse=True)
                _pick(g, ctrl, f"Reincarnation: criatura del cementerio de {own.name} al campo",
                      [(c.name, c) for c in pool], lambda c: _reanimate(g, own, c),
                      auto=(lambda objs: max(objs, key=_value)) if own is ctrl else (lambda objs: min(objs, key=_value)),
                      kind="reanimate")
            game.__dict__.setdefault("_death_watch", []).append((game.turn, ctrl, watch))
        if tg is not None:
            arm(tg)
            return
        cands = [pm for pl in game.players for pm in pl.battlefield if pm.is_creature() and game.can_target(ctrl, pm)]
        _pick(game, ctrl, "Reincarnation: criatura elegida", [(_cdb()._tgt_label(game, pm), pm) for pm in cands], arm,
              auto=lambda objs: min([pm for pm in objs if pm.controller is ctrl] or objs, key=lambda pm: pm.toughness))
    card.on_cast_resolve = eff


@line("whenever this creature attacks, exile up to one target instant or sorcery card from your graveyard and copy "
      "it. you may cast the copy without paying its mana cost.")
def _renegade_bull(card, data, text, m):
    def atk(game, perm, **kw):
        ctrl = perm.controller
        if not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if _is_IS(c)], key=_value, reverse=True)

        def go(c):
            if not _gy_exile(game, ctrl, c):
                return
            cp = _dc(game, c)
            _may(game, ctrl, f"Renegade Bull: ¿lanzar una copia de {c.name} gratis?",
                 lambda: _cast_free(game, ctrl, cp, copy_spell=True))
        _pick(game, ctrl, "Renegade Bull: instantáneo/conjuro de tu cementerio a exiliar y copiar (o ninguno)",
              [(c.name, c) for c in pool], go, allow_none=True)
    _add_trig(card, "attacks", atk)


def _revivify_full(card):
    def eff(game, ctrl, targets=None):
        cs = [c for c in ctrl.graveyard if c.is_creature() and getattr(c, "_left_bf_turn", None) == game.turn]
        r = _roll(game, ctrl, 20) + len(cs)
        for c in cs:
            if r >= 15:
                _reanimate(game, ctrl, c)
            elif _gy_remove(game, ctrl, c):
                ctrl.hand.append(c)
        game.log(f"Revivify ({r}): {len(cs)} criatura(s) {'al campo' if r >= 15 else 'a la mano'}")
    card.on_cast_resolve = eff


@line("roll a d20 and add the number of creature cards in your graveyard that were put there from the battlefield "
      "this turn.")
def _revivify_roll(card, data, text, m):
    _revivify_full(card)
    card.fxb_revivify = True


@line("15+ | return those cards from your graveyard to the battlefield.")
def _revivify_high(card, data, text, m):
    _revivify_full(card)


@line("at the beginning of combat on your turn, create x tokens that are copies of another target creature you "
      "control, where x is one plus the number of instant and sorcery spells you've cast this turn. they gain haste. "
      "exile them at the beginning of the next end step.")
def _rionya(card, data, text, m):
    def bc(game, perm, **kw):
        ctrl = perm.controller
        log = getattr(ctrl, "_cast_log", None)
        x = 1 + (sum(1 for c in log[1] if _is_IS(c)) if log and log[0] == game.turn else 0)
        cands = [pm for pm in ctrl.creatures() if pm is not perm and game.can_target(ctrl, pm)]

        def go(t):
            src = getattr(t.card, "_real", None) or t.card
            for _ in range(x):
                tok = _token_copy(game, ctrl, src)
                if tok is None:
                    continue
                tok.temp_keywords.add("haste")
                game.delayed_end.append(lambda g, _t=tok: g.exile_permanent(_t, "fin de turno") if _alive_in(g, _t)
                                        else None)
        _pick(game, ctrl, f"Rionya: criatura a copiar {x} vez(ces)", [(_cdb()._tgt_label(game, pm), pm) for pm in cands],
              go, auto=lambda objs: max(objs, key=lambda pm: (pm.card.on_etb is not None, pm.power)))
    _add_trig(card, "begin_combat", bc)


@line("imprint — whenever a player casts an instant or sorcery spell from their hand, exile it instead of putting it "
      "into a graveyard as it resolves.")
def _river_song_imprint(card, data, text, m):
    def hook(game, src, caster, c):
        if not _is_IS(c) or getattr(c, "_cast_from", None) != "hand":
            return False
        own = game.owner_of(c, caster)
        own.exile.append(c)
        _ex_with(src, c, own)
        game.log(f"River Song's Diary exilia {c.name}")
        return True
    card.spell_exile_hook = hook


@line("at the beginning of your upkeep, if there are four or more cards exiled with this artifact, choose one of them "
      "at random. you may cast it without paying its mana cost.")
def _river_song_upkeep(card, data, text, m):
    def up(game, perm, **kw):
        ctrl = perm.controller
        ex = _exiled_with(perm)
        if len(ex) < 4:
            return
        c, o = game.rng.choice(ex)

        def go():
            if c in o.exile:
                o.exile.remove(c)
                _cast_free(game, ctrl, c, owner=o, on_fail=lambda: o.exile.append(c))
        _may(game, ctrl, f"River Song's Diary: ¿lanzar {c.name} gratis?", go)
    _add_trig(card, "upkeep", up)


@line("whenever a player casts an instant or sorcery spell, exile it instead of putting it into a graveyard as it "
      "resolves.")
def _rod_of_absorption(card, data, text, m):
    def hook(game, src, caster, c):
        if not _is_IS(c) or getattr(c, "_cast_turn", None) != game.turn:
            return False
        own = game.owner_of(c, caster)
        own.exile.append(c)
        _ex_with(src, c, own)
        return True
    card.spell_exile_hook = hook


@line("whenever this creature or another goblin you control dies, exile the top card of your library. if it's a "
      "goblin creature card, you may cast that card until the end of your next turn.")
def _rundvelt(card, data, text, m):
    def died(game, perm, subject=None, player=None, self_death=False, **kw):
        ctrl = perm.controller
        if not self_death and (subject is None or player is not ctrl or not subject.has_subtype("Goblin")):
            return
        for c in _exile_top(game, ctrl, 1):
            if c.is_creature() and "goblin" in {s.lower() for s in c.subtypes}:
                _ep_grant(game, ctrl, c, cond=_until_end_of_next_turn(game, ctrl))
            else:
                ctrl.exile.append(c)
    _add_trig(card, "death", died)


@line("return target exiled card with flashback you own to your hand.")
def _runic_repetition(card, data, text, m):
    def eff(game, ctrl, targets=None):
        pool = [c for c in ctrl.exile if (getattr(c, "gy_play", None) or {}).get("mode") == "flashback"]

        def go(c):
            if c in ctrl.exile:
                ctrl.exile.remove(c)
                ctrl.hand.append(c)
        _pick(game, ctrl, "Runic Repetition: carta exiliada con flashback a tu mano", [(c.name, c) for c in pool], go,
              auto=lambda objs: max(objs, key=_value))
    card.on_cast_resolve = eff


@line("squad—exile four cards from your graveyard.")
def _ruthless_radrat(card, data, text, m):
    card.squad_exile = 4


# --------------------------------------------------------------------------- #
# S / T / U / V / W / X / Y / Z
# --------------------------------------------------------------------------- #

@line("blitz—{2}{r}{r}, discard a card.")
def _sabin_blitz(card, data, text, m):
    card.blitz_cost = parse_cost("2RR")
    card.blitz_discard = 1


@line("you may cast this card from your graveyard using its blitz ability.")
def _sabin_gy_blitz(card, data, text, m):
    card.blitz_from_gy = True
    card.gy_play = {"mode": "blitz", "alt_haste": "blitz", "cost": getattr(card, "blitz_cost", None) or parse_cost("2RR"),
                    "after": "graveyard"}


@line("reveal the top x cards of your library. you may put any number of artifact cards with mana value x or less "
      "from among them onto the battlefield. then put all cards revealed this way that weren't put onto the "
      "battlefield into your graveyard.")
def _saheelis_directive(card, data, text, m):
    def eff(game, ctrl, targets=None):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        top = _exile_top(game, ctrl, x)
        ok = [c for c in top if "artifact" in c.types and _mv(c) <= x]

        def done(sel):
            for c in sel:
                game.move_to_battlefield(c, ctrl)
            for c in top:
                if not any(c is s_ for s_ in sel):
                    c._from_lib_turn = game.turn
                    ctrl.graveyard.append(c)
                    game.emit("to_graveyard", player=ctrl, card=c)
        _pick_cards(game, ctrl, "Saheeli's Directive: artefactos al campo", ok, len(ok), done, auto=lambda objs: objs)
    card.on_cast_resolve = eff
    card.x_spell = True


@line("whenever one or more land cards are put into your graveyard from anywhere, create a 1/1 red, green, and white "
      "sand warrior creature token. this ability triggers only once each turn.")
def _sand_scout(card, data, text, m):
    def tg(game, perm, card=None, player=None, **kw):
        if card is None or player is not perm.controller or not card.is_land():
            return
        if getattr(perm, "_scout_turn", None) == game.turn:
            return
        perm._scout_turn = game.turn
        _cards().make_token(game, perm.controller, "Sand Warrior", 1, 1, subtypes=("Sand", "Warrior"),
                            colors=("R", "G", "W"))
    _add_trig(card, "to_graveyard", tg)


@line("each player chooses a color. then exile each permanent unless it's colorless or it's only the color its "
      "controller chose.")
def _selective_obliteration(card, data, text, m):
    def eff(game, ctrl, targets=None):
        chosen = {}

        def step(pl, nxt):
            def best():
                cnt = {c: sum(1 for pm in pl.battlefield if _obj_colors(pm.card) == {c}) for c in "WUBRG"}
                return max(cnt, key=lambda c: cnt[c])
            if _human(game, pl):
                _cdb()._human_pick_color(game, pl, "Selective Obliteration: elegí un color",
                                         lambda c: (chosen.__setitem__(pl.name, c), nxt()), suggest=best())
                return
            chosen[pl.name] = best()
            nxt()

        def done():
            for pl in game.players:
                for pm in list(pl.battlefield):
                    cols = _obj_colors(pm.card)
                    if cols and cols != {chosen.get(pl.name)}:
                        game.exile_permanent(pm, "Selective Obliteration")
            game.log("Selective Obliteration: " + ", ".join(f"{k}={v}" for k, v in chosen.items()))
        _seq([p for p in game.players if not p.lost], step, done)
    card.on_cast_resolve = eff
    _set_tag(card, "wipe")


@line("whenever an elf you control dies, exile it.")
def _serpents_soul_jar(card, data, text, m):
    def died(game, perm, subject=None, player=None, **kw):
        if subject is None or player is not perm.controller or subject.is_token or not subject.has_subtype("Elf"):
            return
        real = getattr(subject.card, "_real", None) or subject.card
        own = game.owner_of(real, player)
        if _gy_exile(game, own, real):
            _ex_with(perm, real, own)
    _add_trig(card, "death", died)


@line("once during each of your turns, you may play a land from your graveyard or cast a permanent spell with mana "
      "value 3 or less from your graveyard. if you do, it gains \"when this permanent is put into a graveyard from "
      "the battlefield, exile it and you gain 2 life.\"")
def _serra_paragon(card, data, text, m):
    def gained(g, pm, **kw):
        real = getattr(pm.card, "_real", None) or pm.card
        own = g.owner_of(real, pm.controller)
        if _gy_exile(g, own, real):
            g.gain_life(pm.controller, 2)

    def mark(g, pl, cc, _pm=None):
        cc._on_enter_once = (lambda gg, apm: setattr(apm, "_gained_triggers", list(
            apm.__dict__.get("_gained_triggers") or []) + [("self_to_gy", gained, None)]))

    def grant(game, p, c, pm):
        if game.ap() is not p or getattr(pm, "_paragon_turn", None) == game.turn or not _is_perm_card(c):
            return None
        if not c.is_land() and (c.cost is None or _mv(c) > 3):
            return None

        def onp(g, pl, cc, _pm=pm):
            _pm._paragon_turn = g.turn
            mark(g, pl, cc)
        gp = {"mode": "gy_cast", "grant": True, "cost": c.cost, "after": "graveyard", "on_play": onp,
              "on_undo": lambda g, pl, cc, _pm=pm: setattr(_pm, "_paragon_turn", None)}
        if c.is_land():
            gp["land"] = True
            gp["on_play"] = lambda g, pl, cc, _pm=pm: (setattr(_pm, "_paragon_turn", g.turn), mark(g, pl, cc))
        return gp
    card.gy_cast_grant = grant


@line("when this artifact enters or is put into a graveyard from the battlefield, create a 1/1 colorless servo "
      "artifact creature token.")
def _servo_schematic(card, data, text, m):
    def servo(game, ctrl):
        _cards().make_token(game, ctrl, "Servo", 1, 1, subtypes=("Servo",), extra_types=("artifact",))
    _add_etb(card, lambda g, c, pm: servo(g, c))
    _add_trig(card, "self_to_gy", lambda g, perm, **kw: servo(g, perm.controller))


@line("at the beginning of your upkeep, each player mills three cards. you may exile a creature card from among the "
      "cards milled this way. if you do, this creature becomes a copy of that card, except it has this ability.")
def _shadow_kin(card, data, text, m):
    def up(game, perm, **kw):
        ctrl = perm.controller
        milled = []
        for pl in game.players:
            if pl.lost:
                continue
            n0 = len(pl.graveyard)
            _cards().mill(game, pl, 3)
            milled += [(c, pl) for c in pl.graveyard[n0:]]
        pool = [(c, pl) for c, pl in milled if c.is_creature() and c in pl.graveyard]

        def go(co):
            c, pl = co
            if not _gy_exile(game, pl, c) or not _alive_in(game, perm):
                return
            nc = _cdb()._b34_copy_into(game, perm, c, ctrl)
            _add_trig(nc, "upkeep", up)
            game.log(f"Shadow Kin se convierte en copia de {c.name}")
        _pick(game, ctrl, "Shadow Kin: criatura molida a exiliar y copiar (o ninguna)",
              [(f"{c.name} {c.power}/{c.toughness} · {pl.name}", (c, pl)) for c, pl in pool], go, allow_none=True,
              auto=lambda objs: max(objs, key=lambda co: _value(co[0])) if max(
                  (co[0].power or 0) for co in objs) > perm.power else None)
    _add_trig(card, "upkeep", up)


def _spoils_exile(game, perm):
    for pl in game.players:
        if pl.lost:
            continue
        for c in _exile_top(game, pl, 1):
            pl.exile.append(c)
            _ex_with(perm, c, pl)


@line("when this enchantment enters and whenever an opponent loses the game, exile the top card of each player's "
      "library.")
def _share_the_spoils_exile(card, data, text, m):
    _add_etb(card, lambda g, c, pm: _spoils_exile(g, pm))

    def lost(game, perm, loser=None, **kw):
        if loser is not None and loser in game.opponents(perm.controller):
            _spoils_exile(game, perm)
    _add_trig(card, "player_lost", lost)


@line("during each player's turn, that player may play a land or cast a spell from among cards exiled with this "
      "enchantment, and they may spend mana as though it were mana of any color to cast that spell. when they do, "
      "exile the top card of their library.")
def _share_the_spoils_play(card, data, text, m):
    def sync(game, perm):
        ap = game.ap()
        for c, o in _exiled_with(perm):
            for pl in game.players:
                if (pl is not ap or o.lost) and c in pl.exile_play:
                    pl.exile_play.remove(c)
                    o.exile.append(c)
            if c in o.exile and not ap.lost and not o.lost:
                # oráculo literal: durante SU turno, cada jugador puede jugar una tierra o lanzar un
                # hechizo de entre esas cartas (sin límite por turno; la tierra usa su jugada de
                # tierra); las de un jugador que dejó la partida se van con él
                def cond(g, p, cc, _pm=perm, _o=o):
                    return _alive_in(g, _pm) and g.ap() is p and not _o.lost

                def onp(g, p, cc, _pm=perm):
                    for x in _exile_top(g, p, 1):
                        p.exile.append(x)
                        _ex_with(_pm, x, p)
                _ep_grant(game, ap, c, owner=o, how="any_color", cond=cond, on_play=onp)
    card.sba_sync = sync


@line("{1}{g}, {t}, return ~ to its owner's hand: reveal the top four cards of your library. you may put a land card "
      "from among them onto the battlefield tapped. put the rest into your graveyard.")
def _shigeki(card, data, text, m):
    def eff(game, ctrl, perm, targets=None):
        top = _exile_top(game, ctrl, 4)
        lands = [c for c in top if c.is_land()]

        def done(pick=None):
            for c in top:
                if c is pick:
                    pm = game.move_to_battlefield(c, ctrl)
                    if pm is not None:
                        pm.tapped = True
                else:
                    c._from_lib_turn = game.turn
                    ctrl.graveyard.append(c)
                    game.emit("to_graveyard", player=ctrl, card=c)
        _pick(game, ctrl, "Shigeki: tierra al campo girada (o ninguna)", [(c.name, c) for c in lands], done,
              allow_none=True, on_none=done, auto=lambda objs: objs[0], kind="look_take")
        if not lands:
            done()
    _add_ability(card, {"cost": parse_cost("1G"), "tap": True, "extra_cost": [("bounce_self", None, 1)],
                        "label": "Volver a la mano: revelar 4, tierra al campo", "effect": eff,
                        "ai": lambda g, me, pm: len(me.library) >= 10})


@line("whenever ~ deals combat damage to a player, choose target artifact card in your graveyard. you may cast that "
      "card this turn.")
def _silas_renn(card, data, text, m):
    def cd(game, perm, **kw):
        ctrl = perm.controller
        if not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if "artifact" in c.types and not c.is_land()], key=_value, reverse=True)

        def go(c):
            c._gy_cast_turn, c._gy_cast_by = game.turn, ctrl
            game.log(f"{ctrl.name} puede lanzar {c.name} desde su cementerio este turno")
        _pick(game, ctrl, "Silas Renn: artefacto de tu cementerio que podés lanzar este turno",
              [(c.name, c) for c in pool], go)
    _add_trig(card, "combat_damage_to_player", cd)


@line("choose three target creature cards in your graveyard. return two of them at random to the battlefield and put "
      "the other on the bottom of your library.")
def _sinister_waltz(card, data, text, m):
    def eff(game, ctrl, targets=None):
        if not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if c.is_creature()], key=_value, reverse=True)
        if len(pool) < 3:
            return

        def done(sel):
            if len(sel) < 3:
                return
            sel = list(sel)
            game.rng.shuffle(sel)
            for c in sel[:2]:
                _reanimate(game, ctrl, c)
            if _gy_remove(game, ctrl, sel[2]):
                ctrl.library.insert(0, sel[2])
        _pick_cards(game, ctrl, "Sinister Waltz: tres criaturas de tu cementerio", pool, 3, done, minimum=3)
    card.on_cast_resolve = eff
    card.cast_only_if = lambda g, p: sum(1 for c in p.graveyard if c.is_creature()) >= 3


@line("landfall — whenever a land you control enters, if this card is in your graveyard and it's your turn, you may "
      "cast it from your graveyard this turn.")
def _skyclave_shade(card, data, text, m):
    def lf(game, owner, c, **kw):
        if c in owner.graveyard and game.ap() is owner:
            c._gy_cast_turn, c._gy_cast_by = game.turn, owner
    _add_gy_trig(card, "landfall", lf)


@line("when this creature dies, you may gain 1 life for each creature card in your graveyard. if you do, exile this "
      "card from your graveyard.")
def _skyfisher_spider(card, data, text, m):
    def died(game, perm, self_death=False, **kw):
        if not self_death:
            return
        ctrl = perm.controller
        real = getattr(perm.card, "_real", None) or perm.card
        own = game.owner_of(real, ctrl)
        n = sum(1 for c in ctrl.graveyard if c.is_creature())

        def go():
            game.gain_life(ctrl, n)
            _gy_exile(game, own, real)
        _may(game, ctrl, f"Skyfisher Spider: ¿ganar {n} de vida y exiliarla?", go, auto=lambda: n >= 3)
    _add_trig(card, "death", died)


@line("this creature escapes with \"whenever this creature deals combat damage to a player, you may cast an "
      "artifact, instant, or sorcery spell from among cards exiled with this creature without paying its mana "
      "cost.\"")
def _skyway_robber(card, data, text, m):
    def cd(g, perm, **kw):
        ctrl = perm.controller
        pool = [(c, o) for c, o in _exiled_with(perm) if ("artifact" in c.types or _is_IS(c)) and c in o.exile]

        def go(co):
            c, o = co
            if c in o.exile:
                o.exile.remove(c)
                _cast_free(g, ctrl, c, owner=o, on_fail=lambda: o.exile.append(c))
        _pick(g, ctrl, "Skyway Robber: lanzar gratis un artefacto/instantáneo/conjuro exiliado (o ninguno)",
              [(c.name, (c, o)) for c, o in pool], go, allow_none=True,
              auto=lambda objs: max(objs, key=lambda co: _mv(co[0])) if objs else None)

    def etb(game, ctrl, perm):
        ex = perm.card.__dict__.pop("_escape_exiled", None)
        if getattr(perm, "_escaped", False) and ex:
            for c in ex:
                _ex_with(perm, c, ctrl)
            perm._gained_triggers = list(perm.__dict__.get("_gained_triggers") or []) + [
                ("combat_damage_to_player", cd, None)]
    _add_etb(card, etb)


@line("whenever this creature attacks, if a card is exiled with it, you may cast the exiled card without paying its "
      "mana cost.")
def _smirking_spelljacker(card, data, text, m):
    def etb(game, ctrl, perm):
        objs = [o for o in game.stack if str(getattr(o, "label", "")).startswith("spell:")
                and o.controller in game.opponents(ctrl) and hasattr(getattr(o, "source", None), "types")]

        def go(o):
            if o not in game.stack:
                return
            c = o.source
            game.stack.remove(o)
            if getattr(c, "_copy_spell", False):
                return
            own = game.owner_of(c, o.controller)
            co = game.commander_owner(c)
            if co is not None:
                co.command.append(c)
                return
            own.exile.append(c)
            _ex_with(perm, c, own)
            game.log(f"Smirking Spelljacker exilia {c.name} de la pila")
        _pick(game, ctrl, "Smirking Spelljacker: hechizo rival a exiliar",
              [(f"{o.source.name} · {o.controller.name}", o) for o in objs], go,
              auto=lambda xs: max(xs, key=lambda o: _mv(o.source)))
    card.on_etb = etb

    def atk(game, perm, **kw):
        ctrl = perm.controller
        ex = _exiled_with(perm)
        if not ex:
            return
        c, o = ex[0]

        def go():
            if c in o.exile:
                o.exile.remove(c)
                _cast_free(game, ctrl, c, owner=o, on_fail=lambda: o.exile.append(c))
        _may(game, ctrl, f"Smirking Spelljacker: ¿lanzar {c.name} gratis?", go)
    _add_trig(card, "attacks", atk)


@line("as long as an opponent has eight or more cards in their graveyard, rogues you control get +1/+0.")
def _soaring_thought_thief_static(card, data, text, m):
    def sm(src, tgt):
        g = src.game
        if g is None or tgt.controller is not src.controller or not tgt.has_subtype("Rogue"):
            return (0, 0)
        return (1, 0) if any(len(o.graveyard) >= 8 for o in g.opponents(src.controller)) else (0, 0)
    prev = card.static_mod
    card.static_mod = sm if prev is None else (lambda s, t, _a=prev, _b=sm: tuple(
        x + y for x, y in zip(_a(s, t) or (0, 0), _b(s, t) or (0, 0))))


@line("whenever one or more rogues you control attack, each opponent mills two cards.")
def _soaring_thought_thief_mill(card, data, text, m):
    def ya(game, perm, **kw):
        ctrl = perm.controller
        if not any(a.controller is ctrl and a.has_subtype("Rogue") for a in (getattr(game, "_last_declared", None) or [])):
            return
        for o in game.opponents(ctrl):
            _cards().mill(game, o, 2)
    _add_trig(card, "you_attack", ya)


def _song_full(card):
    def eff(game, ctrl, targets=None):
        pool = sorted([c for c in ctrl.graveyard if _is_perm_card(c)], key=_value, reverse=True)
        if not _gy_targetable(game):
            pool = []

        def done(sel):
            tot = sum(_mv(c) for c in sel)
            r = _roll(game, ctrl, 20) + tot
            for c in sel:
                if _gy_remove(game, ctrl, c):
                    ctrl.hand.append(c)
            if r >= 15 and tot:
                game.gain_life(ctrl, tot)
            game.log(f"Song of Inspiration ({r}): {len(sel)} carta(s) a la mano")
        _pick_cards(game, ctrl, "Song of Inspiration: hasta dos cartas de permanente", pool, 2, done)
    card.on_cast_resolve = eff


@line("choose up to two target permanent cards in your graveyard. roll a d20 and add the total mana value of those "
      "cards.")
def _song_roll(card, data, text, m):
    _song_full(card)
    card.fxb_song = True


@line("15+ | return those cards to your hand. you gain life equal to their total mana value.")
def _song_high(card, data, text, m):
    _song_full(card)


@line("when this creature enters, you may cast an instant or sorcery spell with mana value less than or equal to the "
      "number of spirits you control from a graveyard without paying its mana cost. if that spell would be put into "
      "a graveyard, exile it instead.")
def _spectral_arcanist(card, data, text, m):
    def etb(game, ctrl, perm):
        n = sum(1 for pm in ctrl.battlefield if pm.has_subtype("Spirit"))
        pool = sorted([(c, pl) for pl in game.players for c in pl.graveyard if _is_IS(c) and _mv(c) <= n],
                      key=lambda x: _value(x[0]), reverse=True)

        def go(co):
            c, pl = co
            if _gy_remove(game, pl, c):
                _cast_free(game, ctrl, c, owner=pl, zone="graveyard", exile_after=True,
                           on_fail=lambda: pl.graveyard.append(c))
        _pick(game, ctrl, f"Spectral Arcanist: instantáneo/conjuro (VM ≤ {n}) a lanzar gratis (o ninguno)",
              [(f"{c.name} · {pl.name}", (c, pl)) for c, pl in pool], go, allow_none=True)
    _add_etb(card, etb)


@line("at the beginning of your end step, choose target permanent card in your graveyard. you may sacrifice a "
      "permanent that shares a card type with the chosen card. if you do, return the chosen card from your graveyard "
      "to the battlefield and it gains \"if this permanent would leave the battlefield, exile it instead of putting it "
      "anywhere else.\"")
def _spirit_sisters_call(card, data, text, m):
    def es(game, perm, **kw):
        ctrl = perm.controller
        if not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if _is_perm_card(c)], key=_value, reverse=True)

        def chosen(c):
            ts = set(c.types) & _PERM_TYPES
            sacs = [pm for pm in ctrl.battlefield if set(pm.card.types) & ts]

            def sac(pm):
                if not _alive_in(game, pm) or c not in ctrl.graveyard:
                    return
                game.to_graveyard(pm, "sacrificio (Spirit-Sister's Call)")
                np = _reanimate(game, ctrl, c)
                if np is not None:
                    np._leave_exile = True
            _pick(game, ctrl, f"Spirit-Sister's Call: sacrificá un permanente para devolver {c.name} (o ninguno)",
                  [(_cdb()._tgt_label(game, pm), pm) for pm in sacs], sac, allow_none=True,
                  auto=lambda objs: min([pm for pm in objs if _mv(pm.card) < _mv(c) or pm.is_token] or [None],
                                        key=lambda pm: (_mv(pm.card), pm.is_creature()) if pm else (99, 0)))
        _pick(game, ctrl, "Spirit-Sister's Call: carta de permanente de tu cementerio", [(x.name, x) for x in pool],
              chosen, kind="reanimate")
    _add_trig(card, "end_step", es)


@line("at the beginning of your end step, if you gained life this turn, you may cast this creature from your "
      "graveyard.")
def _sproutback_trudge(card, data, text, m):
    def gyt(game, owner, c, **kw):
        if c not in owner.graveyard or getattr(owner, "gained_turn", None) != game.turn:
            return
        cost = game.effective_cost(owner, c)
        if cost is not None and not owner.can_pay(cost):
            return

        def go():
            if _gy_remove(game, owner, c):
                _cast_free(game, owner, c, zone="graveyard", cost=c.cost, on_fail=lambda: owner.graveyard.append(c))
        _may(game, owner, f"{c.name}: ¿lanzarla desde tu cementerio?", go)
    _add_gy_trig(card, "end_step", gyt)


@line("you may cast this card from your graveyard or from exile.")
def _squee(card, data, text, m):
    if card.cost is not None:
        card.gy_play = {"mode": "gy_cast", "grant": True, "cost": card.cost, "after": "graveyard"}
    card.self_exile_cast = True


@line("reveal the player you chose: exile target creature that's attacking you if it's controlled by the chosen "
      "player. activate only once.")
def _stalking_leonin(card, data, text, m):
    def etb(game, ctrl, perm):
        opps = [o for o in game.opponents(ctrl) if not o.lost]
        _pick(game, ctrl, "Stalking Leonin: elegí en secreto un rival", [(o.name, o) for o in opps],
              lambda o: setattr(perm, "_leonin_opp", o),
              auto=lambda objs: max(objs, key=lambda o: sum(pm.power for pm in o.creatures())))
    _add_etb(card, etb)

    def att(game, perm, attacker=None, defender=None, **kw):
        ctrl = perm.controller
        if attacker is None or getattr(perm, "_leonin_used", False) or defender is not ctrl:
            return
        if _human(game, ctrl):
            return                       # el humano la activa en su ventana de "te atacan"
        if attacker.controller is not getattr(perm, "_leonin_opp", None):
            return

        def go():
            if _alive_in(game, attacker) and not getattr(perm, "_leonin_used", False):
                perm._leonin_used = True
                game.log(f"{ctrl.name} revela a {attacker.controller.name}: Stalking Leonin exilia {attacker.name}")
                game.exile_permanent(attacker, "Stalking Leonin")
        _may(game, ctrl, f"Stalking Leonin: ¿revelar al rival elegido y exiliar {attacker.name}?", go,
             auto=lambda: attacker.power >= 3 or attacker.controller.is_commander(attacker.card))
    _add_trig(card, "attacks_you", att)

    # la habilidad activada (la usa el humano: en la defensa o en la ventana de "te atacan")
    def eff(game, ctrl, perm, targets=None):
        if getattr(perm, "_leonin_used", False):
            return
        perm._leonin_used = True
        ch = getattr(perm, "_leonin_opp", None)
        game.log(f"{ctrl.name} revela al rival elegido por {perm.name}: {ch.name if ch else '—'}")
        for t in targets or ():
            if _alive_in(game, t) and t.attacking is ctrl and ch is not None and t.controller is ch:
                game.log(f"{perm.name} exilia {t.name}")
                game.exile_permanent(t, "Stalking Leonin")
    _add_ability(card, {"cost": None, "once": True, "label": "Revelar al rival elegido: exiliar a la criatura "
                        "que te ataca si es suya", "target_spec": "attacking_you", "target_count": 1,
                        "can": lambda g, pm: not getattr(pm, "_leonin_used", False)
                        and any(a.attacking is pm.controller for o in g.opponents(pm.controller)
                                for a in o.battlefield),
                        "effect": eff, "ai": lambda g, me, pm: False})


@line("when this creature enters, exile up to three target land cards from your graveyard.")
def _steward_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        if not _gy_targetable(game):
            return
        pool = [c for c in ctrl.graveyard if c.is_land()]
        pool.sort(key=lambda c: (bool(c.activated_abilities), len((c.produces(None, None) or {}) if c.produces else {})),
                  reverse=True)

        def done(sel):
            for c in sel:
                if _gy_exile(game, ctrl, c):
                    _ex_with(perm, c, ctrl)
        _pick_cards(game, ctrl, "Steward of the Harvest: hasta tres tierras de tu cementerio a exiliar", pool, 3, done)
    _add_etb(card, etb)


@line("creatures you control have all activated abilities of all land cards exiled with this creature.")
def _steward_grant(card, data, text, m):
    def sync(game, perm):
        lands = [c for c, _o in _exiled_with(perm) if c.is_land()]
        crs = [pm for pm in perm.controller.battlefield if pm.is_creature()]
        _sync_shared(game, perm, crs, lands, mana=bool(lands))
    card.sba_sync = sync


@line("at the beginning of your upkeep, exile the top card of each opponent's library. until end of turn, you may "
      "cast spells from among those exiled cards, and you may spend mana as though it were mana of any color to cast "
      "those spells.")
def _stolen_strategy(card, data, text, m):
    def up(game, perm, **kw):
        ctrl = perm.controller
        for o in game.opponents(ctrl):
            for c in _exile_top(game, o, 1):
                _ep_grant(game, ctrl, c, owner=o, how="any_color", until=game.turn, kinds=lambda x: not x.is_land())
    _add_trig(card, "upkeep", up)


@line("{r}{w}, unattach this equipment: search your library for a red or white instant card with mana value 4 or less "
      "and cast that card without paying its mana cost. then shuffle.")
def _sunforger(card, data, text, m):
    def eff(game, ctrl, perm, targets=None):
        pool = sorted([c for c in ctrl.library if "instant" in c.types and _mv(c) <= 4
                       and ({"R", "W"} & _obj_colors(c))], key=_value, reverse=True)

        def go(c):
            if c in ctrl.library:
                ctrl.library.remove(c)
                game.rng.shuffle(ctrl.library)
                _cast_free(game, ctrl, c, zone="library", on_fail=lambda: ctrl.library.append(c))
        _pick(game, ctrl, "Sunforger: instantáneo rojo o blanco (VM ≤ 4) a lanzar gratis", [(c.name, c) for c in pool],
              go, on_none=lambda: game.rng.shuffle(ctrl.library))
        if not pool:
            game.rng.shuffle(ctrl.library)

    def pay(game, perm):
        perm.enchanting = None
    _add_ability(card, {"cost": parse_cost("RW"), "label": "Desanexar: buscar y lanzar un instantáneo rojo/blanco",
                        "can": lambda g, pm: getattr(pm, "enchanting", None) is not None, "pay": pay, "effect": eff,
                        "ai": lambda g, me, pm: any("instant" in c.types and _mv(c) <= 4 and ({"R", "W"} & _obj_colors(c))
                                                    and "removal" in (c.tags or ()) for c in me.library)
                        and any(pm2.is_creature() for o in g.opponents(me) for pm2 in o.battlefield)})


@line("whenever you cast a spell with mana value 4 or greater, you may exile the top card of your library. if you do, "
      "you may play that card until you exile another card with this creature.")
def _superior_foes(card, data, text, m):
    def on_cast(game, perm, card=None, **kw):
        ctrl = perm.controller
        if card is None or _mv(card) < 4 or not ctrl.library:
            return

        def go():
            for c in _exile_top(game, ctrl, 1):
                old = getattr(perm, "_foes_last", None)
                if old is not None and old in ctrl.exile_play:
                    ctrl.exile_play.remove(old)
                    ctrl.exile.append(old)
                perm._foes_last = c
                _ex_with(perm, c, ctrl)
                _ep_grant(game, ctrl, c, cond=lambda g, p, cc, _pm=perm: getattr(_pm, "_foes_last", None) is cc)
        _may(game, ctrl, "Superior Foes of Spider-Man: ¿exiliar la carta de arriba (podés jugarla)?", go)
    _add_trig(card, "cast", on_cast)


@line("at the beginning of each end step, if a creature card left your graveyard this turn, target phoenix you "
      "control deals damage equal to its power to any target.")
def _syrix_end(card, data, text, m):
    def es(game, perm, **kw):
        ctrl = perm.controller
        if ctrl.__dict__.get("_gy_left_cr_turn") != game.turn:
            return
        phx = [pm for pm in ctrl.creatures() if pm.has_subtype("Phoenix") and game.can_target(ctrl, pm)]

        def go(ph):
            n = ph.power
            tgts = [o for o in game.opponents(ctrl) if not o.lost and not o.has_hexproof()] + \
                   [pm for o in game.opponents(ctrl) for pm in o.battlefield
                    if (pm.is_creature() or pm.is_planeswalker()) and game.can_target(ctrl, pm)]
            _pick(game, ctrl, f"Syrix: {ph.name} hace {n} de daño a",
                  [((_cdb()._tgt_label(game, t) if isinstance(t, Permanent) else t.name), t) for t in tgts],
                  lambda t: game.deal_damage(ph, t, n),
                  auto=lambda objs: min([o for o in objs if isinstance(o, Player)] or objs,
                                        key=lambda o: getattr(o, "life", 99)))
        _pick(game, ctrl, "Syrix: Fénix tuyo que hace daño", [(_cdb()._tgt_label(game, pm), pm) for pm in phx], go,
              auto=lambda objs: max(objs, key=lambda pm: pm.power))
    _add_trig(card, "each_end_step", es)


@line("whenever another phoenix you control dies, you may cast this card from your graveyard.")
def _syrix_recast(card, data, text, m):
    def gyt(game, owner, c, dying=None, **kw):
        if dying is None or dying.controller is not owner or not dying.has_subtype("Phoenix") or dying.card is c:
            return
        if c not in owner.graveyard:
            return
        cost = game.effective_cost(owner, c)
        if cost is not None and not owner.can_pay(cost):
            return

        def go():
            if _gy_remove(game, owner, c):
                _cast_free(game, owner, c, zone="graveyard", cost=c.cost, on_fail=lambda: owner.graveyard.append(c))
        _may(game, owner, f"{c.name}: ¿lanzarla desde tu cementerio?", go)
    _add_gy_trig(card, "death", gyt)


def _reproach_effect(card):
    def eff(game, ctrl, targets=None, _card=card):
        o = next((x for x in (targets or []) if isinstance(x, Player)), None)
        if o is None:
            opps = [x for x in game.opponents(ctrl) if not x.lost and not x.has_hexproof()]
            o = max(opps, key=lambda x: sum(1 for pm in x.battlefield if not pm.card.is_land()), default=None)
        if o is not None and not o.lost:
            o.__dict__["_life_lock"] = True
            for pm in ([x for x in o.battlefield if not x.card.is_land()]
                       if getattr(_card, "phases_out_nonland", False) else []):
                game.phase_out(pm)
            game.log(f"{o.name}: protección de todo y su vida no puede cambiar hasta su próximo turno; "
                     f"sus permanentes no tierra quedan fuera de fase")
        if getattr(_card, "self_exile_on_resolve", False):
            _card._exile_after_cast = True
    card.on_cast_resolve = eff
    card.target_spec = "opp_player"


@line("choose target opponent. until that player's next turn, they gain protection from everything and their life "
      "total can't change. all nonland permanents they control phase out.")
def _teferis_reproach(card, data, text, m):
    card.phases_out_nonland = True
    _reproach_effect(card)


@line("exile ~.")
def _self_exile_on_resolve(card, data, text, m):
    card.self_exile_on_resolve = True
    if card.on_cast_resolve is not None and not getattr(card.on_cast_resolve, "_fxb_selfx", False):
        orig = card.on_cast_resolve

        def eff(game, ctrl, targets=None, _o=orig, _card=card):
            _o(game, ctrl, targets)
            _card._exile_after_cast = True
        eff._fxb_selfx = True
        card.on_cast_resolve = eff


def _historic(c):
    return "artifact" in c.types or c.is_legendary() or "saga" in {s.lower() for s in c.subtypes}


@line("once during each of your turns, you may play a historic land or cast a historic permanent spell from your "
      "graveyard. if you do, it gains \"if this permanent would leave the battlefield, exile it instead of putting it "
      "anywhere else.\"")
def _eighth_doctor(card, data, text, m):
    def mark(g, pl, cc):
        cc._on_enter_once = (lambda gg, apm: setattr(apm, "_leave_exile", True))

    def grant(game, p, c, pm):
        if game.ap() is not p or getattr(pm, "_doctor_turn", None) == game.turn or not _is_perm_card(c) \
                or not _historic(c):
            return None

        def onp(g, pl, cc, _pm=pm):
            _pm._doctor_turn = g.turn
            mark(g, pl, cc)
        if c.is_land():
            return {"mode": "gy_cast", "grant": True, "land": True, "after": "graveyard", "on_play": onp}
        if c.cost is None:
            return None
        return {"mode": "gy_cast", "grant": True, "cost": c.cost, "after": "graveyard", "on_play": onp,
                "on_undo": lambda g, pl, cc, _pm=pm: setattr(_pm, "_doctor_turn", None)}
    card.gy_cast_grant = grant


@line("whenever this creature deals damage, exile it face down. it becomes foretold.")
def _foretold_soldier(card, data, text, m):
    def go(game, perm, **kw):
        if not _alive_in(game, perm) or perm.is_token:
            return
        ctrl = perm.controller
        real = getattr(perm.card, "_real", None) or perm.card
        own = game.owner_of(real, ctrl)
        game.exile_permanent(perm, "foretell")
        if real in own.exile and getattr(real, "foretell", None) is not None:
            own.exile.remove(real)
            real._play_cost = real.foretell
            real._plot_turn = game.turn          # predicha: se lanza en un turno posterior
            own.exile_play.append(real)
            game.log(f"{real.name} queda predicha (foretold)")

    def dmg(game, perm, source=None, amount=0, combat=False, **kw):
        if source is perm and amount > 0 and not combat:
            go(game, perm)
    _add_trig(card, "combat_damage_to_player", go)
    _add_trig(card, "combat_damage_creature", go)
    _add_trig(card, "__x_damage", dmg)


@line("arcane life-support — if you would lose the game, instead exile ~ and your life total becomes 1.")
def _golden_throne(card, data, text, m):
    def rep(game, p, perm):
        game.exile_permanent(perm, "The Golden Throne")
        p.__dict__["_life"] = 1
        p.poison = min(p.poison, 9)
        for k in list(p.cmdr_damage):
            p.cmdr_damage[k] = min(p.cmdr_damage[k], 20)
        game.log(f"{p.name} no pierde: exilia The Golden Throne y su vida pasa a ser 1")
    card.lose_replace = rep


@line("make them pay — whenever a nontoken artifact creature you control dies, you may exile it. if you do, choose an "
      "opponent with the most life among your opponents. that player faces a villainous choice — they lose 4 life, "
      "or you create a token that's a copy of that card.")
def _the_master_gallifrey(card, data, text, m):
    def died(game, perm, subject=None, player=None, **kw):
        ctrl = perm.controller
        if subject is None or player is not ctrl or subject.is_token or "artifact" not in subject.card.types:
            return
        real = getattr(subject.card, "_real", None) or subject.card
        own = game.owner_of(real, ctrl)
        if real not in own.graveyard:
            return

        def go():
            if not _gy_exile(game, own, real):
                return
            opps = [o for o in game.opponents(ctrl) if not o.lost]
            if not opps:
                return
            top = max(o.life for o in opps)
            cands = [o for o in opps if o.life == top]

            def vill(o):
                _pick(game, o, "The Master: elección villana", [("Perder 4 de vida", "life"),
                                                                ("El rival crea una ficha copia", "copy")],
                      lambda k: (setattr(o, "life", o.life - 4) if k == "life" else _token_copy(game, ctrl, real)),
                      auto=lambda objs: "life" if o.life > 12 and _mv(real) >= 3 else "copy", kind="villainous")
            _pick(game, ctrl, "The Master: rival con más vida", [(o.name, o) for o in cands], vill)
        _may(game, ctrl, f"The Master: ¿exiliar {real.name}?", go)
    _add_trig(card, "death", died)


@line("the \"legend rule\" doesn't apply to creature tokens you control.")
def _the_master_legend(card, data, text, m):
    card.legend_exempt = lambda pm: pm.is_token and pm.is_creature()


@line("triggered abilities you control can't cause you to sacrifice or exile creature tokens you control.")
def _the_master_tokens(card, data, text, m):
    card.protect_tokens_from_triggers = True


@line("at the beginning of your upkeep, choose an opponent at random. exile the top card of that player's library. "
      "until end of turn, you may play that card and you may spend mana as though it were mana of any color to cast "
      "it. when you cast a spell this way, its owner loses life equal to its mana value.")
def _ruinous_powers(card, data, text, m):
    def up(game, perm, **kw):
        ctrl = perm.controller
        opps = [o for o in game.opponents(ctrl) if not o.lost]
        if not opps:
            return
        o = game.rng.choice(opps)
        for c in _exile_top(game, o, 1):
            def onp(g, p, cc, _o=o):
                if not cc.is_land():
                    n = _mv(cc)
                    _o.life -= n
                    g.log(f"{_o.name} pierde {n} de vida (The Ruinous Powers)")
            _ep_grant(game, ctrl, c, owner=o, how="any_color", until=game.turn, on_play=onp)
    _add_trig(card, "upkeep", up)


@line("as long as there are fewer than eight cards in your graveyard, ~ isn't a creature.")
def _warring_triad_static(card, data, text, m):
    card.noncreature_if = lambda g, pm: len(pm.controller.graveyard) < 8


@line("{t}, mill a card: target player adds one mana of any color.")
def _warring_triad_mana(card, data, text, m):
    # tiene objetivo: NO es habilidad de maná (605.1a), usa la pila. El maná va al pool del
    # jugador objetivo (el pool flotante del motor: maná de cualquier color)
    card.produces = None                 # no es una fuente de maná del controlador
    def cost_fn(game, ctrl, perm):
        if not ctrl.library:
            return None                  # "mill a card" como coste: hace falta una carta
        return lambda: _cards().mill(game, ctrl, 1)

    def eff(game, ctrl, perm, targets=None):
        tg = [t for t in (targets or ()) if isinstance(t, Player) and not t.lost]

        def add(pl):
            game.add_mana_any(pl, 1, src=perm.name)     # elige el color quien lo agrega
            game.log(f"{perm.name}: {pl.name} agrega un maná de cualquier color")
        if tg:
            add(tg[0])
            return
        _cdb()._pick_player(game, ctrl, add, include_self=True, bot=lambda cs, _c=ctrl: _c,
                            prompt=f"{perm.name}: ¿qué jugador agrega el maná?")

    def ai_if(game, perm):
        me = perm.controller
        if not me.library:
            return False
        av = me.available_mana()
        return any(not c.is_land() and c.cost is not None
                   and (game.effective_cost(me, c) or c.cost).cmc == av + 1 for c in me.hand)
    _add_ability(card, {"cost": Cost(0, ()), "tap": True, "sacrifice_self": False, "exile_self": False,
                        "rm_counter": None, "sacrifice_other": None, "pay_life": 0, "discard": 0,
                        "extra_cost": [("fn", cost_fn, 1)],
                        "label": "Target player adds one mana of any color.", "effect": eff,
                        "target_spec": None, "target_count": 1, "is_copy_ability": False, "ai_if": ai_if})


@line("during your turn, if an opponent lost life this turn, you may play lands and cast spells from among cards "
      "exiled with this enchantment.")
def _theater_of_horrors(card, data, text, m):
    def up(game, perm, **kw):
        ctrl = perm.controller
        for c in _exile_top(game, ctrl, 1):
            ctrl.exile.append(c)
            _ex_with(perm, c, ctrl)
    trg = dict(card.triggers or {})
    trg["upkeep"] = up
    card.triggers = trg

    def sync(game, perm):
        ctrl = perm.controller
        for c, o in _exiled_with(perm):
            if c in o.exile:
                _ep_grant(game, ctrl, c, owner=o, cond=lambda g, p, cc, _pm=perm: _alive_in(g, _pm) and g.ap() is p
                          and any(getattr(x, "life_lost_turn", None) == g.turn for x in g.opponents(p)))
    card.sba_sync = sync


@line("whenever an aura or equipment you control is put into a graveyard from the battlefield, you may return that "
      "card to its owner's hand at the beginning of the next end step.")
def _tiana(card, data, text, m):
    def tg(game, perm, subject=None, player=None, **kw):
        ctrl = perm.controller
        if subject is None or player is not ctrl or subject.is_token or not (
                subject.has_subtype("Aura") or subject.has_subtype("Equipment")):
            return
        real = getattr(subject.card, "_real", None) or subject.card
        own = game.owner_of(real, ctrl)

        def back(g, _c=real, _o=own):
            if _c in _o.graveyard:
                _may(g, ctrl, f"Tiana: ¿devolver {_c.name} a la mano?",
                     lambda: (_gy_remove(g, _o, _c), _o.hand.append(_c)))
        game.delayed_end.append(back)
    _add_trig(card, "bf_to_gy", tg)


@line("consume anomaly — whenever this creature deals combat damage to a player, put target face-up card they own in "
      "exile on the bottom of their library. if you do, you gain 3 life.")
def _time_reaper(card, data, text, m):
    def cd(game, perm, defender=None, **kw):
        if not isinstance(defender, Player):
            return
        ctrl = perm.controller
        pool = [c for c in defender.exile if hasattr(c, "types")]

        def go(c):
            if c in defender.exile:
                defender.exile.remove(c)
                defender.library.insert(0, c)
                game.gain_life(ctrl, 3)
        _pick(game, ctrl, f"Time Reaper: carta exiliada de {defender.name} al fondo de su biblioteca",
              [(c.name, c) for c in pool], go, auto=lambda objs: max(objs, key=_value))
    _add_trig(card, "combat_damage_to_player", cd)


@line("you may play forests from your graveyard.")
def _titania(card, data, text, m):
    def grant(game, p, c, pm):
        if not c.is_land() or "forest" not in {s.lower() for s in c.subtypes}:
            return None
        return {"mode": "gy_cast", "grant": True, "land": True, "after": "graveyard"}
    card.gy_cast_grant = grant


@line("prismatic gallery — as long as ~ is on the battlefield, it has all activated abilities of all artifact cards "
      "in your graveyard.")
def _trazyn(card, data, text, m):
    def sync(game, perm):
        arts = [c for c in perm.controller.graveyard if "artifact" in c.types]
        _sync_shared(game, perm, [perm], arts)
    card.sba_sync = sync


@line("praesidium protectiva — when this creature is put into your graveyard from the battlefield, exile it and the "
      "top six cards of your library in a face-down pile. if you do, shuffle that pile and put it back on top of your "
      "library.")
def _triumph_saint_katherine(card, data, text, m):
    def tg(game, perm, **kw):
        ctrl = perm.controller
        real = getattr(perm.card, "_real", None) or perm.card
        own = game.owner_of(real, ctrl)
        if own is not ctrl or not _gy_remove(game, own, real):
            return
        pile = [real] + _exile_top(game, own, 6)
        game.rng.shuffle(pile)
        own.library.extend(pile)
        game.log(f"{real.name} y las seis de arriba se barajan y vuelven arriba")
    _add_trig(card, "self_to_gy", tg)


@line("when this creature dies, put each permanent card exiled with it onto the battlefield under the control of that "
      "card's owner.")
def _trove_warden(card, data, text, m):
    trg = dict(card.triggers or {})
    if trg.get("landfall") is not None:
        trg["landfall"] = _track_exiles_trig(trg["landfall"])
        card.triggers = trg
    elif "landfall" in " ".join((data.get("oracle_text") or "").lower().split()):
        def lf(game, perm, **kw):          # "Landfall — … exile target permanent card with mana value 3 or less …"
            ctrl = perm.controller
            if not _gy_targetable(game):
                return
            pool = sorted([c for c in ctrl.graveyard if _is_perm_card(c) and _mv(c) <= 3], key=_value, reverse=True)

            def go(c):
                if _gy_exile(game, ctrl, c):
                    _ex_with(perm, c, ctrl)
            _pick(game, ctrl, "Trove Warden: carta de permanente (VM ≤ 3) a exiliar", [(c.name, c) for c in pool], go,
                  kind="reanimate")
        _add_trig(card, "landfall", lf)

    def died(game, perm, self_death=False, **kw):
        if not self_death:
            return
        for c, o in _exiled_with(perm):
            if _is_perm_card(c) and _take_from_exile(game, c, o) and not o.lost:
                game.move_to_battlefield(c, o)
    _add_trig(card, "death", died)


@line("if a zombie you control would deal combat damage to a player, instead that player mills that many cards.")
def _undead_alchemist_replace(card, data, text, m):
    card.combat_dmg_mill = lambda src: src.has_subtype("Zombie")


@line("whenever a creature card is put into an opponent's graveyard from their library, exile that card and create a "
      "2/2 black zombie creature token.")
def _undead_alchemist_trig(card, data, text, m):
    def tg(game, perm, card=None, player=None, **kw):
        ctrl = perm.controller
        if card is None or player is None or player not in game.opponents(ctrl) or not card.is_creature() or \
                getattr(card, "_from_lib_turn", None) != game.turn:
            return
        _gy_exile(game, player, card)
        _cards().make_token(game, ctrl, "Zombie", 2, 2, subtypes=("Zombie",), colors=("B",))
    _add_trig(card, "to_graveyard", tg)


@line("delirium — ~ deals 6 damage instead if there are four or more card types among cards in your graveyard.")
def _unholy_heat(card, data, text, m):
    def eff(game, ctrl, targets=None):
        n = 6 if _gy_types(ctrl) >= 4 else 2
        tg = next((t for t in (targets or []) if isinstance(t, Permanent) and _alive_in(game, t)
                   and (t.is_creature() or t.is_planeswalker())), None)
        if tg is not None:
            game.deal_damage(None, tg, n)
            return
        cands = [pm for pl in game.players for pm in pl.battlefield if (pm.is_creature() or pm.is_planeswalker())
                 and game.can_target(ctrl, pm)]
        _pick(game, ctrl, f"Unholy Heat: {n} de daño", [(_cdb()._tgt_label(game, pm), pm) for pm in cands],
              lambda t: game.deal_damage(None, t, n),
              auto=lambda objs: max([pm for pm in objs if pm.controller is not ctrl] or objs,
                                    key=lambda pm: (pm.toughness - pm.damage <= n, _mv(pm.card))))
    card.on_cast_resolve = eff
    card.target_spec = card.target_spec or "opp_creature"
    _set_tag(card, "removal")


@line("when this aura is put into your graveyard from the battlefield, return it to your hand.")
def _unquenchable_fury(card, data, text, m):
    def tg(game, perm, **kw):
        real = getattr(perm.card, "_real", None) or perm.card
        own = game.owner_of(real, perm.controller)
        if own is perm.controller and _gy_remove(game, own, real):
            own.hand.append(real)
            game.log(f"{real.name} vuelve a la mano")
    _add_trig(card, "self_to_gy", tg)


@line("whenever one or more creature cards are put into your graveyard from your library, investigate.")
def _unshakable_tail_investigate(card, data, text, m):
    def tg(game, perm, card=None, player=None, **kw):
        if card is None or player is not perm.controller or not card.is_creature() or \
                getattr(card, "_from_lib_turn", None) != game.turn:
            return
        b = getattr(card, "_evt_batch", None)
        done = perm.__dict__.setdefault("_fxb_batch", set())
        if b in done:
            return
        done.add(b)
        _cards().make_resource_token(game, perm.controller, "clue")
    _add_trig(card, "to_graveyard", tg)


@line("{2}, sacrifice a clue: return this card from your graveyard to your hand.")
def _unshakable_tail_return(card, data, text, m):
    can, pay = _sac_cost_gy([lambda pm: pm.has_subtype("Clue")])

    def eff(game, ctrl, c):
        if _gy_remove(game, ctrl, c):
            ctrl.hand.append(c)
    _add_gy_ability(card, {"cost": parse_cost("2"), "label": "Sacrificar una Clue: volver a la mano", "can": can,
                           "pay": pay, "effect": eff})


@line("whenever you play a land from exile or cast a spell from exile, you gain 2 life.")
def _urianger(card, data, text, m):
    _from_exile_triggers(card, lambda g, perm, c: g.gain_life(perm.controller, 2))


@line("when ~ enters, each opponent reveals their hand. for each opponent, exile a creature card they revealed this "
      "way until ~ leaves the battlefield.")
def _valki(card, data, text, m):
    def etb(game, ctrl, perm):
        def step(o, nxt):
            game.log(f"{o.name} revela su mano: " + ", ".join(c.name for c in o.hand))
            pool = [c for c in o.hand if c.is_creature()]

            def go(c):
                if c in o.hand:
                    o.hand.remove(c)
                    o.exile.append(c)
                    _ex_with(perm, c, o)
                nxt()
            _pick(game, ctrl, f"Valki: criatura de la mano de {o.name} a exiliar", [(c.name, c) for c in pool], go,
                  on_none=nxt, auto=lambda objs: max(objs, key=_value))
        _seq([o for o in game.opponents(ctrl) if not o.lost], step)
    _add_etb(card, etb)

    def leave(game, ctrl, perm):
        for c, o in _exiled_with(perm):
            if _take_from_exile(game, c, o) and not o.lost:
                o.hand.append(c)
        perm._exiled_with = []
    _add_leave(card, leave)


@line("when this artifact enters, put target card from a graveyard on the bottom of its owner's library.")
def _vessel_of_endless_rest(card, data, text, m):
    def etb(game, ctrl, perm):
        if not _gy_targetable(game):
            return
        pool = [(c, pl) for pl in game.players for c in pl.graveyard]
        pool.sort(key=lambda x: (x[1] is not ctrl, _value(x[0])), reverse=True)

        def go(co):
            c, pl = co
            if _gy_remove(game, pl, c):
                pl.library.insert(0, c)
        _pick(game, ctrl, "Vessel of Endless Rest: carta de un cementerio al fondo de la biblioteca de su dueño",
              [(f"{c.name} · {pl.name}", (c, pl)) for c, pl in pool], go)
    _add_etb(card, etb)


@line("{1}{g}, put a card an opponent owns from exile into that player's graveyard: create a 1/1 colorless eldrazi "
      "scion creature token. it has \"sacrifice this token: add {c}.\"")
def _void_attendant(card, data, text, m):
    def pool(game, perm):
        return [(c, o) for o in game.opponents(perm.controller) for c in o.exile]

    def pay(game, perm):
        p = pool(game, perm)
        if not p:
            return
        pick = _pay_pref(game, perm, "card")
        c, o = pick if pick in p else max(p, key=lambda co: _value(co[0]))
        o.exile.remove(c)
        o.graveyard.append(c)
        game.emit("to_graveyard", player=o, card=c)

    def eff(game, ctrl, perm, targets=None):
        tok = _cards().make_token(game, ctrl, "Eldrazi Scion", 1, 1, subtypes=("Eldrazi", "Scion"))
        if tok is not None:
            tok.card.produces = lambda pm, pl: {"C": 1}
            tok.card.sac_on_mana = True
    def ask(game, perm, ans):
        if "card" in ans:
            return None
        return ("card", f"{perm.name}: elegí qué carta exiliada de un rival va al cementerio de su dueño.",
                [(f"{c.name} · {o.name}", (c, o)) for c, o in pool(game, perm)])
    _add_ability(card, {"cost": parse_cost("1G"), "label": "Carta rival del exilio al cementerio: Eldrazi Scion",
                        "can": lambda g, pm: bool(pool(g, pm)), "pay": pay, "pay_ask": ask, "effect": eff})


@line("whenever one or more phyrexians you control attack, return target artifact card from your graveyard to the "
      "battlefield if its mana value is less than or equal to their total power.")
def _vulpine_harvester(card, data, text, m):
    def ya(game, perm, **kw):
        ctrl = perm.controller
        phy = [a for a in (getattr(game, "_last_declared", None) or []) if a.controller is ctrl
               and a.has_subtype("Phyrexian")]
        if not phy or not _gy_targetable(game):
            return
        pool = sorted([c for c in ctrl.graveyard if "artifact" in c.types], key=_value, reverse=True)

        def go(c):
            if _mv(c) <= sum(max(0, a.power) for a in phy if _alive_in(game, a)):
                _reanimate(game, ctrl, c)
        tot = sum(max(0, a.power) for a in phy)
        _pick(game, ctrl, f"Vulpine Harvester: artefacto (VM ≤ {tot}) a devolver", [(c.name, c) for c in pool], go,
              auto=lambda objs: next((c for c in objs if _mv(c) <= tot), objs[0]))
    _add_trig(card, "you_attack", ya)


@line("return all artifact cards from your graveyard to the battlefield. they gain haste until end of turn.")
def _wake_the_past(card, data, text, m):
    def eff(game, ctrl, targets=None):
        for c in [c for c in ctrl.graveyard if "artifact" in c.types]:
            pm = _reanimate(game, ctrl, c)
            if pm is not None:
                pm.temp_keywords.add("haste")
    card.on_cast_resolve = eff
    _set_tag(card, "reanimate")


@line("when this creature enters, exile a card from the top of your library face down for each opponent you have.")
def _wall_of_mourning_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        n = len([o for o in game.opponents(ctrl) if not o.lost])
        for c in _exile_top(game, ctrl, n):
            ctrl.exile.append(c)
            _ex_with(perm, c, ctrl)
    _add_etb(card, etb)


@line("coven — at the beginning of your end step, if you control three or more creatures with different powers, put "
      "a card exiled with this creature into its owner's hand.")
def _wall_of_mourning_coven(card, data, text, m):
    def es(game, perm, **kw):
        ctrl = perm.controller
        if len({pm.power for pm in ctrl.creatures()}) < 3:
            return
        ex = _exiled_with(perm)
        _pick(game, ctrl, "Wall of Mourning: carta exiliada a la mano de su dueño", [(c.name, (c, o)) for c, o in ex],
              lambda co: (_take_from_exile(game, co[0], co[1]), co[1].hand.append(co[0])),
              auto=lambda objs: max(objs, key=lambda co: _value(co[0])))
    _add_trig(card, "end_step", es)


@line("the first spell you cast from exile each turn has cascade.")
def _wild_magic_sorcerer(card, data, text, m):
    def on_cast(game, perm, card=None, **kw):
        ctrl = perm.controller
        if card is None or getattr(card, "_cast_from", None) != "exile":
            return
        if not _first_of_turn(game, ctrl, card, lambda c: getattr(c, "_cast_from", None) == "exile"):
            return
        _cdb()._cascade_effect(_mv(card))(game, ctrl)
    _add_trig(card, "cast", on_cast)


@line("{2}{c}, sacrifice a land: return this card from your graveyard to your hand.")
def _world_breaker(card, data, text, m):
    can, pay = _sac_cost_gy([lambda pm: pm.card.is_land()])

    def eff(game, ctrl, c):
        if _gy_remove(game, ctrl, c):
            ctrl.hand.append(c)
    _add_gy_ability(card, {"cost": parse_cost("2C"), "label": "Sacrificar una tierra: volver a la mano", "can": can,
                           "pay": pay, "effect": eff,
                           "ai": lambda g, p, c: sum(1 for pm in p.battlefield if pm.card.is_land()) >= 8})


@line("each opponent exiles the top card of their library. you may cast spells from among those cards this turn. if "
      "you cast a spell this way, pay life equal to that spell's mana value rather than pay its mana cost.")
def _xanders_pact(card, data, text, m):
    def eff(game, ctrl, targets=None):
        for o in game.opponents(ctrl):
            for c in _exile_top(game, o, 1):
                _ep_grant(game, ctrl, c, owner=o, how="life", until=game.turn, kinds=lambda x: not x.is_land())
    card.on_cast_resolve = eff


@line("whenever a desert card is put into your graveyard from anywhere, create a 4/2 green plant warrior creature "
      "token with reach.")
def _yuma(card, data, text, m):
    def tg(game, perm, card=None, player=None, **kw):
        if card is None or player is not perm.controller or "desert" not in {s.lower() for s in card.subtypes}:
            return
        _cards().make_token(game, perm.controller, "Plant Warrior", 4, 2, kw=("reach",), subtypes=("Plant", "Warrior"),
                            colors=("G",))
    _add_trig(card, "to_graveyard", tg)


@line("creature spells you cast gain offspring {2} as you cast them.")
def _zinnia(card, data, text, m):
    card.grant_offspring = Cost(2, ())
