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


@line("this artifact enters under the control of an opponent of your choice.")
def _pendant_of_prosperity(card, data, text, m):
    def etb(game, ctrl, perm):
        opps = [o for o in game.opponents(ctrl) if not o.lost]
        if not opps:
            return
        card.__dict__["_fx_owner"] = ctrl            # el dueño sigue siendo quien la lanzó

        def give(o):
            if _alive(perm) and perm.controller is not o:
                perm.controller.battlefield.remove(perm)
                perm.controller = o
                o.battlefield.append(perm)
                game.log(f"{perm.name} entra bajo el control de {o.name}")
        if _human(game, ctrl) and len(opps) > 1:
            cd._route_choice(game, ctrl, lambda: cd._human_target_choice(
                game, ctrl, "player_target", f"{perm.name}: ¿qué rival la controla?",
                [(f"{o.name} ({o.life} de vida)", o) for o in opps], give), lambda: give(opps[0]))
        else:
            give(min(opps, key=lambda o: (sum(max(0, c.power) for c in o.creatures()), -o.life)))
    _etb(card, etb)


@line("whenever ~ deals combat damage to a player, add that much mana of any one color. until end of turn, you don't "
      "lose this mana as steps and phases end.")
def _photon(card, data, text, m):
    def cb(game, perm, amount=0, **kw):
        if amount > 0:
            perm.controller.mana_pool += amount
            game.log(f"{perm.name}: {perm.controller.name} agrega {amount} maná")
    _trig(card, "combat_damage_to_player", cb)


@line("as this artifact enters, pay any amount of life.")
def _phyrexian_processor(card, data, text, m):
    def etb(game, ctrl, perm):
        hi = max(0, ctrl.life - 1)

        def pay(n):
            n = max(0, min(n, ctrl.life - 1)) if ctrl.life > 0 else 0
            perm._life_paid = n
            if n:
                ctrl.life -= n
            game.log(f"{ctrl.name} paga {n} de vida por {perm.name}")
        _choose_amount(game, ctrl, f"{perm.name}: ¿cuánta vida pagás?", hi,
                       max(0, min(10, ctrl.life - 20)), pay)
    _etb(card, etb)

    def eff(game, ctrl, perm, targets):
        x = getattr(perm, "_life_paid", 0) or 0
        cards.make_token(game, ctrl, "Phyrexian Minion", x, x, subtypes=("Phyrexian", "Minion"), colors=("B",))
        game.log(f"{perm.name}: ficha Phyrexian Minion {x}/{x}")
    abs_ = list(card.activated_abilities or ())
    for i, ab in enumerate(abs_):
        if "Phyrexian Minion" in str(ab.get("label", "")):
            abs_[i] = dict(ab, effect=eff)
            break
    else:
        abs_.append({"cost": Cost(4, ()), "tap": True, "label": "Crear un Phyrexian Minion X/X", "effect": eff,
                     "target_spec": None, "target_count": 1})
    card.activated_abilities = tuple(abs_)


_NONBASIC_LAND_TYPES = ("Cave", "Desert", "Gate", "Lair", "Locus", "Mine", "Power-Plant", "Sphere", "Tower", "Urza's")


@line("this land is every nonbasic land type.")
def _planar_nexus(card, data, text, m):
    card.subtypes = set(card.subtypes) | set(_NONBASIC_LAND_TYPES)


@line("flashback—tap an untapped white creature you control.")
def _prismatic_strands_fb(card, data, text, m):
    card.gy_play = {"mode": "flashback", "cost": Cost(0, ()), "after": "exile", "tap_creature": "W"}


@line("as long as this creature is untapped, it has protection from artifacts and from each color.")
def _pristine_angel(card, data, text, m):
    card.cond_prot = (lambda pm: {"artifacts", "each color"} if not pm.tapped else set())


@line("replicate—tap an untapped horror you control.")
def _psionic_ritual_replicate(card, data, text, m):
    card._replicate_tap = "horror"


def _on_equip(card, fn):
    """"As this Equipment becomes attached to a creature, …": corre fn(game, ctrl, perm, host)
    cada vez que se anexa a una criatura nueva (envuelve sus habilidades de equipar)."""
    abs_ = list(card.activated_abilities or ())
    for i, ab in enumerate(abs_):
        if str(ab.get("label", "")).startswith("Equipar") or ab.get("_reconfig_attach"):
            eff = ab["effect"]

            def wrapped(game, ctrl, perm, targets=None, _e=eff):
                before = getattr(perm, "enchanting", None)
                _e(game, ctrl, perm, targets)
                h = getattr(perm, "enchanting", None)
                if h is not None and h is not before:
                    fn(game, ctrl, perm, h)
            abs_[i] = dict(ab, effect=wrapped)
    card.activated_abilities = tuple(abs_)


@line("as this equipment becomes attached to a creature, choose a creature card name and a creature type.")
def _psychic_paper(card, data, text, m):
    def chose(game, ctrl, perm, host):
        game._any_eq_set = True
        types = {}
        for pl in game.players:
            for pm in pl.creatures():
                for st in pm.card.subtypes:
                    types[st] = types.get(st, 0) + (2 if pl is ctrl else 1)
        names = sorted({pm.card.name for pl in game.players for pm in pl.creatures()}
                       | {c.name for pl in game.players for c in pl.graveyard if c.is_creature()})
        best_t = max(types, key=types.get) if types else "Human"

        def set_type(t):
            perm._eq_set_type = t
            game.log(f"{perm.name}: tipo elegido {t}")

        def set_name(n):
            perm._eq_set_name = n
            game.log(f"{perm.name}: nombre elegido {n}")
            if _human(game, ctrl):
                tops = sorted(types, key=lambda k: -types[k])[:15] or ["Human"]
                cd._human_target_choice(game, ctrl, "creature_type", f"{perm.name}: elegí un tipo de criatura",
                                        [(t, t) for t in tops], set_type)
            else:
                set_type(best_t)
        if _human(game, ctrl):
            cd._route_choice(game, ctrl, lambda: cd._human_target_choice(
                game, ctrl, "card_name", f"{perm.name}: elegí un nombre de carta de criatura",
                [(n, n) for n in names[:30]] or [(host.card.name, host.card.name)], set_name),
                lambda: (set_name(host.card.name)))
        else:
            set_name(host.card.name)
    _on_equip(card, chose)


@line("converge — ~ deals x damage to each creature, where x is the number of colors of mana spent to cast this spell.")
def _radiant_flames(card, data, text, m):
    def res(game, ctrl, targets):
        me = getattr(game, "_resolving_card", None)
        x = len(set(getattr(me, "_colors_spent", None) or []) & set("WUBRG")) if me is not None else 0
        for pl in game.players:
            for pm in list(pl.creatures()):
                game.deal_damage(None, pm, x)
        game.log(f"{card.name}: {x} de daño a cada criatura")
        game.sba()
    card.on_cast_resolve = res
    card.tags = set(card.tags) | {"wipe"}


@line("the first spell you cast each turn that mana from a treasure was spent to cast has cascade.")
def _rain_of_riches(card, data, text, m):
    def cb(game, perm, card=None, player=None, **kw):
        ctrl = perm.controller
        if card is None or not getattr(card, "_treasure_spent", False):
            return
        if getattr(ctrl, "_ror_turn", None) == game.turn:
            return
        ctrl._ror_turn = game.turn
        game.log(f"{perm.name}: {card.name} tiene cascada")
        cd._cascade_effect(card.cost.cmc if card.cost else 0)(game, ctrl)
    _trig(card, "cast", cb)


