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


def test_eye_of_doom_each_player_marks():
    g, me, ops = new_game()
    o = put(g, creature("O", "B", 3, 3), ops[0])
    m = put(g, creature("M", "G", 2, 2), me)
    eye = put(g, real("Eye of Doom"), me)
    assert o.counters.get("doom") == 1 and (m.counters.get("doom") or eye.counters.get("doom")) == 1


def test_faerie_bladecrafter_once_per_damage_step():
    g, me, ops = new_game()
    fb = put(g, real("Faerie Bladecrafter"), me)
    f2 = put(g, build("Pixie", "{U}", "Creature — Faerie", "Flying", 1, 1), me)
    attack(g, me, [fb, f2], ops[0])
    g._combat_damage([fb, f2], first_strike=False)
    run(g)
    assert fb.counters.get("+1/+1") == 1


def test_fear_of_sleep_paralysis_stun_lock():
    g, me, ops = new_game()
    o = put(g, creature("O", "B", 3, 3), ops[0])
    put(g, real("Fear of Sleep Paralysis"), me)
    assert o.tapped and o.counters.get("stun") == 1
    g.active_index = 1
    g.begin_turn(ops[0])
    assert o.tapped and o.counters.get("stun") == 1


def test_feral_ghoul_rad_on_death():
    g, me, ops = new_game()
    fg = put(g, real("Feral Ghoul"), me)
    g.to_graveyard(fg, "destruida")
    run(g)
    assert ops[0].rad == 2


def test_flourishing_defenses_per_counter():
    g, me, ops = new_game()
    put(g, real("Flourishing Defenses"), me)
    o = put(g, creature("O", "B", 5, 5), ops[0])
    g.add_counters(o, "-1/-1", 2)
    run(g)
    assert len(tokens(me, "Elf Warrior")) == 2


def test_foe_razer_fight_counters_at_end_step():
    g, me, ops = new_game()
    fr = real("Foe-Razer Regent")
    o = put(g, creature("O", "B", 1, 1), ops[0])
    pm = put(g, fr, me)
    assert o not in ops[0].battlefield
    for f in list(g.delayed_end):
        f(g)
    assert pm.counters.get("+1/+1") == 2


def test_garruk_relentless_transforms_at_two_loyalty():
    g, me, ops = new_game()
    gr = put(g, real("Garruk Relentless // Garruk, the Veil-Cursed"), me)
    gr.counters["loyalty"] = 2
    g.sba()
    run(g)
    assert "Veil-Cursed" in gr.name


def test_gatewatch_beacon_moves_loyalty():
    g, me, ops = new_game()
    gb = put(g, real("Gatewatch Beacon"), me)
    assert gb.counters.get("loyalty") == 3
    pw = put(g, build("Walker", "{3}", "Legendary Planeswalker — Test", "+1: You gain 1 life.", loyalty="3"), me)
    assert gb.counters.get("loyalty") == 2 and pw.counters.get("loyalty") == 4


def test_glowing_one_rad_and_mill_life():
    g, me, ops = new_game()
    go = put(g, real("Glowing One"), me)
    attack(g, me, [go], ops[0])
    g._combat_damage([go], first_strike=False)
    run(g)
    assert ops[0].rad == 4
    import cards as C
    ops[0].library.append(build("Spell", "{1}", "Sorcery", ""))
    l0 = me.life
    C.mill(g, ops[0], 1)
    run(g)
    assert me.life == l0 + 1


def test_gorma_counts_deaths_this_turn():
    g, me, ops = new_game()
    put(g, real("Gorma, the Gullet"), me)
    a = put(g, creature("A", "G", 1, 1), me)
    g.to_graveyard(a, "destruida")
    run(g)
    b = put(g, creature("B", "G", 2, 2), me)
    assert b.counters.get("+1/+1") == 1


def test_greater_gargadon_bot_sacrifices_tokens():
    g, me, ops = new_game()
    gg = real("Greater Gargadon")
    e = g.suspend_exile(me, gg, 10)
    import cards as C
    for _ in range(3):
        C.make_token(g, me, "Spirit", 1, 1)
    me.policy._use_extra_abilities(g, me, True)
    assert e["n"] == 7


