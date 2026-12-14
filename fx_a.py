"""Efectos por línea (grupo a: contadores y afines). Ver cardfx.py.

Cada manejador recibe (card, data, text, m) y cablea en la `Card` el efecto REAL de
la línea de oráculo. Las decisiones del jugador pasan por los helpers de elección de
cardsdb (pending_choice para el humano; el bot decide solo)."""
from __future__ import annotations

import re

import cards
import cardsdb as D
from cardfx import line, pattern  # noqa: F401
from engine import Cost, Permanent, Player, StackObject, _obj_colors, parse_cost

# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

_BAD = {"-1/-1", "stun", "poison", "rad", "doom", "bounty", "hit", "slime", "contested", "shield_off",
        "finality", "decayed", "slumber", "-0/-1"}
_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
        "eight": 8, "nine": 9, "ten": 10, "twenty": 20, "thirty": 30}


def _n(w):
    w = (w or "").strip().lower()
    return int(w) if w.isdigit() else _NUM.get(w, 0)


def _compose(a, b):
    def both(*x, **k):
        r = a(*x, **k)
        r2 = b(*x, **k)
        return r if r is not None else r2
    return both


def _trig(card, ev, fn):
    """Agrega un disparo `ev` sin pisar el que ya tuviera la carta."""
    t = dict(card.triggers or {})
    t[ev] = _compose(t[ev], fn) if ev in t else fn
    card.triggers = t


def _etb(card, fn):
    card.on_etb = _compose(card.on_etb, fn) if card.on_etb else fn


def _death(card, fn):
    card.on_death = _compose(card.on_death, fn) if card.on_death else fn


def _leave(card, fn):
    card.on_leave = _compose(card.on_leave, fn) if card.on_leave else fn


def _ab(card, **ab):
    base = {"cost": Cost(0, ()), "tap": False, "sacrifice_self": False, "exile_self": False,
            "rm_counter": None, "sacrifice_other": None, "pay_life": 0, "discard": 0, "label": "",
            "effect": None, "target_spec": None, "target_count": 1, "is_copy_ability": False}
    base.update(ab)
    card.activated_abilities = tuple(card.activated_abilities or ()) + (base,)
    return base


def _cost(txt):
    return parse_cost(D.mana_cost_to_str("".join(re.findall(r"\{[^}]+\}", txt or ""))))


def _on(pm):
    return pm is not None and hasattr(pm, "controller") and pm in pm.controller.battlefield


def _cmc(c):
    c = getattr(c, "card", c)
    return c.cost.cmc if getattr(c, "cost", None) is not None else 0


def _hu(game, pl):
    return pl is not None and pl is getattr(game, "interactive_human", None)


def _choose(game, ctrl, prompt, opts, fn, allow_none=False, on_none=None):
    """Elección entre opciones [(etiqueta, valor)]: humano por modal, bot la primera."""
    opts = list(opts)
    if not opts:
        if on_none:
            on_none()
        return
    if _hu(game, ctrl):
        D._route_choice(game, ctrl, lambda: D._human_target_choice(
            game, ctrl, "choice", prompt, opts, fn, allow_none=allow_none, on_none=on_none), lambda: None)
        return
    fn(opts[0][1])


def _may(game, ctrl, prompt, fn, auto=True):
    """'You may …': humano Sí/No; el bot acepta si `auto` (bool o callable)."""
    if _hu(game, ctrl):
        D._human_may(game, ctrl, prompt, fn)
        return
    if (auto() if callable(auto) else auto):
        fn()


def _tgt(game, ctrl, cands, prompt, fn, allow_none=False):
    D._choose_tgt(game, ctrl, [c for c in cands if not isinstance(c, Permanent) or game.can_target(ctrl, c)],
                  prompt, fn, allow_none=allow_none)


def _tgts(game, ctrl, cands, n, prompt, fn):
    D._choose_tgts(game, ctrl, [c for c in cands if not isinstance(c, Permanent) or game.can_target(ctrl, c)],
                   n, prompt, fn)


def _amount(game, ctrl, prompt, hi, fn, lo=0, bot=None):
    """Elegir un número entre lo y hi (humano: modal; bot: `bot` o hi)."""
    if hi < lo:
        return
    if _hu(game, ctrl):
        _choose(game, ctrl, prompt, [(str(k), k) for k in range(hi, lo - 1, -1)], fn)
        return
    fn(hi if bot is None else max(lo, min(hi, bot)))


def _good_creatures(ctrl, pred=None):
    out = [pm for pm in ctrl.creatures() if pred is None or pred(pm)]
    out.sort(key=lambda pm: (pm.has("flying") or pm.has("trample"), pm.power + pm.toughness), reverse=True)
    return out


def _bad_creatures(game, ctrl, pred=None):
    out = [pm for o in game.opponents(ctrl) for pm in o.creatures() if pred is None or pred(pm)]
    out.sort(key=lambda pm: (pm.power + pm.toughness, _cmc(pm)), reverse=True)
    return out


def _distribute(game, ctrl, n, cands, prompt, kind="+1/+1", bot_spread=False):
    """'Distribute N <kind> counters among any number of target …': el humano elige
    objetivo y cantidad hasta repartir todo; el bot los pone en la primera candidata
    (o uno en cada una si `bot_spread`)."""
    cands = [c for c in cands if game.can_target(ctrl, c)]
    if n <= 0 or not cands:
        return
    if not _hu(game, ctrl):
        if bot_spread:
            for i in range(n):
                game.add_counters(cands[i % len(cands)], kind, 1)
        else:
            game.add_counters(cands[0], kind, n)
        game.log(f"{ctrl.name} reparte {n} contador(es) {kind}")
        return

    def _step(left, used):
        live = [pm for pm in cands if _on(pm) and pm not in used]
        if left <= 0 or not live:
            return

        def _chose(pm):
            if left == 1 or len(live) == 1:
                game.add_counters(pm, kind, left)
                return
            _choose(game, ctrl, f"¿Cuántos contadores a {pm.name}? (quedan {left})",
                    [(str(k), k) for k in range(left, 0, -1)],
                    lambda k, _p=pm: (game.add_counters(_p, kind, k), _step(left - k, used + [_p])))
        D._human_target_choice(game, ctrl, "etb_target", f"{prompt} (quedan {left})",
                               [(D._tgt_label(game, pm), pm) for pm in live], _chose)
    D._route_choice(game, ctrl, lambda: _step(n, []), lambda: None)