@line("you can't cast ~ unless an opponent lost life this turn.")
def _rakdos(card, data, text, m):
    card.cast_only_if = (lambda game, player: any(getattr(o, "life_lost_turn", None) == game.turn
                                                  for o in game.opponents(player)))


@line("when this creature enters, destroy any number of target artifacts and/or enchantments with total mana value x "
      "or less.")
def _yao_guai(card, data, text, m):
    def etb(game, ctrl, perm):
        x = getattr(perm.card, "_cast_x", 0) or 0
        pool = [pm for pl in game.players for pm in pl.battlefield
                if pm.card.types & {"artifact", "enchantment"} and game.can_target(ctrl, pm)]

        def mv(pm):
            return pm.card.cost.cmc if pm.card.cost else 0
        if _human(game, ctrl):
            def step(left, chosen):
                opts = [pm for pm in pool if pm not in chosen and mv(pm) <= left and _alive(pm)]
                if not opts:
                    done(chosen)
                    return
                cd._human_target_choice(game, ctrl, "etb_target", f"{perm.name}: elegí artefactos/encantamientos "
                                        f"(quedan {left} de valor de maná)",
                                        [(cd._tgt_label(game, pm), pm) for pm in opts],
                                        lambda pm: step(left - mv(pm), chosen + [pm]), allow_none=True,
                                        on_none=lambda: done(chosen))

            def done(chosen):
                for pm in chosen:
                    game.destroy(pm, perm.name)
            cd._route_choice(game, ctrl, lambda: step(x, []), lambda: None)
            return
        left, chosen = x, []
        for pm in sorted([q for q in pool if q.controller is not ctrl], key=lambda q: -mv(q)):
            if mv(pm) <= left:
                chosen.append(pm)
                left -= mv(pm)
        for pm in chosen:
            game.destroy(pm, perm.name)
    _etb(card, etb)


def _force_attack(game, pm, target):
    """"<pm> attacks <target> this turn/combat if able"."""
    pm.must_attack = True
    pm._must_attack_target = (game.turn, target)


@line("when this creature enters, target creature attacks target opponent this turn if able.")
def _ravener(card, data, text, m):
    def etb(game, ctrl, perm):
        ap = game.ap()
        pool = [pm for pl in game.players for pm in pl.creatures() if game.can_target(ctrl, pm)]
        # el bot fuerza a una criatura del jugador activo (rival) a atacar a OTRO rival
        cands = sorted([pm for pm in pool if pm.controller is ap and ap is not ctrl],
                       key=lambda pm: -pm.power) if not _human(game, ctrl) else pool

        def chose_cr(pm):
            opps = [o for o in game.opponents(ctrl) if not o.lost]

            def chose_o(o):
                if o in game.opponents(pm.controller):
                    _force_attack(game, pm, o)
                    game.log(f"{perm.name}: {pm.name} ataca a {o.name} este turno si puede")
            if _human(game, ctrl):
                cd._human_target_choice(game, ctrl, "player_target", f"¿A qué rival ataca {pm.name}?",
                                        [(o.name, o) for o in opps], chose_o)
            else:
                others = [o for o in opps if o is not pm.controller]
                if others:
                    chose_o(max(others, key=lambda o: sum(max(0, c.power) for c in o.creatures())))
        cd._choose_tgt(game, ctrl, cands, f"{perm.name}: elegí la criatura que debe atacar", chose_cr)
    _etb(card, etb)


@line("when this creature enters, it deals x damage divided as you choose among up to x target creatures, where x is "
      "its power. each of those creatures deals damage equal to its power to this creature.")
def _ravenous_gigantotherium(card, data, text, m):
    def etb(game, ctrl, perm):
        x = max(0, perm.power)
        pool = [pm for pl in game.players for pm in pl.creatures() if pm is not perm and game.can_target(ctrl, pm)]
        hit = []

        def finish():
            for pm, n in hit:
                if _alive(pm):
                    game.deal_damage(perm, pm, n)
            for pm, _n in hit:
                if _alive(pm) and _alive(perm) and pm.power > 0:
                    game.deal_damage(pm, perm, pm.power)
            game.sba()
        if not x or not pool:
            return
        if _human(game, ctrl):
            def step(left):
                opts = [pm for pm in pool if not any(pm is h for h, _ in hit) and _alive(pm)]
                if left <= 0 or len(hit) >= x or not opts:
                    finish()
                    return

                def chose(pm):
                    def amt(k):
                        hit.append((pm, k))
                        step(left - k)
                    cd._human_target_choice(game, ctrl, "amount", f"¿Cuánto daño a {pm.name}? (quedan {left})",
                                            [(str(k), k) for k in range(left, 0, -1)], amt)
                cd._human_target_choice(game, ctrl, "etb_target", f"{perm.name}: repartí {x} de daño (quedan {left})",
                                        [(cd._tgt_label(game, pm), pm) for pm in opts], chose, allow_none=bool(hit),
                                        on_none=finish)
            cd._route_choice(game, ctrl, lambda: step(x), lambda: None)
            return
        left = x
        for pm in sorted([q for q in pool if q.controller is not ctrl], key=lambda q: -sum(_val(q))):
            need = 1 if perm.has("deathtouch") else max(1, pm.toughness - pm.damage)
            if need <= left:
                hit.append((pm, need))
                left -= need
            if left <= 0:
                break
        if left and hit:
            hit[0] = (hit[0][0], hit[0][1] + left)
        finish()
    _etb(card, etb)


@line("when this creature enters, you may sacrifice up to three zombies. when you sacrifice one or more zombies this "
      "way, each opponent sacrifices that many creatures of their choice.")
def _ravenous_rotbelly(card, data, text, m):
    def etb(game, ctrl, perm):
        zs = [pm for pm in ctrl.creatures() if pm.has_subtype("zombie")]

        def done(sel):
            sel = [pm for pm in sel if _alive(pm)][:3]
            for pm in sel:
                _sacrifice(game, pm, "sacrificio (Ravenous Rotbelly)")
            n = len(sel)
            if not n:
                return

            def refl(g):
                for o in g.opponents(ctrl):
                    for _ in range(n):
                        cd._human_or_auto_sacrifice(g, o, prompt=f"{perm.name}: sacrificá una criatura")
                g.log(f"{perm.name}: cada rival sacrifica {n} criatura(s)")
            game.stack.append(StackObject(ctrl, refl, source=perm, label=f"trigger:{perm.name}:refl",
                                          kind="trigger", perm=perm))
        if _human(game, ctrl):
            cd._route_choice(game, ctrl, lambda: cd._multi_pick(
                game, ctrl, f"{perm.name}: sacrificá hasta tres Zombies", [(pm.name, pm) for pm in zs],
                lambda sel: done(list(sel)[:3])), lambda: None)
        else:
            opp_cr = max((len(o.creatures()) for o in game.opponents(ctrl)), default=0)
            fodder = sorted([pm for pm in zs if pm is not perm and (pm.is_token or pm.power <= 2)],
                            key=lambda pm: pm.power + pm.toughness)
            done(fodder[:min(3, opp_cr)])
    _etb(card, etb)


@pattern(r"at the beginning of combat on your turn, choose an opponent at random\. (?:this creature|~) attacks that "
         r"player this combat if able\.")