def test_hapatra_snake_on_minus_counters():
    g, me, ops = new_game()
    put(g, real("Hapatra, Vizier of Poisons"), me)
    o = put(g, creature("O", "B", 3, 3), ops[0])
    g._fx_controller = me
    g.add_counters(o, "-1/-1", 1)
    g._fx_controller = None
    run(g)
    assert len(tokens(me, "Snake")) == 1


def test_haruspex_mana_from_counters():
    g, me, ops = new_game()
    h = put(g, real("Haruspex"), me)
    h.summoning_sick = False
    h.counters["+1/+1"] = 3
    assert me.pay(Cost(0, ("R", "R", "R")))
    assert h.counters.get("+1/+1", 0) == 0


def test_herald_and_high_sentinels():
    g, me, ops = new_game()
    put(g, real("Herald of Secret Streams"), me)
    hs = put(g, real("High Sentinels of Arashin"), me)
    c = put(g, creature("C", "G", 2, 2), me)
    p0 = hs.power
    g.add_counters(c, "+1/+1", 1)
    assert c.has("unblockable") and hs.power == p0 + 1


def test_hungry_lynx_protection_and_rat_death():
    g, me, ops = new_game()
    hl = put(g, real("Hungry Lynx"), me)
    g.emit("end_step", player=me)
    run(g)
    rats = tokens(ops[0], "Rat")
    assert rats and "sub:rat" in hl.protections()
    g.to_graveyard(rats[0], "destruida")
    run(g)
    assert hl.counters.get("+1/+1") == 1


def test_incremental_blight_spreads():
    g, me, ops = new_game()
    a = put(g, creature("A", "B", 4, 4), ops[0])
    b = put(g, creature("B", "B", 4, 4), ops[0])
    c = put(g, creature("C", "B", 4, 5), ops[0])
    ib = real("Incremental Blight")
    ib.on_cast_resolve(g, me, [a, b, c])
    run(g)
    assert sorted(x.counters.get("-1/-1", 0) for x in (a, b, c)) == [1, 2, 3] and c.counters["-1/-1"] == 3


def test_kalitas_exiles_and_makes_zombie():
    g, me, ops = new_game()
    put(g, real("Kalitas, Traitor of Ghet"), me)
    o = put(g, creature("O", "B", 2, 2), ops[0])
    g.destroy(o, "destruida")
    run(g)
    assert any(c.name == "O" for c in ops[0].exile) and len(tokens(me, "Zombie")) == 1


def test_kang_prime_suspends_top_nonland():
    g, me, ops = new_game()
    me.library.append(build("Bolt", "{R}", "Instant", "Bolt deals 3 damage to any target."))
    put(g, real("Kang Prime"), me)
    assert any(e["card"].name == "Bolt" and e["n"] == 2 for e in g.suspended)


def test_krang_second_draw_and_leela():
    g, me, ops = new_game()
    kr = put(g, real("Krang, the All-Powerful"), me)
    le = put(g, real("Leela, Sevateem Warrior"), me)
    ops[0].draw(2, g)
    run(g)
    assert kr.counters.get("+1/+1") == 2       # dispara dos veces (robar con Krang)
    assert le.counters.get("+1/+1") == 4       # también duplicado por Krang


def test_lathiel_distributes_gained_life():
    g, me, ops = new_game()
    put(g, real("Lathiel, the Bounteous Dawn"), me)
    c = put(g, creature("C", "G", 2, 2), me)
    g.gain_life(me, 3)
    g.emit("each_end_step", active=me)
    run(g)
    assert c.counters.get("+1/+1") == 3


def test_legolas_evasion_flag():
    lg = real("Legolas Greenleaf")
    assert lg.unblock_power_le == 2


