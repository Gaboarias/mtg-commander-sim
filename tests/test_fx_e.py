"""Efectos por línea del grupo e (fx_e.py): cada test arma la carta desde su oráculo
REAL (base de Scryfall local) y verifica el comportamiento en juego."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import pytest  # noqa: E402

import cardsdb  # noqa: E402
from engine import G, U, B, R, W, Cost, parse_cost  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import new_game, run, put, give_lands, artifact  # noqa: E402

_DB = None


def real(name):
    global _DB
    if _DB is None:
        import audit_coverage
        _DB = audit_coverage.load_db(True)
    row = _DB.get(name)
    if row is None:
        row = next(v for k, v in _DB.items() if k.startswith(name + " //"))
    return cardsdb.build_card_from_data(row)


def _attack(g, p, attackers):
    g.active_index = g.players.index(p)
    for a in attackers:
        a.summoning_sick = False
    return g._declare_attackers(p, [(a, d) for a, d in attackers.items()] if isinstance(attackers, dict)
                                else [(a, g.opponents(p)[0]) for a in attackers])


# --------------------------------------------------------------------------- A

def test_abyssal_persecutor_opponents_cant_lose():
    g, me, ops = new_game()
    put(g, real("Abyssal Persecutor"), me)
    ops[0].life = -5
    g.sba()
    assert not ops[0].lost
    ops[0].library = []
    ops[0].draw(1, g)
    assert not ops[0].lost


def test_aetherflux_energy_on_cast():
    g, me, ops = new_game()
    put(g, real("Aetherflux Conduit"), me)
    give_lands(g, me, 3)
    c = creature("Bear", "2G", 2, 2)
    me.hand.append(c)
    g.cast(me, c)
    run(g)
    assert me.energy == 3


def test_aetherspouts_puts_attackers_in_library():
    g, me, ops = new_game()
    a = put(g, creature("A", "G", 3, 3), ops[0])
    a.attacking = me
    n0 = len(ops[0].library)
    real("Aetherspouts").on_cast_resolve(g, me, [])
    assert a not in ops[0].battlefield and len(ops[0].library) == n0 + 1 and ops[0].library[-1] is a.card


def test_akroan_horse_goes_to_opponent():
    g, me, ops = new_game()
    h = put(g, real("Akroan Horse"), me)
    assert h in ops[0].battlefield and g.owner_of(h) is me


def test_alicia_returns_owned_creatures():
    g, me, ops = new_game()
    for pl in g.players:
        pl.setup(g.rng)
    c = creature("Mine", "G", 2, 2)
    c.__dict__["_owner_pl"] = me
    stolen = put(g, c, ops[0])
    put(g, real("Alicia Masters, Skilled Sculptor"), me)
    g.emit("end_step", player=me)
    run(g)
    assert stolen in me.battlefield


def test_altar_of_the_pantheon_devotion():
    g, me, ops = new_game()
    put(g, real("Altar of the Pantheon"), me)
    assert me.devotion("R") == 1


def test_annie_joins_up_doubles_legendary_triggers():
    g, me, ops = new_game()
    put(g, real("Annie Joins Up"), me)
    from cards import creature as cr
    leg = cr("Leggy", "G", 2, 2, legendary=True)
    hits = []
    leg.triggers = {"upkeep": lambda g_, pm, **kw: hits.append(1)}
    put(g, leg, me)
    g.emit("upkeep", player=me)
    run(g)
    assert len(hits) == 2


def test_greenwarden_doubles_landfall():
    g, me, ops = new_game()
    put(g, real("Ancient Greenwarden"), me)
    hits = []
    c = creature("Lf", "G", 1, 1)
    c.triggers = {"landfall": lambda g_, pm, **kw: hits.append(1)}
    put(g, c, me)
    g.move_to_battlefield(land("Forest", [G]), me)
    run(g)
    assert len(hits) == 2


def test_angel_of_destiny_lifegain():
    g, me, ops = new_game()
    put(g, real("Angel of Destiny"), me)
    a = put(g, creature("A", "G", 3, 3), me)
    l0, o0 = me.life, ops[0].life
    g.deal_damage(a, ops[0], 3, combat=True)
    run(g)
    assert me.life == l0 + 3 and ops[0].life == o0 - 3 + 3


def test_anhelo_grants_casualty():
    g, me, ops = new_game()
    put(g, real("Anhelo, the Painter"), me)
    c = cardsdb.build_card_from_data({"name": "Shock", "mana_cost": "{R}", "type_line": "Instant",
                                      "oracle_text": "Shock deals 2 damage to any target."})
    assert g.casualty_of(me, c) == 2


def test_arjun_refills_hand():
    g, me, ops = new_game()
    put(g, real("Arjun, the Shifting Flame"), me)
    give_lands(g, me, 2)
    me.hand = [land("Forest", [G]) for _ in range(3)]
    c = creature("Bear", "1G", 2, 2)
    me.hand.append(c)
    g.cast(me, c)
    run(g)
    assert len(me.hand) == 3


def test_archangel_of_strife_war_peace():
    g, me, ops = new_game()
    put(g, real("Archangel of Strife"), me)
    mine = put(g, creature("M", "G", 2, 2), me)
    theirs = put(g, creature("T", "G", 2, 2), ops[0])
    assert (mine.power, mine.toughness) == (5, 2) and (theirs.power, theirs.toughness) == (2, 5)


def test_archelos_enter_tapped_while_tapped():
    g, me, ops = new_game()
    a = put(g, real("Archelos, Lagoon Mystic"), me)
    a.tapped = True
    x = put(g, creature("X", "G", 1, 1), ops[0])
    assert x.tapped
    a.tapped = False
    y = put(g, land("Tapland", [G], tapped=True), me)
    assert not y.tapped


def test_archon_of_valors_reach_bans_type():
    g, me, ops = new_game()
    a = put(g, real("Archon of Valor's Reach"), me)
    a._chosen_kind = "instant"
    give_lands(g, ops[0], 2, colors=(R,))
    c = cardsdb.build_card_from_data({"name": "Shock", "mana_cost": "{R}", "type_line": "Instant",
                                      "oracle_text": "Shock deals 2 damage to any target."})
    ops[0].hand.append(c)
    assert not g.cast(ops[0], c)


def test_archpriest_party_power():
    g, me, ops = new_game()
    a = put(g, real("Archpriest of Iona"), me)
    put(g, creature("R", "B", 1, 1, subtypes=("Rogue",)), me)
    assert a.power == 2


def test_aspiring_champion_reveals_demon():
    g, me, ops = new_game()
    ch = put(g, real("Aspiring Champion"), me)
    me.library.append(creature("Demonio", "B", 4, 4, subtypes=("Demon",)))
    l0 = ops[0].life
    g.deal_damage(ch, ops[0], 3, combat=True)
    run(g)
    assert ch not in me.battlefield and any(p.name == "Demonio" for p in me.battlefield)
    assert ops[0].life == l0 - 3 - 4


def test_aven_mindcensor_limits_search():
    g, me, ops = new_game()
    put(g, real("Aven Mindcensor"), ops[0])
    me.library = [land("Forest", [G], basic=True)] + [creature("x", "G", 1, 1) for _ in range(10)]
    eff = cardsdb._search_library_effect(lambda c: c.is_land(), to_battlefield=False)
    eff(g, me)
    assert not any(c.is_land() for c in me.hand)


def test_baldin_toughness_damage_on_your_turn():
    g, me, ops = new_game()
    put(g, real("Baldin, Century Herdmaster"), me)
    w = put(g, creature("Wall", "W", 0, 5), me)
    g.active_index = 0
    assert g.combat_power(w) == 5
    g.active_index = 1
    assert g.combat_power(w) == 0


def test_barbflare_gremlin_extra_mana_and_pain():
    g, me, ops = new_game()
    gm = put(g, real("Barbflare Gremlin"), me)
    gm.tapped = True
    give_lands(g, me, 1)
    lnd = me.lands()[0]
    assert max(me.produced(lnd).values()) == 2
    l0 = me.life
    me.pay(parse_cost("1"))
    assert me.life == l0 - 1


def test_battle_screech_flashback_taps_white_creatures():
    g, me, ops = new_game()
    bs = real("Battle Screech")
    me.graveyard.append(bs)
    ws = [put(g, creature(f"W{i}", "W", 1, 1), me) for i in range(3)]
    for w in ws:
        w.summoning_sick = False
    assert g.play_from_graveyard(me, bs)
    run(g)
    assert all(w.tapped for w in ws) and sum(1 for p in me.battlefield if p.name == "Bird") == 2


def test_blood_tribute_kicked_drains_half():
    g, me, ops = new_game()
    bt = real("Blood Tribute")
    v = put(g, creature("V", "B", 1, 1, subtypes=("Vampire",)), me)
    v.summoning_sick = False
    give_lands(g, me, 6, colors=(B,))
    me.hand.append(bt)
    ops[0].life = 9
    l0 = me.life
    g.cast(me, bt)
    run(g)
    assert ops[0].life == 4 and me.life == l0 + 5 and v.tapped


def test_bonecrusher_punishes_targeting():
    g, me, ops = new_game()
    bc = put(g, real("Bonecrusher Giant"), me)
    l0 = ops[0].life
    g._targeted_triggers(ops[0], [bc], spell=True)
    run(g)
    assert ops[0].life == l0 - 2


def test_bitter_feud_doubles_between_chosen():
    g, me, ops = new_game(2)
    bf = put(g, real("Bitter Feud"), me)
    assert bf._feud is not None
    a, b = bf._feud
    src = put(g, creature("S", "R", 2, 2), a)
    l0 = b.life
    g.deal_damage(src, b, 2)
    assert b.life == l0 - 4


def test_biotransference_makes_creatures_artifacts():
    g, me, ops = new_game()
    c = creature("Bear", "1G", 2, 2)
    me.hand.append(c)
    bio = put(g, real("Biotransference"), me)
    g.sba()
    assert "artifact" in c.types
    g.to_graveyard(bio)
    g.sba()
    assert "artifact" not in c.types


# --------------------------------------------------------------------------- B–D

def test_brave_the_sands_extra_block():
    g, me, ops = new_game()
    put(g, real("Brave the Sands"), me)
    b = put(g, creature("B", "W", 2, 2), me)
    assert g.extra_blocks_of(b) == 1


def test_challenger_troll_max_blockers():
    g, me, ops = new_game()
    put(g, real("Challenger Troll"), me)
    big = put(g, creature("Big", "G", 5, 5), me)
    small = put(g, creature("Small", "G", 2, 2), me)
    assert g.max_blockers_of(big) == 1 and g.max_blockers_of(small) is None


def test_crawlspace_limits_attackers():
    g, me, ops = new_game()
    put(g, real("Crawlspace"), ops[0])
    atk = [put(g, creature(f"A{i}", "G", 2, 2), me) for i in range(4)]
    decl = _attack(g, me, atk)
    assert len(decl) == 2


def test_clot_sliver_grants_regeneration():
    g, me, ops = new_game()
    put(g, real("Clot Sliver"), me)
    s = put(g, creature("Other Sliver", "G", 1, 1, subtypes=("Sliver",)), me)
    g.sba()
    labels = [a.get("label", "") for a in s.card.activated_abilities]
    assert any("egenerate" in x for x in labels)
    give_lands(g, me, 2)
    idx = next(i for i, a in enumerate(s.card.activated_abilities) if "egenerate" in a.get("label", ""))
    assert g.activate_ability(s, idx)
    run(g)
    assert getattr(s, "regen_shields", 0) >= 1


def test_crystalline_sliver_shroud():
    g, me, ops = new_game()
    put(g, real("Crystalline Sliver"), me)
    s = put(g, creature("Sl", "G", 1, 1, subtypes=("Sliver",)), ops[0])
    assert s.has("shroud")


def test_armed_with_proof_clues_equip():
    g, me, ops = new_game()
    put(g, real("Armed with Proof"), me)
    run(g)
    clue = next(p for p in me.battlefield if p.name == "Clue")
    c = put(g, creature("C", "W", 1, 1), me)
    g.sba()
    idx = next(i for i, a in enumerate(clue.card.activated_abilities) if str(a.get("label", "")).startswith("Equipar"))
    give_lands(g, me, 2)
    assert g.activate_ability(clue, idx)
    run(g)
    assert clue.enchanting is c and c.power == 3


def test_contaminant_grafter_proliferates():
    g, me, ops = new_game()
    put(g, real("Contaminant Grafter"), me)
    a = put(g, creature("A", "G", 2, 2), me)
    a.counters["+1/+1"] = 1
    a.attacking = ops[0]
    g.active_index = 0
    g._combat_damage([a], first_strike=False)
    run(g)
    assert a.counters["+1/+1"] == 2


def test_cruel_celebrant_drains_on_death():
    g, me, ops = new_game()
    put(g, real("Cruel Celebrant"), me)
    c = put(g, creature("C", "W", 1, 1), me)
    l0 = ops[0].life
    g.destroy(c)
    run(g)
    assert ops[0].life == l0 - 1


def test_curse_of_fools_wisdom():
    g, me, ops = new_game()
    cu = put(g, real("Curse of Fool's Wisdom"), me)
    cu.enchanting_player = ops[0]
    l0, m0 = ops[0].life, me.life
    ops[0].draw(1, g)
    run(g)
    assert ops[0].life == l0 - 2 and me.life == m0 + 2


def test_cybership_steals_top_cards():
    g, me, ops = new_game()
    cs = put(g, real("Cybership"), me)
    n0 = len(me.battlefield)
    g.deal_damage(cs, ops[0], 8, combat=True)
    run(g)
    cy = [p for p in me.battlefield if p.has_subtype("cyberman")]
    assert len(cy) == 2 and all("artifact" in p.card.types and p.power == 2 for p in cy)


def test_chandra_minus_x():
    g, me, ops = new_game()
    ch = put(g, real("Chandra, Flamecaller"), me)
    o = put(g, creature("O", "G", 3, 3), ops[0])
    idx = len(ch.loyalty_abils()[0]) - 1
    assert g.activate_loyalty(ch, idx, x=3)
    run(g)
    assert o not in ops[0].battlefield and ch.counters["loyalty"] == 1


def test_commit_second_from_top():
    g, me, ops = new_game()
    o = put(g, creature("Target", "G", 3, 3), ops[0])
    real("Commit // Memory").on_cast_resolve(g, me, [o])
    assert o not in ops[0].battlefield and ops[0].library[-2] is o.card


def test_encore_broodmate():
    g, me, ops = new_game(2)
    c = real("Broodmate Tyrant")
    me.graveyard.append(c)
    ab = next(a for a in c.gy_abilities if a["label"] == "Encore")
    ab["effect"](g, me, c)
    run(g)
    toks = [p for p in me.battlefield if p.name == "Broodmate Tyrant"]
    assert len(toks) == 2 and {p._forced_def[1] for p in toks} == set(ops)


def test_backup_three_instances():
    g, me, ops = new_game()
    o = put(g, creature("Other", "G", 2, 2), me)
    o.summoning_sick = False
    put(g, real("Conclave Sledge-Captain"), me)
    assert o.counters.get("+1/+1") == 3 and "trample" in o.temp_keywords


def test_demon_of_fates_design_life_cost():
    g, me, ops = new_game()
    put(g, real("Demon of Fate's Design"), me)
    g.active_index = 0
    e = cardsdb.build_card_from_data({"name": "Glyph", "mana_cost": "{3}{W}", "type_line": "Enchantment",
                                      "oracle_text": "When this enchantment enters, you gain 1 life."})
    me.hand.append(e)
    l0 = me.life
    assert g.cast(me, e)
    run(g)
    assert me.life == l0 - 4 + 1
    e2 = cardsdb.build_card_from_data({"name": "Glyph2", "mana_cost": "{3}{W}", "type_line": "Enchantment",
                                       "oracle_text": "When this enchantment enters, you gain 1 life."})
    me.hand.append(e2)
    assert not g.cast(me, e2)


def test_displaced_dinosaurs_historic():
    g, me, ops = new_game()
    put(g, real("Displaced Dinosaurs"), me)
    a = put(g, artifact("Trinket"), me)
    assert a.is_creature() and (a.power, a.toughness) == (7, 7) and a.has_subtype("dinosaur")


def test_dune_chanter_deserts():
    g, me, ops = new_game()
    dc = put(g, real("Dune Chanter"), me)
    give_lands(g, me, 1)
    g.sba()
    assert me.lands()[0].has_subtype("desert") and "Desert" in me.library[0].subtypes
    g.to_graveyard(dc)
    g.sba()
    assert "Desert" not in me.library[0].subtypes


def test_deluxe_dragster_only_vehicles_block():
    g, me, ops = new_game()
    d = put(g, real("Deluxe Dragster"), me)
    b = put(g, creature("B", "G", 3, 3), ops[0])
    assert not g._can_block_evasion(d, b)


def test_death_kiss_doubles_power():
    g, me, ops = new_game(2)
    put(g, real("Death Kiss"), me)
    a = put(g, creature("A", "G", 3, 3), ops[0])
    g.active_index = 1
    a.summoning_sick = False
    g._declare_attackers(ops[0], [(a, ops[1])])
    run(g)
    assert a.power == 6


# --------------------------------------------------------------------------- E–M

def test_duskmantle_seer_reveals_and_drains():
    g, me, ops = new_game()
    put(g, real("Duskmantle Seer"), me)
    ops[0].library.append(creature("Big", "5G", 5, 5))
    l0 = ops[0].life
    g.emit("upkeep", player=me)
    run(g)
    assert ops[0].life == l0 - 6 and ops[0].hand[-1].name == "Big"


def test_endless_foot_assault_squad_cost():
    c = real("Endless Foot Assault")
    assert c.squad_cost is not None and c.squad_cost.cmc == 2


def test_endrek_sacrificed_at_seven_thrulls():
    g, me, ops = new_game()
    e = put(g, real("Endrek Sahr, Master Breeder"), me)
    for i in range(7):
        put(g, creature(f"T{i}", "B", 1, 1, subtypes=("Thrull",)), me)
    g.sba()
    assert e not in me.battlefield


def test_erdwal_investigates_twice():
    g, me, ops = new_game()
    put(g, real("Erdwal Illuminator"), me)
    cardsdb._effect_any("investigate.")(g, me)
    run(g)
    assert sum(1 for p in me.battlefield if p.name == "Clue") == 2


def test_etched_champion_metalcraft_protection():
    g, me, ops = new_game()
    ec = put(g, real("Etched Champion"), me)
    assert "white" not in ec.protections()
    put(g, artifact("A1"), me)
    put(g, artifact("A2"), me)
    assert "white" in ec.protections()


def test_false_floor_creatures_enter_tapped():
    g, me, ops = new_game()
    put(g, real("False Floor"), me)
    c = put(g, creature("C", "G", 1, 1), ops[0])
    assert c.tapped


def test_firespout_colors():
    g, me, ops = new_game()
    fs = real("Firespout")
    flyer = put(g, creature("F", "U", 2, 2, kw=("flying",)), ops[0])
    ground = put(g, creature("Gr", "G", 2, 2), ops[0])
    fs._colors_spent = ["R"]
    fs.on_cast_resolve(g, me, [])
    run(g)
    assert ground not in ops[0].battlefield and flyer in ops[0].battlefield


def test_flamebraider_restricted_mana():
    g, me, ops = new_game()
    fb = put(g, real("Flamebraider"), me)
    fb.summoning_sick = False
    el = creature("Elem", "2", 3, 3, subtypes=("Elemental",))
    other = creature("Bear", "2", 2, 2)
    me.hand += [el, other]
    assert not g.cast(me, other)
    assert g.cast(me, el)


def test_gravitational_shift():
    g, me, ops = new_game()
    put(g, real("Gravitational Shift"), me)
    a = put(g, creature("A", "G", 3, 3), ops[0])
    f = put(g, creature("F", "U", 1, 1, kw=("flying",)), ops[0])
    assert a.power == 1 and f.power == 3


def test_harmonious_archon_base_pt():
    g, me, ops = new_game()
    put(g, real("Harmonious Archon"), me)
    a = put(g, creature("A", "G", 7, 7), ops[0])
    assert (a.power, a.toughness) == (3, 3)


def test_grist_is_creature_off_battlefield_only():
    g, me, ops = new_game()
    c = real("Grist, the Hunger Tide")
    assert c.is_creature()
    pm = put(g, c, me)
    assert not pm.is_creature() and pm.is_planeswalker()


def test_hithlain_rope_cannot_be_sacrificed():
    g, me, ops = new_game()
    r = put(g, real("Hithlain Rope"), me)
    assert r not in g._sacrifice_candidates(me, "artifact", 1)


def test_izzet_generatorium_energy_plus_and_draw():
    g, me, ops = new_game()
    ig = put(g, real("Izzet Generatorium"), me)
    me.energy = 3
    assert me.energy == 4
    idx = next(i for i, a in enumerate(ig.card.activated_abilities) if "4+" in a.get("label", ""))
    assert not g.ability_allowed(ig, idx, ig.card.activated_abilities[idx])
    me.energy -= 4
    assert g.ability_allowed(ig, idx, ig.card.activated_abilities[idx])


def test_judoon_and_crawlspace_lines():
    assert real("Judoon Enforcers").max_attackers_you == 1


def test_krrik_pays_life_for_black():
    g, me, ops = new_game()
    put(g, real("K'rrik, Son of Yawgmoth"), me)
    l0 = me.life
    assert me.can_pay(parse_cost("BB"))
    me.pay(parse_cost("BB"))
    assert me.life == l0 - 4


def test_kinnan_extra_mana_from_nonland():
    g, me, ops = new_game()
    put(g, real("Kinnan, Bonder Prodigy"), me)
    rock = put(g, cardsdb.build_card_from_data({"name": "Rock", "mana_cost": "{2}", "type_line": "Artifact",
                                                "oracle_text": "{T}: Add {C}."}), me)
    assert max(me.produced(rock).values()) == 2


def test_knowledge_is_power_counts_draws():
    g, me, ops = new_game()
    put(g, real("Knowledge Is Power"), me)
    c = put(g, creature("C", "G", 1, 1), me)
    me.draw(2, g)
    assert c.power == 3


def test_lazotep_plating_hexproof():
    g, me, ops = new_game()
    c = put(g, creature("C", "G", 1, 1), me)
    real("Lazotep Plating").on_cast_resolve(g, me, [])
    assert me.has_hexproof() and c.has("hexproof")


def test_leonin_arbiter_taxes_search():
    g, me, ops = new_game()
    put(g, real("Leonin Arbiter"), ops[0])
    me.library = [land("Forest", [G], basic=True)]
    eff = cardsdb._search_library_effect(lambda c: c.is_land(), to_battlefield=False)
    eff(g, me)
    assert not me.hand
    give_lands(g, me, 2)
    eff(g, me)
    assert len(me.hand) == 1


def test_lord_of_the_undead():
    g, me, ops = new_game()
    put(g, real("Lord of the Undead"), me)
    z = put(g, creature("Z", "B", 2, 2, subtypes=("Zombie",)), ops[0])
    assert z.power == 3


def test_lotus_field_sacrifices_two_lands():
    g, me, ops = new_game()
    give_lands(g, me, 3)
    put(g, real("Lotus Field"), me)
    assert len(me.lands()) == 2


def test_magus_of_the_vineyard_adds_mana():
    g, me, ops = new_game()
    put(g, real("Magus of the Vineyard"), me)
    g.emit("each_main1", active=ops[0])
    run(g)
    assert ops[0].mana_pool == 2


def test_maelstrom_nexus_cascades_first_spell():
    g, me, ops = new_game()
    put(g, real("Maelstrom Nexus"), me)
    give_lands(g, me, 4)
    me.library.append(creature("Cheap", "1", 1, 1))
    c = creature("Bear", "3", 3, 3)
    me.hand.append(c)
    g.cast(me, c)
    run(g)
    assert any(p.name == "Cheap" for p in me.battlefield)


def test_myriarch_copies_keywords():
    g, me, ops = new_game()
    my = put(g, real("Majestic Myriarch"), me)
    put(g, creature("F", "U", 1, 1, kw=("flying", "trample")), me)
    g.emit("each_combat", active=me)
    run(g)
    assert my.has("flying") and my.has("trample")


def test_invincible_hymn_sets_life():
    g, me, ops = new_game()
    real("Invincible Hymn").on_cast_resolve(g, me, [])
    assert me.life == 40 and len(me.library) == 40
    me.library = me.library[:10]
    real("Invincible Hymn").on_cast_resolve(g, me, [])
    assert me.life == 10


def test_jegantha_companion_condition():
    c = real("Jegantha, the Wellspring")
    assert c.companion_cond([creature("A", "1G", 1, 1)]) and not c.companion_cond([creature("B", "GG", 1, 1)])