def _attack_random_opp(card, data, text, m):
    def cb(game, perm, **kw):
        opps = [o for o in game.opponents(perm.controller) if not o.lost]
        if not opps:
            return
        o = game.rng.choice(opps)
        _force_attack(game, perm, o)
        game.log(f"{perm.name} debe atacar a {o.name} este combate (al azar)")
    _trig(card, "begin_combat", cb)


@line("whenever this creature deals combat damage to a player, that player loses half their life, rounded down.")
def _raving_dead(card, data, text, m):
    def cb(game, perm, defender=None, **kw):
        if defender is None or defender.lost:
            return
        n = max(0, defender.life) // 2
        if n:
            defender.life -= n
            game.log(f"{perm.name}: {defender.name} pierde {n} (la mitad de su vida)")
    _trig(card, "combat_damage_to_player", cb)


@line("whenever this creature or equipped creature attacks, you get {e}, then it gets +x/+x until end of turn, where x "
      "is the amount of {e} you have.")
def _razorfield_ripper(card, data, text, m):
    def cb(game, perm, **kw):
        ctrl = perm.controller
        att = getattr(game, "_trigger_subject", None) or perm
        if getattr(perm, "enchanting", None) is not None and att is not perm.enchanting:
            att = perm.enchanting
        _gain_energy(game, ctrl, 1)
        x = getattr(ctrl, "energy", 0)
        if _alive(att):
            _eot_pump(game, att, x, x)
            game.log(f"{perm.name}: {att.name} recibe +{x}/+{x}")
    _trig(card, "attacks", cb)


@pattern(r"reconfigure(?:—| )(.+?)\.?")
def _reconfigure(card, data, text, m):
    """Reconfigure: anexarse a una criatura tuya (deja de ser criatura) o desanexarse; solo como
    conjuro. Costes: "{N}" o "Pay {2} or {E}{E}{E}"."""
    raw = m.group(1).strip()
    costs = []
    for part in re.split(r"\s+or\s+", re.sub(r"^pay\s+", "", raw)):
        part = part.strip().rstrip(".")
        ne = part.count("{e}")
        if ne and not re.sub(r"\{e\}", "", part).strip():
            costs.append((Cost(0, ()), ne))
        else:
            syms = re.findall(r"\{([wubrgc0-9]+)\}", part)
            if syms:
                costs.append((parse_cost(cd.mana_cost_to_str("".join("{" + s + "}" for s in syms))), 0))
    if not costs:
        return
    card.reconfigure = True

    def attach(game, ctrl, perm, targets=None):
        pool = [pm for pm in ctrl.creatures() if pm is not perm and pm is not getattr(perm, "enchanting", None)]
        pool.sort(key=lambda x: (x.power, x.toughness), reverse=True)

        def do(t):
            if _alive(t) and _alive(perm):
                perm.attacking = None
                perm.enchanting = t
                game.log(f"{ctrl.name}: {perm.name} se reconfigura y se anexa a {t.name}")
                game.sba()
        cd._choose_tgt(game, ctrl, pool, f"Reconfigurar {perm.name}: elegí una criatura", do)

    def detach(game, ctrl, perm, targets=None):
        if getattr(perm, "enchanting", None) is not None:
            perm.enchanting = None
            game.log(f"{ctrl.name}: {perm.name} se desanexa (vuelve a ser criatura)")
    # se reemplaza el "Equipar" genérico que el parser le pone a todo Equipo
    abs_ = [ab for ab in (card.activated_abilities or ()) if ab.get("label") != "Equipar"]
    for c, ne in costs:
        lab = "Reconfigurar" + (f" ({'{E}' * ne})" if ne else "")
        base = {"cost": c, "tap": False, "target_spec": None, "target_count": 1, "sorcery_speed": True,
                "energy": ne}
        abs_.append(dict(base, label=lab + ": anexar", effect=attach, _reconfig_attach=True,
                         only_if=None))
        abs_.append(dict(base, label=lab + ": desanexar", effect=detach))
    card.activated_abilities = tuple(abs_)


@line("put target permanent you own on the bottom of your library. reveal cards from the top of your library until "
      "you reveal a card that shares a card type with that permanent. put that card onto the battlefield and the rest "
      "on the bottom of your library in a random order.")
def _reality_scramble(card, data, text, m):
    _TYPES = ("artifact", "creature", "enchantment", "land", "planeswalker", "battle")

    def res(game, ctrl, targets):
        def go(pm):
            if not _alive(pm):
                return
            types = set(pm.card.types) & set(_TYPES)
            if getattr(pm.card, "_real", None) is not None:
                types = set(pm.card._real.types) & set(_TYPES) or types
            pm.controller.battlefield.remove(pm)
            game.note_departure(pm, "library")
            game.emit("other_leaves", perm=pm)
            if pm.card.on_leave:
                pm.card.on_leave(game, ctrl, pm)
            if not pm.is_token:
                real = getattr(pm.card, "_real", None) or pm.card
                ctrl.library.insert(0, real)
            game.log(f"{ctrl.name} pone {pm.name} en el fondo de su biblioteca")
            rest, hit = [], None
            while ctrl.library:
                c = ctrl.library.pop()
                if set(c.types) & types:
                    hit = c
                    break
                rest.append(c)
            if hit is not None:
                game.move_to_battlefield(hit, ctrl)
                game.log(f"{ctrl.name} revela {hit.name} y la pone en el campo")
            game.rng.shuffle(rest)
            ctrl.library[0:0] = rest
        tg = next((t for t in (targets or []) if isinstance(t, Permanent) and _owner(game, t) is ctrl), None)
        if tg is not None:
            go(tg)
            return
        pool = sorted([pm for pm in ctrl.battlefield if _owner(game, pm) is ctrl and game.can_target(ctrl, pm)],
                      key=lambda pm: (pm.card.cost.cmc if pm.card.cost else 0, pm.is_token))
        cd._choose_tgt(game, ctrl, pool, "Elegí un permanente tuyo para el fondo de la biblioteca", go)
    card.on_cast_resolve = res


@line("retrace")
def _retrace(card, data, text, m):
    if card.cost is not None:
        card.gy_play = {"mode": "retrace", "cost": card.cost, "after": "graveyard", "discard": "land"}


@line("{10}, {t}, sacrifice ~: search your library for any number of praetor cards, put them onto the battlefield, "
      "then shuffle.")