def _pay_mana(game, ctrl, cost, prompt, fn, auto=True):
    """'You may pay {…}. If you do, …'."""
    if cost is None or not ctrl.can_pay(cost):
        return
    _may(game, ctrl, prompt, lambda: ctrl.pay(cost) and fn(), auto)


def _pay_energy(game, ctrl, k, prompt, fn, auto=True):
    if getattr(ctrl, "energy", 0) < k:
        return

    def _do():
        if ctrl.energy >= k:
            ctrl.energy -= k
            game.log(f"{ctrl.name} paga {k} de energía")
            fn()
    _may(game, ctrl, prompt, _do, auto)


def _counter_obj(game, obj, why=""):
    """Contrarresta un objeto de la pila: hechizo -> counter_spell; habilidad -> sale."""
    if obj is None or obj not in game.stack:
        return False
    if obj.kind == "spell":
        ok = game.counter_spell(obj)
    else:
        game.stack.remove(obj)
        ok = True
    if ok:
        game.log(f"Se contrarresta {getattr(getattr(obj, 'source', None), 'name', '?')}{why}")
    return ok


def _unless_pays(game, payer, cost=None, life=0, then=None):
    """'… unless its controller pays {N} / N life': el que paga decide (humano modal,
    bot paga si puede). Llama a then(pagó: bool)."""
    can = (cost is None or payer.can_pay(cost)) and (not life or payer.life > life)

    def _pay():
        if cost is not None:
            payer.pay(cost)
        if life:
            payer.life -= life
        game.log(f"{payer.name} paga para evitar el contrarresto")
        then(True)
    if not can:
        then(False)
        return
    if _hu(game, payer):
        D._route_choice(game, payer, lambda: D._human_target_choice(
            game, payer, "may", "¿Pagás para que no se contrarreste?", [("Pagar", True), ("No pagar", False)],
            lambda v: _pay() if v else then(False)), lambda: then(False))
        return
    _pay()


def _defending(defender):
    return defender if isinstance(defender, Player) else getattr(defender, "controller", None)


def _ctr_total(pm):
    return sum(v for v in pm.counters.values() if v > 0)


def _kinds(pm):
    return [k for k, v in pm.counters.items() if v > 0]


def _reanimate(game, ctrl, owner, c, extra=None, tapped=False):
    """Del cementerio de `owner` al campo bajo `ctrl` (con contadores extra al entrar)."""
    if c not in owner.graveyard:
        return None
    owner.graveyard.remove(c)
    game.emit("leaves_graveyard", player=owner, card=c)
    if extra:
        c._enter_extra = dict(extra)
    pm = game.move_to_battlefield(c, ctrl)
    if pm is not None and tapped:
        pm.tapped = True
    return pm


def _pick_cards(game, ctrl, items, n, prompt, done, min_n=0, label=None):
    """Elegir hasta `n` elementos de `items`. Humano: de a uno (puede cortar tras
    `min_n`); bot: los primeros `n`. Llama a done(lista)."""
    items = list(items)
    if not items:
        done([])
        return
    label = label or (lambda x: getattr(x, "name", str(x)))
    if not _hu(game, ctrl):
        done(items[:n])
        return
    chosen = []

    def _step():
        left = [x for x in items if x not in chosen]
        if len(chosen) >= n or not left:
            done(chosen)
            return
        D._human_target_choice(game, ctrl, "choice", f"{prompt} ({len(chosen)}/{n})",
                               [(label(x), x) for x in left], lambda x: (chosen.append(x), _step()),
                               allow_none=len(chosen) >= min_n, on_none=lambda: done(chosen))
    D._route_choice(game, ctrl, _step, lambda: done(items[:n]))


def _exile_until_nonland(game, p):
    """Exilia de arriba de la biblioteca hasta exiliar una no-tierra; la devuelve."""
    while p.library:
        c = p.library.pop()
        p.exile.append(c)
        game.emit("cards_exiled", player=p, count=1) if game.listens("cards_exiled") else None
        if not c.is_land():
            game.log(f"{p.name} exilia {c.name} de arriba de su biblioteca")
            return c
    return None


def _put_kw_choice(game, ctrl, pm, kinds, prompt):
    """'put your choice of a +1/+1, first strike, or … counter on X'."""
    if not _on(pm):
        return
    lbl = {"+1/+1": "+1/+1", "first_strike": "dañar primero", "trample": "arrollar", "vigilance": "vigilancia",
           "menace": "amenaza", "flying": "volar", "deathtouch": "toque mortal", "lifelink": "vínculo vital",
           "reach": "alcance", "hexproof": "antimaleficio", "indestructible": "indestructible"}
    if _hu(game, ctrl):
        _choose(game, ctrl, prompt, [(lbl.get(k, k), k) for k in kinds],
                lambda k: game.add_counters(pm, k, 1) if _on(pm) else None)
        return
    pick = next((k for k in kinds if k != "+1/+1" and not pm.has(k)), "+1/+1")
    game.add_counters(pm, pick, 1)


# --------------------------------------------------------------------------- #
# A — Aberrant Return … Bess
# --------------------------------------------------------------------------- #

@line("put one, two, or three target creature cards from graveyards onto the battlefield under your control. "
      "each of them enters with an additional -1/-1 counter on it.")