def test_mairsil_cages_and_grants_ability():
    g, me, ops = new_game()
    caged = build("Pinger", "{1}{R}", "Creature — Goblin", "{T}: Pinger deals 1 damage to any target.", 1, 1)
    me.graveyard.append(caged)
    mai = put(g, real("Mairsil, the Pretender"), me)
    assert caged in me.exile
    assert any(ab.get("_granted_from") is caged for ab in mai.card.activated_abilities)


def test_marath_x_ability_removes_counters():
    g, me, ops = new_game()
    mr = put(g, real("Marath, Will of the Wild"), me)
    mr.counters["+1/+1"] = 3
    give_lands(g, me, 2)
    idx = next(i for i, ab in enumerate(mr.card.activated_abilities) if ab.get("x_rm_self"))
    assert g.activate_ability(mr, idx, x=2)
    run(g)
    assert mr.counters["+1/+1"] == 1 and tokens(me, "Elemental")


def test_marchesa_returns_at_end_step():
    g, me, ops = new_game()
    put(g, real("Marchesa, the Black Rose"), me)
    c = put(g, creature("C", "B", 2, 2), me)
    g.add_counters(c, "+1/+1", 1)
    g.destroy(c, "destruida")
    run(g)
    for f in list(g.delayed_end):
        f(g)
    run(g)
    assert any(p.name == "C" for p in me.battlefield)


def test_mari_exiles_with_hit_counter():
    g, me, ops = new_game()
    put(g, real("Mari, the Killing Quill"), me)
    o = put(g, creature("O", "B", 2, 2), ops[0])
    g.destroy(o, "destruida")
    run(g)
    ex = [c for c in ops[0].exile if c.name == "O"]
    assert ex and ex[0].exile_counters.get("hit") == 1


def test_me_the_immortal_keeps_counters_and_gy_cast():
    g, me, ops = new_game()
    mi = real("Me, the Immortal")
    assert mi.gy_play.get("discard_n") == 2
    pm = put(g, mi, me)
    g.add_counters(pm, "+1/+1", 2)
    g.destroy(pm, "destruida")
    run(g)
    assert mi in me.graveyard
    me.graveyard.remove(mi)
    pm2 = put(g, mi, me)
    assert pm2.counters.get("+1/+1") == 2


def test_mizzix_experience():
    g, me, ops = new_game()
    put(g, real("Mizzix of the Izmagnus"), me)
    g.emit("cast", player=me, card=build("Opt", "{U}", "Instant", "Scry 1."))
    run(g)
    assert me.experience == 1


def test_mystic_snake_counters_spell():
    g, me, ops = new_game()
    obj = StackObject(ops[0], lambda gg: None, source=build("Big", "{5}", "Sorcery", "Draw two cards."),
                      label="spell:Big")
    g.stack.append(obj)
    g.move_to_battlefield(real("Mystic Snake"), me)
    assert obj not in g.stack


def test_nightkin_unblockable_vs_rad_player():
    g, me, ops = new_game()
    nk = put(g, real("Nightkin Ambusher"), me)
    assert ops[0].rad == 4 or me.rad == 4
    ops[0].rad = 1
    nk.attacking = ops[0]
    assert nk.has("unblockable")


def test_norns_decree():
    g, me, ops = new_game()
    put(g, real("Norn's Decree"), me)
    a = put(g, creature("A", "R", 2, 2), ops[0])
    b = put(g, creature("B", "R", 2, 2), ops[0])
    attack(g, ops[0], [a, b], me)
    g._combat_damage([a, b], first_strike=False)
    run(g)
    assert ops[0].poison == 1
    me.poison = 1
    h0 = len(ops[0].hand)
    a.tapped = b.tapped = False
    a.attacking = b.attacking = None
    g.turn += 1
    attack(g, ops[0], [a], me)
    assert len(ops[0].hand) == h0 + 1


def test_nuka_nuke_launcher_rad_on_cast():
    g, me, ops = new_game()
    c = put(g, creature("C", "R", 2, 2), me)
    nk = put(g, real("Nuka-Nuke Launcher"), me)
    nk.enchanting = c
    attack(g, me, [c], ops[0])
    g.emit("any_cast", caster=ops[0], card=build("X", "{1}", "Sorcery", ""))
    run(g)
    assert ops[0].rad == 2


