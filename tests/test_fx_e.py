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
