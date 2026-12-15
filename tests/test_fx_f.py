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


def test_neheb_loots_and_adds_mana():
    g, me, ops = new_game()
    n = put(g, real("Neheb, Dreadhorde Champion"), me)
    me.hand = [creature("Huge", "9", 9, 9), creature("Huge2", "9", 9, 9)]
    g.deal_damage(n, ops[0], 5, combat=True)
    run(g)
    assert me.mana_pool == 2 and len(me.hand) == 2 and len(me.graveyard) == 2


def test_new_perspectives_free_cycling():
    g, me, ops = new_game()
    put(g, real("New Perspectives"), me)
    cyc = build("Cycler", "{3}", "Creature — Beast", "Cycling {2}", 3, 3)
    me.hand = [cyc] + [land("Forest", [G], basic=True) for _ in range(6)]
    assert g.cycle_card(me, cyc)


def test_next_of_kin_puts_creature_and_returns():
    g, me, ops = new_game()
    big = put(g, creature("Big", "5", 5, 5), me)
    nk = put(g, real("Next of Kin"), me)
    nk.enchanting = big
    me.hand.append(creature("Small", "3", 3, 3))
    g.destroy(big)
    run(g)
    sm = next(pm for pm in me.battlefield if pm.name == "Small")
    g.end_turn(me)
    back = next((pm for pm in me.battlefield if pm.name == "Next of Kin"), None)
    assert back is not None and back.enchanting is sm


def test_nick_valentine_investigates():
    g, me, ops = new_game()
    put(g, real("Nick Valentine, Private Eye"), me)
    a = put(g, build("Bot", "{2}", "Artifact Creature — Robot", "", 1, 1), me)
    g.destroy(a)
    run(g)
    assert any(pm.name == "Clue" for pm in me.battlefield)


def test_nightshade_assassin_reveals_black():
    g, me, ops = new_game()
    o = put(g, creature("O", "2", 2, 2), ops[0])
    me.hand = [creature("Bk1", "B", 1, 1), creature("Bk2", "1B", 1, 1)]
    put(g, real("Nightshade Assassin"), me)
    assert o not in ops[0].battlefield


def test_nihiloor_drains_owner_of_stolen_attacker():
    g, me, ops = new_game()
    put(g, real("Nihiloor"), me)
    st = put(g, creature("Stolen", "2", 2, 2), me)
    st.return_to = ops[0]
    st.summoning_sick = False
    g._declare_attackers(me, [(st, ops[0])])
    assert ops[0].life == 38 and me.life == 42


def test_ninja_pizza_foods_make_mana():
    g, me, ops = new_game()
    import cards as _c
    put(g, real("Ninja Pizza"), me)
    f = _c.make_resource_token(g, me, "Food")
    assert f in me.mana_sources() and me.pay(parse("R")) and f not in me.battlefield


def parse(s):
    from engine import parse_cost
    return parse_cost(s)


def test_noble_quarry_lure():
    g, me, ops = new_game()
    nq = put(g, real("Noble Quarry"), me)
    nq.summoning_sick = False
    b1 = put(g, creature("B1", "2", 2, 2), ops[0])
    b2 = put(g, creature("B2", "2", 2, 2), ops[0])
    decl = g._declare_attackers(me, [(nq, ops[0])])
    g._after_blocks(decl)
    assert len(nq.blocked_by) == 2


def test_nogi_becomes_dragon():
    g, me, ops = new_game()
    n = put(g, real("Nogi, Draco-Zealot"), me)
    n.summoning_sick = False
    for i in range(3):
        d = creature(f"D{i}", "2", 1, 1)
        d.subtypes = {"Dragon"}
        put(g, d, me)
    g._declare_attackers(me, [(n, ops[0])])
    assert (n.power, n.toughness) == (5, 5) and n.has("flying") and n.has_subtype("dragon")


def test_noxious_ghoul_shrinks_non_zombies():
    g, me, ops = new_game()
    o = put(g, creature("O", "1", 1, 1), ops[0])
    put(g, real("Noxious Ghoul"), me)
    assert o not in ops[0].battlefield


def test_numot_destroys_lands():
    g, me, ops = new_game()
    n = put(g, real("Numot, the Devastator"), me)
    give_lands(g, ops[0], 3)
    give_lands(g, me, 3, colors=(R,))
    g.deal_damage(n, ops[0], 6, combat=True)
    run(g)
    assert len(ops[0].lands()) == 1


def test_nyssa_sacrifices_and_draws():
    g, me, ops = new_game()
    import cards as _c
    ny = put(g, real("Nyssa of Traken"), me)
    ny.summoning_sick = False
    _c.make_resource_token(g, me, "Clue")
    _c.make_resource_token(g, me, "Clue")
    g._declare_attackers(me, [(ny, ops[0])])
    assert len(me.hand) == 2 and not any(pm.name == "Clue" for pm in me.battlefield)


def test_oath_of_teferi_twice():
    g, me, ops = new_game()
    put(g, real("Oath of Teferi"), me)
    pw = put(g, real("Chandra, Torch of Defiance"), me)
    assert g.activate_loyalty(pw, 0)
    run(g)
    assert g.activate_loyalty(pw, 0)
    run(g)
    assert not g.activate_loyalty(pw, 0)


def test_obuun_animates_land():
    g, me, ops = new_game()
    ob = put(g, real("Obuun, Mul Daya Ancestor"), me)
    give_lands(g, me, 1)
    g.emit("begin_combat", player=me)
    run(g)
    ln = me.lands()[0]
    assert ln.is_creature() and ln.power == ob.power and ln.has("trample")


def test_ojutai_taps_and_freezes():
    g, me, ops = new_game()
    oj = put(g, real("Ojutai, Soul of Winter"), me)
    oj.summoning_sick = False
    o = put(g, artifact("Rock"), ops[0])
    g._declare_attackers(me, [(oj, ops[0])])
    assert o.tapped and o.frozen


def test_oloro_from_command_zone():
    g, me, ops = new_game()
    ol = real("Oloro, Ageless Ascetic")
    me.command.append(ol)
    g.emit("upkeep", player=me)
    run(g)
    assert me.life == 42


def test_ominous_harvest_gravestorm():
    g, me, ops = new_game()
    for i in range(2):
        c = put(g, creature(f"C{i}", "1", 1, 1), me)
        g.destroy(c)
    assert g.bf_to_gy_this_turn() == 2
    oh = real("Ominous Harvest")
    assert oh.gravestorm
    assert cast(g, me, oh, targets=[me])
    assert len(me.hand) >= 3


def test_one_with_the_multiverse_free_once():
    g, me, ops = new_game()
    put(g, real("One with the Multiverse"), me)
    g.turn = 1
    g.active_index = 0
    big = creature("Big", "7", 7, 7)
    me.hand.append(big)
    assert g.effective_cost(me, big).cmc == 0
    assert g.cast(me, big)
    run(g)
    big2 = creature("Big2", "7", 7, 7)
    me.hand.append(big2)
    assert g.effective_cost(me, big2).cmc == 7


def test_open_the_way_caps_x_and_puts_lands():
    g, me, ops = new_game()
    ow = real("Open the Way")
    assert ow.x_max_fn(g, me) == 2
    g.spell_x = 2
    ow.on_cast_resolve(g, me, [])
    assert len(me.lands()) == 2 and all(pm.tapped for pm in me.lands())


def test_order_of_succession_swaps():
    g, me, ops = new_game()
    a = put(g, creature("Mine", "1", 1, 1), me)
    b = put(g, creature("Theirs", "5", 5, 5), ops[0])
    real("Order of Succession").on_cast_resolve(g, me, [])
    assert b in me.battlefield and a in ops[0].battlefield


def test_panoptic_projektor_doubles_face_up_triggers():
    g, me, ops = new_game()
    put(g, real("Panoptic Projektor"), me)
    put(g, real("Mastery of the Unseen"), me)
    put(g, creature("C", "2", 2, 2), me)
    g.emit("turned_face_up", player=me, perm=None)
    run(g)
    assert me.life == 42


def test_pantlaza_discovers_once_per_turn():
    g, me, ops = new_game()
    me.library = [creature("Hit", "3", 3, 3)] + [land("Forest", [G], basic=True)]
    put(g, real("Pantlaza, Sun-Favored"), me)
    assert any(pm.name == "Hit" for pm in me.battlefield)


def test_paradise_plume_gain_on_color():
    g, me, ops = new_game()
    pp = put(g, real("Paradise Plume"), me)
    pp.chosen_color = "G"
    g.emit("any_cast", caster=ops[0], card=creature("Elf", "G", 1, 1))
    run(g)
    assert me.life == 41


def test_peel_from_reality_bounces_both():
    g, me, ops = new_game()
    a = put(g, creature("Mine", "1", 1, 1), me)
    b = put(g, creature("Theirs", "5", 5, 5), ops[0])
    real("Peel from Reality").on_cast_resolve(g, me, [])
    assert a not in me.battlefield and b not in ops[0].battlefield
    assert any(c.name == "Theirs" for c in ops[0].hand)


