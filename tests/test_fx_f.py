"""Grupo f de cardfx (fx_f.py): líneas de oráculo que el parser genérico dejaba sin
efecto. Cada test arma la carta REAL (texto de Scryfall de data/cards_full.json.gz)
y verifica el comportamiento en una partida."""
import os
import sys

sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")]

import cardsdb  # noqa: E402
from engine import G, U, B, R, W, Cost  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import build, new_game, run, put, give_lands, artifact  # noqa: E402

_DB = {}


def real(name):
    """Carta real por nombre (oráculo de Scryfall)."""
    if not _DB:
        import audit_coverage
        _DB.update(audit_coverage.load_db(True))
    k = name if name in _DB else next(x for x in _DB if x.lower().startswith(name.lower() + " //"))
    return cardsdb.build_card_from_data(_DB[k])


def cast(g, pl, card, targets=None):
    pl.hand.append(card)
    if card.cost is not None:
        give_lands(g, pl, card.cost.cmc + 2, colors=(W, U, B, R, G))
    ok = g.cast(pl, card, targets=targets or [])
    run(g)
    return ok


# --------------------------------------------------------------------------- #
# M
# --------------------------------------------------------------------------- #

def test_make_an_example_sacrifices_a_pile():
    g, me, ops = new_game(2)
    for o in ops:
        put(g, creature("A", "2", 3, 3), o)
        put(g, creature("B", "2", 2, 2), o)
    real("Make an Example").on_cast_resolve(g, me, [])
    run(g)
    assert all(len(o.creatures()) == 1 for o in ops)


def test_mana_charged_dragon_join_forces_pump():
    g, me, ops = new_game()
    d = put(g, real("Mana-Charged Dragon"), me)
    d.summoning_sick = False
    give_lands(g, me, 3)
    for pm in me.lands():
        pm.summoning_sick = False
    g._resolve_combat(me, [(d, ops[0])])
    run(g)
    assert ops[0].life == 40 - 8


def test_manascape_refractor_copies_land_abilities_and_mana():
    g, me, ops = new_game()
    lab = build("Cycle Land", "", "Land", "{T}: Add {C}.\n{2}{U}, {T}, Sacrifice this land: Draw a card.",
                produced_mana=["C"])
    put(g, lab, ops[0])
    put(g, land("Swamp", [B], basic=True), me)
    rf = put(g, real("Manascape Refractor"), me)
    rf.tapped = False
    assert me.produced(rf) and "B" in me.produced(rf)
    assert len(rf.card.activated_abilities) >= 1
    give_lands(g, me, 3, colors=(G,))
    h = len(me.hand)
    assert g.activate_ability(rf, 0)          # {2}{U} pagado con maná verde (cualquier color)
    run(g)
    assert len(me.hand) == h + 1 and rf not in me.battlefield


def test_mandate_of_peace_ends_combat():
    g, me, ops = new_game()
    a = put(g, creature("Atk", "2", 5, 5), ops[0])
    a.summoning_sick = False
    decl = g._declare_attackers(ops[0], [(a, me)])
    mp = real("Mandate of Peace")
    g._resolving_card = mp
    mp.on_cast_resolve(g, me, [])
    g._finish_combat(decl)
    assert me.life == 40 and a.attacking is None and mp._exile_after_cast


def test_mass_diminish_until_next_turn():
    g, me, ops = new_game()
    o = put(g, creature("Big", "5", 6, 6), ops[0])
    real("Mass Diminish").on_cast_resolve(g, me, [ops[0]])
    assert (o.power, o.toughness) == (1, 1)
    g.begin_turn(me)
    assert (o.power, o.toughness) == (6, 6)


def test_massacre_free_with_plains_and_swamp():
    g, me, ops = new_game()
    c = real("Massacre")
    put(g, land("Plains", [W], basic=True), ops[0])
    assert g.effective_cost(me, c).cmc == 4
    put(g, land("Swamp", [B], basic=True), me)
    assert g.effective_cost(me, c).cmc == 0


def test_massacre_girl_known_killer_wither():
    g, me, ops = new_game()
    put(g, real("Massacre Girl, Known Killer"), me)
    a = put(g, creature("A", "2", 2, 2), me)
    o = put(g, creature("O", "2", 4, 4), ops[0])
    g.deal_damage(a, o, 2)
    assert o.counters.get("-1/-1") == 2


def test_master_warcraft_chooses_attackers_and_blocks():
    g, me, ops = new_game()
    mw = real("Master Warcraft")
    assert mw.cast_only_if(g, me)
    mw.on_cast_resolve(g, me, [])
    a = put(g, creature("Atk", "2", 4, 4), ops[0])
    a.summoning_sick = False
    decl = g._declare_attackers(ops[0], [(a, me)])
    assert decl == [] and not mw.cast_only_if(g, me)


