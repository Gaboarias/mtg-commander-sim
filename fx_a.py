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
    def grant(game, p, c, pm):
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


# --------------------------------------------------------------------------- #
# C — Eye of Doom … Lux Artillery
# --------------------------------------------------------------------------- #

def _static(card, fn):
    """Compone un modificador estático (src, target) -> (dP, dT)."""
    prev = card.static_mod
    if prev is None:
        card.static_mod = fn
        return

    def both(src, tgt, _a=prev, _b=fn):
        d1 = _a(src, tgt) or (0, 0)
        d2 = _b(src, tgt) or (0, 0)
        return (d1[0] + d2[0], d1[1] + d2[1])
    card.static_mod = both


def _corrupted_opps(game, ctrl):
    return [o for o in game.opponents(ctrl) if o.poison >= 3]


@line("when this artifact enters, each player chooses a nonland permanent and puts a doom counter on it.")
def _eye_of_doom(card, data, text, m):
    def etb(game, ctrl, perm):
        pls = [p for p in game.players if not p.lost]

        def step(i):
            if i >= len(pls):
                return
            pl = pls[i]
            cands = [pm for q in game.players for pm in q.battlefield if not pm.card.is_land()]
            # bot: lo mejor de un rival (lo que se destruirá con la condena)
            cands.sort(key=lambda pm: (pm.controller is pl, -_cmc(pm), pm.is_token))
            _choose(game, pl, "Elegí un permanente no tierra para el contador de condena",
                    [(D._tgt_label(game, pm), pm) for pm in cands],
                    lambda pm: (game.add_counters(pm, "doom", 1, by=pl), step(i + 1)), on_none=lambda: step(i + 1))
        step(0)
    _etb(card, etb)


def _cdmg_batch(game, perm, source, pred):
    """'Whenever one or more <pred> you control deal combat damage to a player': un disparo por
    paso de daño. Devuelve (jugador, daño total de esas criaturas a ese jugador) o None."""
    if source is None or source.controller is not perm.controller or not pred(source):
        return None
    lc = getattr(source, "_last_cdmg", None)
    if lc is None:
        return None
    step, who = lc[0], lc[1]
    key = (step, id(who))
    done = perm.__dict__.setdefault("_cdmg_seen", set())
    if key in done:
        return None
    done.add(key)
    if len(done) > 32:
        done.clear()
        done.add(key)
    total = sum(x._last_cdmg[2] for x in source.controller.battlefield
                if getattr(x, "_last_cdmg", None) is not None and x._last_cdmg[0] == step and x._last_cdmg[1] is who
                and pred(x))
    return who, total


@line("whenever one or more faeries you control deal combat damage to a player, put a +1/+1 counter on this creature.")
def _faerie_bladecrafter(card, data, text, m):
    def tr(game, perm, source=None, **kw):
        if _cdmg_batch(game, perm, source, lambda x: x.has_subtype("faerie")) and _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "any_cdmg_player", tr)


def _tap_stun(game, ctrl):
    cands = sorted(_bad_creatures(game, ctrl), key=lambda pm: (pm.tapped, -(pm.power + pm.toughness)))

    def go(pm):
        pm.tapped = True
        game.add_counters(pm, "stun", 1)
    _tgt(game, ctrl, cands, "Girá hasta una criatura y ponele un contador de aturdimiento", go, allow_none=True)


@line("eerie — whenever this creature or another enchantment you control enters and whenever you fully unlock a room, tap "
      "up to one target creature and put a stun counter on it.")