def test_peema_energy():
    g, me, ops = new_game()
    put(g, creature("Big", "5", 6, 6), me)
    put(g, real("Peema Aether-Seer"), me)
    assert me.energy == 6


def test_pendant_of_prosperity_enters_under_opponent():
    g, me, ops = new_game()
    pp = put(g, real("Pendant of Prosperity"), me)
    assert pp in ops[0].battlefield


def test_photon_adds_mana():
    g, me, ops = new_game()
    ph = put(g, real("Photon, Mighty Marvel"), me)
    g.deal_damage(ph, ops[0], 2, combat=True)
    run(g)
    assert me.mana_pool == 2


def test_phyrexian_processor_life_and_minion():
    g, me, ops = new_game()
    pp = put(g, real("Phyrexian Processor"), me)
    assert pp._life_paid == 10 and me.life == 30
    pp.tapped = False
    give_lands(g, me, 4)
    idx = next(i for i, ab in enumerate(pp.card.activated_abilities) if ab.get("tap"))
    assert g.activate_ability(pp, idx)
    run(g)
    tok = next(pm for pm in me.battlefield if pm.name == "Phyrexian Minion")
    assert (tok.power, tok.toughness) == (10, 10)


def test_planar_nexus_types():
    g, me, ops = new_game()
    pn = put(g, real("Planar Nexus"), me)
    assert pn.has_subtype("gate") and pn.has_subtype("desert") and pn.has_subtype("urza's")


def test_prismatic_strands_flashback_tap_white():
    g, me, ops = new_game()
    ps = real("Prismatic Strands")
    me.graveyard.append(ps)
    w = put(g, creature("Wh", "W", 1, 1), me)
    assert g.play_from_graveyard(me, ps)
    run(g)
    assert w.tapped and ps in me.exile


def test_pristine_angel_conditional_protection():
    g, me, ops = new_game()
    pa = put(g, real("Pristine Angel"), me)
    bolt = build("Shock", "{R}", "Instant", "Shock deals 2 damage to any target.")
    g._resolving_card = bolt
    assert not g.can_target(ops[0], pa)
    pa.tapped = True
    assert g.can_target(ops[0], pa)
    g._resolving_card = None


def test_psionic_ritual_replicate_by_tapping_horrors():
    g, me, ops = new_game()
    pr = real("Psionic Ritual")
    h = creature("Hor", "2", 2, 2)
    h.subtypes = {"Horror"}
    h = put(g, h, me)
    ops[0].graveyard.append(build("Bolt", "{R}", "Instant", "Lightning Bolt deals 3 damage to any target."))
    assert cast(g, me, pr)
    assert h.tapped and pr._replicate_copies == 1


def test_psychic_paper_sets_name_and_type():
    g, me, ops = new_game()
    pp = put(g, real("Psychic Paper"), me)
    c = put(g, creature("Joe", "2", 2, 2), me)
    elf = creature("Elfo", "G", 1, 1)
    elf.subtypes = {"Elf"}
    put(g, elf, me)
    give_lands(g, me, 2)
    idx = next(i for i, ab in enumerate(pp.card.activated_abilities) if ab["label"].startswith("Equipar"))
    assert g.activate_ability(pp, idx)
    run(g)
    host = pp.enchanting
    assert host is not None and host.has_subtype(pp._eq_set_type) and host.name == pp._eq_set_name


def test_radiant_flames_converge():
    g, me, ops = new_game()
    o = put(g, creature("O", "2", 2, 2), ops[0])
    rf = real("Radiant Flames")
    rf._colors_spent = ["R", "G", "R"]
    g._resolving_card = rf
    rf.on_cast_resolve(g, me, [])
    assert o not in ops[0].battlefield


def test_rain_of_riches_cascade_with_treasure():
    g, me, ops = new_game()
    put(g, real("Rain of Riches"), me)
    me.library = [creature("Casc", "2", 2, 2)] + [land("Forest", [G], basic=True) for _ in range(3)]
    spell = creature("Big", "4", 4, 4)
    me.hand.append(spell)
    give_lands(g, me, 2)
    assert g.cast(me, spell)
    run(g)
    assert any(pm.name == "Casc" for pm in me.battlefield)


def test_rakdos_cast_restriction():
    g, me, ops = new_game()
    rk = real("Rakdos, Lord of Riots")
    assert not rk.cast_only_if(g, me)
    ops[0].life -= 1
    assert rk.cast_only_if(g, me)


def test_rampaging_yao_guai_destroys_artifacts():
    g, me, ops = new_game()
    a1 = put(g, build("Rock", "{2}", "Artifact", ""), ops[0])
    a2 = put(g, build("Rock2", "{3}", "Artifact", ""), ops[0])
    yg = real("Rampaging Yao Guai")
    yg._cast_x = 3
    put(g, yg, me)
    assert a2 not in ops[0].battlefield and a1 in ops[0].battlefield


def test_ravener_forces_attack_on_other_opponent():
    g, me, ops = new_game(2)
    o = put(g, creature("O", "2", 4, 4), ops[0])
    o.summoning_sick = False
    g.turn = 2
    g.active_index = 1
    put(g, real("Ravener"), me)
    decl = g._declare_attackers(ops[0], [(o, me)])
    assert o.attacking is ops[1]


def test_ravenous_gigantotherium_divides_and_fights():
    g, me, ops = new_game()
    o = put(g, creature("O", "2", 2, 2), ops[0])
    rg = put(g, real("Ravenous Gigantotherium"), me)
    assert o not in ops[0].battlefield and rg.damage == 2


def test_ravenous_rotbelly_edict():
    g, me, ops = new_game()
    for i in range(2):
        z = creature(f"Z{i}", "1", 1, 1)
        z.subtypes = {"Zombie"}
        put(g, z, me)
    for i in range(3):
        put(g, creature(f"O{i}", "1", 2, 2), ops[0])
    put(g, real("Ravenous Rotbelly"), me)
    assert len(ops[0].creatures()) == 1


def test_raving_dead_halves_life():
    g, me, ops = new_game()
    rd = put(g, real("Raving Dead"), me)
    g.emit("begin_combat", player=me)
    run(g)
    assert rd.must_attack and rd._must_attack_target[1] is ops[0]
    g.deal_damage(rd, ops[0], 2, combat=True)
    run(g)
    assert ops[0].life == 19


def test_razorfield_ripper_energy_and_reconfigure():
    g, me, ops = new_game()
    rr = put(g, real("Razorfield Ripper"), me)
    rr.summoning_sick = False
    g._declare_attackers(me, [(rr, ops[0])])
    assert me.energy == 1 and rr.power == 4
    c = put(g, creature("Host", "2", 2, 2), me)
    give_lands(g, me, 2)
    idx = next(i for i, ab in enumerate(rr.card.activated_abilities) if ab["label"] == "Reconfigurar: anexar")
    assert g.activate_ability(rr, idx)
    run(g)
    assert rr.enchanting is c and not rr.is_creature()


def test_reality_scramble_swaps_permanent():
    g, me, ops = new_game()
    rk = put(g, build("Rock", "{2}", "Artifact", ""), me)
    me.library.append(build("Better", "{5}", "Artifact", ""))
    real("Reality Scramble").on_cast_resolve(g, me, [rk])
    assert rk not in me.battlefield and any(pm.name == "Better" for pm in me.battlefield)


def test_realmbreaker_praetors():
    g, me, ops = new_game()
    rb = put(g, real("Realmbreaker, the Invasion Tree"), me)
    pr = creature("Praetor X", "5", 5, 5)
    pr.subtypes = {"Phyrexian", "Praetor"}
    me.library.append(pr)
    give_lands(g, me, 10)
    idx = len(rb.card.activated_abilities) - 1
    assert g.activate_ability(rb, idx)
    run(g)
    assert any(pm.name == "Praetor X" for pm in me.battlefield)


def test_refuse_damages_spell_controller():
    g, me, ops = new_game()
    from engine import StackObject
    sp = creature("Big", "6", 6, 6)
    obj = StackObject(ops[0], lambda g: None, source=sp, label="spell:Big")
    g.stack.append(obj)
    real("Refuse").on_cast_resolve(g, me, [obj])
    assert ops[0].life == 34


def test_relic_seeker_renowned_tutors():
    g, me, ops = new_game()
    rs = put(g, real("Relic Seeker"), me)
    me.library.append(build("Sword", "{2}", "Artifact — Equipment", "Equip {2}"))
    g.deal_damage(rs, ops[0], 2, combat=True)
    run(g)
    assert any(c.name == "Sword" for c in me.hand)


def test_reverse_the_sands_swaps_with_highest():
    g, me, ops = new_game()
    me.life = 5
    real("Reverse the Sands").on_cast_resolve(g, me, [])
    assert me.life == 40 and ops[0].life == 5


def test_rienne_anthem_and_return():
    g, me, ops = new_game()
    put(g, real("Rienne, Angel of Rebirth"), me)
    mc = put(g, build("Gold", "{G}{W}", "Creature — Bear", "", 2, 2), me)
    assert mc.power == 3
    g.destroy(mc)
    run(g)
    g.end_turn(me)
    assert any(c.name == "Gold" for c in me.hand)


