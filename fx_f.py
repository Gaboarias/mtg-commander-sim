"""Efectos por línea (grupo f). Ver cardfx.py.

Cada manejador implementa UNA línea de oráculo real con su comportamiento completo.
Las decisiones pasan por los ayudantes de cardsdb (`_human_may`, `_pick_perm`,
`_human_target_choice`, `_multi_pick`, …): el humano elige por `pending_choice` y los
bots deciden solos.
"""
from cardfx import line, pattern  # noqa: F401

import re

import cards
import cardsdb as cd
from engine import Cost, Permanent, Player, StackObject, parse_cost


# --------------------------------------------------------------------------- #
# ayudantes
# --------------------------------------------------------------------------- #

def _trig(card, key, fn):
    """Agrega un disparo `key` a la carta sin pisar uno existente (se encadenan)."""
    card.triggers = dict(card.triggers or {})
    old = card.triggers.get(key)
    if old is None:
        card.triggers[key] = fn
        return

    def both(game, perm, _a=old, _b=fn, **kw):
        _a(game, perm, **kw)
        _b(game, perm, **kw)
    card.triggers[key] = both


def _etb(card, fn):
    """Encadena un efecto de entrada fn(game, ctrl, perm)."""
    old = card.on_etb

    def etb(game, ctrl, perm, _a=old, _b=fn):
        if _a is not None:
            _a(game, ctrl, perm)
        _b(game, ctrl, perm)
    card.on_etb = etb


def _resolve_fx(card, fn, after=True):
    """Encadena un efecto de resolución de hechizo fn(game, ctrl, targets)."""
    old = card.on_cast_resolve

    def res(game, ctrl, targets, _a=old, _b=fn):
        if _a is not None and after:
            _a(game, ctrl, targets)
        _b(game, ctrl, targets)
        if _a is not None and not after:
            _a(game, ctrl, targets)
    card.on_cast_resolve = res


def _alive(pm):
    return pm is not None and pm.controller is not None and pm in pm.controller.battlefield


def _val(pm):
    return cd._pw_val(pm)


def _human(game, pl):
    return pl is getattr(game, "interactive_human", None)


def _owner(game, pm_or_card):
    """Dueño de un permanente/carta (el motor guarda el controlador; el dueño se deduce
    del control temporal, la zona de mando o el mazo)."""
    if isinstance(pm_or_card, Permanent):
        rt = getattr(pm_or_card, "return_to", None)
        if rt is not None:
            return rt
        card = getattr(pm_or_card.card, "_real", None) or pm_or_card.card
        fallback = pm_or_card.controller
    else:
        card, fallback = pm_or_card, None
    o = game.commander_owner(card) or getattr(card, "_owner", None) or card.__dict__.get("_fx_owner")
    if o is not None:
        return o
    for pl in game.players:
        if any(c is card for c in (getattr(pl, "deck_template", None) or ())):
            return pl
    return fallback


def _bounce(game, pm, why="vuelve a la mano de su dueño"):
    """Devuelve un permanente a la mano de su DUEÑO (comandante: zona de mando)."""
    if not _alive(pm):
        return False
    owner = _owner(game, pm)
    pl = pm.controller
    pl.battlefield.remove(pm)
    game.note_departure(pm, "bounced")
    game.emit("other_leaves", perm=pm)
    if pm.card.on_leave:
        game._run_fx(f"on_leave {pm.name}", lambda: pm.card.on_leave(game, pl, pm), src=pm.card)
    if not pm.is_token:
        real = getattr(pm.card, "_real", None) or pm.card
        if getattr(pm.card, "_real", None) is not None:
            game._drop_proxy(pm.card)
        co = game.commander_owner(real)
        (co.command if co else (owner or pl).hand).append(real)
    game.log(f"{pm.name} {why}")
    return True


def _sacrifice(game, pm, why="sacrificio"):
    if _alive(pm):
        game.to_graveyard(pm, why if "sacrif" in why else "sacrificio: " + why)


def _eot_pump(game, pm, dp, dt, kws=()):
    pm.temp_pt[0] += dp
    pm.temp_pt[1] += dt
    pm.temp_keywords |= set(kws)


def _eot_revert(pm, fn):
    """Agrega una reversión "hasta el fin del turno" (corre en la limpieza)."""
    prev = getattr(pm, "_eot_revert", None)

    def rv(g, p, _a=prev, _b=fn):
        if _a:
            _a(g, p)
        _b(g, p)
    pm._eot_revert = rv


def _gain_energy(game, ctrl, n):
    n *= 2 ** sum(1 for pm in ctrl.battlefield if getattr(pm.card, "energy_double", False))
    ctrl.energy = getattr(ctrl, "energy", 0) + n
    game.log(f"{ctrl.name} obtiene {n} de energía (total {ctrl.energy})")


def _choose_amount(game, pl, prompt, hi, bot_value, fn, lo=0):
    """El jugador elige un número entre lo y hi (humano: modal; bot: bot_value)."""
    hi = max(lo, hi)
    if _human(game, pl):
        cd._route_choice(game, pl, lambda: cd._human_target_choice(
            game, pl, "amount", prompt, [(str(k), k) for k in range(hi, lo - 1, -1)], fn),
            lambda: fn(max(lo, min(hi, bot_value))))
        return
    fn(max(lo, min(hi, bot_value)))


def _turn_order_from(game, start):
    alive = [p for p in game.players if not p.lost]
    if start not in alive:
        return alive
    i = alive.index(start)
    return alive[i:] + alive[:i]


def _join_forces(game, ctrl, done, self_pays=True, others_pay=False):
    """Join forces: empezando por vos, cada jugador puede pagar cualquier cantidad de
    maná. done(total). El humano elige cuánto; los bots pagan todo si les conviene
    (`self_pays` para quien lanza, `others_pay` para el resto)."""
    order = _turn_order_from(game, ctrl)
    tot = [0]

    def step(i):
        if i >= len(order):
            game.log(f"Join forces: se pagaron {tot[0]} maná en total")
            done(tot[0])
            return
        pl = order[i]
        avail = max(0, pl.available_mana())

        def pay(n, _pl=pl):
            n = max(0, n)
            while n > 0 and not _pl.can_pay(Cost(n, ())):
                n -= 1
            if n and _pl.pay(Cost(n, ())):
                tot[0] += n
                game.log(f"{_pl.name} paga {n} maná (join forces)")
            step(i + 1)
        want = self_pays if pl is ctrl else others_pay
        _choose_amount(game, pl, "Join forces: ¿cuánto maná pagás?", avail, avail if want else 0, pay)
    step(0)


# --------------------------------------------------------------------------- #
# M
# --------------------------------------------------------------------------- #

@line("each opponent separates the creatures they control into two piles. for each opponent, you choose one "
      "of their piles. each opponent sacrifices the creatures in their chosen pile.")
