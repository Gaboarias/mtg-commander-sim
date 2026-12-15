"""Aproximaciones de reglas corregidas (rama fix-rules). Cada test arma las cartas desde
su oráculo REAL (`cardsdb.local_card`) y corre lógica de juego real."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cardsdb  # noqa: E402
from engine import G, U, B, R, W  # noqa: E402
from cards import creature, land  # noqa: E402
from test_parser_corpus import build, new_game, run, put, give_lands  # noqa: E402,F401

FD = "Criatura boca abajo"


def real(name):
    row = cardsdb.local_card(name)
    assert row is not None, name
    return cardsdb.build_card_from_data(row)


def bear(name="Bear", cost="1G", p=2, t=2, **kw):
    return creature(name, cost, p, t, **kw)


# --------------------------------------------------------------------------- #
# 1. Manifest toma la carta de ARRIBA (el tope de la biblioteca es el final de la lista)
# --------------------------------------------------------------------------- #

def test_manifest_takes_top_card():
    g, me, _ = new_game()
    top = bear("TopBear")
    bottom = bear("BottomBear", p=5, t=5)
    me.library.insert(0, bottom)
    me.library.append(top)
    made = g.manifest(me, 1)
    assert len(made) == 1
    assert made[0].card._real is top
    assert top not in me.library and bottom in me.library
    assert me.library[0] is bottom


def test_manifest_dread_looks_at_top_two():
    g, me, _ = new_game()
    a, b = bear("A"), bear("B", p=4, t=4)
    me.library.insert(0, bear("Bottom", p=9, t=9))
    me.library += [a, b]                      # b arriba, a debajo
    n0 = len(me.library)
    g.manifest(me, 1, dread=True)
    assert len(me.library) == n0 - 2
    assert a not in me.library and b not in me.library
    assert me.library[0].name == "Bottom"
    assert a in me.graveyard                  # se manifiesta la mejor (B); A al cementerio


# --------------------------------------------------------------------------- #
# 2. Evento genérico "attached" (Siona)
# --------------------------------------------------------------------------- #

def _soldiers(pl):
    return [pm for pm in pl.battlefield if pm.is_token and pm.has_subtype("Soldier")]


def test_siona_triggers_on_enter_attached_and_on_reattach():
    g, me, ops = new_game()
    siona = put(g, real("Siona, Captain of the Pyleas"), me)
    b1 = put(g, bear("B1"), me)
    b2 = put(g, bear("B2", p=1, t=1), me)
    n0 = len(_soldiers(me))
    rancor = real("Rancor")
    me.hand.append(rancor)
    give_lands(g, me, 1, (G,))
    assert g.cast(me, rancor, targets=[b1])
    run(g)
    aura = next(pm for pm in me.battlefield if pm.name == "Rancor")
    assert aura.enchanting is not None
    assert len(_soldiers(me)) == n0 + 1       # entró anexada: una sola ficha
    other = b2 if aura.enchanting is b1 else b1
    aura.enchanting = other                   # un efecto la mueve a otra criatura
    run(g)
    assert len(_soldiers(me)) == n0 + 2
    aura.enchanting = other                   # misma criatura: no es "becomes attached"
    run(g)
    assert len(_soldiers(me)) == n0 + 2
    assert siona in me.battlefield


def test_siona_ignores_opponent_creature_host():
    g, me, ops = new_game()
    put(g, real("Siona, Captain of the Pyleas"), me)
    theirs = put(g, bear("Theirs"), ops[0])
    mine = put(g, bear("Mine"), me)
    pac = put(g, real("Pacifism"), me)
    n0 = len(_soldiers(me))
    pac.enchanting = theirs if pac.enchanting is not theirs else mine
    run(g)
    host = pac.enchanting
    assert len(_soldiers(me)) == n0 + (1 if host is mine else 0)


# --------------------------------------------------------------------------- #
# 3. "Whenever ~ becomes untapped" con cualquier enderezar (Immovable Rod)
# --------------------------------------------------------------------------- #

def test_immovable_rod_ventures_on_any_untap():
    g, me, _ = new_game()
    rod = put(g, real("Immovable Rod"), me)
    calls = []
    g.venture = lambda p, *a, **k: calls.append(p)
    rod.tapped = True
    run(g)
    assert calls == []
    rod.tapped = False                        # enderezado fuera del paso de enderezar
    run(g)
    assert calls == [me]
    rod.tapped = False                        # ya estaba enderezado: no dispara
    run(g)
    assert calls == [me]


def test_ninth_doctor_only_in_untap_step():
    g, me, _ = new_game()
    doc = put(g, real("The Ninth Doctor"), me)
    ups = []
    orig = g.emit

    def spy(ev, **kw):
        if ev == "upkeep":
            ups.append(kw.get("player"))
        return orig(ev, **kw)
    g.emit = spy
    doc.tapped = True
    doc.tapped = False                        # fuera del paso de enderezar
    run(g)
    assert ups == []
    doc.tapped = True
    g._in_untap_step = me
    doc.tapped = False
    g._in_untap_step = None
    run(g)
    assert ups == [me]


# --------------------------------------------------------------------------- #
# 4. Contadores de aturdimiento: reemplazan CUALQUIER enderezar; Fear of Sleep Paralysis
# --------------------------------------------------------------------------- #

def test_stun_counter_replaces_any_untap():
    g, me, ops = new_game()
    b = put(g, bear(), ops[0])
    b.tapped = True
    b.counters["stun"] = 1
    b.tapped = False                          # un efecto "untap target creature"
    assert b.tapped and b.counters["stun"] == 0
    b.tapped = False
    assert not b.tapped


def test_fear_of_sleep_paralysis_locks_every_untap():
    g, me, ops = new_game()
    put(g, real("Fear of Sleep Paralysis"), me)
    b = put(g, bear(), ops[0])
    b.tapped = True
    b.counters["stun"] = 1
    b.tapped = False                          # efecto de enderezar fuera del paso
    assert b.tapped and b.counters["stun"] == 1
    mine = put(g, bear("Mine"), me)           # mis permanentes: el contador sí se quita
    mine.tapped = True
    mine.counters["stun"] = 1
    mine.tapped = False
    assert mine.tapped and mine.counters["stun"] == 0


# --------------------------------------------------------------------------- #
# 5. Eventos de exilio en todos los caminos (Hero of Bretagard, The War Doctor)
# --------------------------------------------------------------------------- #

def test_war_doctor_counts_every_exile_path():
    g, me, ops = new_game()
    wd = put(g, real("The War Doctor"), me)
    o = ops[0]
    o.graveyard.append(bear("G1"))
    g.leave_graveyard(o, o.graveyard[-1])              # desde el cementerio
    run(g)
    assert wd.counters.get("time", 0) == 1
    c = o.library.pop()
    o.exile.append(c)                                   # desde la biblioteca (efecto a mano)
    run(g)
    assert wd.counters.get("time", 0) == 2
    h = bear("InHand")
    o.hand.append(h)
    o.hand.remove(h)
    o.exile_play.append(h)                              # desde la mano a "jugable desde el exilio"
    run(g)
    assert wd.counters.get("time", 0) == 3
    o.exile.remove(c)
    o.impulse.append(c)                                 # cambio de sublista: no es un exilio nuevo
    run(g)
    assert wd.counters.get("time", 0) == 3
    v = put(g, bear("Victim"), o)
    g.exile_permanent(v, "test")                        # desde el campo
    run(g)
    assert wd.counters.get("time", 0) == 4
    tok = g.move_to_battlefield(bear("Tok"), o, is_token=True)
    g.exile_permanent(tok, "test")                      # una ficha no es una carta
    run(g)
    assert wd.counters.get("time", 0) == 4
    # dos cartas en la misma tanda: "one or more" -> un solo contador
    o.exile.extend([o.library.pop(), o.library.pop()])
    run(g)
    assert wd.counters.get("time", 0) == 5


def test_hero_of_bretagard_hand_exile_counts_cards():
    g, me, ops = new_game()
    hero = put(g, real("Hero of Bretagard"), me)
    a, b = bear("A"), bear("B")
    me.hand += [a, b]
    me.hand.remove(a)
    me.hand.remove(b)
    me.exile.extend([a, b])                             # dos cartas desde mi mano
    run(g)
    assert hero.counters.get("+1/+1", 0) == 2
    c = me.library.pop()
    me.exile.append(c)                                  # desde la biblioteca: no cuenta
    run(g)
    assert hero.counters.get("+1/+1", 0) == 2
    x = bear("OppHand")
    ops[0].hand.append(x)
    ops[0].hand.remove(x)
    ops[0].exile.append(x)                              # de la mano de OTRO: no cuenta
    run(g)
    assert hero.counters.get("+1/+1", 0) == 2


def test_hero_of_bretagard_blink_path_counts():
    g, me, ops = new_game()
    hero = put(g, real("Hero of Bretagard"), me)
    v = put(g, bear("V"), ops[0])
    g._fx_controller = me                               # una habilidad mía lo exilia sin exile_permanent
    ops[0].battlefield.remove(v)
    ops[0].exile.append(v.card)
    g.note_perm_exiled(v)
    g._fx_controller = None
    run(g)
    assert hero.counters.get("+1/+1", 0) == 1


def test_rest_in_peace_discard_counts_as_from_hand():
    g, me, ops = new_game()
    put(g, real("Rest in Peace"), me)
    hero = put(g, real("Hero of Bretagard"), me)
    c = bear("Disc")
    me.hand.append(c)
    me.hand.remove(c)
    g.discard_card(me, c)
    run(g)
    assert c in me.exile and hero.counters.get("+1/+1", 0) == 1


# --------------------------------------------------------------------------- #
# 6. Las habilidades disparadas anuncian sus objetivos (Frost Titan, Mariner, Sliver, Parnesse)
# --------------------------------------------------------------------------- #

def test_frost_titan_taxes_opponent_etb_trigger():
    g, me, ops = new_game()
    ft = put(g, real("Frost Titan"), me)
    put(g, real("Flametongue Kavu"), ops[0])       # sin maná: no paga {2}
    assert ft.damage == 0
    g2, me2, ops2 = new_game()
    ft2 = put(g2, real("Frost Titan"), me2)
    give_lands(g2, ops2[0], 2)
    put(g2, real("Flametongue Kavu"), ops2[0])     # paga {2}: el daño se hace
    assert ft2.damage == 4
    assert sum(1 for pm in ops2[0].battlefield if pm.tapped and pm.card.is_land()) == 2


def test_unsettled_mariner_counters_death_trigger_targeting_me():
    g, me, ops = new_game()
    put(g, real("Unsettled Mariner"), me)
    ga = put(g, real("Goblin Arsonist"), ops[0])
    l0 = me.life
    g.to_graveyard(ga, "test")
    run(g)
    assert me.life == l0                            # el disparo se contrarrestó (no pagó {1})


def test_parnesse_life_tax_on_trigger():
    g, me, ops = new_game()
    put(g, real("Parnesse, the Subtle Brush"), me)
    ga = put(g, real("Goblin Arsonist"), ops[0])
    l0, o0 = me.life, ops[0].life
    g.to_graveyard(ga, "test")
    run(g)
    assert ops[0].life == o0 - 4 and me.life == l0 - 1   # pagó 4 de vida: el daño se hace


def test_diffusion_sliver_protects_slivers_from_etb_trigger():
    g, me, ops = new_game()
    ds = put(g, real("Diffusion Sliver"), me)
    put(g, real("Frost Titan"), ops[0])             # "tap target permanent" del rival, sin {2}
    assert not ds.tapped
    g2, me2, ops2 = new_game()
    ds2 = put(g2, real("Diffusion Sliver"), me2)
    give_lands(g2, ops2[0], 2)
    put(g2, real("Frost Titan"), ops2[0])           # paga {2}: se gira
    assert ds2.tapped


def test_frost_titan_attack_trigger_is_announced_on_stack():
    g, me, ops = new_game()
    ds = put(g, real("Diffusion Sliver"), me)
    oft = put(g, real("Frost Titan"), ops[0])
    ds.tapped = False
    cb = oft.card.triggers["attacks"]
    g.stack.append(__import__("engine").StackObject(
        ops[0], (lambda gg: gg._run_trigger(cb, oft, {})), source=oft,
        label="trigger:attacks:Frost Titan", kind="trigger", perm=oft))
    run(g)
    assert not ds.tapped                            # disparo de ataque contrarrestado


def test_own_trigger_not_taxed_by_own_ward_like():
    g, me, ops = new_game()
    put(g, real("Unsettled Mariner"), me)
    ga = put(g, real("Goblin Arsonist"), me)
    o0 = ops[0].life
    g.to_graveyard(ga, "test")
    run(g)
    assert ops[0].life == o0 - 1


# --------------------------------------------------------------------------- #
# 7. Las copias de una habilidad activada conservan su X
# --------------------------------------------------------------------------- #

def test_battlemage_bracers_copy_keeps_x():
    g, me, ops = new_game()
    cr = put(g, real("Crypt Rats"), me)
    br = put(g, real("Battlemage's Bracers"), me)
    br.enchanting = cr
    give_lands(g, me, 3, (B,))
    o0 = ops[0].life
    assert g.activate_ability(cr, 0, x=2)          # paga {2} de X + {1} de la copia
    run(g)
    assert o0 - ops[0].life == 4                     # original 2 + copia 2


def test_copy_ability_on_stack_keeps_x():
    g, me, ops = new_game()
    cr = put(g, real("Crypt Rats"), me)
    give_lands(g, me, 2, (B,))
    o0 = ops[0].life
    g._after_stack_push = lambda *a, **k: True          # dejarla en la pila (ventana de respuesta)
    assert g.activate_ability(cr, 0, x=2)
    obj = next(o for o in g.stack if o.kind == "ability")
    g.copy_ability_on_stack(obj, me)
    run(g)
    assert o0 - ops[0].life == 4


def test_copy_last_ability_keeps_x():
    g, me, ops = new_game()
    cr = put(g, real("Crypt Rats"), me)
    give_lands(g, me, 3, (B,))
    o0 = ops[0].life
    assert g.activate_ability(cr, 0, x=3)
    run(g)
    assert o0 - ops[0].life == 3
    g.copy_last_ability(me)                          # Strionic: re-ejecuta con el mismo X
    assert o0 - ops[0].life == 6


# --------------------------------------------------------------------------- #
# 8. Ground Seal / Dennick: las cartas en cementerios no pueden ser objetivo (caminos genéricos)
# --------------------------------------------------------------------------- #

def _gd_returns(seal):
    g, me, ops = new_game()
    if seal:
        put(g, real(seal), me)
    bd = bear("Dead")
    me.graveyard.append(bd)
    put(g, real("Gravedigger"), me)                 # "return TARGET creature card": dirigido
    return bd in me.hand


def test_ground_seal_blocks_targeted_gy_etb():
    assert _gd_returns(None)
    assert not _gd_returns("Ground Seal")
    assert not _gd_returns("Dennick, Pious Apprentice")


def test_ground_seal_blocks_gy_target_spell_and_ability():
    g, me, ops = new_game()
    bd = bear("Dead")
    me.graveyard.append(bd)
    rd = real("Raise Dead")
    me.hand.append(rd)
    give_lands(g, me, 2, (B,))
    seal = put(g, real("Ground Seal"), me)
    assert not g.cast(me, rd, targets=[bd])         # sin objetivos legales: no se lanza
    oo = put(g, real("Scavenging Ooze"), me)
    oo.summoning_sick = False
    assert not g.activate_ability(oo, 0, targets=[bd])
    g.to_graveyard(seal, "test")                    # sin Ground Seal vuelve a poder
    run(g)
    assert g.cast(me, rd, targets=[bd])
    run(g)
    assert bd in me.hand


def test_ground_seal_allows_untargeted_gy_effects():
    g, me, ops = new_game()
    put(g, real("Ground Seal"), me)
    bd = bear("Dead")
    me.graveyard.append(bd)
    eff = cardsdb._effect_any("Return a creature card from your graveyard to your hand.")
    eff(g, me)
    run(g)
    assert bd in me.hand                            # no dirigido: sí funciona


# --------------------------------------------------------------------------- #
# 9. Strong Back: el descuento es por OBJETIVO (solo si el Aura apunta a la criatura encantada)
# --------------------------------------------------------------------------- #

def _strong_back_setup():
    g, me, ops = new_game()
    host = put(g, bear("Host"), me)
    other = put(g, bear("Other"), me)
    sb = put(g, real("Strong Back"), me)
    if sb.enchanting is not host:
        sb.enchanting = host
    return g, me, ops, host, other


def test_strong_back_discount_only_when_targeting_host():
    g, me, ops, host, other = _strong_back_setup()
    pac = real("Pacifism")                          # {1}{W}
    me.hand += [pac]
    give_lands(g, me, 1, (W,))                      # 1 maná: Pacifism sólo con descuento
    assert not g.cast(me, pac, targets=[other])     # a otra criatura: paga {1}{W} completo
    assert pac in me.hand
    assert g.cast(me, pac, targets=[host])          # a la encantada: {1} menos
    run(g)
    pm = next(p for p in me.battlefield if p.name == "Pacifism")
    assert pm.enchanting is host                    # se anexa a lo que apuntó


def test_strong_back_no_discount_without_target_and_no_commit():
    g, me, ops, host, other = _strong_back_setup()
    rancor = real("Rancor")                         # {G}
    assert g.effective_cost(me, rancor).cmc == 1    # sin objetivo: sin descuento ni huésped fijado
    assert "_aura_host_pref" not in rancor.__dict__
    theirs = put(g, bear("Theirs", p=5, t=5), ops[0])
    pac = real("Pacifism")
    me.hand.append(pac)
    give_lands(g, me, 2, (W,))
    assert g.cast(me, pac, targets=[theirs])        # Aura dañina al rival: coste completo
    run(g)
    pm = next(p for p in me.battlefield if p.name == "Pacifism")
    assert pm.enchanting is theirs
    assert sum(1 for p in me.battlefield if p.card.is_land() and p.tapped) == 2


# --------------------------------------------------------------------------- #
# 10. Inversion Behemoth: intercambio de F/R en la capa 7e (sigue valiendo si cambian)
# --------------------------------------------------------------------------- #

def test_inversion_behemoth_switch_is_layer_7e():
    g, me, ops = new_game()
    ib = put(g, real("Inversion Behemoth"), me)        # 2/9
    ib.summoning_sick = False
    g.emit("begin_combat", player=me)
    run(g)
    assert (ib.power, ib.toughness) == (9, 2)
    ib.temp_pt[0] += 3                                  # +3/+0 después del intercambio
    assert (ib.power, ib.toughness) == (9, 5)           # se aplica antes del 7e: queda 9/5
    ib.counters["+1/+1"] = 1
    assert (ib.power, ib.toughness) == (10, 6)
    g.turn += 1                                         # fin del turno: deja de aplicarse
    assert (ib.power, ib.toughness) == (6, 10)


def test_switch_target_creature_twice_cancels():
    g, me, ops = new_game()
    b = put(g, bear("Wall", p=0, t=4), me)
    g.switch_pt(b)
    assert (b.power, b.toughness) == (4, 0) or b not in me.battlefield
    b2 = put(g, bear("Wall2", p=1, t=4), me)
    g.switch_pt(b2)
    g.switch_pt(b2)
    assert (b2.power, b2.toughness) == (1, 4)


# --------------------------------------------------------------------------- #
# 11. Cacophony Unleashed: legendaria mientras está animada
# 12. Ghouls' Night Out: Zombies NEGROS además de sus otros colores
# --------------------------------------------------------------------------- #

def test_cacophony_unleashed_is_legendary_while_animated():
    g, me, ops = new_game()
    cu = put(g, real("Cacophony Unleashed"), me)
    assert cu.is_creature() and (cu.power, cu.toughness) == (6, 6)
    assert cu.card.is_legendary()
    assert cu.has_subtype("God") and cu.has("menace") and cu.has("deathtouch")
    g.turn += 1                                     # fin del turno: deja de ser legendaria
    assert not cu.card.is_legendary() and (cu.power, cu.toughness) == (0, 0)


def test_ghouls_night_out_makes_black_zombies():
    from engine import _obj_colors
    g, me, ops = new_game()
    gw = bear("GreenThing")                         # {1}{G}
    ops[0].graveyard.append(gw)
    gno = real("Ghouls' Night Out")
    me.hand.append(gno)
    give_lands(g, me, 5, (B,))
    assert g.cast(me, gno)
    run(g)
    pm = next(p for p in me.battlefield if p.card is gw)
    assert pm.has_subtype("Zombie")
    assert _obj_colors(pm.card) == {"G", "B"}
    assert cardsdb._pm_cols(pm) == {"G", "B"}
    g.to_graveyard(pm, "test")                      # fuera del campo vuelve a ser solo verde
    run(g)
    assert _obj_colors(gw) == {"G"}


# --------------------------------------------------------------------------- #
# 13. Graywater's Fixer: cada ficha de encore ataca al rival que le tocó
# --------------------------------------------------------------------------- #

def test_graywaters_fixer_encore_tokens_attack_assigned_opponent():
    g, me, ops = new_game(n_opp=2)
    put(g, real("Graywater's Fixer"), me)
    rogue = creature("Outlaw Rogue", "2B", 3, 3, subtypes=("Rogue",))
    me.graveyard.append(rogue)
    g.sba()
    give_lands(g, me, 3, (B,))
    g.active_index = g.players.index(me)
    assert g.activate_gy_ability(me, rogue, 0)
    run(g)
    toks = [pm for pm in me.battlefield if pm.is_token and pm.name == "Outlaw Rogue"]
    assert len(toks) == 2
    want = {id(t): t._forced_def[1] for t in toks}
    assert {want[id(t)] for t in toks} == set(ops)
    # el bot quiere mandarlas todas al mismo rival: cada una va al suyo
    decl = g._declare_attackers(me, [(t, ops[0]) for t in toks])
    assert len(decl) == 2
    assert {id(t): t.attacking for t in toks} == want


# --------------------------------------------------------------------------- #
# 14. The Warring Triad: el maná lo agrega el jugador OBJETIVO (no es habilidad de maná)
# --------------------------------------------------------------------------- #

def test_warring_triad_mana_goes_to_target_player():
    g, me, ops = new_game()
    wt = put(g, real("The Warring Triad"), me)
    assert wt.card.produces is None                 # no es fuente de maná propia
    assert me.available_mana() == 0
    n0 = len(me.library)
    assert g.activate_ability(wt, 0, targets=[ops[0]])
    run(g)
    assert ops[0].mana_pool == 1 and me.mana_pool == 0
    assert len(me.library) == n0 - 1 and len(me.graveyard) == 1 and wt.tapped
    wt.tapped = False
    me.library = []
    assert not g.activate_ability(wt, 0, targets=[me])   # sin carta que moler: no se puede pagar


def test_warring_triad_bot_targets_itself():
    g, me, ops = new_game()
    wt = put(g, real("The Warring Triad"), me)
    assert g.activate_ability(wt, 0)
    run(g)
    assert me.mana_pool == 1


# --------------------------------------------------------------------------- #
# 15. Sudden Substitution: el hechizo robado conserva sus reglas (buyback, X, objetivos nuevos)
# --------------------------------------------------------------------------- #

def _hold_stack(g):
    g._after_stack_push = lambda *a, **k: True       # ventana de respuesta: queda en la pila


def test_sudden_substitution_stolen_spell_keeps_buyback():
    g, me, ops = new_game()
    o = ops[0]
    mine = put(g, bear("MyBear"), me)
    theirs = put(g, bear("TheirBear", p=3, t=3), o)
    cap = real("Capsize")
    cap.__dict__["_owner_pl"] = o                    # dueño (lo pone el mazo en una partida real)
    o.hand.append(cap)
    give_lands(g, o, 6, (U,))
    give_lands(g, me, 4, (U,))
    _hold_stack(g)
    assert g.cast(o, cap, targets=[mine])            # paga buyback (puede: 6 maná)
    assert cap._buyback_used
    obj = next(x for x in g.stack if x.source is cap)
    ss = real("Sudden Substitution")
    me.hand.append(ss)
    assert g.cast(me, ss, targets=[obj, mine])
    del g._after_stack_push
    run(g)
    assert mine.controller is o                      # el intercambio de control
    assert theirs.card in o.hand                     # resolvió para mí con un objetivo nuevo
    assert cap in o.hand                             # buyback: a la mano de su DUEÑO
    assert cap not in me.hand and cap not in o.graveyard


def test_sudden_substitution_stolen_rebound_spell_goes_to_owner_graveyard():
    g, me, ops = new_game()
    o = ops[0]
    mine = put(g, bear("MyBear"), me)
    st = real("Staggershock")
    st.__dict__["_owner_pl"] = o
    o.hand.append(st)
    give_lands(g, o, 3, (R,))
    give_lands(g, me, 4, (U,))
    _hold_stack(g)
    assert g.cast(o, st, targets=[mine])
    obj = next(x for x in g.stack if x.source is st)
    ss = real("Sudden Substitution")
    me.hand.append(ss)
    l0 = o.life
    assert g.cast(me, ss, targets=[obj, mine])
    del g._after_stack_push
    run(g)
    # resuelve para mí con objetivos nuevos; no lo lancé desde MI mano: sin rebound
    assert st in o.graveyard and not any(c is st for _p, c in g.rebound)
    assert o.life == l0 - 2 or any(pm.damage == 2 for pm in o.battlefield)


# --------------------------------------------------------------------------- #
# 16. Arterial Alchemy: una ficha de Blood por cada rival
# --------------------------------------------------------------------------- #

def test_arterial_alchemy_one_blood_per_opponent():
    g, me, ops = new_game(n_opp=3)
    put(g, real("Arterial Alchemy"), me)
    blood = [pm for pm in me.battlefield if pm.is_token and pm.name == "Blood"]
    assert len(blood) == 3
    ops[0].lost = True
    g2, me2, ops2 = new_game(n_opp=1)
    put(g2, real("Arterial Alchemy"), me2)
    assert sum(1 for pm in me2.battlefield if pm.is_token and pm.name == "Blood") == 1


# --------------------------------------------------------------------------- #
# 17. Rayami: protección dinámica de las cartas exiliadas con contador de sangre
# --------------------------------------------------------------------------- #

def test_rayami_gains_protection_from_blood_exiled_cards():
    g, me, ops = new_game()
    ray = put(g, real("Rayami, First of the Fallen"), me)
    assert "black" not in ray.protections()
    wk = put(g, real("White Knight"), ops[0])        # first strike, protection from black
    g.destroy(wk, "test")
    run(g)
    assert wk.card in ops[0].exile
    assert "black" in ray.protections() and ray.has("first_strike")
    ops[0].exile.remove(wk.card)                     # deja el exilio: se pierde
    assert "black" not in ray.protections() and not ray.has("first_strike")


# --------------------------------------------------------------------------- #
# 18. Me, the Immortal / Skullbriar: los contadores siguen a la carta salvo mano/biblioteca
# --------------------------------------------------------------------------- #

def _sk_with_counters(g, me, n=2):
    sk = real("Skullbriar, the Walking Grave")
    pm = put(g, sk, me)
    g.add_counters(pm, "+1/+1", n)
    return sk, pm


def test_skullbriar_keeps_counters_through_graveyard_and_exile():
    g, me, ops = new_game()
    sk, pm = _sk_with_counters(g, me)
    g.destroy(pm, "test")
    run(g)
    assert sk in me.graveyard
    me.graveyard.remove(sk)
    me.exile.append(sk)                              # cementerio -> exilio: siguen
    me.exile.remove(sk)
    pm2 = put(g, sk, me)
    assert pm2.counters.get("+1/+1") == 2


def test_skullbriar_graveyard_to_hand_to_battlefield_clears():
    g, me, ops = new_game()
    sk, pm = _sk_with_counters(g, me)
    g.destroy(pm, "test")
    run(g)
    me.graveyard.remove(sk)
    me.hand.append(sk)                               # cementerio -> mano: se pierden
    me.hand.remove(sk)
    pm2 = put(g, sk, me)                             # y no vuelven al entrar desde la mano
    assert not pm2.counters.get("+1/+1")


def test_me_the_immortal_library_and_bounce_clear():
    g, me, ops = new_game()
    mi = real("Me, the Immortal")
    pm = put(g, mi, me)
    g.add_counters(pm, "+1/+1", 3)
    assert cardsdb._bounce_pm(g, pm)                 # al campo -> mano
    assert mi in me.hand
    me.hand.remove(mi)
    pm2 = put(g, mi, me)
    assert not pm2.counters.get("+1/+1")
    g.add_counters(pm2, "+1/+1", 1)
    g.destroy(pm2, "test")
    run(g)
    me.graveyard.remove(mi)
    me.library.append(mi)                            # cementerio -> biblioteca: se pierden
    me.library.remove(mi)
    pm3 = put(g, mi, me)
    assert not pm3.counters.get("+1/+1")


# --------------------------------------------------------------------------- #
# 19. Berserker's Frenzy (15–20), Arena of Glory, Secret Arcade, Share the Spoils
# --------------------------------------------------------------------------- #

def test_berserkers_frenzy_high_roll_caster_chooses_blocks():
    g, me, ops = new_game()
    bf = real("Berserker's Frenzy")
    g.active_index = g.players.index(me)
    import fx_e
    _r0 = fx_e._roll
    fx_e._roll = lambda gg, pl, n: 18                # 15—20
    try:
        bf.on_cast_resolve(g, me, [])
    finally:
        fx_e._roll = _r0
    ch = g.combat_chooser("block", ops[0])
    assert ch is not None                            # elijo cómo bloquea el rival este turno
    assert g.combat_chooser("block", me) is None     # mis propios bloqueos: como siempre
    atk = put(g, bear("Atk", p=4, t=4), me)
    blk = put(g, bear("Chump", p=1, t=1), ops[0])
    pairs = ch(g, ops[0], [atk])
    assert pairs == [(atk, blk)]                     # bloqueo suicida elegido por mí


def test_arena_of_glory_exert_haste_survives_land_leaving():
    g, me, ops = new_game()
    ar = put(g, real("Arena of Glory"), me)
    cr = bear("Hasty", cost="2R", p=3, t=3)
    cr._mana_sources = [ar]
    cr._colors_spent = ["R", "R", "R"]
    g.emit("cast", player=me, card=cr)
    run(g)
    assert ar.exerted
    g.to_graveyard(ar, "test")                       # la tierra se va antes de que resuelva
    pm = g.move_to_battlefield(cr, me)
    assert pm.has("haste")


def test_secret_arcade_types_apply_without_delay():
    g, me, ops = new_game()
    put(g, real("Secret Arcade"), me)
    put(g, real("Eidolon of Blossoms"), me)          # constelación: entra un encantamiento -> robar
    h0 = len(me.hand)
    b = g.move_to_battlefield(bear("B"), me)
    assert "enchantment" in b.card.types             # ya al entrar (antes de sus disparos)
    run(g)
    assert len(me.hand) == h0 + 1
    g.to_graveyard(b, "test")
    assert "enchantment" not in b.card.types         # fuera del campo deja de serlo


def test_share_the_spoils_no_per_turn_limit_and_lost_owner():
    g, me, ops = new_game(n_opp=2)
    ops[0].library.append(bear("SpoilA"))
    ops[1].library.append(bear("SpoilC"))
    me.library.append(bear("SpoilB"))
    g.active_index = g.players.index(me)
    put(g, real("Share the Spoils"), me)
    g.sba()
    give_lands(g, me, 6)
    names = {c.name for c in me.exile_play}
    assert {"SpoilA", "SpoilB", "SpoilC"} <= names
    a = next(c for c in me.exile_play if c.name == "SpoilA")
    b = next(c for c in me.exile_play if c.name == "SpoilB")
    assert g.play_from_exile(me, a)
    run(g)
    g.sba()
    assert g.play_from_exile(me, b)                  # otro hechizo el mismo turno
    run(g)
    ops[1].lost = True
    g.sba()
    assert not any(c.name == "SpoilC" for c in me.exile_play)


# --------------------------------------------------------------------------- #
# 20. Planechase no existe aquí: Will of the Planeswalkers / Ichor Elixir / Susan / TARDIS no hacen nada raro
# --------------------------------------------------------------------------- #

def test_planechase_cards_are_harmless():
    g, me, ops = new_game()
    ie = put(g, real("Ichor Elixir"), me)
    assert ie.card.produces(ie, me) == {"C": 2}
    sf = put(g, real("Susan Foreman"), me)
    assert sf.card.produces(sf, me) == {"G": 1}
    fp = put(g, real("Fractured Powerstone"), me)
    ab = next(a for a in fp.card.activated_abilities if "planar" in a["label"].lower())
    assert ab["ai_if"](g, fp) is False               # el bot no la gasta
    pe = real("Path of the Enigma")                  # draw 4 + Will of the Planeswalkers (sin efecto)
    me.hand.append(pe)
    give_lands(g, me, 5, (U,))
    h0 = len(me.hand)
    assert g.cast(me, pe, targets=[me])
    run(g)
    assert len(me.hand) == h0 - 1 + 4
    tardis = put(g, real("TARDIS"), me)
    put(g, real("The Ninth Doctor"), me)             # Time Lord
    cb = tardis.card.triggers["attacks"]
    cb(g, tardis)
    assert any(e["label"] and "cascada" in e["label"] for e in g.temp_triggers)