def test_odric_chooses_suicide_blocks():
    g, me, ops = new_game()
    od = put(g, real("Odric, Master Tactician"), me)
    atk = [od] + [put(g, creature(f"A{i}", "2", 3, 3), me) for i in range(3)]
    for a in atk:
        a.summoning_sick = False
    b = put(g, creature("Chump", "1", 1, 1), ops[0])
    decl = g._declare_attackers(me, [(a, ops[0]) for a in atk])
    g._ai_block(ops[0], decl)
    assert b.blocking


def test_mastery_of_the_unseen_face_up_life():
    g, me, ops = new_game()
    put(g, real("Mastery of the Unseen"), me)
    put(g, creature("C", "2", 2, 2), me)
    g.emit("turned_face_up", player=me, perm=None)
    run(g)
    assert me.life == 41


def test_mazes_end_fetches_gate():
    g, me, ops = new_game()
    me.library.append(build("Azorius Guildgate", "", "Land — Gate", "{T}: Add {W} or {U}.", produced_mana=["W", "U"]))
    me_ = put(g, real("Maze's End"), me)
    me_.tapped = False
    give_lands(g, me, 3)
    idx = len(me_.card.activated_abilities) - 1
    assert g.activate_ability(me_, idx)
    run(g)
    assert any(pm.name == "Azorius Guildgate" for pm in me.battlefield) and me_ not in me.battlefield


def test_merchant_raiders_locks_untap():
    g, me, ops = new_game()
    o = put(g, creature("O", "2", 3, 3), ops[0])
    mr = put(g, real("Merchant Raiders"), me)
    assert o.tapped
    g.begin_turn(ops[0])
    assert o.tapped
    me.battlefield.remove(mr)
    g.begin_turn(ops[0])
    assert not o.tapped


def test_midnight_pathlighter_only_legends_block():
    g, me, ops = new_game()
    put(g, real("Midnight Pathlighter"), me)
    a = put(g, creature("A", "2", 2, 2), me)
    b = put(g, creature("B", "2", 2, 2), ops[0])
    lg = put(g, creature("L", "2", 2, 2, legendary=True), ops[0])
    assert not g._can_block_evasion(a, b) and g._can_block_evasion(a, lg)


def test_minds_aglow_everyone_draws_x():
    g, me, ops = new_game()
    give_lands(g, me, 3)
    real("Minds Aglow").on_cast_resolve(g, me, [])
    assert len(me.hand) == 3 and len(ops[0].hand) == 3


def test_minimus_containment_makes_treasure():
    g, me, ops = new_game()
    o = put(g, creature("O", "2", 5, 5), ops[0])
    mc = put(g, real("Minimus Containment"), me)
    mc.enchanting = o
    g._any_aura_ntc = True
    assert not o.is_creature() and o.abilities_off()
    assert o in ops[0].mana_sources() and set(ops[0].produced(o)) == set("WUBRG")
    assert ops[0].pay(Cost(1, ())) and o not in ops[0].battlefield


def test_minion_of_the_mighty_pack_tactics_dragon():
    g, me, ops = new_game()
    mn = put(g, real("Minion of the Mighty"), me)
    big = put(g, creature("Big", "6", 6, 6), me)
    for x in (mn, big):
        x.summoning_sick = False
    dr = creature("Shivan", "4RR", 5, 5)
    dr.subtypes = {"Dragon"}
    me.hand.append(dr)
    decl = g._declare_attackers(me, [(mn, ops[0]), (big, ops[0])])
    assert any(pm.name == "Shivan" and pm.attacking is ops[0] for pm in me.battlefield)
    assert any(pm.name == "Shivan" for pm in decl)


def test_minn_puts_permanent_when_illusion_dies():
    g, me, ops = new_game()
    put(g, real("Minn, Wily Illusionist"), me)
    il = creature("Ill", "1", 3, 1)
    il.subtypes = {"Illusion"}
    il = put(g, il, me)
    me.hand.append(creature("Three", "3", 3, 3))
    g.destroy(il)
    run(g)
    assert any(pm.name == "Three" for pm in me.battlefield)


def test_portal_mage_redirects_attack():
    g, me, ops = new_game(2)
    a = put(g, creature("A", "2", 4, 4), ops[0])
    a.summoning_sick = False
    decl = g._declare_attackers(ops[0], [(a, me)])
    g._combat_on = True
    put(g, real("Portal Mage"), me)
    assert a.attacking is ops[1]


def test_missy_returns_dead_creature_face_down():
    g, me, ops = new_game()
    put(g, real("Missy"), me)
    o = put(g, creature("Vic", "4", 4, 4), ops[0])
    g.destroy(o)
    run(g)
    cy = [pm for pm in me.battlefield if pm.has_subtype("cyberman")]
    assert cy and cy[0].tapped and (cy[0].power, cy[0].toughness) == (2, 2) and "artifact" in cy[0].card.types