def test_righteous_authority_and_well_of_ideas_draw_extra():
    g, me, ops = new_game()
    put(g, real("Well of Ideas"), me)
    h = len(ops[0].hand)
    g.turn = 2
    g.active_index = 1
    g.begin_turn(ops[0])
    assert len(ops[0].hand) == h + 2


def test_rivers_rebuke_bounces_all():
    g, me, ops = new_game()
    put(g, creature("O1", "2", 2, 2), ops[0])
    put(g, artifact("Rock"), ops[0])
    give_lands(g, ops[0], 1)
    real("River's Rebuke").on_cast_resolve(g, me, [ops[0]])
    assert [pm.name for pm in ops[0].battlefield] == ["Land"]


def test_roar_of_resistance_pumps_attackers():
    g, me, ops = new_game()
    put(g, real("Roar of Resistance"), me)
    a = put(g, creature("A", "2", 2, 2), me)
    a.summoning_sick = False
    give_lands(g, me, 2, colors=(R,))
    g._declare_attackers(me, [(a, ops[0])])
    run(g)
    assert a.power == 4


def test_robobrain_energy():
    g, me, ops = new_game()
    put(g, build("Bot", "{2}", "Artifact Creature — Robot", "", 1, 1), me)
    put(g, real("Robobrain War Mind"), me)
    assert me.energy == 2


def test_rolling_hamsphere_hamster_bonus():
    g, me, ops = new_game()
    rh = put(g, real("Rolling Hamsphere"), me)
    rh.temp_creature = True
    h = creature("Ham", "1", 1, 1)
    h.subtypes = {"Hamster"}
    put(g, h, me)
    assert rh.power == 5


def test_run_away_together_bounces_two():
    g, me, ops = new_game()
    a = put(g, creature("Mine", "1", 1, 1), me)
    b = put(g, creature("Theirs", "4", 4, 4), ops[0])
    real("Run Away Together").on_cast_resolve(g, me, [])
    assert a not in me.battlefield and b not in ops[0].battlefield


def test_run_for_your_life_haste_evasion():
    g, me, ops = new_game()
    a = put(g, creature("A", "2", 2, 2), me)
    b = put(g, creature("B", "2", 2, 2), ops[0])
    real("Run for Your Life").on_cast_resolve(g, me, [a])
    assert a.has("haste") and not g._can_block_evasion(a, b)


def test_ruthless_winnower_each_upkeep():
    g, me, ops = new_game()
    put(g, real("Ruthless Winnower"), me)
    o = put(g, creature("O", "2", 2, 2), ops[0])
    g.emit("each_upkeep", active=ops[0])
    run(g)
    assert o not in ops[0].battlefield


def test_ruxa_vanilla_assigns_unblocked():
    g, me, ops = new_game()
    put(g, real("Ruxa, Patient Professor"), me)
    v = put(g, creature("Vanilla", "2", 2, 2), me)
    assert v.has("assign_unblocked")


def test_sadistic_shell_game_destroys():
    g, me, ops = new_game(2)
    put(g, creature("O1", "2", 2, 2), ops[0])
    put(g, creature("O2", "2", 3, 3), ops[1])
    mine = put(g, creature("Mine", "2", 2, 2), me)
    real("Sadistic Shell Game").on_cast_resolve(g, me, [])
    assert mine in me.battlefield and not ops[0].creatures() and not ops[1].creatures()


def test_sage_of_the_maze_any_combination():
    g, me, ops = new_game()
    sg = put(g, real("Sage of the Maze"), me)
    sg.summoning_sick = False
    assert me.pay(parse("WU")) and sg.tapped


def test_sally_sparrow_investigates_once():
    g, me, ops = new_game()
    put(g, real("Sally Sparrow"), me)
    for i in range(2):
        c = put(g, creature(f"C{i}", "1", 1, 1), me)
        g.destroy(c)
        run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Clue") == 1


def test_salvation_colossus_unearth_energy():
    g, me, ops = new_game()
    sc = real("Salvation Colossus")
    me.graveyard.append(sc)
    me.energy = 8
    assert g.play_from_graveyard(me, sc)
    assert me.energy == 0 and any(pm.name == "Salvation Colossus" for pm in me.battlefield)


def test_sanctuary_blade_protection_color():
    g, me, ops = new_game()
    sb = put(g, real("Sanctuary Blade"), me)
    c = put(g, creature("Host", "2", 2, 2), me)
    put(g, creature("Redguy", "R", 2, 2), ops[0])
    give_lands(g, me, 3)
    idx = next(i for i, ab in enumerate(sb.card.activated_abilities) if ab["label"].startswith("Equipar"))
    assert g.activate_ability(sb, idx)
    run(g)
    assert "red" in c.protections()


def test_saskia_redirects_combat_damage():
    g, me, ops = new_game(2)
    sk = put(g, real("Saskia the Unyielding"), me)
    sk.chosen_opp = ops[1]
    a = put(g, creature("A", "2", 3, 3), me)
    g.deal_damage(a, ops[0], 3, combat=True)
    run(g)
    assert ops[1].life == 37


def test_sauron_ring_on_commander_death():
    g, me, ops = new_game()
    put(g, real("Sauron, Lord of the Rings"), me)
    cmd = ops[0].commanders[0] if getattr(ops[0], "commanders", None) else ops[0].commander
    ops[0].command.remove(cmd) if cmd in ops[0].command else None
    pm = put(g, cmd, ops[0])
    t0 = getattr(me, "ring_level", 0)
    g.destroy(pm)
    run(g)
    assert getattr(me, "ring_level", 0) == t0 + 1


def test_scholarship_sponsor_ramps_behind():
    g, me, ops = new_game()
    give_lands(g, ops[0], 3)
    me.library = [land("Forest", [G], basic=True) for _ in range(5)]
    put(g, real("Scholarship Sponsor"), me)
    assert len(me.lands()) == 3


def test_secret_arcade_types():
    g, me, ops = new_game()
    sa = put(g, real("Secret Arcade"), me)
    c = put(g, creature("C", "2", 2, 2), me)
    run(g)
    assert "enchantment" in c.card.types
    g.destroy(c)
    run(g)
    assert "enchantment" not in c.card.types


def test_seeker_of_slaanesh_forces_attack():
    g, me, ops = new_game()
    put(g, real("Seeker of Slaanesh"), me)
    o = put(g, creature("O", "2", 2, 2), ops[0])
    o.summoning_sick = False
    decl = g._declare_attackers(ops[0], [])
    assert o in decl


def test_sehts_tiger_player_protection():
    g, me, ops = new_game()
    put(g, creature("Red", "R", 2, 2), ops[0])
    put(g, real("Seht's Tiger"), me)
    assert "red" in me.protections()


def test_selvala_adds_x():
    g, me, ops = new_game()
    sv = put(g, real("Selvala, Heart of the Wilds"), me)
    sv.summoning_sick = False
    put(g, creature("Big", "5", 5, 5), me)
    give_lands(g, me, 1)
    idx = len(sv.card.activated_abilities) - 1
    assert g.activate_ability(sv, idx)
    run(g)
    assert me.mana_pool == 5


def test_serene_master_exchanges_power():
    g, me, ops = new_game()
    sm = put(g, real("Serene Master"), me)
    a = put(g, creature("Atk", "5", 7, 7), ops[0])
    a.summoning_sick = False
    decl = g._declare_attackers(ops[0], [(a, me)])
    g._apply_block_pairs(decl, [(a, sm)])
    g._combat_block_triggers(decl)
    assert sm.power == 7 and a.power == 0


def test_serra_avenger_turn_restriction():
    g, me, ops = new_game()
    sa = real("Serra Avenger")
    g.active_index = 0
    me.turns_taken = 2
    assert not sa.cast_only_if(g, me)
    me.turns_taken = 4
    assert sa.cast_only_if(g, me)


def test_servant_of_the_conduit_energy_mana():
    g, me, ops = new_game()
    sv = put(g, real("Servant of the Conduit"), me)
    sv.summoning_sick = False
    assert me.energy == 2
    assert me.pay(parse("U")) and me.energy == 1


def test_shadowgrange_madness_life():
    g, me, ops = new_game()
    sa = real("Shadowgrange Archfiend")
    assert sa.madness.cmc == 3 and sa.madness_life == 8


def test_shared_trauma_mills_everyone():
    g, me, ops = new_game()
    give_lands(g, me, 2)
    real("Shared Trauma").on_cast_resolve(g, me, [])
    assert len(me.graveyard) == 2 and len(ops[0].graveyard) == 2


def test_shields_of_velis_vel_all_types():
    g, me, ops = new_game()
    c = put(g, creature("C", "2", 2, 2), me)
    real("Shields of Velis Vel").on_cast_resolve(g, me, [me])
    assert c.toughness == 3 and c.has_subtype("elf") and c.has_subtype("dragon")


def test_shifting_sliver_block_rule():
    g, me, ops = new_game()
    ss = put(g, real("Shifting Sliver"), me)
    b = put(g, creature("B", "2", 2, 2), ops[0])
    assert not g._can_block_evasion(ss, b)