def _make_an_example(card, data, text, m):
    def res(game, ctrl, targets):
        opps = [o for o in game.opponents(ctrl) if not o.lost]
        chosen = []

        def split_bot(o):
            a, b, sa, sb = [], [], 0, 0
            for pm in sorted(o.creatures(), key=lambda x: -sum(_val(x))):
                v = sum(_val(pm)) + 1
                if sa <= sb:
                    a.append(pm)
                    sa += v
                else:
                    b.append(pm)
                    sb += v
            return a, b

        def choose(i):
            if i >= len(opps):
                for pm in chosen:
                    _sacrifice(game, pm, "sacrificio (Make an Example)")
                game.sba()
                return
            o = opps[i]

            def have_piles(a, b, _o=o):
                ra = sum(sum(_val(x)) + 1 for x in a)
                rb = sum(sum(_val(x)) + 1 for x in b)

                def pick(pile):
                    chosen.extend(pile)
                    game.log(f"{ctrl.name} elige la pila de {_o.name}: "
                             + (", ".join(x.name for x in pile) or "vacía"))
                    choose(i + 1)
                if _human(game, ctrl):
                    cd._route_choice(game, ctrl, lambda: cd._human_target_choice(
                        game, ctrl, "mode", f"Elegí qué pila de {_o.name} sacrifica",
                        [("Pila A: " + (", ".join(x.name for x in a) or "vacía"), a),
                         ("Pila B: " + (", ".join(x.name for x in b) or "vacía"), b)], pick),
                        lambda: pick(a if ra >= rb else b))
                else:
                    pick(a if ra >= rb else b)
            crs = list(o.creatures())
            if _human(game, o) and crs:
                cd._route_choice(game, o, lambda: cd._multi_pick(
                    game, o, "Separá tus criaturas: elegí las de la pila A (el resto va a la pila B)",
                    [(f"{x.name} {x.power}/{x.toughness}", x) for x in crs],
                    lambda sel: have_piles(list(sel), [x for x in crs if not any(x is s for s in sel)])),
                    lambda: have_piles(*split_bot(o)))
            else:
                have_piles(*split_bot(o))
        choose(0)
    card.on_cast_resolve = res
    card.tags = set(card.tags) | {"removal"}


@line("join forces — whenever this creature attacks or blocks, each player starting with you may pay any amount "
      "of mana. this creature gets +x/+0 until end of turn, where x is the total amount of mana paid this way.")
def _mana_charged_dragon(card, data, text, m):
    def cb(game, perm, **kw):
        _join_forces(game, perm.controller,
                     lambda x: (_eot_pump(game, perm, x, 0) if _alive(perm) else None))
    _trig(card, "attacks", cb)
    _trig(card, "blocks", cb)


# Manascape Refractor ------------------------------------------------------- #
class _LandAbilities(tuple):
    """Habilidades activadas propias + las de todas las tierras del campo (dinámicas)."""
    def __new__(cls, base, card):
        t = super().__new__(cls, base)
        t._card = card
        return t

    def _all(self):
        out = list(tuple.__iter__(self))
        pm = getattr(self._card, "_fx_perm", None)
        g = getattr(pm, "game", None) if pm is not None else None
        if g is None or not _alive(pm):
            return out
        anyc = getattr(self._card, "_refr_anycolor", False)
        for pl in g.players:
            for land in pl.battlefield:
                if land is pm or not land.card.is_land() or land.abilities_off():
                    continue
                for ab in (land.card.activated_abilities or ()):
                    ab = dict(ab, _from_land=land.name)
                    c = ab.get("cost")
                    if anyc and c is not None and c.pips:
                        ab["cost"] = Cost(c.cmc, ())   # maná de cualquier color para sus costes
                    out.append(ab)
        return out

    def __iter__(self):
        return iter(self._all())

    def __len__(self):
        return len(self._all())

    def __getitem__(self, i):
        return self._all()[i]

    def __bool__(self):
        return bool(self._all())

    def __reduce__(self):
        return (_LandAbilities, (tuple(tuple.__iter__(self)), self._card))


def _refr_track(card):
    def etb(game, ctrl, perm):
        card._fx_perm = perm
    _etb(card, etb)


@line("this artifact has all activated abilities of all lands on the battlefield.")
def _refractor_abilities(card, data, text, m):
    def produces(perm, pl):
        g = getattr(perm, "game", None) if perm is not None else None
        if g is None:
            return {}
        out = {}
        for p2 in g.players:
            for land in p2.battlefield:
                if land is perm or not land.card.is_land() or land.card.produces is None or land.abilities_off():
                    continue
                try:
                    opts = land.card.produces(land, land.controller) or {}
                except Exception:  # noqa: BLE001
                    opts = {}
                for k, v in opts.items():
                    out[k] = max(out.get(k, 0), v)
        return out
    card.produces = produces
    card._cond_mana = True
    card.activated_abilities = _LandAbilities(tuple(card.activated_abilities or ()), card)
    _refr_track(card)


@line("you may spend mana as though it were mana of any color to pay the activation costs of this "
      "artifact's abilities.")
def _refractor_anycolor(card, data, text, m):
    card._refr_anycolor = True


@line("end the combat phase.")
def _end_combat(card, data, text, m):
    def res(game, ctrl, targets):
        me = getattr(game, "_resolving_card", None)
        for a in list(getattr(game, "_last_declared", None) or []):
            for b in list(a.blocked_by):
                if a in b.blocking:
                    b.blocking.remove(a)
            a.blocked_by = []
            a.attacking = None
        for pl in game.players:
            for pm in pl.battlefield:
                pm.blocking = []
        # exiliar todos los hechizos y habilidades de la pila (incluido este hechizo)
        for obj in list(game.stack):
            game.stack.remove(obj)
            src = getattr(obj, "source", None)
            if str(getattr(obj, "label", "")).startswith("spell:") and src is not None and hasattr(src, "types") \
                    and not getattr(obj, "is_copy", False):
                (_owner(game, src) or obj.controller).exile.append(src)
        if me is not None:
            me._exile_after_cast = True
        game._combat_on = False
        game.log("Se termina la fase de combate")
    _resolve_fx(card, res)


@line("until your next turn, creatures target player controls have base power and toughness 1/1.")
def _mass_diminish(card, data, text, m):
    def res(game, ctrl, targets):
        def apply(pl):
            for pm in pl.creatures():
                old = pm.set_base_pt
                pm.set_base_pt = (1, 1)
                cd._until_next(pm, ctrl, lambda g, p, _o=old: setattr(p, "set_base_pt", _o))
            game.log(f"Las criaturas de {pl.name} tienen P/T base 1/1 hasta el próximo turno de {ctrl.name}")
        tp = next((t for t in (targets or []) if isinstance(t, Player)), None)
        if tp is not None:
            apply(tp)
            return
        cd._pick_player(game, ctrl, apply, include_self=True,
                        bot=lambda cs: max([o for o in cs if o is not ctrl] or cs,
                                           key=lambda o: sum(max(0, c.power) for c in o.creatures())))
    _resolve_fx(card, res)


@line("at the beginning of combat on your turn, another target elemental you control gains myriad until end of turn.")
def _mass_of_mysteries(card, data, text, m):
    def cb(game, perm, **kw):
        ctrl = perm.controller
        pool = [pm for pm in ctrl.creatures() if pm is not perm and pm.has_subtype("elemental")
                and game.can_target(ctrl, pm)]
        cd._pick_perm(game, ctrl, pool, lambda pm: (pm.can_attack(), pm.power),
                      "Elegí un Elemental que gane miríada", lambda pm: (pm.temp_keywords.add("myriad"),
                                                                         game.log(f"{pm.name} gana miríada")))
    _trig(card, "begin_combat", cb)


@line("if an opponent controls a plains and you control a swamp, you may cast this spell without paying its mana cost.")
def _massacre(card, data, text, m):
    def cond(game, player, c):
        return any(pm.has_subtype("plains") for o in game.opponents(player) for pm in o.battlefield) \
            and any(pm.has_subtype("swamp") for pm in player.battlefield)
    card.alt_costs = tuple(getattr(card, "alt_costs", ()) or ()) + (("free", Cost(0, ()), cond),)
    card._printed_cost = card.cost