def test_mobilizer_mech_crewed_animates_other_vehicle():
    g, me, ops = new_game()
    mm = put(g, real("Mobilizer Mech"), me)
    other = put(g, build("Cart", "{1}", "Artifact — Vehicle", "Crew 1", 3, 3), me)
    c = put(g, creature("Pilot", "3", 3, 3), me)
    idx = next(i for i, ab in enumerate(mm.card.activated_abilities) if ab["label"].startswith("Tripular"))
    assert g.activate_ability(mm, idx)
    run(g)
    assert mm.is_creature() and other.is_creature()


def test_mogis_damages_or_sacrifice():
    g, me, ops = new_game()
    put(g, real("Mogis, God of Slaughter"), me)
    g.emit("each_upkeep", active=ops[0])
    run(g)
    assert ops[0].life == 38


def test_molecule_man_grants_miracle():
    g, me, ops = new_game()
    put(g, real("Molecule Man"), me)
    c = creature("Big", "9", 9, 9)
    assert g.miracle_cost_of(me, c) is not None
    me.library.append(c)
    me.draw(1, g)
    run(g)
    assert any(pm.name == "Big" for pm in me.battlefield)


def test_molten_disaster_kicked_split_second():
    g, me, ops = new_game()
    c = real("Molten Disaster")
    assert c.split_second_kicked
    c._kicked = True
    from engine import StackObject
    g.stack.append(StackObject(me, lambda g: None, source=c, label="spell:Molten Disaster"))
    assert g.split_second_on_stack()


def test_momentous_fall_draws_power_gains_toughness():
    g, me, ops = new_game()
    put(g, creature("Fat", "3", 4, 6), me)
    mf = real("Momentous Fall")
    assert cast(g, me, mf)
    assert len(me.hand) == 4 and me.life == 46


def test_moraug_bonus_per_attack():
    g, me, ops = new_game()
    put(g, real("Moraug, Fury of Akoum"), me)
    a = put(g, creature("A", "2", 2, 2), me)
    a.summoning_sick = False
    g._declare_attackers(me, [(a, ops[0])])
    assert a.power == 3


def test_mordant_dragon_redirects_damage():
    g, me, ops = new_game()
    d = put(g, real("Mordant Dragon"), me)
    o = put(g, creature("O", "3", 3, 5), ops[0])
    g.deal_damage(d, ops[0], 5, combat=True)
    run(g)
    assert o not in ops[0].battlefield


def test_motivated_pony_food_bonus():
    g, me, ops = new_game()
    import cards as _c
    pony = put(g, real("Motivated Pony"), me)
    pony.summoning_sick = False
    _c.make_resource_token(g, me, "Food")
    g._declare_attackers(me, [(pony, ops[0])])
    assert pony.power == 6 and not pony.tapped


def test_mr_foxglove_draws_difference():
    g, me, ops = new_game()
    f = put(g, real("Mr. Foxglove"), me)
    f.summoning_sick = False
    ops[0].hand = [land("Forest", [G], basic=True) for _ in range(5)]
    g._declare_attackers(me, [(f, ops[0])])
    assert len(me.hand) == 5


def test_pramikon_restricts_attacks_to_direction():
    g, me, ops = new_game(2)
    pr = put(g, real("Pramikon, Sky Rampart"), ops[0])
    pr._attack_dir = "left"
    a = put(g, creature("A", "2", 2, 2), me)
    a.summoning_sick = False
    decl = g._declare_attackers(me, [(a, ops[1])])
    assert decl and a.attacking is ops[0]


def test_naktamun_prepares():
    g, me, ops = new_game()
    nk = put(g, real("Naktamun Lorespinner"), me)
    g.emit("upkeep", player=me)
    run(g)
    assert nk._prepared


def test_narci_drains_on_final_chapter():
    g, me, ops = new_game()
    put(g, real("Narci, Fable Singer"), me)
    saga = put(g, real("The Eldest Reborn"), me)
    saga.card.on_etb  # capítulo I ya corrió
    for _ in range(2):
        g.emit("upkeep", player=me)
        run(g)
    assert ops[0].life == 40 - 5 and me.life >= 45


def test_necron_overlord_x_tap_artifacts():
    g, me, ops = new_game()
    n = put(g, real("Necron Overlord"), me)
    n.summoning_sick = False
    for i in range(2):
        put(g, artifact(f"Art{i}"), me)
    give_lands(g, me, 2)
    idx = len(n.card.activated_abilities) - 1
    assert g.activate_ability(n, idx, targets=[ops[0]], x=2)
    run(g)
    assert ops[0].life == 38 and all(pm.tapped for pm in me.battlefield if "artifact" in pm.card.types)
    n.tapped = False
    assert not g.activate_ability(n, idx, targets=[ops[0]], x=1)