def test_oath_of_gideon_and_omo():
    g, me, ops = new_game()
    put(g, real("Oath of Gideon"), me)
    pw = put(g, build("Walker", "{3}", "Legendary Planeswalker — Test", "+1: You gain 1 life.", loyalty="3"), me)
    assert pw.counters.get("loyalty") == 4
    c = put(g, creature("C", "G", 2, 2), me)
    c.counters["everything"] = 1
    assert not c.has_subtype("elf")
    put(g, real("Omo, Queen of Vesuva"), me)
    assert c.has_subtype("elf")


def test_pako_and_haldan_fetch_play():
    g, me, ops = new_game()
    put(g, real("Haldan, Avid Arcanist"), me)
    pk = put(g, real("Pako, Arcane Retriever"), me)
    ops[0].library.append(build("Opt", "{U}", "Instant", "Scry 1. Draw a card."))
    attack(g, me, [pk], ops[0])
    opt = next(c for c in ops[0].exile if c.name == "Opt")
    assert opt in me.exile_play and pk.counters.get("+1/+1", 0) >= 1


def test_prize_pig_untaps():
    g, me, ops = new_game()
    pp = put(g, real("Prize Pig"), me)
    pp.tapped = True
    g.gain_life(me, 3)
    run(g)
    assert not pp.tapped and pp.counters.get("ribbon", 0) == 0


def test_prowling_geistcatcher_exile_and_return():
    g, me, ops = new_game()
    pg = put(g, real("Prowling Geistcatcher"), me)
    c = put(g, creature("C", "B", 2, 2), me)
    g.to_graveyard(c, "sacrificio")
    run(g)
    assert any(x.name == "C" for x in me.exile)
    g.to_graveyard(pg, "destruida")
    run(g)
    assert any(p.name == "C" for p in me.battlefield)


def test_raphael_doubles_damage_of_countered_creatures():
    g, me, ops = new_game()
    put(g, real("Raphael, the Muscle"), me)
    c = put(g, creature("C", "R", 2, 2), me)
    g.add_counters(c, "+1/+1", 1)
    l0 = ops[0].life
    g.deal_damage(c, ops[0], 3)
    assert ops[0].life == l0 - 6


def test_ravenous_slime_eats():
    g, me, ops = new_game()
    rs = put(g, real("Ravenous Slime"), me)
    o = put(g, creature("O", "B", 3, 3), ops[0])
    g.destroy(o, "destruida")
    run(g)
    assert rs.counters.get("+1/+1") == 3 and any(c.name == "O" for c in ops[0].exile)


def test_rayami_blood_counters_grant_keywords():
    g, me, ops = new_game()
    ry = put(g, real("Rayami, First of the Fallen"), me)
    o = put(g, build("Bird", "{1}{W}", "Creature — Bird", "Flying", 1, 1, keywords=("Flying",)), ops[0])
    g.destroy(o, "destruida")
    run(g)
    assert ry.has("flying")


def test_regenerations_restored_extra_turn():
    g, me, ops = new_game()
    rr = put(g, real("Regenerations Restored"), me)
    rr.counters["time"] = 1
    g._tick_upkeep_counters(me)
    run(g)
    assert rr not in me.battlefield and me in g.extra_turns


def test_rhoda_on_opponent_tap():
    g, me, ops = new_game()
    rh = put(g, real("Rhoda, Geist Avenger"), me)
    o = put(g, creature("O", "B", 2, 2), ops[0])
    o.tapped = True
    run(g)
    assert rh.counters.get("+1/+1") == 1


def test_river_song_bottom_draw():
    g, me, ops = new_game()
    put(g, real("River Song"), me)
    bottom = build("Bottom", "{1}", "Sorcery", "")
    me.library.insert(0, bottom)
    me.draw(1, g)
    assert bottom in me.hand