def test_shipbreaker_kraken_monstrous_lock():
    g, me, ops = new_game()
    k = put(g, real("Shipbreaker Kraken"), me)
    o = put(g, creature("O", "2", 2, 2), ops[0])
    g._push_self_trigger(k, "monstrous", "x")
    run(g)
    assert o.tapped
    g.begin_turn(ops[0])
    assert o.tapped


def test_showstopping_surprise_face_up_and_damage():
    g, me, ops = new_game()
    real_c = creature("Real", "4", 5, 5)
    px = g._face_down_proxy(real_c, me, "manifest")
    pm = put(g, px, me)
    o = put(g, creature("O", "2", 4, 4), ops[0])
    real("Showstopping Surprise").on_cast_resolve(g, me, [pm])
    assert pm.name == "Real" and o not in ops[0].battlefield


def test_shriekwood_untaps_lands():
    g, me, ops = new_game()
    sw = put(g, real("Shriekwood Devourer"), me)
    sw.summoning_sick = False
    give_lands(g, me, 3)
    for pm in me.lands():
        pm.tapped = True
    g._declare_attackers(me, [(sw, ops[0])])
    run(g)
    assert not any(pm.tapped for pm in me.lands())


def test_siege_behemoth_unblocked_damage():
    g, me, ops = new_game()
    sb = put(g, real("Siege Behemoth"), me)
    a = put(g, creature("A", "2", 3, 3), me)
    assert not a.has("assign_unblocked")
    sb.attacking = ops[0]
    assert a.has("assign_unblocked")


def test_sigardas_aid_flash_auras():
    g, me, ops = new_game()
    put(g, real("Sigarda's Aid"), me)
    eq = build("Sword", "{2}", "Artifact — Equipment", "Equip {2}")
    me.hand.append(eq)
    assert g.flash_granted(eq)


def test_sigardas_vanguard_double_strike_different_powers():
    g, me, ops = new_game()
    a = put(g, creature("A", "2", 2, 2), me)
    b = put(g, creature("B", "2", 2, 3), me)
    c = put(g, creature("C", "3", 3, 3), me)
    put(g, real("Sigarda's Vanguard"), me)
    ds = [x for x in (a, b, c) if x.has("double_strike")]
    assert len(ds) == 2 and c in ds


def test_sigardian_zealot_pumps():
    g, me, ops = new_game()
    z = put(g, real("Sigardian Zealot"), me)
    a = put(g, creature("A", "1", 1, 1), me)
    g.emit("begin_combat", player=me)
    run(g)
    assert a.power == 4 and a.has("vigilance")


def test_silent_arbiter_one_blocker():
    g, me, ops = new_game()
    put(g, real("Silent Arbiter"), ops[0])
    a1 = put(g, creature("A1", "2", 2, 2), me)
    a2 = put(g, creature("A2", "2", 2, 2), me)
    for a in (a1, a2):
        a.summoning_sick = False
    b1 = put(g, creature("B1", "2", 2, 2), ops[0])
    b2 = put(g, creature("B2", "2", 2, 2), ops[0])
    decl = g._declare_attackers(me, [(a1, ops[0])])
    g._apply_block_pairs(decl, [(a1, b1), (a1, b2)])
    assert len(a1.blocked_by) == 1


def test_silumgar_shrinks_defenders():
    g, me, ops = new_game()
    s = put(g, real("Silumgar, the Drifting Death"), me)
    s.summoning_sick = False
    o = put(g, creature("O", "1", 1, 1), ops[0])
    g._declare_attackers(me, [(s, ops[0])])
    assert o not in ops[0].battlefield


def test_silver_shroud_costume_attaches():
    g, me, ops = new_game()
    c = put(g, creature("C", "2", 2, 2), me)
    sc = put(g, real("Silver Shroud Costume"), me)
    assert sc.enchanting is c and c.has("shroud")


def test_silver_surfer_forces_attacks():
    g, me, ops = new_game(2)
    ss = put(g, real("Silver Surfer, Galactus's Herald"), me)
    o = put(g, creature("O", "2", 3, 3), ops[1])
    g.active_index = 0
    g.deal_damage(ss, ops[0], 4, combat=True)
    run(g)
    assert getattr(o, "_must_attack_target", None) and o._must_attack_target[1] is ops[0]


def test_silverquill_lecturer_demonstrate_creatures():
    g, me, ops = new_game()
    put(g, real("Silverquill Lecturer"), me)
    big = creature("Big", "4", 4, 4)
    assert cast(g, me, big)
    assert sum(1 for pm in me.battlefield if pm.name == "Big") == 2
    assert any(pm.name == "Big" for pm in ops[0].battlefield)


def test_single_combat_keeps_one_and_locks_casting():
    g, me, ops = new_game()
    for i in range(2):
        put(g, creature(f"M{i}", "2", 2 + i, 2), me)
        put(g, creature(f"O{i}", "2", 2 + i, 2), ops[0])
    real("Single Combat").on_cast_resolve(g, me, [])
    assert len(me.creatures()) == 1 and len(ops[0].creatures()) == 1
    c = creature("New", "1", 1, 1)
    me.hand.append(c)
    give_lands(g, me, 1)
    assert not g.cast(me, c)


def test_sisay_counts_legendary_colors():
    g, me, ops = new_game()
    s = put(g, real("Sisay, Weatherlight Captain"), me)
    put(g, build("Legend", "{U}{B}", "Legendary Creature — Human", "", 1, 1), me)
    assert s.power == 4


def test_skeleton_crew_lord():
    g, me, ops = new_game()
    put(g, real("Skeleton Crew"), me)
    p = creature("Pir", "1", 1, 1)
    p.subtypes = {"Pirate"}
    p = put(g, p, me)
    assert p.power == 2


def test_skittering_cicada_colorless_pump():
    g, me, ops = new_game()
    sc = put(g, real("Skittering Cicada"), me)
    g.emit("cast", player=me, card=artifact("Rock"))
    run(g)
    assert sc.power == 4 and sc.has("trample")


def test_slaughter_the_strong_keeps_power_4():
    g, me, ops = new_game()
    a = put(g, creature("Two", "2", 2, 2), me)
    b = put(g, creature("Two2", "2", 2, 2), me)
    c = put(g, creature("Five", "5", 5, 5), me)
    real("Slaughter the Strong").on_cast_resolve(g, me, [])
    assert a in me.battlefield and b in me.battlefield and c not in me.battlefield


def test_sleep_taps_and_freezes():
    g, me, ops = new_game()
    o = put(g, creature("O", "2", 2, 2), ops[0])
    real("Sleep").on_cast_resolve(g, me, [ops[0]])
    g.begin_turn(ops[0])
    assert o.tapped


def test_smokebraider_only_elementals():
    g, me, ops = new_game()
    sb = put(g, real("Smokebraider"), me)
    sb.summoning_sick = False
    el = creature("Elem", "RR", 2, 2)
    el.subtypes = {"Elemental"}
    other = creature("Bear", "1G", 2, 2)
    me.hand += [other, el]
    assert not g.cast(me, other)
    assert g.cast(me, el)


def test_smoldering_stagecoach_cascade_next_instant():
    g, me, ops = new_game()
    st = put(g, real("Smoldering Stagecoach"), me)
    st.temp_creature = True
    st.summoning_sick = False
    g._declare_attackers(me, [(st, ops[0])])
    run(g)
    me.library = [creature("Hit", "1", 1, 1)] + me.library
    me.library.append(creature("Hit2", "1", 1, 1))
    ins = build("Opt", "{U}{U}", "Instant", "Draw a card.")
    assert cast(g, me, ins)
    assert any(pm.name.startswith("Hit") for pm in me.battlefield)


def test_sower_of_discord_links_players():
    g, me, ops = new_game(2)
    put(g, real("Sower of Discord"), me)
    a = put(g, creature("A", "2", 3, 3), me)
    g.deal_damage(a, ops[0], 3)
    run(g)
    assert ops[1].life == 37


def test_sphinx_revelation_pay_x_energy():
    g, me, ops = new_game()
    sx = put(g, real("Sphinx of the Revelation"), me)
    sx.summoning_sick = False
    me.energy = 3
    give_lands(g, me, 3, colors=(W, U))
    idx = len(sx.card.activated_abilities) - 1
    assert g.activate_ability(sx, idx, x=3)
    run(g)
    assert len(me.hand) == 3 and me.energy == 0


def test_sphinx_second_sun_extra_beginning_phase():
    g, me, ops = new_game()
    put(g, real("Sphinx of the Second Sun"), me)
    ln = put(g, land("Forest", [G], basic=True), me)
    ln.tapped = True
    g.active_index = 0
    g.emit("main2", player=me)
    run(g)
    h = len(me.hand)
    g.end_turn(me)
    assert not ln.tapped and len(me.hand) == h + 1


def test_spiteful_sliver_redirects():
    g, me, ops = new_game()
    put(g, real("Spiteful Sliver"), me)
    sl = creature("Sl", "2", 2, 5)
    sl.subtypes = {"Sliver"}
    sl = put(g, sl, me)
    o = put(g, creature("O", "3", 3, 3), ops[0])
    g.deal_damage(o, sl, 3)
    run(g)
    assert ops[0].life == 37