def _realmbreaker(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        pr = [c for c in ctrl.library if "praetor" in {s.lower() for s in c.subtypes}]

        def done(sel):
            for c in sel:
                if c in ctrl.library:
                    ctrl.library.remove(c)
                    game.move_to_battlefield(c, ctrl)
                    game.log(f"{ctrl.name} pone {c.name} en el campo")
            game.rng.shuffle(ctrl.library)
        if _human(game, ctrl) and pr:
            cd._multi_pick(game, ctrl, "Elegí Praetors de tu biblioteca", [(c.name, c) for c in pr], done)
        else:
            done(pr)
    ab = {"cost": Cost(10, ()), "tap": True, "sacrifice_self": True, "label": "Buscar Praetors", "effect": eff,
          "target_spec": None, "target_count": 1}
    card.activated_abilities = tuple(card.activated_abilities or ()) + (ab,)


@line("~ deals damage to target spell's controller equal to that spell's mana value.")
def _refuse(card, data, text, m):
    def res(game, ctrl, targets):
        obj = next((t for t in (targets or []) if isinstance(t, StackObject)), None)
        if obj is None:
            spells = [o for o in game.stack if str(getattr(o, "label", "")).startswith("spell:")
                      and o.controller is not ctrl]
            obj = spells[-1] if spells else None
        if obj is None:
            return
        src = getattr(obj, "source", None)
        n = src.cost.cmc if getattr(src, "cost", None) is not None else 0
        if n:
            game.deal_damage(None, obj.controller, n)
            game.log(f"{card.name}: {n} de daño a {obj.controller.name}")
    card.on_cast_resolve = res
    card.target_spec = "stack_spell"


@line("when this creature becomes renowned, you may search your library for an equipment card, reveal it, put it into "
      "your hand, then shuffle.")
def _relic_seeker(card, data, text, m):
    def cb(game, perm, **kw):
        ctrl = perm.controller
        eqs = [c for c in ctrl.library if "equipment" in {s.lower() for s in c.subtypes}]

        def put(c):
            if c in ctrl.library:
                ctrl.library.remove(c)
                ctrl.hand.append(c)
                game.log(f"{ctrl.name} busca {c.name}")
            game.rng.shuffle(ctrl.library)
        if eqs:
            cd._pick_card_from_zone(game, ctrl, eqs, put, f"{perm.name}: elegí un Equipo", kind="tutor",
                                    allow_none=True)
    _trig(card, "renowned", cb)


@line("redistribute any number of players' life totals.")
def _reverse_the_sands(card, data, text, m):
    def res(game, ctrl, targets):
        alive = [p for p in game.players if not p.lost and not p.__dict__.get("_life_lock")]
        if _human(game, ctrl):
            def chosen(sel):
                sel = [p for p in sel if p in alive]
                totals = [p.life for p in sel]
                out = {}

                def assign(i, left):
                    if i >= len(sel):
                        for p, v in out.items():
                            p.life = v
                        game.log("Se redistribuyen los totales de vida: "
                                 + ", ".join(f"{p.name} {v}" for p, v in out.items()))
                        return
                    p = sel[i]

                    def take(v, _p=p):
                        out[_p] = v
                        lst = list(left)
                        lst.remove(v)
                        assign(i + 1, lst)
                    cd._human_target_choice(game, ctrl, "amount", f"¿Qué total de vida recibe {p.name}?",
                                            [(str(v), v) for v in sorted(set(left), reverse=True)], take)
                assign(0, totals)
            cd._route_choice(game, ctrl, lambda: cd._multi_pick(
                game, ctrl, "Elegí los jugadores cuyos totales de vida se redistribuyen",
                [(f"{p.name} ({p.life})", p) for p in alive], chosen), lambda: None)
            return
        best = max(alive, key=lambda p: p.life)
        if best is not ctrl and best.life > ctrl.life:
            a, b = ctrl.life, best.life
            ctrl.life, best.life = b, a
            game.log(f"{ctrl.name} intercambia su vida ({a}) con {best.name} ({b})")
    card.on_cast_resolve = res


def _multicolored(pm_or_card):
    c = getattr(pm_or_card, "card", pm_or_card)
    return len(_card_colors(c) & set("WUBRG")) >= 2


@line("other multicolored creatures you control get +1/+0.")
def _rienne_anthem(card, data, text, m):
    old = card.static_mod

    def sm(src, tgt, _o=old):
        d = _o(src, tgt) if _o else None
        if tgt is not src and tgt.controller is src.controller and _multicolored(tgt):
            d = d or (0, 0)
            return (d[0] + 1, d[1])
        return d
    card.static_mod = sm


@line("whenever another multicolored creature you control dies, return it to its owner's hand at the beginning of the "
      "next end step.")
def _rienne_return(card, data, text, m):
    def cb(game, perm, subject=None, **kw):
        if subject is None or subject is perm or subject.controller is not perm.controller or subject.is_token \
                or not _multicolored(subject):
            return
        real = getattr(subject.card, "_real", None) or subject.card

        def ret(g, _c=real):
            for pl in g.players:
                if any(x is _c for x in pl.graveyard):
                    pl.graveyard.remove(_c)
                    g.emit("leaves_graveyard", player=pl, card=_c)
                    (_owner(g, _c) or pl).hand.append(_c)
                    g.log(f"{_c.name} vuelve a la mano de su dueño ({perm.name})")
                    return
        game.delayed_end.append(ret)
    _trig(card, "death", cb)


@line("at the beginning of the draw step of enchanted creature's controller, that player draws an additional card.")
def _righteous_authority(card, data, text, m):
    card.draw_step_extra = (lambda game, pm, active: 1 if getattr(pm, "enchanting", None) is not None
                            and pm.enchanting.controller is active else 0)


@line("at the beginning of each other player's draw step, that player draws an additional card.")
def _well_of_ideas(card, data, text, m):
    card.draw_step_extra = (lambda game, pm, active: 1 if active is not pm.controller else 0)


@line("return all nonland permanents target player controls to their owner's hand.")
def _rivers_rebuke(card, data, text, m):
    def res(game, ctrl, targets):
        def go(pl):
            for pm in [x for x in pl.battlefield if not x.card.is_land()]:
                _bounce(game, pm)
            game.log(f"Todos los permanentes no tierra de {pl.name} vuelven a la mano")
        tp = next((t for t in (targets or []) if isinstance(t, Player)), None)
        if tp is not None:
            go(tp)
            return
        cd._pick_player(game, ctrl, go, include_self=False,
                        bot=lambda cs: max(cs, key=lambda o: sum(sum(_val(pm)) + (pm.card.cost.cmc if pm.card.cost else 0)
                                                                 for pm in o.battlefield if not pm.card.is_land())))
    card.on_cast_resolve = res
    card.tags = set(card.tags) | {"removal"}


@line("whenever one or more creatures attack, you may pay {1}{r}. if you do, creatures attacking your opponents and/or "
      "planeswalkers they control get +2/+0 until end of turn.")
def _roar_of_resistance(card, data, text, m):
    def cb(game, perm, attacker=None, **kw):
        ctrl = perm.controller
        cost = parse_cost("1R")
        decl = [a for a in (getattr(game, "_last_declared", None) or []) if a.attacking is not None and _alive(a)]
        mine = [a for a in decl if game._def_player(a) in game.opponents(ctrl)]
        if not mine or not ctrl.can_pay(cost):
            return

        def do():
            if ctrl.pay(cost):
                for a in mine:
                    _eot_pump(game, a, 2, 0)
                game.log(f"{perm.name}: las criaturas que atacan a rivales de {ctrl.name} reciben +2/+0")
        if _human(game, ctrl):
            cd._human_may(game, ctrl, f"{perm.name}: ¿pagar {{1}}{{R}} para +2/+0?", do)
        elif attacker is ctrl:
            do()
    _trig(card, "any_attack", cb)


@line("when this creature enters, you get an amount of {e} equal to the number of artifact creatures you control.")
def _robobrain(card, data, text, m):
    _etb(card, lambda game, ctrl, perm: _gain_energy(
        game, ctrl, sum(1 for pm in ctrl.creatures() if "artifact" in pm.card.types)))


@line("this vehicle gets +1/+1 for each hamster you control.")
def _rolling_hamsphere(card, data, text, m):
    old = card.static_mod

    def sm(src, tgt, _o=old):
        d = _o(src, tgt) if _o else None
        if tgt is src:
            n = sum(1 for pm in src.controller.battlefield if pm.has_subtype("hamster"))
            if n:
                d = d or (0, 0)
                return (d[0] + n, d[1] + n)
        return d
    card.static_mod = sm


@line("choose two target creatures controlled by different players. return those creatures to their owners' hands.")
def _run_away_together(card, data, text, m):
    def res(game, ctrl, targets):
        tg = [t for t in (targets or []) if isinstance(t, Permanent) and _alive(t)]
        if len(tg) >= 2 and tg[0].controller is not tg[1].controller:
            for t in tg[:2]:
                _bounce(game, t)
            return
        own = sorted([pm for pm in ctrl.creatures() if game.can_target(ctrl, pm)],
                     key=lambda pm: (pm.card.on_etb is None, sum(_val(pm))))
        opp = sorted([pm for o in game.opponents(ctrl) for pm in o.creatures() if game.can_target(ctrl, pm)],
                     key=lambda pm: -sum(_val(pm)))
        allc = [pm for pl in game.players for pm in pl.creatures() if game.can_target(ctrl, pm)]
        if _human(game, ctrl):
            def first(a):
                cd._choose_tgt(game, ctrl, [pm for pm in allc if pm.controller is not a.controller],
                               "Elegí la segunda criatura (de otro jugador)",
                               lambda b: (_bounce(game, a), _bounce(game, b)))
            cd._choose_tgt(game, ctrl, allc, "Elegí la primera criatura", first)
            return
        if own and opp:
            _bounce(game, own[0])
            _bounce(game, opp[0])
        elif len({id(pm.controller) for pm in opp}) >= 2:
            a = opp[0]
            b = next(pm for pm in opp if pm.controller is not a.controller)
            _bounce(game, a)
            _bounce(game, b)
    card.on_cast_resolve = res


@line("one or two target creatures each gain haste until end of turn. they can't be blocked this turn except by "
      "creatures with haste.")
def _run_for_your_life(card, data, text, m):
    def res(game, ctrl, targets):
        tg = [t for t in (targets or []) if isinstance(t, Permanent) and _alive(t)][:2]
        if not tg:
            pool = sorted([pm for pm in ctrl.creatures() if game.can_target(ctrl, pm)], key=lambda pm: -pm.power)
            if _human(game, ctrl):
                cd._choose_tgts(game, ctrl, pool, 2, "Elegí una o dos criaturas", lambda pm: apply(pm),
                                allow_none=False)
                return
            tg = pool[:2]
        for pm in tg:
            apply(pm)

    def apply(pm):
        g = pm.game
        pm.temp_keywords.add("haste")
        pm._evade_haste_turn = g.turn
        g.log(f"{pm.name} gana prisa y solo la bloquean criaturas con prisa")
    card.on_cast_resolve = res


@line("at the beginning of each player's upkeep, that player sacrifices a non-elf creature of their choice.")
def _ruthless_winnower(card, data, text, m):
    def cb(game, perm, active=None, **kw):
        if active is None or active.lost:
            return
        pool = [pm for pm in active.creatures() if not pm.has_subtype("elf")]
        if pool:
            cd._human_or_auto_sacrifice(game, active, prompt=f"{perm.name}: sacrificá una criatura no Elfo",
                                        pool=pool)
    _trig(card, "each_upkeep", cb)


def _no_abilities(pm):
    """¿La criatura no tiene habilidades? (vainilla, ficha sin habilidades o boca abajo)."""
    if pm.abilities_off():
        return True
    c = pm.card
    return not (pm.keywords or c.triggers or c.activated_abilities or c.on_etb or c.on_death or c.on_leave
                or c.static_mod or c.produces or c.loyalty_abilities or getattr(c, "cast_trigger", None)
                or getattr(c, "prot_from", None) or getattr(c, "kind_grants", None)
                or getattr(c, "anthem_keywords", None) or getattr(c, "cond_keywords", None))


@line("for each creature you control with no abilities, you may have that creature assign its combat damage as though "
      "it weren't blocked.")
def _ruxa_unblocked(card, data, text, m):
    card.kind_grants = tuple(getattr(card, "kind_grants", ()) or ()) + (
        (lambda pm: pm.is_creature() and _no_abilities(pm), {"assign_unblocked"}, "you", False),)


@line("starting with the next opponent in turn order, each player chooses a creature you don't control. destroy the "
      "chosen creatures.")
def _sadistic_shell_game(card, data, text, m):
    def res(game, ctrl, targets):
        order = _turn_order_from(game, ctrl)
        order = order[1:] + order[:1]
        chosen = []

        def step(i):
            if i >= len(order):
                for pm in chosen:
                    if _alive(pm):
                        game.destroy(pm, card.name)
                game.sba()
                return
            who = order[i]
            pool = [pm for pl in game.players if pl is not ctrl for pm in pl.creatures()]
            if not pool:
                step(i + 1)
                return

            def pick(pm):
                chosen.append(pm)
                step(i + 1)
            if _human(game, who):
                cd._route_choice(game, who, lambda: cd._human_target_choice(
                    game, who, "etb_target", f"{card.name}: elegí una criatura que {ctrl.name} no controle",
                    [(cd._tgt_label(game, pm), pm) for pm in pool], pick), lambda: pick(pool[0]))
            else:
                # cada bot elige la mejor criatura de un rival suyo (no la propia si puede)
                theirs = [pm for pm in pool if pm.controller is not who] or pool
                pick(max(theirs, key=lambda pm: sum(_val(pm))))
        step(0)
    card.on_cast_resolve = res
    card.tags = set(card.tags) | {"removal"}


@line("{t}: add two mana in any combination of colors.")
def _two_any_combo(card, data, text, m):
    card.produces = (lambda perm, pl: {c: 2 for c in "WUBRG"})
    card.mana_any_combo = True
    card.tags = set(card.tags) | {"ramp"}


@line("whenever one or more other creatures you control leave the battlefield, investigate. this ability triggers only "
      "once each turn.")
def _sally_sparrow(card, data, text, m):
    def cb(game, perm, subject=None, **kw):
        if subject is None or subject is perm or not subject.is_creature() \
                or subject.controller is not perm.controller:
            return
        if getattr(perm, "_sally_turn", None) == game.turn:
            return
        perm._sally_turn = game.turn
        cards.make_resource_token(game, perm.controller, "Clue")
        game.log(f"{perm.name}: {perm.controller.name} investiga")
    _trig(card, "perm_leaves", cb)


@line("unearth—pay eight {e}.")
def _unearth_energy(card, data, text, m):
    card.gy_play = {"mode": "unearth", "cost": Cost(0, ()), "after": "exile_eot", "energy": 8}


@line("as this equipment becomes attached to a creature, choose a color.")
def _sanctuary_blade(card, data, text, m):
    names = {"W": "white", "U": "blue", "B": "black", "R": "red", "G": "green"}

    def chose(game, ctrl, perm, host):
        game._any_grant_prot = True
        cnt = {}
        for o in game.opponents(ctrl):
            for pm in o.battlefield:
                for c in _card_colors(pm.card) & set("WUBRG"):
                    cnt[c] = cnt.get(c, 0) + 1
        best = max(cnt, key=cnt.get) if cnt else "B"

        def setc(c):
            perm._grant_prot = {names[c]}
            game.log(f"{perm.name}: color elegido {names[c]}")
        if _human(game, ctrl):
            setc(best)
            cd._human_pick_color(game, ctrl, f"{perm.name}: elegí un color", setc, suggest=best)
        else:
            setc(best)
    _on_equip(card, chose)


@line("whenever a creature you control deals combat damage to a player, it deals that much damage to the chosen player.")
def _saskia(card, data, text, m):
    def cb(game, perm, attacker=None, defender=None, amount=0, **kw):
        tgt = getattr(perm, "chosen_opp", None)
        if tgt is None or tgt.lost or attacker is None or not amount:
            return
        game.deal_damage(attacker, tgt, amount)
        game.log(f"{perm.name}: {attacker.name} le hace {amount} a {tgt.name}")
    _trig(card, "ally_cdmg_player", cb)


@line("whenever a commander an opponent controls dies, the ring tempts you.")
def _sauron(card, data, text, m):
    def cb(game, perm, subject=None, **kw):
        if subject is None or subject.controller not in game.opponents(perm.controller):
            return
        real = getattr(subject.card, "_real", None) or subject.card
        if game.commander_owner(real) is None:
            return
        game.ring_tempt(perm.controller)
    _trig(card, "death", cb)


@line("when this creature enters, each player who controls fewer lands than the player who controls the most lands "
      "searches their library for a number of basic land cards less than or equal to the difference, puts those "
      "cards onto the battlefield tapped, then shuffles.")
def _scholarship_sponsor(card, data, text, m):
    def etb(game, ctrl, perm):
        alive = [p for p in game.players if not p.lost]
        top = max(sum(1 for pm in p.battlefield if pm.card.is_land()) for p in alive)
        for p in _turn_order_from(game, ctrl):
            diff = top - sum(1 for pm in p.battlefield if pm.card.is_land())
            if diff <= 0:
                continue
            basics = [c for c in p.library if c.is_land() and "basic" in c.supertypes]

            def fetch(n, _p=p, _b=basics):
                for c in _b[:n]:
                    if c in _p.library:
                        _p.library.remove(c)
                        pm = game.move_to_battlefield(c, _p)
                        if pm is not None:
                            pm.tapped = True
                game.rng.shuffle(_p.library)
                game.log(f"{_p.name} busca {min(n, len(_b))} tierra(s) básica(s)")
            _choose_amount(game, p, f"{perm.name}: ¿cuántas tierras básicas buscás?", min(diff, len(basics)),
                           min(diff, len(basics)), fetch)
    _etb(card, etb)
    card.tags = set(card.tags) | {"ramp"}


@line("nonland permanents you control and permanent spells you control are enchantments in addition to their other "
      "types.")
def _secret_arcade(card, data, text, m):
    def add(c):
        if "enchantment" not in c.types and not c.is_land():
            c.types = set(c.types) | {"enchantment"}
            c._arcade_added = True

    def rem(c):
        if c.__dict__.pop("_arcade_added", None):
            c.types = set(c.types) - {"enchantment"}

    def etb(game, ctrl, perm):
        for pm in ctrl.battlefield:
            if not pm.card.is_land():
                add(pm.card)
    _etb(card, etb)

    def cb_etb(game, perm, subject=None, **kw):
        if subject is not None and subject.controller is perm.controller and not subject.card.is_land():
            add(subject.card)
    _trig(card, "etb", cb_etb)

    def cb_leave(game, perm, subject=None, **kw):
        if subject is perm:
            for pl in game.players:
                for pm in pl.battlefield:
                    rem(pm.card)
        elif subject is not None:
            rem(getattr(subject.card, "_real", None) or subject.card)
            rem(subject.card)
    _trig(card, "perm_leaves", cb_leave)
    card.leaves_self_too = True

    def pre_cast(game, pm, c):
        if c.types & {"creature", "artifact", "enchantment", "planeswalker", "battle"}:
            add(c)
    card.own_spell_static = pre_cast

    def to_gy(game, perm, card=None, **kw):
        if card is not None and getattr(card, "_arcade_added", False):
            rem(card)                    # contrarrestado / nunca llegó al campo
    _trig(card, "to_graveyard", to_gy)


@line("allure of slaanesh — each opponent must attack with at least one creature each combat if able.")
def _seeker_of_slaanesh(card, data, text, m):
    card.force_one_attack = True


@line("when this creature enters, you gain protection from the color of your choice until end of turn.")
def _sehts_tiger(card, data, text, m):
    names = {"W": "white", "U": "blue", "B": "black", "R": "red", "G": "green"}

    def etb(game, ctrl, perm):
        cnt = {}
        for o in game.opponents(ctrl):
            for pm in o.battlefield:
                for c in _card_colors(pm.card) & set("WUBRG"):
                    cnt[c] = cnt.get(c, 0) + (pm.power if pm.is_creature() else 1)
        best = max(cnt, key=cnt.get) if cnt else "R"

        def setc(c):
            ctrl.__dict__["_temp_prot"] = (game.turn, {names[c]})
            game.log(f"{ctrl.name} gana protección contra {names[c]} hasta el fin del turno")
        if _human(game, ctrl):
            setc(best)
            cd._human_pick_color(game, ctrl, f"{perm.name}: elegí un color", setc, suggest=best)
        else:
            setc(best)
    _etb(card, etb)


@line("{g}, {t}: add x mana in any combination of colors, where x is the greatest power among creatures you control.")
def _selvala_mana(card, data, text, m):
    def eff(game, ctrl, perm, targets):
        x = max((max(0, pm.power) for pm in ctrl.creatures()), default=0)
        ctrl.mana_pool += x
        game.log(f"{perm.name}: {ctrl.name} agrega {x} maná")
    ab = {"cost": parse_cost("G"), "tap": True, "label": "Agregar X maná (mayor fuerza)", "effect": eff,
          "target_spec": None, "target_count": 1, "mana_ability": True}
    card.activated_abilities = tuple(card.activated_abilities or ()) + (ab,)
    card.tags = set(card.tags) | {"ramp"}


@line("whenever this creature blocks, exchange its power and the power of target creature it's blocking until end of "
      "combat.")
def _serene_master(card, data, text, m):
    def cb(game, perm, subject=None, **kw):
        a = subject if subject is not None else (perm.blocking[0] if perm.blocking else None)
        if a is None or not _alive(a) or not _alive(perm) or not game.can_target(perm.controller, a):
            return
        pa, pb = perm.power, a.power
        perm.temp_pt[0] += pb - pa
        a.temp_pt[0] += pa - pb
        game.log(f"{perm.name} intercambia su fuerza con {a.name} ({pa} ↔ {pb})")

        def revert(g, _p=perm, _a=a, _d=pb - pa):
            _p.temp_pt[0] -= _d
            _a.temp_pt[0] += _d
        game.__dict__.setdefault("_end_combat_fx", []).append(revert)
    _trig(card, "blocks", cb)


@line("you can't cast ~ during your first, second, or third turns of the game.")
def _serra_avenger(card, data, text, m):
    card.cast_only_if = (lambda game, player: not (game.ap() is player and getattr(player, "turns_taken", 0) <= 3))


@line("{t}, pay {e}: add one mana of any color.")
def _servant_of_the_conduit(card, data, text, m):
    card.produces = (lambda perm, pl: {c: 1 for c in "WUBRG"} if pl is not None and getattr(pl, "energy", 0) >= 1
                     else {})
    card._cond_mana = True
    card.mana_energy = 1
    card.tags = set(card.tags) | {"ramp"}


@line("madness—{2}{b}, pay 8 life.")
def _madness_life(card, data, text, m):
    card.madness = parse_cost("2B")
    card.madness_life = 8


@line("join forces — starting with you, each player may pay any amount of mana. each player mills x cards, where x is "
      "the total amount of mana paid this way.")
def _shared_trauma(card, data, text, m):
    def res(game, ctrl, targets):
        def done(x):
            for pl in _turn_order_from(game, ctrl):
                if x:
                    cards.mill(game, pl, x)
        _join_forces(game, ctrl, done)
    card.on_cast_resolve = res


@line("creatures target player controls get +0/+1 and gain all creature types until end of turn.")
def _shields_of_velis_vel(card, data, text, m):
    def res(game, ctrl, targets):
        def go(pl):
            for pm in pl.creatures():
                _eot_pump(game, pm, 0, 1)
                was = getattr(pm, "_changeling", False)
                pm._changeling = True
                _eot_revert(pm, lambda g, p, _w=was: setattr(p, "_changeling", _w))
            game.log(f"Las criaturas de {pl.name} reciben +0/+1 y todos los tipos de criatura")
        tp = next((t for t in (targets or []) if isinstance(t, Player)), None)
        if tp is not None:
            go(tp)
        else:
            cd._pick_player(game, ctrl, go, include_self=True, bot=lambda cs: ctrl)
    card.on_cast_resolve = res


@line("slivers can't be blocked except by slivers.")
def _shifting_sliver(card, data, text, m):
    card.block_rule = (lambda src, a, b: not a.has_subtype("sliver") or b.has_subtype("sliver"))


@line("when this creature becomes monstrous, tap up to four target creatures. those creatures don't untap during their "
      "controllers' untap steps for as long as you control this creature.")
def _shipbreaker_kraken(card, data, text, m):
    def cb(game, perm, **kw):
        ctrl = perm.controller
        pool = sorted([pm for o in game.opponents(ctrl) for pm in o.creatures() if game.can_target(ctrl, pm)],
                      key=lambda pm: -sum(_val(pm)))

        def tap(pm):
            pm.tapped = True
            _lock_untap(pm, perm)
        cd._choose_tgts(game, ctrl, pool, 4, f"{perm.name}: girá hasta cuatro criaturas", tap)
    _trig(card, "monstrous", cb)


def _turn_up_free(game, p, pm):
    """Da vuelta un permanente boca abajo SIN pagar (efecto: "turn it face up")."""
    px = pm.card
    real = getattr(px, "_real", None)
    if real is None or getattr(px, "_bestow", False):
        return False
    pm.card = real
    game._drop_proxy(px)
    game.log(f"{real.name} se da vuelta")
    cb = getattr(real, "on_turn_face_up", None)
    for _ in range(1 + game.trig_extra(p, "face_up_trig_extra") if cb is not None else 0):
        game._run_fx(f"face up {real.name}",
                     lambda: game._run_trigger(lambda g, x, **kw: cb(g, p, x), pm, {}))
    game.emit("turned_face_up", player=p, perm=pm)
    return True


@line("choose target creature you control. turn it face up if it's face down. then it deals damage equal to its power "
      "to each other creature.")
def _showstopping_surprise(card, data, text, m):
    def res(game, ctrl, targets):
        def go(pm):
            if not _alive(pm):
                return
            if getattr(pm.card, "_real", None) is not None:
                _turn_up_free(game, ctrl, pm)
            n = max(0, pm.power)
            for pl in game.players:
                for x in list(pl.creatures()):
                    if x is not pm:
                        game.deal_damage(pm, x, n)
            game.sba()
        tg = next((t for t in (targets or []) if isinstance(t, Permanent) and t.controller is ctrl), None)
        if tg is not None:
            go(tg)
            return
        pool = sorted(ctrl.creatures(), key=lambda pm: -(pm.card._real.power if getattr(pm.card, "_real", None)
                                                         is not None else pm.power))
        cd._choose_tgt(game, ctrl, pool, "Elegí una criatura que controlás", go)
    card.on_cast_resolve = res
    card.tags = set(card.tags) | {"wipe"}


@line("whenever you attack with one or more creatures, untap up to x lands, where x is the greatest power among those "
      "creatures.")
def _shriekwood(card, data, text, m):
    def cb(game, perm, **kw):
        ctrl = perm.controller
        decl = [a for a in (getattr(game, "_last_declared", None) or []) if a.controller is ctrl]
        x = max((max(0, a.power) for a in decl), default=0)
        lands = [pm for pm in ctrl.battlefield if pm.card.is_land() and pm.tapped]
        for pm in lands[:x]:
            pm.tapped = False
        if lands[:x]:
            game.log(f"{perm.name}: {ctrl.name} endereza {len(lands[:x])} tierra(s)")
    _trig(card, "you_attack", cb)


@line("as long as this creature is attacking, for each creature you control, you may have that creature assign its "
      "combat damage as though it weren't blocked.")
def _siege_behemoth(card, data, text, m):
    card._siege_unblocked = True
    card.kind_grants = tuple(getattr(card, "kind_grants", ()) or ()) + (
        (lambda pm: pm.is_creature() and any(getattr(x.card, "_siege_unblocked", False) and x.attacking is not None
                                             for x in pm.controller.battlefield), {"assign_unblocked"}, "you", False),)


@line("you may cast aura and equipment spells as though they had flash.")
def _sigardas_aid_flash(card, data, text, m):
    card.grant_flash = (lambda c: bool({s.lower() for s in c.subtypes} & {"aura", "equipment"}))


def _pick_diff_powers(game, ctrl, pool, prompt, done, key):
    """"Choose any number of creatures with different powers": el humano elige de a una (las
    de fuerza ya elegida desaparecen); el bot toma la mejor de cada fuerza."""
    if _human(game, ctrl):
        def step(chosen):
            used = {pm.power for pm in chosen}
            opts = [pm for pm in pool if _alive(pm) and pm.power not in used and pm not in chosen]
            if not opts:
                done(chosen)
                return
            cd._human_target_choice(game, ctrl, "multi", f"{prompt} (elegidas: "
                                    + (", ".join(x.name for x in chosen) or "ninguna") + ")",
                                    [(cd._tgt_label(game, pm), pm) for pm in opts],
                                    lambda pm: step(chosen + [pm]), allow_none=True, on_none=lambda: done(chosen))
        cd._route_choice(game, ctrl, lambda: step([]), lambda: done([]))
        return
    best = {}
    for pm in pool:
        if pm.power not in best or key(pm) > key(best[pm.power]):
            best[pm.power] = pm
    done(list(best.values()))


@line("whenever this creature enters or attacks, choose any number of creatures with different powers. those creatures "
      "gain double strike until end of turn.")
def _sigardas_vanguard(card, data, text, m):
    def go(game, perm):
        ctrl = perm.controller
        pool = [pm for pm in ctrl.creatures() if pm.power > 0]

        def done(sel):
            for pm in sel:
                if _alive(pm):
                    pm.temp_keywords.add("double_strike")
            if sel:
                game.log(f"{perm.name}: dan doble golpe " + ", ".join(pm.name for pm in sel))
        _pick_diff_powers(game, ctrl, pool, f"{perm.name}: elegí criaturas con fuerzas distintas", done,
                          key=lambda pm: (pm.attacking is not None, not pm.tapped))
    _etb(card, lambda game, ctrl, perm: go(game, perm))
    _trig(card, "attacks", lambda game, perm, **kw: go(game, perm))


@line("at the beginning of combat on your turn, choose any number of creatures with different powers. each of them "
      "gets +x/+x and gains vigilance until end of turn, where x is this creature's power.")
def _sigardian_zealot(card, data, text, m):
    def cb(game, perm, **kw):
        ctrl = perm.controller
        x = perm.power

        def done(sel):
            for pm in sel:
                if _alive(pm):
                    _eot_pump(game, pm, x, x, kws=("vigilance",))
            if sel:
                game.log(f"{perm.name}: +{x}/+{x} y vigilancia a " + ", ".join(pm.name for pm in sel))
        _pick_diff_powers(game, ctrl, list(ctrl.creatures()), f"{perm.name}: elegí criaturas con fuerzas distintas",
                          done, key=lambda pm: (pm.can_attack(), pm.power))
    _trig(card, "begin_combat", cb)


@line("no more than one creature can block each combat.")
def _silent_arbiter_block(card, data, text, m):
    card.max_blockers_global = 1


@line("whenever a dragon you control attacks, creatures defending player controls get -1/-1 until end of turn.")
def _silumgar_drifting(card, data, text, m):
    def cb(game, perm, attacker=None, defender=None, **kw):
        if attacker is None or not attacker.has_subtype("dragon"):
            return
        dp = defender if isinstance(defender, Player) else getattr(defender, "controller", None)
        if dp is None:
            return
        for pm in dp.creatures():
            _eot_pump(game, pm, -1, -1)
        game.log(f"{perm.name}: las criaturas de {dp.name} reciben -1/-1")
        game.sba()
    _trig(card, "creature_attacks", cb)


@line("when this equipment enters, attach it to target creature you control. that creature gains shroud until end of "
      "turn.")
def _silver_shroud(card, data, text, m):
    def etb(game, ctrl, perm):
        pool = sorted([pm for pm in ctrl.creatures() if game.can_target(ctrl, pm)], key=lambda pm: -sum(_val(pm)))

        def att(pm):
            if _alive(pm) and _alive(perm):
                perm.enchanting = pm
                pm.temp_keywords.add("shroud")
                game.log(f"{perm.name} se anexa a {pm.name}, que gana velo hasta el fin del turno")
        cd._choose_tgt(game, ctrl, pool, f"{perm.name}: elegí una criatura tuya", att)
    _etb(card, etb)


@line("whenever ~ deals combat damage to a player, until the end of your next turn, target creature attacks that "
      "player each combat if able.")
def _silver_surfer(card, data, text, m):
    def cb(game, perm, defender=None, **kw):
        ctrl = perm.controller
        if defender is None or defender.lost:
            return
        nxt = getattr(ctrl, "turns_taken", 0) + (0 if game.ap() is not ctrl else 1)
        pool = [pm for pl in game.players for pm in pl.creatures() if game.can_target(ctrl, pm)]
        bot = sorted([pm for pm in pool if pm.controller is not ctrl and pm.controller is not defender],
                     key=lambda pm: -pm.power)

        def force(pm):
            pm._must_attack_target = (lambda g, _c=ctrl, _n=nxt: getattr(_c, "turns_ended", 0) < _n, defender)
            game.log(f"{perm.name}: {pm.name} ataca a {defender.name} cada combate si puede")
        cd._choose_tgt(game, ctrl, pool if _human(game, ctrl) else bot,
                       f"{perm.name}: elegí la criatura que debe atacar a {defender.name}", force)
    _trig(card, "combat_damage_to_player", cb)


@line("creature spells you cast have demonstrate.")
def _silverquill_lecturer(card, data, text, m):
    def cb(game, perm, card=None, **kw):
        ctrl = perm.controller
        if card is None or not card.is_creature() or getattr(card, "_real", None) is not None:
            return
        opps = [o for o in game.opponents(ctrl) if not o.lost]
        if not opps:
            return

        def do():
            def give(o):
                cards.make_copy_token(game, ctrl, card)
                cards.make_copy_token(game, o, card)
                game.log(f"Demonstrate: {ctrl.name} y {o.name} reciben una copia de {card.name}")
            if _human(game, ctrl):
                cd._human_target_choice(game, ctrl, "player_target", "Demonstrate: ¿qué rival también la copia?",
                                        [(o.name, o) for o in opps], give)
            else:
                give(min(opps, key=lambda o: (sum(max(0, c.power) for c in o.creatures()), -o.life)))
        cd._human_may(game, ctrl, f"Demonstrate: ¿copiar {card.name}?", do,
                      auto=(do if (card.cost.cmc if card.cost else 0) >= 3 else (lambda: None)))
    _trig(card, "cast", cb)


@line("each player chooses a creature or planeswalker they control, then sacrifices the rest. players can't cast "
      "creature or planeswalker spells until the end of your next turn.")
def _single_combat(card, data, text, m):
    def res(game, ctrl, targets):
        keep = {}
        order = _turn_order_from(game, ctrl)

        def step(i):
            if i >= len(order):
                for pl in order:
                    for pm in list(pl.battlefield):
                        if (pm.is_creature() or pm.is_planeswalker()) and pm is not keep.get(id(pl)):
                            _sacrifice(game, pm, "sacrificio (Single Combat)")
                game.sba()
                nxt = getattr(ctrl, "turns_taken", 0) + (0 if game.ap() is not ctrl else 1)
                game._no_cast_types = list(getattr(game, "_no_cast_types", None) or []) + [
                    ({"creature", "planeswalker"},
                     (lambda g, _c=ctrl, _n=nxt: getattr(_c, "turns_ended", 0) < _n))]
                game.log("Nadie puede lanzar hechizos de criatura o planeswalker hasta el fin del próximo turno de "
                         + ctrl.name)
                return
            pl = order[i]
            pool = [pm for pm in pl.battlefield if pm.is_creature() or pm.is_planeswalker()]
            if not pool:
                step(i + 1)
                return

            def pick(pm, _pl=pl):
                keep[id(_pl)] = pm
                step(i + 1)
            if _human(game, pl):
                cd._route_choice(game, pl, lambda: cd._human_target_choice(
                    game, pl, "etb_target", f"{card.name}: elegí la criatura o planeswalker que conservás",
                    [(cd._tgt_label(game, pm), pm) for pm in pool], pick),
                    lambda: pick(max(pool, key=lambda x: sum(_val(x)))))
            else:
                pick(max(pool, key=lambda x: (sum(_val(x)), x.counters.get("loyalty", 0))))
        step(0)
    card.on_cast_resolve = res
    card.tags = set(card.tags) | {"wipe"}


@line("~ gets +1/+1 for each color among other legendary permanents you control.")
def _sisay(card, data, text, m):
    old = card.static_mod

    def sm(src, tgt, _o=old):
        d = _o(src, tgt) if _o else None
        if tgt is src:
            cols = set()
            for pm in src.controller.battlefield:
                if pm is not src and pm.card.is_legendary():
                    cols |= _card_colors(pm.card) & set("WUBRG")
            if cols:
                d = d or (0, 0)
                return (d[0] + len(cols), d[1] + len(cols))
        return d
    card.static_mod = sm
