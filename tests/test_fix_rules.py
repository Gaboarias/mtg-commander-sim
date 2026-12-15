"""Aproximaciones de reglas corregidas (rama fix-rules). Cada test arma las cartas desde
su oráculo REAL (`cardsdb.local_card`) y corre lógica de juego real."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cardsdb  # noqa: E402
from engine import G, U, B, R, W  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import build, new_game, run, put, give_lands  # noqa: E402,F401

FD = "Criatura boca abajo"


def real(name):
    row = cardsdb.local_card(name)
    assert row is not None, name
    return cardsdb.build_card_from_data(row)


def bear(name="Bear", cost="1G", p=2, t=2, **kw):
    return creature(name, cost, p, t, **kw)


# --------------------------------------------------------------------------- #
# 1. Manifest toma la carta de ARRIBA (el tope de la biblioteca es el final de la lista)
# --------------------------------------------------------------------------- #

def test_manifest_takes_top_card():
    g, me, _ = new_game()
    top = bear("TopBear")
    bottom = bear("BottomBear", p=5, t=5)
    me.library.insert(0, bottom)
    me.library.append(top)
    made = g.manifest(me, 1)
    assert len(made) == 1
    assert made[0].card._real is top
    assert top not in me.library and bottom in me.library
    assert me.library[0] is bottom


def test_manifest_dread_looks_at_top_two():
    g, me, _ = new_game()
    a, b = bear("A"), bear("B", p=4, t=4)
    me.library.insert(0, bear("Bottom", p=9, t=9))
    me.library += [a, b]                      # b arriba, a debajo
    n0 = len(me.library)
    g.manifest(me, 1, dread=True)
    assert len(me.library) == n0 - 2
    assert a not in me.library and b not in me.library
    assert me.library[0].name == "Bottom"
    assert a in me.graveyard                  # se manifiesta la mejor (B); A al cementerio


# --------------------------------------------------------------------------- #
# 2. Evento genérico "attached" (Siona)
# --------------------------------------------------------------------------- #

def _soldiers(pl):
    return [pm for pm in pl.battlefield if pm.is_token and pm.has_subtype("Soldier")]


def test_siona_triggers_on_enter_attached_and_on_reattach():
    g, me, ops = new_game()
    siona = put(g, real("Siona, Captain of the Pyleas"), me)
    b1 = put(g, bear("B1"), me)
    b2 = put(g, bear("B2", p=1, t=1), me)
    n0 = len(_soldiers(me))
    rancor = real("Rancor")
    me.hand.append(rancor)
    give_lands(g, me, 1, (G,))
    assert g.cast(me, rancor, targets=[b1])
    run(g)
    aura = next(pm for pm in me.battlefield if pm.name == "Rancor")
    assert aura.enchanting is not None
    assert len(_soldiers(me)) == n0 + 1       # entró anexada: una sola ficha
    other = b2 if aura.enchanting is b1 else b1
    aura.enchanting = other                   # un efecto la mueve a otra criatura
    run(g)
    assert len(_soldiers(me)) == n0 + 2
    aura.enchanting = other                   # misma criatura: no es "becomes attached"
    run(g)
    assert len(_soldiers(me)) == n0 + 2
    assert siona in me.battlefield


def test_siona_ignores_opponent_creature_host():
    g, me, ops = new_game()
    put(g, real("Siona, Captain of the Pyleas"), me)
    theirs = put(g, bear("Theirs"), ops[0])
    mine = put(g, bear("Mine"), me)
    pac = put(g, real("Pacifism"), me)
    n0 = len(_soldiers(me))
    pac.enchanting = theirs if pac.enchanting is not theirs else mine
    run(g)
    host = pac.enchanting
    assert len(_soldiers(me)) == n0 + (1 if host is mine else 0)


# --------------------------------------------------------------------------- #
# 3. "Whenever ~ becomes untapped" con cualquier enderezar (Immovable Rod)
# --------------------------------------------------------------------------- #

def test_immovable_rod_ventures_on_any_untap():
    g, me, _ = new_game()
    rod = put(g, real("Immovable Rod"), me)
    calls = []
    g.venture = lambda p, *a, **k: calls.append(p)
    rod.tapped = True
    run(g)
    assert calls == []
    rod.tapped = False                        # enderezado fuera del paso de enderezar
    run(g)
    assert calls == [me]
    rod.tapped = False                        # ya estaba enderezado: no dispara
    run(g)
    assert calls == [me]


def test_ninth_doctor_only_in_untap_step():
    g, me, _ = new_game()
    doc = put(g, real("The Ninth Doctor"), me)
    ups = []
    orig = g.emit

    def spy(ev, **kw):
        if ev == "upkeep":
            ups.append(kw.get("player"))
        return orig(ev, **kw)
    g.emit = spy
    doc.tapped = True
    doc.tapped = False                        # fuera del paso de enderezar
    run(g)
    assert ups == []
    doc.tapped = True
    g._in_untap_step = me
    doc.tapped = False
    g._in_untap_step = None
    run(g)
    assert ups == [me]


# --------------------------------------------------------------------------- #
# 4. Contadores de aturdimiento: reemplazan CUALQUIER enderezar; Fear of Sleep Paralysis
# --------------------------------------------------------------------------- #

def test_stun_counter_replaces_any_untap():
    g, me, ops = new_game()
    b = put(g, bear(), ops[0])
    b.tapped = True
    b.counters["stun"] = 1
    b.tapped = False                          # un efecto "untap target creature"
    assert b.tapped and b.counters["stun"] == 0
    b.tapped = False
    assert not b.tapped


def test_fear_of_sleep_paralysis_locks_every_untap():
    g, me, ops = new_game()
    put(g, real("Fear of Sleep Paralysis"), me)
    b = put(g, bear(), ops[0])
    b.tapped = True
    b.counters["stun"] = 1
    b.tapped = False                          # efecto de enderezar fuera del paso
    assert b.tapped and b.counters["stun"] == 1
    mine = put(g, bear("Mine"), me)           # mis permanentes: el contador sí se quita
    mine.tapped = True
    mine.counters["stun"] = 1
    mine.tapped = False
    assert mine.tapped and mine.counters["stun"] == 0


# --------------------------------------------------------------------------- #
# 5. Eventos de exilio en todos los caminos (Hero of Bretagard, The War Doctor)
# --------------------------------------------------------------------------- #

def test_war_doctor_counts_every_exile_path():
    g, me, ops = new_game()
    wd = put(g, real("The War Doctor"), me)
    o = ops[0]
    o.graveyard.append(bear("G1"))
    g.leave_graveyard(o, o.graveyard[-1])              # desde el cementerio
    run(g)
    assert wd.counters.get("time", 0) == 1
    c = o.library.pop()
    o.exile.append(c)                                   # desde la biblioteca (efecto a mano)
    run(g)
    assert wd.counters.get("time", 0) == 2
    h = bear("InHand")
    o.hand.append(h)
    o.hand.remove(h)
    o.exile_play.append(h)                              # desde la mano a "jugable desde el exilio"
    run(g)
    assert wd.counters.get("time", 0) == 3
    o.exile.remove(c)
    o.impulse.append(c)                                 # cambio de sublista: no es un exilio nuevo
    run(g)
    assert wd.counters.get("time", 0) == 3
    v = put(g, bear("Victim"), o)
    g.exile_permanent(v, "test")                        # desde el campo
    run(g)
    assert wd.counters.get("time", 0) == 4
    tok = g.move_to_battlefield(bear("Tok"), o, is_token=True)
    g.exile_permanent(tok, "test")                      # una ficha no es una carta
    run(g)
    assert wd.counters.get("time", 0) == 4
    # dos cartas en la misma tanda: "one or more" -> un solo contador
    o.exile.extend([o.library.pop(), o.library.pop()])
    run(g)
    assert wd.counters.get("time", 0) == 5


def test_hero_of_bretagard_hand_exile_counts_cards():
    g, me, ops = new_game()
    hero = put(g, real("Hero of Bretagard"), me)
    a, b = bear("A"), bear("B")
    me.hand += [a, b]
    me.hand.remove(a)
    me.hand.remove(b)
    me.exile.extend([a, b])                             # dos cartas desde mi mano
    run(g)
    assert hero.counters.get("+1/+1", 0) == 2
    c = me.library.pop()
    me.exile.append(c)                                  # desde la biblioteca: no cuenta
    run(g)
    assert hero.counters.get("+1/+1", 0) == 2
    x = bear("OppHand")
    ops[0].hand.append(x)
    ops[0].hand.remove(x)
    ops[0].exile.append(x)                              # de la mano de OTRO: no cuenta
    run(g)
    assert hero.counters.get("+1/+1", 0) == 2


def test_hero_of_bretagard_blink_path_counts():
    g, me, ops = new_game()
    hero = put(g, real("Hero of Bretagard"), me)
    v = put(g, bear("V"), ops[0])
    g._fx_controller = me                               # una habilidad mía lo exilia sin exile_permanent
    ops[0].battlefield.remove(v)
    ops[0].exile.append(v.card)
    g.note_perm_exiled(v)
    g._fx_controller = None
    run(g)
    assert hero.counters.get("+1/+1", 0) == 1


def test_rest_in_peace_discard_counts_as_from_hand():
    g, me, ops = new_game()
    put(g, real("Rest in Peace"), me)
    hero = put(g, real("Hero of Bretagard"), me)
    c = bear("Disc")
    me.hand.append(c)
    me.hand.remove(c)
    g.discard_card(me, c)
    run(g)
    assert c in me.exile and hero.counters.get("+1/+1", 0) == 1