def _aberrant_return(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        pairs = [(o, c) for o in game.players for c in o.graveyard if c.is_creature()]
        pairs.sort(key=lambda oc: (oc[1].toughness <= 1, -_cmc(oc[1]), -oc[1].power))

        def done(ch):
            for o, c in ch:
                _reanimate(game, ctrl, o, c, extra={"-1/-1": 1})
            game.sba()
        _pick_cards(game, ctrl, pairs, 3, "Elegí criaturas de los cementerios", done, min_n=1,
                    label=lambda oc: f"{oc[1].name} · cementerio de {oc[0].name}")
    card.on_cast_resolve = eff
    card.tags = set(card.tags) | {"engine"}


@line("whenever enchanted creature attacks, defending player gets two rad counters.")
def _ench_attacks_rad(card, data, text, m):
    def tr(game, src, defender=None, **kw):
        dp = _defending(defender)
        if dp is not None:
            dp.rad += 2
            game.log(f"{dp.name} recibe 2 contadores rad ({src.name})")
    _trig(card, "attacks", tr)


@pattern(r"(?:[^—]+ — )?((?:\{[^}]+\})+), sacrifice (?:~|this creature): counter target activated or triggered ability\.")
def _sac_counter_ability(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        obj = (list(targets or []) or [None])[0]
        if obj is None or obj not in game.stack:
            cands = [o for o in reversed(game.stack) if o.kind != "spell" and o.controller is not ctrl]
            obj = cands[0] if cands else None
        _counter_obj(game, obj)
    _ab(card, cost=_cost(m.group(1)), sacrifice_self=True, label="Counter target activated or triggered ability.",
        effect=eff, target_spec="stack_ability")
    card.tags = set(card.tags) | {"counter"}


@line("when this creature enters, move any number of +1/+1 counters from other permanents you control onto this creature.")
def _aetherborn_marauder(card, data, text, m):
    def etb(game, ctrl, perm):
        srcs = [pm for pm in ctrl.battlefield if pm is not perm and pm.counters.get("+1/+1", 0) > 0]
        if not _hu(game, ctrl):
            # bot: junta en la voladora con vínculo vital los contadores de lo que no evade
            for pm in srcs:
                if pm.is_creature() and (pm.has("flying") or pm.has("trample")):
                    continue
                k = pm.counters["+1/+1"]
                pm.counters["+1/+1"] -= k
                game.add_counters(perm, "+1/+1", k)
            game.sba()
            return

        def _step(rest):
            if not rest or not _on(perm):
                game.sba()
                return
            pm = rest[0]

            def _mv(k, _pm=pm):
                if k:
                    _pm.counters["+1/+1"] = _pm.counters.get("+1/+1", 0) - k
                    game.add_counters(perm, "+1/+1", k)
                _step(rest[1:])
            _amount(game, ctrl, f"¿Cuántos contadores +1/+1 mover de {pm.name}?", pm.counters.get("+1/+1", 0), _mv)
        _step(srcs)
    _etb(card, etb)


@line("whenever this creature attacks, you may pay {e}{e}. if you do, put a +1/+1 counter on it and tap up to one "
      "target creature defending player controls.")
def _aetherstorm_roc(card, data, text, m):
    def tr(game, perm, defender=None, **kw):
        ctrl = perm.controller
        dp = _defending(defender)

        def go():
            if _on(perm):
                game.add_counters(perm, "+1/+1", 1)
            cands = [pm for pm in (dp.creatures() if dp else []) if not pm.tapped]
            cands.sort(key=lambda pm: -(pm.power + pm.toughness))
            _tgt(game, ctrl, cands, "Girá hasta una criatura del defensor", lambda pm: setattr(pm, "tapped", True),
                 allow_none=True)
        _pay_energy(game, ctrl, 2, f"{perm.name}: ¿pagar {{E}}{{E}}?", go)
    _trig(card, "attacks", tr)


@line("whenever ~ deals combat damage to a player, choose a suspended card you own and remove that many time counters "
      "from it.")
def _amy_pond(card, data, text, m):
    def tr(game, perm, amount=0, **kw):
        ctrl = perm.controller
        mine = sorted([e for e in game.suspended if e["player"] is ctrl], key=lambda e: e["n"])
        _choose(game, ctrl, "Elegí una carta suspendida", [(f"{e['card'].name} ({e['n']} contadores)", e)
                                                          for e in mine],
                lambda e: game.remove_time_counters(e, amount, by=ctrl))
    _trig(card, "combat_damage_to_player", tr)


@line("whenever another permanent you control leaves the battlefield, if it had counters on it, investigate.")
def _angelic_sleuth(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject is perm or subject.controller is not perm.controller or not _ctr_total(subject):
            return
        cards.make_resource_token(game, perm.controller, "Clue")
        game.log(f"{perm.controller.name} investiga ({perm.name})")
    _trig(card, "perm_leaves", tr)


@line("for auld lang syne — once during each of your turns, you may cast an artifact or human spell from your graveyard "
      "with mana value less than or equal to the number of quest counters on ~.")
def _arcade_gannon(card, data, text, m):
    def grant(game, p, pm, c):
        if game.ap() is not p or getattr(pm, "_gy_grant_turn", None) == game.turn or c.cost is None or c.is_land():
            return None
        if not ("artifact" in c.types or "human" in {x.lower() for x in c.subtypes}):
            return None
        if _cmc(c) > pm.counters.get("quest", 0):
            return None
        return {"mode": "gy_cast", "cost": c.cost, "after": "graveyard", "cast": True,
                "on_cast": lambda g, _p, _c, _pm=pm: setattr(_pm, "_gy_grant_turn", g.turn)}
    card.gy_cast_grant = grant


@line("~ enters tapped with five slumber counters on it.")
def _arixmethes_enter(card, data, text, m):
    card.enters_tapped = True
    card.etb_counters = dict(card.etb_counters or {}, slumber=5)


@line("as long as ~ has a slumber counter on it, it's a land.")
def _arixmethes_land(card, data, text, m):
    card.not_creature_if = lambda pm: pm.counters.get("slumber", 0) > 0

    def etb(game, ctrl, perm):
        perm.card.land_if = (lambda _p=perm: _p.game is not None and _p in _p.controller.battlefield
                             and _p.counters.get("slumber", 0) > 0)
    _etb(card, etb)


@line("each other creature you control enters with a number of additional +1/+1 counters on it equal to ~'s toughness.")
def _arwen(card, data, text, m):
    card.enter_counters_other = (lambda game, src, pm, tok: {"+1/+1": max(0, src.toughness)}
                                 if pm.is_creature() else None)


@line("whenever an artifact creature you control attacks, you may pay {e}. if you do, put your choice of a +1/+1, first "
      "strike, or trample counter on that creature.")
def _assaultron(card, data, text, m):
    def tr(game, perm, attacker=None, **kw):
        if attacker is None or "artifact" not in attacker.card.types:
            return
        ctrl = perm.controller
        _pay_energy(game, ctrl, 1, f"{perm.name}: ¿pagar {{E}} por {attacker.name}?",
                    lambda: _put_kw_choice(game, ctrl, attacker, ["+1/+1", "first_strike", "trample"],
                                           f"Contador para {attacker.name}"))
    _trig(card, "creature_attacks", tr)


@line("whenever ~ attacks, each player exiles a card from their graveyard. when one or more nonland cards are exiled "
      "this way, put that many +1/+1 counters on target attacking creature.")
def _augusta(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        pls = [p for p in game.players if not p.lost]
        cnt = [0]

        def finish():
            if cnt[0] <= 0:
                return
            atk = [pm for pm in ctrl.creatures() if pm.attacking is not None]
            atk.sort(key=lambda pm: (pm.has("flying") or pm.has("trample"), pm.power), reverse=True)
            _tgt(game, ctrl, atk, f"{cnt[0]} contadores +1/+1 en una criatura atacante",
                 lambda pm: game.add_counters(pm, "+1/+1", cnt[0]))

        def step(i):
            if i >= len(pls):
                finish()
                return
            pl = pls[i]
            gy = list(pl.graveyard)
            if not gy:
                step(i + 1)
                return
            gy.sort(key=lambda c: (c.is_land() == (pl is ctrl), _cmc(c)))

            def _ex(c, _pl=pl):
                if c in _pl.graveyard:
                    game.leave_graveyard(_pl, c, "exile")
                    if not c.is_land():
                        cnt[0] += 1
                step(i + 1)
            _choose(game, pl, "Exiliá una carta de tu cementerio", [(c.name, c) for c in gy], _ex)
        step(0)
    _trig(card, "attacks", tr)


@line("whenever this creature attacks, choose a counter on a permanent you control. put a counter of that kind on target "
      "permanent you control if it doesn't have a counter of that kind on it.")
def _aven_courier(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        kinds = []
        for pm in ctrl.battlefield:
            for k in _kinds(pm):
                if k not in kinds:
                    kinds.append(k)
        kinds.sort(key=lambda k: (k in _BAD, k != "+1/+1"))
        if not _hu(game, ctrl):
            kinds = [k for k in kinds if k not in _BAD]

        def with_kind(k):
            cands = [pm for pm in ctrl.battlefield if pm.counters.get(k, 0) <= 0]
            cands.sort(key=lambda pm: (pm.is_creature(), pm.attacking is not None,
                                       pm.power if pm.is_creature() else 0), reverse=True)
            _tgt(game, ctrl, cands, f"Contador {k} en un permanente tuyo",
                 lambda pm: game.add_counters(pm, k, 1) if pm.counters.get(k, 0) <= 0 else None)
        _choose(game, ctrl, "Elegí un tipo de contador", [(k, k) for k in kinds], with_kind)
    _trig(card, "attacks", tr)


@line("whenever ~ or another colorless creature you control dies, you get an experience counter.")
def _azlask(card, data, text, m):
    def tr(game, perm, subject=None, self_death=False, **kw):
        dead = perm if self_death else subject
        if dead is None or dead.controller is not perm.controller:
            return
        if not self_death and _obj_colors(dead.card):
            return
        perm.controller.experience += 1
        game.log(f"{perm.controller.name} obtiene un contador de experiencia")
    _trig(card, "death", tr)


@pattern(r"(?:this creature|~) enters with twice x \+1/\+1 counters on it\.")
def _twice_x(card, data, text, m):
    card.etb_counters = dict(card.etb_counters or {})
    card.etb_counters["+1/+1"] = lambda game, pm: 2 * max(0, getattr(game, "spell_x", 0) or 0)


@line("whenever one or more other creatures you control with base power and toughness 1/1 enter, put a +1/+1 counter on ~.")
def _bess_grow(card, data, text, m):
    def tr(game, perm, entered=None, **kw):
        if entered is None or entered is perm or entered.controller is not perm.controller or not _on(perm):
            return
        if tuple(entered._base_pt()) != (1, 1):
            return
        b = getattr(entered, "_entry_batch", None)
        if b is not None and getattr(perm, "_bess_batch", None) == b:
            return                       # "one or more": un disparo por evento
        perm._bess_batch = b
        game.add_counters(perm, "+1/+1", 1)
    _trig(card, "creature_enters", tr)


@line("whenever ~ attacks, each other creature you control with base power and toughness 1/1 gets +x/+x until end of "
      "turn, where x is the number of +1/+1 counters on ~.")
def _bess_attack(card, data, text, m):
    def tr(game, perm, **kw):
        x = perm.counters.get("+1/+1", 0)
        if x <= 0:
            return
        for pm in perm.controller.creatures():
            if pm is not perm and tuple(pm._base_pt()) == (1, 1):
                pm.temp_pt[0] += x
                pm.temp_pt[1] += x
        game.log(f"{perm.name}: las 1/1 base reciben +{x}/+{x}")
    _trig(card, "attacks", tr)


# --------------------------------------------------------------------------- #
# B — Betor … Experimental Lab
# --------------------------------------------------------------------------- #

def _gained(game, p):
    ga = getattr(p, "gained_amt", None)
    return ga[1] if ga and ga[0] == game.turn else 0


def _lost_life(game, p):
    return getattr(p, "life_lost_amt", 0) if getattr(p, "life_lost_turn", None) == game.turn else 0


@line("at the beginning of your end step, put a number of +1/+1 counters on up to one other target creature you control "
      "equal to the amount of life you gained this turn. return up to one target creature card with mana value less than "
      "or equal to the amount of life you lost this turn from your graveyard to the battlefield.")
def _betor(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        g_n, l_n = _gained(game, ctrl), _lost_life(game, ctrl)
        if g_n > 0:
            _tgt(game, ctrl, _good_creatures(ctrl, lambda pm: pm is not perm),
                 f"{g_n} contadores +1/+1 en otra criatura tuya", lambda pm: game.add_counters(pm, "+1/+1", g_n),
                 allow_none=True)
        pool = sorted([c for c in ctrl.graveyard if c.is_creature() and _cmc(c) <= l_n], key=lambda c: -_cmc(c))
        if pool:
            D._choose_gy_card(game, ctrl, [(ctrl, c) for c in pool], "Devolvé hasta una criatura al campo",
                              lambda oc: _reanimate(game, ctrl, oc[0], oc[1]), allow_none=True)
    _trig(card, "end_step", tr)


@line("at the beginning of your upkeep, each player loses 1 life. put a +1/+1 counter on this creature for each 1 life "
      "lost this way.")
def _blood_tyrant_upkeep(card, data, text, m):
    def tr(game, perm, **kw):
        lost = 0
        for pl in [p for p in game.players if not p.lost]:
            before = pl.life
            pl.life -= 1
            lost += max(0, before - pl.life)
        if lost and _on(perm):
            game.add_counters(perm, "+1/+1", lost)
        game.log(f"{perm.name}: cada jugador pierde 1 vida ({lost} en total)")
    _trig(card, "upkeep", tr)


@line("whenever a player loses the game, put five +1/+1 counters on this creature.")
def _blood_tyrant_lose(card, data, text, m):
    def tr(game, perm, **kw):
        if _on(perm):
            game.add_counters(perm, "+1/+1", 5)
    _trig(card, "player_loses", tr)


@line("whenever an opponent sacrifices a noncreature token, that player gets two poison counters.")
def _bloodroot(card, data, text, m):
    def tr(game, perm, player=None, subject=None, **kw):
        if player is None or player is perm.controller or subject is None:
            return
        if not subject.is_token or subject.is_creature() or player not in game.opponents(perm.controller):
            return
        player.poison += 2
        game.log(f"{player.name} recibe 2 contadores de veneno ({perm.name})")
    _trig(card, "sacrificed", tr)


@line("whenever a creature dies, if it had a -1/-1 counter on it, put a -1/-1 counter on target creature.")
def _blowfly(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.counters.get("-1/-1", 0) <= 0:
            return
        ctrl = perm.controller
        opp = sorted(_bad_creatures(game, ctrl), key=lambda pm: (pm.toughness - pm.damage > 1, -pm.power))
        mine = sorted(ctrl.creatures(), key=lambda pm: (pm.power + pm.toughness))
        _tgt(game, ctrl, opp + mine, "Contador -1/-1 en una criatura", lambda pm: game.add_counters(pm, "-1/-1", 1))
    _trig(card, "death", tr)


@line("whenever an opponent puts one or more counters on a creature they control, they put the same number and kind of "
      "counters on this creature.")
def _bold_plagiarist(card, data, text, m):
    def tr(game, perm, subject=None, kind=None, n=0, by=None, **kw):
        if subject is None or by is None or subject is perm or by is perm.controller or n <= 0:
            return
        if subject.controller is not by or not subject.is_creature() or by not in game.opponents(perm.controller):
            return
        if _on(perm):
            game.add_counters(perm, kind, n, by=by)
    _trig(card, "counters_put", tr)


@line("this creature enters with a number of +1/+1 counters on it equal to the number of creatures that died this turn.")
def _bone_devourer(card, data, text, m):
    card.etb_counters = dict(card.etb_counters or {})
    card.etb_counters["+1/+1"] = lambda game, pm: (getattr(game, "deaths_count", 0)
                                                   if getattr(game, "_deaths_turn", None) == game.turn else 0)


@line("constellation — whenever this enchantment or another enchantment you control enters, put a blessing counter on "
      "this enchantment.")
def _boon_spirit_realm(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.controller is not perm.controller or "enchantment" not in subject.card.types:
            return
        if _on(perm):
            game.add_counters(perm, "blessing", 1)
    _trig(card, "etb", tr)


@line("whenever a creature with a bounty counter on it dies, each of its controller's opponents draws a card and gains 2 life.")
def _bounty_board(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.counters.get("bounty", 0) <= 0:
            return
        for o in game.opponents(subject.controller):
            o.draw(1, game)
            game.gain_life(o, 2)
    _trig(card, "death", tr)


@line("when this creature enters, for each kind of counter on permanents you control, you may put your choice of a +1/+1 "
      "counter or a counter of that kind on this creature.")
def _bribe_taker(card, data, text, m):
    def etb(game, ctrl, perm):
        kinds = []
        for pm in ctrl.battlefield:
            for k in _kinds(pm):
                if k not in kinds:
                    kinds.append(k)

        def step(rest):
            if not rest or not _on(perm):
                return
            k = rest[0]
            if _hu(game, ctrl):
                opts = [("+1/+1", "+1/+1")] + ([(k, k)] if k != "+1/+1" else [])
                _choose(game, ctrl, f"Por los contadores «{k}»: ¿cuál ponés en {perm.name}?", opts,
                        lambda kk: (game.add_counters(perm, kk, 1), step(rest[1:])), allow_none=True,
                        on_none=lambda: step(rest[1:]))
                return
            game.add_counters(perm, "+1/+1" if k in _BAD or k in ("loyalty", "charge", "time") else k, 1)
            step(rest[1:])
        step(kinds)
    _etb(card, etb)


@line("brood telepathy — when this creature enters, distribute x +1/+1 counters among any number of other target "
      "creatures you control.")
def _broodlord(card, data, text, m):
    def etb(game, ctrl, perm):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        _distribute(game, ctrl, x, _good_creatures(ctrl, lambda pm: pm is not perm),
                    "Repartí contadores +1/+1 entre otras criaturas tuyas", bot_spread=True)
    _etb(card, etb)


@line("at the beginning of your upkeep, put a number of +1/+1 counters on each other creature you control equal to that "
      "creature's toughness.")
def _canopy_gargantuan(card, data, text, m):
    def tr(game, perm, **kw):
        for pm in [x for x in perm.controller.creatures() if x is not perm]:
            if pm.toughness > 0:
                game.add_counters(pm, "+1/+1", pm.toughness)
    _trig(card, "upkeep", tr)


@line("whenever another hero you control enters, it gains vigilance and haste until end of turn. put a +1/+1 counter on "
      "that hero and a +1/+1 counter on ~.")
def _captain_america(card, data, text, m):
    def tr(game, perm, entered=None, **kw):
        if entered is None or entered is perm or entered.controller is not perm.controller \
                or not entered.has_subtype("hero"):
            return
        if _on(entered):
            entered.temp_keywords |= {"vigilance", "haste"}
            game.add_counters(entered, "+1/+1", 1)
        if _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "creature_enters", tr)


@line("whenever you put one or more counters on another creature, if it's not a kree, you may put the same number and kind "
      "of counters on ~.")
def _captain_marvel(card, data, text, m):
    def tr(game, perm, subject=None, kind=None, n=0, by=None, **kw):
        ctrl = perm.controller
        if subject is None or subject is perm or by is not ctrl or n <= 0 or not subject.is_creature() \
                or subject.has_subtype("kree"):
            return
        _may(game, ctrl, f"{perm.name}: ¿poner {n} contador(es) {kind} también en ella?",
             lambda: game.add_counters(perm, kind, n) if _on(perm) else None, auto=kind not in _BAD)
    _trig(card, "counters_put", tr)


@line("whenever you put one or more +1/+1 counters on a creature you control, ~ deals that much damage to target opponent.")
def _casey_jones(card, data, text, m):
    def tr(game, perm, subject=None, kind=None, n=0, by=None, **kw):
        ctrl = perm.controller
        if kind != "+1/+1" or by is not ctrl or subject is None or subject.controller is not ctrl \
                or not subject.is_creature() or n <= 0:
            return
        D._pick_opponent(game, ctrl, lambda o: game.deal_damage(perm, o, n))
    _trig(card, "counters_put", tr)


@line("{t}, remove a -1/-1 counter from this creature: add one mana of any color.")
def _channeler_initiate(card, data, text, m):
    card.produces = lambda perm, pl: ({c: 1 for c in "WUBRG"} if perm is None or perm.counters.get("-1/-1", 0) > 0
                                      else {})
    card._cond_mana = True

    def fx(game, perm, color, amt):
        if perm.counters.get("-1/-1", 0) > 0:
            perm.counters["-1/-1"] -= 1
    card.mana_tap_fx = fx


@line("at the beginning of each player's end step, if no creatures attacked this turn, put a fury counter on this "
      "creature. then this creature deals damage equal to the number of fury counters on it to that player.")
def _charging_cinderhorn(card, data, text, m):
    def tr(game, perm, active=None, **kw):
        if active is None or any(getattr(p, "attacked_turn", None) == game.turn for p in game.players):
            return
        if not _on(perm):
            return
        game.add_counters(perm, "fury", 1)
        game.deal_damage(perm, active, perm.counters.get("fury", 0))
    _trig(card, "each_end_step", tr)


@line("choose a counter on target permanent or suspended card. remove that counter from that permanent or card or put "
      "another of those counters on it.")
def _clockspinning(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        opts = []          # (puntaje bot, etiqueta, acción)
        for pl in game.players:
            for pm in pl.battlefield:
                for k in _kinds(pm):
                    mine = pm.controller is ctrl
                    good = k not in _BAD and k != "time"
                    sc_add = (2 if good else -2) * (1 if mine else -1)
                    opts.append((sc_add, f"{pm.name}: +1 contador {k}",
                                 lambda _p=pm, _k=k: game.add_counters(_p, _k, 1)))
                    opts.append((-sc_add + (1 if k == "time" and mine else 0), f"{pm.name}: -1 contador {k}",
                                 lambda _p=pm, _k=k: _p.counters.__setitem__(_k, max(0, _p.counters.get(_k, 0) - 1))))
        for e in game.suspended:
            mine = e["player"] is ctrl
            opts.append((3 if mine else -1, f"{e['card'].name} (suspendida): -1 tiempo",
                         lambda _e=e: game.remove_time_counters(_e, 1, by=ctrl)))
            opts.append((-1 if mine else 2, f"{e['card'].name} (suspendida): +1 tiempo",
                         lambda _e=e: _e.__setitem__("n", _e["n"] + 1)))
        opts.sort(key=lambda o: -o[0])
        if not opts or (not _hu(game, ctrl) and opts[0][0] <= 0):
            return
        _choose(game, ctrl, "Elegí un contador y qué hacer con él", [(lbl, fn) for _s, lbl, fn in opts],
                lambda fn: (fn(), game.sba()))
    card.on_cast_resolve = eff


@line("each creature you control enters with an additional +1/+1 counter on it for each mana from an artifact source "
      "spent to cast it.")
def _coin_of_mastery(card, data, text, m):
    card.enter_counters_other = (lambda game, src, pm, tok: {"+1/+1": getattr(pm.card, "_art_mana_spent", 0) or 0}
                                 if pm.is_creature() and getattr(pm.card, "_resolving_cast", False) else None)


@line("at the beginning of your end step, put a loyalty counter on another target planeswalker you control.")
def _guff_end(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        pws = sorted([pm for pm in ctrl.battlefield if pm is not perm and pm.is_planeswalker()],
                     key=lambda pm: pm.counters.get("loyalty", 0))
        _tgt(game, ctrl, pws, "Contador de lealtad en otro planeswalker", lambda pm: game.add_counters(pm, "loyalty", 1))
    _trig(card, "end_step", tr)


@line("whenever you cast a creature spell, that creature enters with x additional +1/+1 counters on it, where x is the "
      "number of ingredient counters on this enchantment.")
def _communal_brewing(card, data, text, m):
    def tr(game, perm, card=None, **kw):
        if card is None or not card.is_creature():
            return
        x = perm.counters.get("ingredient", 0)
        if x > 0:
            ex = dict(getattr(card, "_enter_extra", None) or {})
            ex["+1/+1"] = ex.get("+1/+1", 0) + x
            card._enter_extra = ex
    _trig(card, "cast", tr)


def _exile_until_leaves(game, holder, target):
    """'exile <target> until <holder> leaves the battlefield'."""
    if not _on(target):
        return
    real = getattr(target.card, "_real", None) or target.card
    ctrl = target.controller
    tok = target.is_token
    if not game.exile_permanent(target, f"exiliada por {holder.name}"):
        return
    if not tok and real in ctrl.exile:
        lst = holder.__dict__.setdefault("_held_until_leave", [])
        lst.append((real, ctrl))
    if not _on(holder):
        _return_held(game, holder)


def _return_held(game, holder):
    for c, owner in list(holder.__dict__.pop("_held_until_leave", None) or []):
        if c in owner.exile:
            owner.exile.remove(c)
            game.move_to_battlefield(c, owner)
            game.log(f"{c.name} vuelve al campo ({holder.name} dejó el campo)")


def _wire_hold_return(card):
    if getattr(card, "_hold_wired", False):
        return
    card._hold_wired = True
    _leave(card, lambda game, ctrl, perm: _return_held(game, perm))


@line("whenever one or more +1/+1 counters are put on this creature, exile up to one other target nonland permanent "
      "until this creature leaves the battlefield.")
def _constable(card, data, text, m):
    def tr(game, perm, subject=None, kind=None, n=0, **kw):
        if subject is not perm or kind != "+1/+1" or n <= 0 or not _on(perm):
            return
        ctrl = perm.controller
        cands = [pm for o in game.opponents(ctrl) for pm in o.battlefield if not pm.card.is_land()]
        cands.sort(key=lambda pm: (-_cmc(pm), pm.is_token))
        _tgt(game, ctrl, cands, "Exiliá hasta un permanente no tierra", lambda pm: _exile_until_leaves(game, perm, pm),
             allow_none=True)
    _trig(card, "counters_put", tr)
    _wire_hold_return(card)


_MAIN_PHASE = D._cond_gc("you cast this spell during your main phase")


def _cast_in_main(game, ctrl):
    try:
        return bool(_MAIN_PHASE(game, ctrl)) if _MAIN_PHASE is not None else game.ap() is ctrl
    except Exception:  # noqa: BLE001
        return False


@line("addendum — if you cast this spell during your main phase, put a shield counter on a creature you control.")
def _contractual_addendum(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        if not _cast_in_main(game, ctrl):
            return
        _choose(game, ctrl, "Contador escudo en una criatura tuya", [(D._tgt_label(game, pm), pm)
                                                                    for pm in _good_creatures(ctrl)],
                lambda pm: game.add_counters(pm, "shield", 1))
    card.on_cast_resolve = _compose(card.on_cast_resolve, eff) if card.on_cast_resolve else eff


@line("choose a kind of counter on a creature you control. put a counter of that kind on each other creature you control.")
def _contractual_main(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        opts = []
        for pm in ctrl.creatures():
            for k in _kinds(pm):
                if (k, pm) not in [(o[0], o[1]) for o in opts]:
                    opts.append((k, pm))
        opts.sort(key=lambda kp: (kp[0] in _BAD, kp[0] not in ("shield", "indestructible", "flying", "+1/+1"),
                                  -len(ctrl.creatures())))
        if not _hu(game, ctrl):
            opts = [o for o in opts if o[0] not in _BAD]

        def go(kp):
            k, src = kp
            for pm in ctrl.creatures():
                if pm is not src:
                    game.add_counters(pm, k, 1)
        _choose(game, ctrl, "Elegí un tipo de contador (y la criatura que lo tiene)",
                [(f"{k} (de {pm.name})", (k, pm)) for k, pm in opts], go)
    card.on_cast_resolve = _compose(card.on_cast_resolve, eff) if card.on_cast_resolve else eff


_CRYSTAL = ["flying", "first_strike", "deathtouch", "hexproof", "lifelink", "menace", "reach", "trample", "vigilance",
            "+1/+1"]


@line("at the beginning of combat on your turn, choose a kind of counter at random that this creature doesn't have on it "
      "from among flying, first strike, deathtouch, hexproof, lifelink, menace, reach, trample, vigilance, and +1/+1. put "
      "a counter of that kind on this creature.")
def _crystalline_giant(card, data, text, m):
    def tr(game, perm, **kw):
        if not _on(perm):
            return
        pool = [k for k in _CRYSTAL if perm.counters.get(k, 0) <= 0]
        if pool:
            game.add_counters(perm, game.rng.choice(pool), 1)
    _trig(card, "begin_combat", tr)


@line("colorless creatures you control enter with two additional +1/+1 counters on them.")
def _curator_beastie(card, data, text, m):
    card.enter_counters_other = (lambda game, src, pm, tok: {"+1/+1": 2}
                                 if pm.is_creature() and not _obj_colors(pm.card) else None)


@line("whenever enchanted player casts a spell, put a spite counter on this aura.")
def _curse_vengeance(card, data, text, m):
    def tr(game, perm, caster=None, **kw):
        if caster is not None and caster is getattr(perm, "enchanting_player", None) and _on(perm):
            game.add_counters(perm, "spite", 1)
    _trig(card, "any_cast", tr)


@line("when this artifact has twenty or more charge counters on it, you win the game.")
def _darksteel_reactor(card, data, text, m):
    card.win_charge = 20


@line("whenever an opponent casts a spell, if this card is suspended, remove a time counter from it.")
def _deep_sea_kraken(card, data, text, m):
    def tr(game, entry, caster=None, **kw):
        if caster is not None and caster is not entry["player"]:
            game.remove_time_counters(entry, 1, by=entry["player"])
    card.susp_triggers = dict(getattr(card, "susp_triggers", None) or {}, opp_cast=tr)


@line("whenever another merfolk you control enters, put a +1/+1 counter on target merfolk you control.")
def _deeproot_elite(card, data, text, m):
    def tr(game, perm, entered=None, **kw):
        if entered is None or entered is perm or entered.controller is not perm.controller \
                or not entered.has_subtype("merfolk"):
            return
        ctrl = perm.controller
        _tgt(game, ctrl, _good_creatures(ctrl, lambda pm: pm.has_subtype("merfolk")),
             "Contador +1/+1 en un Tritón tuyo", lambda pm: game.add_counters(pm, "+1/+1", 1))
    _trig(card, "creature_enters", tr)


@line("~ enters with your choice of a +1/+1, first strike, or vigilance counter on it.")
def _denry_klin(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _put_kw_choice(game, ctrl, perm, ["first_strike", "+1/+1", "vigilance"],
                                                       f"{perm.name} entra con…"))


def _ward_like(card, cost=None, life=0, who="self"):
    """'Whenever <X> becomes the target of a spell or ability an opponent controls, counter that
    spell or ability unless its controller pays …'."""
    def tr(game, perm, target=None, caster=None, obj=None, **kw):
        ctrl = perm.controller
        if obj is None or caster is None or caster is ctrl or obj not in game.stack:
            return
        if who == "self" and target is not perm:
            return
        if who == "sliver" and not (isinstance(target, Permanent) and target.controller is ctrl and target.is_creature()
                                    and target.has_subtype("sliver")):
            return
        if who == "you_or_perm" and not (target is ctrl or (isinstance(target, Permanent) and target.controller is ctrl)):
            return
        _unless_pays(game, caster, cost=cost, life=life,
                     then=lambda paid: None if paid else _counter_obj(game, obj, f" ({perm.name})"))
    _trig(card, "opp_targets", tr)


@line("whenever a sliver creature you control becomes the target of a spell or ability an opponent controls, counter "
      "that spell or ability unless its controller pays {2}.")
def _diffusion_sliver(card, data, text, m):
    _ward_like(card, cost=Cost(2, ()), who="sliver")


@line("whenever this creature becomes the target of a spell or ability an opponent controls, counter that spell or "
      "ability unless its controller pays {2}.")
def _frost_titan_ward(card, data, text, m):
    _ward_like(card, cost=Cost(2, ()), who="self")


@pattern(r"whenever you or a permanent you control becomes the target of a spell or ability an opponent controls, counter "
         r"that spell or ability unless (?:its controller|that player) pays (?:\{(\d+)\}|(\d+) life)\.")
def _mariner_ward(card, data, text, m):
    _ward_like(card, cost=Cost(int(m.group(1)), ()) if m.group(1) else None,
               life=int(m.group(2)) if m.group(2) else 0, who="you_or_perm")


@line("whenever a time counter is removed from this card while it's exiled, create a 2/2 red and white dinosaur creature "
      "token with flying and haste.")
def _dinos_spaceship(card, data, text, m):
    def tr(game, entry, k=1, **kw):
        for _ in range(max(1, k)):
            cards.make_token(game, entry["player"], "Dinosaur", 2, 2, kw=("flying", "haste"), subtypes=("Dinosaur",),
                             colors=("R", "W"))
    card.susp_triggers = dict(getattr(card, "susp_triggers", None) or {}, time_removed=tr)


@line("put a flying counter on target creature you control. until end of turn, it has base power and toughness 5/5.")
def _double_jump(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        def go(pm):
            game.add_counters(pm, "flying", 1)
            pm._temp_base = (game.turn, (5, 5))
        tg = [t for t in (targets or []) if isinstance(t, Permanent) and _on(t) and t.controller is ctrl]
        if tg:
            go(tg[0])
            return
        _tgt(game, ctrl, _good_creatures(ctrl), "Criatura tuya: contador de vuelo y 5/5 base", go)
    card.on_cast_resolve = eff
    card.target_spec = "own_creature"
    card.target_count = 1


@line("each dragon you control enters with an additional +1/+1 counter on it.")
def _dragonstorm_globe(card, data, text, m):
    card.enter_counters_other = (lambda game, src, pm, tok: {"+1/+1": 1} if pm.has_subtype("dragon") else None)


@line("whenever a creature with a -1/-1 counter on it dies, you may put a land card from your hand or graveyard onto the "
      "battlefield tapped.")
def _dread_tiller(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.counters.get("-1/-1", 0) <= 0:
            return
        ctrl = perm.controller
        pool = [("mano", c) for c in ctrl.hand if c.is_land()] + [("cementerio", c) for c in ctrl.graveyard
                                                                    if c.is_land()]
        pool.sort(key=lambda zc: zc[0] != "cementerio")

        def go(zc):
            z, c = zc
            if z == "mano" and c in ctrl.hand:
                ctrl.hand.remove(c)
            elif z == "cementerio" and c in ctrl.graveyard:
                ctrl.graveyard.remove(c)
                game.emit("leaves_graveyard", player=ctrl, card=c)
            else:
                return
            pm = game.move_to_battlefield(c, ctrl)
            if pm is not None:
                pm.tapped = True
        _choose(game, ctrl, "¿Poner una tierra de tu mano o cementerio en el campo girada?",
                [(f"{c.name} ({z})", (z, c)) for z, c in pool], go, allow_none=True)
    _trig(card, "death", tr)


@line("~ my love — whenever you attack, if the number of attacking creatures is greater than the number of quest "
      "counters on ~, put a quest counter on it.")
def _ede_quest(card, data, text, m):
    def tr(game, perm, **kw):
        n_att = sum(1 for pm in perm.controller.battlefield if pm.attacking is not None)
        if n_att > perm.counters.get("quest", 0) and _on(perm):
            game.add_counters(perm, "quest", 1)
    _trig(card, "you_attack", tr)


@line("{2}, sacrifice ~: draw a card, then draw an additional card for each quest counter on ~.")
def _ede_sac(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        ctrl.draw(1 + (perm.counters.get("quest", 0) if perm is not None else 0), game)
    _ab(card, cost=Cost(2, ()), sacrifice_self=True, label="Draw a card, then one more per quest counter.",
        effect=eff)
    card.tags = set(card.tags) | {"draw"}


@line("when this creature dies, exile it with three time counters on it and it gains suspend.")
def _epochrasite(card, data, text, m):
    def on_death(game, ctrl, perm):
        if perm.is_token:
            return None
        real = getattr(perm.card, "_real", None) or perm.card
        if game.commander_owner(real) is not None:
            return None
        game.suspend_exile(ctrl, real, 3)
        return True
    _death(card, on_death)


@line("remove any number of counters from among permanents on the battlefield. you draw cards and lose life equal to the "
      "number of counters removed this way.")
def _eventides_shadow(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        removed = [0]

        def finish():
            k = removed[0]
            if k:
                ctrl.draw(k, game)
                ctrl.life -= k
                game.log(f"{ctrl.name} quita {k} contadores: roba {k} y pierde {k} de vida")
            game.sba()

        def take(pm, k, n):
            n = min(n, pm.counters.get(k, 0))
            pm.counters[k] = pm.counters.get(k, 0) - n
            removed[0] += n

        if not _hu(game, ctrl):
            budget = max(0, min(len(ctrl.library) - 1, ctrl.life - 10))
            pairs = []
            for pl in game.players:
                for pm in pl.battlefield:
                    for k in _kinds(pm):
                        mine = pm.controller is ctrl
                        if (mine and k in _BAD) or (not mine and k not in _BAD and k not in ("time",)):
                            pairs.append((pm, k))
            for pm, k in pairs:
                if budget <= 0:
                    break
                n = min(budget, pm.counters.get(k, 0))
                take(pm, k, n)
                budget -= n
            finish()
            return

        def step():
            opts = [(f"{pm.name}: {v} {k}", (pm, k)) for pl in game.players for pm in pl.battlefield
                    for k, v in pm.counters.items() if v > 0]

            def chose(pk):
                pm, k = pk
                _amount(game, ctrl, f"¿Cuántos contadores {k} quitar de {pm.name}?", pm.counters.get(k, 0),
                        lambda n: (take(pm, k, n), step()), lo=1)
            _choose(game, ctrl, f"Quitá contadores ({removed[0]} hasta ahora; Ninguna = terminar)", opts, chose,
                    allow_none=True, on_none=finish)
        step()
    card.on_cast_resolve = eff
    card.tags = set(card.tags) | {"draw"}


@line("whenever this creature or another creature you control is turned face up, put +1/+1 counters on that creature "
      "equal to its power.")
def _experiment_twelve(card, data, text, m):
    def tr(game, perm, subject=None, player=None, **kw):
        if subject is None or subject.controller is not perm.controller or not subject.is_creature():
            return
        if subject.power > 0 and _on(subject):
            game.add_counters(subject, "+1/+1", subject.power)
    _trig(card, "turned_face_up", tr)


@line("when you unlock this door, manifest dread, then put two +1/+1 counters and a trample counter on that creature.")
def _experimental_lab(card, data, text, m):
    def etb(game, ctrl, perm):
        for pm in game.manifest(ctrl, 1, dread=True):
            game.add_counters(pm, "+1/+1", 2)
            game.add_counters(pm, "trample", 1)
    _etb(card, etb)
