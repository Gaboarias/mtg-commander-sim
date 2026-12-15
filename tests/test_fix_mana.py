"""Reserva de maná flotante REAL (por color, con restricciones, vaciándose al final de
cada paso y fase) y las cartas que la usan, armadas desde su oráculo real."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import cardsdb  # noqa: E402
from engine import G, U, R, Cost, parse_cost  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import build, new_game, run, put, give_lands  # noqa: E402

_DB = None


def real(name):
    global _DB
    if _DB is None:
        import audit_coverage
        _DB = audit_coverage.load_db(True)
    return cardsdb.build_card_from_data(_DB[name])


def pool(pl):
    return sorted(u.color for u in pl.pool)


def cost(s):
    """'{1}{B}{B}' -> Cost (con símbolos de color separados)."""
    import re
    syms = re.findall(r"\{([^}]+)\}", s)
    gen = sum(int(x) for x in syms if x.isdigit())
    return Cost(gen, tuple(x for x in syms if not x.isdigit()))


# ---------------------------------------------------------------- reserva ---

def test_dark_ritual_adds_black_and_pays_colored_pips():
    g, me, ops = new_game()
    real("Dark Ritual").on_cast_resolve(g, me, [])
    assert pool(me) == ["B", "B", "B"]
    assert me.can_pay(cost("{B}{B}{B}"))
    assert not me.can_pay(cost("{R}"))              # el negro no paga rojo
    bear = creature("Hypnotic", "1BB", 3, 2)
    me.hand.append(bear)
    assert g.cast(me, bear)                           # {1}{B}{B} solo con el maná flotante
    run(g)
    assert me.pool == [] and any(pm.card is bear for pm in me.battlefield)


def test_seething_song_and_mana_geyser():
    g, me, ops = new_game()
    real("Seething Song").on_cast_resolve(g, me, [])
    assert pool(me) == ["R"] * 5
    me.pool = []
    give_lands(g, ops[0], 3)
    for pm in ops[0].lands()[:2]:
        pm.tapped = True
    real("Mana Geyser").on_cast_resolve(g, me, [])
    assert pool(me) == ["R", "R"]                     # una {R} por tierra girada de los rivales


def test_pool_empties_at_end_of_each_step_and_phase():
    g, me, ops = new_game()
    g.active_index = 0
    me.add_mana("GG", g)
    g._begin_combat(me)                               # terminó la fase principal
    assert me.pool == []
    me.add_mana("U", g)
    g.emit("main2", player=me)                        # terminó el combate
    assert me.pool == []
    me.add_mana("R", g)
    g.end_turn(me)
    assert me.pool == []


def test_pool_survives_within_the_same_main_phase():
    """El bot lanza un ritual y usa el maná en la MISMA fase principal."""
    g, me, ops = new_game()
    g.active_index = 0
    give_lands(g, me, 1, colors=(R,))
    big = creature("Big Red", "RRRR", 5, 5)
    me.hand = [real("Seething Song"), big]
    give_lands(g, me, 2, colors=(R,))
    me.policy.main_phase(g, me, second=False)
    run(g)
    assert any(pm.card is big for pm in me.battlefield)


def test_surplus_from_a_source_floats():
    g, me, ops = new_game()
    rock = put(g, build("Rock", "{1}", "Artifact", "{T}: Add {C}{C}."), me)
    assert me.pay(parse_cost("1"))
    assert rock.tapped and pool(me) == ["C"]          # Sol Ring para {1}: sobra {C}
    assert me.pay(parse_cost("1")) and me.pool == []


# ------------------------------------------------------------------ cartas ---

def test_waste_not_adds_black_black():
    g, me, ops = new_game()
    put(g, real("Waste Not"), me)
    lnd = land("Forest", [G], basic=True)
    ops[0].hand = [lnd]
    g.discard_card(ops[0], lnd)
    run(g)
    assert pool(me) == ["B", "B"] and me.can_pay(cost("{B}{B}"))


def test_bone_miser_adds_black_black():
    g, me, ops = new_game()
    put(g, real("Bone Miser"), me)
    lnd = land("Forest", [G], basic=True)
    me.hand = [lnd]
    g.discard_card(me, lnd)
    run(g)
    assert pool(me) == ["B", "B"]


def test_selvala_any_combination_for_the_hand_and_no_stack():
    g, me, ops = new_game()
    sv = put(g, real("Selvala, Heart of the Wilds"), me)
    sv.summoning_sick = False
    put(g, creature("Big", "5", 5, 5), me)
    give_lands(g, me, 1)
    me.hand = [creature("Blue Thing", "1UUU", 4, 4)]
    idx = len(sv.card.activated_abilities) - 1
    assert g.activate_ability(sv, idx)
    assert not g.stack                                # habilidad de maná: no usa la pila
    assert len(me.pool) == 5 and pool(me).count("U") >= 3
    assert me.can_pay(cost("{1}{U}{U}{U}"))


def test_selvala_bot_activates_it_to_cast():
    g, me, ops = new_game()
    g.active_index = 0
    sv = put(g, real("Selvala, Heart of the Wilds"), me)
    sv.summoning_sick = False
    put(g, creature("Big", "5", 5, 5), me)
    give_lands(g, me, 1)
    dragon = creature("Blue Dragon", "3UU", 5, 5)
    me.hand = [dragon]
    me.command = []                                   # (sin comandante que compita por el maná)
    me.policy.main_phase(g, me, second=False)
    run(g)
    assert sv.tapped and any(pm.card is dragon for pm in me.battlefield)


def test_selvala_human_picks_colors():
    g, me, ops = new_game()
    g.interactive_human = me
    g.active_index = 0
    sv = put(g, real("Selvala, Heart of the Wilds"), me)
    sv.summoning_sick = False
    put(g, creature("Big", "3", 3, 3), me)
    give_lands(g, me, 1)
    assert g.activate_ability(sv, len(sv.card.activated_abilities) - 1)
    pc = g.pending_choice
    assert pc and pc["kind"] == "mana"
    pick = next(o["i"] for o in pc["options"] if o["name"].startswith("1 rojo"))
    g.pending_choice = None
    pc["_apply"](pick)                                # 1 rojo, faltan 2
    pc = g.pending_choice
    g.pending_choice = None
    pc["_apply"](next(o["i"] for o in pc["options"] if "Todo lo que falta (2) blanco" in o["name"]))
    assert pool(me) == ["R", "W", "W"]


def test_neheb_the_eternal_postcombat_red():
    g, me, ops = new_game()
    g.active_index = 0
    put(g, real("Neheb, the Eternal"), me)
    g.deal_damage(None, ops[0], 4)
    g.emit("main2", player=me)
    run(g)
    assert pool(me) == ["R"] * 4


def test_neheb_dreadhorde_red_lasts_the_turn():
    g, me, ops = new_game()
    g.active_index = 0
    n = put(g, real("Neheb, Dreadhorde Champion"), me)
    me.hand = [creature("Huge", "9", 9, 9), creature("Huge2", "9", 9, 9)]
    g.deal_damage(n, ops[0], 5, combat=True)
    run(g)
    assert pool(me) == ["R", "R"]
    g.emit("main2", player=me)                        # "you don't lose this mana as steps and phases end"
    assert pool(me) == ["R", "R"]
    g.end_turn(me)                                    # … hasta el fin del turno
    assert me.pool == []


def test_photon_one_color_lasts_the_turn():
    g, me, ops = new_game()
    g.active_index = 0
    ph = put(g, real("Photon, Mighty Marvel"), me)
    me.hand = [creature("Gx", "GGG", 3, 3)]
    g.deal_damage(ph, ops[0], 3, combat=True)
    run(g)
    assert pool(me) == ["G", "G", "G"]                # de UN color, el que pide la mano
    g.empty_mana_pools()
    assert len(me.pool) == 3


def test_magus_of_the_vineyard_green_for_active_player():
    g, me, ops = new_game()
    put(g, real("Magus of the Vineyard"), me)
    g.emit("each_main1", active=ops[0])
    run(g)
    assert pool(ops[0]) == ["G", "G"] and me.pool == []


def test_carpet_of_flowers_one_color_per_island():
    g, me, ops = new_game()
    g.active_index = 0
    put(g, real("Carpet of Flowers"), me)
    for _ in range(3):
        g.move_to_battlefield(land("Island", [U], basic=True), ops[0])
    me.hand = [creature("Uu", "UU", 2, 2)]
    me.command = []
    g.emit("main1", player=me)
    run(g)
    assert pool(me) == ["U", "U", "U"]
    g.empty_mana_pools()
    g.emit("main2", player=me)                        # ya agregó este turno
    run(g)
    assert me.pool == []


def test_blinkmoth_urn_colorless_per_artifact():
    g, me, ops = new_game()
    put(g, real("Blinkmoth Urn"), me)
    put(g, build("Trinket", "{1}", "Artifact", ""), me)
    g.emit("each_main1", active=me)
    run(g)
    assert pool(me) == ["C", "C"]
    assert me.can_pay(cost("{2}")) and not me.can_pay(cost("{G}"))


def test_flamebraider_any_combination_only_elementals():
    g, me, ops = new_game()
    fb = put(g, real("Flamebraider"), me)
    fb.summoning_sick = False
    el = creature("Elem", "RG", 3, 3, subtypes=("Elemental",))
    other = creature("Bear", "RG", 2, 2)
    me.hand += [el, other]
    assert not g.cast(me, other)
    assert g.cast(me, el)                             # {R}{G} con "two mana in any combination"


def test_flamebraider_surplus_keeps_restriction():
    g, me, ops = new_game()
    fb = put(g, real("Flamebraider"), me)
    fb.summoning_sick = False
    el = creature("Elem", "R", 1, 1, subtypes=("Elemental",))
    me.hand += [el]
    assert g.cast(me, el)
    run(g)
    assert len(me.pool) == 1 and me.pool[0].only is not None
    assert not me.can_pay(cost("{1}"))               # el sobrante no paga lo que no es Elemental
    el2 = creature("Elem2", "1", 1, 1, subtypes=("Elemental",))
    assert me.can_pay_for(cost("{1}"), el2)


def test_hazel_x_mana_any_combination():
    g, me, ops = new_game()
    hz = put(g, real("Hazel of the Rootbloom"), me)
    hz.summoning_sick = False
    for _ in range(2):
        t = put(g, creature("Tok", "", 1, 1), me)
        t.is_token = True
    assert me.can_pay(cost("{W}{U}"))                 # X=2 de colores distintos


def test_regal_behemoth_additional_mana_of_any_color():
    g, me, ops = new_game()
    give_lands(g, me, 1, colors=(G,))
    put(g, real("Regal Behemoth"), me)
    assert g.monarch is me
    assert me.can_pay(cost("{G}{R}"))                 # el Bosque da {G} y el extra es de cualquier color
    assert me.pay(cost("{G}"))
    assert len(me.pool) == 1                          # el extra queda flotando


def test_grell_blue_as_any_color():
    g, me, ops = new_game()
    g.active_index = 0
    grell = real("Grell Philosopher")
    relic = build("Red Relic", "{1}", "Artifact", "{R}, {T}: Draw a card.")
    op_relic = put(g, relic, ops[0])
    gp = put(g, grell, me)
    assert gp._grell[1] is op_relic
    abs_ = gp.card.activated_abilities
    j = next(i for i, a in enumerate(abs_) if a.get("spend_as_any") == "U")
    assert abs_[j]["cost"].pips == ("R",)            # el coste sigue siendo {R}
    gp.summoning_sick = False
    me.add_mana("U", g)
    n0 = len(me.hand)
    assert g.activate_ability(gp, j)                  # el azul flotante paga el {R}
    run(g)
    assert me.pool == [] and len(me.hand) == n0 + 1


def test_leyline_tyrant_keeps_red_only():
    g, me, ops = new_game()
    put(g, real("Leyline Tyrant"), me)
    me.add_mana("RRG", g)
    g.empty_mana_pools()
    assert pool(me) == ["R", "R"]
    g.end_turn(me)
    assert pool(me) == ["R", "R"]


def test_omnath_locus_of_the_void_mana_becomes_colorless_and_grows():
    g, me, ops = new_game()
    om = put(g, real("Omnath, Locus of the Void"), me)
    g.move_to_battlefield(land("Forest", [G], basic=True), me)
    run(g)
    assert pool(me) == ["C", "C"] and om.power == 8
    me.add_mana("G", g)
    g.empty_mana_pools()
    assert pool(me) == ["C", "C", "C"] and om.power == 9


def test_klauth_spell_only_mana_until_end_of_turn():
    from engine import Card
    g, me, ops = new_game()
    g.active_index = 0
    cardsdb._add_mana_any(g, me, 3, only=lambda o: isinstance(o, Card), keep_eot=True, src_name="Klauth")
    assert len(me.pool) == 3
    assert not me.can_pay(cost("{3}"))                # una habilidad no puede usarlo
    sp = creature("Spell", "3", 3, 3)
    assert me.can_pay_for(cost("{3}"), sp)
    g._begin_combat(me)
    assert len(me.pool) == 3
    me.hand.append(sp)
    assert g.cast(me, sp)


def test_kruphix_and_upwelling_hooks():
    g, me, ops = new_game()
    put(g, real("Kruphix, God of Horizons"), me)
    me.add_mana("G", g)
    ops[0].add_mana("B", g)
    g.empty_mana_pools()
    assert pool(me) == ["C"] and ops[0].pool == []   # Kruphix: solo el suyo pasa a incoloro
    put(g, real("Upwelling"), ops[0])
    ops[0].add_mana("B", g)
    g.empty_mana_pools()
    assert pool(me) == ["C"] and pool(ops[0]) == ["B"]


def test_headless_determinism_and_game_runs():
    import run as runmod
    a = [runmod.one(["lorehold", "kang"], seed=s) for s in range(2)]
    b = [runmod.one(["lorehold", "kang"], seed=s) for s in range(2)]
    assert a == b


def test_other_rituals_add_colored_mana():
    g, me, ops = new_game()
    real("Irencrag Feat").on_cast_resolve(g, me, [])
    assert pool(me) == ["R"] * 7
    me.pool = []
    real("Rite of Flame").on_cast_resolve(g, me, [])
    assert pool(me) == ["R", "R"]
    me.pool = []
    ssg = real("Simian Spirit Guide")
    me.hand = [ssg]
    assert g.activate_from_hand(me, ssg, 0)
    assert pool(me) == ["R"]


def test_grand_warlord_radha_red_green_until_end_of_turn():
    g, me, ops = new_game()
    g.active_index = 0
    r = put(g, real("Grand Warlord Radha"), me)
    a = put(g, creature("A", "1", 1, 1), me)
    for x in (r, a):
        x.summoning_sick = False
    me.hand = [creature("Rr", "RR", 2, 2)]
    me.command = []
    g._declare_attackers(me, [(r, ops[0]), (a, ops[0])])
    run(g)
    assert pool(me) == ["R", "R"]
    g.emit("main2", player=me)
    assert len(me.pool) == 2


def test_interactive_human_sees_and_spends_floating_mana():
    import interactive
    import decks
    defs = [("Tu",) + decks.build("marvel"), ("R",) + decks.build("strixhaven")]
    ig = interactive.InteractiveGame(defs, human_index=0, seed=3)
    ig.keep([])
    hu = ig.human()
    assert ig._my_turn()
    for pm in list(hu.battlefield):
        if pm.card.is_land():
            pm.tapped = True
    hu.add_mana("BBB", ig.g)
    bear = creature("Hypnotic", "1BB", 3, 2)
    hu.hand.append(bear)
    st = ig.state()
    assert st["legal"]["mana_pool"] == "{B}{B}{B}"
    i = hu.hand.index(bear)
    assert any(c["zone"] == "hand" and c["i"] == i for c in st["legal"]["casts"])
    ig.cast(i)
    assert any(pm.card is bear for pm in hu.battlefield) and hu.pool == []


# ------------------------------------------------- revisión del coordinador ---

def test_mana_abilities_still_fire_activation_triggers():
    g, me, ops = new_game()
    seen = []
    watcher = build("Watcher", "{1}", "Artifact", "")
    watcher.triggers = {"you_activated": lambda g_, perm, **kw: seen.append(kw.get("mana_ability"))}
    put(g, watcher, me)
    altar = put(g, real("Ashnod's Altar"), me)
    put(g, creature("Fodder", "1", 1, 1), me)
    assert g.activate_ability(altar, 0)
    assert pool(me) == ["C", "C"]                    # el maná, ya (sin pila)
    run(g)
    assert seen == [True]                             # …y "whenever you activate an ability" disparó


def test_isnt_a_mana_ability_triggers_skip_mana_abilities():
    g, me, ops = new_game()
    put(g, real("Harsh Mentor"), me)                  # "if it isn't a mana ability"
    put(g, real("Avalanche of Sector 7"), me)         # cualquier habilidad de un artefacto
    altar = put(g, real("Ashnod's Altar"), ops[0])
    put(g, creature("Fodder", "1", 1, 1), ops[0])
    life = ops[0].life
    assert g.activate_ability(altar, 0)
    run(g)
    assert ops[0].life == life - 1                    # Avalanche sí (1), Harsh Mentor no (2)


def test_human_any_color_on_a_bot_turn_is_not_lost():
    g, me, ops = new_game()
    g.interactive_human = me
    g.active_index = 1                                # turno de un bot: no se puede preguntar ya
    g.add_mana_any(me, 2, one_color=False, src="Test")
    assert g.pending_choice is None and len(me.pool) == 2
    assert me.can_pay(cost("{R}{U}"))                 # el color se fija al gastarlo
    assert me.pay(cost("{R}{U}")) and me.pool == []
    g.add_mana_any(me, 2, one_color=True, src="Test")
    assert not me.can_pay(cost("{R}{U}"))             # "any ONE color": los dos del mismo
    assert me.pay(cost("{G}")) and pool(me) == ["G"]


def test_human_any_color_keeps_red_with_leyline_tyrant():
    g, me, ops = new_game()
    g.interactive_human = me
    g.active_index = 1
    put(g, real("Leyline Tyrant"), me)
    g.add_mana_any(me, 1, src="Test")
    g.empty_mana_pools()
    assert pool(me) == ["R"]


def test_human_any_color_surplus_is_asked():
    g, me, ops = new_game()
    g.interactive_human = me
    g.active_index = 0
    give_lands(g, me, 1, colors=(G,))
    put(g, real("Regal Behemoth"), me)
    assert me.pay(cost("{G}"))
    pc = g.pending_choice
    assert pc and pc["kind"] == "mana" and me.pool == []
    g.pending_choice = None
    pc["_apply"](next(o["i"] for o in pc["options"] if "azul" in o["name"]))
    assert pool(me) == ["U"]


def test_regal_behemoth_extra_pays_a_color_the_land_cannot_make():
    g, me, ops = new_game()
    give_lands(g, me, 1, colors=(G,))
    put(g, real("Regal Behemoth"), me)
    assert me.can_pay(cost("{R}")) and not me.can_pay(cost("{R}{U}"))
    assert me.pay(cost("{R}"))
    assert pool(me) == ["G"]                          # el Bosque dio {G}; el extra pagó el {R}


def test_hazel_chooses_x_instead_of_the_maximum():
    g, me, ops = new_game()
    hz = put(g, real("Hazel of the Rootbloom"), me)
    hz.summoning_sick = False
    toks = []
    for _ in range(3):
        t = put(g, creature("Tok", "", 1, 1), me)
        t.is_token = True
        toks.append(t)
    assert me.pay(cost("{W}"))
    assert sum(1 for t in toks if t.tapped) == 1 and me.pool == []    # X = 1, no 3
    hz.tapped = False
    for t in toks:
        t.tapped = False
    j = next(i for i, a in enumerate(hz.card.activated_abilities) if a.get("x_free"))
    assert g.activate_ability(hz, j, x=2)             # el humano/bot elige X para dejarlo flotando
    assert sum(1 for t in toks if t.tapped) == 2 and len(me.pool) == 2 and me.life == 36


def test_devouring_monster_x_counters():
    g, me, ops = new_game()
    mon = build("Gorger", "{4}", "Creature — Horror",
                "Devouring Monster — {T}, Remove X +1/+1 counters from this creature: Add X mana of any one color.",
                2, 2)
    pm = put(g, mon, me)
    pm.summoning_sick = False
    pm.counters["+1/+1"] = 4
    assert me.pay(cost("{B}{B}"))
    assert pm.counters["+1/+1"] == 2 and me.pool == []
