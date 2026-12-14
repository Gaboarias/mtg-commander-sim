"""fx_a: líneas de oráculo del grupo a (contadores y afines), armadas desde el texto
REAL de Scryfall (data/cards_full.json.gz) y ejercitadas con lógica de juego."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import cardsdb  # noqa: E402
from engine import G, U, B, R, W, Cost, StackObject  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import build, new_game, run, put, give_lands, artifact, tokens  # noqa: E402

_DB = None


def real(name):
    """La carta armada desde su fila REAL de Scryfall."""
    global _DB
    if _DB is None:
        import audit_coverage
        _DB = audit_coverage.load_db(True)
    return cardsdb.build_card_from_data(_DB[name])


def attack(g, pl, perms, defender):
    for pm in perms:
        pm.summoning_sick = False
    g.active_index = g.players.index(pl)
    g._declare_attackers(pl, [(pm, defender) for pm in perms])
    run(g)


# --------------------------------------------------------------------------- #

def test_aberrant_return_reanimates_with_minus_counter():
    g, me, ops = new_game()
    big = creature("Big", "4G", 5, 5)
    ops[0].graveyard.append(big)
    ar = real("Aberrant Return")
    ar.on_cast_resolve(g, me, [])
    run(g)
    pm = next(p for p in me.battlefield if p.name == "Big")
    assert pm.counters.get("-1/-1") == 1 and pm.power == 4 and big not in ops[0].graveyard


def test_acquired_mutation_rad_on_attack():
    g, me, ops = new_game()
    c = put(g, creature("C", "R", 2, 2), me)
    au = put(g, real("Acquired Mutation"), me)
    au.enchanting = c
    attack(g, me, [c], ops[0])
    assert ops[0].rad == 2


def test_arwen_extra_counters_equal_toughness():
    g, me, ops = new_game()
    put(g, real("Arwen, Weaver of Hope"), me)
    pm = put(g, creature("Elf", "G", 1, 1), me)
    assert pm.counters.get("+1/+1") == 1


def test_arixmethes_is_land_not_creature_with_slumber():
    g, me, ops = new_game()
    pm = put(g, real("Arixmethes, Slumbering Isle"), me)
    assert pm.tapped and pm.counters.get("slumber") == 5
    assert not pm.is_creature() and pm.card.is_land()
    pm.counters["slumber"] = 0
    assert pm.is_creature() and not pm.card.is_land()


def test_azlask_experience_on_colorless_death():
    g, me, ops = new_game()
    put(g, real("Azlask, the Swelling Scourge"), me)
    sc = put(g, build("Scion", "", "Creature — Eldrazi Scion", "", 1, 1), me)
    g.to_graveyard(sc, "sacrificio")
    run(g)
    assert me.experience == 1


def test_bess_one_counter_per_batch():
    g, me, ops = new_game()
    bess = put(g, real("Bess, Soul Nourisher"), me)
    import cards as C

    def eff(game):
        for _ in range(3):
            C.make_token(game, me, "Soldier", 1, 1)
    g.stack.append(StackObject(me, eff, label="x", kind="trigger"))
    run(g)
    assert bess.counters.get("+1/+1") == 1


def test_bold_plagiarist_copies_opponent_counters():
    g, me, ops = new_game()
    bp = put(g, real("Bold Plagiarist"), me)
    oc = put(g, creature("O", "G", 2, 2), ops[0])
    g._fx_controller = ops[0]
    g.add_counters(oc, "+1/+1", 2)
    g._fx_controller = None
    run(g)
    assert bp.counters.get("+1/+1") == 2


def test_constable_exiles_until_leaves():
    g, me, ops = new_game()
    cn = put(g, real("Constable of the Realm"), me)
    art = put(g, artifact("Rock"), ops[0])
    g.add_counters(cn, "+1/+1", 2)
    run(g)
    assert art not in ops[0].battlefield
    g.to_graveyard(cn, "destruida")
    run(g)
    assert any(p.name == "Rock" for p in ops[0].battlefield)


def test_casey_jones_damage_on_counters():
    g, me, ops = new_game()
    put(g, real("Casey Jones, Back Alley Brute"), me)
    c = put(g, creature("C", "G", 2, 2), me)
    l0 = ops[0].life
    g._fx_controller = me
    g.add_counters(c, "+1/+1", 3)
    g._fx_controller = None
    run(g)
    assert ops[0].life == l0 - 3


def test_channeler_initiate_mana_removes_counter():
    g, me, ops = new_game()
    ci = put(g, real("Channeler Initiate"), me)
    ci.summoning_sick = False
    n0 = ci.counters.get("-1/-1", 0)
    assert n0 == 3
    assert me.pay(Cost(0, ("U",)))
    assert ci.counters.get("-1/-1") == 2


def test_frost_titan_taxes_targeting_spell():
    g, me, ops = new_game()
    ft = put(g, real("Frost Titan"), me)
    obj = StackObject(ops[0], lambda gg: None, source=build("Bolt", "{R}", "Instant", "x"), label="spell:Bolt")
    g.stack.append(obj)
    g._targeted_triggers(ops[0], [ft], spell=True)
    run(g)
    assert obj not in g.stack


def test_epochrasite_suspends_on_death_and_dinos_trigger():
    g, me, ops = new_game()
    ep = put(g, real("Epochrasite"), me)
    g.to_graveyard(ep, "destruida")
    run(g)
    assert any(e["card"].name == "Epochrasite" and e["n"] == 3 for e in g.suspended)
    dn = real("Dinosaurs on a Spaceship")
    e = g.suspend_exile(me, dn, 4)
    g.remove_time_counters(e, 1, by=me)
    run(g)
    assert len(tokens(me, "Dinosaur")) == 1 and e["n"] == 3


def test_deep_sea_kraken_ticks_on_opponent_cast():
    g, me, ops = new_game()
    k = real("Deep-Sea Kraken")
    e = g.suspend_exile(me, k, 9)
    g.emit("opp_cast", caster=ops[0], card=build("X", "{1}", "Sorcery", ""))
    run(g)
    assert e["n"] == 8


def test_blood_tyrant_upkeep_and_player_loss():
    g, me, ops = new_game(2)
    bt = put(g, real("Blood Tyrant"), me)
    g.emit("upkeep", player=me)
    run(g)
    assert bt.counters.get("+1/+1") == 3
    ops[0].life = 0
    g.sba()
    run(g)
    assert bt.counters.get("+1/+1") == 8


def test_contractual_safeguard_shares_kind():
    g, me, ops = new_game()
    a = put(g, creature("A", "W", 2, 2), me)
    b = put(g, creature("B", "W", 2, 2), me)
    g.add_counters(a, "flying", 1)
    cs = real("Contractual Safeguard")
    cs.on_cast_resolve(g, me, [])
    run(g)
    assert b.counters.get("flying") == 1


def test_curator_beastie_colorless_bonus():
    g, me, ops = new_game()
    put(g, real("Curator Beastie"), me)
    pm = put(g, build("Golem", "{3}", "Artifact Creature — Golem", "", 3, 3), me)
    assert pm.counters.get("+1/+1") == 2
