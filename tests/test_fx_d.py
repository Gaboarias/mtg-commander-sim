"""fx_d: política multijugador y reglas de combate/coste (monarca, votos, monedas,
connive, goad, control, prevención, restricciones de ataque/bloqueo, costes).
Las cartas se arman desde su oráculo REAL (data/cards_full.json.gz)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import pytest  # noqa: E402

import cardsdb  # noqa: E402
from engine import Cost, G, R, W, U, B, parse_cost  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import new_game, run, put, give_lands  # noqa: E402

_DB = None


def real(name):
    global _DB
    if _DB is None:
        import audit_coverage as a
        _DB = a.load_db(True)
    return cardsdb.build_card_from_data(_DB[name])


def cr(g, pl, name="C", p=2, t=2, subtypes=(), ready=True, cost="1"):
    pm = put(g, creature(name, cost, p, t, subtypes=subtypes), pl)
    if ready:
        pm.summoning_sick = False
    return pm


def attack(g, pl, pairs):
    g.active_index = g.players.index(pl)
    return g._declare_attackers(pl, pairs)


def combat_damage(g, pl, pairs):
    dec = attack(g, pl, pairs)
    g._combat_damage(dec, False)
    run(g)
    return dec


# ------------------------------------------------------------------ goad --
def test_baeloth_static_goad_and_redirect():
    g, me, ops = new_game(2)
    put(g, real("Baeloth Barrityl, Entertainer"), me)
    small = cr(g, ops[0], "Small", 1, 1)
    big = cr(g, ops[0], "Big", 5, 5)
    assert small.goaded and not big.goaded
    assert small.goaders() == [me]
    # provocada: si elige atacar a quien la provocó y hay otro rival, se redirige
    dec = attack(g, ops[0], [(small, me)])
    assert dec == [small] and small.attacking is ops[1]


def test_quasit_goaded_cant_block():
    g, me, ops = new_game()
    put(g, real("Bothersome Quasit"), me)
    x = cr(g, ops[0])
    assert not x.cant_block
    x.goaded = True
    assert x.cant_block


def test_alela_goads_on_faerie_combat_damage():
    g, me, ops = new_game()
    put(g, real("Alela, Cunning Conqueror"), me)
    f = cr(g, me, "Fae", 1, 1, subtypes=("Faerie",))
    v = cr(g, ops[0], "Victim", 3, 3)
    combat_damage(g, me, [(f, ops[0])])
    assert v.goaded and me in v.goaders()


def test_nettling_nuisance_pirate_token_perma_goaded():
    g, me, ops = new_game()
    put(g, real("Nettling Nuisance"), me)
    f = cr(g, me, "Fae", 1, 1, subtypes=("Faerie",))
    combat_damage(g, me, [(f, ops[0])])
    pir = [x for x in ops[0].battlefield if x.name == "Pirate"]
    assert pir and pir[0].goaded and pir[0].cant_block and pir[0].power == 4
    g.end_turn(ops[0])
    assert pir[0].goaded


def test_sound_of_drums_and_immortal_obligation():
    g, me, ops = new_game()
    io = real("Immortal Obligation")
    ops[0].graveyard.append(creature("Dead", "2", 4, 4))
    io.on_cast_resolve(g, me, [])
    pm = next(x for x in ops[0].battlefield if x.name == "Dead")
    pm.summoning_sick = False
    assert pm.counters.get("duty") == 1 and pm.goaded and pm.goaders() == [me]
    assert attack(g, ops[0], [(pm, me)]) == []          # 1 rival: no puede atacarte
    pm.counters["duty"] = 0
    assert not pm.goaded


def test_rendmaw_birds_for_everyone():
    g, me, ops = new_game()
    put(g, real("Rendmaw, Creaking Nest"), me)
    for pl in (me, ops[0]):
        b = [x for x in pl.battlefield if x.name == "Bird"]
        assert b and b[0].tapped and b[0].goaded and b[0].has("flying")


# ------------------------------------------------------- ataque / bloqueo --
def test_blazing_archon_and_angelic_arbiter():
    g, me, ops = new_game(2)
    put(g, real("Blazing Archon"), me)
    a = cr(g, ops[0], "A", 3, 3)
    dec = attack(g, ops[0], [(a, me)])
    assert dec == []
    g2, me2, ops2 = new_game()
    put(g2, real("Angelic Arbiter"), me2)
    b = cr(g2, ops2[0], "B", 3, 3)
    ops2[0].spells_cast_turn = 1
    assert attack(g2, ops2[0], [(b, me2)]) == []
    ops2[0].spells_cast_turn = 0
    assert attack(g2, ops2[0], [(b, me2)]) == [b]
    ops2[0].hand.append(creature("Bear", "G", 2, 2))
    give_lands(g2, ops2[0], 2)
    assert not g2.cast(ops2[0], ops2[0].hand[-1])


def test_port_razer_cant_attack_same_player_twice():
    g, me, ops = new_game(2)
    pr = put(g, real("Port Razer"), me)
    pr.summoning_sick = False
    attack(g, me, [(pr, ops[0])])
    pr.tapped = False
    pr.attacking = None
    dec = attack(g, me, [(pr, ops[0])])
    assert dec == []
    dec = attack(g, me, [(pr, ops[1])])
    assert dec == [pr]


def test_nils_attack_tax_by_counters():
    g, me, ops = new_game()
    put(g, real("Nils, Discipline Enforcer"), me)
    a = cr(g, ops[0], "A", 2, 2)
    a.counters["+1/+1"] = 2
    assert attack(g, ops[0], [(a, me)]) == []          # sin maná para {2}
    a.tapped = False
    give_lands(g, ops[0], 2)
    assert attack(g, ops[0], [(a, me)]) == [a]


def test_mirri_caps_blockers_and_attackers():
    g, me, ops = new_game()
    mi = put(g, real("Mirri, Weatherlight Duelist"), me)
    mi.summoning_sick = False
    b1, b2 = cr(g, ops[0], "B1", 1, 1), cr(g, ops[0], "B2", 1, 1)
    g._begin_combat(me)
    dec = attack(g, me, [(mi, ops[0])])
    run(g)
    g._apply_block_pairs(dec, [(mi, b1), (mi, b2)])
    assert len(mi.blocked_by) == 1
    # Mirri girada: solo una criatura puede atacarte por combate
    x1, x2 = cr(g, ops[0], "X1"), cr(g, ops[0], "X2")
    g._begin_combat(ops[0])
    assert len(attack(g, ops[0], [(x1, me), (x2, me)])) == 1


def test_queen_mother_ramonda_monarch_blocks_small_attackers():
    g, me, ops = new_game()
    put(g, real("Queen Mother Ramonda"), me)
    assert g.monarch is me
    s = cr(g, ops[0], "S", 2, 2)
    bg = cr(g, ops[0], "Bg", 3, 3)
    assert attack(g, ops[0], [(s, me), (bg, me)]) == [bg]


def test_twins_of_discord_parity_cant_block():
    g, me, ops = new_game()
    tw = put(g, real("Twins of Discord"), me)
    tw.summoning_sick = False
    odd = cr(g, ops[0], "Odd", 3, 3, cost="1")
    attack(g, me, [(tw, ops[0])])
    run(g)
    assert odd.cant_block


def test_xantcha_enters_under_opponent_and_cant_attack_owner():
    g, me, ops = new_game(2)
    x = put(g, real("Xantcha, Sleeper Agent"), me)
    assert x.controller is ops[0] or x.controller is ops[1]
    x.summoning_sick = False
    holder = x.controller
    other = ops[1] if holder is ops[0] else ops[0]
    dec = attack(g, holder, [(x, me)])
    assert dec == [x] and x.attacking is other


# ---------------------------------------------------------------- monarca --
def test_archon_of_coronation_no_life_loss_as_monarch():
    g, me, ops = new_game()
    put(g, real("Archon of Coronation"), me)
    assert g.monarch is me
    a = cr(g, ops[0], "A", 3, 3)
    l0 = me.life
    combat_damage(g, ops[0], [(a, me)])
    assert me.life == l0 and g.monarch is ops[0]


def test_custodi_lich_monarch_sacrifice():
    g, me, ops = new_game()
    v = cr(g, ops[0], "V", 2, 2)
    put(g, real("Custodi Lich"), me)
    assert g.monarch is me and v not in ops[0].battlefield


def test_knights_of_the_black_rose_drain():
    g, me, ops = new_game()
    put(g, real("Knights of the Black Rose"), me)
    g.turn += 1
    l0, m0 = ops[0].life, me.life
    g.set_monarch(ops[0])
    run(g)
    assert ops[0].life == l0 - 2 and me.life == m0 + 2


def test_archivist_monarch_end_step_draw():
    g, me, ops = new_game()
    put(g, real("Archivist of Gondor"), me)
    g.set_monarch(ops[0])
    h = len(ops[0].hand)
    g.emit("each_end_step", active=ops[0])
    run(g)
    assert len(ops[0].hand) == h + 1


def test_fealty_to_the_realm_monarch_controls():
    g, me, ops = new_game()
    v = cr(g, ops[0], "V", 3, 3)
    fe = real("Fealty to the Realm")
    pm = g.move_to_battlefield(fe, me)
    pm.enchanting = v
    pm.card.on_etb(g, me, pm) if False else None
    run(g)
    g.set_monarch(me)
    run(g)
    assert v.controller is me
    g.set_monarch(ops[0])
    run(g)
    assert v.controller is ops[0]


def test_regal_behemoth_land_bonus():
    g, me, ops = new_game()
    give_lands(g, me, 1)
    put(g, real("Regal Behemoth"), me)
    land_pm = next(x for x in me.battlefield if x.card.is_land())
    assert g.monarch is me
    assert max(me.produced(land_pm).values()) == 2


# --------------------------------------------------------------- daño --
def test_damage_prevention_family():
    g, me, ops = new_game()
    put(g, real("Emmara Tandris"), me)
    tk = put(g, creature("Tok", "1", 1, 1), me)
    tk.is_token = True
    g.deal_damage(None, tk, 3)
    run(g)
    assert tk in me.battlefield and tk.damage == 0
    put(g, real("Vigor"), me)
    c = cr(g, me, "C", 2, 2)
    g.deal_damage(None, c, 2)
    assert c.counters.get("+1/+1") == 2 and c.damage == 0


def test_temple_altisaur_and_unbreathing_horde():
    g, me, ops = new_game()
    put(g, real("Temple Altisaur"), me)
    d = cr(g, me, "Dino", 3, 3, subtypes=("Dinosaur",))
    g.deal_damage(None, d, 5)
    assert d.damage == 1
    uh = put(g, real("Unbreathing Horde"), me)
    uh.counters["+1/+1"] = 3
    g.deal_damage(None, uh, 10)
    assert uh.damage == 0 and uh.counters["+1/+1"] == 2


def test_deflecting_palm_reflects():
    g, me, ops = new_game()
    a = cr(g, ops[0], "A", 4, 4)
    real("Deflecting Palm").on_cast_resolve(g, me, [])
    l0, o0 = me.life, ops[0].life
    g.deal_damage(a, me, 4, combat=True)
    run(g)
    assert me.life == l0 and ops[0].life == o0 - 4


def test_weeping_angel_shuffles_blocker():
    g, me, ops = new_game()
    wa = put(g, real("Weeping Angel"), me)
    v = cr(g, ops[0], "V", 1, 5)
    n = len(ops[0].library)
    g.deal_damage(wa, v, 2, combat=True)
    assert v not in ops[0].battlefield and len(ops[0].library) == n + 1
    ops[0].hand.append(creature("Bear", "G", 2, 2))
    give_lands(g, ops[0], 2)
    g.cast(ops[0], ops[0].hand[-1])
    run(g)
    assert not wa.is_creature()