def test_starfield_of_nyx_animates():
    g, me, ops = new_game()
    put(g, real("Starfield of Nyx"), me)
    ens = [put(g, build(f"E{i}", "{3}", "Enchantment", ""), me) for i in range(4)]
    assert ens[0].is_creature() and (ens[0].power, ens[0].toughness) == (3, 3)


def test_stick_together_party():
    g, me, ops = new_game()
    cl = creature("Cl", "1", 1, 1)
    cl.subtypes = {"Cleric"}
    cl2 = creature("Cl2", "1", 2, 2)
    cl2.subtypes = {"Cleric"}
    wz = creature("Wz", "1", 1, 1)
    wz.subtypes = {"Wizard"}
    a, b, c = put(g, cl, me), put(g, cl2, me), put(g, wz, me)
    real("Stick Together").on_cast_resolve(g, me, [])
    assert len(me.creatures()) == 2 and c in me.battlefield


def test_stormtide_all_lands_islands():
    g, me, ops = new_game()
    put(g, real("Stormtide Leviathan"), me)
    f = put(g, land("Forest", [G], basic=True), ops[0])
    assert f.has_subtype("island") and "U" in ops[0].produced(f)


def test_stuffy_doll_reflects():
    g, me, ops = new_game()
    sd = put(g, real("Stuffy Doll"), me)
    sd.chosen_opp = ops[0]
    g.deal_damage(None, sd, 3)
    run(g)
    assert ops[0].life == 37


def test_sudden_demise_color():
    g, me, ops = new_game()
    r = put(g, creature("Red", "R", 2, 2), ops[0])
    gr = put(g, creature("Grn", "G", 2, 2), ops[0])
    g.spell_x = 2
    real("Sudden Demise").on_cast_resolve(g, me, [])
    assert (r in ops[0].battlefield) != (gr in ops[0].battlefield)


def test_sudden_substitution_swaps():
    g, me, ops = new_game()
    from engine import StackObject
    mine = put(g, creature("Mine", "1", 1, 1), me)
    sp = build("Divination", "{2}{U}", "Sorcery", "Draw two cards.")
    obj = StackObject(ops[0], lambda g: None, source=sp, label="spell:Divination")
    g.stack.append(obj)
    real("Sudden Substitution").on_cast_resolve(g, me, [obj, mine])
    assert mine in ops[0].battlefield and obj.controller is me
    run(g)
    assert len(me.hand) == 2


def test_summons_of_saruman():
    g, me, ops = new_game()
    me.library.append(build("Bolt", "{R}", "Instant", "Lightning Bolt deals 3 damage to any target."))
    g.spell_x = 2
    real("Summons of Saruman").on_cast_resolve(g, me, [])
    army = next(pm for pm in me.battlefield if pm.has_subtype("army"))
    assert army.power == 2 and army.has_subtype("orc")
    assert ops[0].life == 37 or any(pm.damage for pm in me.battlefield)


def test_surtland_free_instant():
    g, me, ops = new_game()
    se = put(g, real("Surtland Elementalist"), me)
    se.summoning_sick = False
    me.hand.append(build("Div", "{5}{U}", "Sorcery", "Draw two cards."))
    g._declare_attackers(me, [(se, ops[0])])
    run(g)
    assert len(me.hand) == 2


def test_svyelun_conditional_indestructible():
    g, me, ops = new_game()
    sv = put(g, real("Svyelun of Sea and Sky"), me)
    assert not sv.has("indestructible")
    for i in range(2):
        mf = creature(f"M{i}", "1", 1, 1)
        mf.subtypes = {"Merfolk"}
        put(g, mf, me)
    assert sv.has("indestructible")


def test_swift_reconfiguration_vehicle():
    g, me, ops = new_game()
    o = put(g, creature("O", "4", 4, 4), ops[0])
    put(g, real("Swift Reconfiguration"), me)
    assert not o.is_creature()
    assert any(ab["label"] == "Tripular 5" for ab in o.card.activated_abilities)


def test_sword_of_the_paruns():
    g, me, ops = new_game()
    sw = put(g, real("Sword of the Paruns"), me)
    a = put(g, creature("A", "2", 2, 2), me)
    b = put(g, creature("B", "2", 2, 2), me)
    sw.enchanting = a
    assert b.toughness == 4
    a.tapped = b.tapped = True
    assert b.power == 4 and b.toughness == 2


def test_sword_of_the_squeak_attaches():
    g, me, ops = new_game()
    sw = put(g, real("Sword of the Squeak"), me)
    r = creature("Rat", "1", 1, 1)
    r.subtypes = {"Rat"}
    r = put(g, r, me)
    assert sw.enchanting is r


def test_sycorax_villainous_choice():
    g, me, ops = new_game()
    ops[0].hand = [land("Forest", [G], basic=True)]
    put(g, real("Sycorax Commander"), me)
    assert ops[0].life == 39 or len(ops[0].hand) == 0


def test_sylvan_advocate_six_lands():
    g, me, ops = new_game()
    sa = put(g, real("Sylvan Advocate"), me)
    give_lands(g, me, 6)
    assert sa.power == 4


def test_tardis_cascade_with_time_lord():
    g, me, ops = new_game()
    td = put(g, real("TARDIS"), me)
    td.temp_creature = True
    td.summoning_sick = False
    tl = creature("Doc", "2", 2, 2)
    tl.subtypes = {"Time", "Lord"}
    put(g, tl, me)
    g._declare_attackers(me, [(td, ops[0])])
    run(g)
    me.library.append(creature("Hit", "1", 1, 1))
    assert cast(g, me, creature("Big", "4", 4, 4))
    assert any(pm.name == "Hit" for pm in me.battlefield)


def test_taigam_rebound():
    g, me, ops = new_game()
    tg = put(g, real("Taigam, Ojutai Master"), me)
    tg.attacked_turn = g.turn
    sp = build("Div", "{2}{U}", "Sorcery", "Draw two cards.")
    sp._cast_from_hand = True
    g.emit("cast", player=me, card=sp)
    run(g)
    assert sp._rebound_once


def test_take_the_bait_timing():
    g, me, ops = new_game()
    tb = real("Take the Bait")
    g.active_index = 1
    assert not tb.cast_only_if(g, me)
    g._combat_on = True
    assert tb.cast_only_if(g, me)


def test_tales_of_the_ancestors():
    g, me, ops = new_game()
    ops[0].hand = [land("Forest", [G], basic=True) for _ in range(4)]
    real("Tales of the Ancestors").on_cast_resolve(g, me, [])
    assert len(me.hand) == 4


def test_tanazir_sets_base():
    g, me, ops = new_game()
    tz = put(g, real("Tanazir Quandrix"), me)
    tz.summoning_sick = False
    a = put(g, creature("A", "1", 1, 1), me)
    g._declare_attackers(me, [(tz, ops[0])])
    run(g)
    assert (a.power, a.toughness) == (tz.power, tz.toughness)


def test_tangletrove_kelp_clues():
    g, me, ops = new_game()
    import cards as _c
    put(g, real("Tangletrove Kelp"), me)
    cl = _c.make_resource_token(g, me, "Clue")
    g.emit("each_combat", active=me)
    run(g)
    assert cl.is_creature() and cl.power == 6


def test_tangleweave_armor_commander_mv():
    g, me, ops = new_game()
    ta = put(g, real("Tangleweave Armor"), me)
    germ = ta.enchanting
    assert germ is not None and germ.power == 3


def test_tectonic_hellion():
    g, me, ops = new_game()
    th = put(g, real("Tectonic Hellion"), me)
    give_lands(g, ops[0], 5)
    give_lands(g, me, 2)
    g._declare_attackers(me, [(th, ops[0])])
    run(g)
    assert len(ops[0].lands()) == 3 and len(me.lands()) == 2


def test_teferis_protection():
    g, me, ops = new_game()
    c = put(g, creature("C", "2", 2, 2), me)
    real("Teferi's Protection").on_cast_resolve(g, me, [])
    me.life -= 5
    assert me.life == 40 and c not in me.battlefield
    g.begin_turn(me)
    assert c in me.battlefield


def test_tegan_historic_boost():
    g, me, ops = new_game()
    put(g, real("Tegan Jovanka"), me)
    a = put(g, build("Golem", "{3}", "Artifact Creature — Golem", "", 3, 3), me)
    a.summoning_sick = False
    g._declare_attackers(me, [(a, ops[0])])
    run(g)
    assert a.power == 4 and a.has("indestructible")


def test_tegwylls_scouring_flash_by_tapping():
    g, me, ops = new_game()
    ts = real("Tegwyll's Scouring")
    me.hand.append(ts)
    assert not g.flash_granted(ts)
    for i in range(3):
        put(g, creature(f"F{i}", "1", 1, 1, kw=("flying",)), me)
    assert g.flash_granted(ts)


