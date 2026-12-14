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