def test_rory_williams_suspends_itself():
    g, me, ops = new_game()
    give_lands(g, me, 2, colors=(W, U))
    rw = real("Rory Williams")
    me.hand.append(rw)
    g.cast(me, rw)
    run(g)
    assert any(e["card"] is rw and e["n"] == 3 for e in g.suspended) and tokens(me, "Clue")


def test_rosie_cotton_food_and_token_counters():
    g, me, ops = new_game()
    rc = put(g, real("Rosie Cotton of South Lane"), me)
    c = put(g, creature("C", "G", 2, 2), me)
    assert tokens(me, "Food")
    import cards as C
    C.make_token(g, me, "Spirit", 1, 1)
    run(g)
    assert c.counters.get("+1/+1", 0) + sum(t.counters.get("+1/+1", 0) for t in tokens(me, "Spirit")) >= 1
    assert rc.counters.get("+1/+1", 0) == 0


def test_shalai_and_hallar_damage():
    g, me, ops = new_game()
    put(g, real("Shalai and Hallar"), me)
    c = put(g, creature("C", "G", 2, 2), me)
    l0 = ops[0].life
    g.add_counters(c, "+1/+1", 2)
    run(g)
    assert ops[0].life == l0 - 2


def test_shelob_exiles_and_feeds():
    g, me, ops = new_game()
    sh = put(g, real("Shelob, Dread Weaver"), me)
    o = put(g, creature("O", "B", 2, 2), ops[0])
    g.destroy(o, "destruida")
    run(g)
    assert any(c.name == "O" for c in ops[0].exile)
    give_lands(g, me, 3, colors=(B,))
    idx = next(i for i, ab in enumerate(sh.card.activated_abilities) if "Draw" in ab.get("label", ""))
    h0 = len(me.hand)
    assert g.activate_ability(sh, idx)
    run(g)
    assert sh.counters.get("+1/+1") == 2 and len(me.hand) == h0 + 1 and any(c.name == "O" for c in ops[0].graveyard)


def test_sibylline_soothsayer_suspends():
    g, me, ops = new_game()
    me.library.append(build("Big", "{4}{R}", "Sorcery", "Draw two cards."))
    me.library.append(build("Small", "{R}", "Instant", "Draw a card."))
    put(g, real("Sibylline Soothsayer"), me)
    assert any(e["card"].name == "Big" and e["n"] == 3 for e in g.suspended)


def test_sludge_monster_locks():
    g, me, ops = new_game()
    o = put(g, build("Flier", "{3}", "Creature — Bird", "Flying", 4, 4, keywords=("Flying",)), ops[0])
    put(g, real("Sludge Monster"), me)
    assert o.counters.get("slime") == 1 and not o.has("flying") and o.power == 2


def test_spellbreaker_uncounterable():
    g, me, ops = new_game()
    put(g, real("Spellbreaker Behemoth"), me)
    big = creature("Big", "4G", 6, 6)
    obj = StackObject(me, lambda gg: None, source=big, label="spell:Big")
    g.stack.append(obj)
    assert not g.counter_spell(obj)


def test_strong_rad_gain_and_enrage():
    g, me, ops = new_game()
    st = put(g, real("Strong, the Brutish Thespian"), me)
    g.deal_damage(None, st, 1)
    run(g)
    assert me.rad == 3 and st.counters.get("+1/+1") == 3


def test_surly_badgersaur_discards():
    g, me, ops = new_game()
    sb = put(g, real("Surly Badgersaur"), me)
    g.emit("discarded", player=me, card=creature("X", "G", 1, 1))
    g.emit("discarded", player=me, card=land("Forest", [G], basic=True))
    run(g)
    assert sb.counters.get("+1/+1") == 1 and tokens(me, "Treasure")


def test_tayam_vigilance_and_wilfred():
    g, me, ops = new_game()
    put(g, real("Tayam, Luminous Enigma"), me)
    c = put(g, creature("C", "G", 2, 2), me)
    assert c.counters.get("vigilance") == 1 and c.has("vigilance")


def test_the_beast_enters_stunned():
    g, me, ops = new_game()
    b = put(g, real("The Beast, Deathless Prince"), me)
    assert b.tapped and b.counters.get("stun") == 6