def test_tempest_technique_storm_copies():
    g, me, ops = new_game()
    tt = real("Tempest Technique")
    assert "storm" in tt.tags and tt.cast_trigger is not None
    put(g, creature("C", "2", 2, 2), me)
    g.spells_this_turn = 3
    tt.cast_trigger(g, me)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Tempest Technique") == 2


def test_temur_war_shaman_fights():
    g, me, ops = new_game()
    put(g, real("Temur War Shaman"), me)
    big = put(g, creature("Big", "5", 5, 5), me)
    o = put(g, creature("O", "2", 2, 2), ops[0])
    g.emit("turned_face_up", player=me, perm=big)
    run(g)
    assert o not in ops[0].battlefield


def test_tenuous_truce_sacrificed_on_attack():
    g, me, ops = new_game()
    tt = put(g, real("Tenuous Truce"), me)
    assert tt.enchanting_player is ops[0]
    a = put(g, creature("A", "2", 2, 2), me)
    a.summoning_sick = False
    g._declare_attackers(me, [(a, ops[0])])
    run(g)
    assert tt not in me.battlefield


def test_territorial_aetherkite_energy_damage():
    g, me, ops = new_game()
    o = put(g, creature("O", "2", 2, 2), ops[0])
    put(g, real("Territorial Aetherkite"), me)
    assert o not in ops[0].battlefield and me.energy == 0


def test_territorial_hellkite_alternates():
    g, me, ops = new_game(2)
    th = put(g, real("Territorial Hellkite"), me)
    g.emit("begin_combat", player=me)
    run(g)
    first = th._must_attack_target[1]
    th.summoning_sick = False
    g._declare_attackers(me, [(th, first)])
    run(g)
    g.turn += 1
    g.emit("begin_combat", player=me)
    run(g)
    assert th._must_attack_target[1] is not first


def test_thancred_grants_indestructible():
    g, me, ops = new_game()
    lg = put(g, creature("Leg", "2", 2, 2, legendary=True), me)
    th = put(g, real("Thancred Waters"), me)
    assert lg.has("indestructible")
    me.battlefield.remove(th)
    assert not lg.has("indestructible")


def test_chain_veil_life_loss():
    g, me, ops = new_game()
    put(g, real("The Chain Veil"), me)
    g.emit("end_step", player=me)
    run(g)
    assert me.life == 38


def test_cyber_controller_steals_milled_creatures():
    g, me, ops = new_game()
    ops[0].library.append(creature("Milled", "3", 3, 3))
    cc = real("The Cyber-Controller")
    cc._cast_x = 2
    put(g, cc, me)
    cy = [pm for pm in me.battlefield if pm.has_subtype("cyberman") and pm is not None and pm.name != cc.name]
    assert cy and (cy[0].power, cy[0].toughness) == (3, 3)   # 2/2 +1/+1 del propio Cyber-Controller


def test_eternal_wanderer_one_attacker():
    g, me, ops = new_game()
    ew = put(g, real("The Eternal Wanderer"), ops[0])
    a = put(g, creature("A", "2", 2, 2), me)
    b = put(g, creature("B", "2", 2, 2), me)
    for x in (a, b):
        x.summoning_sick = False
    g._declare_attackers(me, [(a, ew), (b, ew)])
    assert a.attacking is ew and b.attacking is ops[0]


def test_fantasticar_animates():
    g, me, ops = new_game()
    f = put(g, real("The Fantasticar"), me)
    g.emit("cast", player=me, card=build("Opt", "{U}", "Instant", "Draw a card."))
    run(g)
    assert f.is_creature()


def test_lord_of_pain_first_spell():
    g, me, ops = new_game(2)
    put(g, real("The Lord of Pain"), me)
    ops[0].spells_cast_turn = 1
    g.emit("any_cast", caster=ops[0], card=creature("X", "4", 4, 4))
    run(g)
    assert ops[1].life == 36


def test_motherlode_energy():
    g, me, ops = new_game()
    put(g, build("Dual", "", "Land", "{T}: Add {W} or {U}.", produced_mana=["W", "U"]), ops[0])
    put(g, real("The Motherlode, Excavator"), me)
    assert me.energy == 1


def test_ninth_doctor_extra_upkeep():
    g, me, ops = new_game()
    nd = put(g, real("The Ninth Doctor"), me)
    nd.tapped = True
    put(g, real("Mogis, God of Slaughter"), ops[0])   # disparo por mantenimiento rival
    g.turn = 3
    g.begin_turn(me)
    assert me.life == 36


def test_ur_dragon_draws_and_puts():
    g, me, ops = new_game()
    ud = put(g, real("The Ur-Dragon"), me)
    ud.summoning_sick = False
    me.library.append(creature("Drop", "5", 5, 5))
    g._declare_attackers(me, [(ud, ops[0])])
    run(g)
    assert any(pm.name == "Drop" for pm in me.battlefield)


def test_thieving_amalgam():
    g, me, ops = new_game()
    put(g, real("Thieving Amalgam"), me)
    ops[0].library.append(creature("Theirs", "2", 2, 2))
    g.emit("each_upkeep", active=ops[0])
    run(g)
    fd = [pm for pm in me.battlefield if getattr(pm.card, "_real", None) is not None]
    assert fd
    g.destroy(fd[0])
    run(g)
    assert ops[0].life == 38 and me.life == 42


def test_this_is_how_it_ends():
    g, me, ops = new_game()
    o = put(g, creature("O", "5", 5, 5), ops[0])
    real("This Is How It Ends").on_cast_resolve(g, me, [o])
    assert o not in ops[0].battlefield and (ops[0].life == 35 or not ops[0].creatures())


def test_thousand_winds_face_up():
    g, me, ops = new_game()
    o = put(g, creature("O", "2", 2, 2), ops[0])
    o.tapped = True
    tw = real("Thousand Winds")
    pm = put(g, g._face_down_proxy(tw, me, "morph"), me)
    from test_fx_f import real as _r  # noqa
    import fx_f
    fx_f._turn_up_free(g, me, pm)
    assert o not in ops[0].battlefield


def test_thraximundar_edict():
    g, me, ops = new_game()
    t = put(g, real("Thraximundar"), me)
    o = put(g, creature("O", "2", 2, 2), ops[0])
    g._declare_attackers(me, [(t, ops[0])])
    run(g)
    assert o not in ops[0].battlefield


def test_thundermane_cast_from_top():
    g, me, ops = new_game()
    put(g, real("Thundermane Dragon"), me)
    me.library.append(creature("Big", "4", 4, 4))
    give_lands(g, me, 4)
    assert g.cast_from_top(me)
    run(g)
    big = next(pm for pm in me.battlefield if pm.name == "Big")
    assert big.has("haste")


def test_tidal_barracuda_global_flash():
    g, me, ops = new_game()
    put(g, real("Tidal Barracuda"), me)
    c = creature("C", "2", 2, 2)
    ops[0].hand.append(c)
    assert g.flash_granted(c)


def test_tifa_untaps_and_extra_combat():
    g, me, ops = new_game()
    put(g, real("Tifa, Martial Artist"), me)
    big = put(g, creature("Big", "7", 7, 7), me)
    big.summoning_sick = False
    g.active_index = 0
    g._declare_attackers(me, [(big, ops[0])])
    g.deal_damage(big, ops[0], 7, combat=True)
    run(g)
    assert not big.tapped and g.extra_combats == 1


def test_timber_paladin_auras():
    g, me, ops = new_game()
    tp = put(g, real("Timber Paladin"), me)
    for i in range(2):
        a = put(g, build(f"Aura{i}", "{1}", "Enchantment — Aura", "Enchant creature"), me)
        a.enchanting = tp
    assert (tp.power, tp.toughness) == (5, 5) and tp.has("vigilance")


def test_timely_ward_flash_with_commander():
    g, me, ops = new_game()
    tw = real("Timely Ward")
    me.hand.append(tw)
    assert not g.flash_granted(tw)
    cmd = me.commanders[0]
    me.command.remove(cmd) if cmd in me.command else None
    put(g, cmd, me)
    assert g.flash_granted(tw)


def test_timestream_navigator_extra_turn():
    g, me, ops = new_game()
    tn = put(g, real("Timestream Navigator"), me)
    tn.summoning_sick = False
    give_lands(g, me, 4, colors=(U,))
    idx = len(tn.card.activated_abilities) - 1
    assert not g.activate_ability(tn, idx)
    me.citys_blessing = True
    assert g.activate_ability(tn, idx)
    run(g)
    assert me in g.extra_turns and tn.card in me.library


def test_tip_the_scales():
    g, me, ops = new_game()
    put(g, creature("Mine", "3", 3, 3), me)
    o = put(g, creature("O", "3", 3, 3), ops[0])
    real("Tip the Scales").on_cast_resolve(g, me, [])
    run(g)
    assert o not in ops[0].battlefield


def test_titan_of_eternal_fire_grants_ping():
    g, me, ops = new_game()
    h = creature("Hum", "1", 1, 1)
    h.subtypes = {"Human"}
    h = put(g, h, me)
    h.summoning_sick = False
    put(g, real("Titan of Eternal Fire"), me)
    give_lands(g, me, 1, colors=(R,))
    idx = next(i for i, ab in enumerate(h.card.activated_abilities) if ab.get("_titan"))
    assert g.activate_ability(h, idx)
    run(g)
    assert ops[0].life == 39