def _fear_sleep_paralysis(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.controller is not perm.controller:
            return
        if subject is not perm and "enchantment" not in subject.card.types:
            return
        _tap_stun(game, perm.controller)

    def tr2(game, perm, player=None, **kw):
        if player is perm.controller:
            _tap_stun(game, perm.controller)
    _trig(card, "etb", tr)
    _trig(card, "room_full_unlock", tr2)


@line("stun counters can't be removed from permanents your opponents control.")
def _stun_lock(card, data, text, m):
    card.stun_lock_opp = True


@line("corrupted — each opponent who has three or more poison counters loses 3 life.")
def _feed_infection(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        for o in _corrupted_opps(game, ctrl):
            o.life -= 3
    card.on_cast_resolve = _compose(card.on_cast_resolve, eff) if card.on_cast_resolve else eff


@line("when this creature dies, each opponent gets a number of rad counters equal to its power.")
def _feral_ghoul(card, data, text, m):
    def tr(game, perm, self_death=False, **kw):
        if not self_death:
            return
        n = max(0, perm.power)
        for o in game.opponents(perm.controller):
            o.rad += n
    _trig(card, "death", tr)


@line("at the beginning of your end step, you may return another creature you control to its owner's hand, then put a "
      "number of +1/+1 counters equal to that creature's power on this creature.")
def _first_responder(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        cands = [pm for pm in ctrl.creatures() if pm is not perm]
        if not _hu(game, ctrl):
            # bot: devuelve una criatura con efecto de entrada (vale relanzarla), si hay
            cands = [pm for pm in cands if pm.card.on_etb is not None and not pm.is_token and _cmc(pm) <= 4]
            cands.sort(key=lambda pm: -pm.power)

        def go(pm):
            pw = max(0, pm.power)
            if D._bounce_pm(game, pm):
                if pw and _on(perm):
                    game.add_counters(perm, "+1/+1", pw)
        _choose(game, ctrl, "¿Devolver otra criatura tuya a la mano?", [(D._tgt_label(game, pm), pm) for pm in cands],
                go, allow_none=True)
    _trig(card, "end_step", tr)


@line("whenever a -1/-1 counter is put on a creature, you may create a 1/1 green elf warrior creature token.")
def _flourishing_defenses(card, data, text, m):
    def tr(game, perm, subject=None, kind=None, n=0, **kw):
        if kind != "-1/-1" or subject is None or not subject.is_creature():
            return
        for _ in range(max(0, n)):
            _may(game, perm.controller, "¿Crear una ficha Elf Warrior 1/1?",
                 lambda: cards.make_token(game, perm.controller, "Elf Warrior", 1, 1, subtypes=("Elf", "Warrior"),
                                          colors=("G",)))
    _trig(card, "counters_put", tr)


@line("whenever a creature you control fights, put two +1/+1 counters on it at the beginning of the next end step.")
def _foe_razer(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.controller is not perm.controller or not subject.is_creature():
            return
        game.delayed_end.append(lambda g, _s=subject: g.add_counters(_s, "+1/+1", 2) if _on(_s) else None)
    _trig(card, "fights", tr)


@line("when garruk has two or fewer loyalty counters on him, transform him.")
def _garruk_relentless(card, data, text, m):
    card.state_trigger = (lambda game, pm: pm.counters.get("loyalty", 0) <= 2,
                          lambda game, pm: game.transform(pm))


@line("this artifact enters with three loyalty counters on it.")
def _gatewatch_loyalty(card, data, text, m):
    card.etb_counters = dict(card.etb_counters or {}, loyalty=3)


@line("whenever a planeswalker you control enters, if this artifact has loyalty counters on it, you may move a loyalty "
      "counter from this artifact onto that planeswalker.")
def _gatewatch_move(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.controller is not perm.controller or not subject.is_planeswalker():
            return
        if perm.counters.get("loyalty", 0) <= 0:
            return

        def go():
            if perm.counters.get("loyalty", 0) > 0 and _on(subject):
                perm.counters["loyalty"] -= 1
                game.add_counters(subject, "loyalty", 1)
        _may(game, perm.controller, f"¿Mover un contador de lealtad de {perm.name} a {subject.name}?", go)
    _trig(card, "etb", tr)


@line("corrupted — for each opponent who has three or more poison counters as you cast this spell, put up to one target "
      "creature card from that player's graveyard onto the battlefield under your control.")
def _geths_summons(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        for o in _corrupted_opps(game, ctrl):
            pool = sorted([c for c in o.graveyard if c.is_creature()], key=lambda c: -_cmc(c))
            if pool:
                D._choose_gy_card(game, ctrl, [(o, c) for c in pool], f"Criatura del cementerio de {o.name}",
                                  lambda oc: _reanimate(game, ctrl, oc[0], oc[1]), allow_none=True)
    card.on_cast_resolve = _compose(card.on_cast_resolve, eff) if card.on_cast_resolve else eff


@line("corrupted — when this creature dies, exile it. when you do, return up to x target cards from your graveyard to "
      "your hand, where x is the number of opponents who have three or more poison counters.")
def _glissas_retriever(card, data, text, m):
    def tr(game, perm, self_death=False, **kw):
        if not self_death or perm.is_token:
            return
        ctrl = perm.controller
        c = getattr(perm.card, "_real", None) or perm.card
        owner = next((p for p in game.players if c in p.graveyard), None)
        if owner is None:
            return
        game.leave_graveyard(owner, c, "exile")
        x = len(_corrupted_opps(game, ctrl))
        pool = sorted([k for k in ctrl.graveyard], key=lambda k: (k.is_land(), -_cmc(k)))

        def done(ch):
            for k in ch:
                if k in ctrl.graveyard:
                    ctrl.graveyard.remove(k)
                    ctrl.hand.append(k)
                    game.emit("leaves_graveyard", player=ctrl, card=k)
        if x > 0:
            _pick_cards(game, ctrl, pool, x, "Devolvé cartas de tu cementerio a la mano", done)
    _trig(card, "death", tr)


@pattern(r"whenever (?:this creature|~) deals combat damage to a player, (?:they|that player) gets? (\w+) rad counters?\.")
def _cdmg_rad_n(card, data, text, m):
    k = _n(m.group(1))

    def tr(game, perm, defender=None, **kw):
        if defender is not None and hasattr(defender, "life"):
            defender.rad += k
    _trig(card, "combat_damage_to_player", tr)


@line("whenever this creature deals combat damage to a player, they get that many rad counters.")
def _cdmg_rad_that_many(card, data, text, m):
    def tr(game, perm, defender=None, amount=0, **kw):
        if defender is not None and hasattr(defender, "life") and amount > 0:
            defender.rad += amount
    _trig(card, "combat_damage_to_player", tr)


@line("whenever a player mills a nonland card, you gain 1 life.")
def _glowing_one_mill(card, data, text, m):
    def tr(game, perm, cards=None, **kw):
        k = sum(1 for c in (cards or ()) if not c.is_land())
        if k:
            game.gain_life(perm.controller, k)
    _trig(card, "milled", tr)


def _died_under(game, p):
    dn = getattr(p, "_died_n", None)
    return dn[1] if dn and dn[0] == game.turn else 0


@line("nontoken creatures you control enter with an additional +1/+1 counter on them for each creature that died under "
      "your control this turn.")
def _gorma(card, data, text, m):
    card.enter_counters_other = (lambda game, src, pm, tok: {"+1/+1": _died_under(game, src.controller)}
                                 if pm.is_creature() and not tok else None)


@line("sacrifice an artifact, creature, or land: remove a time counter from this card. activate only if this card is "
      "suspended.")
def _greater_gargadon(card, data, text, m):
    def act(game, entry, victim):
        p = entry["player"]
        if victim not in p.battlefield or entry not in game.suspended:
            return False
        game.to_graveyard(victim, "coste: sacrificio")
        game.stack.append(StackObject(p, lambda g, _e=entry: g.remove_time_counters(_e, 1, by=p),
                                      source=entry["card"], label=f"ability:{entry['card'].name}", kind="ability"))
        game.resolve_stack()
        game.sba()
        return True

    def pool(game, entry):
        p = entry["player"]
        return [pm for pm in p.battlefield if pm.is_creature() or pm.card.is_land() or "artifact" in pm.card.types]
    card.susp_ability = {"label": "Sacrificar un artefacto, criatura o tierra: quitar un contador de tiempo",
                         "pool": pool, "activate": act}


@line("when this creature enters, counter target activated or triggered ability from an artifact or enchantment source. if "
      "a permanent's ability is countered this way, destroy that permanent.")
def _green_slime(card, data, text, m):
    def etb(game, ctrl, perm):
        def src_perm(o):
            s = getattr(o, "perm", None) or getattr(o, "source", None)
            return s if isinstance(s, Permanent) else None

        def ok(o):
            s = getattr(o, "perm", None) or getattr(o, "source", None)
            c = getattr(s, "card", s)
            return o.kind != "spell" and c is not None and bool({"artifact", "enchantment"} & set(getattr(c, "types", ())))
        cands = [o for o in reversed(game.stack) if ok(o)]
        cands.sort(key=lambda o: o.controller is ctrl)

        def go(o):
            sp = src_perm(o)
            if _counter_obj(game, o) and sp is not None and _on(sp):
                game.destroy(sp, "Green Slime")
        _choose(game, ctrl, "Contrarrestá una habilidad de un artefacto o encantamiento",
                [(getattr(getattr(o, "source", None), "name", "?"), o) for o in cands], go)
    _etb(card, etb)


_CARD_TYPES = ("artifact", "battle", "creature", "enchantment", "instant", "kindred", "land", "planeswalker", "sorcery")


@line("whenever this creature attacks, exile up to one card of each card type from defending player's graveyard. put a "
      "+1/+1 counter on this creature for each card exiled this way.")
def _grime_gorger(card, data, text, m):
    def tr(game, perm, defender=None, **kw):
        dp = _defending(defender)
        if dp is None:
            return
        ctrl = perm.controller
        cnt = [0]

        def take(c):
            if c in dp.graveyard:
                game.leave_graveyard(dp, c, "exile")
                cnt[0] += 1

        def finish():
            if cnt[0] and _on(perm):
                game.add_counters(perm, "+1/+1", cnt[0])

        if not _hu(game, ctrl):
            used = set()
            for t in _CARD_TYPES:
                pick = min((c for c in dp.graveyard if t in c.types and id(c) not in used),
                           key=lambda c: len(c.types), default=None)
                if pick is not None:
                    used.add(id(pick))
                    take(pick)
            finish()
            return

        def step(i):
            if i >= len(_CARD_TYPES):
                finish()
                return
            t = _CARD_TYPES[i]
            pool = [c for c in dp.graveyard if t in c.types]
            _choose(game, ctrl, f"Exiliá hasta una carta de tipo {t}", [(c.name, c) for c in pool],
                    lambda c: (take(c), step(i + 1)), allow_none=True, on_none=lambda: step(i + 1))
        step(0)
    _trig(card, "attacks", tr)


@line("whenever you turn a permanent face up, put a +1/+1 counter on it.")
def _growing_dread(card, data, text, m):
    def tr(game, perm, subject=None, player=None, **kw):
        if subject is not None and player is perm.controller and _on(subject):
            game.add_counters(subject, "+1/+1", 1)
    _trig(card, "turned_face_up", tr)


@line("when this creature dies, put a number of +1/+1 counters equal to its power on each creature you control named ~.")
def _gruff_triplets(card, data, text, m):
    nm = data.get("name") or card.name

    def tr(game, perm, self_death=False, **kw):
        if not self_death:
            return
        n = max(0, perm.power)
        for pm in perm.controller.creatures():
            if pm.name == nm and n:
                game.add_counters(pm, "+1/+1", n)
    _trig(card, "death", tr)


def _sync_fetch_play(game, ctrl):
    """Haldan: las cartas con contador 'fetch' que exiliaste son jugables (tierras y no criaturas),
    gastando maná como si fuera de cualquier color."""
    has = any(getattr(pm.card, "fetch_play", False) and not pm.abilities_off() for pm in ctrl.battlefield)
    for c in list(ctrl.__dict__.get("_fetch_cards", [])):
        owner = getattr(c, "_exile_owner", None)
        if owner is None or c not in owner.exile:
            ctrl._fetch_cards.remove(c)
            if c in ctrl.exile_play and getattr(c, "_fetch_by", None) is ctrl:
                ctrl.exile_play.remove(c)
            continue
        ok = has and (c.is_land() or not c.is_creature())
        if ok and c not in ctrl.exile_play:
            c._play_cost = Cost(_cmc(c), ()) if c.cost is not None else None
            ctrl.exile_play.append(c)
        elif not ok and c in ctrl.exile_play:
            ctrl.exile_play.remove(c)


@line("you may play lands and cast noncreature spells from among cards you exiled that have fetch counters on them, and "
      "you may spend mana as though it were mana of any color to cast those spells.")
def _haldan(card, data, text, m):
    card.fetch_play = True
    _etb(card, lambda game, ctrl, perm: _sync_fetch_play(game, ctrl))

    def lv(game, ctrl, perm):
        perm._abil_gone = True
        card_ = perm.card
        prev = getattr(card_, "fetch_play", False)
        card_.fetch_play = False
        try:
            _sync_fetch_play(game, ctrl)
        finally:
            card_.fetch_play = prev
    _leave(card, lv)


@line("each other creature you control that's a zombie or mutant gets +x/+x, where x is the number of counters on ~.")
def _hancock(card, data, text, m):
    _static(card, lambda src, tgt: (_ctr_total(src), _ctr_total(src))
            if tgt is not src and tgt.controller is src.controller and tgt.is_creature()
            and (tgt.has_subtype("zombie") or tgt.has_subtype("mutant")) else (0, 0))


@line("whenever you put one or more -1/-1 counters on a creature, create a 1/1 green snake creature token with deathtouch.")
def _hapatra(card, data, text, m):
    def tr(game, perm, subject=None, kind=None, n=0, by=None, **kw):
        if kind == "-1/-1" and n > 0 and by is perm.controller and subject is not None and subject.is_creature():
            cards.make_token(game, perm.controller, "Snake", 1, 1, kw=("deathtouch",), subtypes=("Snake",),
                             colors=("G",))
    _trig(card, "counters_put", tr)


@line("devouring monster — {t}, remove x +1/+1 counters from this creature: add x mana of any one color.")
def _haruspex(card, data, text, m):
    card.produces = lambda perm, pl: ({c: perm.counters.get("+1/+1", 0) for c in "WUBRG"}
                                      if perm is not None and perm.counters.get("+1/+1", 0) > 0
                                      else ({c: 1 for c in "WUBRG"} if perm is None else {}))
    card._cond_mana = True

    def fx(game, perm, color, amt):
        k = min(max(1, amt or 1), perm.counters.get("+1/+1", 0))
        perm.counters["+1/+1"] = perm.counters.get("+1/+1", 0) - k
    card.mana_tap_fx = fx
    card.mana_x_var = True              # X a elección: al pagar, el menor que alcanza

    def _float(game, ctrl, perm, targets):   # el humano elige X y lo deja flotando
        k = min(max(1, getattr(game, "_ability_x", 0) or 1), perm.counters.get("+1/+1", 0))
        if k <= 0:
            return
        perm.counters["+1/+1"] -= k
        game.add_mana_any(ctrl, k, one_color=True, src=perm.name)
    card.activated_abilities = tuple(card.activated_abilities or ()) + ({
        "cost": Cost(0, ()), "tap": True, "label": "Quitar X contadores +1/+1: agregar X maná de un color",
        "effect": _float, "target_spec": None, "target_count": 1, "mana_ab": True,
        "x_free": lambda g, pm: pm.counters.get("+1/+1", 0)},)


@line("whenever ~ attacks, you may cast target instant or sorcery card with mana value less than or equal to his power "
      "from your graveyard. if that spell would be put into your graveyard, exile it instead. if you cast a spell this "
      "way, put a +1/+1 counter on ~.")
def _helmut_zemo(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        pool = [c for c in ctrl.graveyard if {"instant", "sorcery"} & c.types and c.cost is not None
                and _cmc(c) <= perm.power and ctrl.can_pay(game.effective_cost(ctrl, c))]
        pool.sort(key=lambda c: -_cmc(c))

        def go(oc):
            c = oc[1]
            if c not in ctrl.graveyard:
                return
            ctrl.graveyard.remove(c)
            game.emit("leaves_graveyard", player=ctrl, card=c)
            c._exile_after_cast = True
            c._cast_zone = "graveyard"
            ok = False
            try:
                ok = game.cast(ctrl, c, targets=game._auto_targets(ctrl, c))
            finally:
                c._cast_zone = None
                if ok is False:
                    c._exile_after_cast = False
                    if c not in ctrl.graveyard:
                        ctrl.graveyard.append(c)
            if ok is not False and _on(perm):
                game.add_counters(perm, "+1/+1", 1)
        if pool:
            D._choose_gy_card(game, ctrl, [(ctrl, c) for c in pool], "¿Lanzar un instantáneo/conjuro del cementerio?",
                              go, allow_none=True)
    _trig(card, "attacks", tr)


@line("creatures you control with +1/+1 counters on them can't be blocked.")
def _herald_secret_streams(card, data, text, m):
    card.counter_grants = ("+1/+1", {"unblockable"})


@line("whenever one or more cards are put into exile from your hand or a spell or ability you control exiles one or more "
      "permanents from the battlefield, put that many +1/+1 counters on this creature.")
def _hero_bretagard(card, data, text, m):
    def tr_hand(game, perm, player=None, cards=None, **kw):
        if player is perm.controller and cards and _on(perm):
            game.add_counters(perm, "+1/+1", len(cards))

    def tr_bf(game, perm, subject=None, by=None, **kw):
        if by is perm.controller and _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "hand_exiled", tr_hand)
    _trig(card, "perm_exiled", tr_bf)


@line("this creature gets +1/+1 for each other creature you control with a +1/+1 counter on it.")
def _high_sentinels(card, data, text, m):
    def sm(src, tgt):
        if tgt is not src:
            return (0, 0)
        k = sum(1 for pm in src.controller.creatures() if pm is not src and pm.counters.get("+1/+1", 0) > 0)
        return (k, k)
    _static(card, sm)


def _squirrel_or_food(pm):
    return pm.has_subtype("squirrel") or pm.has_subtype("food")


@line("when this creature enters, put a +1/+1 counter on it for each other squirrel and/or food you control.")
def _dreyleader_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        k = sum(1 for pm in ctrl.battlefield if pm is not perm and _squirrel_or_food(pm))
        if k:
            game.add_counters(perm, "+1/+1", k)
    _etb(card, etb)


@line("whenever another squirrel or food you control enters, put a +1/+1 counter on this creature.")
def _dreyleader_grow(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is not None and subject is not perm and subject.controller is perm.controller \
                and _squirrel_or_food(subject) and _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "etb", tr)


@line("{t}, remove x time counters from this artifact and exile it: return each nonland permanent card with mana value x "
      "from your graveyard to the battlefield. activate only as a sorcery.")
def _hourglass_lost(card, data, text, m):
    def best_x(ctrl, n):
        vals = {}
        for c in ctrl.graveyard:
            if not c.is_land() and D._is_permanent_card(c) and _cmc(c) <= n:
                vals[_cmc(c)] = vals.get(_cmc(c), 0) + 1 + _cmc(c)
        return max(vals, key=lambda x: (vals[x], x)) if vals else None

    def eff(game, ctrl, perm, targets):
        n = perm.counters.get("time", 0) if perm is not None else 0

        def go(x):
            for c in [c for c in ctrl.graveyard if not c.is_land() and D._is_permanent_card(c) and _cmc(c) == x]:
                _reanimate(game, ctrl, ctrl, c)
            game.sba()
        if _hu(game, ctrl):
            _amount(game, ctrl, "Elegí X (contadores de tiempo a quitar)", n, go)
        else:
            bx = best_x(ctrl, n)
            if bx is not None:
                go(bx)
    _ab(card, cost=Cost(0, ()), tap=True, exile_self=True, sorcery_speed=True, label="Return each MV X permanent card.",
        effect=eff, only_if=lambda game, ctrl: game.ap() is ctrl,
        ai_if=lambda game, perm: (best_x(perm.controller, perm.counters.get("time", 0)) is not None
                                  and sum(1 for c in perm.controller.graveyard if not c.is_land()
                                          and D._is_permanent_card(c)
                                          and _cmc(c) == best_x(perm.controller, perm.counters.get("time", 0))) >= 2))


@line("cats you control have protection from rats.")
def _hungry_lynx_prot(card, data, text, m):
    card.prot_grant_kind = (lambda pm: pm.has_subtype("cat"), {"sub:rat"})


@line("at the beginning of your end step, target opponent creates a 1/1 black rat creature token with deathtouch.")
def _hungry_lynx_rat(card, data, text, m):
    def tr(game, perm, **kw):
        D._pick_opponent(game, perm.controller, lambda o: cards.make_token(
            game, o, "Rat", 1, 1, kw=("deathtouch",), subtypes=("Rat",), colors=("B",)))
    _trig(card, "end_step", tr)


@line("whenever a rat dies, put a +1/+1 counter on each cat you control.")
def _hungry_lynx_grow(card, data, text, m):
    def tr(game, perm, subject=None, self_death=False, **kw):
        dead = perm if self_death else subject
        if dead is None or not dead.has_subtype("rat"):
            return
        for pm in perm.controller.creatures():
            if pm.has_subtype("cat"):
                game.add_counters(pm, "+1/+1", 1)
    _trig(card, "death", tr)


@line("when this creature enters, each player gets a poison counter.")
def _ichor_rats(card, data, text, m):
    def etb(game, ctrl, perm):
        for p in game.players:
            if not p.lost:
                p.poison += 1
    _etb(card, etb)


@line("put a -1/-1 counter on target creature, two -1/-1 counters on another target creature, and three -1/-1 counters on "
      "a third target creature.")
def _incremental_blight(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        tg = [t for t in (targets or []) if isinstance(t, Permanent) and _on(t)][:3]
        if len(tg) < 3:
            extra = [pm for pm in _bad_creatures(game, ctrl) if pm not in tg and game.can_target(ctrl, pm)]
            tg += extra[:3 - len(tg)]
        tg.sort(key=lambda pm: pm.toughness - pm.damage)        # 1 al más chico, 3 al más grande
        if _hu(game, ctrl) and len(tg) > 1:
            order = []

            def pick(k):
                left = [pm for pm in tg if pm not in order]
                if k > 3 or not left:
                    for i, pm in enumerate(order):
                        game.add_counters(pm, "-1/-1", i + 1)
                    game.sba()
                    return
                _choose(game, ctrl, f"¿Qué criatura recibe {k} contador(es) -1/-1?",
                        [(D._tgt_label(game, pm), pm) for pm in left], lambda pm: (order.append(pm), pick(k + 1)))
            pick(1)
            return
        for i, pm in enumerate(tg):
            game.add_counters(pm, "-1/-1", i + 1)
        game.sba()
    card.on_cast_resolve = eff
    card.target_spec = "any_creature"
    card.target_count = 3
    card.tags = set(card.tags) | {"removal"}


@line("whenever an opponent mills a nonland card, if this creature is in your graveyard, you may return it to your hand.")
def _infesting_radroach_gy(card, data, text, m):
    def tr(game, stand, player=None, cards=None, **kw):
        owner = stand.controller
        c = stand.card
        if player is None or player is owner or player not in game.opponents(owner):
            return
        if not any(not x.is_land() for x in (cards or ())) or c not in owner.graveyard:
            return

        def go():
            if c in owner.graveyard:
                owner.graveyard.remove(c)
                owner.hand.append(c)
                game.emit("leaves_graveyard", player=owner, card=c)
                game.log(f"{c.name} vuelve del cementerio a la mano de {owner.name}")
        _may(game, owner, f"¿Devolver {c.name} a tu mano?", go)
    card.gy_perm_triggers = dict(getattr(card, "gy_perm_triggers", None) or {}, milled=tr)


@line("this artifact enters with a number of suspect counters on it equal to the greatest number of creatures a player "
      "controls.")
def _investigators_journal(card, data, text, m):
    card.etb_counters = dict(card.etb_counters or {})
    card.etb_counters["suspect"] = lambda game, pm: max((len(p.creatures()) for p in game.players if not p.lost),
                                                       default=0)


@line("at the beginning of combat on your turn, ~ becomes a copy of up to one other target creature you control, except "
      "her name is ~ and she has this ability. then put a +1/+1 counter on her.")
def _irma(card, data, text, m):
    nm = data.get("name") or card.name

    def tr(game, perm, **kw):
        ctrl = perm.controller
        cands = sorted([pm for pm in ctrl.creatures() if pm is not perm], key=lambda pm: -(pm.power + pm.toughness))
        if not _hu(game, ctrl):
            cands = [pm for pm in cands if pm.card.power + pm.card.toughness > perm.card.power + perm.card.toughness]

        def go(tgt):
            if not _on(perm) or not _on(tgt):
                return
            nc = D._b34_copy_into(game, perm, tgt.card, ctrl)
            nc.name = nm
            nc.triggers = dict(nc.triggers or {})
            t0 = nc.triggers.get("begin_combat")
            nc.triggers["begin_combat"] = _compose(t0, tr) if t0 else tr
            game.log(f"{nm} se vuelve una copia de {tgt.name}")

        def then():
            if _on(perm):
                game.add_counters(perm, "+1/+1", 1)
        if cands:
            _tgt(game, ctrl, cands, f"{nm}: ¿de qué criatura tuya se vuelve copia?", lambda pm: (go(pm), then()),
                 allow_none=True)
            if not _hu(game, ctrl):
                return
            return
        then()
    _trig(card, "begin_combat", tr)


@line("corrupted — at the beginning of your end step, each opponent who has three or more poison counters exiles the top "
      "card of their library face down. you may look at and play those cards for as long as they remain exiled, and you "
      "may spend mana as though it were mana of any color to cast those spells.")
def _ixhel(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        for o in _corrupted_opps(game, ctrl):
            if not o.library:
                continue
            c = o.library.pop()
            o.exile.append(c)
            c._exile_owner = o
            c._play_cost = Cost(_cmc(c), ()) if c.cost is not None else None
            ctrl.exile_play.append(c)
            game.log(f"{o.name} exilia boca abajo la carta de arriba de su biblioteca ({perm.name})")
    _trig(card, "end_step", tr)


@line("{3}, {t}, remove all eyeball counters from this artifact: look at the top x cards of your library, where x is the "
      "number of eyeball counters removed this way. put one of them into your hand and the rest on the bottom of your "
      "library in any order.")
def _jar_of_eyeballs(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        x = getattr(perm, "_removed_x", 0) if perm is not None else 0
        top = ctrl.library[-x:][::-1] if x > 0 else []
        if not top:
            return
        for c in top:
            ctrl.library.remove(c)
        top.sort(key=lambda c: (not c.is_land() or len([h for h in ctrl.hand if h.is_land()]) < 2, _cmc(c)),
                 reverse=True)

        def go(c):
            ctrl.hand.append(c)
            for r in top:
                if r is not c:
                    ctrl.library.insert(0, r)
        _choose(game, ctrl, "Elegí una carta para tu mano", [(c.name, c) for c in top], go)
    _ab(card, cost=Cost(3, ()), tap=True, extra_cost=[("rm_all_counters", "eyeball", 0)],
        label="Look at the top X cards, put one into your hand.", effect=eff,
        ai_if=lambda game, perm: perm.counters.get("eyeball", 0) >= 4)
    card.tags = set(card.tags) | {"draw"}


@line("when this creature is turned face up, counter all abilities your opponents control.")
def _kadenas_silencer(card, data, text, m):
    def fu(game, ctrl, perm):
        for o in [o for o in list(game.stack) if o.kind in ("ability", "trigger") and o.controller is not ctrl]:
            _counter_obj(game, o)
    card.on_turn_face_up = _compose(card.on_turn_face_up, fu) if getattr(card, "on_turn_face_up", None) else fu


@line("whenever you copy an instant spell, put a +1/+1 counter on ~.")
def _kalamax_copy(card, data, text, m):
    def tr(game, perm, player=None, card=None, **kw):
        if player is perm.controller and card is not None and "instant" in card.types and _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "spell_copied", tr)


@line("if a nontoken creature an opponent controls would die, instead exile that card and create a 2/2 black zombie "
      "creature token.")
def _kalitas(card, data, text, m):
    card.die_exile = "opp"
    card.die_exile_if = lambda pm: not pm.is_token

    def fx(game, src, dying, c):
        cards.make_token(game, src.controller, "Zombie", 2, 2, subtypes=("Zombie",), colors=("B",))
    card.die_exile_fx = fx


@line("{2}{b}, sacrifice another vampire or zombie: put two +1/+1 counters on ~.")
def _kalitas_sac(card, data, text, m):
    _ab(card, cost=parse_cost("2B"), sacrifice_other={"count": 1, "type": "vampire|zombie"},
        label="Put two +1/+1 counters on this creature.",
        effect=lambda game, ctrl, perm, targets: game.add_counters(perm, "+1/+1", 2) if _on(perm) else None)


def _kang_prime_fx(game, perm, n=2):
    c = _exile_until_nonland(game, perm.controller)
    if c is not None:
        p = perm.controller
        if c in p.exile:
            p.exile.remove(c)
        game.suspend_exile(p, c, n)


@line("whenever ~ enters or attacks, exile cards from the top of your library until you exile a nonland card. put two "
      "time counters on that card. if it doesn't have suspend, it gains suspend.")
def _kang_prime(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _kang_prime_fx(game, perm, 2))
    _trig(card, "attacks", lambda game, perm, **kw: _kang_prime_fx(game, perm, 2))


@line("whenever you put one or more time counters on a permanent you control, create a 1/1 white soldier creature token.")
def _kate_stewart_tok(card, data, text, m):
    def tr(game, perm, subject=None, kind=None, n=0, by=None, **kw):
        if kind == "time" and n > 0 and by is perm.controller and subject is not None \
                and subject.controller is perm.controller:
            cards.make_token(game, perm.controller, "Soldier", 1, 1, subtypes=("Soldier",), colors=("W",))
    _trig(card, "counters_put", tr)


@line("whenever ~ attacks, you may pay {8}. if you do, attacking creatures get +x/+x until end of turn, where x is the "
      "number of time counters among permanents you control.")
def _kate_stewart_pump(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller

        def go():
            x = sum(pm.counters.get("time", 0) for pm in ctrl.battlefield)
            for pm in ctrl.creatures():
                if pm.attacking is not None:
                    pm.temp_pt[0] += x
                    pm.temp_pt[1] += x
        _pay_mana(game, ctrl, Cost(8, ()), f"{perm.name}: ¿pagar {{8}}?", go,
                  auto=lambda: sum(pm.counters.get("time", 0) for pm in ctrl.battlefield) >= 2)
    _trig(card, "attacks", tr)


_KATHRIL = ["flying", "first_strike", "double_strike", "deathtouch", "hexproof", "indestructible", "lifelink", "menace",
            "reach", "trample", "vigilance"]


@line("when ~ enters, put a flying counter on any creature you control if a creature card in your graveyard has flying. "
      "repeat this process for first strike, double strike, deathtouch, hexproof, indestructible, lifelink, menace, "
      "reach, trample, and vigilance. then put a +1/+1 counter on ~ for each counter put on a creature this way.")
def _kathril(card, data, text, m):
    def etb(game, ctrl, perm):
        kinds = [k for k in _KATHRIL if any(c.is_creature() and k in (c.keywords or ()) for c in ctrl.graveyard)]
        put = [0]

        def finish():
            if put[0] and _on(perm):
                game.add_counters(perm, "+1/+1", put[0])

        def step(i):
            if i >= len(kinds):
                finish()
                return
            k = kinds[i]
            cands = sorted(ctrl.creatures(), key=lambda pm: (not pm.has(k), pm.power + pm.toughness), reverse=True)
            _choose(game, ctrl, f"Contador de {k.replace('_', ' ')} en una criatura tuya",
                    [(D._tgt_label(game, pm), pm) for pm in cands],
                    lambda pm: (game.add_counters(pm, k, 1), put.__setitem__(0, put[0] + 1), step(i + 1)),
                    on_none=lambda: step(i + 1))
        step(0)
    _etb(card, etb)


@line("at the beginning of your upkeep, put a +1/+1 counter on each of up to three target noncreature artifacts.")
def _katsumasa(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        cands = [pm for pm in ctrl.battlefield if "artifact" in pm.card.types and not pm.is_creature()]
        if _hu(game, ctrl):
            cands += [pm for o in game.opponents(ctrl) for pm in o.battlefield
                      if "artifact" in pm.card.types and not pm.is_creature()]
        _tgts(game, ctrl, cands, 3, "Contador +1/+1 en un artefacto no criatura",
              lambda pm: game.add_counters(pm, "+1/+1", 1))
    _trig(card, "upkeep", tr)


@line("as long as ~ is enchanted, equipped, and has a counter on it, ~ has \"whenever ~ deals combat damage to an opponent, "
      "you draw that many cards and ~ deals that much damage to each other opponent.\"")
def _kosei(card, data, text, m):
    def active(game, perm):
        att = [x for pl in game.players for x in pl.battlefield if getattr(x, "enchanting", None) is perm]
        ench = any("aura" in {s.lower() for s in x.card.subtypes} for x in att)
        equip = any("equipment" in {s.lower() for s in x.card.subtypes} for x in att)
        return ench and equip and _ctr_total(perm) > 0

    def tr(game, perm, defender=None, amount=0, **kw):
        ctrl = perm.controller
        if not active(game, perm) or defender is None or defender not in game.opponents(ctrl) or amount <= 0:
            return
        ctrl.draw(amount, game)
        for o in game.opponents(ctrl):
            if o is not defender:
                game.deal_damage(perm, o, amount)
    _trig(card, "combat_damage_to_player", tr)


_DRAW_EVENTS = ("draw", "opp_draw")


@line("if a player drawing a card causes a triggered ability of a permanent you control to trigger, that ability triggers "
      "an additional time.")
def _krang_double(card, data, text, m):
    card.draw_trigger_extra = 1


@line("whenever a player draws their second card each turn, put a +1/+1 counter on ~.")
def _krang_second(card, data, text, m):
    def tr(game, perm, player=None, count=0, **kw):
        if count == 2 and _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "any_draw", tr)


@line("at the beginning of each end step, if you gained life this turn, distribute up to that many +1/+1 counters among "
      "any number of other target creatures.")
def _lathiel(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        n = _gained(game, ctrl)
        if n <= 0:
            return
        _distribute(game, ctrl, n, _good_creatures(ctrl, lambda pm: pm is not perm),
                    "Repartí contadores +1/+1 entre otras criaturas", bot_spread=True)
    _trig(card, "each_end_step", tr)


@line("at the beginning of each player's upkeep, that player may put a doom counter on this artifact or remove a doom "
      "counter from it. then if it has three or more doom counters on it, sacrifice this artifact. when you do, it deals "
      "6 damage to each creature.")
def _lavabrink(card, data, text, m):
    def tr(game, perm, active=None, **kw):
        if active is None or not _on(perm):
            return
        ctrl = perm.controller

        def check():
            if perm.counters.get("doom", 0) >= 3 and _on(perm):
                game.to_graveyard(perm, "sacrificio (Lavabrink Floodgates)")
                for pl in game.players:
                    for pm in list(pl.creatures()):
                        game.deal_damage(perm, pm, 6)
                game.sba()

        def add():
            game.add_counters(perm, "doom", 1, by=active)
            check()

        def rem():
            if perm.counters.get("doom", 0) > 0:
                perm.counters["doom"] -= 1
            check()
        opts = [("Poner un contador de condena", add)] + ([("Quitar un contador de condena", rem)]
                                                          if perm.counters.get("doom", 0) > 0 else [])
        if _hu(game, active):
            _choose(game, active, f"{perm.name}: ¿qué hacés?", opts, lambda f: f(), allow_none=True, on_none=check)
            return
        mine = sum(pm.power for pm in active.creatures())
        theirs = sum(pm.power for o in game.opponents(active) for pm in o.creatures())
        if theirs > mine + 3:
            add()
        elif mine > theirs and perm.counters.get("doom", 0) > 0:
            rem()
        else:
            check()
        del ctrl
    _trig(card, "each_upkeep", tr)


@line("whenever an opponent draws a card except the first one they draw in each of their draw steps, put a +1/+1 counter "
      "on ~.")
def _leela(card, data, text, m):
    def tr(game, perm, player=None, step_first=False, **kw):
        if player is None or player is perm.controller or player not in game.opponents(perm.controller):
            return
        if step_first:
            return                       # la primera que roba en su paso de robo no cuenta
        if _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "any_draw", tr)


@line("legolas can't be blocked by creatures with power 2 or less.")
def _legolas_evasion(card, data, text, m):
    card.unblock_power_le = 2


@line("whenever another legendary creature you control enters, put a +1/+1 counter on legolas.")
def _legolas_grow(card, data, text, m):
    def tr(game, perm, entered=None, **kw):
        if entered is not None and entered is not perm and entered.controller is perm.controller \
                and entered.card.is_legendary() and _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "creature_enters", tr)


@line("at the beginning of combat on your turn, if you've cast a noncreature spell this turn, put a +1/+1 counter on ~. "
      "when you do, ~ and up to one other target creature you control can't be blocked this turn.")
def _lockjaw(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        if getattr(ctrl, "_noncr_cast_turn", None) != game.turn or not _on(perm):
            return
        game.add_counters(perm, "+1/+1", 1)
        perm.temp_keywords.add("unblockable")
        _tgt(game, ctrl, _good_creatures(ctrl, lambda pm: pm is not perm), "Otra criatura tuya: no puede ser bloqueada",
             lambda pm: pm.temp_keywords.add("unblockable"), allow_none=True)
    _trig(card, "begin_combat", tr)


# --------------------------------------------------------------------------- #
# D — Mairsil … Rose Tyler
# --------------------------------------------------------------------------- #

def _owner(game, c, default=None):
    """Dueño de una carta (la de qué mazo / comandante salió)."""
    c = getattr(c, "_real", None) or c
    for p in game.players:
        if any(x is c for x in (p.deck_template or ())) or any(x is c for x in p.commanders):
            return p
    return default


def _xctr(c):
    """Contadores de una carta en el exilio (hit, cage, brain, fetch, blood, takeover…)."""
    return c.__dict__.setdefault("exile_counters", {})


def _sync_granted(game, perm, pred, once):
    """'~ has all activated abilities of all cards <pred> in exile': copia sus habilidades
    activadas a la carta del permanente (con la fuente como condición)."""
    if not _on(perm):
        return
    c = perm.card
    base = [a for a in (c.activated_abilities or ()) if a.get("_granted_from") is None]
    srcs = [x for p in game.players for x in p.exile if pred(game, perm, x)]
    extra = []
    for x in srcs:
        for ab in (x.activated_abilities or ()):
            if ab.get("mana_ab"):
                continue
            na = dict(ab, _granted_from=x, label=f"{ab.get('label', '')} ({x.name})")
            prev = ab.get("only_if")

            def _ok(g, ctl, _x=x, _p=perm, _prev=prev, _pred=pred):
                return _pred(g, _p, _x) and any(_x in pl.exile for pl in g.players) and (
                    _prev is None or _prev(g, ctl))
            na["only_if"] = _ok
            if once:
                na["once_turn"] = True
            extra.append(na)
    c.activated_abilities = tuple(base) + tuple(extra)


def _wire_granted(card, pred, once):
    _etb(card, lambda game, ctrl, perm: _sync_granted(game, perm, pred, once))
    _trig(card, "upkeep", lambda game, perm, **kw: _sync_granted(game, perm, pred, once))

    def lv(game, ctrl, perm):
        perm.card.activated_abilities = tuple(a for a in (perm.card.activated_abilities or ())
                                              if a.get("_granted_from") is None)
    _leave(card, lv)


def _caged(game, perm, x):
    if _xctr(x).get("cage", 0) <= 0:
        return False
    holder = next((p for p in game.players if x in p.exile), None)
    return _owner(game, x, holder) is perm.controller


def _brained(game, perm, x):
    return _xctr(x).get("brain", 0) > 0


@line("when ~ enters, you may exile an artifact or creature card from your hand or graveyard and put a cage counter on it.")
def _mairsil_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [("cementerio", c) for c in ctrl.graveyard if {"artifact", "creature"} & c.types] + \
               [("mano", c) for c in ctrl.hand if {"artifact", "creature"} & c.types]
        pool.sort(key=lambda zc: (bool(zc[1].activated_abilities), zc[0] == "cementerio"), reverse=True)
        if not _hu(game, ctrl):
            pool = [zc for zc in pool if zc[1].activated_abilities and zc[0] == "cementerio"]

        def go(zc):
            z, c = zc
            if z == "mano" and c in ctrl.hand:
                ctrl.hand.remove(c)
                ctrl.exile.append(c)
                game.note_hand_exiled(ctrl, [c])
            elif z == "cementerio" and c in ctrl.graveyard:
                game.leave_graveyard(ctrl, c, "exile")
            else:
                return
            _xctr(c)["cage"] = _xctr(c).get("cage", 0) + 1
            game.log(f"{c.name} queda exiliada con un contador de jaula")
            for pm in ctrl.battlefield:
                if getattr(pm.card, "_grants_caged", False):
                    _sync_granted(game, pm, _caged, True)
        _choose(game, ctrl, "¿Exiliar una carta de artefacto o criatura con un contador de jaula?",
                [(f"{c.name} ({z})", (z, c)) for z, c in pool], go, allow_none=True)
    _etb(card, etb)


@line("~ has all activated abilities of all cards you own in exile with cage counters on them. you may activate each of "
      "those abilities only once each turn.")
def _mairsil_grant(card, data, text, m):
    card._grants_caged = True
    _wire_granted(card, _caged, True)


@line("~ has all activated abilities of all cards in exile with brain counters on them.")
def _rex_grant(card, data, text, m):
    card._grants_brain = True
    _wire_granted(card, _brained, False)
    # su habilidad "Exile it with a brain counter on it": marcar la carta exiliada
    for ab in (card.activated_abilities or ()):
        if "brain counter" in str(ab.get("label", "")).lower() or "exile it" in str(ab.get("label", "")).lower():
            prev = ab.get("effect")
            if prev is None:
                continue

            def eff(game, ctrl, perm, targets, _prev=prev):
                before = {id(x) for p in game.players for x in p.exile}
                _prev(game, ctrl, perm, targets)
                for p in game.players:
                    for x in p.exile:
                        if id(x) not in before and x.is_creature():
                            _xctr(x)["brain"] = _xctr(x).get("brain", 0) + 1
                _sync_granted(game, perm, _brained, False)
            ab["effect"] = eff


@line("{x}, remove x +1/+1 counters from ~: choose one — • put x +1/+1 counters on target creature. x can't be 0. • ~ "
      "deals x damage to any target. x can't be 0. • create an x/x green elemental creature token. x can't be 0.")
def _marath(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        x = max(0, getattr(game, "_ability_x", 0) or 0)
        if x <= 0:
            return

        def m_ctr():
            _tgt(game, ctrl, _good_creatures(ctrl) + _bad_creatures(game, ctrl), f"{x} contadores +1/+1 en una criatura",
                 lambda pm: game.add_counters(pm, "+1/+1", x))

        def m_dmg():
            if D._human_any_target(game, ctrl, f"{perm.name} hace {x} de daño a…",
                                   lambda t: game.deal_damage(perm, t, x), perms=True):
                return
            kill = [pm for pm in _bad_creatures(game, ctrl) if pm.toughness - pm.damage <= x]
            if kill:
                game.deal_damage(perm, kill[0], x)
            else:
                D._pick_opponent(game, ctrl, lambda o: game.deal_damage(perm, o, x))

        def m_tok():
            cards.make_token(game, ctrl, "Elemental", x, x, subtypes=("Elemental",), colors=("G",))
        modes = [("Poner X contadores +1/+1 en una criatura", m_ctr), ("X de daño a cualquier objetivo", m_dmg),
                 ("Crear un Elemental X/X", m_tok)]
        if not _hu(game, ctrl):
            kill = [pm for pm in _bad_creatures(game, ctrl) if pm.toughness - pm.damage <= x]
            modes = [modes[1]] if kill else [modes[2]]
        _choose(game, ctrl, f"{perm.name}: elegí un modo (X={x})", modes, lambda f: f())
    _ab(card, cost=Cost(0, ()), x_cost=True, x_rm_self="+1/+1", label="Marath: X counters / X damage / X/X token.",
        effect=eff, ai_if=lambda game, perm: perm.counters.get("+1/+1", 0) >= 3)


@line("whenever a creature you control with a +1/+1 counter on it dies, return that card to the battlefield under your "
      "control at the beginning of the next end step.")
def _marchesa(card, data, text, m):
    def tr(game, perm, subject=None, self_death=False, **kw):
        dead = perm if self_death else subject
        if dead is None or dead.controller is not perm.controller or dead.counters.get("+1/+1", 0) <= 0 \
                or dead.is_token:
            return
        c = getattr(dead.card, "_real", None) or dead.card
        ctrl = perm.controller

        def back(g, _c=c):
            owner = next((p for p in g.players if _c in p.graveyard), None)
            if owner is not None:
                _reanimate(g, ctrl, owner, _c)
        game.delayed_end.append(back)
    _trig(card, "death", tr)


@line("whenever a creature an opponent controls dies, exile it with a hit counter on it.")
def _mari(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.controller is perm.controller or subject.is_token \
                or subject.controller not in game.opponents(perm.controller):
            return
        c = getattr(subject.card, "_real", None) or subject.card
        owner = next((p for p in game.players if c in p.graveyard), None)
        if owner is None:
            return
        game.leave_graveyard(owner, c, "exile")
        _xctr(c)["hit"] = _xctr(c).get("hit", 0) + 1
        game.log(f"{c.name} se exilia con un contador de golpe ({perm.name})")
    _trig(card, "death", tr)

    # su otra habilidad otorgada (Assassins, Mercenaries y Rogues): al hacer daño de combate a un
    # jugador, podés quitar un contador de golpe de una carta suya en el exilio: robás y 2 Tesoros
    def tr2(game, perm, source=None, defender=None, **kw):
        if source is None or source.controller is not perm.controller or not isinstance(defender, Player):
            return
        if not any(source.has_subtype(s) for s in ("assassin", "mercenary", "rogue")):
            return
        hits = [x for x in defender.exile if _xctr(x).get("hit", 0) > 0]
        if not hits:
            return
        ctrl = perm.controller

        def go():
            x = hits[0]
            if _xctr(x).get("hit", 0) > 0:
                _xctr(x)["hit"] -= 1
                ctrl.draw(1, game)
                for _ in range(2):
                    cards.make_resource_token(game, ctrl, "Treasure")
        _may(game, ctrl, f"¿Quitar un contador de golpe de {hits[0].name} para robar y crear 2 Tesoros?", go)
    _trig(card, "any_cdmg_player", tr2)


@line("you may have this land enter tapped. if you do, you get two rad counters.")
def _mariposa(card, data, text, m):
    def etb(game, ctrl, perm):
        def go():
            perm.tapped = True
            ctrl.rad += 2
        _may(game, ctrl, f"¿{perm.name} entra girada (y recibís 2 contadores rad)?", go, auto=False)
    _etb(card, etb)


@line("at the beginning of your end step, put a bounty counter on target creature an opponent controls. for as long as "
      "that creature has a bounty counter on it, it has \"when this creature dies, each opponent draws a card and gains "
      "2 life.\"")
def _mathas(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller

        def go(pm):
            game.add_counters(pm, "bounty", 1)
            if getattr(pm, "_bounty_grant", False):
                return
            pm._bounty_grant = True

            def on_death(g, _pm=pm, **k):
                d = k.get("perm")
                if d is not _pm or d.counters.get("bounty", 0) <= 0:
                    return
                for o in g.opponents(d.controller):
                    o.draw(1, g)
                    g.gain_life(o, 2)
            game.temp_triggers.append({"event": "death", "fn": on_death, "owner": pm.controller, "until": "forever",
                                       "turn": game.turn, "label": "bounty"})
        cands = sorted(_bad_creatures(game, ctrl), key=lambda pm: (pm.counters.get("bounty", 0) > 0, -pm.power))
        _tgt(game, ctrl, cands, "Contador de recompensa en una criatura rival", go)
    _trig(card, "end_step", tr)


@line("at the beginning of combat on your turn, put your choice of a +1/+1, first strike, vigilance, or menace counter on "
      "me.")
def _me_combat(card, data, text, m):
    _trig(card, "begin_combat", lambda game, perm, **kw: _put_kw_choice(
        game, perm.controller, perm, ["first_strike", "menace", "+1/+1", "vigilance"], f"Contador para {perm.name}"))


def _keep_counters(card):
    """'Counters remain on ~ as it moves to any zone other than a player's hand or library.'"""
    # los contadores viajan con la carta (`_kept_ctrs`) por cualquier zona; el motor los borra
    # cuando la carta entra a una mano o a una biblioteca (también en el camino cementerio ->
    # mano -> campo), así que al volver al campo solo quedan si nunca pasó por ahí
    def lv(game, ctrl, perm):
        real = getattr(perm.card, "_real", None) or perm.card
        kind = next((d["kind"] for d in reversed(game.departures) if d["uid"] == perm.uid), None)
        if perm.is_token or kind in ("bounced", "library"):
            real.__dict__.pop("_kept_ctrs", None)
        else:
            real.__dict__["_kept_ctrs"] = {k: v for k, v in perm.counters.items() if v > 0}

    def back(game, perm):
        kept = perm.card.__dict__.pop("_kept_ctrs", None)
        return dict(kept) if kept else None
    _leave(card, lv)
    card.enter_counters_self = back


@pattern(r"counters remain on (?:~|me) as it moves to any zone other than a player's hand or library\.")
def _counters_remain(card, data, text, m):
    _keep_counters(card)


@line("you may cast this card from your graveyard by discarding two cards in addition to paying its other costs.")
def _me_gy_cast(card, data, text, m):
    card.gy_play = {"mode": "gy_cast", "cost": card.cost, "after": "graveyard", "cast": True, "discard": "any",
                    "discard_n": 2}


@line("whenever you cast an instant or sorcery spell with mana value greater than the number of experience counters you "
      "have, you get an experience counter.")
def _mizzix(card, data, text, m):
    def tr(game, perm, card=None, **kw):
        ctrl = perm.controller
        if card is not None and {"instant", "sorcery"} & card.types and _cmc(card) > ctrl.experience:
            ctrl.experience += 1
    _trig(card, "cast", tr)


@line("when ~ enters, create a colorless book equipment artifact token named wasteland survival guide with \"equipped "
      "creature gets +1/+1 for each quest counter among permanents you control\" and equip {1}.")
def _moira_brown_etb(card, data, text, m):
    def extra(base):
        base.static_mod = (lambda src, tgt: ((lambda q: (q, q))(sum(pm.counters.get("quest", 0)
                                                                     for pm in src.controller.battlefield)))
                           if tgt is getattr(src, "enchanting", None) else (0, 0))

    def etb(game, ctrl, perm):
        D._tok_from_text(game, ctrl, "Wasteland Survival Guide", "Artifact — Book Equipment",
                         "Equip {1}", extra=extra)
    _etb(card, etb)


@line("whenever you attack, put a quest counter on target nonland permanent you control.")
def _moira_quest(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        cands = sorted([pm for pm in ctrl.battlefield if not pm.card.is_land()],
                       key=lambda pm: (pm is perm, "equipment" in {s.lower() for s in pm.card.subtypes}), reverse=True)
        _tgt(game, ctrl, cands, "Contador de misión en un permanente no tierra tuyo",
             lambda pm: game.add_counters(pm, "quest", 1))
    _trig(card, "you_attack", tr)


@pattern(r"(?:this creature|~) gets \+1/\+1 for each poison counter your opponents have\.")
def _poison_anthem_self(card, data, text, m):
    def sm(src, tgt):
        if tgt is not src or src.game is None:
            return (0, 0)
        k = sum(o.poison for o in src.game.opponents(src.controller))
        return (k, k)
    _static(card, sm)


def _etb_counter_spell(game, ctrl, perm, pred=None, why=""):
    cands = [o for o in reversed(game.stack) if o.kind == "spell" and (pred is None or pred(o))]
    cands.sort(key=lambda o: o.controller is ctrl)
    if not _hu(game, ctrl):
        cands = [o for o in cands if o.controller is not ctrl]
    _choose(game, ctrl, f"{perm.name}: contrarrestá un hechizo", [(getattr(o.source, "name", "?"), o) for o in cands],
            lambda o: _counter_obj(game, o, why))


@line("when this creature enters, counter target spell.")
def _mystic_snake(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _etb_counter_spell(game, ctrl, perm))
    card.etb_counter_spell = True
    card.tags = set(card.tags) | {"counter"}


@line("as this creature enters, roll x d6. it enters with a number of +1/+1 counters on it equal to the total of those "
      "results.")
def _neverwinter_hydra(card, data, text, m):
    def n(game, pm):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        tot = 0
        for _ in range(x):
            r = game.rng.randint(1, 6)
            tot += r
            game.emit("die_roll", player=pm.controller, value=r)
        game.log(f"{pm.name}: tira {x}d6 = {tot}")
        return tot
    card.etb_counters = dict(card.etb_counters or {})
    card.etb_counters["+1/+1"] = n


@line("whenever a creature you control explores a land card, you may put a land card from your hand onto the battlefield "
      "tapped.")
def _nicanzil_land(card, data, text, m):
    def tr(game, perm, player=None, card=None, **kw):
        ctrl = perm.controller
        if player is not ctrl or card is None or not card.is_land():
            return
        lands = [c for c in ctrl.hand if c.is_land()]

        def go(c):
            if c in ctrl.hand:
                ctrl.hand.remove(c)
                pm = game.move_to_battlefield(c, ctrl)
                if pm is not None:
                    pm.tapped = True
        _choose(game, ctrl, "¿Poner una tierra de tu mano en el campo girada?", [(c.name, c) for c in lands], go,
                allow_none=True)
    _trig(card, "explored", tr)


@line("whenever a creature you control explores a nonland card, put a +1/+1 counter on ~.")
def _nicanzil_grow(card, data, text, m):
    def tr(game, perm, player=None, card=None, **kw):
        if player is perm.controller and card is not None and not card.is_land() and _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "explored", tr)


@line("this creature can't be blocked as long as defending player has a rad counter.")
def _nightkin(card, data, text, m):
    def cond(pm):
        d = _defending(pm.attacking) if pm.attacking is not None else None
        return d is not None and d.rad > 0
    card.cond_keywords = tuple(getattr(card, "cond_keywords", None) or ()) + (("unblockable", cond),)


@line("whenever a card is put into an opponent's graveyard from anywhere, if this card is suspended, you may remove a "
      "time counter from this card.")
def _nihilith(card, data, text, m):
    def tr(game, entry, player=None, **kw):
        owner = entry["player"]
        if player is None or player is owner or player not in game.opponents(owner):
            return
        _may(game, owner, f"¿Quitar un contador de tiempo de {entry['card'].name}?",
             lambda: game.remove_time_counters(entry, 1, by=owner))
    card.susp_triggers = dict(getattr(card, "susp_triggers", None) or {}, to_graveyard=tr)


@line("when you cycle this card, counter target activated or triggered ability you don't control.")
def _nimble_obstructionist(card, data, text, m):
    def ct(game, p):
        cands = [o for o in reversed(game.stack) if o.kind != "spell" and o.controller is not p]
        _choose(game, p, "Contrarrestá una habilidad que no controlás",
                [(getattr(getattr(o, "source", None), "name", "?"), o) for o in cands], lambda o: _counter_obj(game, o))
    card.cycle_trigger = ct


@line("whenever one or more creatures an opponent controls deal combat damage to you, that opponent gets a poison counter.")
def _norns_decree_poison(card, data, text, m):
    def tr(game, perm, source=None, defender=None, **kw):
        ctrl = perm.controller
        if source is None or defender is not ctrl or source.controller not in game.opponents(ctrl):
            return
        lc = getattr(source, "_last_cdmg", None)
        key = (lc[0] if lc else game.turn, source.controller.name)
        seen = perm.__dict__.setdefault("_nd_seen", set())
        if key in seen:
            return
        seen.add(key)
        source.controller.poison += 1
    _trig(card, "any_cdmg_player", tr)


@line("whenever a player attacks, if one or more players being attacked are poisoned, the attacking player draws a card.")
def _norns_decree_draw(card, data, text, m):
    def tr(game, perm, attacker=None, defender=None, **kw):
        if attacker is None:
            return
        decl = tuple(sorted(pm.uid for pm in attacker.battlefield if pm.attacking is not None))
        key = (game.turn, attacker.name, decl)
        if getattr(perm, "_nd_atk", None) == key:
            return
        perm._nd_atk = key
        attacked = {_defending(pm.attacking) for pm in attacker.battlefield if pm.attacking is not None}
        if any(p is not None and p.poison > 0 for p in attacked):
            attacker.draw(1, game)
    _trig(card, "player_attacks", tr)


@line("each creature gets twice -x/-x until end of turn. each player gets x rad counters.")
def _nuclear_fallout(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        for p in game.players:
            for pm in p.creatures():
                pm.temp_pt[0] -= 2 * x
                pm.temp_pt[1] -= 2 * x
        for p in game.players:
            if not p.lost:
                p.rad += x
        game.sba()
    card.on_cast_resolve = eff
    card.x_spell = True
    card.tags = set(card.tags) | {"wipe"}


@line("whenever equipped creature attacks, until the end of defending player's next turn, that player gets two rad "
      "counters whenever they cast a spell.")
def _nuka_nuke(card, data, text, m):
    def tr(game, src, defender=None, **kw):
        dp = _defending(defender)
        if dp is None:
            return

        def on_cast(g, caster=None, **k):
            if caster is dp:
                dp.rad += 2
        game.temp_triggers.append({"event": "any_cast", "fn": on_cast, "owner": src.controller, "until": "end_next",
                                   "until_player": dp, "turn": game.turn, "label": "Nuka-Nuke"})
    _trig(card, "attacks", tr)


@line("at the beginning of combat on your turn, you may pay {x}{x}. when you do, distribute x +1/+1 counters among any "
      "number of target elves.")
def _numa(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        hi = ctrl.available_mana() // 2
        if hi <= 0:
            return
        elves = [pm for p in game.players for pm in p.creatures() if pm.has_subtype("elf")]
        elves.sort(key=lambda pm: (pm.controller is ctrl, pm.power), reverse=True)

        def go(x):
            if x <= 0 or not ctrl.can_pay(Cost(2 * x, ())):
                return
            ctrl.pay(Cost(2 * x, ()))
            _distribute(game, ctrl, x, elves, "Repartí contadores +1/+1 entre Elfos", bot_spread=True)
        if not elves:
            return
        _amount(game, ctrl, "Elegí X (pagás {X}{X})", hi, go, bot=hi if game.ap() is ctrl else 0)
    _trig(card, "begin_combat", tr)


@line("{t}, remove a counter from a nonland permanent you control: draw a card.")
def _oaka(card, data, text, m):
    _ab(card, cost=Cost(0, ()), tap=True, extra_cost=[("rm_counter_any", None, 1)], label="Draw a card.",
        effect=lambda game, ctrl, perm, targets: ctrl.draw(1, game),
        ai_if=lambda game, perm: any(pm is not perm and not pm.card.is_land() and
                                     any(k in _BAD or k in ("quest", "charge") for k in _kinds(pm))
                                     for pm in perm.controller.battlefield))
    card.tags = set(card.tags) | {"draw"}


@line("each planeswalker you control enters with an additional loyalty counter on it.")
def _oath_of_gideon(card, data, text, m):
    card.enter_counters_other = (lambda game, src, pm, tok: {"loyalty": 1} if "planeswalker" in pm.card.types else None)


@line("when this creature dies, if it had one or more -1/-1 counters on it, its owner draws that many cards and each other "
      "player loses that much life.")
def _oft_nabbed_goat(card, data, text, m):
    def tr(game, perm, self_death=False, **kw):
        if not self_death:
            return
        n = perm.counters.get("-1/-1", 0)
        if n <= 0:
            return
        owner = _owner(game, perm.card, perm.controller)
        owner.draw(n, game)
        for p in game.players:
            if p is not owner and not p.lost:
                p.life -= n
    _trig(card, "death", tr)


@line("whenever you put one or more +1/+1 counters on another colorless creature, you may put a +1/+1 counter on ~.")
def _omarthis_grow(card, data, text, m):
    def tr(game, perm, subject=None, kind=None, n=0, by=None, **kw):
        if kind != "+1/+1" or n <= 0 or by is not perm.controller or subject is None or subject is perm \
                or not subject.is_creature() or _obj_colors(subject.card):
            return
        _may(game, perm.controller, f"¿Poner un contador +1/+1 en {perm.name}?",
             lambda: game.add_counters(perm, "+1/+1", 1) if _on(perm) else None)
    _trig(card, "counters_put", tr)


@line("when ~ dies, manifest a number of cards from the top of your library equal to the number of counters on it.")
def _omarthis_death(card, data, text, m):
    def tr(game, perm, self_death=False, **kw):
        if self_death and _ctr_total(perm):
            game.manifest(perm.controller, _ctr_total(perm))
    _trig(card, "death", tr)


@line("each land with an everything counter on it is every land type in addition to its other types.")
def _omo_lands(card, data, text, m):
    card.everything_lands = True


@line("each nonland creature with an everything counter on it is every creature type.")
def _omo_creatures(card, data, text, m):
    card.everything_creatures = True


@pattern(r"each other (?!non)(\w+) creature you control enters with an additional \+1/\+1 counter on it\.")
def _tribal_enter_bonus(card, data, text, m):
    sub = m.group(1)
    card.enter_counters_other = (lambda game, src, pm, tok, _s=sub: {"+1/+1": 1}
                                 if pm.is_creature() and pm.has_subtype(_s) else None)


@line("whenever a creature you control with a +1/+1 counter on it deals combat damage to a player, that player discards "
      "a card.")
def _oonas_blackguard(card, data, text, m):
    def tr(game, perm, source=None, defender=None, **kw):
        if source is None or source.controller is not perm.controller or source.counters.get("+1/+1", 0) <= 0:
            return
        if isinstance(defender, Player) and defender.hand:
            D._human_or_auto_discard(game, defender, 1)
    _trig(card, "any_cdmg_player", tr)


@line("whenever ~ attacks, exile the top card of each player's library and put a fetch counter on each of them. put a +1/+1 "
      "counter on ~ for each noncreature card exiled this way.")
def _pako(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        n = 0
        for p in [p for p in game.players if not p.lost]:
            if not p.library:
                continue
            c = p.library.pop()
            p.exile.append(c)
            _xctr(c)["fetch"] = _xctr(c).get("fetch", 0) + 1
            c._exile_owner = p
            c._fetch_by = ctrl
            ctrl.__dict__.setdefault("_fetch_cards", []).append(c)
            game.log(f"{perm.name} exilia {c.name} de la biblioteca de {p.name} (contador fetch)")
            if not c.is_creature():
                n += 1
        if n and _on(perm):
            game.add_counters(perm, "+1/+1", n)
        _sync_fetch_play(game, ctrl)
    _trig(card, "attacks", tr)


@line("whenever you copy a spell, up to one target opponent may also copy that spell. they may choose new targets for "
      "that copy.")
def _parnesse_copy(card, data, text, m):
    def tr(game, perm, player=None, obj=None, **kw):
        ctrl = perm.controller
        if player is not ctrl or obj is None or obj not in game.stack:
            return
        if not _hu(game, ctrl):
            return                       # bot: no le regala copias a un rival

        def give(o):
            _may(game, o, f"¿Copiar {getattr(obj.source, 'name', '?')}?",
                 lambda: game.copy_spell_on_stack(obj, controller=o) if obj in game.stack else None,
                 auto=lambda: "removal" in (getattr(obj.source, "tags", ()) or ()))
        _choose(game, ctrl, "¿Qué rival también copia el hechizo?", [(o.name, o) for o in game.opponents(ctrl)], give,
                allow_none=True)
    _trig(card, "spell_copied", tr)


@line("when ~ enters, put a shield counter on target creature.")
def _perrie_shield(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _tgt(game, ctrl, _good_creatures(ctrl) + _bad_creatures(game, ctrl),
                                             "Contador escudo en una criatura",
                                             lambda pm: game.add_counters(pm, "shield", 1)))


@line("whenever ~ attacks, target creature you control gains trample and gets +x/+x until end of turn, where x is the "
      "number of different kinds of counters among permanents you control.")
def _perrie_attack(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        x = len({k for pm in ctrl.battlefield for k in _kinds(pm)})
        cands = sorted(ctrl.creatures(), key=lambda pm: (pm.attacking is not None, pm.power), reverse=True)

        def go(pm):
            pm.temp_keywords.add("trample")
            pm.temp_pt[0] += x
            pm.temp_pt[1] += x
        _tgt(game, ctrl, cands, f"+{x}/+{x} y arrollar a una criatura tuya", go)
    _trig(card, "attacks", tr)


@line("at the beginning of each opponent's upkeep, they lose 1 life and you put a -1/-1 counter on up to one target "
      "creature they control.")
def _persistent_constrictor(card, data, text, m):
    def tr(game, perm, active=None, **kw):
        ctrl = perm.controller
        if active is None or active not in game.opponents(ctrl):
            return
        active.life -= 1
        cands = sorted(active.creatures(), key=lambda pm: (pm.toughness - pm.damage > 1, -pm.power))
        _tgt(game, ctrl, cands, "Contador -1/-1 en una criatura suya", lambda pm: game.add_counters(pm, "-1/-1", 1),
             allow_none=True)
    _trig(card, "each_upkeep", tr)


@line("each opponent gets a poison counter. then each creature your opponents control gets -1/-1 until end of turn for "
      "each poison counter its controller has.")
def _phyresis_outbreak(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        for o in game.opponents(ctrl):
            o.poison += 1
        for o in game.opponents(ctrl):
            for pm in o.creatures():
                pm.temp_pt[0] -= o.poison
                pm.temp_pt[1] -= o.poison
        game.sba()
    card.on_cast_resolve = eff
    card.tags = set(card.tags) | {"wipe"}


@line("corrupted — whenever this artifact becomes tapped, each opponent who has three or more poison counters loses 1 "
      "life.")
def _phyrexian_atlas(card, data, text, m):
    def tr(game, perm, **kw):
        for o in _corrupted_opps(game, perm.controller):
            o.life -= 1
    _trig(card, "becomes_tapped", tr)


@line("at the beginning of each end step, put x +1/+1 counters on each creature you control, where x is the number of "
      "creatures that died under your control this turn.")
def _priest_crossing(card, data, text, m):
    def tr(game, perm, **kw):
        x = _died_under(game, perm.controller)
        if x > 0:
            for pm in perm.controller.creatures():
                game.add_counters(pm, "+1/+1", x)
    _trig(card, "each_end_step", tr)


@line("whenever one or more creatures you control with base power 0 deal combat damage to a player, create a 0/0 green and "
      "blue fractal creature token. put a number of +1/+1 counters on it equal to the damage dealt.")
def _primo_fractal(card, data, text, m):
    def tr(game, perm, source=None, **kw):
        r = _cdmg_batch(game, perm, source, lambda x: x._base_pt()[0] == 0)
        if r is None:
            return
        _who, dmg = r
        cards.make_token(game, perm.controller, "Fractal", 0, 0, subtypes=("Fractal",), colors=("G", "U"),
                         counters=dmg)
        game.sba()
    _trig(card, "any_cdmg_player", tr)


@line("whenever you gain life, put that many ribbon counters on this creature. then if there are three or more ribbon "
      "counters on this creature, remove those counters and untap it.")
def _prize_pig(card, data, text, m):
    def tr(game, perm, amount=0, **kw):
        if amount <= 0 or not _on(perm):
            return
        game.add_counters(perm, "ribbon", amount)
        if perm.counters.get("ribbon", 0) >= 3:
            perm.counters["ribbon"] = 0
            perm.tapped = False
    _trig(card, "gain_life", tr)


@line("whenever you sacrifice another creature, exile it. if that creature was a token, put a +1/+1 counter on this "
      "creature.")
def _geistcatcher_sac(card, data, text, m):
    def tr(game, perm, player=None, subject=None, **kw):
        if player is not perm.controller or subject is None or subject is perm or not subject.card.is_creature():
            return
        if subject.is_token:
            if _on(perm):
                game.add_counters(perm, "+1/+1", 1)
            return
        c = getattr(subject.card, "_real", None) or subject.card
        owner = next((p for p in game.players if c in p.graveyard), None)
        if owner is None:
            return
        game.leave_graveyard(owner, c, "exile")
        if _on(perm):
            perm.__dict__.setdefault("_held_until_leave", []).append((c, owner))
    _trig(card, "sacrificed", tr)


@line("when this creature leaves the battlefield, return each card exiled with it to the battlefield under your control.")
def _geistcatcher_leave(card, data, text, m):
    def lv(game, ctrl, perm):
        for c, owner in list(perm.__dict__.pop("_held_until_leave", None) or []):
            if c in owner.exile:
                owner.exile.remove(c)
                game.move_to_battlefield(c, ctrl)
    _leave(card, lv)


@line("whenever a creature you control with a counter on it dies, you may return another target permanent card with mana "
      "value less than or equal to the number of counters on that creature from your graveyard to your hand. do this only "
      "once each turn.")
def _pucas_covenant(card, data, text, m):
    def tr(game, perm, subject=None, self_death=False, **kw):
        dead = perm if self_death else subject
        if dead is None or dead.controller is not perm.controller or not _ctr_total(dead):
            return
        if getattr(perm, "_puca_turn", None) == game.turn:
            return
        ctrl = perm.controller
        n = _ctr_total(dead)
        me_card = getattr(dead.card, "_real", None) or dead.card
        pool = sorted([c for c in ctrl.graveyard if c is not me_card and D._is_permanent_card(c) and _cmc(c) <= n],
                      key=lambda c: (-_cmc(c), c.is_land()))

        def go(oc):
            c = oc[1]
            if c in ctrl.graveyard:
                perm._puca_turn = game.turn
                ctrl.graveyard.remove(c)
                ctrl.hand.append(c)
                game.emit("leaves_graveyard", player=ctrl, card=c)
        if pool:
            D._choose_gy_card(game, ctrl, [(ctrl, c) for c in pool], "¿Devolver una carta de permanente a la mano?",
                              go, allow_none=True)
    _trig(card, "death", tr)


@line("whenever this creature attacks while you don't control another dinosaur, put a stun counter on it.")
def _pugnacious(card, data, text, m):
    def tr(game, perm, **kw):
        if not any(pm is not perm and pm.has_subtype("dinosaur") for pm in perm.controller.battlefield) and _on(perm):
            game.add_counters(perm, "stun", 1)
    _trig(card, "attacks", tr)


@line("whenever you cast a spell, put a +1/+1 counter on ~ for each of that spell's colors.")
def _ramos(card, data, text, m):
    def tr(game, perm, card=None, **kw):
        k = len(_obj_colors(card)) if card is not None else 0
        if k and _on(perm):
            game.add_counters(perm, "+1/+1", k)
    _trig(card, "cast", tr)


@line("at the beginning of your upkeep, you get an amount of {e} equal to this creature's power. then you may pay one or "
      "more {e}. if you do, put that many +1/+1 counters on this creature.")
def _rampaging_aetherhood(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        ctrl.energy += max(0, perm.power)

        def go(k):
            if k > 0 and ctrl.energy >= k and _on(perm):
                ctrl.energy -= k
                game.add_counters(perm, "+1/+1", k)
        _amount(game, ctrl, f"¿Cuánta energía pagás por contadores en {perm.name}?", ctrl.energy, go)
    _trig(card, "upkeep", tr)


@line("double all damage that creatures you control with counters on them would deal.")
def _raphael(card, data, text, m):
    card.dmg_double_if = (lambda src_pm, source: isinstance(source, Permanent) and source.controller is src_pm.controller
                          and source.is_creature() and _ctr_total(source) > 0)


@line("if a creature an opponent controls would die, instead exile it and put a number of +1/+1 counters equal to that "
      "creature's power on this creature.")
def _ravenous_slime(card, data, text, m):
    card.die_exile = "opp"

    def fx(game, src, dying, c):
        if _on(src) and dying.power > 0:
            game.add_counters(src, "+1/+1", dying.power)
    card.die_exile_fx = fx


@line("if a nontoken creature would die, exile that card with a blood counter on it instead.")
def _rayami_exile(card, data, text, m):
    card.die_exile = "all"
    card.die_exile_if = lambda pm: not pm.is_token
    card.die_exile_fx = lambda game, src, dying, c: _xctr(c).__setitem__("blood", _xctr(c).get("blood", 0) + 1)


_RAYAMI_KW = ("flying", "first_strike", "double_strike", "deathtouch", "haste", "hexproof", "indestructible", "lifelink",
              "menace", "reach", "trample", "vigilance")


@line("as long as an exiled creature card with a blood counter on it has flying, ~ has flying. the same is true for first "
      "strike, double strike, deathtouch, haste, hexproof, indestructible, lifelink, menace, protection, reach, "
      "trample, and vigilance.")
def _rayami_kws(card, data, text, m):
    def _blooded(g):
        return [x for p in g.players for x in list(p.exile) + list(p.impulse) + list(p.exile_play)
                if x.is_creature() and _xctr(x).get("blood", 0) > 0]

    def mk(k):
        return lambda pm: pm.game is not None and any(k in (x.keywords or ()) for x in _blooded(pm.game))
    card.cond_keywords = tuple(getattr(card, "cond_keywords", None) or ()) + tuple((k, mk(k)) for k in _RAYAMI_KW)

    # "the same is true for … protection": cada cualidad de protección de esas cartas (dinámico)
    def prot(g, pm, _prev=getattr(card, "dyn_prot", None)):
        q = set(_prev(g, pm) or ()) if _prev is not None else set()
        for x in _blooded(g):
            q |= set(getattr(x, "prot_from", ()) or ())
        return q
    card.dyn_prot = prot


@line("whenever one or more time counters are removed from this enchantment, scry 1 and you gain 1 life. then if this "
      "enchantment has no time counters on it, exile it. when you do, take an extra turn after this one.")
def _regenerations_restored(card, data, text, m):
    scry1 = D._scry_surveil_effect(1, False)

    def tr(game, perm, **kw):
        ctrl = perm.controller
        scry1(game, ctrl)
        game.gain_life(ctrl, 1)
        if perm.counters.get("time", 0) <= 0 and _on(perm):
            if game.exile_permanent(perm, "Regenerations Restored"):
                game.extra_turns.append(ctrl)
                game.log(f"{ctrl.name} tomará un turno extra")
    _trig(card, "time_removed", tr)


@line("whenever a creature you control dies or is put into the command zone, if it had one or more +1/+1 counters on it, "
      "you may put that many +1/+1 counters on target creature.")
def _reyhan(card, data, text, m):
    def tr(game, perm, subject=None, self_death=False, **kw):
        dead = perm if self_death else subject
        if dead is None or dead.controller is not perm.controller:
            return
        n = dead.counters.get("+1/+1", 0)
        if n <= 0:
            return
        ctrl = perm.controller
        cands = [pm for pm in _good_creatures(ctrl) if pm is not dead] + _bad_creatures(game, ctrl)
        _tgt(game, ctrl, cands, f"¿{n} contadores +1/+1 en una criatura?", lambda pm: game.add_counters(pm, "+1/+1", n),
             allow_none=True)
    _trig(card, "death", tr)


@line("whenever a creature an opponent controls becomes tapped, if it isn't being declared as an attacker, put a +1/+1 "
      "counter on ~.")
def _rhoda(card, data, text, m):
    def tr(game, perm, subject=None, declaring=False, **kw):
        if subject is None or declaring or not subject.is_creature() \
                or subject.controller not in game.opponents(perm.controller):
            return
        if _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "perm_tapped", tr)


@line("whenever you put one or more counters on a creature, until end of turn, that creature can't be blocked by creatures "
      "your opponents control.")
def _rikku(card, data, text, m):
    def tr(game, perm, subject=None, n=0, by=None, **kw):
        if by is perm.controller and n > 0 and subject is not None and subject.is_creature() and _on(subject):
            # solo la pueden bloquear criaturas de quien controla a Rikku (no las de sus rivales)
            subject._unblock_except = (game.turn, perm.controller)
    _trig(card, "counters_put", tr)


@pattern(r"at the beginning of your upkeep, put a \+1/\+1 counter on equipped creature if it's (white|blue|black|red|green)\.")
def _ring_color(card, data, text, m):
    col = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}[m.group(1)]

    def tr(game, perm, **kw):
        h = getattr(perm, "enchanting", None)
        if h is not None and _on(h) and h.is_creature() and col in _obj_colors(h.card):
            game.add_counters(h, "+1/+1", 1)
    _trig(card, "upkeep", tr)


@line("target noncreature artifact you control becomes a 0/0 artifact creature. put four +1/+1 counters on each artifact "
      "that became a creature this way.")
def _rise_and_shine(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        tg = [t for t in (targets or []) if isinstance(t, Permanent) and _on(t) and t.controller is ctrl
              and "artifact" in t.card.types and not t.is_creature()]
        if not tg:
            cands = [pm for pm in ctrl.battlefield if "artifact" in pm.card.types and not pm.is_creature()]
            cands.sort(key=lambda pm: (pm.is_token, -_cmc(pm)))
            tg = cands[:1]
        for pm in tg:
            D._animate(pm, 0, 0)
            if pm.is_creature():
                game.add_counters(pm, "+1/+1", 4)
        game.sba()
    card.on_cast_resolve = eff
    card.target_spec = "ben_artifact"
    card.target_count = 1


@line("meet in reverse — you draw cards from the bottom of your library rather than the top.")
def _river_song_draw(card, data, text, m):
    card.draw_bottom = True


@line("spoilers — whenever an opponent scries, surveils, or searches their library, put a +1/+1 counter on ~. then ~ deals "
      "damage to that player equal to its power.")
def _river_song_spoilers(card, data, text, m):
    def tr(game, perm, player=None, **kw):
        if player is None or player not in game.opponents(perm.controller) or not _on(perm):
            return
        game.add_counters(perm, "+1/+1", 1)
        game.deal_damage(perm, player, max(0, perm.power))
    _trig(card, "any_scry", tr)
    _trig(card, "library_searched", tr)


@line("the last centurion — when you cast this spell from anywhere other than exile, exile it with three time counters on "
      "it. it gains suspend. then investigate.")
def _rory_williams(card, data, text, m):
    me = card

    def ct(game, p):
        if getattr(me, "_cast_zone", None) == "exile":
            return
        obj = next((o for o in game.stack if getattr(o, "source", None) is me and o.kind == "spell"), None)
        if obj is not None:
            game.stack.remove(obj)
            game.suspend_exile(p, me, 3)
        cards.make_resource_token(game, p, "Clue")
    card.cast_trigger = ct


@line("bad wolf — whenever ~ attacks, put a time counter on it for each suspended card you own and each other permanent "
      "you control with a time counter on it.")
def _rose_tyler(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        n = sum(1 for e in game.suspended if e["player"] is ctrl) + \
            sum(1 for pm in ctrl.battlefield if pm is not perm and pm.counters.get("time", 0) > 0)
        if n and _on(perm):
            game.add_counters(perm, "time", n)
    _trig(card, "attacks", tr)


# --------------------------------------------------------------------------- #
# E — Rosie Cotton … Zimone
# --------------------------------------------------------------------------- #

def _face_down(pm):
    return getattr(pm.card, "_fd_kind", None) not in (None, "copy", "bestow") and getattr(pm.card, "_real", None) \
        is not None


@line("when rosie cotton enters, create a food token.")
def _rosie_food(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: cards.make_resource_token(game, ctrl, "Food"))


@line("whenever you create a token, put a +1/+1 counter on target creature you control other than rosie cotton.")
def _rosie_tokens(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or not subject.is_token or subject.controller is not perm.controller or subject is perm:
            return
        ctrl = perm.controller
        _tgt(game, ctrl, _good_creatures(ctrl, lambda pm: pm is not perm), "Contador +1/+1 en otra criatura tuya",
             lambda pm: game.add_counters(pm, "+1/+1", 1))
    _trig(card, "etb", tr)


@line("whenever another permanent you control is turned face up, if it's a creature, put two +1/+1 counters on it.")
def _salt_road(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is not None and subject is not perm and subject.controller is perm.controller \
                and subject.is_creature() and _on(subject):
            game.add_counters(subject, "+1/+1", 2)
    _trig(card, "turned_face_up", tr)


@line("when ~ enters, you may behold a dragon. if you do, create a treasure token.")
def _sarkhan_behold(card, data, text, m):
    def etb(game, ctrl, perm):
        if any(pm.has_subtype("dragon") for pm in ctrl.battlefield) or \
                any("dragon" in {s.lower() for s in c.subtypes} for c in ctrl.hand):
            _may(game, ctrl, "¿Contemplar un Dragón para crear un Tesoro?",
                 lambda: cards.make_resource_token(game, ctrl, "Treasure"))
    _etb(card, etb)


@line("whenever a dragon you control enters, put a +1/+1 counter on ~. until end of turn, ~ becomes a dragon in addition "
      "to his other types and gains flying.")
def _sarkhan_dragon(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.controller is not perm.controller or not subject.has_subtype("dragon") \
                or not _on(perm):
            return
        game.add_counters(perm, "+1/+1", 1)
        perm.temp_subtypes.add("Dragon")
        perm.temp_keywords.add("flying")
    _trig(card, "etb", tr)


@line("exile any number of target creatures and/or planeswalkers you control. at the beginning of the next end step, "
      "return each of them to the battlefield under its owner's control. each of them enters with an additional +1/+1 "
      "counter on it if it's a creature and an additional loyalty counter on it if it's a planeswalker.")
def _semesters_end(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        pool = [pm for pm in ctrl.battlefield if (pm.is_creature() or pm.is_planeswalker()) and not pm.is_token]
        if not _hu(game, ctrl):
            pool = [pm for pm in pool if not ctrl.is_commander(getattr(pm.card, "_real", None) or pm.card)]

        def done(ch):
            held = []
            for pm in ch:
                if not _on(pm):
                    continue
                real = getattr(pm.card, "_real", None) or pm.card
                was_pw = pm.is_planeswalker()
                was_cr = pm.is_creature()
                owner = _owner(game, real, pm.controller)
                if game.exile_permanent(pm, "Semester's End"):
                    held.append((real, owner, was_cr, was_pw))

            def back(g):
                for c, o, cr, pw in held:
                    z = next((p for p in g.players if c in p.exile), None)
                    if z is None:
                        continue
                    z.exile.remove(c)
                    ex = {}
                    if c.is_creature():
                        ex["+1/+1"] = 1
                    if "planeswalker" in c.types:
                        ex["loyalty"] = 1
                    c._enter_extra = ex
                    g.move_to_battlefield(c, o)
            game.delayed_end.append(back)
        _pick_cards(game, ctrl, pool, len(pool), "Exiliá criaturas/planeswalkers tuyos", done,
                    label=lambda pm: D._tgt_label(game, pm))
    card.on_cast_resolve = eff


@line("whenever one or more +1/+1 counters are put on a creature you control, ~ deals that much damage to target opponent.")
def _shalai_hallar(card, data, text, m):
    def tr(game, perm, subject=None, kind=None, n=0, **kw):
        if kind != "+1/+1" or n <= 0 or subject is None or subject.controller is not perm.controller \
                or not subject.is_creature():
            return
        D._pick_opponent(game, perm.controller, lambda o: game.deal_damage(perm, o, n))
    _trig(card, "counters_put", tr)


@line("whenever a hero you control becomes blocked, put a +1/+1 counter on that hero for each creature blocking it.")
def _she_hulk(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or not subject.has_subtype("hero") or not _on(subject):
            return
        k = len(subject.blocked_by or [])
        if k:
            game.add_counters(subject, "+1/+1", k)
    _trig(card, "your_cr_blocked", tr)


@line("whenever a nontoken creature an opponent controls dies, exile it.")
def _shelob_exile(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.is_token or subject.controller not in game.opponents(perm.controller):
            return
        c = getattr(subject.card, "_real", None) or subject.card
        owner = next((p for p in game.players if c in p.graveyard), None)
        if owner is None:
            return
        game.leave_graveyard(owner, c, "exile")
        if _on(perm):
            perm.__dict__.setdefault("_shelob_ex", []).append((c, owner))
    _trig(card, "death", tr)

    # "{X}{1}{B}: Put target creature card with mana value X exiled with Shelob onto the battlefield tapped under your
    # control" (el genérico la dejaba como un registro sin efecto)
    def pool(perm, x=None):
        return [(c, o) for c, o in (perm.__dict__.get("_shelob_ex") or []) if c in o.exile
                and (x is None or _cmc(c) == x)]

    def eff3(game, ctrl, perm, targets):
        x = max(0, getattr(game, "_ability_x", 0) or 0)
        cands = sorted(pool(perm, x), key=lambda co: -(co[0].power + co[0].toughness))

        def go(co):
            c, o = co
            if c in o.exile:
                o.exile.remove(c)
                pm = game.move_to_battlefield(c, ctrl)
                if pm is not None:
                    pm.tapped = True
        _choose(game, ctrl, "Elegí una criatura exiliada con Shelob", [(c.name, (c, o)) for c, o in cands], go)
    abs_ = [a for a in (card.activated_abilities or ()) if not str(a.get("label", "")).startswith(
        "Put target creature card with mana value X exiled")]
    card.activated_abilities = tuple(abs_)
    _ab(card, cost=parse_cost("1B"), x_cost=True, label="Put a creature card with MV X exiled with Shelob onto the "
        "battlefield.", effect=eff3, only_if=lambda game, ctrl: True,
        ai_if=lambda game, perm: any(_cmc(c) <= max(0, perm.controller.available_mana() - 2) for c, o in pool(perm)))


@line("{2}{b}, put a creature card exiled with ~ into its owner's graveyard: put two +1/+1 counters on ~. draw a card.")
def _shelob_feed(card, data, text, m):
    def cost_fn(game, ctrl, perm):
        lst = [(c, o) for c, o in (perm.__dict__.get("_shelob_ex") or []) if c in o.exile]
        if not lst:
            return None
        c, o = min(lst, key=lambda co: _cmc(co[0]))

        def act():
            if c in o.exile:
                o.exile.remove(c)
                o.graveyard.append(c)
                game.emit("to_graveyard", player=o, card=c)
        return act

    def eff(game, ctrl, perm, targets):
        if _on(perm):
            game.add_counters(perm, "+1/+1", 2)
        ctrl.draw(1, game)
    _ab(card, cost=parse_cost("2B"), extra_cost=[("fn", cost_fn, 1)], label="Put two +1/+1 counters on Shelob. Draw "
        "a card.", effect=eff)


@line("temporal foresight — when this creature enters, reveal cards from the top of your library until you reveal a "
      "nonland card with mana value 3 or greater. exile that card with three time counters on it. if it doesn't have "
      "suspend, it gains suspend. put the rest of the revealed cards on the bottom of your library in a random order.")
def _sibylline(card, data, text, m):
    def etb(game, ctrl, perm):
        rest, hit = [], None
        while ctrl.library:
            c = ctrl.library.pop()
            if not c.is_land() and _cmc(c) >= 3:
                hit = c
                break
            rest.append(c)
        game.rng.shuffle(rest)
        for c in rest:
            ctrl.library.insert(0, c)
        if hit is not None:
            game.suspend_exile(ctrl, hit, 3)
    _etb(card, etb)


@line("when ~ dies, put its counters on target creature you control, then shuffle this card into its owner's library.")
def _sin(card, data, text, m):
    def tr(game, perm, self_death=False, **kw):
        if not self_death:
            return
        ctrl = perm.controller
        ctrs = {k: v for k, v in perm.counters.items() if v > 0}
        if ctrs:
            _tgt(game, ctrl, _good_creatures(ctrl), "Poné sus contadores en una criatura tuya",
                 lambda pm: [game.add_counters(pm, k, v) for k, v in ctrs.items()])
        c = getattr(perm.card, "_real", None) or perm.card
        z = next((p for p in game.players if c in p.graveyard), None)
        if z is not None:
            owner = _owner(game, c, z)
            z.graveyard.remove(c)
            game.emit("leaves_graveyard", player=z, card=c)
            owner.library.append(c)
            game.rng.shuffle(owner.library)
    _trig(card, "death", tr)


@line("when this creature enters, put a shield counter on another target creature you control.")
def _singer_swift_rivers(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _tgt(game, ctrl, _good_creatures(ctrl, lambda pm: pm is not perm),
                                             "Contador escudo en otra criatura tuya",
                                             lambda pm: game.add_counters(pm, "shield", 1)))


@line("when this creature dies, you may exile it and put three time counters on it. if you do, exile up to one target "
      "creature and put three time counters on it. each card exiled this way that doesn't have suspend gains suspend.")
def _sinister_concierge(card, data, text, m):
    def tr(game, perm, self_death=False, **kw):
        if not self_death:
            return
        ctrl = perm.controller
        c = getattr(perm.card, "_real", None) or perm.card

        def go():
            z = next((p for p in game.players if c in p.graveyard), None)
            if z is None:
                return
            game.leave_graveyard(z, c, "exile")
            game.suspend_exile(_owner(game, c, z), c, 3)

            def hit(pm):
                if not _on(pm):
                    return
                real = getattr(pm.card, "_real", None) or pm.card
                tok = pm.is_token
                own = _owner(game, real, pm.controller)
                if game.exile_permanent(pm, "Sinister Concierge") and not tok and \
                        any(real in p.exile for p in game.players):
                    game.suspend_exile(own, real, 3)
            _tgt(game, ctrl, _bad_creatures(game, ctrl), "Exiliá hasta una criatura (3 contadores de tiempo)", hit,
                 allow_none=True)
        _may(game, ctrl, f"¿Exiliar {c.name} con 3 contadores de tiempo?", go)
    _trig(card, "death", tr)


@line("psychic abomination — when this creature enters, counter target instant spell, sorcery spell, activated ability, "
      "or triggered ability.")
def _sister_of_silence(card, data, text, m):
    def etb(game, ctrl, perm):
        cands = [o for o in reversed(game.stack) if (o.kind != "spell") or
                 bool({"instant", "sorcery"} & set(getattr(o.source, "types", ())))]
        cands.sort(key=lambda o: o.controller is ctrl)
        if not _hu(game, ctrl):
            cands = [o for o in cands if o.controller is not ctrl]
        _choose(game, ctrl, f"{perm.name}: contrarrestá un hechizo o habilidad",
                [(getattr(getattr(o, "source", None), "name", "?"), o) for o in cands], lambda o: _counter_obj(game, o))
    _etb(card, etb)
    card.etb_counter_spell = True
    card.counter_filter = lambda c: bool({"instant", "sorcery"} & set(c.types))
    card.tags = set(card.tags) | {"counter"}


@line("paradox — whenever you cast a spell from anywhere other than your hand, double the number of +1/+1 counters on "
      "this creature.")
def _sisterhood_karn(card, data, text, m):
    def tr(game, perm, card=None, **kw):
        if card is None or getattr(card, "_cast_from_hand", False) or not _on(perm):
            return
        k = perm.counters.get("+1/+1", 0)
        if k:
            game.add_counters(perm, "+1/+1", k)
    _trig(card, "cast", tr)


@line("whenever this creature deals combat damage to a player, for each kind of counter on target permanent or player, give "
      "that permanent or player another counter of that kind.")
def _skyship_plunderer(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        pk = ("poison", "rad", "energy", "experience")
        opts = []
        for pl in game.players:
            ks = [k for k in pk if getattr(pl, k, 0) > 0]
            if ks:
                good = (pl is ctrl and any(k in ("energy", "experience") for k in ks)) or \
                       (pl is not ctrl and any(k in ("poison", "rad") for k in ks))
                opts.append((good, f"{pl.name}: " + ", ".join(ks), pl))
        for pl in game.players:
            for pm in pl.battlefield:
                ks = _kinds(pm)
                if ks:
                    good = sum((k not in _BAD) == (pm.controller is ctrl) for k in ks) > len(ks) / 2
                    opts.append((good, f"{D._tgt_label(game, pm)}: " + ", ".join(ks), pm))
        opts.sort(key=lambda o: not o[0])
        if not _hu(game, ctrl):
            opts = [o for o in opts if o[0]]

        def go(t):
            if isinstance(t, Player):
                for k in pk:
                    if getattr(t, k, 0) > 0:
                        setattr(t, k, getattr(t, k) + 1)
            elif _on(t):
                for k in _kinds(t):
                    game.add_counters(t, k, 1)
            game.sba()
        _choose(game, ctrl, "Elegí un permanente o jugador", [(lbl, t) for _g, lbl, t in opts], go)
    _trig(card, "combat_damage_to_player", tr)


def _sludge(game, ctrl, perm):
    cands = [pm for pm in _bad_creatures(game, ctrl) if not pm.has_subtype("horror")]
    _tgt(game, ctrl, [pm for pm in cands if pm is not perm], "Contador de limo en otra criatura",
         lambda pm: game.add_counters(pm, "slime", 1), allow_none=True)


@line("whenever this creature enters or attacks, put a slime counter on up to one other target creature.")
def _sludge_monster_put(card, data, text, m):
    _etb(card, _sludge)
    _trig(card, "attacks", lambda game, perm, **kw: _sludge(game, perm.controller, perm))


@line("non-horror creatures with slime counters on them lose all abilities and have base power and toughness 2/2.")
def _sludge_monster_lock(card, data, text, m):
    card.counter_lock = ("slime", "horror", (2, 2))


@line("when ~ enters, create tiny, a legendary 2/2 green dog detective creature token with trample.")
def _sophia_tiny(card, data, text, m):
    def etb(game, ctrl, perm):
        out = D._tok_from_text(game, ctrl, "Tiny", "Legendary Creature — Dog Detective", "Trample", 2, 2,
                               colors=("G",), extra=lambda c: c.keywords.add("trample"))
        if out:
            game.emit("token_created", player=ctrl, n=len(out))
    _etb(card, etb)


@line("{1}, sacrifice an artifact token: put a +1/+1 counter on each dog you control.")
def _sophia_dogs(card, data, text, m):
    def cost_fn(game, ctrl, perm):
        pool = [pm for pm in ctrl.battlefield if pm.is_token and "artifact" in pm.card.types]
        if not pool:
            return None
        v = min(pool, key=lambda pm: (pm.card.produces is not None, pm.is_creature()))
        return lambda: game.to_graveyard(v, "coste: sacrificio")

    def eff(game, ctrl, perm, targets):
        for pm in ctrl.creatures():
            if pm.has_subtype("dog"):
                game.add_counters(pm, "+1/+1", 1)
    _ab(card, cost=Cost(1, ()), extra_cost=[("fn", cost_fn, 1)], label="Put a +1/+1 counter on each Dog you control.",
        effect=eff, ai_if=lambda game, perm: any(pm.is_token and "artifact" in pm.card.types and pm.card.produces is None
                                                 and not pm.card.activated_abilities
                                                 for pm in perm.controller.battlefield))


@line("whenever a creature is exiled from the battlefield, put a +1/+1 counter on this creature.")
def _soulherder(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is not None and subject is not perm and subject.is_creature() and _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "perm_exiled", tr)


@line("creature spells you control with power 5 or greater can't be countered.")
def _spellbreaker(card, data, text, m):
    card.grants_uncounterable = lambda c: c.is_creature() and (c.power or 0) >= 5


@line("whenever one or more cards leave your graveyard, put a +1/+1 counter on this creature, then you may have this "
      "creature become a copy of an artifact or creature card from among those cards until end of turn.")
def _spirit_resilience(card, data, text, m):
    def tr(game, perm, player=None, card=None, cards=None, **kw):
        if player is not perm.controller or not _on(perm):
            return
        key = (game.turn, getattr(game, "_res_seq", 0))
        if getattr(perm, "_sor_batch", None) == key:
            return
        perm._sor_batch = key
        game.add_counters(perm, "+1/+1", 1)
        pool = [c for c in (cards or ([card] if card is not None else [])) if {"artifact", "creature"} & set(c.types)]
        pool.sort(key=lambda c: -((c.power or 0) + (c.toughness or 0)))
        if not _hu(game, perm.controller):
            pool = [c for c in pool if c.is_creature() and (c.power or 0) > perm.card.power]

        def go(c):
            if not _on(perm):
                return
            old = perm.card
            nc = D._b34_copy_into(game, perm, c, perm.controller)

            def rv(g, _p=perm, _nc=nc, _o=old):
                if _p.card is _nc:
                    _p.card = _o
                    g._drop_proxy(_nc)
            game.delayed_end.append(rv)
        _choose(game, perm.controller, "¿Volverse copia de una de esas cartas hasta el fin del turno?",
                [(c.name, c) for c in pool], go, allow_none=True)
    _trig(card, "leaves_graveyard", tr)


@line("when you cast this spell, copy it for each kind of counter among permanents you control. you may choose new "
      "targets for the copies.")
def _storm_of_forms(card, data, text, m):
    me = card

    def ct(game, p):
        k = len({kk for pm in p.battlefield for kk in _kinds(pm)})
        obj = next((o for o in reversed(game.stack) if getattr(o, "source", None) is me and o.kind == "spell"), None)
        for _ in range(k if obj is not None else 0):
            game.copy_spell_on_stack(obj, controller=p)
    card.cast_trigger = ct


@line("when this creature is turned face up, counter target instant or sorcery spell.")
def _stratus_dancer(card, data, text, m):
    def fu(game, ctrl, perm):
        _etb_counter_spell(game, ctrl, perm, pred=lambda o: bool({"instant", "sorcery"} & set(o.source.types)))
    card.on_turn_face_up = _compose(card.on_turn_face_up, fu) if getattr(card, "on_turn_face_up", None) else fu


@line("choose target creature, then choose another target creature for each time this spell was kicked. put x +1/+1 "
      "counters on each of them.")
def _strength_tajuru(card, data, text, m):
    me = card

    def eff(game, ctrl, targets=None, *a, **kw):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        n = 1 + int(getattr(me, "_kick_n", 0) or 0)
        tg = [t for t in (targets or []) if isinstance(t, Permanent) and _on(t)][:n]
        rest = [pm for pm in _good_creatures(ctrl) if pm not in tg]
        for pm in tg:
            game.add_counters(pm, "+1/+1", x)
        if len(tg) < n:
            _tgts(game, ctrl, rest, n - len(tg), f"{x} contadores +1/+1", lambda pm: game.add_counters(pm, "+1/+1", x))
    card.on_cast_resolve = eff
    card.target_spec = "own_creature"
    card._multikick_cap = lambda g, p: max(0, len(p.creatures()) - 1)


@line("enrage — whenever ~ is dealt damage, you get three rad counters and put three +1/+1 counters on ~.")
def _strong_enrage(card, data, text, m):
    def tr(game, perm, **kw):
        perm.controller.rad += 3
        if _on(perm):
            game.add_counters(perm, "+1/+1", 3)
    _trig(card, "dealt_damage", tr)


@line("you gain life rather than lose life from radiation.")
def _strong_rad(card, data, text, m):
    card.rad_gain = True


@line("when this creature enters, distribute x +1/+1 counters among it and any number of commanders.")
def _stumpsquall(card, data, text, m):
    def etb(game, ctrl, perm):
        x = max(0, getattr(game, "spell_x", 0) or 0)
        cmdrs = [pm for p in game.players for pm in p.battlefield
                 if pm.is_creature() and _owner_cmdr(game, pm)]
        cmdrs.sort(key=lambda pm: pm.controller is not ctrl)
        _distribute(game, ctrl, x, [perm] + [pm for pm in cmdrs if pm is not perm],
                    "Repartí contadores +1/+1 entre esta criatura y comandantes")
    _etb(card, etb)


def _owner_cmdr(game, pm):
    return game.commander_owner(getattr(pm.card, "_real", None) or pm.card) is not None


@line("whenever you discard a creature card, put a +1/+1 counter on this creature.")
def _badgersaur_cr(card, data, text, m):
    def tr(game, perm, card=None, **kw):
        if card is not None and card.is_creature() and _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "discarded", tr)


@line("whenever you discard a land card, create a treasure token.")
def _badgersaur_land(card, data, text, m):
    def tr(game, perm, card=None, **kw):
        if card is not None and card.is_land():
            cards.make_resource_token(game, perm.controller, "Treasure")
    _trig(card, "discarded", tr)


@line("whenever you discard a noncreature, nonland card, this creature fights up to one target creature you don't control.")
def _badgersaur_fight(card, data, text, m):
    def tr(game, perm, card=None, **kw):
        if card is None or card.is_creature() or card.is_land() or not _on(perm):
            return
        ctrl = perm.controller
        cands = sorted(_bad_creatures(game, ctrl), key=lambda pm: (pm.toughness > perm.power, pm.power >= perm.toughness))

        def go(pm):
            if _on(perm) and _on(pm):
                a1, a2 = perm.power, pm.power
                game.deal_damage(perm, pm, a1)
                game.deal_damage(pm, perm, a2)
                game.note_fight(perm, pm)
                game.sba()
        if not _hu(game, ctrl):
            cands = [pm for pm in cands if perm.power >= pm.toughness - pm.damage]
        _tgt(game, ctrl, cands, "Pelea con hasta una criatura que no controlás", go, allow_none=True)
    _trig(card, "discarded", tr)


@line("when this creature enters, put three +1/+1 counters on each of any number of target creatures that entered this "
      "turn.")
def _sweet_gum(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [pm for p in game.players for pm in p.creatures() if getattr(pm, "_etb_turn", None) == game.turn]
        if not _hu(game, ctrl):
            pool = [pm for pm in pool if pm.controller is ctrl]
        pool = [pm for pm in pool if game.can_target(ctrl, pm)]
        _pick_cards(game, ctrl, pool, len(pool), "Tres contadores +1/+1 en criaturas que entraron este turno",
                    lambda ch: [game.add_counters(pm, "+1/+1", 3) for pm in ch if _on(pm)],
                    label=lambda pm: D._tgt_label(game, pm))
    _etb(card, etb)


@line("whenever equipped creature deals combat damage, roll a d12. if the result is greater than the damage dealt or the "
      "result is 12, double the number of +1/+1 counters on that creature.")
def _sword_of_hours(card, data, text, m):
    def tr(game, src, source=None, combat=False, **kw):
        h = getattr(src, "enchanting", None)
        if not combat or source is None or source is not h:
            return
        tot = getattr(h, "_cdmg_tot", None)
        if tot is None or getattr(src, "_soh_step", None) == tot[0]:
            return
        src._soh_step = tot[0]
        r = game.rng.randint(1, 12)
        game.emit("die_roll", player=src.controller, value=r)
        game.log(f"{src.name}: d12 = {r} (daño {tot[1]})")
        if (r > tot[1] or r == 12) and _on(h) and h.counters.get("+1/+1", 0) > 0:
            game.add_counters(h, "+1/+1", h.counters["+1/+1"])
    _trig(card, "__x_damage", tr)


@line("whenever you sacrifice another nontoken permanent during your turn, put a number of +1/+1 counters equal to ~'s "
      "power on up to one other target creature.")
def _szarel(card, data, text, m):
    def tr(game, perm, player=None, subject=None, **kw):
        ctrl = perm.controller
        if player is not ctrl or subject is None or subject is perm or subject.is_token or game.ap() is not ctrl:
            return
        n = max(0, perm.power)
        if n:
            _tgt(game, ctrl, _good_creatures(ctrl, lambda pm: pm is not perm), f"{n} contadores +1/+1",
                 lambda pm: game.add_counters(pm, "+1/+1", n), allow_none=True)
    _trig(card, "sacrificed", tr)


@line("landfall — whenever a land you control enters, you may get two rad counters.")
def _tato_farmer(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        _may(game, ctrl, "¿Recibir dos contadores rad?", lambda: setattr(ctrl, "rad", ctrl.rad + 2))
    _trig(card, "landfall", tr)


@line("each other creature you control enters with an additional vigilance counter on it.")
def _tayam_vig(card, data, text, m):
    card.enter_counters_other = (lambda game, src, pm, tok: {"vigilance": 1} if pm.is_creature() else None)


def _rm_among_creatures(n):
    def cost_fn(game, ctrl, perm):
        units = []
        for pm in ctrl.creatures():
            for k, v in pm.counters.items():
                for _ in range(max(0, v)):
                    pri = 0 if k in _BAD else (1 if k in ("vigilance",) else (3 if k == "+1/+1" else 2))
                    units.append((pri, pm.uid, pm, k))
        if len(units) < n:
            return None
        units.sort(key=lambda u: u[:2])
        pick = [(u[2], u[3]) for u in units[:n]]

        def act():
            for pm, k in pick:
                if pm.counters.get(k, 0) > 0:
                    pm.counters[k] -= 1
        return act
    return cost_fn


@line("{3}, remove three counters from among creatures you control: mill three cards, then return a permanent card with "
      "mana value 3 or less from your graveyard to the battlefield.")
def _tayam_ab(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        cards.mill(game, ctrl, 3)
        pool = sorted([c for c in ctrl.graveyard if D._is_permanent_card(c) and _cmc(c) <= 3],
                      key=lambda c: (c.is_land(), -_cmc(c)))
        if pool:
            _choose(game, ctrl, "Devolvé una carta de permanente (VM 3 o menos) al campo",
                    [(c.name, c) for c in pool], lambda c: _reanimate(game, ctrl, ctrl, c))
    _ab(card, cost=Cost(3, ()), extra_cost=[("fn", _rm_among_creatures(3), 3)],
        label="Mill three, then return a permanent card with MV 3 or less.", effect=eff,
        ai_if=lambda game, perm: sum(v for pm in perm.controller.creatures() for k, v in pm.counters.items()
                                     if k in ("vigilance",) or k in _BAD) >= 3)


@line("~ enters tapped with six stun counters on it.")
def _beast_stun(card, data, text, m):
    card.enters_tapped = True
    card.etb_counters = dict(card.etb_counters or {}, stun=6)


@line("i. am. talking! — whenever ~ deals combat damage to a player, you may exile a card from your hand with a number of "
      "time counters on it equal to its mana value. if it doesn't have suspend, it gains suspend.")
def _eleventh_doctor(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        pool = sorted([c for c in ctrl.hand if not c.is_land()], key=lambda c: -_cmc(c))
        if not _hu(game, ctrl):
            pool = [c for c in pool if _cmc(c) >= 4 and not ctrl.can_pay(game.effective_cost(ctrl, c))][:1]

        def go(c):
            if c in ctrl.hand:
                ctrl.hand.remove(c)
                game.note_hand_exiled(ctrl, [c])
                game.suspend_exile(ctrl, c, _cmc(c))
        _choose(game, ctrl, "¿Exiliar una carta de tu mano con contadores de tiempo = su VM?",
                [(f"{c.name} (VM {_cmc(c)})", c) for c in pool], go, allow_none=True)
    _trig(card, "combat_damage_to_player", tr)


@line("whenever you cast a spell with cascade, put a +1/+1 counter on target artifact or creature.")
def _first_doctor(card, data, text, m):
    def tr(game, perm, card=None, **kw):
        if card is None or not ("cascade" in (card.keywords or ()) or "cascade" in (card.tags or ())
                                or getattr(card, "cascade", False)):
            return
        ctrl = perm.controller
        cands = _good_creatures(ctrl) + [pm for pm in ctrl.battlefield if "artifact" in pm.card.types
                                         and not pm.is_creature()]
        _tgt(game, ctrl, cands, "Contador +1/+1 en un artefacto o criatura", lambda pm: game.add_counters(pm, "+1/+1", 1))
    _trig(card, "cast", tr)


@line("creatures you control with +1/+1 counters on them are artifacts in addition to their other types.")
def _flesh_is_weak(card, data, text, m):
    def sync(game, perm):
        mine = perm.__dict__.setdefault("_flesh_cards", [])
        live = _on(perm) and not perm.abilities_off()
        want = {id(pm.card) for pm in perm.controller.creatures() if pm.counters.get("+1/+1", 0) > 0} if live else set()
        for c in list(mine):
            if id(c) not in want:
                c.types.discard("artifact")
                mine.remove(c)
        for pm in (perm.controller.creatures() if live else []):
            if id(pm.card) in want and "artifact" not in pm.card.types:
                pm.card.types.add("artifact")
                mine.append(pm.card)
    card.sba_sync = sync
    _leave(card, lambda game, ctrl, perm: [c.types.discard("artifact") for c in perm.__dict__.pop("_flesh_cards", [])])


@line("water always wins — whenever this creature attacks, put a flood counter on another target creature or land. if "
      "it's a creature, it becomes a copy of this creature. if it's a land, it becomes an island in addition to its other "
      "types.")
def _flood_of_mars(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        cands = [pm for pm in _bad_creatures(game, ctrl) if pm is not perm] + \
                [pm for o in game.opponents(ctrl) for pm in o.lands()]

        def go(t):
            if not _on(t):
                return
            game.add_counters(t, "flood", 1)
            if t.is_creature():
                D._b34_copy_into(game, t, getattr(perm.card, "_real", None) or perm.card, t.controller)
            elif t.card.is_land():
                t.added_subtypes = set(t.added_subtypes) | {"Island"}
        _tgt(game, ctrl, cands, "Contador de inundación en otra criatura o tierra", go)
    _trig(card, "attacks", tr)


@line("body thief — when you cast this spell, you may exile a creature you control and put a takeover counter on it.")
def _master_cast(card, data, text, m):
    def ct(game, p):
        pool = sorted([pm for pm in p.creatures() if not pm.is_token], key=lambda pm: -_cmc(pm))
        if not _hu(game, p):
            pool = [pm for pm in pool if pm.card.on_etb is not None and not p.is_commander(pm.card)]

        def go(pm):
            real = getattr(pm.card, "_real", None) or pm.card
            if game.exile_permanent(pm, "The Master"):
                _xctr(real)["takeover"] = _xctr(real).get("takeover", 0) + 1
        _choose(game, p, "¿Exiliar una criatura tuya con un contador de toma de control?",
                [(D._tgt_label(game, pm), pm) for pm in pool], go, allow_none=True)
    card.cast_trigger = _compose(card.cast_trigger, ct) if getattr(card, "cast_trigger", None) else ct


@line("you may have ~ enter as a copy of a creature card in exile with a takeover counter on it.")
def _master_copy(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [c for p in game.players for c in p.exile if c.is_creature() and _xctr(c).get("takeover", 0) > 0]
        pool.sort(key=lambda c: -((c.power or 0) + (c.toughness or 0) + _cmc(c)))

        def go(c):
            if not _on(perm):
                return
            nc = D._b34_copy_into(game, perm, c, ctrl)
            game.log(f"{perm.name} entra como copia de {c.name}")
            if nc.on_etb:
                nc.on_etb(game, ctrl, perm)
            game.sba()
        _choose(game, ctrl, "¿Entrar como copia de una carta exiliada con contador de toma de control?",
                [(c.name, c) for c in pool], go, allow_none=True)
    _etb(card, etb)


@line("when ~ enters, put a -1/-1 counter on each of up to two target creatures.")
def _reaper_etb(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _tgts(game, ctrl, sorted(_bad_creatures(game, ctrl),
                                                                 key=lambda pm: pm.toughness - pm.damage),
                                              2, "Contador -1/-1", lambda pm: game.add_counters(pm, "-1/-1", 1)))


@line("advanced species — whenever a red source you control deals damage to one or more permanents and/or players, put a "
      "+1/+1 counter on ~.")
def _red_terror(card, data, text, m):
    def tr(game, perm, source=None, amount=0, combat=False, **kw):
        if amount <= 0:
            return
        if isinstance(source, Permanent):
            sc, ctl = source.card, source.controller
        else:
            sc = source if hasattr(source, "types") else (getattr(game, "_resolving_card", None)
                                                         or getattr(game, "_fx_card", None))
            ctl = getattr(game, "_fx_controller", None)
        if ctl is not perm.controller or sc is None or "R" not in _obj_colors(sc):
            return
        key = (game.turn, getattr(game, "_dmg_step", 0) if combat else getattr(game, "_res_seq", 0), combat, id(sc))
        if getattr(perm, "_rt_key", None) == key:
            return
        perm._rt_key = key
        if _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "__x_damage", tr)


@line("allons-y! — whenever you attack, exile cards from the top of your library until you exile a nonland card. put three "
      "time counters on it. if it doesn't have suspend, it gains suspend.")
def _tenth_doctor(card, data, text, m):
    _trig(card, "you_attack", lambda game, perm, **kw: _kang_prime_fx(game, perm, 3))


@line("whenever ~ attacks, you may pay {r}{g}{w}{u}. when you do, double the number of each kind of counter on any number "
      "of target permanents you control.")
def _the_thing(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        pool = [pm for pm in ctrl.battlefield if _kinds(pm)]

        def go():
            sel = pool if not _hu(game, ctrl) else None

            def done(ch):
                for pm in ch:
                    if _on(pm):
                        for k in _kinds(pm):
                            if not _hu(game, ctrl) and k in _BAD:
                                continue
                            game.add_counters(pm, k, pm.counters[k])
            if sel is not None:
                done(sel)
            else:
                _pick_cards(game, ctrl, pool, len(pool), "Duplicá los contadores de permanentes tuyos", done,
                            label=lambda pm: D._tgt_label(game, pm))
        _pay_mana(game, ctrl, parse_cost("RGWU"), f"{perm.name}: ¿pagar {{R}}{{G}}{{W}}{{U}}?", go,
                  auto=lambda: sum(pm.counters.get("+1/+1", 0) for pm in pool) >= 3)
    _trig(card, "attacks", tr)


@line("team tardis — at the beginning of your end step, untap each creature you control with a counter on it.")
def _thirteenth_doctor(card, data, text, m):
    def tr(game, perm, **kw):
        for pm in perm.controller.creatures():
            if _ctr_total(pm):
                pm.tapped = False
    _trig(card, "end_step", tr)


@line("the first spell you cast from anywhere other than your hand each turn has demonstrate.")
def _twelfth_demonstrate(card, data, text, m):
    import copy as _cp

    def copy_obj(game, obj, who):
        src = obj.source
        if {"instant", "sorcery"} & set(src.types):
            game.copy_spell_on_stack(obj, controller=who)
            return
        # copia de un hechizo de permanente: resuelve como ficha
        game.stack.append(StackObject(who, lambda g, _c=src, _w=who: cards.make_copy_token(g, _w, _cp.deepcopy(_c)),
                                      source=src, label=f"copy:{src.name}"))
        if game.listens("spell_copied"):
            game.emit("spell_copied", player=who, card=src, obj=obj, copy=game.stack[-1])

    def tr(game, perm, card=None, **kw):
        ctrl = perm.controller
        if card is None or getattr(card, "_cast_from_hand", False):
            return
        if getattr(ctrl, "_demo_turn", None) == game.turn:
            return
        ctrl._demo_turn = game.turn
        obj = next((o for o in reversed(game.stack) if getattr(o, "source", None) is card and o.kind == "spell"), None)
        if obj is None:
            return

        def go():
            copy_obj(game, obj, ctrl)
            opps = sorted(game.opponents(ctrl), key=lambda o: len(o.battlefield))
            _choose(game, ctrl, "Elegí un rival que también lo copia", [(o.name, o) for o in opps],
                    lambda o: copy_obj(game, obj, o))
        _may(game, ctrl, f"Demostrar: ¿copiar {card.name}?", go)
    _trig(card, "cast", tr)


@line("whenever you copy a spell, put a +1/+1 counter on ~.")
def _twelfth_copy(card, data, text, m):
    def tr(game, perm, player=None, **kw):
        if player is perm.controller and _on(perm):
            game.add_counters(perm, "+1/+1", 1)
    _trig(card, "spell_copied", tr)


@line("whenever one or more other permanents phase out and whenever one or more other cards are put into exile from "
      "anywhere, put a time counter on ~.")
def _war_doctor(card, data, text, m):
    def add(game, perm, key):
        if getattr(perm, "_wd_key", None) == key or not _on(perm):
            return
        perm._wd_key = key
        game.add_counters(perm, "time", 1)

    def tr_phase(game, perm, subject=None, **kw):
        if subject is not perm:
            add(game, perm, ("ph", game.turn, getattr(game, "_res_seq", 0)))

    def tr_other(game, perm, cards=None, **kw):
        # 'any_exiled' = una tanda de cartas exiliadas desde cualquier zona (el motor la emite
        # para todo camino de exilio; las fichas no son cartas)
        if any(c is not perm.card and c is not getattr(perm.card, "_real", None) for c in (cards or ())):
            if _on(perm):
                game.add_counters(perm, "time", 1)
    _trig(card, "phased_out", tr_phase)
    _trig(card, "any_exiled", tr_other)


def _mothman_rad(game, perm):
    for p in game.players:
        if not p.lost:
            p.rad += 1


@line("whenever ~ enters or attacks, each player gets a rad counter.")
def _mothman_enter(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _mothman_rad(game, perm))
    _trig(card, "attacks", lambda game, perm, **kw: _mothman_rad(game, perm))


@line("whenever one or more nonland cards are milled, put a +1/+1 counter on each of up to x target creatures, where x is "
      "the number of nonland cards milled this way.")
def _mothman_mill(card, data, text, m):
    def tr(game, perm, cards=None, **kw):
        x = sum(1 for c in (cards or ()) if not c.is_land())
        if x:
            ctrl = perm.controller
            _tgts(game, ctrl, _good_creatures(ctrl), x, "Contador +1/+1", lambda pm: game.add_counters(pm, "+1/+1", 1))
    _trig(card, "milled", tr)


@line("this creature enters with a number of +1/+1 counters on it equal to the greatest number of cards an opponent has "
      "drawn this turn.")
def _thought_sponge(card, data, text, m):
    def n(game, pm):
        best = 0
        for o in game.opponents(pm.controller):
            d = o.__dict__.get("_drawn_turn_n")
            if d and d[0] == game.turn:
                best = max(best, d[1])
        return best
    card.etb_counters = dict(card.etb_counters or {})
    card.etb_counters["+1/+1"] = n


@line("at the beginning of combat on your turn, you may move a counter from target creature you control onto a second "
      "target creature you control.")
def _tidus(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        if not _hu(game, ctrl):
            # bot: pasa un contador de palabra clave a una criatura que no lo tiene y ataca
            for src in ctrl.creatures():
                for k in _kinds(src):
                    if k in _BAD or k == "+1/+1":
                        continue
                    dst = next((pm for pm in _good_creatures(ctrl) if pm is not src and not pm.has(k)
                                and pm.power > src.power), None)
                    if dst is not None:
                        src.counters[k] -= 1
                        game.add_counters(dst, k, 1)
                        return
            return
        srcs = [pm for pm in ctrl.creatures() if _kinds(pm)]

        def from_(src):
            def kind_(k):
                _tgt(game, ctrl, [pm for pm in ctrl.creatures() if pm is not src], f"¿A qué criatura pasás el {k}?",
                     lambda dst: (src.counters.__setitem__(k, src.counters.get(k, 0) - 1),
                                  game.add_counters(dst, k, 1)) if src.counters.get(k, 0) > 0 else None)
            _choose(game, ctrl, "¿Qué contador movés?", [(k, k) for k in _kinds(src)], kind_)
        _tgt(game, ctrl, srcs, "¿De qué criatura movés un contador?", from_, allow_none=True)
    _trig(card, "begin_combat", tr)


@line("when this creature enters, if you cast it, counter target spell. if that spell is countered this way, exile it "
      "instead of putting it into its owner's graveyard, then you may cast it without paying its mana cost.")
def _transcendent_dragon(card, data, text, m):
    def etb(game, ctrl, perm):
        if not getattr(perm, "_was_cast", False):
            return
        cands = [o for o in reversed(game.stack) if o.kind == "spell"]
        cands.sort(key=lambda o: o.controller is ctrl)
        if not _hu(game, ctrl):
            cands = [o for o in cands if o.controller is not ctrl]

        def go(o):
            c = o.source
            if not game.counter_spell(o):
                return
            z = next((p for p in game.players if c in p.graveyard), None)
            if z is None:
                return
            z.graveyard.remove(c)
            z.exile.append(c)
            game.log(f"{c.name} se exilia (Transcendent Dragon)")

            def cast_it():
                if c not in z.exile:
                    return
                z.exile.remove(c)
                orig = c.cost
                ok = False
                try:
                    c.cost = None
                    c._cast_zone = "exile"
                    ok = game.cast(ctrl, c, targets=game._auto_targets(ctrl, c))
                finally:
                    c.cost = orig
                    c._cast_zone = None
                    if ok is False and c not in z.exile:
                        z.exile.append(c)
            _may(game, ctrl, f"¿Lanzar {c.name} sin pagar su coste?", cast_it)
        _choose(game, ctrl, f"{perm.name}: contrarrestá un hechizo", [(getattr(o.source, "name", "?"), o) for o in cands],
                go)
    _etb(card, etb)
    card.etb_counter_spell = True
    card.tags = set(card.tags) | {"counter"}


@line("whenever you gain life, put that many +1/+1 counters on target halfling or treefolk.")
def _treebeard(card, data, text, m):
    def tr(game, perm, amount=0, **kw):
        if amount <= 0:
            return
        ctrl = perm.controller
        cands = [pm for pm in _good_creatures(ctrl) if pm.has_subtype("halfling") or pm.has_subtype("treefolk")]
        if _hu(game, ctrl):
            cands += [pm for pm in _bad_creatures(game, ctrl) if pm.has_subtype("halfling") or pm.has_subtype("treefolk")]
        _tgt(game, ctrl, cands, f"{amount} contadores +1/+1 en un Mediano o Treefolk",
             lambda pm: game.add_counters(pm, "+1/+1", amount))
    _trig(card, "gain_life", tr)


@line("subterranean assault — whenever this creature attacks, put a +1/+1 counter on it and a +1/+1 counter on up to one "
      "other target attacking creature. that creature can't be blocked this turn.")
def _trygon_prime(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        if _on(perm):
            game.add_counters(perm, "+1/+1", 1)
        atk = [pm for pm in _good_creatures(ctrl) if pm is not perm and pm.attacking is not None]

        def go(pm):
            game.add_counters(pm, "+1/+1", 1)
            pm.temp_keywords.add("unblockable")
        _tgt(game, ctrl, atk, "Otra criatura atacante: +1/+1 y no puede ser bloqueada", go, allow_none=True)
    _trig(card, "attacks", tr)


@line("when this enchantment enters, for each player, put a contested counter on target land that player controls.")
def _turf_war_etb(card, data, text, m):
    def etb(game, ctrl, perm):
        pls = [p for p in game.players if not p.lost]

        def step(i):
            if i >= len(pls):
                return
            p = pls[i]
            lands = sorted(p.lands(), key=lambda pm: (("basic" in pm.card.supertypes) != (p is ctrl), -_cmc(pm)))
            _tgt(game, ctrl, lands, f"Contador de disputa en una tierra de {p.name}",
                 lambda pm: (game.add_counters(pm, "contested", 1), step(i + 1)))
            if not lands or not _hu(game, ctrl):
                if not lands:
                    step(i + 1)
        step(0)
    _etb(card, etb)


@line("whenever a creature deals combat damage to a player, if that player controls one or more lands with contested "
      "counters on them, that creature's controller gains control of one of those lands of their choice and untaps it.")
def _turf_war_steal(card, data, text, m):
    def tr(game, perm, source=None, defender=None, **kw):
        if source is None or not isinstance(defender, Player) or defender is source.controller:
            return
        lands = [pm for pm in defender.lands() if pm.counters.get("contested", 0) > 0]
        if not lands:
            return
        taker = source.controller
        lands.sort(key=lambda pm: -_cmc(pm))

        def go(pm):
            D._b31_steal(game, taker, pm, " (Turf War)")
            pm.tapped = False
        _choose(game, taker, "Elegí una tierra disputada para tomar", [(pm.name, pm) for pm in lands], go)
    _trig(card, "any_cdmg_player", tr)


@line("when this creature enters, you may put two cards your opponents own from exile into their owners' graveyards. if "
      "you do, counter target spell.")
def _ulamogs_nullifier(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [(o, c) for o in game.opponents(ctrl) for c in o.exile
                if not any(c is e["card"] for e in game.suspended)]
        spells = [o for o in reversed(game.stack) if o.kind == "spell" and (_hu(game, ctrl) or o.controller is not ctrl)]
        if len(pool) < 2 or not spells:
            return

        def done(ch):
            if len(ch) < 2:
                return
            for o, c in ch:
                if c in o.exile:
                    o.exile.remove(c)
                    o.graveyard.append(c)
                    game.emit("to_graveyard", player=o, card=c)
            _etb_counter_spell(game, ctrl, perm)

        def go():
            _pick_cards(game, ctrl, pool, 2, "Elegí dos cartas exiliadas de tus rivales", done, min_n=2,
                        label=lambda oc: f"{oc[1].name} ({oc[0].name})")
        _may(game, ctrl, "¿Poner dos cartas exiliadas en los cementerios para contrarrestar un hechizo?", go)
    _etb(card, etb)
    card.etb_counter_spell = True
    card.tags = set(card.tags) | {"counter"}


@line("addendum — if you cast this spell during your main phase, put a +1/+1 counter on each of those creatures and they "
      "gain vigilance until end of turn.")
def _unbreakable_addendum(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        if not _cast_in_main(game, ctrl):
            return
        for pm in ctrl.creatures():
            game.add_counters(pm, "+1/+1", 1)
            pm.temp_keywords.add("vigilance")
    base = card.on_cast_resolve
    if base is None:
        def base(game, ctrl, targets=None, *a, **kw):
            for pm in ctrl.creatures():
                pm.temp_keywords.add("indestructible")
    card.on_cast_resolve = (lambda g, c, tg=None, *a, _b=base, **k: (_b(g, c, tg), eff(g, c, tg)))


@line("when this creature dies, you may distribute a number of +1/+1 counters equal to the number of +1/+1 counters on "
      "this creature among any number of creatures you control.")
def _vastwood_hydra(card, data, text, m):
    def tr(game, perm, self_death=False, **kw):
        if not self_death:
            return
        n = perm.counters.get("+1/+1", 0)
        ctrl = perm.controller
        _may(game, ctrl, f"¿Repartir {n} contadores +1/+1?", lambda: _distribute(
            game, ctrl, n, _good_creatures(ctrl), "Repartí contadores +1/+1 entre tus criaturas"))
    _trig(card, "death", tr)


@line("when this enchantment enters, put a flying counter on each face-down creature you control.")
def _veiled_ascension_etb(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: [game.add_counters(pm, "flying", 1) for pm in ctrl.creatures() if _face_down(pm)])


@line("face-down creatures you control enter with a flying counter on them.")
def _veiled_ascension_static(card, data, text, m):
    card.enter_counters_other = (lambda game, src, pm, tok: {"flying": 1}
                                 if pm.is_creature() and _face_down(pm) else None)


@line("whenever a creature an opponent controls with a counter on it dies, you create a tapped treasure token.")
def _village_pillagers(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject.controller not in game.opponents(perm.controller) or not _ctr_total(subject):
            return
        t = cards.make_resource_token(game, perm.controller, "Treasure")
        if t is not None:
            t.tapped = True
    _trig(card, "death", tr)


@line("remove all +1/+1 counters from ~: target creature gets -1/-1 until end of turn for each +1/+1 counter removed this "
      "way.")
def _vish_kal(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        x = getattr(perm, "_removed_x", 0) if perm is not None else 0
        tg = [t for t in (targets or []) if isinstance(t, Permanent) and _on(t)]

        def go(pm):
            pm.temp_pt[0] -= x
            pm.temp_pt[1] -= x
            game.sba()
        if tg:
            go(tg[0])
        else:
            _tgt(game, ctrl, _bad_creatures(game, ctrl), f"-{x}/-{x} a una criatura", go)
    _ab(card, cost=Cost(0, ()), extra_cost=[("rm_all_counters", "+1/+1", 0)], label="Target creature gets -X/-X.",
        effect=eff, target_spec="opp_creature",
        ai_if=lambda game, perm: perm.counters.get("+1/+1", 0) > 0 and any(
            pm.toughness - pm.damage <= perm.counters.get("+1/+1", 0) and _cmc(pm) >= 3
            for pm in _bad_creatures(game, perm.controller)))


@line("whenever you attack with one or more insects, put a +1/+1 counter on each of them.")
def _vrestin(card, data, text, m):
    def tr(game, perm, **kw):
        for pm in perm.controller.creatures():
            if pm.attacking is not None and pm.has_subtype("insect"):
                game.add_counters(pm, "+1/+1", 1)
    _trig(card, "you_attack", tr)


@line("blitzball captain — at the beginning of your end step, if a counter was put on ~ this turn, put a +1/+1 counter on "
      "each other creature you control.")
def _wakka(card, data, text, m):
    def tr(game, perm, **kw):
        if getattr(perm, "_ctr_turn", None) != game.turn:
            return
        for pm in perm.controller.creatures():
            if pm is not perm:
                game.add_counters(pm, "+1/+1", 1)
    _trig(card, "end_step", tr)


@line("put a -0/-1 counter on this creature: add {g}. activate only once each turn.")
def _wall_of_roots(card, data, text, m):
    card.produces = lambda perm, pl: ({"G": 1} if perm is None or getattr(perm, "_wor_turn", None) !=
                                      getattr(perm.game, "turn", None) else {})
    card._cond_mana = True
    card.mana_no_tap = True

    def fx(game, perm, color, amt):
        perm._wor_turn = game.turn
        game.add_counters(perm, "-0/-1", 1)
    card.mana_tap_fx = fx


@line("whenever you remove a time counter from this card while it's exiled, surveil 1.")
def _watcher_of_hours(card, data, text, m):
    sv = D._scry_surveil_effect(1, True)

    def tr(game, entry, k=1, by=None, **kw):
        if by is entry["player"]:
            for _ in range(max(1, k)):
                sv(game, entry["player"])
    card.susp_triggers = dict(getattr(card, "susp_triggers", None) or {}, time_removed=tr)


@line("look to the stars — at the beginning of your upkeep, put a time counter on ~. then look at the top x cards of your "
      "library, where x is the number of time counters on ~. you may put a nonland permanent card with mana value 3 or "
      "less from among them onto the battlefield. put the rest on the bottom of your library in a random order.")
def _wilfred_mott(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        if _on(perm):
            game.add_counters(perm, "time", 1)
        x = perm.counters.get("time", 0)
        top = ctrl.library[-x:][::-1] if x > 0 else []
        for c in top:
            ctrl.library.remove(c)
        pool = sorted([c for c in top if not c.is_land() and D._is_permanent_card(c) and _cmc(c) <= 3],
                      key=lambda c: -_cmc(c))

        def finish(pick=None):
            rest = [c for c in top if c is not pick]
            game.rng.shuffle(rest)
            for c in rest:
                ctrl.library.insert(0, c)
            if pick is not None:
                game.move_to_battlefield(pick, ctrl)
        _choose(game, ctrl, "¿Poner una carta de permanente (VM 3 o menos) en el campo?", [(c.name, c) for c in pool],
                finish, allow_none=True, on_none=finish)
        if not pool:
            finish()
    _trig(card, "upkeep", tr)


@line("if one or more counters would be put on an artifact or creature you control, that many plus one of each of those "
      "kinds of counters are put on that permanent instead.")
def _winding_constrictor_perm(card, data, text, m):
    def mod(game, perm, kind, n):
        return n + 1 if n > 0 and (perm.is_creature() or "artifact" in perm.card.types) else n
    prev = card.counter_modifier
    card.counter_modifier = (lambda g, p, k, n, _a=prev: mod(g, p, k, _a(g, p, k, n))) if prev else mod


@line("if you would get one or more counters, you get that many plus one of each of those kinds of counters instead.")
def _winding_constrictor_player(card, data, text, m):
    card.player_ctr_plus = 1


@line("when this creature enters, put a flying counter on target non-human creature you control.")
def _wingspan_mentor(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _tgt(game, ctrl, _good_creatures(ctrl, lambda pm: not pm.has_subtype("human")
                                                                          and not pm.has("flying")) or
                                             _good_creatures(ctrl, lambda pm: not pm.has_subtype("human")),
                                             "Contador de vuelo en una criatura no Humana tuya",
                                             lambda pm: game.add_counters(pm, "flying", 1)))


@line("at the beginning of combat on your turn, you may have target noncreature artifact you control become a 0/0 artifact "
      "creature. if you do, put four +1/+1 counters on it.")
def _workshop_elders(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        cands = sorted([pm for pm in ctrl.battlefield if "artifact" in pm.card.types and not pm.is_creature()],
                       key=lambda pm: (pm.card.produces is not None, bool(pm.card.activated_abilities), -_cmc(pm)))
        if not _hu(game, ctrl):
            cands = [pm for pm in cands if pm.card.produces is None and not pm.card.activated_abilities]

        def go(pm):
            D._animate(pm, 0, 0)
            if pm.is_creature():
                game.add_counters(pm, "+1/+1", 4)
        _tgt(game, ctrl, cands, "¿Animar un artefacto no criatura (0/0 con cuatro +1/+1)?", go, allow_none=True)
    _trig(card, "begin_combat", tr)


def _flood_land(game, ctrl, perm):
    lands = sorted(ctrl.lands(), key=lambda pm: pm.has_subtype("island"))

    def go(pm):
        game.add_counters(pm, "flood", 1)
        tic = dict(getattr(pm, "_type_if_counter", None) or {})
        tic["island"] = "flood"
        pm._type_if_counter = tic
    _tgt(game, ctrl, lands + [pm for o in game.opponents(ctrl) for pm in o.lands()], "Contador de inundación en una tierra",
         go)


@line("whenever ~ enters or attacks, put a flood counter on target land. that land is an island in addition to its other "
      "types for as long as it has a flood counter on it.")
def _xolatoyac_flood(card, data, text, m):
    _etb(card, _flood_land)
    _trig(card, "attacks", lambda game, perm, **kw: _flood_land(game, perm.controller, perm))


@line("at the beginning of your end step, untap each permanent you control with a counter on it.")
def _xolatoyac_untap(card, data, text, m):
    def tr(game, perm, **kw):
        for pm in perm.controller.battlefield:
            if _ctr_total(pm):
                pm.tapped = False
    _trig(card, "end_step", tr)


@line("when ~ enters, exile another creature you control until ~ leaves the battlefield. when you do, distribute x +1/+1 "
      "counters among any number of target creatures, where x is the exiled creature's power.")
def _yannik(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = [pm for pm in ctrl.creatures() if pm is not perm]
        pool.sort(key=lambda pm: (pm.is_token, ctrl.is_commander(pm.card), -pm.power))

        def go(pm):
            x = max(0, pm.power)
            _exile_until_leaves(game, perm, pm)
            if x:
                _distribute(game, ctrl, x, _good_creatures(ctrl) + _bad_creatures(game, ctrl),
                            "Repartí contadores +1/+1")
        _choose(game, ctrl, "Exiliá otra criatura tuya (hasta que Yannik deje el campo)",
                [(D._tgt_label(game, pm), pm) for pm in pool], go)
    _etb(card, etb)
    _wire_hold_return(card)


@line("wild card — when ~ leaves the battlefield, its owner creates a tapped 1/1 white soldier creature token for each "
      "quest counter on it.")
def _yes_man(card, data, text, m):
    def lv(game, ctrl, perm):
        owner = _owner(game, perm.card, ctrl)
        for _ in range(perm.counters.get("quest", 0)):
            t = cards.make_token(game, owner, "Soldier", 1, 1, subtypes=("Soldier",), colors=("W",))
            if t is not None:
                t.tapped = True
    _leave(card, lv)


@line("whenever another permanent you control is put into a graveyard from the battlefield, if it had one or more counters "
      "on it, you may put that number of +1/+1 counters on target creature.")
def _yuna(card, data, text, m):
    def tr(game, perm, subject=None, **kw):
        if subject is None or subject is perm or subject.controller is not perm.controller:
            return
        kind = next((d["kind"] for d in reversed(game.departures) if d["uid"] == subject.uid), None)
        if kind not in ("died", "destroyed", "sacrificed"):
            return
        real = getattr(subject.card, "_real", None) or subject.card
        if not subject.is_token and not any(real in p.graveyard for p in game.players):
            return                        # fue al exilio / zona de mando, no al cementerio
        n = _ctr_total(subject)
        if n <= 0:
            return
        ctrl = perm.controller
        _tgt(game, ctrl, _good_creatures(ctrl) + _bad_creatures(game, ctrl), f"¿{n} contadores +1/+1 en una criatura?",
             lambda pm: game.add_counters(pm, "+1/+1", n), allow_none=True)
    _trig(card, "perm_leaves", tr)


@line("you may put a +1/+1 counter on a creature. then choose odd or even. return each creature with power of the chosen "
      "quality to its owner's hand.")
def _zimones_hypothesis(card, data, text, m):
    def eff(game, ctrl, targets=None, *a, **kw):
        allc = [pm for p in game.players for pm in p.creatures()]

        def bounce(par):
            for pm in [x for x in allc if _on(x) and x.power % 2 == par]:
                D._bounce_pm(game, pm)
            game.sba()

        def score(par, extra=None):
            s = 0
            for pm in allc:
                pw = pm.power + (1 if pm is extra else 0)
                if pw % 2 == par:
                    s += (-1 if pm.controller is ctrl else 1) * (1 + _cmc(pm))
            return s
        if not _hu(game, ctrl):
            best = max(((score(par, ex), par, ex) for par in (0, 1) for ex in [None] + allc),
                       key=lambda t: (t[0], t[2] is None))
            _s, par, ex = best
            if ex is not None:
                game.add_counters(ex, "+1/+1", 1)
            bounce(par)
            return

        def parity():
            _choose(game, ctrl, "Elegí par o impar", [("Par", 0), ("Impar", 1)], bounce)
        _choose(game, ctrl, "¿Poner un contador +1/+1 en una criatura?", [(D._tgt_label(game, pm), pm) for pm in allc],
                lambda pm: (game.add_counters(pm, "+1/+1", 1), parity()), allow_none=True, on_none=parity)
    card.on_cast_resolve = eff
    card.tags = set(card.tags) | {"wipe"}


_PRIMES = {2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61, 67, 71, 73, 79, 83, 89, 97}


@line("at the beginning of your end step, if a land entered the battlefield under your control this turn and you control "
      "a prime number of lands, create primo, the indivisible, a legendary 0/0 green and blue fractal creature token, then "
      "put that many +1/+1 counters on it.")
def _zimone(card, data, text, m):
    def tr(game, perm, **kw):
        ctrl = perm.controller
        ek = getattr(ctrl, "_entered_kinds", None)
        if not ek or ek[0] != game.turn or not ek[1].get("land"):
            return
        n = len(ctrl.lands())
        if n not in _PRIMES:
            return
        out = D._tok_from_text(game, ctrl, "Primo, the Indivisible", "Legendary Creature — Fractal", "", 0, 0,
                               colors=("G", "U"))
        for t in out:
            if t is not None:
                game.add_counters(t, "+1/+1", n)
        if out:
            game.emit("token_created", player=ctrl, n=len(out))
        game.sba()
    _trig(card, "end_step", tr)
