"""fx_d: política multijugador y reglas de combate/coste (monarca, votos, monedas,
connive, goad, control, prevención, restricciones de ataque/bloqueo, costes).
Las cartas se arman desde su oráculo REAL (data/cards_full.json.gz)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import pytest  # noqa: E402

import cardsdb  # noqa: E402
from engine import Cost, G, R, W, U, B, parse_cost  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import new_game, run, put, give_lands  # noqa: E402

_DB = None


def real(name):
    global _DB
    if _DB is None:
        import audit_coverage as a
        _DB = a.load_db(True)
    return cardsdb.build_card_from_data(_DB[name])


def cr(g, pl, name="C", p=2, t=2, subtypes=(), ready=True, cost="1"):
    pm = put(g, creature(name, cost, p, t, subtypes=subtypes), pl)
    if ready:
        pm.summoning_sick = False
    return pm


def attack(g, pl, pairs):
    g.active_index = g.players.index(pl)
    return g._declare_attackers(pl, pairs)


def combat_damage(g, pl, pairs):
    dec = attack(g, pl, pairs)
    g._combat_damage(dec, False)
    run(g)
    return dec


# ------------------------------------------------------------------ goad --
def test_baeloth_static_goad_and_redirect():
    g, me, ops = new_game(2)
    put(g, real("Baeloth Barrityl, Entertainer"), me)
    small = cr(g, ops[0], "Small", 1, 1)
    big = cr(g, ops[0], "Big", 5, 5)
    assert small.goaded and not big.goaded
    assert small.goaders() == [me]
    # provocada: si elige atacar a quien la provocó y hay otro rival, se redirige
    dec = attack(g, ops[0], [(small, me)])
    assert dec == [small] and small.attacking is ops[1]


def test_quasit_goaded_cant_block():
    g, me, ops = new_game()
    put(g, real("Bothersome Quasit"), me)
    x = cr(g, ops[0])
    assert not x.cant_block
    x.goaded = True
    assert x.cant_block


def test_alela_goads_on_faerie_combat_damage():
    g, me, ops = new_game()
    put(g, real("Alela, Cunning Conqueror"), me)
    f = cr(g, me, "Fae", 1, 1, subtypes=("Faerie",))
    v = cr(g, ops[0], "Victim", 3, 3)
    combat_damage(g, me, [(f, ops[0])])
    assert v.goaded and me in v.goaders()


def test_nettling_nuisance_pirate_token_perma_goaded():
    g, me, ops = new_game()
    put(g, real("Nettling Nuisance"), me)
    f = cr(g, me, "Fae", 1, 1, subtypes=("Faerie",))
    combat_damage(g, me, [(f, ops[0])])
    pir = [x for x in ops[0].battlefield if x.name == "Pirate"]
    assert pir and pir[0].goaded and pir[0].cant_block and pir[0].power == 4
    g.end_turn(ops[0])
    assert pir[0].goaded


def test_sound_of_drums_and_immortal_obligation():
    g, me, ops = new_game()
    io = real("Immortal Obligation")
    ops[0].graveyard.append(creature("Dead", "2", 4, 4))
    io.on_cast_resolve(g, me, [])
    pm = next(x for x in ops[0].battlefield if x.name == "Dead")
    pm.summoning_sick = False
    assert pm.counters.get("duty") == 1 and pm.goaded and pm.goaders() == [me]
    assert attack(g, ops[0], [(pm, me)]) == []          # 1 rival: no puede atacarte
    pm.counters["duty"] = 0
    assert not pm.goaded


def test_rendmaw_birds_for_everyone():
    g, me, ops = new_game()
    put(g, real("Rendmaw, Creaking Nest"), me)
    for pl in (me, ops[0]):
        b = [x for x in pl.battlefield if x.name == "Bird"]
        assert b and b[0].tapped and b[0].goaded and b[0].has("flying")


# ------------------------------------------------------- ataque / bloqueo --
def test_blazing_archon_and_angelic_arbiter():
    g, me, ops = new_game(2)
    put(g, real("Blazing Archon"), me)
    a = cr(g, ops[0], "A", 3, 3)
    dec = attack(g, ops[0], [(a, me)])
    assert dec == [a] and a.attacking is ops[1]        # el bot ataca a otro rival legal
    g2, me2, ops2 = new_game()
    put(g2, real("Angelic Arbiter"), me2)
    b = cr(g2, ops2[0], "B", 3, 3)
    ops2[0].spells_cast_turn = 1
    assert attack(g2, ops2[0], [(b, me2)]) == []
    ops2[0].spells_cast_turn = 0
    assert attack(g2, ops2[0], [(b, me2)]) == [b]
    ops2[0].hand.append(creature("Bear", "G", 2, 2))
    give_lands(g2, ops2[0], 2)
    assert not g2.cast(ops2[0], ops2[0].hand[-1])


def test_port_razer_cant_attack_same_player_twice():
    g, me, ops = new_game(2)
    pr = put(g, real("Port Razer"), me)
    pr.summoning_sick = False
    attack(g, me, [(pr, ops[0])])
    pr.tapped = False
    pr.attacking = None
    dec = attack(g, me, [(pr, ops[0])])
    assert dec == [pr] and pr.attacking is ops[1]       # ya atacó a ops[0]: va contra ops[1]
    pr.tapped = False
    pr.attacking = None
    assert attack(g, me, [(pr, ops[0])]) == []           # ya atacó a los dos


def test_nils_attack_tax_by_counters():
    g, me, ops = new_game()
    put(g, real("Nils, Discipline Enforcer"), me)
    a = cr(g, ops[0], "A", 2, 2)
    a.counters["+1/+1"] = 2
    assert attack(g, ops[0], [(a, me)]) == []          # sin maná para {2}
    a.tapped = False
    give_lands(g, ops[0], 2)
    assert attack(g, ops[0], [(a, me)]) == [a]


def test_mirri_caps_blockers_and_attackers():
    g, me, ops = new_game()
    mi = put(g, real("Mirri, Weatherlight Duelist"), me)
    mi.summoning_sick = False
    b1, b2 = cr(g, ops[0], "B1", 1, 1), cr(g, ops[0], "B2", 1, 1)
    g._begin_combat(me)
    dec = attack(g, me, [(mi, ops[0])])
    run(g)
    g._apply_block_pairs(dec, [(mi, b1), (mi, b2)])
    assert len(mi.blocked_by) == 1
    # Mirri girada: solo una criatura puede atacarte por combate
    x1, x2 = cr(g, ops[0], "X1"), cr(g, ops[0], "X2")
    g._begin_combat(ops[0])
    assert len(attack(g, ops[0], [(x1, me), (x2, me)])) == 1


def test_queen_mother_ramonda_monarch_blocks_small_attackers():
    g, me, ops = new_game()
    put(g, real("Queen Mother Ramonda"), me)
    assert g.monarch is me
    s = cr(g, ops[0], "S", 2, 2)
    bg = cr(g, ops[0], "Bg", 3, 3)
    assert attack(g, ops[0], [(s, me), (bg, me)]) == [bg]


def test_twins_of_discord_parity_cant_block():
    g, me, ops = new_game()
    tw = put(g, real("Twins of Discord"), me)
    tw.summoning_sick = False
    odd = cr(g, ops[0], "Odd", 3, 3, cost="1")
    attack(g, me, [(tw, ops[0])])
    run(g)
    assert odd.cant_block


def test_xantcha_enters_under_opponent_and_cant_attack_owner():
    g, me, ops = new_game(2)
    x = put(g, real("Xantcha, Sleeper Agent"), me)
    assert x.controller is ops[0] or x.controller is ops[1]
    x.summoning_sick = False
    holder = x.controller
    other = ops[1] if holder is ops[0] else ops[0]
    dec = attack(g, holder, [(x, me)])
    assert dec == [x] and x.attacking is other


# ---------------------------------------------------------------- monarca --
def test_archon_of_coronation_no_life_loss_as_monarch():
    g, me, ops = new_game()
    put(g, real("Archon of Coronation"), me)
    assert g.monarch is me
    a = cr(g, ops[0], "A", 3, 3)
    l0 = me.life
    combat_damage(g, ops[0], [(a, me)])
    assert me.life == l0 and g.monarch is ops[0]


def test_custodi_lich_monarch_sacrifice():
    g, me, ops = new_game()
    v = cr(g, ops[0], "V", 2, 2)
    put(g, real("Custodi Lich"), me)
    assert g.monarch is me and v not in ops[0].battlefield


def test_knights_of_the_black_rose_drain():
    g, me, ops = new_game()
    put(g, real("Knights of the Black Rose"), me)
    g.turn += 1
    l0, m0 = ops[0].life, me.life
    g.set_monarch(ops[0])
    run(g)
    assert ops[0].life == l0 - 2 and me.life == m0 + 2


def test_archivist_monarch_end_step_draw():
    g, me, ops = new_game()
    put(g, real("Archivist of Gondor"), me)
    g.set_monarch(ops[0])
    h = len(ops[0].hand)
    g.emit("each_end_step", active=ops[0])
    run(g)
    assert len(ops[0].hand) == h + 1


def test_fealty_to_the_realm_monarch_controls():
    g, me, ops = new_game()
    v = cr(g, ops[0], "V", 3, 3)
    fe = real("Fealty to the Realm")
    pm = g.move_to_battlefield(fe, me)
    pm.enchanting = v
    pm.card.on_etb(g, me, pm) if False else None
    run(g)
    g.set_monarch(me)
    run(g)
    assert v.controller is me
    g.set_monarch(ops[0])
    run(g)
    assert v.controller is ops[0]


def test_regal_behemoth_land_bonus():
    g, me, ops = new_game()
    give_lands(g, me, 1)
    put(g, real("Regal Behemoth"), me)
    land_pm = next(x for x in me.battlefield if x.card.is_land())
    assert g.monarch is me
    assert max(me.produced(land_pm).values()) == 2


# --------------------------------------------------------------- daño --
def test_damage_prevention_family():
    g, me, ops = new_game()
    put(g, real("Emmara Tandris"), me)
    tk = put(g, creature("Tok", "1", 1, 1), me)
    tk.is_token = True
    g.deal_damage(None, tk, 3)
    run(g)
    assert tk in me.battlefield and tk.damage == 0
    put(g, real("Vigor"), me)
    c = cr(g, me, "C", 2, 2)
    g.deal_damage(None, c, 2)
    assert c.counters.get("+1/+1") == 2 and c.damage == 0


def test_temple_altisaur_and_unbreathing_horde():
    g, me, ops = new_game()
    put(g, real("Temple Altisaur"), me)
    d = cr(g, me, "Dino", 3, 3, subtypes=("Dinosaur",))
    g.deal_damage(None, d, 5)
    assert d.damage == 1
    uh = put(g, real("Unbreathing Horde"), me)
    uh.counters["+1/+1"] = 3
    g.deal_damage(None, uh, 10)
    assert uh.damage == 0 and uh.counters["+1/+1"] == 2


def test_deflecting_palm_reflects():
    g, me, ops = new_game()
    a = cr(g, ops[0], "A", 4, 4)
    real("Deflecting Palm").on_cast_resolve(g, me, [])
    l0, o0 = me.life, ops[0].life
    g.deal_damage(a, me, 4, combat=True)
    run(g)
    assert me.life == l0 and ops[0].life == o0 - 4


def test_weeping_angel_shuffles_blocker():
    g, me, ops = new_game()
    wa = put(g, real("Weeping Angel"), me)
    v = cr(g, ops[0], "V", 1, 5)
    n = len(ops[0].library)
    g.deal_damage(wa, v, 2, combat=True)
    assert v not in ops[0].battlefield and len(ops[0].library) == n + 1
    ops[0].hand.append(creature("Bear", "G", 2, 2))
    give_lands(g, ops[0], 2)
    g.cast(ops[0], ops[0].hand[-1])
    run(g)
    assert not wa.is_creature()


# --------------------------------------------------------------- votos --
def test_councils_judgment_exiles_most_voted():
    g, me, ops = new_game(2)
    big = cr(g, ops[0], "Big", 6, 6)
    small = cr(g, ops[1], "Small", 1, 1)
    real("Council's Judgment").on_cast_resolve(g, me, [])
    run(g)
    assert big not in ops[0].battlefield


def test_tivit_extra_vote_and_dilemma():
    g, me, ops = new_game()
    tv = put(g, real("Tivit, Seller of Secrets"), me)
    # entra: 2 votos de Tivit + 1 del rival = 3 fichas (Clue/Treasure)
    res = [x for x in me.battlefield if x.name in ("Clue", "Treasure")]
    assert len(res) == 3


def test_model_of_unity_scry_after_vote():
    g, me, ops = new_game()
    put(g, real("Model of Unity"), me)
    start = len(g.log_lines)
    real("Truth or Consequences").on_cast_resolve(g, me, [])
    run(g)
    assert any("scry" in ln.lower() or "adivin" in ln.lower() for ln in g.log_lines[start:])


def test_trap_the_trespassers_stuns():
    g, me, ops = new_game()
    v = cr(g, ops[0], "V", 3, 3)
    real("Trap the Trespassers").on_cast_resolve(g, me, [])
    run(g)
    assert v.tapped and v.counters.get("stun") == 2


def test_selvalas_stampede_wild_votes():
    g, me, ops = new_game()
    me.library = [creature("Elk", "G", 2, 2) for _ in range(5)]
    me.hand = []
    real("Selvala's Stampede").on_cast_resolve(g, me, [])
    run(g)
    assert sum(1 for x in me.battlefield if x.name == "Elk") == 1   # lanzador: salvaje; rival: libre


def test_path_planeswalk_vote_runs_effect():
    g, me, ops = new_game()
    c = real("Path of the Enigma")
    h = len(me.hand)
    c.on_cast_resolve(g, me, [me])
    run(g)
    assert len(me.hand) == h + 4


def test_valeyard_doubles_villainous_choice():
    g, me, ops = new_game()
    put(g, real("The Valeyard"), me)
    sh = put(g, real("Midnight Crusader Shuttle"), me)
    a, b2, c3 = cr(g, ops[0], "A", 1, 1), cr(g, ops[0], "B", 1, 1), cr(g, ops[0], "C", 1, 1)
    sh.summoning_sick = False
    sh.temp_creature = True
    attack(g, me, [(sh, ops[0])])
    run(g)
    assert len(ops[0].creatures()) == 1                 # sacrificó dos veces


# ------------------------------------------------------------- monedas --
def test_krarks_thumb_and_okaun():
    g, me, ops = new_game()
    put(g, real("Krark's Thumb"), me)
    ok = put(g, real("Okaun, Eye of Chaos"), me)
    g.rng.seed(3)
    p0 = ok.power
    wins = g.flip_coin(me)
    run(g)
    assert (ok.power == p0 * 2) == wins


def test_planar_chaos_counters_on_lost_flip():
    g, me, ops = new_game()
    put(g, real("Planar Chaos"), me)
    give_lands(g, ops[0], 2)
    lost = 0
    for seed in range(6):
        g.rng.seed(seed)
        ops[0].hand.append(creature(f"Bear{seed}", "G", 2, 2))
        for x in ops[0].battlefield:
            x.tapped = False
        g.cast(ops[0], ops[0].hand[-1])
        run(g)
        if not any(x.name == f"Bear{seed}" for x in ops[0].battlefield):
            lost += 1
    assert 0 < lost < 6


def test_risky_move_changes_hands():
    g, me, ops = new_game()
    rm = put(g, real("Risky Move"), me)
    cr(g, ops[0], "V", 2, 2)
    g.emit("each_upkeep", active=ops[0])
    run(g)
    assert rm.controller is ops[0]


# ------------------------------------------------------------- connive --
def test_connive_triggers_iron_monger_and_glorious_purpose():
    g, me, ops = new_game()
    im = put(g, real("Iron Monger, Sadistic Tycoon"), me)
    gp = put(g, real("Glorious Purpose"), me)
    me.hand = [creature("X", "3", 1, 1)]
    cardsdb._do_connive(g, im, 1)
    run(g)
    assert gp.counters.get("plan") == 1 and im.counters.get("+1/+1", 0) >= 2


def test_glorious_purpose_sixth_counter():
    g, me, ops = new_game()
    gp = put(g, real("Glorious Purpose"), me)
    gp.counters["plan"] = 5
    g.add_counters(gp, "plan", 1)
    run(g)
    assert gp not in me.battlefield and len(me.hand) == 4


# ------------------------------------------------------------ mazmorras --
def test_hama_pashar_rooms_twice_and_loot_dispute_dragon():
    g, me, ops = new_game()
    put(g, real("Hama Pashar, Ruin Seeker"), me)
    put(g, real("Loot Dispute"), me)
    me.dungeon_room = 0
    for _ in range(8):
        g.venture(me)
        run(g)
        if me.dungeons_completed:
            break
    assert me.dungeons_completed == 1
    assert any(x.name == "Dragon" and x.power == 5 for x in me.battlefield)


def test_sefris_ventures_once_per_turn():
    g, me, ops = new_game()
    put(g, real("Sefris of the Hidden Ways"), me)
    r0 = me.dungeon_room
    for _ in range(2):
        c = creature("Dead", "2", 2, 2)
        me.graveyard.append(c)
        g.emit("to_graveyard", player=me, card=c)
        run(g)
    assert me.dungeon_room == r0 + 1


# -------------------------------------------------------------- control --
def test_subjugate_and_dominus():
    g, me, ops = new_game()
    s = cr(g, ops[0], "Small", 2, 2, cost="2")
    b = cr(g, ops[0], "Big", 5, 5, cost="5")
    real("Subjugate the Hobbits").on_cast_resolve(g, me, [])
    assert s.controller is me and b.controller is ops[0]
    put(g, real("Dominus of Fealty"), me)
    g.emit("upkeep", player=me)
    run(g)
    assert b.controller is me and b.has("haste")
    g.end_turn(me)
    assert b.controller is ops[0]


def test_tahngarth_joins_opponent_attack():
    g, me, ops = new_game(2)
    th = put(g, real("Tahngarth, First Mate"), me)
    th.tapped = True
    a = cr(g, ops[0], "A", 2, 2)
    dec = attack(g, ops[0], [(a, ops[1])])
    run(g)
    assert th in dec and th.controller is ops[0] and th.attacking is ops[1]
    g._finish_combat(dec)
    assert th.controller is me


def test_treasure_nabber_steals_mana_artifact():
    g, me, ops = new_game()
    put(g, real("Treasure Nabber"), me)
    from engine import Card
    rock = Card(name="Rock", types={"artifact"}, cost=parse_cost("2"), produces=lambda pm, pl: {"C": 1})
    rk = put(g, rock, ops[0])
    ops[0].pay(Cost(1, ()))
    run(g)
    assert rk.controller is me


# --------------------------------------------------------------- costes --
def _spell(name="S", cost="3", types=("sorcery",), subtypes=(), oracle="Draw a card."):
    from test_parser_corpus import build
    return build(name, "{" + "}{".join(cost) + "}", " ".join(t.capitalize() for t in types)
                 + (" — " + " ".join(subtypes) if subtypes else ""), oracle)


def test_alisaie_second_spell_discount():
    g, me, ops = new_game()
    put(g, real("Alisaie Leveilleur"), me)
    c = _spell(cost="4")
    me.spells_cast_turn = 0
    assert g.effective_cost(me, c).cmc == 4
    me.spells_cast_turn = 1
    assert g.effective_cost(me, c).cmc == 2


def test_arcane_melee_affects_everyone_and_tithe_taker():
    g, me, ops = new_game()
    put(g, real("Arcane Melee"), me)
    s = _spell(cost="4", types=("instant",))
    assert g.effective_cost(ops[0], s).cmc == 2
    put(g, real("Tithe Taker"), me)
    g.active_index = 0
    assert g.effective_cost(ops[0], s).cmc == 3
    g.active_index = 1
    assert g.effective_cost(ops[0], s).cmc == 2


def test_morophon_removes_colored_pips():
    g, me, ops = new_game()
    mo = put(g, real("Morophon, the Boundless"), me)
    mo.chosen_type = "Elf"
    elf = creature("Elfy", "1GG", 2, 2, subtypes=("Elf",))
    ec = g.effective_cost(me, elf)
    assert ec.cmc == 2 and list(ec.pips) == ["G"]


def test_self_reductions():
    g, me, ops = new_game()
    for _ in range(3):
        put(g, creature("Art", "1", 1, 1), ops[0]).card.types.add("artifact")
    ch = real("Cavern-Hoard Dragon")
    assert g.effective_cost(me, ch).cmc == 9 - 3
    li = real("Licia, Sanguine Tribune")
    g.gain_life(me, 4)
    assert g.effective_cost(me, li).cmc == 8 - 4


def test_target_cost_mods_kopala_and_killian():
    g, me, ops = new_game()
    put(g, real("Kopala, Warden of Waves"), me)
    mf = cr(g, me, "Fish", 1, 1, subtypes=("Merfolk",))
    from test_parser_corpus import build
    bolt = build("Shock", "{R}", "Instant", "Shock deals 2 damage to any target.")
    give_lands(g, ops[0], 2, colors=(R,))
    ops[0].hand.append(bolt)
    assert not g.cast(ops[0], bolt, targets=[mf])          # {R} + {2} con 2 tierras: no alcanza
    give_lands(g, ops[0], 1, colors=(R,))
    assert g.cast(ops[0], bolt, targets=[mf])


def test_fluctuator_and_gavi_cycling():
    g, me, ops = new_game()
    put(g, real("Fluctuator"), me)
    c = _spell()
    c.cycling = parse_cost("3")
    assert g.cycling_cost(me, c).cmc == 1
    put(g, real("Gavi, Nest Warden"), me)
    assert g.cycling_cost(me, c).cmc == 0


def test_tezzeret_first_artifact_ability_discount():
    g, me, ops = new_game()
    put(g, real("Tezzeret, Betrayer of Flesh"), me)
    from test_parser_corpus import build
    rock = put(g, build("Rocky", "{2}", "Artifact", "{2}, {T}: Draw a card."), me)
    give_lands(g, me, 1)
    h = len(me.hand)
    assert g.activate_ability(rock, 0)                    # {2} -> {0}
    run(g)
    assert len(me.hand) == h + 1


def test_as_foretold_alt_cost_once_per_turn():
    g, me, ops = new_game()
    af = put(g, real("As Foretold"), me)
    af.counters["time"] = 3
    s1, s2 = _spell("A", cost="3"), _spell("B", cost="3")
    me.hand += [s1, s2]
    assert g.cast(me, s1)
    run(g)
    assert not g.cast(me, s2)                              # sin tierras: el segundo no es gratis


def test_fist_of_suns_and_rooftop_storm():
    g, me, ops = new_game()
    put(g, real("Rooftop Storm"), me)
    z = creature("Zed", "5B", 5, 5, subtypes=("Zombie",))
    assert g.effective_cost(me, z).cmc == 0


def test_replicate_grant_djinn():
    g, me, ops = new_game()
    put(g, real("Djinn Illuminatus"), me)
    give_lands(g, me, 4)
    s = _spell(cost="2")
    me.hand.append(s)
    h = len(me.hand)
    assert g.cast(me, s)
    run(g)
    assert len(me.hand) == h - 1 + 2                       # original + 1 copia


def test_chorus_extra_counters():
    g, me, ops = new_game()
    put(g, real("Chorus of the Conclave"), me)
    give_lands(g, me, 5)
    c = creature("Bear", "2", 2, 2)
    me.hand.append(c)
    assert g.cast(me, c)
    run(g)
    pm = next(x for x in me.battlefield if x.name == "Bear")
    assert pm.counters.get("+1/+1") == 3


def test_eliminate_the_competition_sacrifices_x():
    g, me, ops = new_game()
    give_lands(g, me, 5, colors=(B,))
    t1, t2 = cr(g, me, "T1", 1, 1), cr(g, me, "T2", 1, 1)
    o1, o2 = cr(g, ops[0], "O1", 4, 4), cr(g, ops[0], "O2", 3, 3)
    e = real("Eliminate the Competition")
    me.hand.append(e)
    assert g.cast(me, e)
    run(g)
    assert t1 not in me.battlefield and t2 not in me.battlefield
    assert o1 not in ops[0].battlefield and o2 not in ops[0].battlefield


def test_calamity_reveal_and_exile():
    g, me, ops = new_game()
    give_lands(g, me, 6)
    cal = real("Calamity of the Titans")
    cal.cost = parse_cost("6")
    cal.__dict__["_mc_printed"] = cal.cost
    me.hand += [cal, creature("Ulamog", "10", 10, 10)]
    small = cr(g, ops[0], "Small", 2, 2, cost="3")
    assert g.cast(me, cal)
    run(g)
    assert small not in ops[0].battlefield


def test_magmatic_insight_needs_land_discard():
    g, me, ops = new_game()
    give_lands(g, me, 1, colors=(R,))
    mi = real("Magmatic Insight")
    me.hand = [mi]
    assert not g.cast(me, mi)
    me.hand.append(land("Mountain", [R], basic=True))
    assert g.cast(me, mi)
    run(g)
    assert any(c.name == "Mountain" for c in me.graveyard)


def test_return_the_past_and_wire_surgeons_grants():
    g, me, ops = new_game()
    put(g, real("Return the Past"), me)
    s = _spell(cost="2")
    me.graveyard.append(s)
    g.active_index = 0
    assert g.gy_play_of(me, s).get("mode") == "flashback"
    g.active_index = 1
    assert not g.gy_play_of(me, s)
    put(g, real("Wire Surgeons"), me)
    a = creature("Bot", "3", 3, 3)
    a.types.add("artifact")
    me.graveyard.append(a)
    assert any(ab["label"] == "Encore" for ab in g.gy_abilities_of(me, a))


def test_energy_spent_reduces_blaster_hulk():
    g, me, ops = new_game()
    me.energy = 5
    me.energy -= 3
    assert g.effective_cost(me, real("Blaster Hulk")).cmc == 8 - 3


def test_unbound_flourishing_doubles_x():
    g, me, ops = new_game()
    put(g, real("Unbound Flourishing"), me)
    from test_parser_corpus import build
    hy = build("Hydra", "{X}{G}", "Creature — Hydra", "This creature enters with X +1/+1 counters on it.", 0, 0)
    give_lands(g, me, 3)
    me.hand.append(hy)
    assert g.cast(me, hy, x_value=2)
    run(g)
    pm = next(x for x in me.battlefield if x.name == "Hydra")
    assert pm.counters.get("+1/+1") == 4


def test_kheru_counters_and_steals():
    g, me, ops = new_game()
    from test_parser_corpus import build
    kh = put(g, real("Kheru Spellsnatcher"), me)
    s = _spell("Big", cost="5")
    from engine import StackObject
    g.stack.append(StackObject(ops[0], lambda gg: None, source=s, label="spell:Big"))
    g.emit("turned_face_up", player=me, perm=kh)
    run(g)
    assert s in me.exile_play and s.__dict__.get("_owner_pl") is ops[0]


def test_mocking_doppelganger_goads_namesakes():
    g, me, ops = new_game()
    t = cr(g, ops[0], "Twin", 3, 3)
    md = put(g, real("Mocking Doppelganger"), me)
    assert md.name == "Twin" and t.goaded and me in t.goaders()


def test_pursued_whale_pirates():
    g, me, ops = new_game()
    put(g, real("Pursued Whale"), me)
    pir = [x for x in ops[0].battlefield if x.name == "Pirate"]
    assert pir and pir[0].cant_block and pir[0].card.forced_attack == "own"


def test_athreos_returns_coin_creature():
    g, me, ops = new_game()
    at = put(g, real("Athreos, Shroud-Veiled"), me)
    v = cr(g, ops[0], "V", 3, 3)
    g.emit("end_step", player=me)
    run(g)
    assert v.counters.get("coin") == 1
    g.destroy(v)
    run(g)
    assert any(x.name == "V" for x in me.battlefield)


def test_treasure_nabber_returns_after_next_turn():
    g, me, ops = new_game()
    put(g, real("Treasure Nabber"), me)
    from engine import Card
    rock = Card(name="Rock", types={"artifact"}, cost=parse_cost("2"), produces=lambda pm, pl: {"C": 1})
    rk = put(g, rock, ops[0])
    g.active_index = 1
    ops[0].pay(Cost(1, ()))
    run(g)
    assert rk.controller is me
    g.turn += 1
    g.active_index = 0
    g.begin_turn(me)
    run(g)
    g.end_turn(me)
    assert rk.controller is ops[0]


def test_kros_goad_and_trample_until_next_turn():
    g, me, ops = new_game()
    kr = put(g, real("Kros, Defense Contractor"), me)
    v = cr(g, ops[0], "V", 3, 3)
    g.emit("upkeep", player=me)
    run(g)
    assert v.counters.get("shield") == 1 and v.goaded and v.tapped and v.has("trample")
    me.battlefield.remove(kr)                    # sin Kros no se vuelve a disparar en la mantención
    g.turn += 2
    g.active_index = 0
    g.begin_turn(me)
    assert not v.has("trample")