@line("creatures you control have wither.")
def _your_creatures_wither(card, data, text, m):
    card.kind_grants = tuple(getattr(card, "kind_grants", ()) or ()) + (
        (lambda pm: pm.is_creature(), {"wither"}, "you", False),)


# Master Warcraft / Odric ---------------------------------------------------- #
def _chooser_attack(chooser):
    def fn(game, p, plan):
        # quien elige es otro jugador: solo atacan las obligadas (se respetan los requisitos)
        keep = [(a, d) for a, d in plan if a.goaded or a.must_attack or a.aura_flag("aura_must_attack")
                or getattr(a.card, "attacks_each_combat", False)]
        game.log(f"{chooser.name} elige qué criaturas atacan: " + (", ".join(a.name for a, _d in keep) or "ninguna"))
        return keep
    return fn


def _chooser_block(chooser):
    def fn(game, defender, incoming):
        pairs = []
        for b in sorted(defender.creatures(), key=lambda x: (x.power + x.toughness)):
            if not b.can_block_now():
                continue
            # quien elige (rival del defensor) manda bloqueos suicidas: muere sin matar
            for a in incoming:
                if not game.can_block_pair(a, b):
                    continue
                kills_b = a.power >= b.toughness - b.damage or a.has("deathtouch")
                kills_a = b.power >= a.toughness - a.damage or b.has("deathtouch")
                if kills_b and not kills_a:
                    pairs.append((a, b))
                    break
        game.log(f"{chooser.name} elige los bloqueos de {defender.name}: "
                 + (", ".join(f"{b.name}→{a.name}" for a, b in pairs) or "ninguno"))
        return pairs
    return fn


def _set_chooser(game, kind, scope, chooser, fn):
    d = dict(getattr(game, "_combat_choice", None) or {})
    d[kind] = (scope, chooser, fn)
    game._combat_choice = d


@line("cast this spell only before attackers are declared.")
def _only_before_attackers(card, data, text, m):
    def cond(game, player):
        return not getattr(game, "_combat_on", False) and getattr(game, "_atk_declared_turn", None) != game.turn
    card.cast_only_if = cond


@line("you choose which creatures attack this turn.")
def _you_choose_attackers(card, data, text, m):
    def res(game, ctrl, targets):
        _set_chooser(game, "attack", ("turn", game.turn), ctrl, _chooser_attack(ctrl))
        game.log(f"{ctrl.name} elige qué criaturas atacan este turno")
    _resolve_fx(card, res)


@line("you choose which creatures block this turn and how those creatures block.")
def _you_choose_blockers(card, data, text, m):
    def res(game, ctrl, targets):
        _set_chooser(game, "block", ("turn", game.turn), ctrl, _chooser_block(ctrl))
        game.log(f"{ctrl.name} elige qué criaturas bloquean este turno y cómo")
    _resolve_fx(card, res)


@line("whenever ~ and at least three other creatures attack, you choose which creatures block this combat and how "
      "those creatures block.")
def _odric(card, data, text, m):
    def cb(game, perm, **kw):
        decl = [a for a in (getattr(game, "_cur_declared", None) or []) if a.attacking is not None]
        if len(decl) >= 4 and perm in decl:
            _set_chooser(game, "block", ("combat", getattr(game, "_combat_seq", 0)), perm.controller,
                         _chooser_block(perm.controller))
            game.log(f"{perm.name}: {perm.controller.name} elige los bloqueos de este combate")
    _trig(card, "attacks", cb)


@line("whenever a permanent you control is turned face up, you gain 1 life for each creature you control.")
def _mastery_unseen(card, data, text, m):
    def cb(game, perm, **kw):
        if kw.get("player") is not perm.controller:
            return
        game.gain_life(perm.controller, len(perm.controller.creatures()))
    _trig(card, "turned_face_up", cb)


@line("{3}, {t}, return this land to its owner's hand: search your library for a gate card, put it onto the "
      "battlefield, then shuffle. if you control ten or more gates with different names, you win the game.")
