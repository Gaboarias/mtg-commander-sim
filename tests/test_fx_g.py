"""fx_g: líneas que antes no tenían efecto real (enmascaradas por backup/encore en la
auditoría). Cada carta se arma desde su oráculo REAL y se juega la lógica del motor."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cardsdb  # noqa: E402
from engine import G, U, B, R, W  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import build, new_game, run, put, give_lands, tokens  # noqa: E402


def real(name):
    row = cardsdb.full_db()[cardsdb._norm(name)]
    return cardsdb.build_card_from_data(row)


def attack(g, pl, pairs):
    g.active_index = g.players.index(pl)
    for a, _d in pairs:
        a.summoning_sick = False
    dec = g._declare_attackers(pl, pairs)
    run(g)
    return dec


def test_emergent_woodwurm_puts_permanent_from_top():
    g, me, ops = new_game()
    ww = put(g, real("Emergent Woodwurm"), me)
    big = creature("Big", "GGGGGGGGG", 9, 9)
    small = creature("Small", "2G", 3, 3)
    me.library[:] = [creature("Filler", "G", 1, 1) for _ in range(5)] + [big, small]
    attack(g, me, [(ww, ops[0])])
    names = {pm.name for pm in me.battlefield}
    assert "Small" in names and "Big" not in names
    assert big in me.library and me.library[-1] is not big   # el resto va abajo


def test_mirror_style_master_copies_modified_attackers():
    g, me, ops = new_game()
    ms = put(g, real("Mirror-Style Master"), me)
    run(g)
    ms.counters.clear()                  # sin el contador de su propio backup: no está modificada
    a = put(g, creature("Pumped", "1G", 2, 2), me)
    a.counters["+1/+1"] = 1
    b = put(g, creature("Plain", "1G", 2, 2), me)
    attack(g, me, [(ms, ops[0]), (a, ops[0]), (b, ops[0])])
    toks = [pm for pm in me.battlefield if pm.is_token]
    assert [t.name for t in toks] == ["Pumped"] and toks[0].attacking is ops[0] and toks[0].tapped
    g._finish_combat(g._last_declared)
    assert not [pm for pm in me.battlefield if pm.is_token]


def test_spellbinding_soprano_discount():
    g, me, ops = new_game()
    sp = put(g, real("Spellbinding Soprano"), me)
    bolt = build("Bolt", "{1}{R}", "Instant", "Bolt deals 3 damage to any target.")
    before = g.effective_cost(me, bolt).cmc
    attack(g, me, [(sp, ops[0])])
    assert g.effective_cost(me, bolt).cmc == before - 1


def test_rakshasa_debaser_reanimates_from_defender():
    g, me, ops = new_game()
    rk = put(g, real("Rakshasa Debaser"), me)
    dead = creature("Dead Dragon", "5R", 6, 6)
    ops[0].graveyard.append(dead)
    attack(g, me, [(rk, ops[0])])
    pm = next(pm for pm in me.battlefield if pm.card is dead)
    assert dead not in ops[0].graveyard and g.owner_of(pm) is ops[0]


def test_subterfuge_grants_flying_and_draw():
    g, me, ops = new_game()
    c = put(g, creature("Hitter", "2G", 3, 3), me)
    c.summoning_sick = False
    put(g, real("Subterfuge"), me)
    run(g)
    assert c.has("flying")
    me.library[:] = [creature("X", "G", 1, 1) for _ in range(10)]
    n0 = len(me.hand)
    g.active_index = 0
    g._resolve_combat(me, [(c, ops[0])])
    run(g)
    assert len(me.hand) == n0 + 3


def test_komainu_goads_defender_creatures():
    g, me, ops = new_game()
    k = put(g, real("Komainu Battle Armor"), me)
    o = put(g, creature("O1", "G", 1, 1), ops[0])
    g.active_index = 0
    k.summoning_sick = False
    assert k.is_creature()
    g._resolve_combat(me, [(k, ops[0])])
    run(g)
    assert o.goaded and me in o.goaders()


def test_sliver_gravemother_legend_and_encore():
    g, me, ops = new_game()
    gm = put(g, real("Sliver Gravemother"), me)
    s1 = put(g, build("Queen", "{2}{G}", "Legendary Creature — Sliver", "", 2, 2), me)
    s2 = put(g, build("Queen", "{2}{G}", "Legendary Creature — Sliver", "", 2, 2), me)
    g.sba()
    assert s1 in me.battlefield and s2 in me.battlefield and gm in me.battlefield
    sl = build("Grave Sliver", "{3}{G}", "Creature — Sliver", "", 3, 3)
    me.graveyard.append(sl)
    abs_ = g.gy_abilities_of(me, sl)
    assert any(ab.get("label") == "Encore" and ab["cost"].cmc == 4 for ab in abs_)


def test_warbriar_blessing_fights():
    g, me, ops = new_game()
    host = put(g, creature("Host", "2G", 4, 4), me)
    vic = put(g, creature("Vic", "1R", 2, 2), ops[0])
    give_lands(g, me, 3, colors=(G,))
    wb = real("Warbriar Blessing")
    me.hand.append(wb)
    g.active_index = 0
    assert g.cast(me, wb)
    run(g)
    assert vic not in ops[0].battlefield and host in me.battlefield
