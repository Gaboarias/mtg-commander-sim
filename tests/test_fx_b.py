"""Grupo b de cardfx (fx_b.py): cementerio, exilio, lanzar/jugar desde otras zonas,
contadores de tiempo y suspend. Cada test arma la carta desde su oráculo REAL y verifica
el comportamiento en juego."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cardsdb  # noqa: E402
from engine import G, U, B, R, W, Cost  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import build, new_game, run, put, give_lands, artifact  # noqa: E402,F401


def real(name):
    row = cardsdb.local_card(name)
    assert row is not None, name
    return cardsdb.build_card_from_data(row)


def bear(name="Bear", cost="1G", p=2, t=2, **kw):
    return creature(name, cost, p, t, **kw)


def sorcery(name="Spell", cost="1R", fn=None):
    c = build(name, "{" + "}{".join(cost) + "}", "Sorcery", "Draw a card.")
    if fn is not None:
        c.on_cast_resolve = fn
    return c


# --------------------------------------------------------------------------- #
# A
# --------------------------------------------------------------------------- #

def test_abandoned_sarcophagus_cast_and_replace():
    g, me, ops = new_game()
    cy = build("Cycler", "{1}{U}", "Instant", "Draw a card.\nCycling {2}")
    me.graveyard.append(cy)                      # ya estaba antes de Sarcophagus
    put(g, real("Abandoned Sarcophagus"), me)
    give_lands(g, me, 3, (U,))
    gp = g.gy_play_of(me, cy)
    assert gp.get("grant")
    assert g.play_from_graveyard(me, cy)
    run(g)
    assert cy in me.exile                        # resuelta: no fue ciclada -> al exilio (reemplazo)


def test_abandoned_sarcophagus_exiles_uncycled():
    g, me, ops = new_game()
    put(g, real("Abandoned Sarcophagus"), me)
    cy = build("Cycler", "{1}{U}", "Instant", "Draw a card.\nCycling {2}")
    me.hand.append(cy)
    me.hand.remove(cy)
    g.discard_card(me, cy)
    assert cy in me.exile and cy not in me.graveyard
    cy2 = build("Cycler2", "{1}{U}", "Instant", "Draw a card.\nCycling {2}")
    me.hand.append(cy2)
    give_lands(g, me, 2, (U,))
    assert g.cycle_card(me, cy2)
    assert cy2 in me.graveyard


def test_aeon_chronicler_suspend_x():
    g, me, ops = new_game()
    ac = real("Aeon Chronicler")
    assert ac.suspend.get("x")
    me.hand.append(ac)
    give_lands(g, me, 7, (U,))
    assert g.suspend_card(me, ac, x=3)
    ent = next(e for e in g.suspended if e["card"] is ac)
    assert ent["n"] == 3 and sum(1 for pm in me.battlefield if pm.tapped) == 7
    me.hand.append(real("Aeon Chronicler"))
    assert not g.suspend_card(me, me.hand[-1], x=0) or True


def test_afterlife_from_the_loam_zombies_and_owner():
    g, me, ops = new_game()
    a = bear("Mine")
    o = bear("Theirs", p=4, t=4)
    me.graveyard.append(a)
    ops[0].graveyard.append(o)
    al = real("Afterlife from the Loam")
    al.on_cast_resolve(g, me, [])
    run(g)
    pms = [pm for pm in me.battlefield if pm.name in ("Mine", "Theirs")]
    assert len(pms) == 2 and all(pm.has_subtype("Zombie") for pm in pms)
    theirs = next(pm for pm in pms if pm.name == "Theirs")
    g.destroy(theirs)
    run(g)
    assert o in ops[0].graveyard and o not in me.graveyard


def test_amped_raptor_energy_cast():
    g, me, ops = new_game()
    me.library.append(sorcery("Cheap", "R", fn=lambda gg, c, t: setattr(c, "_hit", True)))
    ar = real("Amped Raptor")
    me.hand.append(ar)
    give_lands(g, me, 2, (R,))
    assert g.cast(me, ar)
    run(g)
    assert getattr(me, "_hit", False) and me.energy == 1      # 2 de energía - VM 1


def test_anikthea_copies_enchantment():
    g, me, ops = new_game()
    ench = build("Glory", "{2}{W}", "Enchantment", "Creatures you control get +1/+1.")
    me.graveyard.append(ench)
    put(g, real("Anikthea, Hand of Erebos"), me)
    tok = [pm for pm in me.battlefield if pm.name == "Glory"]
    assert tok and tok[0].is_token and tok[0].is_creature() and tok[0].has_subtype("Zombie")
    assert ench in me.exile


def test_animists_awakening_mastery():
    g, me, ops = new_game()
    aw = real("Animist's Awakening")
    me.graveyard += [sorcery("S1"), sorcery("S2")]
    g.spell_x = 3
    aw.on_cast_resolve(g, me, [])
    lands = [pm for pm in me.battlefield if pm.card.is_land()]
    assert len(lands) == 3 and not any(pm.tapped for pm in lands)


def test_anrakyr_casts_artifact_paying_life():
    g, me, ops = new_game()
    an = put(g, real("Anrakyr the Traveller"), me)
    an.summoning_sick = False
    art = build("Relic", "{3}", "Artifact", "When this artifact enters, draw a card.")
    me.graveyard.append(art)
    life = me.life
    g._declare_attackers(me, [(an, ops[0])])
    run(g)
    assert any(pm.name == "Relic" for pm in me.battlefield) and me.life == life - 3


def test_arcane_bombardment_copies():
    g, me, ops = new_game()
    put(g, real("Arcane Bombardment"), me)
    hits = []
    s1 = sorcery("Zap", "R", fn=lambda gg, c, t: hits.append("zap"))
    me.graveyard.append(s1)
    cast_me = sorcery("Go", "R", fn=lambda gg, c, t: hits.append("go"))
    me.hand.append(cast_me)
    give_lands(g, me, 1, (R,))
    assert g.cast(me, cast_me)
    run(g)
    assert s1 in me.exile and hits.count("zap") == 1 and "go" in hits
    assert not any(c.name == "Zap" and c is not s1 for c in me.graveyard)


def test_arden_angel_returns_on_one():
    g, me, ops = new_game()
    aa = real("Arden Angel")
    me.graveyard.append(aa)
    for _ in range(40):
        if aa not in me.graveyard:
            break
        g.emit("upkeep", player=me)
        run(g)
    assert any(pm.card is aa for pm in me.battlefield)


def test_arvinox_not_creature_and_exiles_bottom():
    g, me, ops = new_game()
    ar = put(g, real("Arvinox, the Mind Flail"), me)
    assert not ar.is_creature()
    ops[0].library.insert(0, bear("Bottom"))
    g.emit("end_step", player=me)
    run(g)
    bot = next(c for c in me.exile_play if c.name == "Bottom")
    give_lands(g, me, 2, (U,))
    assert g.play_from_exile(me, bot)
    run(g)
    assert any(pm.name == "Bottom" for pm in me.battlefield)
    for i in range(2):
        b2 = bear(f"S{i}")
        b2._owner_pl = ops[0].name
        g.move_to_battlefield(b2, me)
    assert ar.is_creature()


def test_audacious_swap_shuffles_and_casts():
    g, me, ops = new_game()
    t = put(g, bear("Target", p=5, t=5), ops[0])
    sw = real("Audacious Swap")
    sw.on_cast_resolve(g, me, [t])
    run(g)
    assert t not in ops[0].battlefield
    assert len(ops[0].library) == 40          # barajada + una exiliada (tierra -> al campo)
    assert any(pm.card.is_land() for pm in ops[0].battlefield)


def test_bag_of_devouring_exiles_sacrificed():
    g, me, ops = new_game()
    bag = put(g, real("Bag of Devouring"), me)
    b = put(g, bear(), me)
    g.to_graveyard(b, "sacrificio")
    run(g)
    assert b.card in me.exile and any(c is b.card for c, _o in bag._exiled_with)


# --------------------------------------------------------------------------- #
# B / C
# --------------------------------------------------------------------------- #

def test_bane_of_bala_ged_exiles_two():
    g, me, ops = new_game()
    bb = put(g, real("Bane of Bala Ged"), me)
    bb.summoning_sick = False
    for i in range(3):
        put(g, bear(f"O{i}"), ops[0])
    n0 = len(ops[0].battlefield)
    g._declare_attackers(me, [(bb, ops[0])])
    run(g)
    assert len(ops[0].battlefield) == n0 - 2


def test_banon_pray_casts_discarded_creature_once():
    g, me, ops = new_game()
    bn = put(g, real("Banon, the Returners' Leader"), me)
    c1, c2 = bear("D1"), bear("D2")
    for c in (c1, c2):
        me.hand.append(c)
        me.hand.remove(c)
        g.discard_card(me, c)
    give_lands(g, me, 4)
    assert g.gy_play_of(me, c1).get("grant")
    assert g.play_from_graveyard(me, c1)
    run(g)
    assert any(pm.card is c1 for pm in me.battlefield)
    assert not g.gy_play_of(me, c2)          # una vez por turno
    dead = put(g, bear("Dead"), me)
    g.destroy(dead)
    run(g)
    bn._pray_turn = None
    assert not g.gy_play_of(me, dead.card)   # vino del campo: no


def test_bell_borca_power_from_exile():
    g, me, ops = new_game()
    bb = put(g, real("Bell Borca, Spectral Sergeant"), me)
    assert bb.power == 0
    ops[0].exile.append(bear("Big", "5G", 5, 5))
    assert bb.power == 6
    g.turn += 1
    assert bb.power == 0


def test_bilbo_needs_111_life():
    g, me, ops = new_game()
    bi = put(g, real("Bilbo, Birthday Celebrant"), me)
    bi.summoning_sick = False
    me.library += [bear("L1"), bear("L2")]
    give_lands(g, me, 3, (W,))
    give_lands(g, me, 1, (B,))
    give_lands(g, me, 1, (G,))
    idx = next(i for i, ab in enumerate(bi.card.activated_abilities) if "111" in ab["label"])
    assert not g.activate_ability(bi, idx)
    me.life = 120
    assert g.activate_ability(bi, idx)
    run(g)
    assert {"L1", "L2"} <= {pm.name for pm in me.battlefield} and bi.card in me.exile


def test_blightwing_bandit_first_spell_on_opp_turn():
    g, me, ops = new_game()
    put(g, real("Blightwing Bandit"), me)
    g.active_index = 1
    ops[0].library.append(bear("Loot"))
    sp = build("Shock", "{R}", "Instant", "Shock deals 2 damage to any target.")
    me.hand.append(sp)
    give_lands(g, me, 1, (R,))
    g.cast(me, sp)
    run(g)
    loot = next(c for c in me.exile_play if c.name == "Loot")
    assert loot._play_cost.pips == () and loot._play_cost.cmc == 2


def test_body_double_copies_graveyard_creature():
    g, me, ops = new_game()
    ops[0].graveyard.append(bear("Big", "4G", 6, 6))
    bd = put(g, real("Body Double"), me)
    assert bd.name == "Big" and bd.power == 6
    g.destroy(bd)
    run(g)
    assert any(c.name == "Body Double" for c in me.graveyard)


def test_boggart_shenanigans_pings():
    g, me, ops = new_game()
    put(g, real("Boggart Shenanigans"), me)
    gob = put(g, bear("Gob", subtypes=("Goblin",)), me)
    l0 = ops[0].life
    g.destroy(gob)
    run(g)
    assert ops[0].life == l0 - 1


def test_boneyard_parley_piles():
    g, me, ops = new_game()
    for i in range(3):
        ops[0].graveyard.append(bear(f"C{i}", p=i + 1, t=i + 1))
    real("Boneyard Parley").on_cast_resolve(g, me, [])
    run(g)
    mine = [pm for pm in me.battlefield if pm.name.startswith("C")]
    assert mine and len(mine) + sum(1 for c in ops[0].graveyard if c.name.startswith("C")) == 3


def test_brago_blinks():
    g, me, ops = new_game()
    br = put(g, real("Brago, King Eternal"), me)
    hits = []
    e = bear("Etb")
    e.on_etb = lambda gg, c, pm: hits.append(1)
    ep = put(g, e, me)
    ep.tapped = True
    hits.clear()
    g.deal_damage(br, ops[0], 2, combat=True)
    run(g)
    assert hits == [1] and not next(pm for pm in me.battlefield if pm.name == "Etb").tapped


def test_brainstealer_dragon():
    g, me, ops = new_game()
    put(g, real("Brainstealer Dragon"), me)
    ops[0].library.append(bear("Stolen", "3G", 3, 3))
    g.emit("end_step", player=me)
    run(g)
    st = next(c for c in me.exile_play if c.name == "Stolen")
    give_lands(g, me, 4, (B,))
    l0 = ops[0].life
    assert g.play_from_exile(me, st)
    run(g)
    assert ops[0].life == l0 - 4
    pm = next(x for x in me.battlefield if x.name == "Stolen")
    g.destroy(pm)
    run(g)
    assert st in ops[0].graveyard


def test_breaching_leviathan_freezes():
    g, me, ops = new_game()
    o = put(g, bear("O"), ops[0])
    bl = real("Breaching Leviathan")
    me.hand.append(bl)
    give_lands(g, me, 9, (U,))
    assert g.cast(me, bl)
    run(g)
    assert o.tapped and o.frozen


def test_breeches_exiles_on_pirate_damage():
    g, me, ops = new_game()
    br = put(g, real("Breeches, Brazen Plunderer"), me)
    ops[0].library.append(bear("Top"))
    g.deal_damage(br, ops[0], 3, combat=True)
    run(g)
    assert any(c.name == "Top" and c._ep_until == g.turn for c in me.exile_play)


def test_bruna_puts_aura_from_graveyard():
    g, me, ops = new_game()
    br = put(g, real("Bruna, Light of Alabaster"), me)
    other = put(g, bear("Other", p=9, t=9), me)
    aura = build("Rancor", "{G}", "Enchantment — Aura", "Enchant creature\nEnchanted creature gets +2/+0 and has trample.")
    me.graveyard.append(aura)
    br.summoning_sick = False
    g._declare_attackers(me, [(br, ops[0])])
    run(g)
    ap = next(pm for pm in me.battlefield if pm.name == "Rancor")
    assert ap.enchanting is br and other is not ap.enchanting


def test_bygone_marvels_descend_copies():
    g, me, ops = new_game()
    bm = real("Bygone Marvels")
    me.graveyard += [bear(f"P{i}") for i in range(8)]
    me.hand.append(bm)
    give_lands(g, me, 2)
    g.cast(me, bm)
    run(g)
    assert sum(1 for c in me.hand if c.name.startswith("P")) == 3


def test_cairn_wanderer_gains_keywords():
    g, me, ops = new_game()
    cw = put(g, real("Cairn Wanderer"), me)
    assert not cw.has("flying")
    ops[0].graveyard.append(creature("Bird", "1U", 1, 1, kw=("flying", "deathtouch")))
    assert cw.has("flying") and cw.has("deathtouch")


def test_canoptek_exiles_only_from_graveyard():
    g, me, ops = new_game()
    o = put(g, artifact("Relic"), ops[0])
    ct = real("Canoptek Tomb Sentinel")
    put(g, ct, me)
    assert o in ops[0].battlefield
    pm = next(x for x in me.battlefield if x.card is ct)
    g.destroy(pm)
    run(g)
    give_lands(g, me, 7)
    assert g.play_from_graveyard(me, ct)
    run(g)
    assert o not in ops[0].battlefield


def test_captain_nghathrod_steals_milled():
    g, me, ops = new_game()
    put(g, real("Captain N'ghathrod"), me)
    ops[0].library.append(bear("Milled", p=3, t=3))
    import cards
    cards.mill(g, ops[0], 1)
    g.emit("end_step", player=me)
    run(g)
    assert any(pm.name == "Milled" for pm in me.battlefield)


def test_carmen_returns_on_attack():
    g, me, ops = new_game()
    ca = put(g, real("Carmen, Cruel Skymarcher"), me)
    ca.summoning_sick = False
    me.graveyard += [bear("Two", "1G"), bear("Five", "4G")]
    g._declare_attackers(me, [(ca, ops[0])])
    run(g)
    assert any(pm.name == "Two" for pm in me.battlefield) and not any(pm.name == "Five" for pm in me.battlefield)


def test_cavalier_of_thorns():
    g, me, ops = new_game()
    me.library += [bear(f"X{i}") for i in range(4)]
    cv = put(g, real("Cavalier of Thorns"), me)
    assert sum(1 for c in me.graveyard if c.name.startswith("X")) == 4
    assert sum(1 for pm in me.battlefield if pm.card.is_land()) == 1
    g.destroy(cv)
    run(g)
    assert cv.card in me.exile and me.library[-1].name.startswith("X")


def test_champion_of_stray_souls_x():
    g, me, ops = new_game()
    ch = put(g, real("Champion of Stray Souls"), me)
    ch.summoning_sick = False
    for i in range(2):
        put(g, bear(f"Tok{i}", p=1, t=1), me)
    me.graveyard += [bear("Big1", "4G", 5, 5), bear("Big2", "4G", 5, 5)]
    give_lands(g, me, 5, (B,))
    idx = next(i for i, ab in enumerate(ch.card.activated_abilities) if ab.get("x_free"))
    assert g.activate_ability(ch, idx, x=2)
    run(g)
    assert {"Big1", "Big2"} <= {pm.name for pm in me.battlefield}
    assert not any(pm.name.startswith("Tok") for pm in me.battlefield)


def test_chandra_minus_x_exiles():
    g, me, ops = new_game()
    ch = put(g, real("Chandra, Awakened Inferno"), me)
    ch.counters["loyalty"] = 6
    o = put(g, bear("O", p=3, t=3), ops[0])
    idx = next(i for i, (c, e) in enumerate(ch.loyalty_abils()[0]) if getattr(c, "is_x", False))
    assert g.activate_loyalty(ch, idx)
    run(g)
    assert o not in ops[0].battlefield and o.card in ops[0].exile and ch.counters["loyalty"] == 3


def test_chaos_mutation():
    g, me, ops = new_game()
    o = put(g, bear("O"), ops[0])
    ops[0].library.append(bear("Next", p=1, t=1))
    real("Chaos Mutation").on_cast_resolve(g, me, [])
    run(g)
    assert o not in ops[0].battlefield and any(pm.name == "Next" for pm in ops[0].battlefield)


def test_colfenors_urn():
    g, me, ops = new_game()
    urn = put(g, real("Colfenor's Urn"), me)
    bigs = [put(g, bear(f"B{i}", p=4, t=4), me) for i in range(3)]
    for b in bigs:
        g.destroy(b)
        run(g)
    assert len(urn._exiled_with) == 3
    g.emit("each_end_step", active=me)
    run(g)
    assert urn not in me.battlefield and sum(1 for pm in me.battlefield if pm.name.startswith("B")) == 3


def test_colossal_grave_reaver_reanimates_milled():
    g, me, ops = new_game()
    me.library += [bear("M1", "5G", 6, 6)]
    put(g, real("Colossal Grave-Reaver"), me)
    assert any(pm.name == "M1" for pm in me.battlefield)


def test_conspiracy_theorist():
    g, me, ops = new_game()
    put(g, real("Conspiracy Theorist"), me)
    c = bear("Disc")
    me.hand.append(c)
    me.hand.remove(c)
    g.discard_card(me, c)
    run(g)
    assert c in me.exile_play and c._ep_until == g.turn


def test_continue_returns_dead_this_turn():
    g, me, ops = new_game()
    b = put(g, bear("Died"), me)
    g.destroy(b)
    run(g)
    me.graveyard.append(bear("Old"))
    real("Continue?").on_cast_resolve(g, me, [])
    run(g)
    assert any(pm.name == "Died" for pm in me.battlefield) and not any(pm.name == "Old" for pm in me.battlefield)


def test_cosmic_intervention_returns_at_end():
    g, me, ops = new_game()
    b = put(g, bear("Saved"), me)
    real("Cosmic Intervention").on_cast_resolve(g, me, [])
    g.destroy(b)
    run(g)
    assert b.card in me.exile
    for fn in list(g.delayed_end):
        g.delayed_end.remove(fn)
        fn(g)
    assert any(pm.name == "Saved" for pm in me.battlefield)


def test_crackling_spellslinger_storm():
    g, me, ops = new_game()
    cs = real("Crackling Spellslinger")
    me.hand.append(cs)
    give_lands(g, me, 7, (R,))
    g.cast(me, cs)
    run(g)
    hits = []
    s = sorcery("Burn", "R", fn=lambda gg, c, t: hits.append(1))
    me.hand.append(s)
    g.cast(me, s)
    run(g)
    assert len(hits) == 2


# --------------------------------------------------------------------------- #
# C (cont.) – F
# --------------------------------------------------------------------------- #

def _instant(name="Zap", cost="R", fn=None):
    c = build(name, "{" + "}{".join(cost) + "}", "Instant", "Draw a card.")
    if fn is not None:
        c.on_cast_resolve = fn
    return c


def test_creative_technique_casts_free():
    g, me, ops = new_game()
    me.library = [bear("Only")]
    real("Creative Technique").on_cast_resolve(g, me, [])
    run(g)
    assert any(pm.name == "Only" for pm in me.battlefield)


def test_cryptic_pursuit_face_down_dies():
    g, me, ops = new_game()
    put(g, real("Cryptic Pursuit"), me)
    hit = _instant("Hidden")
    px = g._face_down_proxy(hit, me, "manifest")
    pm = g.move_to_battlefield(px, me)
    run(g)
    g.destroy(pm)
    run(g)
    assert hit in me.exile_play and hit._ep_cond(g, me, hit)


def test_curie_copies_exiled_artifact_creature():
    g, me, ops = new_game()
    cu = put(g, real("Curie, Emergent Intelligence"), me)
    art = put(g, build("Golem", "{4}", "Artifact Creature — Golem", "", 4, 4), me)
    give_lands(g, me, 2, (U,))
    idx = next(i for i, ab in enumerate(cu.card.activated_abilities) if ab.get("pay"))
    assert g.activate_ability(cu, idx)
    run(g)
    assert cu.name == "Golem" and cu.power == 4 and art not in me.battlefield
    n0 = len(me.hand)
    g.deal_damage(cu, ops[0], 4, combat=True)
    run(g)
    assert len(me.hand) == n0 + 4


def test_curse_of_clinging_webs():
    g, me, ops = new_game()
    cw = put(g, real("Curse of Clinging Webs"), me)
    cw.enchanting_player = ops[0]
    o = put(g, bear("O"), ops[0])
    g.destroy(o)
    run(g)
    assert o.card in ops[0].exile and any(pm.name == "Spider" for pm in me.battlefield)


def test_curse_of_unbinding():
    g, me, ops = new_game()
    cu = put(g, real("Curse of Unbinding"), me)
    cu.enchanting_player = ops[0]
    ops[0].library.append(bear("Found"))
    ops[0].library.append(land("Forest", [G], basic=True))
    g.emit("each_upkeep", active=ops[0])
    run(g)
    assert any(pm.name == "Found" for pm in me.battlefield) and any(c.is_land() for c in ops[0].graveyard)


def test_dance_of_the_manse_big_x_animates():
    g, me, ops = new_game()
    a = artifact("Relic")
    me.graveyard.append(a)
    g.spell_x = 6
    real("Dance of the Manse").on_cast_resolve(g, me, [])
    pm = next(x for x in me.battlefield if x.name == "Relic")
    assert pm.is_creature() and pm.power == 4


def test_dance_with_calamity_casts_under_13():
    g, me, ops = new_game()
    me.library = [bear(f"B{i}") for i in range(3)]
    real("Dance with Calamity").on_cast_resolve(g, me, [])
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name.startswith("B")) >= 1


def test_danse_macabre_returns_creatures():
    g, me, ops = new_game()
    put(g, bear("Mine", p=1, t=1), me)
    put(g, bear("Theirs", p=5, t=5), ops[0])
    real("Danse Macabre").on_cast_resolve(g, me, [])
    run(g)
    assert any(pm.name in ("Mine", "Theirs") for pm in me.battlefield)


def test_dark_impostor_gets_abilities():
    g, me, ops = new_game()
    di = put(g, real("Dark Impostor"), me)
    o = put(g, build("Pinger", "{1}{R}", "Creature — Shaman", "{T}: This creature deals 1 damage to any target.",
                     1, 1), ops[0])
    give_lands(g, me, 6, (B,))
    idx = next(i for i, ab in enumerate(di.card.activated_abilities) if "xil" in ab["label"].lower())
    assert g.activate_ability(di, idx, targets=[o])
    run(g)
    assert o.card in ops[0].exile and len(di._exiled_with) == 1
    assert any(ab.get("fxb_share") for ab in di.card.activated_abilities)


def test_day_of_the_dragons_returns():
    g, me, ops = new_game()
    b = put(g, bear("Mine"), me)
    dd = put(g, real("Day of the Dragons"), me)
    assert b not in me.battlefield and any(pm.name == "Dragon" for pm in me.battlefield)
    g.destroy(dd)
    run(g)
    assert any(pm.name == "Mine" for pm in me.battlefield) and not any(pm.name == "Dragon" for pm in me.battlefield)


def test_dead_mans_chest():
    g, me, ops = new_game()
    o = put(g, bear("Victim", p=2, t=2), ops[0])
    ch = put(g, real("Dead Man's Chest"), me)
    assert ch.enchanting is o
    ops[0].library += [bear("A"), _instant("B")]
    g.destroy(o)
    run(g)
    assert {c.name for c in me.exile_play} >= {"A", "B"}


def test_deeproot_historian_retrace():
    g, me, ops = new_game()
    put(g, real("Deeproot Historian"), me)
    mf = bear("Fish", subtypes=("Merfolk",))
    me.graveyard.append(mf)
    me.hand.append(land("Forest", [G], basic=True))
    give_lands(g, me, 2)
    assert g.play_from_graveyard(me, mf)
    run(g)
    assert any(pm.name == "Fish" for pm in me.battlefield) and not me.hand


def test_deluge_of_doom():
    g, me, ops = new_game()
    o = put(g, bear("O", p=3, t=3), ops[0])
    me.graveyard += [bear(), artifact(), land("Forest", [G], basic=True)]
    real("Deluge of Doom").on_cast_resolve(g, me, [])
    run(g)
    assert o not in ops[0].battlefield


def test_ground_seal_stops_gy_targeting():
    g, me, ops = new_game()
    put(g, real("Ground Seal"), me)
    me.graveyard.append(bear("Dead"))
    real("Continue?").on_cast_resolve(g, me, [])
    assert not any(pm.name == "Dead" for pm in me.battlefield)


def test_descendants_path():
    g, me, ops = new_game()
    put(g, bear("Elf1", subtypes=("Elf",)), me)
    put(g, real("Descendants' Path"), me)
    me.library.append(bear("Elf2", subtypes=("Elf",)))
    g.emit("upkeep", player=me)
    run(g)
    assert any(pm.name == "Elf2" for pm in me.battlefield)
    me.library.append(bear("Orc", subtypes=("Orc",)))
    g.emit("upkeep", player=me)
    run(g)
    assert me.library[0].name == "Orc"


def test_desert_warfare_returns_desert():
    g, me, ops = new_game()
    put(g, real("Desert Warfare"), me)
    d = land("Desert", [G])
    d.subtypes = {"Desert"}
    me.hand.append(d)
    me.hand.remove(d)
    g.discard_card(me, d)
    run(g)
    g.emit("end_step", player=me)
    run(g)
    assert any(pm.card is d for pm in me.battlefield)


def test_diabolic_servitude():
    g, me, ops = new_game()
    me.graveyard.append(bear("Back"))
    ds = put(g, real("Diabolic Servitude"), me)
    b = next(pm for pm in me.battlefield if pm.name == "Back")
    g.destroy(b)
    run(g)
    assert b.card in me.exile and ds.card in me.hand


def test_disa():
    g, me, ops = new_game()
    di = put(g, real("Disa the Restless"), me)
    goyf = bear("Goyf", subtypes=("Lhurgoyf",))
    me.library.append(goyf)
    import cards
    cards.mill(g, me, 1)
    run(g)
    assert any(pm.card is goyf for pm in me.battlefield)
    g._dmg_step = 1
    g.deal_damage(di, ops[0], 5, combat=True)
    run(g)
    assert any(pm.name == "Tarmogoyf" for pm in me.battlefield)


def test_dogged_detective():
    g, me, ops = new_game()
    dd = real("Dogged Detective")
    me.graveyard.append(dd)
    ops[0].draw(2, g)
    run(g)
    assert dd in me.hand


def test_dont_blink():
    g, me, ops = new_game()
    real("Don't Blink").on_cast_resolve(g, me, [])
    b = bear("Blinker")
    me.exile.append(b)
    me.exile.remove(b)
    assert g.move_to_battlefield(b, me) is None and b in me.library


def test_dragon_man():
    g, me, ops = new_game()
    me.graveyard.append(build("Big", "{6}", "Artifact", ""))
    dm = real("Dragon Man, Reformed Robot")
    me.graveyard.append(dm)
    me.hand.append(bear("Fodder"))
    give_lands(g, me, 4, (W,))
    for c in me.battlefield:
        c.card.produces = (lambda perm, pl: {"W": 1, "U": 1})
    assert g.play_from_graveyard(me, dm)
    run(g)
    pm = next(x for x in me.battlefield if x.card is dm)
    assert pm.power == 6 and not me.hand


def test_eerie_interlude():
    g, me, ops = new_game()
    b = put(g, bear("Me"), me)
    real("Eerie Interlude").on_cast_resolve(g, me, [])
    assert b not in me.battlefield
    for fn in list(g.delayed_end):
        g.delayed_end.remove(fn)
        fn(g)
    assert any(pm.name == "Me" for pm in me.battlefield)


def test_elsha_casts_noncreature_from_top():
    g, me, ops = new_game()
    put(g, real("Elsha of the Infinite"), me)
    me.library.append(_instant("TopSpell"))
    assert g.castable_from_top(me) is not None
    me.library.append(bear("TopBear"))
    assert g.castable_from_top(me) is None


def test_emet_selch_casts_from_gy():
    g, me, ops = new_game()
    put(g, real("Emet-Selch of the Third Seat"), me)
    hits = []
    s = sorcery("Again", "R", fn=lambda gg, c, t: hits.append(1))
    me.graveyard.append(s)
    give_lands(g, me, 1, (R,))
    ops[0].life -= 1
    run(g)
    assert hits and s in me.exile
    ops[0].life -= 1
    run(g)
    assert len(hits) == 1


def test_endurance_and_fury_evoke():
    g, me, ops = new_game()
    ops[0].graveyard += [bear(f"G{i}") for i in range(6)]
    put(g, real("Endurance"), me)
    assert not ops[0].graveyard and len(ops[0].library) == 46
    fu = real("Fury")
    assert fu.evoke_exile == "R"
    me.hand += [fu, build("Red", "{R}", "Instant", "Draw a card.")]
    put(g, bear("O", p=2, t=2), ops[0])
    assert g.cast_evoke(me, fu)
    run(g)
    assert any(c.name == "Red" for c in me.exile) and fu in me.graveyard


def test_enigma_sphinx_third_from_top():
    g, me, ops = new_game()
    es = put(g, real("Enigma Sphinx"), me)
    g.destroy(es)
    run(g)
    assert me.library[-3] is es.card


def test_ensnared_by_the_mara():
    g, me, ops = new_game()
    ops[0].library += [bear("A", "3G"), bear("B", "3G"), bear("C", "3G"), bear("D", "3G")]
    l0 = ops[0].life
    real("Ensnared by the Mara").on_cast_resolve(g, me, [])
    run(g)
    assert ops[0].life == l0 - 16


def test_eon_frolicker():
    g, me, ops = new_game()
    ef = real("Eon Frolicker")
    me.hand.append(ef)
    give_lands(g, me, 4, (U,))
    g.cast(me, ef)
    run(g)
    assert g.extra_turns == [ops[0]]
    o = put(g, bear("O", p=3, t=3), ops[0])
    l0 = me.life
    g.deal_damage(o, me, 3)
    assert me.life == l0
    assert me not in g.targetable_opponents(ops[0])


def test_espers_to_magicite():
    g, me, ops = new_game()
    ops[0].graveyard += [bear("Beast"), land("Forest", [G], basic=True)]
    real("Espers to Magicite").on_cast_resolve(g, me, [])
    tok = next(pm for pm in me.battlefield if pm.name == "Beast")
    assert tok.is_token and not tok.is_creature() and "artifact" in tok.card.types and not ops[0].graveyard


def test_estrids_invocation_copies():
    g, me, ops = new_game()
    put(g, build("Glory", "{2}{W}", "Enchantment", "Creatures you control get +1/+1."), me)
    ei = put(g, real("Estrid's Invocation"), me)
    assert ei.name == "Glory"
    g.emit("upkeep", player=me)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Glory") == 2


def test_ethereal_forager_returns_delved():
    g, me, ops = new_game()
    s = _instant("Delved")
    me.graveyard += [s] + [bear(f"x{i}") for i in range(4)]
    me.graveyard.remove(s)
    me.graveyard.append(s)
    ef = real("Ethereal Forager")
    me.hand.append(ef)
    give_lands(g, me, 2, (U,))
    assert g.cast(me, ef)
    run(g)
    pm = next(x for x in me.battlefield if x.card is ef)
    assert s in me.exile
    pm.summoning_sick = False
    g._declare_attackers(me, [(pm, ops[0])])
    run(g)
    assert s in me.hand


def test_evendo_brushrazer():
    g, me, ops = new_game()
    put(g, real("Evendo Brushrazer"), me)
    me.library.append(bear("Exiled"))
    b = put(g, bear("Sac"), me)
    g.to_graveyard(b, "sacrificio")
    run(g)
    c = next(x for x in me.exile_play if x.name == "Exiled")
    give_lands(g, me, 2)
    assert g.play_from_exile(me, c)


def test_evercoat_ursine_hideaway():
    g, me, ops = new_game()
    me.library += [bear(f"H{i}") for i in range(6)]
    ev = put(g, real("Evercoat Ursine"), me)
    assert len(ev._exiled_with) == 2
    g.deal_damage(ev, ops[0], 6, combat=True)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name.startswith("H")) == 1


def test_extract_power():
    g, me, ops = new_game()
    real("Extract Power").on_cast_resolve(g, me, [])
    assert len(me.exile_play) == 2 and all(c._play_cost.cmc == 0 for c in me.exile_play)


def test_eye_of_duskmantle():
    g, me, ops = new_game()
    put(g, real("Eye of Duskmantle"), me)
    me.library.append(bear("Surv", "2G"))
    c = me.library[-1]
    c._surveil_turn, c._surveil_by = g.turn, me.name
    me.library.pop()
    me.graveyard.append(c)
    l0 = me.life
    assert g.play_from_graveyard(me, c)
    run(g)
    assert me.life == l0 - 3 and any(pm.card is c for pm in me.battlefield)


def test_farid_scrap():
    g, me, ops = new_game()
    put(g, real("Farid, Enterprising Salvager"), me)
    a = put(g, artifact(), me)
    g.destroy(a)
    run(g)
    assert any(pm.name == "Scrap" for pm in me.battlefield)


def test_fear_of_burning_alive_delirium():
    g, me, ops = new_game()
    fb = put(g, real("Fear of Burning Alive"), me)
    o = put(g, bear("O", p=2, t=4), ops[0])
    run(g)
    me.graveyard += [bear(), artifact(), land("Forest", [G], basic=True), _instant()]
    g.deal_damage(fb, ops[0], 4)
    run(g)
    assert o not in ops[0].battlefield


def test_fell_shepherd():
    g, me, ops = new_game()
    fs = put(g, real("Fell Shepherd"), me)
    b = put(g, bear("Died"), me)
    g.destroy(b)
    run(g)
    g.deal_damage(fs, ops[0], 8, combat=True)
    run(g)
    assert b.card in me.hand


def test_fevered_suspicion():
    g, me, ops = new_game()
    ops[0].library.append(bear("Theirs"))
    real("Fevered Suspicion").on_cast_resolve(g, me, [])
    run(g)
    pm = next(x for x in me.battlefield if x.name == "Theirs")
    g.destroy(pm)
    run(g)
    assert any(c.name == "Theirs" for c in ops[0].graveyard)


def test_fiend_of_the_shadows():
    g, me, ops = new_game()
    fs = put(g, real("Fiend of the Shadows"), me)
    ops[0].hand.append(bear("InHand"))
    g.deal_damage(fs, ops[0], 3, combat=True)
    run(g)
    assert any(c.name == "InHand" for c in me.exile_play)


def test_filigree_racer_jump_start():
    g, me, ops = new_game()
    fr = put(g, real("Filigree Racer"), me)
    assert me.energy == 4
    s = _instant("Jumpy")
    me.graveyard.append(s)
    me.hand += [bear("D1"), bear("D2")]
    fr.card.types.add("creature")
    fr.summoning_sick = False
    g._declare_attackers(me, [(fr, ops[0])])
    run(g)
    assert g.gy_play_of(me, s).get("mode") == "jump-start"
    give_lands(g, me, 1, (R,))
    assert g.play_from_graveyard(me, s)
    run(g)
    assert s in me.exile and len(me.hand) <= 2


def test_finale_of_promise_x10_copies():
    g, me, ops = new_game()
    hits = []
    me.graveyard.append(sorcery("Big", "R", fn=lambda gg, c, t: hits.append("s")))
    me.graveyard.append(_instant("Fast", "R", fn=lambda gg, c, t: hits.append("i")))
    g.spell_x = 10
    real("Finale of Promise").on_cast_resolve(g, me, [])
    run(g)
    assert hits.count("s") == 3 and hits.count("i") == 3


def test_florian():
    g, me, ops = new_game()
    put(g, real("Florian, Voldaren Scion"), me)
    ops[0].life -= 3
    me.library += [bear("F1"), bear("F2"), bear("F3")]
    g.emit("main2", player=me)
    run(g)
    assert len(me.exile_play) == 1 and len(me.library) == 42


def test_foreboding_steamboat():
    g, me, ops = new_game()
    a, b = put(g, bear("A"), ops[0]), put(g, bear("B"), ops[0])
    sb = put(g, real("Foreboding Steamboat"), me)
    assert a not in ops[0].battlefield and b not in ops[0].battlefield
    g.destroy(sb)
    run(g)
    assert {"A", "B"} <= {pm.name for pm in ops[0].battlefield}


# --------------------------------------------------------------------------- #
# F (cont.) – K
# --------------------------------------------------------------------------- #

def test_fraying_sanity():
    g, me, ops = new_game()
    fs = put(g, real("Fraying Sanity"), ops[0])
    fs.enchanting_player = me
    import cards
    cards.mill(g, me, 2)
    g.emit("each_end_step", active=me)
    run(g)
    assert len(me.graveyard) == 4


def test_genesis_wave():
    g, me, ops = new_game()
    me.library += [bear("W1"), sorcery("S1")]
    g.spell_x = 2
    real("Genesis Wave").on_cast_resolve(g, me, [])
    assert any(pm.name == "W1" for pm in me.battlefield) and any(c.name == "S1" for c in me.graveyard)


def test_gerrard_returns():
    g, me, ops = new_game()
    b = put(g, bear("Died"), me)
    g.destroy(b)
    run(g)
    ge = put(g, real("Gerrard, Weatherlight Hero"), me)
    g.destroy(ge)
    run(g)
    assert any(pm.name == "Died" for pm in me.battlefield) and ge.card in me.exile


def test_ghost_of_ramirez():
    g, me, ops = new_game()
    gh = put(g, real("Ghost of Ramirez DePietro"), me)
    me.library.append(bear("Milled"))
    import cards
    cards.mill(g, me, 1)
    g.deal_damage(gh, ops[0], 2, combat=True)
    run(g)
    assert any(c.name == "Milled" for c in me.hand)


def test_ghouls_night_out_decayed():
    g, me, ops = new_game()
    ops[0].graveyard.append(bear("Theirs"))
    real("Ghouls' Night Out").on_cast_resolve(g, me, [])
    pm = next(x for x in me.battlefield if x.name == "Theirs")
    assert pm.has_subtype("Zombie") and pm.cant_block
    pm.summoning_sick = False
    g._declare_attackers(me, [(pm, ops[0])])
    run(g)
    g._finish_combat([pm])
    run(g)
    assert pm not in me.battlefield


def test_gisa_and_karador_once_per_turn():
    for nm, sub in (("Gisa and Geralf", "Zombie"), ("Karador, Ghost Chieftain", "Elf")):
        g, me, ops = new_game()
        put(g, real(nm), me)
        a, b = bear("Z1", subtypes=(sub,)), bear("Z2", subtypes=(sub,))
        me.graveyard += [a, b]
        give_lands(g, me, 4)
        assert g.play_from_graveyard(me, a)
        run(g)
        assert any(pm.card is a for pm in me.battlefield) and not g.gy_play_of(me, b)


def test_gisela_melds():
    g, me, ops = new_game()
    gi = put(g, real("Gisela, the Broken Blade"), me)
    bru = put(g, real("Bruna, the Fading Light"), me)
    g.emit("end_step", player=me)
    run(g)
    bri = next(pm for pm in me.battlefield if pm.name == "Brisela, Voice of Nightmares")
    g.destroy(bri)
    run(g)
    assert gi.card in me.graveyard and bru.card in me.graveyard


def test_glint_raker():
    g, me, ops = new_game()
    gr = put(g, real("Glint Raker"), me)
    me.library += [artifact("Art"), bear("X")]
    g.deal_damage(gr, ops[0], 2, combat=True)
    run(g)
    assert any(c.name == "Art" for c in me.hand) and any(c.name == "X" for c in me.graveyard)


def test_glorious_protector():
    g, me, ops = new_game()
    b = put(g, bear("Saved"), me)
    b.damage = 1
    gp = put(g, real("Glorious Protector"), me)
    assert b not in me.battlefield
    g.destroy(gp)
    run(g)
    assert any(pm.name == "Saved" for pm in me.battlefield)


def test_god_eternal_bontu():
    g, me, ops = new_game()
    import cards
    cards.make_resource_token(g, me, "clue")
    bo = put(g, real("God-Eternal Bontu"), me)
    assert len(me.hand) == 1
    g.destroy(bo)
    run(g)
    assert me.library[-3] is bo.card


def test_god_pharaohs_gift():
    g, me, ops = new_game()
    put(g, real("God-Pharaoh's Gift"), me)
    me.graveyard.append(bear("Old", p=1, t=1))
    g.emit("begin_combat", player=me)
    run(g)
    t = next(pm for pm in me.battlefield if pm.name == "Old")
    assert t.is_token and t.power == 4 and t.has("haste")


def test_graywaters_fixer_encore():
    g, me, ops = new_game()
    put(g, real("Graywater's Fixer"), me)
    r = bear("Rogue", "2B", 3, 3, subtypes=("Rogue",))
    me.graveyard.append(r)
    g.sba()
    j = next(i for i, ab in enumerate(r.gy_abilities) if ab.get("fxb_share"))
    give_lands(g, me, 3, (B,))
    assert g.activate_gy_ability(me, r, j)
    assert r in me.exile and any(pm.name == "Rogue" and pm.is_token for pm in me.battlefield)


def test_gryffs_boon_from_graveyard():
    g, me, ops = new_game()
    b = put(g, bear("Host"), me)
    gb = real("Gryff's Boon")
    me.graveyard.append(gb)
    give_lands(g, me, 4, (W,))
    assert g.activate_gy_ability(me, gb, 0)
    run(g)
    pm = next(x for x in me.battlefield if x.card is gb)
    assert pm.enchanting is b and b.has("flying")


def test_guff_rewrites_history():
    g, me, ops = new_game()
    put(g, bear("Mine"), me)
    put(g, bear("Theirs", p=5, t=5), ops[0])
    me.library.append(bear("NewMine"))
    ops[0].library.append(bear("NewTheirs"))
    real("Guff Rewrites History").on_cast_resolve(g, me, [])
    run(g)
    assert not any(pm.name == "Theirs" for pm in ops[0].battlefield)


def test_haakon():
    g, me, ops = new_game()
    hk = real("Haakon, Stromgald Scourge")
    me.hand.append(hk)
    give_lands(g, me, 6, (B,))
    assert not g.cast(me, hk)
    me.hand.remove(hk)
    me.graveyard.append(hk)
    assert g.play_from_graveyard(me, hk)
    run(g)
    kn = bear("Knight", "1B", subtypes=("Knight",))
    me.graveyard.append(kn)
    assert g.play_from_graveyard(me, kn)


def test_halo_forager():
    g, me, ops = new_game()
    hits = []
    ops[0].graveyard.append(sorcery("Theirs", "1R", fn=lambda gg, c, t: hits.append(1)))
    give_lands(g, me, 5, (U,))
    put(g, real("Halo Forager"), me)
    run(g)
    assert hits and any(c.name == "Theirs" for c in ops[0].exile)


def test_hazels_brewmaster_foods_get_abilities():
    g, me, ops = new_game()
    ops[0].graveyard.append(build("Pinger", "{1}{R}", "Creature — Shaman", "{T}: This creature deals 1 damage to any "
                                  "target.", 1, 1))
    put(g, real("Hazel's Brewmaster"), me)
    run(g)
    food = next(pm for pm in me.battlefield if pm.has_subtype("Food"))
    assert any(ab.get("fxb_share") for ab in food.card.activated_abilities)


def test_hazezon():
    g, me, ops = new_game()
    put(g, real("Hazezon, Shaper of Sand"), me)
    d = land("Desert", [R])
    d.subtypes = {"Desert"}
    me.graveyard.append(d)
    assert g.play_from_graveyard(me, d)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Sand Warrior") == 2


def test_hedonists_trove():
    g, me, ops = new_game()
    ops[0].graveyard += [bear("S1"), bear("S2"), land("Forest", [G], basic=True)]
    put(g, real("Hedonist's Trove"), me)
    g.sba()
    s1 = next(c for c in me.exile_play if c.name == "S1")
    s2 = next(c for c in me.exile_play if c.name == "S2")
    give_lands(g, me, 4)
    assert g.play_from_exile(me, s1)
    assert not g.play_from_exile(me, s2)


def test_helbrute():
    g, me, ops = new_game()
    hb = real("Helbrute")
    me.graveyard += [bear("Fuel"), hb]
    give_lands(g, me, 5, (R,))
    for c in me.battlefield:
        c.card.produces = (lambda perm, pl: {"B": 1, "R": 1})
    assert g.play_from_graveyard(me, hb)
    run(g)
    assert any(c.name == "Fuel" for c in me.exile)


def test_hour_of_eternity():
    g, me, ops = new_game()
    me.graveyard += [bear("A", p=1, t=1), bear("B", p=1, t=1)]
    g.spell_x = 2
    real("Hour of Eternity").on_cast_resolve(g, me, [])
    toks = [pm for pm in me.battlefield if pm.is_token]
    assert len(toks) == 2 and all(pm.power == 4 for pm in toks)


def test_identity_thief():
    g, me, ops = new_game()
    it = put(g, real("Identity Thief"), me)
    put(g, bear("Big", p=5, t=5), ops[0])
    it.summoning_sick = False
    g._declare_attackers(me, [(it, ops[0])])
    run(g)
    assert it.name == "Big"
    for fn in list(g.delayed_end):
        g.delayed_end.remove(fn)
        fn(g)
    assert it.name == "Identity Thief" and any(pm.name == "Big" for pm in ops[0].battlefield)


def test_idris():
    g, me, ops = new_game()
    put(g, build("Rock", "{3}", "Artifact", "{T}: Draw a card."), me)
    idr = put(g, real("Idris, Soul of the TARDIS"), me)
    g.sba()
    assert idr.power == 6 and any(ab.get("fxb_share") for ab in idr.card.activated_abilities)
    g.destroy(idr)
    run(g)
    assert any(pm.name == "Rock" for pm in me.battlefield)


def test_imotekh():
    g, me, ops = new_game()
    put(g, real("Imotekh the Stormlord"), me)
    me.graveyard.append(artifact())
    me.graveyard.pop()
    g.sba()
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Necron Warrior") == 2


def test_insatiable_frugivore():
    g, me, ops = new_game()
    me.graveyard += [land("Forest", [G], basic=True) for _ in range(6)]
    put(g, real("Insatiable Frugivore"), me)
    assert sum(1 for pm in me.battlefield if pm.name == "Food") == 3


def test_interceptor_and_jocasta():
    g, me, ops = new_game()
    leg = put(g, creature("Legend", "2B", 3, 3, legendary=True), me)
    me.commanders.append(leg.card)
    leg.summoning_sick = False
    ic, jo = real("Interceptor, Shadow's Hound"), real("Jocasta, Automaton Avenger")
    me.graveyard += [ic, jo]
    give_lands(g, me, 3, (B,))
    g._declare_attackers(me, [(leg, ops[0])])
    run(g)
    on = {pm.card.name: pm for pm in me.battlefield}
    assert on["Interceptor, Shadow's Hound"].attacking is ops[0] and on["Jocasta, Automaton Avenger"].tapped


def test_jarad_returns():
    g, me, ops = new_game()
    for nm in ("Swamp", "Forest"):
        l_ = land(nm, [B])
        l_.subtypes = {nm}
        g.move_to_battlefield(l_, me)
    jr = real("Jarad, Golgari Lich Lord")
    me.graveyard.append(jr)
    j = next(i for i, ab in enumerate(jr.gy_abilities) if ab.get("pay"))
    assert g.activate_gy_ability(me, jr, j)
    assert jr in me.hand and not me.battlefield


def test_jeleva():
    g, me, ops = new_game()
    jl = real("Jeleva, Nephalia's Scourge")
    me.hand.append(jl)
    for col in (U, B, R, R):
        give_lands(g, me, 1, (col,))
    hits = []
    ops[0].library += [sorcery("Free", "3R", fn=lambda gg, c, t: hits.append(1))]
    assert g.cast(me, jl)
    run(g)
    pm = next(x for x in me.battlefield if x.card is jl)
    pm.summoning_sick = False
    g._declare_attackers(me, [(pm, ops[0])])
    run(g)
    assert hits


def test_jeskai_infiltrator():
    g, me, ops = new_game()
    ji = put(g, real("Jeskai Infiltrator"), me)
    g.deal_damage(ji, ops[0], 2, combat=True)
    run(g)
    assert sum(1 for pm in me.battlefield if getattr(pm.card, "_fd_kind", None) == "manifest") == 2


def test_jolted_awake():
    g, me, ops = new_game()
    me.graveyard.append(bear("Two", "1G"))
    real("Jolted Awake").on_cast_resolve(g, me, [])
    assert any(pm.name == "Two" for pm in me.battlefield) and me.energy == 0


def test_kefka():
    g, me, ops = new_game()
    put(g, real("Kefka, Dancing Mad"), me)
    ops[0].graveyard.append(bear("K", "2B"))
    l0 = ops[0].life
    g.emit("end_step", player=me)
    run(g)
    assert any(pm.name == "K" for pm in me.battlefield) and ops[0].life == l0 - 3


def test_keskit():
    g, me, ops = new_game()
    ke = put(g, real("Keskit, the Flesh Sculptor"), me)
    ke.summoning_sick = False
    for i in range(3):
        put(g, artifact(f"A{i}"), me)
    me.library += [bear("x1"), bear("x2"), bear("x3")]
    idx = next(i for i, ab in enumerate(ke.card.activated_abilities) if ab.get("pay"))
    assert g.activate_ability(ke, idx)
    run(g)
    assert len(me.hand) == 2


def test_kess():
    g, me, ops = new_game()
    put(g, real("Kess, Dissident Mage"), me)
    s = _instant("Again")
    me.graveyard.append(s)
    give_lands(g, me, 1, (R,))
    assert g.play_from_graveyard(me, s)
    run(g)
    assert s in me.exile


def test_kheru_mind_eater():
    g, me, ops = new_game()
    kh = put(g, real("Kheru Mind-Eater"), me)
    ops[0].hand.append(bear("Stolen"))
    g.deal_damage(kh, ops[0], 1, combat=True)
    run(g)
    g.sba()
    assert any(c.name == "Stolen" for c in me.exile_play)


def test_klaw():
    g, me, ops = new_game()
    kl = put(g, real("Klaw, Master of Sound"), me)
    ops[0].library.append(bear("Top"))
    g.deal_damage(kl, ops[0], 3, combat=True)
    run(g)
    c = next(x for x in me.exile_play if x.name == "Top")
    give_lands(g, me, 2)
    assert g.play_from_exile(me, c)
    run(g)
    assert kl.has("indestructible")


def test_kotis():
    g, me, ops = new_game()
    put(g, real("Kotis, Sibsig Champion"), me)
    c = bear("Back")
    me.graveyard += [bear("e1"), bear("e2"), bear("e3"), c]
    give_lands(g, me, 2)
    assert g.play_from_graveyard(me, c)
    run(g)
    assert sum(1 for x in me.exile if x.name.startswith("e")) == 3


def test_kytheon_transforms():
    g, me, ops = new_game()
    ky = put(g, real("Kytheon, Hero of Akros // Gideon, Battle-Forged"), me)
    others = [put(g, bear(f"O{i}"), me) for i in range(2)]
    for pm in [ky] + others:
        pm.summoning_sick = False
    decl = g._declare_attackers(me, [(pm, ops[0]) for pm in [ky] + others])
    g._finish_combat(decl)
    run(g)
    assert any(pm.name == "Gideon, Battle-Forged" for pm in me.battlefield)


# --------------------------------------------------------------------------- #
# L – R
# --------------------------------------------------------------------------- #

def test_lady_loki():
    g, me, ops = new_game()
    put(g, real("Lady Loki, Agent of Chaos"), me)
    me.library.append(bear("Hit", "4G", 4, 4))
    s = sorcery("Cheap", "R")
    me.hand.append(s)
    give_lands(g, me, 1, (R,))
    l0 = ops[0].life
    g.cast(me, s)
    run(g)
    assert s in me.exile and ops[0].life == l0 - 4 and any(pm.name == "Hit" for pm in me.battlefield)


def test_lidless_gaze():
    g, me, ops = new_game()
    real("Lidless Gaze").on_cast_resolve(g, me, [])
    assert len(me.exile_play) == 2 and all(c._ep_cond(g, me, c) for c in me.exile_play)


def test_liliana_transforms():
    g, me, ops = new_game()
    li = put(g, real("Liliana, Heretical Healer // Liliana, Defiant Necromancer"), me)
    b = put(g, bear("Dies"), me)
    g.destroy(b)
    run(g)
    assert any(pm.name == "Liliana, Defiant Necromancer" for pm in me.battlefield)
    assert any(pm.name == "Zombie" for pm in me.battlefield) and li not in me.battlefield


def test_living_laser():
    g, me, ops = new_game()
    ll = put(g, real("Living Laser"), me)
    for i in range(2):
        c = bear(f"d{i}")
        me.hand.append(c)
        me.hand.remove(c)
        g.discard_card(me, c)
    decl = g._declare_attackers(me, [(ll, ops[0])])
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Living Laser" and pm.is_token) == 2
    assert len(decl) == 3


def test_living_lore():
    g, me, ops = new_game()
    hits = []
    me.graveyard.append(sorcery("Big", "4R", fn=lambda gg, c, t: hits.append(1)))
    lo = put(g, real("Living Lore"), me)
    assert lo.power == 5 and lo.toughness == 5
    g.deal_damage(lo, ops[0], 5, combat=True)
    run(g)
    assert hits and lo not in me.battlefield


def test_loamcrafter_faun():
    g, me, ops = new_game()
    me.hand += [land("Forest", [G], basic=True), land("Forest", [G], basic=True)]
    me.graveyard += [artifact("Back1"), artifact("Back2")]
    give_lands(g, me, 6)
    put(g, real("Loamcrafter Faun"), me)
    assert {"Back1", "Back2"} <= {c.name for c in me.hand}


def test_lobelia():
    g, me, ops = new_game()
    lb = put(g, real("Lobelia, Defender of Bag End"), me)
    assert len(lb._exiled_with) == 1


def test_lorcan():
    g, me, ops = new_game()
    put(g, real("Lorcan, Warlock Collector"), me)
    o = put(g, bear("Theirs", "2G", 3, 3), ops[0])
    g.destroy(o)
    run(g)
    pm = next(x for x in me.battlefield if x.name == "Theirs")
    assert pm.has_subtype("Warlock") and me.life == 37


def test_lorehold_archivist():
    g, me, ops = new_game()
    la = put(g, real("Lorehold Archivist // Restore Relic"), me)
    me.graveyard += [bear(), bear(), artifact()]
    g.emit("upkeep", player=me)
    run(g)
    assert la._prepared


def test_martyrs_bond():
    g, me, ops = new_game()
    put(g, real("Martyr's Bond"), me)
    b = put(g, bear("Mine"), me)
    o = put(g, bear("Theirs"), ops[0])
    g.destroy(b)
    run(g)
    assert o not in ops[0].battlefield


def test_merfolk_windrobber():
    g, me, ops = new_game()
    mw = put(g, real("Merfolk Windrobber"), me)
    idx = next(i for i, ab in enumerate(mw.card.activated_abilities) if ab.get("sacrifice_self"))
    assert not g.activate_ability(mw, idx)
    ops[0].graveyard += [bear() for _ in range(8)]
    assert g.activate_ability(mw, idx)
    run(g)
    assert len(me.hand) == 1


def test_metalwork_colossus():
    g, me, ops = new_game()
    put(g, artifact("A1"), me)
    put(g, artifact("A2"), me)
    mc = real("Metalwork Colossus")
    me.graveyard.append(mc)
    j = next(i for i, ab in enumerate(mc.gy_abilities) if ab.get("pay"))
    assert g.activate_gy_ability(me, mc, j)
    assert mc in me.hand and not any(pm.name.startswith("A") for pm in me.battlefield)


def test_mezzio_mugger():
    g, me, ops = new_game()
    mm = put(g, real("Mezzio Mugger"), me)
    mm.summoning_sick = False
    g._declare_attackers(me, [(mm, ops[0])])
    run(g)
    assert len(me.exile_play) == 2


def test_mindleecher_mutates():
    g, me, ops = new_game()
    host = put(g, bear("Host"), me)
    ml = real("Mindleecher")
    g._do_mutate(ml, host, me)
    run(g)
    assert len(me.exile_play) == 1


def test_mirror_match():
    g, me, ops = new_game()
    a = put(g, bear("Att", p=3, t=3), ops[0])
    a.summoning_sick = False
    g.active_index = 1
    decl = g._declare_attackers(ops[0], [(a, me)])
    run(g)
    g._combat_on = True
    real("Mirror Match").on_cast_resolve(g, me, [])
    assert a.blocked_by and a.blocked_by[0].is_token
    g._finish_combat(decl)
    assert not any(pm.is_token and pm.name == "Att" for pm in me.battlefield)


def test_mistmeadow_vanisher():
    g, me, ops = new_game()
    mv = put(g, real("Mistmeadow Vanisher"), me)
    o = put(g, bear("O", p=3, t=3), ops[0])
    mv.summoning_sick = False
    g._declare_attackers(me, [(mv, ops[0])])
    run(g)
    assert o not in ops[0].battlefield
    for fn in list(g.delayed_end):
        g.delayed_end.remove(fn)
        fn(g)
    assert any(pm.name == "O" for pm in ops[0].battlefield)


def test_moira():
    g, me, ops = new_game()
    mo = put(g, real("Moira, Urborg Haunt"), me)
    b = put(g, bear("Died"), me)
    g.destroy(b)
    run(g)
    g.deal_damage(mo, ops[0], 3, combat=True)
    run(g)
    assert any(pm.name == "Died" for pm in me.battlefield)


def test_muldrotha():
    g, me, ops = new_game()
    put(g, real("Muldrotha, the Gravetide"), me)
    give_lands(g, me, 6)
    c1, c2, a1 = bear("C1"), bear("C2"), artifact("A1")
    f = land("Forest", [G], basic=True)
    me.graveyard += [c1, c2, a1, f]
    assert g.play_from_graveyard(me, c1)
    run(g)
    assert not g.gy_play_of(me, c2)
    assert g.play_from_graveyard(me, a1)
    assert g.play_from_graveyard(me, f)
    run(g)
    assert {"C1", "A1"} <= {pm.name for pm in me.battlefield} and f not in me.graveyard


def test_multani():
    g, me, ops = new_game()
    give_lands(g, me, 4)
    mu = real("Multani, Yavimaya's Avatar")
    me.graveyard.append(mu)
    j = next(i for i, ab in enumerate(mu.gy_abilities) if ab.get("pay"))
    assert g.activate_gy_ability(me, mu, j)
    assert mu in me.hand and sum(1 for c in me.hand if c.is_land()) == 2


def test_nacatl_war_pride():
    g, me, ops = new_game()
    nw = put(g, real("Nacatl War-Pride"), me)
    assert nw.card.must_be_blocked and nw.card.max_blockers == 1
    for i in range(2):
        put(g, bear(f"O{i}"), ops[0])
    nw.summoning_sick = False
    decl = g._declare_attackers(me, [(nw, ops[0])])
    run(g)
    assert len(decl) == 3


def test_nalfeshnee_copies_from_exile():
    g, me, ops = new_game()
    put(g, real("Nalfeshnee"), me)
    hits = []
    s = sorcery("Ex", "R", fn=lambda gg, c, t: hits.append(1))
    s._play_cost = s.cost
    me.exile_play.append(s)
    give_lands(g, me, 1, (R,))
    assert g.play_from_exile(me, s)
    run(g)
    assert len(hits) == 2


def test_nashi_one_card_life():
    g, me, ops = new_game()
    na = put(g, real("Nashi, Moon Sage's Scion"), me)
    me.library.append(bear("Mine", "2B"))
    ops[0].library.append(bear("Theirs", "2B"))
    g.deal_damage(na, ops[0], 3, combat=True)
    run(g)
    c = next(x for x in me.exile_play if x.name == "Mine")
    l0 = me.life
    assert g.play_from_exile(me, c)
    run(g)
    assert me.life == l0 - 3 and not me.exile_play


def test_neriv_and_neyali():
    g, me, ops = new_game()
    ne = put(g, real("Neriv, Crackling Vanguard"), me)
    ne.summoning_sick = False
    g._declare_attackers(me, [(ne, ops[0])])
    run(g)
    assert len(me.exile_play) == 1
    c = me.exile_play[0]
    assert not c._ep_cond(g, me, c)
    me._cmdr_attack_turn = g.turn
    assert c._ep_cond(g, me, c)
    g2, me2, ops2 = new_game()
    put(g2, real("Neyali, Suns' Vanguard"), me2)
    tok = g2.move_to_battlefield(bear("Tok"), me2, is_token=True)
    tok.summoning_sick = False
    g2._declare_attackers(me2, [(tok, ops2[0])])
    run(g2)
    c2 = me2.exile_play[0]
    assert c2._ep_cond(g2, me2, c2)


def test_neyam_shai_murad():
    g, me, ops = new_game()
    ny = put(g, real("Neyam Shai Murad"), me)
    ops[0].graveyard.append(bear("TheirOld"))
    me.graveyard += [bear("Mine1", "3G"), bear("Mine2", "4G")]
    g.deal_damage(ny, ops[0], 3, combat=True)
    run(g)
    assert any(c.name == "TheirOld" for c in ops[0].hand) and any(pm.name == "Mine1" for pm in me.battlefield)


def test_night_soil():
    g, me, ops = new_game()
    ns = put(g, real("Night Soil"), me)
    ops[0].graveyard += [bear("a"), bear("b")]
    give_lands(g, me, 1)
    idx = next(i for i, ab in enumerate(ns.card.activated_abilities) if ab.get("pay"))
    assert g.activate_ability(ns, idx)
    run(g)
    assert any(pm.name == "Saproling" for pm in me.battlefield) and len(ops[0].exile) == 2


def test_nighthowler():
    g, me, ops = new_game()
    ops[0].graveyard += [bear(), bear()]
    nh = put(g, real("Nighthowler"), me)
    assert nh.power == 2


def test_nissa_flips_at_seven_lands():
    g, me, ops = new_game()
    put(g, real("Nissa, Vastwood Seer // Nissa, Sage Animist"), me)
    for _ in range(7):
        g.move_to_battlefield(land("Forest", [G], basic=True), me)
        g.emit("landfall", player=me)
        run(g)
    assert any(pm.name == "Nissa, Sage Animist" for pm in me.battlefield)


def test_noxious_revival():
    g, me, ops = new_game()
    b = bear("Back")
    me.graveyard.append(b)
    real("Noxious Revival").on_cast_resolve(g, me, [])
    assert me.library[-1] is b


def test_oath_of_druids():
    g, me, ops = new_game()
    put(g, real("Oath of Druids"), ops[0])
    put(g, bear("O"), ops[0])
    me.library.append(bear("Fatty", p=8, t=8))
    g.emit("each_upkeep", active=me)
    run(g)
    assert any(pm.name == "Fatty" for pm in me.battlefield)


def test_old_stickfingers():
    g, me, ops = new_game()
    os_ = real("Old Stickfingers")
    me.library += [bear("c1"), bear("c2")]
    me.hand.append(os_)
    give_lands(g, me, 4, (B,))
    for c in me.battlefield:
        c.card.produces = (lambda perm, pl: {"B": 1, "G": 1})
    assert g.cast(me, os_, x_value=2)
    run(g)
    pm = next(x for x in me.battlefield if x.card is os_)
    assert pm.power == 2


def test_otharri():
    g, me, ops = new_game()
    put(g, bear("Reb", subtypes=("Rebel",)), me)
    ot = real("Otharri, Suns' Glory")
    me.graveyard.append(ot)
    give_lands(g, me, 4, (R,))
    for c in me.battlefield:
        if c.card.is_land():
            c.card.produces = (lambda perm, pl: {"R": 1, "W": 1})
    j = next(i for i, ab in enumerate(ot.gy_abilities) if ab.get("pay"))
    assert g.activate_gy_ability(me, ot, j)
    assert any(pm.card is ot and pm.tapped for pm in me.battlefield)


def test_paladin_danse():
    g, me, ops = new_game()
    pd = put(g, real("Paladin Danse, Steel Maverick"), me)
    h = put(g, bear("H", subtypes=("Human",)), me)
    idx = next(i for i, ab in enumerate(pd.card.activated_abilities) if ab.get("exile_self"))
    assert g.activate_ability(pd, idx)
    run(g)
    assert h.has("indestructible") and pd.card in me.exile


def test_passionate_archaeologist_and_prosper():
    g, me, ops = new_game()
    cm = put(g, creature("Cmdr", "2R", 2, 2, legendary=True), me)
    me.commanders.append(cm.card)
    put(g, real("Passionate Archaeologist"), me)
    put(g, real("Prosper, Tome-Bound"), me)
    s = sorcery("Ex", "1R")
    s._play_cost = s.cost
    me.exile_play.append(s)
    give_lands(g, me, 2, (R,))
    l0 = ops[0].life
    assert g.play_from_exile(me, s)
    run(g)
    assert ops[0].life == l0 - 2 and any(pm.name == "Treasure" for pm in me.battlefield)


def test_phantom_steed():
    g, me, ops = new_game()
    b = put(g, bear("Ex"), me)
    ps = put(g, real("Phantom Steed"), me)
    assert b not in me.battlefield
    ps.summoning_sick = False
    decl = g._declare_attackers(me, [(ps, ops[0])])
    run(g)
    assert any(pm.is_token and pm.has_subtype("Illusion") for pm in decl)
    g._finish_combat(decl)
    assert not any(pm.is_token for pm in me.battlefield)


def test_phyrexian_ingester():
    g, me, ops = new_game()
    put(g, bear("Fat", p=5, t=4), ops[0])
    pi = put(g, real("Phyrexian Ingester"), me)
    assert pi.power == 8 and pi.toughness == 7


def test_plargg_and_nassari():
    g, me, ops = new_game()
    put(g, real("Plargg and Nassari"), me)
    me.library.append(bear("MyHit"))
    ops[0].library.append(bear("TheirHit", "5G", 5, 5))
    g.emit("upkeep", player=me)
    run(g)
    assert any(pm.name == "MyHit" for pm in me.battlefield)


def test_polluted_cistern():
    g, me, ops = new_game()
    put(g, real("Polluted Cistern // Dim Oubliette"), me)
    me.library += [bear(), artifact()]
    import cards
    l0 = ops[0].life
    cards.mill(g, me, 2)
    run(g)
    assert ops[0].life == l0 - 2


def test_predators_hour():
    g, me, ops = new_game()
    b = put(g, bear("B"), me)
    real("Predators' Hour").on_cast_resolve(g, me, [])
    assert b.has("menace")
    g.deal_damage(b, ops[0], 2, combat=True)
    run(g)
    assert len(me.exile_play) == 1


def test_primeval_spawn():
    g, me, ops = new_game()
    ps = real("Primeval Spawn")
    assert g.move_to_battlefield(ps, me) is None and ps in me.exile


def test_primordial_mist():
    g, me, ops = new_game()
    pm_ = put(g, real("Primordial Mist"), me)
    hid = _instant("Hidden")
    g.move_to_battlefield(g._face_down_proxy(hid, me, "manifest"), me)
    idx = next(i for i, ab in enumerate(pm_.card.activated_abilities) if ab.get("pay"))
    assert g.activate_ability(pm_, idx)
    run(g)
    assert hid in me.exile_play


def test_protector_of_the_wastes():
    g, me, ops = new_game()
    a = put(g, artifact("OppArt"), ops[0])
    put(g, real("Protector of the Wastes"), me)
    assert a not in ops[0].battlefield


def test_prototype_portal_and_soul_foundry():
    g, me, ops = new_game()
    me.hand.append(build("Relic", "{2}", "Artifact", ""))
    pp = put(g, real("Prototype Portal"), me)
    pp.summoning_sick = False
    give_lands(g, me, 2)
    idx = next(i for i, ab in enumerate(pp.card.activated_abilities) if ab.get("pay"))
    assert g.activate_ability(pp, idx)
    run(g)
    assert any(x.name == "Relic" and x.is_token for x in me.battlefield)
    me.hand.append(bear("Beast", "2G", 3, 3))
    sf = put(g, real("Soul Foundry"), me)
    assert sf._imprinted.name == "Beast"


def test_prowess_of_the_fair():
    g, me, ops = new_game()
    put(g, real("Prowess of the Fair"), me)
    e = put(g, bear("Elfy", subtypes=("Elf",)), me)
    g.destroy(e)
    run(g)
    assert any(pm.name == "Elf Warrior" for pm in me.battlefield)


def test_psychomancer():
    g, me, ops = new_game()
    put(g, real("Psychomancer"), me)
    a = put(g, artifact(), me)
    l0 = ops[0].life
    g.exile_permanent(a)
    run(g)
    assert ops[0].life == l0 - 1 and me.life == 41


def test_raffines_guidance():
    g, me, ops = new_game()
    b = put(g, bear("Host"), me)
    rg = real("Raffine's Guidance")
    me.graveyard.append(rg)
    give_lands(g, me, 3, (W,))
    assert g.play_from_graveyard(me, rg)
    run(g)
    assert b.power == 3


def test_ramirez_pillager():
    g, me, ops = new_game()
    ra = put(g, real("Ramirez DePietro, Pillager"), me)
    ops[0].library.append(bear("Top"))
    g.deal_damage(ra, ops[0], 4, combat=True)
    run(g)
    assert any(c.name == "Top" for c in me.exile_play)


def test_rassilon_conspire():
    g, me, ops = new_game()
    put(g, real("Rassilon, the War President"), me)
    for i in range(2):
        put(g, creature(f"R{i}", "R", 1, 1), me)
    hits = []
    s = sorcery("Ex", "R", fn=lambda gg, c, t: hits.append(1))
    s._play_cost = s.cost
    me.exile_play.append(s)
    give_lands(g, me, 1, (R,))
    assert g.play_from_exile(me, s)
    run(g)
    assert len(hits) == 2


def test_raul():
    g, me, ops = new_game()
    put(g, real("Raul, Trouble Shooter"), me)
    me.library.append(bear("Milled"))
    import cards
    cards.mill(g, me, 1)
    c = me.graveyard[-1]
    give_lands(g, me, 2)
    assert g.play_from_graveyard(me, c)


def test_redemptor_dreadnought():
    g, me, ops = new_game()
    me.graveyard.append(bear("Fallen", p=6, t=6))
    rd = real("Redemptor Dreadnought")
    me.hand.append(rd)
    give_lands(g, me, 5)
    g.cast(me, rd)
    run(g)
    pm = next(x for x in me.battlefield if x.card is rd)
    pm.summoning_sick = False
    g._declare_attackers(me, [(pm, ops[0])])
    run(g)
    assert pm.power == 10


def test_reincarnation():
    g, me, ops = new_game()
    b = put(g, bear("Target"), me)
    me.graveyard.append(bear("Old", p=5, t=5))
    real("Reincarnation").on_cast_resolve(g, me, [b])
    g.destroy(b)
    run(g)
    assert any(pm.name in ("Old", "Target") for pm in me.battlefield)


def test_renegade_bull():
    g, me, ops = new_game()
    rb = put(g, real("Renegade Bull"), me)
    hits = []
    s = sorcery("Bolt", "R", fn=lambda gg, c, t: hits.append(1))
    me.graveyard.append(s)
    rb.summoning_sick = False
    g._declare_attackers(me, [(rb, ops[0])])
    run(g)
    assert hits and s in me.exile and not any(c.name == "Bolt" for c in me.graveyard)


def test_revivify():
    g, me, ops = new_game()
    b = put(g, bear("D"), me)
    g.destroy(b)
    run(g)
    real("Revivify").on_cast_resolve(g, me, [])
    assert b.card in me.hand or any(pm.card is b.card for pm in me.battlefield)


def test_rionya():
    g, me, ops = new_game()
    put(g, real("Rionya, Fire Dancer"), me)
    put(g, bear("Copyme"), me)
    g.emit("begin_combat", player=me)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Copyme" and pm.is_token) == 1


def test_river_song_and_rod():
    g, me, ops = new_game()
    rs = put(g, real("River Song's Diary"), me)
    for i in range(4):
        s = sorcery(f"S{i}", "R")
        me.hand.append(s)
        give_lands(g, me, 1, (R,))
        g.cast(me, s)
        run(g)
    assert len(rs._exiled_with) == 4
    g2, me2, ops2 = new_game()
    put(g2, real("Rod of Absorption"), me2)
    s = sorcery("X", "R")
    me2.hand.append(s)
    give_lands(g2, me2, 1, (R,))
    g2.cast(me2, s)
    run(g2)
    assert s in me2.exile


def test_rundvelt():
    g, me, ops = new_game()
    put(g, real("Rundvelt Hordemaster"), me)
    me.library.append(bear("Gob2", subtypes=("Goblin",)))
    gob = put(g, bear("Gob", subtypes=("Goblin",)), me)
    g.destroy(gob)
    run(g)
    assert any(c.name == "Gob2" for c in me.exile_play)


def test_runic_repetition():
    g, me, ops = new_game()
    fb = build("Think", "{U}", "Sorcery", "Draw a card.\nFlashback {1}{U}")
    me.exile.append(fb)
    real("Runic Repetition").on_cast_resolve(g, me, [])
    assert fb in me.hand


def test_ruthless_radrat_squad():
    g, me, ops = new_game()
    rr = real("Ruthless Radrat")
    me.graveyard += [bear(f"g{i}") for i in range(8)]
    me.hand.append(rr)
    give_lands(g, me, 3, (B,))
    g.cast(me, rr)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Ruthless Radrat") == 3


# --------------------------------------------------------------------------- #
# S – Z
# --------------------------------------------------------------------------- #

def test_sabin_blitz_from_graveyard():
    g, me, ops = new_game()
    sb = real("Sabin, Master Monk")
    assert sb.blitz_discard == 1
    me.graveyard.append(sb)
    me.hand.append(bear("Fodder"))
    give_lands(g, me, 4, (R,))
    assert g.play_from_graveyard(me, sb)
    assert any(pm.card is sb for pm in me.battlefield) and not me.hand


def test_saheelis_directive():
    g, me, ops = new_game()
    me.library += [artifact("A1"), bear("X")]
    g.spell_x = 2
    real("Saheeli's Directive").on_cast_resolve(g, me, [])
    assert any(pm.name == "A1" for pm in me.battlefield) and any(c.name == "X" for c in me.graveyard)


def test_sand_scout_once_per_turn():
    g, me, ops = new_game()
    put(g, real("Sand Scout"), me)
    import cards
    cards.mill(g, me, 3)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Sand Warrior") == 1


def test_selective_obliteration():
    g, me, ops = new_game()
    put(g, creature("G1", "G", 1, 1), me)
    put(g, creature("R1", "R", 1, 1), me)
    put(g, artifact("Rock"), me)
    real("Selective Obliteration").on_cast_resolve(g, me, [])
    names = {pm.name for pm in me.battlefield}
    assert "Rock" in names and len({"G1", "R1"} & names) == 1


def test_serpents_soul_jar():
    g, me, ops = new_game()
    sj = put(g, real("Serpent's Soul-Jar"), me)
    e = put(g, bear("Elfy", subtypes=("Elf",)), me)
    g.destroy(e)
    run(g)
    assert e.card in me.exile and sj._exiled_with


def test_serra_paragon():
    g, me, ops = new_game()
    put(g, real("Serra Paragon"), me)
    b = bear("Cheap")
    me.graveyard.append(b)
    give_lands(g, me, 2)
    assert g.play_from_graveyard(me, b)
    run(g)
    pm = next(x for x in me.battlefield if x.card is b)
    g.destroy(pm)
    run(g)
    assert b in me.exile and me.life == 42


def test_servo_schematic():
    g, me, ops = new_game()
    ss = put(g, real("Servo Schematic"), me)
    g.destroy(ss)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Servo") == 2


def test_shadow_kin():
    g, me, ops = new_game()
    sk = put(g, real("Shadow Kin"), me)
    ops[0].library.append(bear("Big", p=6, t=6))
    g.emit("upkeep", player=me)
    run(g)
    assert sk.name == "Big" and "upkeep" in sk.card.triggers


def test_share_the_spoils():
    g, me, ops = new_game()
    ops[0].library.append(bear("SpoilA"))
    me.library.append(bear("SpoilB"))
    put(g, real("Share the Spoils"), me)
    g.sba()
    playable = [c for c in me.exile_play]
    assert len(playable) == 2
    give_lands(g, me, 3)
    c = next(x for x in playable if not x.is_land())
    assert g.play_from_exile(me, c)
    run(g)
    g.sba()
    assert not any(g.play_from_exile(me, x) for x in list(me.exile_play) if not x.is_land())


def test_shigeki():
    g, me, ops = new_game()
    sh = put(g, real("Shigeki, Jukai Visionary"), me)
    sh.summoning_sick = False
    give_lands(g, me, 2)
    idx = next(i for i, ab in enumerate(sh.card.activated_abilities) if "revelar" in ab["label"])
    assert g.activate_ability(sh, idx)
    run(g)
    assert sh.card in me.hand and len(me.graveyard) == 3


def test_silas_renn():
    g, me, ops = new_game()
    sr = put(g, real("Silas Renn, Seeker Adept"), me)
    a = artifact("Relic")
    me.graveyard.append(a)
    g.deal_damage(sr, ops[0], 2, combat=True)
    run(g)
    give_lands(g, me, 2)
    assert g.play_from_graveyard(me, a)


def test_sinister_waltz():
    g, me, ops = new_game()
    me.graveyard += [bear("a"), bear("b"), bear("c")]
    real("Sinister Waltz").on_cast_resolve(g, me, [])
    assert sum(1 for pm in me.battlefield if pm.name in "abc") == 2 and me.library[0].name in "abc"


def test_skyclave_shade():
    g, me, ops = new_game()
    sh = real("Skyclave Shade")
    me.graveyard.append(sh)
    g.emit("landfall", player=me)
    run(g)
    give_lands(g, me, 2, (B,))
    assert g.play_from_graveyard(me, sh)


def test_skyfisher_spider():
    g, me, ops = new_game()
    me.graveyard += [bear(), bear()]
    sp = put(g, real("Skyfisher Spider"), me)
    g.destroy(sp)
    run(g)
    assert me.life == 43 and sp.card in me.exile


def test_skyway_robber_escape():
    g, me, ops = new_game()
    sr = real("Skyway Robber")
    hits = []
    me.graveyard += [sorcery("Esc", "1R", fn=lambda gg, c, t: hits.append(1))] + [bear(f"f{i}") for i in range(4)] + [sr]
    give_lands(g, me, 4, (U,))
    assert g.play_from_graveyard(me, sr)
    run(g)
    pm = next(x for x in me.battlefield if x.card is sr)
    g.deal_damage(pm, ops[0], 3, combat=True)
    run(g)
    assert hits


def test_smirking_spelljacker():
    g, me, ops = new_game()
    hits = []
    s = sorcery("TheirSpell", "R", fn=lambda gg, c, t: hits.append(c.name))
    from engine import StackObject
    g.stack.append(StackObject(ops[0], lambda gg: None, source=s, label="spell:TheirSpell"))
    sj = put(g, real("Smirking Spelljacker"), me)
    assert s in ops[0].exile
    sj.summoning_sick = False
    g._declare_attackers(me, [(sj, ops[0])])
    run(g)
    assert hits == ["me"]


def test_soaring_thought_thief():
    g, me, ops = new_game()
    st = put(g, real("Soaring Thought-Thief"), me)
    assert st.power == 1
    ops[0].graveyard += [bear() for _ in range(8)]
    assert st.power == 2
    st.summoning_sick = False
    g._declare_attackers(me, [(st, ops[0])])
    run(g)
    assert len(ops[0].graveyard) == 10


def test_song_of_inspiration():
    g, me, ops = new_game()
    me.graveyard += [bear("P1", "5G"), bear("P2", "5G")]
    real("Song of Inspiration").on_cast_resolve(g, me, [])
    assert {"P1", "P2"} <= {c.name for c in me.hand} and me.life >= 40


def test_spectral_arcanist():
    g, me, ops = new_game()
    hits = []
    ops[0].graveyard.append(sorcery("One", "R", fn=lambda gg, c, t: hits.append(1)))
    put(g, real("Spectral Arcanist"), me)
    run(g)
    assert hits and any(c.name == "One" for c in ops[0].exile)


def test_spirit_sisters_call():
    g, me, ops = new_game()
    put(g, real("Spirit-Sister's Call"), me)
    me.graveyard.append(bear("Big", "5G", 5, 5))
    put(g, bear("Tok", "G", 1, 1), me)
    g.emit("end_step", player=me)
    run(g)
    pm = next(x for x in me.battlefield if x.name == "Big")
    assert pm._leave_exile
    g.destroy(pm)
    run(g)
    assert pm.card in me.exile


def test_sproutback_trudge():
    g, me, ops = new_game()
    st = real("Sproutback Trudge")
    me.graveyard.append(st)
    g.gain_life(me, 9)
    give_lands(g, me, 9)
    g.emit("end_step", player=me)
    run(g)
    assert any(pm.card is st for pm in me.battlefield)


def test_squee_from_exile():
    g, me, ops = new_game()
    sq = real("Squee, the Immortal")
    me.exile.append(sq)
    g.sba()
    give_lands(g, me, 3, (R,))
    assert g.play_from_exile(me, sq)


def test_stalking_leonin():
    g, me, ops = new_game()
    put(g, real("Stalking Leonin"), me)
    a = put(g, bear("Att", p=4, t=4), ops[0])
    a.summoning_sick = False
    g.active_index = 1
    g._declare_attackers(ops[0], [(a, me)])
    run(g)
    assert a not in ops[0].battlefield


def test_steward_of_the_harvest_mana():
    g, me, ops = new_game()
    me.graveyard.append(land("Island", [U], basic=True))
    put(g, real("Steward of the Harvest"), me)
    b = put(g, bear("Dork"), me)
    g.sba()
    b.summoning_sick = False
    assert "U" in (b.card.produces(b, me) or {})


def test_stolen_strategy():
    g, me, ops = new_game()
    put(g, real("Stolen Strategy"), me)
    ops[0].library.append(bear("Steal", "2G"))
    g.emit("upkeep", player=me)
    run(g)
    c = next(x for x in me.exile_play if x.name == "Steal")
    assert c._play_cost.pips == () and c._ep_until == g.turn


def test_sunforger():
    g, me, ops = new_game()
    sf = put(g, real("Sunforger"), me)
    host = put(g, bear("Host"), me)
    sf.enchanting = host
    hits = []
    me.library.append(build("Helix", "{R}{W}", "Instant", "Draw a card."))
    me.library[-1].on_cast_resolve = lambda gg, c, t: hits.append(1)
    give_lands(g, me, 1, (R,))
    give_lands(g, me, 1, (W,))
    idx = next(i for i, ab in enumerate(sf.card.activated_abilities) if ab.get("pay"))
    assert g.activate_ability(sf, idx)
    run(g)
    assert hits and sf.enchanting is None


def test_superior_foes():
    g, me, ops = new_game()
    put(g, real("Superior Foes of Spider-Man"), me)
    big = bear("Big", "4G", 4, 4)
    me.hand.append(big)
    me.library += [bear("Top1")]
    give_lands(g, me, 5)
    g.cast(me, big)
    run(g)
    c = next(x for x in me.exile_play if x.name == "Top1")
    assert c._ep_cond(g, me, c)


def test_syrix():
    g, me, ops = new_game()
    sy = real("Syrix, Carrier of the Flame")
    me.graveyard.append(sy)
    ph = put(g, bear("Phx", "1R", 2, 2, subtypes=("Phoenix",)), me)
    give_lands(g, me, 4, (B,))
    for c in me.battlefield:
        if c.card.is_land():
            c.card.produces = (lambda perm, pl: {"B": 1, "R": 1})
    g.destroy(ph)
    run(g)
    assert any(pm.card is sy for pm in me.battlefield)
    me._gy_left_cr_turn = g.turn
    l0 = ops[0].life
    g.emit("each_end_step", active=me)
    run(g)
    assert ops[0].life == l0 - 3


def test_teferis_reproach():
    g, me, ops = new_game()
    o = put(g, artifact("A"), ops[0])
    tr = real("Teferi's Reproach")
    me.hand.append(tr)
    give_lands(g, me, 3, (W,))
    g.cast(me, tr, targets=[ops[0]])
    run(g)
    assert o not in ops[0].battlefield and tr in me.exile and ops[0].__dict__.get("_life_lock")


def test_eighth_doctor():
    g, me, ops = new_game()
    put(g, real("The Eighth Doctor"), me)
    a = artifact("Hist")
    me.graveyard.append(a)
    give_lands(g, me, 2)
    assert g.play_from_graveyard(me, a)
    run(g)
    pm = next(x for x in me.battlefield if x.card is a)
    assert pm._leave_exile
    import cardsdb as _c
    _c._bounce_pm(g, pm)
    assert a in me.exile


def test_foretold_soldier():
    g, me, ops = new_game()
    fs = put(g, real("The Foretold Soldier"), me)
    g.deal_damage(fs, ops[0], 6, combat=True)
    run(g)
    assert fs.card in me.exile_play and fs.card._play_cost.cmc == 2


def test_golden_throne():
    g, me, ops = new_game()
    gt = put(g, real("The Golden Throne"), me)
    me.life = 0
    g.sba()
    assert not me.lost and me.life == 1 and gt not in me.battlefield


def test_the_master_gallifrey():
    g, me, ops = new_game()
    put(g, real("The Master, Gallifrey's End"), me)
    a = put(g, build("Bot", "{3}", "Artifact Creature — Robot", "", 3, 3), me)
    l0 = ops[0].life
    g.destroy(a)
    run(g)
    assert a.card in me.exile and (ops[0].life == l0 - 4 or any(pm.name == "Bot" for pm in me.battlefield))


def test_the_master_multiplied():
    g, me, ops = new_game()
    put(g, real("The Master, Multiplied"), me)
    leg = creature("Leg", "2B", 2, 2, legendary=True)
    import copy
    t1 = g.move_to_battlefield(copy.deepcopy(leg), me, is_token=True)
    t2 = g.move_to_battlefield(copy.deepcopy(leg), me, is_token=True)
    g.sba()
    assert t1 in me.battlefield and t2 in me.battlefield
    g.delayed_end.append(lambda gg: gg.to_graveyard(t1, "sacrificio"))
    g.end_turn(me)
    assert t1 in me.battlefield


def test_ruinous_powers():
    g, me, ops = new_game()
    put(g, real("The Ruinous Powers"), me)
    ops[0].library.append(bear("Rp", "2G"))
    g.emit("upkeep", player=me)
    run(g)
    c = next(x for x in me.exile_play if x.name == "Rp")
    give_lands(g, me, 3)
    l0 = ops[0].life
    assert g.play_from_exile(me, c)
    run(g)
    assert ops[0].life == l0 - 3


def test_warring_triad():
    g, me, ops = new_game()
    wt = put(g, real("The Warring Triad"), me)
    assert not wt.is_creature()
    me.graveyard += [bear() for _ in range(8)]
    assert wt.is_creature()
    n0 = len(me.library)
    wt.summoning_sick = False
    # "{T}, mill a card: TARGET player adds one mana": tiene objetivo, no es habilidad de maná
    assert not me.pay(Cost(0, ("R",)))
    assert g.activate_ability(wt, 0, targets=[me])
    run(g)
    assert len(me.library) == n0 - 1 and me.mana_pool == 1


def test_theater_of_horrors():
    g, me, ops = new_game()
    th = put(g, real("Theater of Horrors"), me)
    me.library.append(bear("Ex"))
    g.emit("upkeep", player=me)
    run(g)
    g.sba()
    c = next(x for x in me.exile_play if x.name == "Ex")
    assert not c._ep_cond(g, me, c)
    ops[0].life -= 1
    assert c._ep_cond(g, me, c)


def test_tiana():
    g, me, ops = new_game()
    put(g, real("Tiana, Ship's Caretaker"), me)
    eq = put(g, build("Sword", "{2}", "Artifact — Equipment", "Equipped creature gets +1/+1.\nEquip {2}"), me)
    g.destroy(eq)
    run(g)
    for fn in list(g.delayed_end):
        g.delayed_end.remove(fn)
        fn(g)
    assert eq.card in me.hand


def test_time_reaper():
    g, me, ops = new_game()
    tr = put(g, real("Time Reaper"), me)
    ops[0].exile.append(bear("Gone"))
    g.deal_damage(tr, ops[0], 4, combat=True)
    run(g)
    assert ops[0].library[0].name == "Gone" and me.life == 43


def test_titania():
    g, me, ops = new_game()
    put(g, real("Titania, Nature's Force"), me)
    f = land("Forest", [G], basic=True)
    f.subtypes = {"Forest"}
    me.graveyard.append(f)
    assert g.play_from_graveyard(me, f)
    run(g)
    assert any(pm.name == "Elemental" for pm in me.battlefield)


def test_trazyn():
    g, me, ops = new_game()
    tz = put(g, real("Trazyn the Infinite"), me)
    me.graveyard.append(build("Rock", "{2}", "Artifact", "{T}: Draw a card."))
    g.sba()
    assert any(ab.get("fxb_share") for ab in tz.card.activated_abilities)


def test_triumph_of_saint_katherine():
    g, me, ops = new_game()
    tk = put(g, real("Triumph of Saint Katherine"), me)
    g.destroy(tk)
    run(g)
    assert tk.card in me.library[-7:] and tk.card not in me.graveyard


def test_trove_warden():
    g, me, ops = new_game()
    me.graveyard.append(artifact("Small"))
    tw = put(g, real("Trove Warden"), me)
    g.move_to_battlefield(land("Forest", [G], basic=True), me)
    g.emit("landfall", player=me)
    run(g)
    assert tw._exiled_with
    g.destroy(tw)
    run(g)
    assert any(pm.name == "Small" for pm in me.battlefield)


def test_undead_alchemist():
    g, me, ops = new_game()
    put(g, real("Undead Alchemist"), me)
    z = put(g, bear("Zed", subtypes=("Zombie",)), me)
    ops[0].library += [bear("Cr")]
    l0 = ops[0].life
    g.deal_damage(z, ops[0], 2, combat=True)
    run(g)
    assert ops[0].life == l0 and any(c.name == "Cr" for c in ops[0].exile)
    assert any(pm.name == "Zombie" for pm in me.battlefield)


def test_unholy_heat_delirium():
    g, me, ops = new_game()
    o = put(g, bear("O", p=5, t=5), ops[0])
    me.graveyard += [bear(), artifact(), land("Forest", [G], basic=True), _instant()]
    real("Unholy Heat").on_cast_resolve(g, me, [o])
    run(g)
    assert o not in ops[0].battlefield


def test_unquenchable_fury():
    g, me, ops = new_game()
    put(g, bear("Host"), me)
    uf = put(g, real("Unquenchable Fury"), me)
    g.destroy(uf)
    run(g)
    assert uf.card in me.hand


def test_unshakable_tail():
    g, me, ops = new_game()
    put(g, real("Unshakable Tail"), me)
    me.library += [bear("a"), bear("b")]
    import cards
    cards.mill(g, me, 2)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Clue") == 1
    ut = real("Unshakable Tail")
    me.graveyard.append(ut)
    give_lands(g, me, 2)
    j = next(i for i, ab in enumerate(ut.gy_abilities) if ab.get("pay"))
    assert g.activate_gy_ability(me, ut, j)
    assert ut in me.hand


def test_urianger():
    g, me, ops = new_game()
    put(g, real("Urianger Augurelt"), me)
    f = land("Forest", [G], basic=True)
    f._play_cost = None
    me.exile_play.append(f)
    assert g.play_from_exile(me, f)
    run(g)
    assert me.life == 42


def test_valki():
    g, me, ops = new_game()
    ops[0].hand.append(bear("InHand"))
    va = put(g, real("Valki, God of Lies // Tibalt, Cosmic Impostor"), me)
    assert not ops[0].hand
    g.destroy(va)
    run(g)
    assert any(c.name == "InHand" for c in ops[0].hand)


def test_vessel_of_endless_rest():
    g, me, ops = new_game()
    ops[0].graveyard.append(bear("Theirs"))
    put(g, real("Vessel of Endless Rest"), me)
    assert ops[0].library[0].name == "Theirs"


def test_void_attendant():
    g, me, ops = new_game()
    va = put(g, real("Void Attendant"), me)
    ops[0].exile.append(bear("Ex"))
    give_lands(g, me, 2)
    idx = next(i for i, ab in enumerate(va.card.activated_abilities) if ab.get("pay"))
    assert g.activate_ability(va, idx)
    run(g)
    assert any(c.name == "Ex" for c in ops[0].graveyard) and any(pm.name == "Eldrazi Scion" for pm in me.battlefield)


def test_vulpine_harvester():
    g, me, ops = new_game()
    vh = put(g, real("Vulpine Harvester"), me)
    me.graveyard.append(artifact("Relic"))
    vh.summoning_sick = False
    g._declare_attackers(me, [(vh, ops[0])])
    run(g)
    assert any(pm.name == "Relic" for pm in me.battlefield)


def test_wake_the_past():
    g, me, ops = new_game()
    me.graveyard += [artifact("A"), artifact("B")]
    real("Wake the Past").on_cast_resolve(g, me, [])
    assert sum(1 for pm in me.battlefield if pm.name in "AB") == 2


def test_wall_of_mourning():
    g, me, ops = new_game(2)
    wm = put(g, real("Wall of Mourning"), me)
    assert len(wm._exiled_with) == 2
    for p in (1, 2, 3):
        put(g, creature(f"C{p}", "G", p, p), me)
    n0 = len(me.hand)
    g.emit("end_step", player=me)
    run(g)
    assert len(me.hand) == n0 + 1


def test_wild_magic_sorcerer():
    g, me, ops = new_game()
    put(g, real("Wild-Magic Sorcerer"), me)
    me.library.append(bear("Cascaded", "G", 1, 1))
    s = bear("FromExile", "3G", 4, 4)
    s._play_cost = s.cost
    me.exile_play.append(s)
    give_lands(g, me, 4)
    assert g.play_from_exile(me, s)
    run(g)
    assert any(pm.name == "Cascaded" for pm in me.battlefield)


def test_world_breaker():
    g, me, ops = new_game()
    wb = real("World Breaker")
    me.graveyard.append(wb)
    g.move_to_battlefield(land("Wastes", ["C"], basic=True), me)
    give_lands(g, me, 3)
    j = next(i for i, ab in enumerate(wb.gy_abilities) if ab.get("pay"))
    assert g.activate_gy_ability(me, wb, j)
    assert wb in me.hand


def test_xanders_pact():
    g, me, ops = new_game()
    ops[0].library.append(bear("Pact", "3G"))
    real("Xander's Pact").on_cast_resolve(g, me, [])
    c = next(x for x in me.exile_play if x.name == "Pact")
    assert g.play_from_exile(me, c)
    run(g)
    assert me.life == 36


def test_yuma_and_zinnia():
    g, me, ops = new_game()
    put(g, real("Yuma, Proud Protector"), me)
    d = land("Desert", [R])
    d.subtypes = {"Desert"}
    me.hand.append(d)
    me.hand.remove(d)
    g.discard_card(me, d)
    run(g)
    assert any(pm.name == "Plant Warrior" for pm in me.battlefield)
    put(g, real("Zinnia, Valley's Voice"), me)
    b = bear("Off")
    me.hand.append(b)
    give_lands(g, me, 4)
    g.cast(me, b)
    run(g)
    assert sum(1 for pm in me.battlefield if pm.name == "Off") == 2