def test_topography_tracker_explores_twice():
    g, me, ops = new_game()
    put(g, real("Topography Tracker"), me)
    c = put(g, creature("Ex", "2", 2, 2), me)
    me.library = [creature("N1", "1", 1, 1), creature("N2", "1", 1, 1)]
    cardsdb._explore_effect()(g, me, c)
    assert c.counters.get("+1/+1") == 2


def test_towering_titan_sac_defender():
    g, me, ops = new_game()
    tt = put(g, real("Towering Titan"), me)
    w = put(g, creature("Wall", "1", 0, 4, kw=("defender",)), me)
    a = put(g, creature("A", "2", 2, 2), ops[0])
    idx = len(tt.card.activated_abilities) - 1
    assert g.activate_ability(tt, idx)
    run(g)
    assert w not in me.battlefield and a.has("trample")


def test_trace_of_abundance_shroud():
    g, me, ops = new_game()
    give_lands(g, me, 1)
    ln = me.lands()[0]
    ta = put(g, real("Trace of Abundance"), me)
    ta.enchanting = ln
    assert ln.has("shroud")


def test_trade_secrets():
    g, me, ops = new_game()
    real("Trade Secrets").on_cast_resolve(g, me, [ops[0]])
    assert len(ops[0].hand) == 2 and len(me.hand) == 4


def test_tragic_slip_morbid():
    g, me, ops = new_game()
    o = put(g, creature("O", "5", 5, 5), ops[0])
    ts = real("Tragic Slip")
    ts.on_cast_resolve(g, me, [o])
    assert o in ops[0].battlefield
    x = put(g, creature("X", "1", 1, 1), me)
    g.destroy(x)
    ts.on_cast_resolve(g, me, [o])
    assert o not in ops[0].battlefield


def test_transguild_courier_colors():
    from engine import _obj_colors
    assert _obj_colors(real("Transguild Courier")) == set("WUBRG")


def test_traverse_eternity():
    g, me, ops = new_game()
    put(g, build("Relic", "{5}", "Artifact", ""), me)
    real("Traverse Eternity").on_cast_resolve(g, me, [])
    assert len(me.hand) == 5


def test_trench_behemoth_forces_attack():
    g, me, ops = new_game()
    put(g, real("Trench Behemoth"), me)
    o = put(g, creature("O", "2", 2, 2), ops[0])
    give_lands(g, me, 1)
    assert o.must_attack


def test_trevas_ruins_bounces_land():
    g, me, ops = new_game()
    give_lands(g, me, 1)
    tr = put(g, real("Treva's Ruins"), me)
    assert tr in me.battlefield and len(me.lands()) == 1


def test_trial_bounces_blockers():
    g, me, ops = new_game()
    a = put(g, creature("A", "2", 2, 2), me)
    a.summoning_sick = False
    b = put(g, creature("B", "2", 2, 2), ops[0])
    decl = g._declare_attackers(me, [(a, ops[0])])
    g._apply_block_pairs(decl, [(a, b)])
    real("Trial").on_cast_resolve(g, me, [a])
    assert b not in ops[0].battlefield


def test_triarch_stalker_menace():
    g, me, ops = new_game()
    ts = put(g, real("Triarch Stalker"), me)
    g.emit("begin_combat", player=me)
    run(g)
    a = put(g, creature("A", "2", 2, 2), me)
    a.attacking = ops[0]
    assert a.has("menace")


def test_tromokratis():
    g, me, ops = new_game()
    t = put(g, real("Tromokratis"), me)
    assert t.has("hexproof")
    t.summoning_sick = False
    b1 = put(g, creature("B1", "2", 2, 2), ops[0])
    put(g, creature("B2", "2", 2, 2), ops[0])
    decl = g._declare_attackers(me, [(t, ops[0])])
    assert not t.has("hexproof")
    g._apply_block_pairs(decl, [(t, b1)])
    g._finish_combat(decl)
    assert ops[0].life == 32


def test_true_name_nemesis():
    g, me, ops = new_game()
    tn = put(g, real("True-Name Nemesis"), me)
    assert not g.can_target(ops[0], tn)
    o = put(g, creature("O", "5", 5, 5), ops[0])
    g.deal_damage(o, tn, 5)
    assert tn in me.battlefield


def test_tyranid_prime_evolve():
    g, me, ops = new_game()
    tp = put(g, real("Tyranid Prime"), me)
    small = put(g, creature("S", "1", 1, 1), me)
    put(g, creature("Big", "3", 3, 3), me)
    assert small.counters.get("+1/+1") == 1 and tp.counters.get("+1/+1") == 2


def test_tyvars_stand():
    g, me, ops = new_game()
    c = put(g, creature("C", "2", 2, 2), me)
    g.spell_x = 3
    real("Tyvar's Stand").on_cast_resolve(g, me, [c])
    assert c.power == 5 and c.has("indestructible")


def test_uchuulon_power():
    g, me, ops = new_game()
    u = put(g, real("Uchuulon"), me)
    h = creature("Hor", "1", 1, 1)
    h.subtypes = {"Horror"}
    put(g, h, me)
    assert u.power == 2


def test_ugins_mastery_turns_up():
    g, me, ops = new_game()
    put(g, real("Ugin's Mastery"), me)
    fd = put(g, g._face_down_proxy(creature("Hidden", "5", 5, 5), me, "manifest"), me)
    big = put(g, creature("Big", "6", 6, 6), me)
    big.summoning_sick = False
    g._declare_attackers(me, [(big, ops[0])])
    run(g)
    assert fd.name == "Hidden"


def test_unleash_fury():
    g, me, ops = new_game()
    c = put(g, creature("C", "3", 3, 3), me)
    real("Unleash Fury").on_cast_resolve(g, me, [c])
    assert c.power == 6


def test_unquestioned_authority():
    g, me, ops = new_game()
    c = put(g, creature("C", "2", 2, 2), me)
    ua = put(g, real("Unquestioned Authority"), me)
    ua.enchanting = c
    o = put(g, creature("O", "4", 4, 4), ops[0])
    g.deal_damage(o, c, 4)
    assert c in me.battlefield and c.damage == 0


def test_unwinding_clock():
    g, me, ops = new_game()
    put(g, real("Unwinding Clock"), me)
    a = put(g, artifact("Rock"), me)
    a.tapped = True
    g.begin_turn(ops[0])
    assert not a.tapped


def test_vats_destroys_equal_toughness():
    g, me, ops = new_game()
    o1 = put(g, creature("O1", "2", 2, 2), ops[0])
    o2 = put(g, creature("O2", "2", 3, 2), ops[0])
    o3 = put(g, creature("O3", "2", 3, 4), ops[0])
    real("V.A.T.S.").on_cast_resolve(g, me, [])
    assert o1 not in ops[0].battlefield and o2 not in ops[0].battlefield and o3 in ops[0].battlefield


def test_valakut_awakening():
    g, me, ops = new_game()
    me.hand = [creature("Huge", "9", 9, 9)]
    real("Valakut Awakening").on_cast_resolve(g, me, [])
    assert len(me.hand) == 2


def test_varina_loots():
    g, me, ops = new_game()
    put(g, real("Varina, Lich Queen"), me)
    z = creature("Z", "1", 1, 1)
    z.subtypes = {"Zombie"}
    z = put(g, z, me)
    z.summoning_sick = False
    g._declare_attackers(me, [(z, ops[0])])
    run(g)
    assert me.life == 41 and len(me.graveyard) == 1


def test_vedalken_plotter_swaps_lands():
    g, me, ops = new_game()
    give_lands(g, me, 1)
    give_lands(g, ops[0], 1, name="TheirLand")
    put(g, real("Vedalken Plotter"), me)
    assert any(pm.name == "TheirLand" for pm in me.battlefield)


def test_vexilus_praetor_commander_protection():
    g, me, ops = new_game()
    cmd = me.commanders[0]
    me.command.remove(cmd) if cmd in me.command else None
    c = put(g, cmd, me)
    put(g, real("Vexilus Praetor"), me)
    assert "everything" in c.protections()


def test_vial_smasher():
    g, me, ops = new_game()
    put(g, real("Vial Smasher the Fierce"), me)
    me.spells_cast_turn = 1
    g.emit("cast", player=me, card=creature("X", "4", 4, 4))
    run(g)
    assert ops[0].life == 36


def test_vihaan_treasures():
    g, me, ops = new_game()
    import cards as _c
    put(g, real("Vihaan, Goldwaker"), me)
    t = _c.make_resource_token(g, me, "Treasure")
    g.emit("begin_combat", player=me)
    run(g)
    assert t.is_creature() and t.power == 3


def test_viseling():
    g, me, ops = new_game()
    put(g, real("Viseling"), me)
    ops[0].hand = [land("Forest", [G], basic=True) for _ in range(7)]
    g.emit("each_upkeep", active=ops[0])
    run(g)
    assert ops[0].life == 37