def test_flesh_is_weak_makes_artifacts():
    g, me, ops = new_game()
    put(g, real("The Flesh Is Weak"), me)
    c = put(g, creature("C", "G", 3, 3), me)
    g.add_counters(c, "+1/+1", 1)
    g.sba()
    assert "artifact" in c.card.types
    c.counters["+1/+1"] = 0
    g.sba()
    assert "artifact" not in c.card.types


def test_red_terror_and_wise_mothman():
    g, me, ops = new_game()
    rt = put(g, real("The Red Terror"), me)
    g.deal_damage(rt, ops[0], 2)
    run(g)
    assert rt.counters.get("+1/+1") == 1
    put(g, real("The Wise Mothman"), me)
    assert ops[0].rad == 1 and me.rad == 1


def test_thought_sponge_counts_draws():
    g, me, ops = new_game()
    ops[0].draw(3, g)
    ts = put(g, real("Thought Sponge"), me)
    assert ts.counters.get("+1/+1") == 3


def test_transcendent_dragon_counters_and_steals():
    g, me, ops = new_game()
    sp = build("Divination", "{2}{U}", "Sorcery", "Draw two cards.")
    obj = StackObject(ops[0], lambda gg: None, source=sp, label="spell:Divination")
    g.stack.append(obj)
    td = real("Transcendent Dragon")
    td._resolving_cast = True
    g.move_to_battlefield(td, me)
    run(g)
    assert obj not in g.stack and sp in ops[0].graveyard or sp not in ops[0].exile


def test_turf_war_steals_land():
    g, me, ops = new_game()
    give_lands(g, ops[0], 1)
    give_lands(g, me, 1)
    put(g, real("Turf War"), me)
    c = put(g, creature("C", "R", 2, 2), me)
    attack(g, me, [c], ops[0])
    g._combat_damage([c], first_strike=False)
    run(g)
    assert len(me.lands()) == 2


def test_wall_of_roots_mana_once():
    g, me, ops = new_game()
    wr = put(g, real("Wall of Roots"), me)
    assert me.pay(Cost(0, ("G",)))
    assert wr.counters.get("-0/-1") == 1 and wr.toughness == 4 and not wr.tapped
    assert not me.can_pay(Cost(0, ("G",)))


def test_winding_constrictor():
    g, me, ops = new_game()
    put(g, real("Winding Constrictor"), me)
    c = put(g, creature("C", "G", 2, 2), me)
    g.add_counters(c, "+1/+1", 1)
    me.energy += 2
    assert c.counters["+1/+1"] == 2 and me.energy == 3


def test_xolatoyac_island():
    g, me, ops = new_game()
    give_lands(g, me, 1, colors=(G,), name="Forest")
    put(g, real("Xolatoyac, the Smiling Flood"), me)
    ln = me.lands()[0]
    assert ln.counters.get("flood") == 1 and ln.has_subtype("island") and "U" in me.produced(ln)


def test_yannik_exiles_and_returns():
    g, me, ops = new_game()
    c = put(g, creature("C", "G", 3, 3), me)
    y = put(g, real("Yannik, Scavenging Sentinel"), me)
    assert c not in me.battlefield and y.counters.get("+1/+1") == 3
    g.to_graveyard(y, "destruida")
    run(g)
    assert any(p.name == "C" for p in me.battlefield)


def test_yes_man_soldiers():
    g, me, ops = new_game()
    ym = put(g, real("Yes Man, Personal Securitron"), me)
    ym.counters["quest"] = 2
    g.destroy(ym, "destruida")
    run(g)
    assert len([t for t in tokens(me, "Soldier") if t.tapped]) == 2


def test_zimone_primo():
    g, me, ops = new_game()
    put(g, real("Zimone, All-Questioning"), me)
    give_lands(g, me, 3)
    g.emit("end_step", player=me)
    run(g)
    pr = [p for p in me.battlefield if p.name.startswith("Primo")]
    assert pr and pr[0].counters.get("+1/+1") == 3
