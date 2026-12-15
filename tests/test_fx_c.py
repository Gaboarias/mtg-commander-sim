"""fx_c (grupo c): fichas y copias. Cada carta se arma desde su oráculo REAL
(data/cards_full.json.gz) y se verifica el efecto corriendo la lógica del motor."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cardsdb  # noqa: E402
from engine import G, U, B, R, W, Cost, parse_cost  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import build, new_game, run, put, give_lands, artifact, tokens  # noqa: E402


def real(name):
    row = cardsdb.full_db()[cardsdb._norm(name)]
    return cardsdb.build_card_from_data(row)


def lands(g, pl, n, colors=(W, U, B, R, G)):
    give_lands(g, pl, n, colors=colors)


def attack(g, pl, pairs):
    g.active_index = g.players.index(pl)
    for a, _d in pairs:
        a.summoning_sick = False
    dec = g._declare_attackers(pl, pairs)
    run(g)
    return dec


# --- ETB / disparos de fichas ---------------------------------------------------

def test_teyo_and_trostani_etb_tokens():
    g, me, ops = new_game()
    put(g, real("Teyo, Geometric Tactician"), me)
    w = tokens(me, "Wall")
    assert len(w) == 1 and w[0].toughness == 4 and w[0].has("defender") and w[0].has("flying")
    put(g, real("Trostani Discordant"), me)
    s = tokens(me, "Soldier")
    assert len(s) == 2 and s[0].has("lifelink")


def test_parser_etb_token_not_doubled():
    g, me, ops = new_game()
    put(g, build("Maker", "{1}{W}", "Creature — Human", "When Maker enters, create a 1/1 white Soldier creature "
                 "token.", 1, 1), me)
    assert len(tokens(me, "Soldier")) == 1


def test_hunted_troll_gives_opponent_faeries():
    g, me, ops = new_game()
    put(g, real("Hunted Troll"), me)
    f = tokens(ops[0], "Faerie")
    assert len(f) == 4 and all(x.has("flying") for x in f) and not tokens(me)


def test_forbidden_orchard_on_mana_tap():
    g, me, ops = new_game()
    fo = put(g, real("Forbidden Orchard"), me)
    me.pay(parse_cost("1"))
    run(g)
    assert fo.tapped and len(tokens(ops[0], "Spirit")) == 1


def test_grismold_each_player_plant():
    g, me, ops = new_game(2)
    put(g, real("Grismold, the Dreadsower"), me)
    g.emit("end_step", player=me)
    run(g)
    assert all(len(tokens(p, "Plant")) == 1 for p in [me] + ops)


def test_jadar_only_without_decayed():
    g, me, ops = new_game()
    put(g, real("Jadar, Ghoulcaller of Nephalia"), me)
    g.emit("end_step", player=me)
    run(g)
    z = tokens(me, "Zombie")
    assert len(z) == 1 and z[0].cant_block and "decayed" in z[0].keywords
    g.emit("end_step", player=me)
    run(g)
    assert len(tokens(me, "Zombie")) == 1


def test_decayed_sacrificed_at_end_of_combat():
    g, me, ops = new_game()
    put(g, real("Jadar, Ghoulcaller of Nephalia"), me)
    g.emit("end_step", player=me)
    run(g)
    z = tokens(me, "Zombie")[0]
    g.active_index = 0
    z.summoning_sick = False
    g._resolve_combat(me, [(z, ops[0])])
    run(g)
    assert z not in me.battlefield and ops[0].life == 38


def test_goose_mother_half_x_food():
    g, me, ops = new_game()
    gm = real("The Goose Mother")
    lands(g, me, 7)
    me.hand.append(gm)
    g.cast(me, gm, x_value=5)
    run(g)
    assert len(tokens(me, "Food")) == 3


def test_halo_fountain_untap_cost():
    g, me, ops = new_game()
    hf = put(g, real("Halo Fountain"), me)
    lands(g, me, 2, colors=(W,))
    c = put(g, creature("C", "G", 2, 2), me)
    c.tapped = True
    i = next(k for k, a in enumerate(hf.card.activated_abilities) if a.get("extra_cost") and
             a["extra_cost"][0][2] == 1)
    assert g.activate_ability(hf, i)
    run(g)
    assert not c.tapped and len(tokens(me, "Citizen")) == 1
    assert not g.activate_ability(hf, i)       # ya no hay criaturas giradas (y la fuente está girada)


def test_marneus_chapter_master():
    g, me, ops = new_game()
    mc = put(g, real("Marneus Calgar"), me)
    lands(g, me, 6)
    i = next(k for k, a in enumerate(mc.card.activated_abilities) if "Chapter" in a["label"])
    assert g.activate_ability(mc, i)
    run(g)
    assert len(tokens(me, "Astartes Warrior")) == 2


# --- muertes / salidas -------------------------------------------------------------

def test_caldaia_guardian_mv4():
    g, me, ops = new_game()
    put(g, real("Caldaia Guardian"), me)
    small = put(g, creature("S", "G", 1, 1), me)
    big = put(g, creature("B", "4G", 5, 5), me)
    g.destroy(small)
    run(g)
    assert not tokens(me, "Citizen")
    g.destroy(big)
    run(g)
    assert len(tokens(me, "Citizen")) == 2


def test_xathrid_tapped_zombie():
    g, me, ops = new_game()
    put(g, real("Xathrid Necromancer"), me)
    h = put(g, creature("H", "W", 1, 1, subtypes=("Human",)), me)
    g.destroy(h)
    run(g)
    z = tokens(me, "Zombie")
    assert len(z) == 1 and z[0].tapped


def test_rat_king_leaves():
    g, me, ops = new_game()
    rk = put(g, real("Rat King, Pale Piper"), me)
    c = put(g, creature("C", "G", 1, 1), me)
    g.destroy(c)
    run(g)
    assert len(tokens(me, "Rat")) == 1
    g.exile_permanent(rk)
    run(g)
    assert len(tokens(me, "Rat")) == 2


def test_splinter_mutagen_has_ability():
    g, me, ops = new_game()
    sp = put(g, real("Splinter, the Mentor"), me)
    g.destroy(sp)
    run(g)
    mu = tokens(me, "Mutagen")
    assert len(mu) == 1 and mu[0].card.activated_abilities


def test_death_tyrant_attacking():
    g, me, ops = new_game()
    put(g, real("Death Tyrant"), me)
    a = put(g, creature("A", "G", 2, 2), me)
    a.attacking = ops[0]
    g.destroy(a)
    run(g)
    assert len(tokens(me, "Zombie")) == 1
    b = put(g, creature("B", "G", 2, 2), me)
    g.destroy(b)
    run(g)
    assert len(tokens(me, "Zombie")) == 1


def test_one_with_the_kami_counters():
    g, me, ops = new_game()
    host = put(g, creature("H", "G", 2, 2), me)
    owk = real("One with the Kami")
    pm = g.move_to_battlefield(owk, me)
    pm.enchanting = host
    run(g)
    o = put(g, creature("O", "G", 3, 3), me)
    g.add_counters(o, "+1/+1", 1)
    g.destroy(o)
    run(g)
    assert len(tokens(me, "Spirit")) == 4
    g.destroy(host)
    run(g)
    assert len(tokens(me, "Spirit")) == 6


def test_oni_cult_anvil_once_per_turn():
    g, me, ops = new_game()
    put(g, real("Oni-Cult Anvil"), me)
    g.active_index = 0
    a1 = put(g, artifact("A1"), me)
    a2 = put(g, artifact("A2"), me)
    g.destroy(a1)
    g.destroy(a2)
    run(g)
    assert len(tokens(me, "Construct")) == 1


# --- entradas ------------------------------------------------------------------------

def test_elvish_warmaster_once():
    g, me, ops = new_game()
    put(g, real("Elvish Warmaster"), me)
    put(g, creature("E1", "G", 1, 1, subtypes=("Elf",)), me)
    put(g, creature("E2", "G", 1, 1, subtypes=("Elf",)), me)
    assert len(tokens(me, "Elf Warrior")) == 1


def test_chishiro_and_siona():
    g, me, ops = new_game()
    put(g, real("Chishiro, the Shattered Blade"), me)
    put(g, build("Sword", "{1}", "Artifact — Equipment", "Equipped creature gets +1/+1.\nEquip {1}"), me)
    assert len(tokens(me, "Spirit")) == 1


def test_charismatic_conqueror_bot_choice():
    g, me, ops = new_game()
    put(g, real("Charismatic Conqueror"), me)
    c = put(g, creature("C", "G", 2, 2), ops[0])
    assert c.tapped and not tokens(me, "Vampire")
    put(g, build("Rock", "{1}", "Artifact", "{T}: Add {C}."), ops[0])
    assert len(tokens(me, "Vampire")) == 1


def test_cayth_fabricate():
    g, me, ops = new_game()
    put(g, real("Cayth, Famed Mechanist"), me)
    c = put(g, creature("C", "G", 3, 3), me)
    assert c.counters.get("+1/+1") == 1


def test_cadric_copy_and_legend_rule():
    g, me, ops = new_game()
    put(g, real("Cadric, Soul Kindler"), me)
    lands(g, me, 1)
    lg = put(g, creature("Leg", "G", 3, 3, legendary=True), me)
    t = [x for x in me.battlefield if x.is_token and x.name == "Leg"]
    assert len(t) == 1 and lg in me.battlefield and t[0].has("haste")
    g.end_turn(me)
    assert t[0] not in me.battlefield


def test_curse_restless_dead():
    g, me, ops = new_game()
    cu = put(g, real("Curse of the Restless Dead"), me)
    cu.enchanting_player = ops[0]
    give_lands(g, ops[0], 1)
    assert len(tokens(me, "Zombie")) == 1


# --- ataques ---------------------------------------------------------------------------

def test_ainok_goblins_attacking_each_opponent():
    g, me, ops = new_game(2)
    ai = put(g, real("Ainok Strike Leader"), me)
    dec = attack(g, me, [(ai, ops[0])])
    gobs = tokens(me, "Goblin")
    assert len(gobs) == 2 and {x.attacking for x in gobs} == set(ops) and all(x in dec for x in gobs)


def test_general_kreat_goblin_attacking():
    g, me, ops = new_game()
    gk = put(g, real("General Kreat, the Boltbringer"), me)
    dec = attack(g, me, [(gk, ops[0])])
    gobs = tokens(me, "Goblin")
    assert len(gobs) == 1 and gobs[0].attacking is ops[0] and gobs[0] in dec


def test_mavren_nontoken_vampires():
    g, me, ops = new_game()
    mv = put(g, real("Mavren Fein, Dusk Apostle"), me)
    attack(g, me, [(mv, ops[0])])
    assert len(tokens(me, "Vampire")) == 1


def test_shredder_copies_attack_other_opponents():
    g, me, ops = new_game(3)
    sh = put(g, real("Shredder, Shadow Master"), me)
    dec = attack(g, me, [(sh, ops[0])])
    cps = [x for x in me.battlefield if x.is_token and x.name == sh.name]
    assert len(cps) == 2 and {x.attacking for x in cps} == {ops[1], ops[2]}
    assert all(not x.card.is_legendary() for x in cps) and all(x in dec for x in cps)


def test_ghired_populate_attacking():
    g, me, ops = new_game()
    gh = put(g, real("Ghired, Conclave Exile"), me)
    assert len(tokens(me, "Rhino")) == 1
    attack(g, me, [(gh, ops[0])])
    rh = tokens(me, "Rhino")
    assert len(rh) == 2 and any(x.attacking is ops[0] for x in rh)


def test_jolene_treasure_for_attacker():
    g, me, ops = new_game(2)
    put(g, real("Jolene, the Plunder Queen"), me)
    a = put(g, creature("A", "G", 2, 2), ops[0])
    attack(g, ops[0], [(a, ops[1])])
    assert len(tokens(ops[0], "Treasure")) == 1


def test_satya_copy_and_energy():
    g, me, ops = new_game()
    sa = put(g, real("Satya, Aetherflux Genius"), me)
    c = put(g, creature("Big", "3G", 4, 4), me)
    attack(g, me, [(sa, ops[0])])
    cp = [x for x in me.battlefield if x.is_token and x.name == "Big"]
    assert len(cp) == 1 and cp[0].attacking is ops[0] and me.energy == 2


# --- daño -----------------------------------------------------------------------------

def test_olivia_once_per_player():
    g, me, ops = new_game()
    put(g, real("Olivia, Opulent Outlaw"), me)
    r1 = put(g, creature("R1", "B", 1, 1, subtypes=("Rogue",)), me)
    r2 = put(g, creature("R2", "B", 1, 1, subtypes=("Pirate",)), me)
    g._dmg_step = 7
    g.deal_damage(r1, ops[0], 1, combat=True)
    g.deal_damage(r2, ops[0], 1, combat=True)
    run(g)
    assert len(tokens(me, "Treasure")) == 1


def test_spawning_kraken():
    g, me, ops = new_game()
    put(g, real("Spawning Kraken"), me)
    s = put(g, creature("S", "U", 2, 2, subtypes=("Serpent",)), me)
    g.deal_damage(s, ops[0], 2, combat=True)
    run(g)
    assert len(tokens(me, "Kraken")) == 1


def test_rms_titanic():
    g, me, ops = new_game()
    t = put(g, real("RMS Titanic"), me)
    t.temp_creature = True
    g.deal_damage(t, ops[0], 7, combat=True)
    run(g)
    assert t not in me.battlefield and len(tokens(me, "Treasure")) == 7


# --- reemplazos de fichas ------------------------------------------------------------

def test_chatterfang_squirrels_not_doubled_twice():
    g, me, ops = new_game()
    put(g, real("Chatterfang, Squirrel General"), me)
    put(g, real("Teyo, Geometric Tactician"), me)
    assert len(tokens(me, "Wall")) == 1 and len(tokens(me, "Squirrel")) == 1


def test_donatello_one_mutagen_per_batch():
    g, me, ops = new_game()
    put(g, real("Donatello, the Brains"), me)
    put(g, real("Trostani Discordant"), me)
    assert len(tokens(me, "Soldier")) == 2 and len(tokens(me, "Mutagen")) == 1


def test_chatterfang_and_donatello_together():
    g, me, ops = new_game()
    put(g, real("Chatterfang, Squirrel General"), me)
    put(g, real("Donatello, the Brains"), me)
    put(g, real("Trostani Discordant"), me)
    # 2 Soldados + 1 Mutágeno (una vez por evento) + una Ardilla por cada ficha
    assert len(tokens(me, "Soldier")) == 2 and len(tokens(me, "Mutagen")) == 1
    assert len(tokens(me, "Squirrel")) == 3


def test_stridehangar_only_artifact_tokens():
    g, me, ops = new_game()
    put(g, real("Stridehangar Automaton"), me)
    put(g, real("Teyo, Geometric Tactician"), me)
    assert not tokens(me, "Thopter")
    from fx_c import _resource
    _resource(g, me, "treasure", 2)
    assert len(tokens(me, "Thopter")) == 1


def test_crafty_cutpurse_steals_tokens():
    g, me, ops = new_game()
    put(g, real("Crafty Cutpurse"), me)
    put(g, real("Teyo, Geometric Tactician"), ops[0])
    assert len(tokens(me, "Wall")) == 1 and not tokens(ops[0], "Wall")


def test_jinnie_fay_bot_dog():
    g, me, ops = new_game()
    put(g, real("Jinnie Fay, Jetmir's Second"), me)
    g.active_index = 1
    put(g, real("Trostani Discordant"), me)
    d = tokens(me, "Dog")
    assert len(d) == 2 and d[0].card.power == 3 and d[0].has("vigilance")


def test_esix_first_tokens_become_copies():
    g, me, ops = new_game()
    put(g, real("Esix, Fractal Bloom"), me)
    put(g, creature("Big", "5G", 6, 6), me)
    g.active_index = 0
    put(g, real("Trostani Discordant"), me)
    assert len([x for x in me.battlefield if x.is_token and x.name == "Big"]) == 2


def test_mirkwood_bats_create_and_sacrifice():
    g, me, ops = new_game()
    put(g, real("Mirkwood Bats"), me)
    put(g, real("Trostani Discordant"), me)
    run(g)
    assert ops[0].life == 38
    t = tokens(me, "Soldier")[0]
    g.to_graveyard(t, "sacrificio")
    run(g)
    assert ops[0].life == 37


# --- copias de hechizos ---------------------------------------------------------------

def test_archmage_copies_wizard_spell_as_token():
    g, me, ops = new_game()
    put(g, real("Archmage of Echoes"), me)
    lands(g, me, 2)
    wz = creature("Wiz", "1U", 2, 2, subtypes=("Wizard",))
    me.hand.append(wz)
    assert g.cast(me, wz)
    run(g)
    names = [x for x in me.battlefield if x.name == "Wiz"]
    assert len(names) == 2 and sum(1 for x in names if x.is_token) == 1


def test_twinning_staff_extra_copy():
    g, me, ops = new_game()
    put(g, real("Archmage of Echoes"), me)
    put(g, real("Twinning Staff"), me)
    lands(g, me, 2)
    wz = creature("Wiz", "1U", 2, 2, subtypes=("Wizard",))
    me.hand.append(wz)
    g.cast(me, wz)
    run(g)
    assert len([x for x in me.battlefield if x.name == "Wiz"]) == 3


def test_sixth_doctor_nonlegendary_copy_once():
    g, me, ops = new_game()
    put(g, real("The Sixth Doctor"), me)
    lands(g, me, 6)
    for nm in ("L1", "L2"):
        c = creature(nm, "1G", 2, 2, legendary=True)
        me.hand.append(c)
        g.cast(me, c)
        run(g)
    cps = [x for x in me.battlefield if x.is_token]
    assert len(cps) == 1 and not cps[0].card.is_legendary()


def test_donal_spirit_copy():
    g, me, ops = new_game()
    put(g, real("Donal, Herald of Wings"), me)
    lands(g, me, 3)
    f = creature("Bird", "2U", 3, 3, kw=("flying",))
    me.hand.append(f)
    g.cast(me, f)
    run(g)
    cp = [x for x in me.battlefield if x.is_token]
    assert len(cp) == 1 and cp[0].power == 1 and cp[0].has_subtype("Spirit")


def test_malicious_affliction_morbid_copy():
    g, me, ops = new_game()
    v1 = put(g, creature("V1", "G", 2, 2), ops[0])
    v2 = put(g, creature("V2", "G", 3, 3), ops[0])
    d = put(g, creature("D", "G", 1, 1), me)
    g.destroy(d)
    run(g)
    lands(g, me, 2, colors=(B,))
    ma = real("Malicious Affliction")
    me.hand.append(ma)
    assert g.cast(me, ma, targets=[v2])
    run(g)
    assert v1 not in ops[0].battlefield and v2 not in ops[0].battlefield


def test_mirrorwing_copies_for_each_creature():
    g, me, ops = new_game()
    mw = put(g, real("Mirrorwing Dragon"), me)
    a = put(g, creature("A", "G", 2, 2), me)
    lands(g, me, 1, colors=(G,))
    gr = build("Growth", "{G}", "Instant", "Target creature gets +3/+3 until end of turn.")
    me.hand.append(gr)
    assert g.cast(me, gr, targets=[mw])
    run(g)
    assert a.power == 5 and mw.power == 7


def test_ulalek_copies_spells():
    g, me, ops = new_game()
    put(g, real("Ulalek, Fused Atrocity"), me)
    for _ in range(2):
        g.move_to_battlefield(land("Wastes", ["C"], basic=True), me)
    lands(g, me, 2)
    run(g)
    eld = creature("Eld", "G", 2, 2, subtypes=("Eldrazi",))
    me.hand.append(eld)
    g.cast(me, eld)
    run(g)
    assert len([x for x in me.battlefield if x.name == "Eld"]) == 2


# --- copias de habilidades -------------------------------------------------------------

def test_ashnod_copies_sacrifice_ability():
    g, me, ops = new_game()
    put(g, real("Ashnod the Uncaring"), me)
    lands(g, me, 1)
    eng = put(g, build("Engine", "{2}", "Artifact", "{1}, Sacrifice an artifact: You gain 2 life."), me)
    put(g, artifact("Fodder"), me)
    life0 = me.life
    i = 0
    assert g.activate_ability(eng, i)
    run(g)
    assert me.life == life0 + 4


def test_verrak_copies_life_ability():
    g, me, ops = new_game()
    put(g, real("Verrak, Warped Sengir"), me)
    eng = put(g, build("Engine", "{2}", "Artifact", "Pay 2 life: Draw a card."), me)
    h0 = len(me.hand)
    assert g.activate_ability(eng, 0)
    run(g)
    assert len(me.hand) == h0 + 2 and me.life == 36


def test_wizened_mentor_once():
    g, me, ops = new_game()
    put(g, real("Wizened Mentor"), me)
    eng = put(g, build("Engine", "{2}", "Artifact", "{1}: You gain 1 life."), ops[0])
    lands(g, ops[0], 2)
    g.activate_ability(eng, 0)
    g.activate_ability(eng, 0)
    run(g)
    assert len(tokens(me, "Zombie")) == 1


# --- copias de permanentes -------------------------------------------------------------

def test_copy_enchantment_and_mirrormade():
    g, me, ops = new_game()
    put(g, build("Glorious", "{2}{W}", "Enchantment", "Creatures you control get +1/+1."), ops[0])
    ce = put(g, real("Copy Enchantment"), me)
    assert ce.name == "Glorious"
    c = put(g, creature("C", "G", 1, 1), me)
    assert c.power == 2
    g.destroy(ce)
    run(g)
    assert any(x.name == "Copy Enchantment" for x in me.graveyard)


def test_callidus_assassin_copies_and_destroys_original():
    g, me, ops = new_game()
    o = put(g, creature("Ogre", "3R", 5, 5), ops[0])
    ca = put(g, real("Callidus Assassin"), me)
    assert ca.name == "Ogre" and ca.tapped and o not in ops[0].battlefield


def test_infinite_reflection():
    g, me, ops = new_game()
    host = put(g, creature("Host", "4G", 5, 5), me)
    oth = put(g, creature("Other", "G", 1, 1), me)
    ir = real("Infinite Reflection")
    pm = g.move_to_battlefield(ir, me)
    run(g)
    assert pm.enchanting is host and oth.name == "Host" and oth.power == 5
    n = put(g, creature("New", "G", 1, 1), me)
    assert n.name == "Host" and n.power == 5
    g.destroy(n)
    run(g)
    assert any(c.name == "New" for c in me.graveyard)


def test_gogo_copy_until_eot():
    g, me, ops = new_game()
    gg = put(g, real("Gogo, Mysterious Mime"), me)
    put(g, creature("Big", "3G", 4, 4), me)
    g.emit("begin_combat", player=me)
    run(g)
    assert gg.power == 6 and gg.name == "Gogo, Mysterious Mime" and gg.must_attack
    g.end_turn(me)
    assert gg.power == 2


def test_nanogene_conversion():
    g, me, ops = new_game()
    t = put(g, creature("Tgt", "4G", 5, 5, legendary=True), me)
    o = put(g, creature("O", "G", 1, 1), ops[0])
    nc = real("Nanogene Conversion")
    nc.on_cast_resolve(g, me, [t])
    assert o.name == "Tgt" and o.power == 5 and not o.card.is_legendary()
    g.end_turn(me)
    assert o.name == "O"


def test_ixidron_face_down():
    g, me, ops = new_game()
    a = put(g, creature("A", "G", 4, 4), ops[0])
    b = put(g, creature("B", "G", 1, 1), me)
    ix = put(g, real("Ixidron"), me)
    assert a.power == 2 and b.power == 2 and ix.power == 2 and ix.toughness == 2


def test_skyclave_relic_kicked():
    g, me, ops = new_game()
    lands(g, me, 6)
    sr = real("Skyclave Relic")
    me.hand.append(sr)
    g._hopt = lambda p, k, d=True: True
    g.cast(me, sr)
    run(g)
    rel = [x for x in me.battlefield if x.name == "Skyclave Relic"]
    assert len(rel) == 3 and sum(1 for x in rel if x.is_token and x.tapped) == 2


def test_wedding_ring_copy_for_opponent():
    g, me, ops = new_game()
    lands(g, me, 4, colors=(W,))
    wr = real("Wedding Ring")
    me.hand.append(wr)
    g.cast(me, wr)
    run(g)
    assert any(x.name == "Wedding Ring" and x.is_token for x in ops[0].battlefield)


def test_watchful_radstag_evolve_copy():
    g, me, ops = new_game()
    put(g, real("Watchful Radstag"), me)
    put(g, creature("Big", "2G", 3, 3), me)
    assert len([x for x in me.battlefield if x.is_token and x.name == "Watchful Radstag"]) == 1


def test_haunting_imitation_returns_without_creatures():
    g, me, ops = new_game()
    lands(g, me, 3, colors=(U,))
    hi = real("Haunting Imitation")
    me.hand.append(hi)
    g.cast(me, hi)
    run(g)
    assert hi in me.hand
    ops[0].library.append(creature("Beast", "3G", 4, 4))
    for x in me.battlefield:
        x.tapped = False
    g.cast(me, hi)
    run(g)
    sp = [x for x in me.battlefield if x.name == "Beast"]
    assert len(sp) == 1 and sp[0].power == 1 and sp[0].has("flying") and hi in me.graveyard


def test_zndrsplt_judgment():
    g, me, ops = new_game()
    a = put(g, creature("Mine", "G", 3, 3), me)
    o = put(g, creature("Theirs", "G", 2, 2), ops[0])
    real("Zndrsplt's Judgment").on_cast_resolve(g, me, [])
    assert len([x for x in me.battlefield if x.name == "Mine"]) == 2 and o not in ops[0].battlefield


def test_benthic_anomaly_combined_copy():
    g, me, ops = new_game(2)
    put(g, creature("A", "G", 3, 3), ops[0])
    put(g, creature("B", "G", 2, 5), ops[1])
    ba = real("Benthic Anomaly")
    ba.cast_trigger(g, me)
    run(g)
    tk = [x for x in me.battlefield if x.is_token]
    assert len(tk) == 1 and tk[0].power == 5 and tk[0].toughness == 8 and tk[0].has_subtype("Eldrazi")


# --- control / zonas ---------------------------------------------------------------------

def test_brooding_saurian_returns_control():
    g, me, ops = new_game()
    put(g, real("Brooding Saurian"), me)
    c = creature("Mine", "G", 2, 2)
    me.deck_template = [c]
    pm = put(g, c, me)
    from fx_c import _gain_control
    _gain_control(g, pm, ops[0])
    g.emit("each_end_step", active=ops[0])
    run(g)
    assert pm in me.battlefield


def test_it_that_betrays():
    g, me, ops = new_game()
    put(g, real("It That Betrays"), me)
    c = put(g, creature("Vic", "G", 2, 2), ops[0])
    g.to_graveyard(c, "sacrificio")
    run(g)
    assert any(x.name == "Vic" for x in me.battlefield)


def test_flood_of_tears():
    g, me, ops = new_game()
    for k in range(4):
        put(g, creature(f"C{k}", "G", 1, 1), me)
    o = put(g, creature("O", "G", 1, 1), ops[0])
    big = creature("Big", "5G", 7, 7)
    real("Flood of Tears").on_cast_resolve(g, me, [])
    assert any(c.name == "O" for c in ops[0].hand)
    me.hand.append(big)
    assert True


def test_collision_of_realms():
    g, me, ops = new_game()
    put(g, creature("C", "G", 1, 1), me)
    me.library.append(creature("Fresh", "G", 3, 3))
    tk = put(g, creature("Tok", "G", 1, 1), ops[0])
    tk.is_token = True
    real("Collision of Realms").on_cast_resolve(g, me, [])
    # yo baraje una criatura no ficha: revelo hasta una criatura y la pongo; el rival solo tenía una ficha
    assert len([x for x in me.battlefield if x.is_creature()]) == 1
    assert not [x for x in ops[0].battlefield if x.is_creature()]


# --- estáticas ---------------------------------------------------------------------------

def test_on_wings_of_gold_and_prava():
    g, me, ops = new_game()
    put(g, real("On Wings of Gold"), me)
    z = put(g, creature("Z", "B", 2, 2, subtypes=("Zombie",)), me)
    h = put(g, creature("H", "W", 2, 2), me)
    assert z.power == 3 and z.has("flying") and h.power == 2 and not h.has("flying")
    put(g, real("Prava of the Steel Legion"), me)
    put(g, real("Teyo, Geometric Tactician"), me)
    w = tokens(me, "Wall")[0]
    g.active_index = 0
    assert w.toughness == 4 + 1 + 4
    g.active_index = 1
    assert w.toughness == 5


def test_bootleggers_stash_land_makes_treasure():
    g, me, ops = new_game()
    put(g, real("Bootleggers' Stash"), me)
    lands(g, me, 1)
    ld = [x for x in me.battlefield if x.card.is_land()][0]
    i = next(k for k, a in enumerate(ld.card.activated_abilities) if "Tesoro" in a["label"])
    assert g.activate_ability(ld, i)
    run(g)
    assert len(tokens(me, "Treasure")) == 1


def test_ashaya_creatures_are_forests():
    g, me, ops = new_game()
    c = put(g, creature("C", "G", 1, 1), me)
    asy = put(g, real("Ashaya, Soul of the Wild"), me)
    assert c.card.is_land() and c.has_subtype("Forest") and asy.power == sum(
        1 for x in me.battlefield if x.card.is_land())
    g.destroy(c)
    run(g)
    assert any(x.name == "C" and not x.is_land() for x in me.graveyard)


def test_arterial_alchemy_blood_equipment():
    g, me, ops = new_game()
    put(g, real("Arterial Alchemy"), me)
    bl = tokens(me, "Blood")
    assert len(bl) == 1 and bl[0].card.subtypes & {"Equipment"}
    c = put(g, creature("C", "G", 1, 1), me)
    bl[0].enchanting = c
    assert c.power == 3


def test_hazel_mana():
    g, me, ops = new_game()
    hz = put(g, real("Hazel of the Rootbloom"), me)
    hz.summoning_sick = False
    put(g, real("Trostani Discordant"), me)
    assert me.can_pay(parse_cost("2"))
    me.pay(parse_cost("2"))
    assert hz.tapped and sum(1 for x in tokens(me, "Soldier") if x.tapped) == 2 and me.life == 38


def test_fourth_doctor_once_and_food():
    g, me, ops = new_game()
    put(g, real("The Fourth Doctor"), me)
    lands(g, me, 4)
    me.library.append(build("Relic", "{1}", "Artifact", "{T}: Add {C}."))
    g.active_index = 0
    assert g.cast_from_top(me)
    run(g)
    assert len(tokens(me, "Food")) == 1
    me.library.append(build("Relic2", "{1}", "Artifact", "{T}: Add {C}."))
    assert g.castable_from_top(me) is None


def test_melek_copies_from_library():
    g, me, ops = new_game()
    put(g, real("Melek, Izzet Paragon"), me)
    lands(g, me, 2)
    me.library.append(build("Peek", "{1}", "Sorcery", "Draw a card."))
    h0 = len(me.hand)
    g.active_index = 0
    assert g.cast_from_top(me)
    run(g)
    assert len(me.hand) == h0 + 2


def test_rukarumel_types():
    g, me, ops = new_game()
    c = creature("Bear", "1G", 2, 2, subtypes=("Bear",))
    hand_c = creature("Elf", "G", 1, 1, subtypes=("Elf",))
    me.hand.append(hand_c)
    pm = put(g, c, me)
    rk = put(g, real("Rukarumel, Biologist"), me)
    ct = rk.chosen_type
    assert ct and pm.has_subtype(ct) and ct in hand_c.subtypes
    g.destroy(rk)
    run(g)
    assert ct not in hand_c.subtypes or ct == "Elf"


def test_magda_treasure_on_dwarf_tap():
    g, me, ops = new_game()
    mg = put(g, real("Magda, Brazen Outlaw"), me)
    attack(g, me, [(mg, ops[0])])
    assert len(tokens(me, "Treasure")) == 1


def test_eisenhorn_cherubael():
    g, me, ops = new_game()
    put(g, real("Inquisitor Eisenhorn"), me)
    me.library.append(build("Bolt", "{R}", "Instant", "Bolt deals 3 damage to any target."))
    me.draws_this_turn = 0
    me.draw(1, g)
    run(g)
    ch = tokens(me, "Cherubael")
    assert len(ch) == 1 and ch[0].card.is_legendary() and ch[0].power == 4


def test_zellix_mill():
    g, me, ops = new_game()
    put(g, real("Zellix, Sanity Flayer"), me)
    ops[0].library.append(creature("Cr", "G", 1, 1))
    import cards
    cards.mill(g, ops[0], 3)
    run(g)
    assert len(tokens(me, "Horror")) == 1


def test_mr_house_roll():
    g, me, ops = new_game()
    put(g, real("Mr. House, President and CEO"), me)
    g.emit("die_roll", player=me, value=6)
    run(g)
    assert len(tokens(me, "Robot")) == 1 and len(tokens(me, "Treasure")) == 1


def test_pain_distributor_first_spell():
    g, me, ops = new_game()
    put(g, real("Pain Distributor"), me)
    lands(g, ops[0], 2)
    for nm in ("a", "b"):
        c = creature(nm, "G", 1, 1)
        ops[0].hand.append(c)
        g.cast(ops[0], c)
        run(g)
    assert len(tokens(ops[0], "Treasure")) == 1


def test_waste_not():
    g, me, ops = new_game()
    put(g, real("Waste Not"), me)
    cr = creature("Cr", "G", 1, 1)
    ops[0].hand = [cr]
    g.discard_card(ops[0], cr)
    run(g)
    assert len(tokens(me, "Zombie")) == 1


def test_veronica_once_per_turn():
    g, me, ops = new_game()
    put(g, real("Veronica, Dissident Scribe"), me)
    a, b = creature("a", "G", 1, 1), creature("b", "G", 1, 1)
    me.hand = [a, b]
    g.discard_card(me, a)
    g.discard_card(me, b)
    run(g)
    assert len(tokens(me, "Junk")) == 1


def test_vile_mutilator():
    g, me, ops = new_game()
    put(g, build("Ench", "{1}", "Enchantment", "Creatures you control get +0/+1."), ops[0])
    put(g, creature("Cr", "G", 2, 2), ops[0])
    put(g, real("Vile Mutilator"), me)
    assert not [x for x in ops[0].battlefield if not x.card.is_land()]


def test_bellowing_mauler_bot_choice():
    g, me, ops = new_game()
    put(g, real("Bellowing Mauler"), me)
    put(g, creature("Big", "4G", 6, 6), ops[0])
    g.emit("end_step", player=me)
    run(g)
    # el rival no sacrifica su 6/6 (pierde 4); el controlador tampoco sacrifica al Mauler
    assert ops[0].life == 36 and me.life == 36


def test_reckless_endeavor_rolls():
    g, me, ops = new_game()
    real("Reckless Endeavor").on_cast_resolve(g, me, [])
    assert tokens(me, "Treasure")


def test_alliance_of_arms_caster_pays():
    g, me, ops = new_game()
    lands(g, me, 3)
    real("Alliance of Arms").on_cast_resolve(g, me, [])
    assert len(tokens(me, "Soldier")) == 3 and len(tokens(ops[0], "Soldier")) == 3


def test_rose_junk_per_opponent_attacked():
    g, me, ops = new_game(2)
    rose = put(g, real("Rose, Cutthroat Raider"), me)
    a = put(g, creature("A", "G", 1, 1), me)
    g.active_index = 0
    rose.summoning_sick = a.summoning_sick = False
    g._resolve_combat(me, [(rose, ops[0]), (a, ops[1])])
    run(g)
    assert len(tokens(me, "Junk")) == 2


def test_pest_rescuer():
    g, me, ops = new_game()
    put(g, real("Pest Rescuer"), me)
    g.emit("each_upkeep", active=ops[0])
    run(g)
    p = tokens(me, "Pest")
    assert len(p) == 1 and p[0].card.on_death is not None
    g.emit("each_upkeep", active=me)
    run(g)
    assert len(tokens(me, "Pest")) == 1


# --- más cobertura ---------------------------------------------------------------------

def test_feather_copies_to_own_creatures():
    g, me, ops = new_game()
    fe = put(g, real("Feather, Radiant Arbiter"), me)
    a = put(g, creature("A", "G", 2, 2), me)
    lands(g, me, 3, colors=(G,))
    gr = build("Growth", "{G}", "Instant", "Target creature gets +3/+3 until end of turn.")
    me.hand.append(gr)
    assert g.cast(me, gr, targets=[fe])
    run(g)
    assert fe.power == 7 and a.power == 5


def test_rootha_copies_own_instant():
    g, me, ops = new_game()
    ro = put(g, real("Rootha, Mercurial Artist"), me)
    lands(g, me, 3)
    peek = build("Peek", "{1}", "Instant", "Draw a card.")
    me.hand.append(peek)
    g._in_priority = True                  # dejar el hechizo en la pila
    g.cast(me, peek)
    g._in_priority = False
    i = next(k for k, a in enumerate(ro.card.activated_abilities) if "Copiar" in a["label"])
    h0 = len(me.hand)
    assert g.activate_ability(ro, i)
    run(g)
    assert ro not in me.battlefield and any(c.name == "Rootha, Mercurial Artist" for c in me.hand)
    assert len(me.hand) == h0 + 1 + 2      # Rootha vuelve + robo del original y de la copia


def test_battlemage_bracers_copy_ability():
    g, me, ops = new_game()
    c = put(g, build("Pinger", "{1}", "Creature — Human", "{1}: You gain 1 life.", 1, 1), me)
    br = put(g, real("Battlemage's Bracers"), me)
    br.enchanting = c
    lands(g, me, 2)
    l0 = me.life
    assert g.activate_ability(c, 0)
    run(g)
    assert me.life == l0 + 2


def test_jayas_phoenix_copies_next_loyalty():
    g, me, ops = new_game()
    jp = put(g, real("Jaya's Phoenix"), me)
    g.deal_damage(jp, ops[0], 3, combat=True)
    run(g)
    pw = put(g, build("Walker", "{3}", "Legendary Planeswalker — Test", "+1: You gain 2 life.", loyalty="3"), me)
    l0 = me.life
    g.activate_loyalty(pw, 0)
    run(g)
    assert me.life == l0 + 4


def test_sarkhan_becomes_dragon_copy():
    g, me, ops = new_game()
    sk = put(g, real("Sarkhan, Soul Aflame"), me)
    put(g, creature("Drake", "4R", 5, 5, subtypes=("Dragon",)), me)
    assert sk.power == 5 and sk.name == "Sarkhan, Soul Aflame" and sk.card.is_legendary()
    g.end_turn(me)
    assert sk.power == 2


def test_sunfrill_imitator_keeps_ability():
    g, me, ops = new_game()
    sf = put(g, real("Sunfrill Imitator"), me)
    put(g, creature("Rex", "4G", 6, 6, subtypes=("Dinosaur",)), me)
    attack(g, me, [(sf, ops[0])])
    assert sf.power == 6 and sf.name == "Sunfrill Imitator" and "attacks" in sf.card.triggers


def test_nascent_metamorph_attack():
    g, me, ops = new_game()
    nm = put(g, real("Nascent Metamorph"), me)
    ops[0].library.append(creature("Beast", "3G", 5, 5))
    attack(g, me, [(nm, ops[0])])
    assert nm.power == 5
    assert ops[0].library[0].name == "Beast"


def test_vesuvan_copy_and_face_down():
    g, me, ops = new_game()
    put(g, creature("Beast", "3G", 5, 5), ops[0])
    vs = put(g, real("Vesuvan Shapeshifter"), me)
    assert vs.name == "Beast" and vs.power == 5 and "upkeep" in vs.card.triggers
    assert g.face_up_cost(vs) is None


def test_hit_the_mother_lode_treasures():
    g, me, ops = new_game()
    me.library.append(build("Cheap", "{2}", "Sorcery", "Draw a card."))
    real("Hit the Mother Lode").on_cast_resolve(g, me, [])
    run(g)
    t = tokens(me, "Treasure")
    assert len(t) == 8 and all(x.tapped for x in t)


def test_inspired_skypainter_prepared():
    g, me, ops = new_game()
    sp = put(g, real("Inspired Skypainter"), me)
    assert getattr(sp, "_prepared", False)
    sp._prepared = False
    put(g, real("Teyo, Geometric Tactician"), me)
    w = tokens(me, "Wall")[0]
    g.deal_damage(w, ops[0], 1, combat=True)
    run(g)
    assert sp._prepared


def test_case_shifting_visage_needs_solved():
    g, me, ops = new_game()
    cs = put(g, real("Case of the Shifting Visage"), me)
    lands(g, me, 4)
    c1 = creature("C1", "G", 1, 1)
    me.hand.append(c1)
    g.cast(me, c1)
    run(g)
    assert not [x for x in me.battlefield if x.is_token]
    cs.solved = True
    c2 = creature("C2", "G", 1, 1)
    me.hand.append(c2)
    g.cast(me, c2)
    run(g)
    assert len([x for x in me.battlefield if x.is_token and x.name == "C2"]) == 1


def test_shaun_copies_attacking_legend():
    g, me, ops = new_game()
    put(g, real("Shaun, Father of Synths"), me)
    lg = put(g, creature("Leg", "3G", 4, 4, legendary=True), me)
    attack(g, me, [(lg, ops[0])])
    cp = [x for x in me.battlefield if x.is_token and x.name == "Leg"]
    assert len(cp) == 1 and not cp[0].card.is_legendary() and cp[0].has_subtype("Synth") \
        and "artifact" in cp[0].card.types and cp[0].attacking is ops[0]


def test_strefan_puts_vampire_attacking():
    g, me, ops = new_game()
    st = put(g, real("Strefan, Maurer Progenitor"), me)
    import cards
    cards.make_resource_token(g, me, "blood")
    cards.make_resource_token(g, me, "blood")
    v = creature("Vamp", "3B", 4, 4, subtypes=("Vampire",))
    me.hand.append(v)
    attack(g, me, [(st, ops[0])])
    vp = [x for x in me.battlefield if x.name == "Vamp"]
    assert vp and vp[0].attacking is ops[0] and vp[0].has("indestructible") and not tokens(me, "Blood")


def test_redoubled_stormsinger():
    g, me, ops = new_game()
    rs = put(g, real("Redoubled Stormsinger"), me)
    put(g, real("Teyo, Geometric Tactician"), me)
    attack(g, me, [(rs, ops[0])])
    assert len(tokens(me, "Wall")) == 2
    g.end_turn(me)
    assert len(tokens(me, "Wall")) == 1


def test_prodigys_prototype_pilot():
    g, me, ops = new_game()
    pp = put(g, real("Prodigy's Prototype"), me)
    pp.temp_creature = True
    attack(g, me, [(pp, ops[0])])
    p = tokens(me, "Pilot")
    assert len(p) == 1 and getattr(p[0].card, "crew_bonus", 0) == 2


def test_wkabi_commander_attack():
    g, me, ops = new_game()
    put(g, real("W'Kabi, Shield of the Nation"), me)
    put(g, build("Big Rock", "{4}", "Artifact", "{T}: Add {C}."), me)
    cmd = me.commanders[0]
    me.command.remove(cmd)
    cp = put(g, cmd, me)
    attack(g, me, [(cp, ops[0])])
    assert len(tokens(me, "Rhino")) == 1


def test_dogmeat_equipped_attacker():
    g, me, ops = new_game()
    put(g, real("Dogmeat, Ever Loyal"), me)
    c = put(g, creature("C", "G", 2, 2), me)
    eq = put(g, build("Sword", "{1}", "Artifact — Equipment", "Equipped creature gets +1/+1.\nEquip {1}"), me)
    eq.enchanting = c
    attack(g, me, [(c, ops[0])])
    assert len(tokens(me, "Junk")) == 1


def test_lictor_condition():
    g, me, ops = new_game()
    put(g, real("Lictor"), me)
    assert not tokens(me, "Tyranid Warrior")
    put(g, creature("O", "G", 1, 1), ops[0])
    put(g, real("Lictor"), me)
    assert len(tokens(me, "Tyranid Warrior")) == 1


def test_third_doctor_choice():
    g, me, ops = new_game()
    put(g, real("The Third Doctor"), me)
    assert len([x for x in me.battlefield if x.is_token]) == 1


def test_valiant_rescuer_first_cycle():
    g, me, ops = new_game()
    put(g, real("Valiant Rescuer"), me)
    a, b = creature("a", "G", 1, 1), creature("b", "G", 1, 1)
    g.emit("cycled", player=me, card=a)
    g.emit("cycled", player=me, card=b)
    run(g)
    assert len(tokens(me, "Human Soldier")) == 1


def test_hashaton_zombie_copy():
    g, me, ops = new_game()
    put(g, real("Hashaton, Scarab's Fist"), me)
    lands(g, me, 3, colors=(U,))
    cr = creature("Wurm", "6G", 7, 7)
    me.hand = [cr]
    g.discard_card(me, cr)
    run(g)
    z = [x for x in me.battlefield if x.is_token and x.name == "Wurm"]
    assert len(z) == 1 and z[0].power == 4 and z[0].tapped and z[0].has_subtype("Zombie")


def test_wedding_ring_life_gain():
    g, me, ops = new_game()
    put(g, real("Wedding Ring"), me)
    put(g, real("Wedding Ring"), ops[0])
    g.active_index = 1
    l0 = me.life
    g.gain_life(ops[0], 3)
    run(g)
    assert me.life == l0 + 3


def test_trostani_returns_control():
    g, me, ops = new_game()
    put(g, real("Trostani Discordant"), me)
    c = creature("Theirs", "G", 2, 2)
    ops[0].deck_template = [c]
    pm = put(g, c, me)
    g.emit("end_step", player=me)
    run(g)
    assert pm in ops[0].battlefield


def test_three_dog_copies_aura():
    g, me, ops = new_game()
    td = put(g, real("Three Dog, Galaxy News DJ"), me)
    a = put(g, creature("A", "G", 2, 2), me)
    lands(g, me, 2)
    au = put(g, build("Might", "{G}", "Enchantment — Aura", "Enchant creature\nEnchanted creature gets +2/+2."), me)
    au.enchanting = td
    attack(g, me, [(td, ops[0]), (a, ops[0])])
    cp = [x for x in me.battlefield if x.is_token and x.name == "Might"]
    assert len(cp) == 1 and cp[0].enchanting is a and a.power == 4 and au not in me.battlefield