def test_viviens_stampede_melee():
    g, me, ops = new_game(2)
    c = put(g, creature("C", "2", 2, 2), me)
    d = put(g, creature("D", "2", 2, 2), me)
    real("Vivien's Stampede").on_cast_resolve(g, me, [])
    for x in (c, d):
        x.summoning_sick = False
    g._declare_attackers(me, [(c, ops[0]), (d, ops[1])])
    assert c.power == 4 and c.has("trample")


def test_volcanic_salvo():
    g, me, ops = new_game()
    o = put(g, creature("O", "6", 6, 6), ops[0])
    real("Volcanic Salvo").on_cast_resolve(g, me, [])
    assert o not in ops[0].battlefield


def test_voracious_bibliophile():
    g, me, ops = new_game()
    put(g, real("Voracious Bibliophile"), me)
    o = put(g, creature("O", "2", 2, 2), ops[0])
    bolt = build("Shock", "{R}", "Instant", "Shock deals 2 damage to any target.")
    me.hand.append(bolt)
    give_lands(g, me, 1, colors=(R,))
    g.cast(me, bolt, targets=[o])
    run(g)
    assert len(me.hand) == 1


def test_vorinclex_freezes_opponent_lands():
    g, me, ops = new_game()
    put(g, real("Vorinclex, Voice of Hunger"), me)
    give_lands(g, ops[0], 1)
    ln = ops[0].lands()[0]
    assert ops[0].pay(parse("1"))
    assert ln.frozen


def test_vraska_compleated():
    g, me, ops = new_game()
    v = real("Vraska, Betrayal's Sting")
    v._phy_life = 2
    pm = put(g, v, me)
    assert pm.counters["loyalty"] == v.loyalty - 2


def test_vrondiss_die_roll():
    g, me, ops = new_game()
    vr = put(g, real("Vrondiss, Rage of Ancients"), me)
    g.emit("die_roll", player=me, value=3)
    run(g)
    assert vr.damage == 1


def test_warkite_marauder():
    g, me, ops = new_game()
    wm = put(g, real("Warkite Marauder"), me)
    wm.summoning_sick = False
    o = put(g, creature("O", "5", 5, 5, kw=("flying",)), ops[0])
    g._declare_attackers(me, [(wm, ops[0])])
    run(g)
    assert (o.power, o.toughness) == (0, 1) and not o.has("flying")


def test_warp_world():
    g, me, ops = new_game()
    put(g, creature("C", "2", 2, 2), me)
    give_lands(g, me, 2)
    real("Warp World").on_cast_resolve(g, me, [])
    assert len(me.battlefield) == 3


def test_wave_of_rats_returns():
    g, me, ops = new_game()
    w = put(g, real("Wave of Rats"), me)
    g.deal_damage(w, ops[0], 4, combat=True)
    run(g)
    g.destroy(w)
    run(g)
    assert any(pm.name == "Wave of Rats" for pm in me.battlefield)


def test_wayta_doubles_enrage():
    g, me, ops = new_game()
    put(g, real("Wayta, Trainer Prodigy"), me)
    sd = put(g, real("Stuffy Doll"), me)
    sd.chosen_opp = ops[0]
    g.deal_damage(None, sd, 2)
    run(g)
    assert ops[0].life == 36


def test_westvale_abbey_mana():
    c = real("Westvale Abbey")
    assert c.produces(None, None) == {"C": 1}


def test_whims_of_the_fates():
    g, me, ops = new_game()
    for i in range(3):
        put(g, creature(f"C{i}", "2", 2, 2), me)
    real("Whims of the Fates").on_cast_resolve(g, me, [])
    assert len(me.battlefield) == 2


def test_whispering_snitch():
    g, me, ops = new_game()
    put(g, real("Whispering Snitch"), me)
    g.emit("surveil", player=me)
    g.emit("surveil", player=me)
    run(g)
    assert ops[0].life == 39 and me.life == 41


def test_widespread_panic_puts_card_on_top():
    g, me, ops = new_game()
    put(g, real("Widespread Panic"), me)
    c = creature("Huge", "9", 9, 9)
    me.hand = [c]
    g._fx_controller = me
    g.rng.shuffle(me.library)
    assert me.library[-1] is c


def test_wildsear_cascade():
    g, me, ops = new_game()
    put(g, real("Wildsear, Scouring Maw"), me)
    me.library.append(creature("Hit", "1", 1, 1))
    e = build("Ench", "{3}", "Enchantment", "")
    e._cast_from_hand = True
    g.emit("cast", player=me, card=e)
    run(g)
    assert any(pm.name == "Hit" for pm in me.battlefield)


def test_willbender_redirects():
    g, me, ops = new_game()
    from engine import StackObject
    mine = put(g, creature("Mine", "2", 2, 2), me)
    theirs = put(g, creature("Theirs", "2", 2, 2), ops[0])
    obj = StackObject(ops[0], lambda g: None, source=creature("S", "1", 1, 1), targets=[mine], label="spell:S")
    g.stack.append(obj)
    wb = real("Willbender")
    wb.on_turn_face_up(g, me, None)
    assert obj.targets == [theirs]


def test_wintermoor_commander():
    g, me, ops = new_game()
    wc = put(g, real("Wintermoor Commander"), me)
    wc.summoning_sick = False
    k = creature("K", "2", 2, 2)
    k.subtypes = {"Knight"}
    k = put(g, k, me)
    g._declare_attackers(me, [(wc, ops[0])])
    run(g)
    assert k.has("indestructible")


def test_witch_hunt_changes_control():
    g, me, ops = new_game()
    wh = put(g, real("Witch Hunt"), me)
    g.emit("end_step", player=me)
    run(g)
    assert wh in ops[0].battlefield


def test_within_range():
    g, me, ops = new_game()
    put(g, real("Within Range"), me)
    a = put(g, creature("A", "2", 2, 2), me)
    a.summoning_sick = False
    g._declare_attackers(me, [(a, ops[0])])
    run(g)
    assert ops[0].life == 39


def test_wort_grants_conspire():
    c = real("Wort, the Raidmother")
    assert c.grant_conspire(None, None, build("Bolt", "{R}", "Instant", "Lightning Bolt deals 3 damage to any target."))


def test_wound_reflection():
    g, me, ops = new_game()
    put(g, real("Wound Reflection"), me)
    ops[0].life -= 3
    g.emit("each_end_step", active=me)
    run(g)
    assert ops[0].life == 34


def test_wrathful_raptors():
    g, me, ops = new_game()
    put(g, real("Wrathful Raptors"), me)
    d = creature("Dino", "2", 2, 5)
    d.subtypes = {"Dinosaur"}
    d = put(g, d, me)
    g.deal_damage(None, d, 3)
    run(g)
    assert ops[0].life == 37


def test_wulfgar_extra_attack_triggers():
    assert real("Wulfgar of Icewind Dale").attack_trig_extra == 1


def test_xenagos_doubles():
    g, me, ops = new_game()
    put(g, real("Xenagos, God of Revels"), me)
    c = put(g, creature("C", "3", 3, 3), me)
    g.emit("begin_combat", player=me)
    run(g)
    assert c.power == 6 and c.has("haste")


def test_yidris_cascade():
    g, me, ops = new_game()
    y = put(g, real("Yidris, Maelstrom Wielder"), me)
    g.deal_damage(y, ops[0], 5, combat=True)
    run(g)
    me.library.append(creature("Hit", "1", 1, 1))
    assert cast(g, me, creature("Big", "4", 4, 4))
    assert any(pm.name == "Hit" for pm in me.battlefield)


def test_zara_steals_attacker():
    g, me, ops = new_game()
    z = put(g, real("Zara, Renegade Recruiter"), me)
    z.summoning_sick = False
    ops[0].hand = [creature("Theirs", "3", 3, 3)]
    g._declare_attackers(me, [(z, ops[0])])
    run(g)
    th = next(pm for pm in me.battlefield if pm.name == "Theirs")
    assert th.attacking is ops[0]
    g.end_turn(me)
    assert any(c.name == "Theirs" for c in ops[0].hand)


def test_zhulodok_double_cascade():
    g, me, ops = new_game()
    put(g, real("Zhulodok, Void Gorger"), me)
    me.library += [creature("H1", "1", 1, 1), land("F", [G], basic=True), creature("H2", "1", 1, 1)]
    e = build("Titan", "{7}", "Artifact Creature — Golem", "", 7, 7)
    e._cast_from_hand = True
    g.emit("cast", player=me, card=e)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name in ("H1", "H2")) == 2


def test_zhur_taa_druid_pings():
    g, me, ops = new_game()
    d = put(g, real("Zhur-Taa Druid"), me)
    d.summoning_sick = False
    assert me.pay(parse("G"))
    run(g)
    assert ops[0].life == 39


def test_zimone_manifest_dread():
    g, me, ops = new_game()
    put(g, real("Zimone, Mystery Unraveler"), me)
    give_lands(g, me, 1)
    assert any(getattr(pm.card, "_real", None) is not None for pm in me.battlefield)


def test_zoetic_cavern_morph():
    c = real("Zoetic Cavern")
    assert c.morph_cost is not None and c.morph_cost.cmc == 2