def _mazes_end(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        gates = [c for c in ctrl.library if "gate" in {s.lower() for s in c.subtypes}]
        names_have = {pm.name for pm in ctrl.battlefield if pm.has_subtype("gate")}

        def finish():
            game.rng.shuffle(ctrl.library)
            names = {pm.name for pm in ctrl.battlefield if pm.has_subtype("gate")}
            if len(names) >= 10:
                for o in game.opponents(ctrl):
                    o.lost = True
                game.log(f"{ctrl.name} controla diez Puertas con nombres distintos: gana la partida")

        def put(c):
            if c in ctrl.library:
                ctrl.library.remove(c)
                game.move_to_battlefield(c, ctrl)
                game.log(f"{ctrl.name} busca {c.name} y la pone en el campo")
            finish()
        gates.sort(key=lambda c: (c.name in names_have,))
        if not gates:
            finish()
            return
        cd._pick_card_from_zone(game, ctrl, gates, put, "Elegí una Puerta de tu biblioteca", kind="tutor",
                                allow_none=False)
    ab = {"cost": Cost(3, ()), "tap": True, "label": "Buscar una Puerta (Maze's End)", "effect": eff,
          "target_spec": None, "target_count": 1, "extra_cost": [("bounce_self", None, 1)]}
    card.activated_abilities = tuple(card.activated_abilities or ()) + (ab,)


def _lock_untap(target, src):
    target._untap_locks = list(getattr(target, "_untap_locks", None) or []) + [(src, src.controller)]


@line("whenever this creature or another pirate you control enters, tap up to one target creature. that creature "
      "doesn't untap during its controller's untap step for as long as you control this creature.")
def _merchant_raiders(card, data, text, m):
    def go(game, perm):
        ctrl = perm.controller
        pool = sorted([pm for o in game.opponents(ctrl) for pm in o.creatures() if game.can_target(ctrl, pm)],
                      key=lambda pm: -sum(_val(pm)))

        def tap(pm):
            pm.tapped = True
            _lock_untap(pm, perm)
            game.log(f"{perm.name} gira a {pm.name}: no se endereza mientras {ctrl.name} controle {perm.name}")
        cd._choose_tgt(game, ctrl, pool, "Girá hasta una criatura objetivo", tap, allow_none=True)

    def cb(game, perm, subject=None, **kw):
        if subject is None or subject is perm or subject.controller is not perm.controller \
                or not subject.has_subtype("pirate"):
            return
        go(game, perm)
    _trig(card, "etb", cb)
    _etb(card, lambda game, ctrl, perm: go(game, perm))


@line("creatures you control can't be blocked except by legendary creatures.")
def _midnight_pathlighter(card, data, text, m):
    card.block_rule = (lambda src, a, b: a.controller is not src.controller or b.card.is_legendary())


@line("join forces — starting with you, each player may pay any amount of mana. each player draws x cards, where x "
      "is the total amount of mana paid this way.")
def _minds_aglow(card, data, text, m):
    def res(game, ctrl, targets):
        def done(x):
            for pl in _turn_order_from(game, ctrl):
                if x:
                    pl.draw(x, game)
            game.log(f"Cada jugador roba {x}")
        _join_forces(game, ctrl, done)
    _resolve_fx(card, res)
    card.tags = set(card.tags) | {"draw"}


@line('enchanted permanent is a treasure artifact with "{t}, sacrifice this artifact: add one mana of any color," '
      'and it loses all other abilities.')
def _minimus_containment(card, data, text, m):
    card.aura_not_creature = True          # deja de ser criatura / planeswalker
    card.aura_abilities_off = True         # pierde el resto de sus habilidades
    card.aura_treasure = True              # es un Treasure: {T}, sacrificar: un maná de cualquier color
    card.tags = set(card.tags) | {"removal"}

    def etb(game, ctrl, perm):
        # "Enchant nonland permanent": se anexa a un permanente no tierra (el bot, al mejor rival)
        pool = [pm for o in game.opponents(ctrl) for pm in o.battlefield
                if not pm.card.is_land() and game.can_target(ctrl, pm)]
        pool.sort(key=lambda pm: (-(sum(_val(pm))), -(pm.card.cost.cmc if pm.card.cost else 0)))
        if _human(game, ctrl):
            pool += [pm for pm in ctrl.battlefield if pm is not perm and not pm.card.is_land()]

        def host(h):
            if not _alive(perm) or not _alive(h):
                return
            perm.enchanting = h
            game._any_aura_ntc = True
            game.log(f"{ctrl.name}: {perm.name} se anexa a {h.name} (es un Treasure)")
        cd._choose_tgt(game, ctrl, pool, f"{perm.name}: elegí el permanente a encantar", host)
    card.on_etb = etb


def _put_attacking(game, ctrl, c, defender, why):
    """Pone la carta `c` de la mano de ctrl en el campo girada y atacando a `defender`."""
    if c not in ctrl.hand:
        return None
    ctrl.hand.remove(c)
    pm = game.move_to_battlefield(c, ctrl)
    if pm is None:
        return None
    pm.tapped = True
    if defender is not None and not getattr(defender, "lost", False):
        pm.attacking = defender
        dl = getattr(game, "_cur_declared", None)
        if dl is not None and pm not in dl:
            dl.append(pm)
    game.log(f"{ctrl.name} pone {c.name} en el campo girada y atacando ({why})")
    return pm


@line("pack tactics — whenever this creature attacks, if you attacked with creatures with total power 6 or greater "
      "this combat, you may put a dragon creature card from your hand onto the battlefield tapped and attacking.")
def _minion_of_the_mighty(card, data, text, m):
    def cb(game, perm, **kw):
        ctrl = perm.controller
        cands = sorted([c for c in ctrl.hand if c.is_creature() and "dragon" in {s.lower() for s in c.subtypes}],
                       key=lambda c: -(c.cost.cmc if c.cost else 0))
        d = perm.attacking
        if not cands:
            return
        if _human(game, ctrl):
            cd._route_choice(game, ctrl, lambda: cd._human_target_choice(
                game, ctrl, "reveal_land", f"{perm.name}: ¿qué Dragón entra atacando?",
                [(c.name, c) for c in cands], lambda c: _put_attacking(game, ctrl, c, d, perm.name),
                allow_none=True), lambda: None)
        else:
            _put_attacking(game, ctrl, cands[0], d, perm.name)
    _trig(card, "pack_tactics", cb)


@line("whenever an illusion you control dies, you may put a permanent card with mana value less than or equal to that "
      "creature's power from your hand onto the battlefield.")
def _minn(card, data, text, m):
    def cb(game, perm, subject=None, **kw):
        if subject is None or subject.controller is not perm.controller or not subject.has_subtype("illusion"):
            return
        ctrl = perm.controller
        pw = subject.power
        cands = sorted([c for c in ctrl.hand if not ({"instant", "sorcery"} & c.types)
                        and (c.cost.cmc if c.cost else 0) <= pw and c.types & {"creature", "artifact", "enchantment",
                                                                              "land", "planeswalker", "battle"}],
                       key=lambda c: -(c.cost.cmc if c.cost else 0))
        if not cands:
            return

        def put(c):
            if c in ctrl.hand:
                ctrl.hand.remove(c)
                game.move_to_battlefield(c, ctrl)
                game.log(f"{ctrl.name} pone {c.name} en el campo ({perm.name})")
        cd._pick_card_from_zone(game, ctrl, cands, put, f"{perm.name}: elegí un permanente de tu mano (VM ≤ {pw})",
                                kind="reanimate", allow_none=True)
    _trig(card, "death", cb)


@pattern(r"when this (?:artifact|creature) enters during the declare attackers step, you may reselect which player "
         r"or permanent target attacking creature is attacking\.")
def _reselect_attack(card, data, text, m):
    def etb(game, ctrl, perm):
        decl = [a for a in (getattr(game, "_last_declared", None) or [])
                if a.attacking is not None and _alive(a)]
        if not getattr(game, "_combat_on", False) or not decl or any(a.blocked_by for a in decl):
            return                       # no estamos en el paso de declarar atacantes
        pool = [a for a in decl if game.can_target(ctrl, a)]

        def options(a):
            out = []
            for o in game.opponents(a.controller):
                if o.lost:
                    continue
                out.append(o)
                out += [pw for pw in o.battlefield if pw.is_planeswalker()]
            return [x for x in out if x is not a.attacking]

        def redirect(a, d):
            a.attacking = d
            game.log(f"{perm.name}: {a.name} ahora ataca a {d.name}")

        def pick_a(a):
            opts = options(a)
            if not opts:
                return
            if _human(game, ctrl):
                cd._human_target_choice(game, ctrl, "player_target", f"¿A quién ataca ahora {a.name}?",
                                        [(getattr(x, "name", "?"), x) for x in opts], lambda d: redirect(a, d),
                                        allow_none=True)
            else:
                # el bot desvía el ataque lejos de sí: al rival con menos vida que no sea él
                pl_opts = [x for x in opts if isinstance(x, Player) and x is not ctrl]
                if pl_opts:
                    redirect(a, min(pl_opts, key=lambda o: o.life))
        if _human(game, ctrl):
            cd._choose_tgt(game, ctrl, pool, "Elegí una criatura atacante para cambiar a quién ataca", pick_a,
                           allow_none=True)
        else:
            mine = [a for a in pool if game._def_player(a) is ctrl and options(a)]
            if mine:
                pick_a(max(mine, key=lambda a: a.power))
    _etb(card, etb)


@line("whenever another nonartifact creature dies, return it to the battlefield under your control face down and "
      "tapped. it's a 2/2 cyberman artifact creature.")
def _missy(card, data, text, m):
    def cb(game, perm, subject=None, **kw):
        if subject is None or subject is perm or subject.is_token or "artifact" in subject.card.types:
            return
        real = getattr(subject.card, "_real", None) or subject.card
        zone = next((pl.graveyard for pl in game.players if any(c is real for c in pl.graveyard)), None)
        if zone is None:
            return                       # ya no está en el cementerio (comandante, exilio…)
        ctrl = perm.controller
        zone.remove(real)
        game.emit("leaves_graveyard", player=_owner(game, real) or ctrl, card=real)
        px = game._face_down_proxy(real, _owner(game, real) or ctrl, "cyberman")
        px.types = {"artifact", "creature"}
        px.subtypes = {"Cyberman"}
        npm = game.move_to_battlefield(px, ctrl)
        if npm is not None:
            npm.tapped = True
            game.log(f"{perm.name}: vuelve boca abajo y girada como un Cyberman 2/2")
    _trig(card, "death", cb)


@line("whenever this vehicle becomes crewed, up to one other target vehicle you control becomes an artifact creature "
      "until end of turn.")
def _mobilizer_mech(card, data, text, m):
    def crewed(game, perm):
        ctrl = perm.controller
        pool = [pm for pm in ctrl.battlefield if pm is not perm and pm.has_subtype("vehicle")
                and not pm.is_creature() and game.can_target(ctrl, pm)]

        def anim(pm):
            pm.temp_creature = True
            game.log(f"{perm.name}: {pm.name} es una criatura artefacto hasta el fin del turno")
        cd._choose_tgt(game, ctrl, sorted(pool, key=lambda x: -x.card.power), "Elegí otro Vehículo", anim,
                       allow_none=True)
    _on_crewed(card, crewed)


def _on_crewed(card, fn):
    """"Whenever this Vehicle becomes crewed": envuelve su habilidad de tripular."""
    abs_ = list(card.activated_abilities or ())
    for i, ab in enumerate(abs_):
        if str(ab.get("label", "")).startswith("Tripular"):
            eff = ab["effect"]

            def wrapped(game, ctrl, perm, targets=None, _e=eff):
                was = getattr(perm, "temp_creature", False)
                _e(game, ctrl, perm, targets)
                if not was and getattr(perm, "temp_creature", False):
                    game.stack.append(StackObject(ctrl, (lambda g, _p=perm: fn(g, _p)), source=perm,
                                                  label=f"crewed:{perm.name}", kind="trigger", perm=perm))
            abs_[i] = dict(ab, effect=wrapped)
    card.activated_abilities = tuple(abs_)
    card._on_crewed = fn


@line("at the beginning of each opponent's upkeep, ~ deals 2 damage to that player unless they sacrifice a creature "
      "of their choice.")
def _mogis(card, data, text, m):
    def cb(game, perm, active=None, **kw):
        o = active
        if o is None or o not in game.opponents(perm.controller) or o.lost:
            return
        crs = sorted(o.creatures(), key=lambda x: (not x.is_token, x.power + x.toughness))

        def dmg():
            game.deal_damage(perm, o, 2)
            game.log(f"{perm.name} le hace 2 de daño a {o.name}")

        def sac(pm):
            _sacrifice(game, pm, "sacrificio (Mogis)")
        if not crs:
            dmg()
            return
        if _human(game, o):
            cd._route_choice(game, o, lambda: cd._human_target_choice(
                game, o, "sacrifice", f"{perm.name}: sacrificá una criatura o recibí 2 de daño",
                [(f"Sacrificar {x.name} {x.power}/{x.toughness}", x) for x in crs] + [("Recibir 2 de daño", None)],
                lambda x: sac(x) if x is not None else dmg()), dmg)
            return
        if crs[0].is_token or (crs[0].power + crs[0].toughness <= 2 and o.life <= 10):
            sac(crs[0])
        else:
            dmg()
    _trig(card, "each_upkeep", cb)


@line("nonland cards in your hand have miracle {0}.")
def _molecule_man(card, data, text, m):
    card.hand_miracle = Cost(0, ())


@line("if this spell was kicked, it has split second.")
def _split_second_kicked(card, data, text, m):
    card.split_second_kicked = True


@line("you draw cards equal to the sacrificed creature's power, then you gain life equal to its toughness.")
def _momentous_fall(card, data, text, m):
    def res(game, ctrl, targets):
        me = getattr(game, "_resolving_card", None)
        lki = getattr(me, "_sac_lki", None) if me is not None else None
        if not lki:
            return
        p, t, _n = lki
        if p > 0:
            ctrl.draw(p, game)
        if t > 0:
            game.gain_life(ctrl, t)
        game.log(f"{ctrl.name} roba {max(0, p)} y gana {max(0, t)} vida ({_n})")
    card.on_cast_resolve = res
    card.tags = set(card.tags) | {"draw"}


@line("each creature you control gets +1/+0 for each time it has attacked this turn.")
def _moraug(card, data, text, m):
    old = card.static_mod

    def sm(src, tgt, _o=old):
        d = _o(src, tgt) if _o else None
        dp, dt = (d or (0, 0))
        if tgt.controller is src.controller and tgt.game is not None:
            ac = getattr(tgt, "_atk_count", None)
            if ac and ac[0] == tgt.game.turn:
                dp += ac[1]
        return (dp, dt) if (dp or dt) else d
    card.static_mod = sm


@line("whenever this creature deals combat damage to a player, you may have it deal that much damage to target "
      "creature that player controls.")
def _mordant_dragon(card, data, text, m):
    def cb(game, perm, defender=None, amount=0, **kw):
        if defender is None or not amount:
            return
        pool = sorted([pm for pm in defender.creatures() if game.can_target(perm.controller, pm)],
                      key=lambda pm: -sum(_val(pm)))
        cd._choose_tgt(game, perm.controller, pool, f"{perm.name}: elegí una criatura de {defender.name}",
                       lambda pm: game.deal_damage(perm, pm, amount), allow_none=True)
    _trig(card, "combat_damage_to_player", cb)


@line("whenever this creature attacks, attacking creatures get +1/+1 until end of turn. if a food entered the "
      "battlefield under your control this turn, untap those creatures and they get an additional +2/+2 until end "
      "of turn.")
def _motivated_pony(card, data, text, m):
    def cb(game, perm, **kw):
        ctrl = perm.controller
        atk = [pm for pm in ctrl.battlefield if pm.attacking is not None]
        es = ctrl.__dict__.get("_etb_subs")
        food = bool(es and es[0] == game.turn and "food" in es[1])
        for pm in atk:
            _eot_pump(game, pm, 3 if food else 1, 3 if food else 1)
            if food:
                pm.tapped = False
        game.log(f"{perm.name}: los atacantes reciben +{3 if food else 1}/+{3 if food else 1}"
                 + (" y se enderezan" if food else ""))
    _trig(card, "attacks", cb)


@line("whenever ~ attacks, draw cards equal to the number of cards in defending player's hand minus the number of "
      "cards in your hand. if you didn't draw cards this way, you may put a creature card from your hand onto the "
      "battlefield.")
def _mr_foxglove(card, data, text, m):
    def cb(game, perm, defender=None, **kw):
        ctrl = perm.controller
        dp = defender if isinstance(defender, Player) else getattr(defender, "controller", None)
        n = (len(dp.hand) - len(ctrl.hand)) if dp is not None else 0
        if n > 0:
            ctrl.draw(n, game)
            game.log(f"{perm.name}: {ctrl.name} roba {n}")
            return
        cands = sorted([c for c in ctrl.hand if c.is_creature()], key=lambda c: -(c.cost.cmc if c.cost else 0))

        def put(c):
            if c in ctrl.hand:
                ctrl.hand.remove(c)
                game.move_to_battlefield(c, ctrl)
                game.log(f"{ctrl.name} pone {c.name} en el campo ({perm.name})")
        cd._pick_card_from_zone(game, ctrl, cands, put, f"{perm.name}: ¿qué criatura ponés en el campo?",
                                kind="reanimate", allow_none=True)
    _trig(card, "attacks", cb)


def _pick_dir(game, ctrl, apply):
    """Elegir izquierda/derecha: humano por modal; el bot elige la dirección cuyo rival más
    cercano (al que tendría que atacar) tiene menos vida."""
    if _human(game, ctrl):
        cd._route_choice(game, ctrl, lambda: cd._choose_dir(game, ctrl, apply), lambda: apply("left"))
        return
    alive = [x for x in game.players if not x.lost]
    if ctrl not in alive or len(alive) < 2:
        apply("left")
        return
    i = alive.index(ctrl)
    lft, rgt = alive[(i + 1) % len(alive)], alive[(i - 1) % len(alive)]
    apply("left" if lft.life <= rgt.life else "right")


def _set_dir(game, perm, d):
    perm._attack_dir = d
    game.log(f"{perm.name}: se elige la dirección {'izquierda' if d == 'left' else 'derecha'}")


@line("when this enchantment enters and at the beginning of your upkeep, choose left or right.")
def _mystic_barrier_choose(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _pick_dir(game, ctrl, lambda d: _set_dir(game, perm, d)))
    _trig(card, "upkeep", lambda game, perm, **kw: _pick_dir(game, perm.controller,
                                                              lambda d: _set_dir(game, perm, d)))


@line("as ~ enters, choose left or right.")
def _pramikon_choose(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _pick_dir(game, ctrl, lambda d: _set_dir(game, perm, d)))


@pattern(r"each player may attack only the nearest opponent in the (?:last )?chosen direction and planeswalkers "
         r"controlled by that opponent\.")
def _attack_dir_rule(card, data, text, m):
    card.attack_dir_rule = True


@line("at the beginning of your upkeep, if a player has one or fewer cards in hand, this creature becomes prepared.")
def _naktamun(card, data, text, m):
    def cb(game, perm, **kw):
        if any(len(pl.hand) <= 1 for pl in game.players if not pl.lost):
            perm._prepared = True
            game.log(f"{perm.name} queda preparada")
    _trig(card, "upkeep", cb)


@line("whenever the final chapter ability of a saga you control resolves, each opponent loses x life and you gain x "
      "life, where x is that saga's mana value.")
def _narci(card, data, text, m):
    def cb(game, perm, subject=None, player=None, **kw):
        if player is not perm.controller or subject is None:
            return
        x = subject.card.cost.cmc if subject.card.cost else 0
        if not x:
            return
        for o in game.opponents(perm.controller):
            o.life -= x
        game.gain_life(perm.controller, x)
        game.log(f"{perm.name}: cada rival pierde {x} y {perm.controller.name} gana {x}")
    _trig(card, "saga_final", cb)


@line("relentless march — {x}, {t}, tap x untapped artifacts you control: target opponent loses x life.")
def _necron_overlord(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        x = getattr(game, "_ability_x", 0) or 0
        tgt = next((t for t in (targets or []) if isinstance(t, Player)), None)

        def drain(o):
            o.life -= x
            game.log(f"{perm.name}: {o.name} pierde {x} vida")
        if tgt is not None:
            drain(tgt)
        else:
            cd._pick_opponent(game, ctrl, drain)
    ab = {"cost": Cost(0, ()), "tap": True, "x_cost": True, "x_tap": "artifact",
          "label": "Relentless March: el rival pierde X vida", "effect": eff,
          "target_spec": "opp_player", "target_count": 1}
    card.activated_abilities = tuple(card.activated_abilities or ()) + (ab,)


@line("whenever ~ deals combat damage to a player or planeswalker, you may discard any number of cards. if you do, "
      "draw that many cards and add that much {r}. until end of turn, you don't lose this mana as steps and phases "
      "end.")
def _neheb(card, data, text, m):
    def go(game, perm):
        ctrl = perm.controller

        def done(sel):
            sel = [c for c in sel if c in ctrl.hand]
            if not sel:
                return
            for c in sel:
                ctrl.hand.remove(c)
                game.discard_card(ctrl, c)
            n = len(sel)
            ctrl.draw(n, game)
            ctrl.mana_pool += n            # maná flotante: se conserva hasta el fin del turno
            game.log(f"{perm.name}: {ctrl.name} descarta {n}, roba {n} y agrega {n} {{R}}")
        if _human(game, ctrl):
            cd._route_choice(game, ctrl, lambda: cd._multi_pick(
                game, ctrl, f"{perm.name}: descartá cualquier cantidad de cartas",
                [(c.name, c) for c in ctrl.hand], done), lambda: None)
        else:
            # el bot recicla tierras sobrantes y cartas que no puede pagar
            lands = sum(1 for pm in ctrl.battlefield if pm.card.is_land())
            done([c for c in ctrl.hand if (c.is_land() and lands >= 5)
                  or (c.cost is not None and c.cost.cmc > lands + 2)])
    _trig(card, "combat_damage_to_player", lambda game, perm, **kw: go(game, perm))
    _trig(card, "combat_damage_pw", lambda game, perm, **kw: go(game, perm))


@line("as long as you have seven or more cards in hand, you may pay {0} rather than pay cycling costs.")
def _new_perspectives(card, data, text, m):
    card.free_cycling_7 = 1


@line("when enchanted creature dies, you may put a creature card you own with lesser mana value from your hand or "
      "from the command zone onto the battlefield. if you do, return this card to the battlefield attached to that "
      "creature at the beginning of the next end step.",
      "when enchanted creature dies, you may put a creature card you own with lesser mana value from your hand or "
      "from the command zone onto the battlefield. if you do, return this card to the battlefield attached to that "
      "creature at the beginning of the ~ end step.")
def _next_of_kin(card, data, text, m):
    def cb(game, perm, subject=None, **kw):
        ctrl = perm.controller
        mv = subject.card.cost.cmc if (subject is not None and subject.card.cost) else 0
        aura_card = perm.card
        cands = [c for c in ctrl.hand if c.is_creature() and (c.cost.cmc if c.cost else 0) < mv]
        cands += [c for c in ctrl.command if c.is_creature() and (c.cost.cmc if c.cost else 0) < mv]
        cands.sort(key=lambda c: -(c.cost.cmc if c.cost else 0))
        if not cands:
            return

        def put(c):
            zone = ctrl.hand if c in ctrl.hand else ctrl.command if c in ctrl.command else None
            if zone is None:
                return
            zone.remove(c)
            npm = game.move_to_battlefield(c, ctrl)
            game.log(f"{perm.name}: {ctrl.name} pone {c.name} en el campo")
            if npm is None:
                return

            def ret(g, _c=aura_card, _h=npm):
                owner = next((pl for pl in g.players if any(x is _c for x in pl.graveyard)), None)
                if owner is None or not _alive(_h):
                    return
                owner.graveyard.remove(_c)
                g.emit("leaves_graveyard", player=owner, card=_c)
                _c._fx_attach_to = _h
                g.move_to_battlefield(_c, owner)
                g.log(f"{_c.name} vuelve al campo anexada a {_h.name}")
            game.delayed_end.append(ret)
        cd._pick_card_from_zone(game, ctrl, cands, put, f"{perm.name}: elegí una criatura de VM menor que {mv}",
                                kind="reanimate", allow_none=True)
    _trig(card, "enchanted_dies", cb)
    old = card.on_etb

    def etb(game, ctrl, perm, _o=old):
        h = card.__dict__.pop("_fx_attach_to", None)
        if h is not None and _alive(h):
            perm.enchanting = h            # vuelve anexada a esa criatura (no elige huésped)
            return
        if _o is not None:
            _o(game, ctrl, perm)
    card.on_etb = etb


@line("whenever ~ or another artifact creature you control dies, you may investigate.")
def _nick_valentine(card, data, text, m):
    def cb(game, perm, subject=None, player=None, **kw):
        if subject is None:
            return
        if not (subject is perm or (subject.controller is perm.controller and subject.is_creature()
                                    and "artifact" in subject.card.types)):
            return
        ctrl = perm.controller
        cd._human_may(game, ctrl, f"{perm.name}: ¿investigar?",
                      lambda: (cards.make_resource_token(game, ctrl, "Clue"), game.log(f"{ctrl.name} investiga")))
    _trig(card, "death", cb)


def _card_colors(card):
    from engine import _obj_colors
    return set(_obj_colors(card))


@line("when this creature enters, you may reveal x black cards in your hand. if you do, target creature gets -x/-x "
      "until end of turn.")
def _nightshade_assassin(card, data, text, m):
    def etb(game, ctrl, perm):
        blacks = [c for c in ctrl.hand if "B" in _card_colors(c)]
        if not blacks:
            return
        pool = sorted([pm for o in game.opponents(ctrl) for pm in o.creatures() if game.can_target(ctrl, pm)],
                      key=lambda pm: -sum(_val(pm)))

        def with_x(x):
            if x <= 0:
                return
            game.log(f"{ctrl.name} revela {x} carta(s) negra(s)")
            kill = [pm for pm in pool if pm.toughness <= x]
            order = (kill + [pm for pm in pool if pm not in kill]) if not _human(game, ctrl) else pool
            cd._choose_tgt(game, ctrl, order, f"{perm.name}: elegí la criatura que recibe -{x}/-{x}",
                           lambda pm: _eot_pump(game, pm, -x, -x))
        _choose_amount(game, ctrl, f"{perm.name}: ¿cuántas cartas negras revelás?", len(blacks),
                       len(blacks) if pool else 0, with_x)
    _etb(card, etb)


@line("whenever you attack with a creature an opponent owns, you gain 2 life and that player loses 2 life.")
def _nihiloor(card, data, text, m):
    def cb(game, perm, attacker=None, **kw):
        if attacker is None:
            return
        own = _owner(game, attacker)
        if own is None or own not in game.opponents(perm.controller):
            return
        game.gain_life(perm.controller, 2)
        own.life -= 2
        game.log(f"{perm.name}: {own.name} pierde 2 y {perm.controller.name} gana 2")
    _trig(card, "creature_attacks", cb)


@line('foods you control have "{t}, sacrifice this artifact: add one mana of any color."')
def _ninja_pizza(card, data, text, m):
    card.treasure_grant = (lambda pm: pm.has_subtype("food"))

    def etb(game, ctrl, perm):
        game._any_treasure_grant = True
    _etb(card, etb)


@line("all creatures able to block this creature or enchanted creature do so.")
def _noble_quarry(card, data, text, m):
    card.lure_all = True


@line("whenever ~ attacks, if you control three or more dragons, until end of turn, ~ becomes a dragon with base "
      "power and toughness 5/5 and gains flying.")
def _nogi(card, data, text, m):
    def cb(game, perm, **kw):
        if sum(1 for pm in perm.controller.battlefield if pm.has_subtype("dragon")) < 3:
            return
        perm.temp_subtypes = set(getattr(perm, "temp_subtypes", set()) or set()) | {"Dragon"}
        perm._temp_base = (game.turn, (5, 5))
        perm.temp_keywords.add("flying")
        game.log(f"{perm.name} se vuelve un Dragón 5/5 con vuelo")
    _trig(card, "attacks", cb)


@line("whenever this creature or another zombie enters, all non-zombie creatures get -1/-1 until end of turn.")
def _noxious_ghoul(card, data, text, m):
    def go(game, perm):
        for pl in game.players:
            for pm in pl.creatures():
                if not pm.has_subtype("zombie"):
                    _eot_pump(game, pm, -1, -1)
        game.log(f"{perm.name}: las criaturas no Zombie reciben -1/-1")
        game.sba()

    def cb(game, perm, subject=None, **kw):
        if subject is None or subject is perm or not subject.has_subtype("zombie"):
            return
        go(game, perm)
    _trig(card, "etb", cb)
    _etb(card, lambda game, ctrl, perm: go(game, perm))


@line("whenever ~ deals combat damage to a player, you may pay {2}{r}. if you do, destroy up to two target lands.")
def _numot(card, data, text, m):
    def cb(game, perm, defender=None, **kw):
        ctrl = perm.controller
        cost = parse_cost("2R")
        if not ctrl.can_pay(cost):
            return
        pool = sorted([pm for o in game.opponents(ctrl) for pm in o.battlefield
                       if pm.card.is_land() and game.can_target(ctrl, pm)],
                      key=lambda pm: ("basic" in pm.card.supertypes, len(pm.card.produces(pm, pm.controller) or {})
                                      if pm.card.produces else 0))

        def do():
            if not ctrl.pay(cost):
                return
            cd._choose_tgts(game, ctrl, pool, 2, f"{perm.name}: destruí hasta dos tierras",
                            lambda pm: game.destroy(pm, perm.name))
        if pool:
            cd._human_may(game, ctrl, f"{perm.name}: ¿pagar {{2}}{{R}} para destruir hasta dos tierras?", do)
    _trig(card, "combat_damage_to_player", cb)


@line("sonic booster — whenever ~ attacks, sacrifice any number of artifacts. when you sacrifice one or more "
      "artifacts this way, tap up to that many target creatures and draw that many cards.")
def _nyssa(card, data, text, m):
    def cb(game, perm, **kw):
        ctrl = perm.controller
        arts = [pm for pm in ctrl.battlefield if "artifact" in pm.card.types]

        def done(sel):
            sel = [pm for pm in sel if _alive(pm)]
            for pm in sel:
                _sacrifice(game, pm, "sacrificio (Sonic Booster)")
            n = len(sel)
            if not n:
                return
            pool = sorted([pm for o in game.opponents(ctrl) for pm in o.creatures()
                           if not pm.tapped and game.can_target(ctrl, pm)], key=lambda pm: -sum(_val(pm)))

            def reflexive(g):
                cd._choose_tgts(g, ctrl, pool, n, f"{perm.name}: girá hasta {n} criaturas",
                                lambda pm: setattr(pm, "tapped", True))
                ctrl.draw(n, g)
                g.log(f"{perm.name}: {ctrl.name} roba {n}")
            game.stack.append(StackObject(ctrl, reflexive, source=perm, label=f"trigger:{perm.name}:sonic",
                                          kind="trigger", perm=perm))
        if _human(game, ctrl):
            cd._route_choice(game, ctrl, lambda: cd._multi_pick(
                game, ctrl, f"{perm.name}: sacrificá cualquier cantidad de artefactos",
                [(pm.name, pm) for pm in arts], done), lambda: None)
        else:
            done([pm for pm in arts if pm.is_token and not pm.is_creature()
                  and not pm.has_subtype("treasure")])
    _trig(card, "attacks", cb)


@line("you may activate the loyalty abilities of planeswalkers you control twice each turn rather than only once.")
def _oath_of_teferi(card, data, text, m):
    card.loyalty_twice = 1


@line("at the beginning of combat on your turn, up to one target land you control becomes an x/x elemental creature "
      "with trample and haste until end of turn, where x is ~'s power. it's still a land.")
def _obuun(card, data, text, m):
    def cb(game, perm, **kw):
        ctrl = perm.controller
        x = max(0, perm.power)
        pool = [pm for pm in ctrl.battlefield if pm.card.is_land() and not pm.is_creature()
                and game.can_target(ctrl, pm)]
        pool.sort(key=lambda pm: (not pm.tapped,))
        if x <= 0:
            return

        def anim(pm):
            cd._eot_animate(game, pm, x, x, kws=("trample", "haste"), subtypes=("Elemental",))
            pm.summoning_sick = False
            game.log(f"{perm.name}: {pm.name} es una criatura Elemental {x}/{x} con arrollar y prisa")
        cd._choose_tgt(game, ctrl, pool, f"{perm.name}: elegí hasta una tierra", anim, allow_none=True)
    _trig(card, "begin_combat", cb)


@line("whenever a dragon you control attacks, tap target nonland permanent an opponent controls. that permanent "
      "doesn't untap during its controller's next untap step.")
def _ojutai(card, data, text, m):
    def cb(game, perm, attacker=None, **kw):
        if attacker is None or not attacker.has_subtype("dragon"):
            return
        ctrl = perm.controller
        pool = sorted([pm for o in game.opponents(ctrl) for pm in o.battlefield
                       if not pm.card.is_land() and game.can_target(ctrl, pm)],
                      key=lambda pm: (pm.tapped, -sum(_val(pm))))

        def tap(pm):
            pm.tapped = True
            pm.frozen = True
            game.log(f"{perm.name}: {pm.name} queda girada y no se endereza en su próximo enderezar")
        cd._choose_tgt(game, ctrl, pool, f"{perm.name}: girá un permanente no tierra rival", tap)
    _trig(card, "creature_attacks", cb)


@line("at the beginning of your upkeep, if ~ is in the command zone, you gain 2 life.")
def _oloro_cz(card, data, text, m):
    def cb(game, perm, player=None, **kw):
        if perm.card in perm.controller.command:
            game.gain_life(perm.controller, 2)
            game.log(f"{perm.name} (zona de mando): {perm.controller.name} gana 2 vida")
    card.cz_triggers = dict(getattr(card, "cz_triggers", None) or {})
    card.cz_triggers["upkeep"] = cb


@line("gravestorm")
def _gravestorm(card, data, text, m):
    card.gravestorm = True


@line("once during each of your turns, you may cast a spell from your hand or the top of your library without paying "
      "its mana cost.")
def _one_with_multiverse(card, data, text, m):
    card.free_cast_once_turn = True


@line("x can't be greater than the number of players in the game.")
def _x_max_players(card, data, text, m):
    card.x_max_fn = (lambda game, player: len(game.players))


@line("reveal cards from the top of your library until you reveal x land cards. put those land cards onto the "
      "battlefield tapped and the rest on the bottom of your library in a random order.")
def _open_the_way(card, data, text, m):
    def res(game, ctrl, targets):
        x = getattr(game, "spell_x", 0) or 0
        lands, rest = [], []
        while ctrl.library and len(lands) < x:
            c = ctrl.library.pop()
            (lands if c.is_land() else rest).append(c)
        for c in lands:
            pm = game.move_to_battlefield(c, ctrl)
            if pm is not None:
                pm.tapped = True
        game.rng.shuffle(rest)
        ctrl.library[0:0] = rest
        game.log(f"{ctrl.name} revela hasta {x} tierras: pone {len(lands)} en el campo giradas")
    _resolve_fx(card, res)
    card.tags = set(card.tags) | {"ramp"}


def _gain_control(game, new, pm):
    """Cambio de control permanente."""
    if not _alive(pm) or pm.controller is new:
        return
    old = pm.controller
    pm.card.__dict__.setdefault("_fx_owner", _owner(game, pm))
    old.battlefield.remove(pm)
    pm.controller = new
    new.battlefield.append(pm)
    pm.summoning_sick = True
    pm.attacking = None
    pm.blocking = []
    game.log(f"{new.name} gana el control de {pm.name}")


@line("choose left or right. starting with you and proceeding in the chosen direction, each player chooses a creature "
      "controlled by the next player in that direction. each player gains control of the creature they chose.")
def _order_of_succession(card, data, text, m):
    def res(game, ctrl, targets):
        def go(d):
            order = [ctrl]
            while True:
                nx = cd._next_player(game, order[-1], d)
                if nx is ctrl:
                    break
                order.append(nx)
            picks = []

            def step(i):
                if i >= len(order):
                    for who, pm in picks:
                        _gain_control(game, who, pm)
                    return
                who = order[i]
                nxt = cd._next_player(game, who, d)
                pool = sorted(nxt.creatures(), key=lambda pm: -sum(_val(pm)))
                if not pool:
                    step(i + 1)
                    return

                def chose(pm, _w=who):
                    picks.append((_w, pm))
                    step(i + 1)
                if _human(game, who):
                    cd._route_choice(game, who, lambda: cd._human_target_choice(
                        game, who, "etb_target", f"Elegí una criatura de {nxt.name}",
                        [(cd._tgt_label(game, pm), pm) for pm in pool], chose),
                        lambda: chose(pool[0]))
                else:
                    chose(pool[0])
            step(0)

        def bot_dir():
            # el bot elige la dirección donde el siguiente tiene la mejor criatura
            best = {d: max((sum(_val(pm)) for pm in cd._next_player(game, ctrl, d).creatures()), default=-1)
                    for d in ("left", "right")}
            return "left" if best["left"] >= best["right"] else "right"
        if _human(game, ctrl):
            cd._route_choice(game, ctrl, lambda: cd._choose_dir(game, ctrl, go), lambda: go(bot_dir()))
        else:
            go(bot_dir())
    card.on_cast_resolve = res


@line("vanishing")
def _vanishing_plain(card, data, text, m):
    card.vanishing = 1                 # sin N: los contadores de tiempo los pone su otra habilidad


@line("if turning a face-down permanent face up causes a triggered ability of a permanent you control to trigger, "
      "that ability triggers an additional time.")
def _panoptic_projektor(card, data, text, m):
    card.face_up_trig_extra = 1


@line("whenever ~ or another dinosaur you control enters, you may discover x, where x is that creature's toughness. "
      "do this only once each turn.")
def _pantlaza(card, data, text, m):
    def go(game, perm, ent):
        if getattr(perm, "_pantlaza_turn", None) == game.turn:
            return
        x = max(0, ent.toughness)
        ctrl = perm.controller

        def do():
            perm._pantlaza_turn = game.turn
            game.discover(ctrl, x)
        cd._human_may(game, ctrl, f"{perm.name}: ¿descubrir {x}?", do)

    def cb(game, perm, subject=None, **kw):
        if subject is None or subject is perm or subject.controller is not perm.controller \
                or not subject.has_subtype("dinosaur"):
            return
        go(game, perm, subject)
    _trig(card, "etb", cb)
    _etb(card, lambda game, ctrl, perm: go(game, perm, perm))


@line("whenever a player casts a spell of the chosen color, you may gain 1 life.")
def _paradise_plume(card, data, text, m):
    def cb(game, perm, card=None, **kw):
        cc = getattr(perm, "chosen_color", None)
        if card is None or not cc or cc not in _card_colors(card):
            return
        cd._human_may(game, perm.controller, f"{perm.name}: ¿ganar 1 vida?",
                      lambda: game.gain_life(perm.controller, 1))
    _trig(card, "any_cast", cb)


@line("return target creature you control and target creature you don't control to their owners' hands.")
def _peel_from_reality(card, data, text, m):
    def res(game, ctrl, targets):
        mine = [t for t in (targets or []) if isinstance(t, Permanent) and t.controller is ctrl]
        theirs = [t for t in (targets or []) if isinstance(t, Permanent) and t.controller is not ctrl]
        own_pool = sorted([pm for pm in ctrl.creatures() if game.can_target(ctrl, pm)],
                          key=lambda pm: (pm.card.on_etb is None, sum(_val(pm))))
        opp_pool = sorted([pm for o in game.opponents(ctrl) for pm in o.creatures() if game.can_target(ctrl, pm)],
                          key=lambda pm: -sum(_val(pm)))

        def second(a):
            def both(b):
                for x in (a, b):
                    if x is not None:
                        _bounce(game, x)
            if theirs:
                both(theirs[0])
            elif opp_pool:
                cd._choose_tgt(game, ctrl, opp_pool, "Elegí la criatura que no controlás", both)
        if not own_pool or not (theirs or opp_pool):
            return                          # requiere ambos objetivos
        if mine:
            second(mine[0])
        else:
            cd._choose_tgt(game, ctrl, own_pool, "Elegí una criatura que controlás", second)
    card.on_cast_resolve = res


@line("when this creature enters, you get an amount of {e} equal to the greatest power among creatures you control.")
def _peema(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _gain_energy(
        game, ctrl, max((max(0, pm.power) for pm in ctrl.creatures()), default=0)))
