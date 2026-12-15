"""Decisiones del humano que antes tomaba el motor solo (y su contraparte en los
bots): elegir atacantes/bloqueadores ajenos (Master Warcraft, Odric), "asignar
como si no estuviera bloqueada" (Ruxa, Siege Behemoth), costes con elección
(Curie, Primordial Mist, Night Soil, Void Attendant), reemplazos que preguntan
ANTES de crear las fichas (Jinnie Fay, Esix), ventanas de prioridad en pasos de
combate (Desert, Emissary of Grudges, Guardian Archon, Stalking Leonin, Mirror
Match, Elsha of the Infinite) y la habilidad de una carta suspendida (Greater
Gargadon)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import G, R, U, W  # noqa: E402
from cards import creature, land  # noqa: E402
from policy import Policy  # noqa: E402
from test_parser_corpus import build, new_game, run, put, give_lands  # noqa: E402

ORACLE = {
    "Master Warcraft": ("{2}{R/W}{R/W}", "Instant", "Cast this spell only before attackers are declared.\n"
                        "You choose which creatures attack this turn.\nYou choose which creatures block this turn "
                        "and how those creatures block.", None, None),
    "Odric, Master Tactician": ("{2}{W}{W}", "Legendary Creature — Human Soldier",
                                "First strike\nWhenever Odric and at least three other creatures attack, you choose "
                                "which creatures block this combat and how those creatures block.", 3, 4),
    "Ruxa, Patient Professor": ("{2}{G}{G}", "Legendary Creature — Bear Druid",
                                "Whenever Ruxa enters or attacks, return target creature card with no abilities "
                                "from your graveyard to your hand.\nCreatures you control with no abilities get "
                                "+1/+1.\nFor each creature you control with no abilities, you may have that "
                                "creature assign its combat damage as though it weren't blocked.", 4, 4),
    "Siege Behemoth": ("{5}{G}{G}", "Creature — Beast",
                       "Hexproof\nAs long as this creature is attacking, for each creature you control, you may "
                       "have that creature assign its combat damage as though it weren't blocked.", 7, 4),
    "Curie, Emergent Intelligence": ("{1}{U}", "Legendary Artifact Creature — Robot",
                                     "Whenever Curie deals combat damage to a player, draw cards equal to its base "
                                     "power.\n{1}{U}, Exile another nontoken artifact creature you control: Curie "
                                     "becomes a copy of the exiled creature, except it has \"Whenever this creature "
                                     "deals combat damage to a player, draw cards equal to its base power.\"", 1, 3),
    "Primordial Mist": ("{4}{U}", "Enchantment",
                        "At the beginning of your end step, you may manifest the top card of your library. (Put it "
                        "onto the battlefield face down as a 2/2 creature. Turn it face up any time for its mana "
                        "cost if it's a creature card.)\nExile a face-down permanent you control face up: You may "
                        "play that card this turn. (You still pay its costs. Timing rules still apply.)", None, None),
    "Night Soil": ("{G}{G}", "Enchantment", "{1}, Exile two creature cards from a single graveyard: Create a 1/1 "
                   "green Saproling creature token.", None, None),
    "Void Attendant": ("{2}{G}", "Creature — Eldrazi Processor",
                       "Devoid (This card has no color.)\n{1}{G}, Put a card an opponent owns from exile into that "
                       "player's graveyard: Create a 1/1 colorless Eldrazi Scion creature token. It has "
                       "\"Sacrifice this token: Add {C}.\"", 2, 3),
    "Jinnie Fay, Jetmir's Second": ("{R/G}{G}{G/W}", "Legendary Creature — Elf Druid",
                                    "If you would create one or more tokens, you may instead create that many 2/2 "
                                    "green Cat creature tokens with haste or that many 3/1 green Dog creature tokens "
                                    "with vigilance.", 3, 3),
    "Esix, Fractal Bloom": ("{4}{G}{U}", "Legendary Creature — Fractal",
                            "Flying\nThe first time you would create one or more tokens during each of your turns, "
                            "you may instead choose a creature other than Esix and create that many tokens that are "
                            "copies of that creature.", 4, 4),
    "Desert": ("", "Land — Desert", "{T}: Add {C}.\n{T}: This land deals 1 damage to target attacking creature. "
               "Activate only during the end of combat step.", None, None),
    "Emissary of Grudges": ("{5}{R}", "Creature — Efreet",
                            "Flying, haste\nAs this creature enters, secretly choose an opponent.\nReveal the player "
                            "you chose: Choose new targets for target spell or ability if it's controlled by the "
                            "chosen player and if it targets you or a permanent you control. Activate only once.",
                            6, 5),
    "Guardian Archon": ("{4}{W}{W}", "Creature — Archon",
                        "Flying\nAs this creature enters, secretly choose an opponent.\nReveal the player you chose: "
                        "You and target permanent you control each gain protection from the chosen player until end "
                        "of turn. Activate only once.", 5, 5),
    "Stalking Leonin": ("{2}{W}", "Creature — Cat Archer",
                        "When this creature enters, secretly choose an opponent.\nReveal the player you chose: Exile "
                        "target creature that's attacking you if it's controlled by the chosen player. Activate only "
                        "once.", 3, 3),
    "Mirror Match": ("{4}{U}{U}", "Instant",
                     "Cast this spell only during the declare blockers step.\nFor each creature attacking you or a "
                     "planeswalker you control, create a token that's a copy of that creature and that's blocking "
                     "that creature. Exile those tokens at end of combat.", None, None),
    "Elsha of the Infinite": ("{2}{U}{R}{W}", "Legendary Creature — Djinn Monk",
                              "Prowess\nYou may look at the top card of your library any time.\nYou may cast "
                              "noncreature spells from the top of your library. If you cast a spell this way, you may "
                              "cast it as though it had flash.", 4, 4),
    "Greater Gargadon": ("{9}{R}", "Creature — Beast",
                         "Suspend 10—{R}\nSacrifice an artifact, creature, or land: Remove a time counter from this "
                         "card. Activate only if this card is suspended.", 9, 7),
}


def card(name):
    cost, tl, text, p, t = ORACLE[name]
    return build(name, cost, tl, text, p, t)


def _choose(g, label):
    ch = g.pending_choice
    assert ch is not None, "no hay decisión pendiente"
    idx = next(o["i"] for o in ch["options"] if label in o["name"])
    g.pending_choice = None
    ch["_apply"](idx)


# -- partida interactiva controlada ---------------------------------------- #
def _ig(n_opp=1):
    import interactive
    ig = interactive.from_registered(["lorehold"] + ["kang"] * n_opp, seed=3)
    ig.keep([])
    for pl in ig.players:
        pl.battlefield = []
        pl.hand = []
        pl.graveyard = []
        pl.exile = []
        pl.command = []
        pl.library = [land("Forest", [G], basic=True) for _ in range(30)]
        if pl is not ig.human():
            pl.policy.main_phase = lambda *a, **k: None
            pl.policy.declare_attackers = lambda g, p: []
            pl.policy.declare_blockers = lambda g, p, inc: []
    me = ig.human()
    return ig, ig.g, me, [p for p in ig.players if p is not me]


def _hput(ig, c, pl, pick=None):
    """Pone `c` en juego para `pl` (resolviendo la elección de su ETB si la hay)."""
    pm = put(ig.g, c, pl)
    while ig.g.pending_choice is not None:
        ch = ig.g.pending_choice
        idx = next((o["i"] for o in ch["options"] if pick and pick in o["name"]), ch["options"][0]["i"])
        ig.resolve_choice(idx)
    pm.summoning_sick = False
    return pm


def _attack_me(bot, me, who=None):
    bot.policy.declare_attackers = lambda g, p: [(a, me) for a in p.creatures() if who is None or a.name in who]


# ========================================================================= #
# 1. Master Warcraft / Odric: el que elige atacantes/bloqueadores es otro
# ========================================================================= #
def test_master_warcraft_bot_chooser():
    g, me, ops = new_game()
    bot = ops[0]
    a = put(g, creature("A", "3G", 3, 3), me)
    a.summoning_sick = False
    mw = card("Master Warcraft")
    mw.on_cast_resolve(g, bot, [])
    g.active_index = 0
    life = bot.life
    g._resolve_combat(me, [(a, bot)])           # me quería atacar con A
    assert bot.life == life                     # el bot (quien elige) no la deja atacar


def test_master_warcraft_human_chooses_bot_attackers_in_begin_combat_window():
    ig, g, me, (bot,) = _ig()
    give_lands(g, me, 4, colors=(R, W))
    mw = card("Master Warcraft")
    me.hand.append(mw)
    big = _hput(ig, creature("Big", "4G", 5, 5), bot)
    small = _hput(ig, creature("Small", "G", 1, 1), bot)
    _attack_me(bot, me)
    ig.end_turn()
    st = ig.state()
    # ventana de inicio de combate del bot (Master Warcraft solo antes de declarar atacantes)
    assert ig.mode == "react" and st["react"]["kind"] == "step" and st["react"]["window"] == "begin_combat"
    assert any(r["name"] == "Master Warcraft" for r in st["react"]["responses"])
    ig.react("cast", i=0)
    assert mw not in me.hand
    ig.react()                                  # pasar: se declaran atacantes
    ch = ig.state()["choice"]
    assert ch and ch["kind"] == "attackers_pick"
    _choose_ig(ig, "Small")
    ig.resolve_choice(None)                     # «Listo»
    assert small.attacking is me and big.attacking is None
    # los bloqueos del humano los elige el humano (Master Warcraft también es suyo)
    assert ig.mode == "defense"
    life = me.life
    ig.resolve_defense([])
    assert me.life == life - 1


def _choose_ig(ig, label):
    ch = ig.state()["choice"]
    idx = next(o["i"] for o in ch["options"] if label in o["name"])
    ig.resolve_choice(idx)


def test_master_warcraft_human_chooses_blocks_between_bots():
    ig, g, me, (b1, b2) = _ig(2)
    give_lands(g, me, 4, colors=(R, W))
    me.hand.append(card("Master Warcraft"))
    atk = _hput(ig, creature("Atk", "3R", 3, 3), b1)
    blk = _hput(ig, creature("Blk", "1G", 2, 2), b2)
    b1.policy.declare_attackers = lambda g, p: [(atk, b2)]
    b2.policy.declare_blockers = lambda g, p, inc: [(atk, blk)]    # el bot bloquearía
    ig.end_turn()
    assert ig.state()["react"]["window"] == "begin_combat"
    ig.react("cast", i=0)
    ig.react()
    ig.resolve_choice(0)                        # Atk ataca
    ig.resolve_choice(None)
    st = ig.state()
    assert ig.mode == "defense" and st["combat"]["chooser"]
    assert any(b["uid"] == blk.uid and b["owner"] == b2.name for b in st["combat"]["blockers"])
    life = b2.life
    ig.resolve_defense([])                      # el humano decide que b2 NO bloquee
    assert b2.life == life - 3 and blk in b2.battlefield


def test_odric_human_chooses_bot_blocks():
    ig, g, me, (bot,) = _ig()
    od = _hput(ig, card("Odric, Master Tactician"), me)
    mine = [_hput(ig, creature(f"M{i}", "1W", 2, 2), me) for i in range(3)]
    wall = _hput(ig, creature("Wall", "1G", 0, 6), bot)
    bot.policy.declare_blockers = lambda g, p, inc: [(od, wall)]      # el bot bloquearía a Odric
    ig.attack([od.uid] + [m.uid for m in mine], g.players.index(bot))
    st = ig.state()
    assert ig.mode == "defense" and st["combat"]["chooser"]
    life = bot.life
    ig.resolve_defense([{"attacker": mine[0].uid, "blocker": wall.uid}])
    assert mine[0] in wall.blocking or mine[0] not in me.battlefield or wall.damage > 0
    assert bot.life == life - (3 + 2 + 2)       # Odric y dos sin bloquear; M0 bloqueado por el muro
    assert ig.phase == "main"


def test_odric_bot_chooser_blocks_suicidally():
    g, me, ops = new_game()
    bot = ops[0]
    od = put(g, card("Odric, Master Tactician"), bot)
    att = [od] + [put(g, creature(f"B{i}", "1W", 2, 2), bot) for i in range(3)]
    for a in att:
        a.summoning_sick = False
    chump = put(g, creature("Chump", "G", 1, 1), me)
    g.active_index = 1
    g._resolve_combat(bot, [(a, me) for a in att])
    assert chump not in me.battlefield          # Odric (bot) lo mandó a bloquear y murió


# ========================================================================= #
# 2. Ruxa / Siege Behemoth: "you may … as though it weren't blocked"
# ========================================================================= #
def _ruxa_combat(g, me, bot, blk_pt):
    put(g, card("Ruxa, Patient Professor"), me)
    bear = put(g, creature("Bear", "1G", 2, 2), me)     # sin habilidades: 3/3 con Ruxa
    bear.summoning_sick = False
    blk = put(g, creature("Blk", "1B", *blk_pt), bot)
    g.active_index = 0
    decl = g._declare_attackers(me, [(bear, bot)])
    g._apply_block_pairs(decl, [(bear, blk)])
    return bear, blk, decl


def test_ruxa_bot_decides_unblocked_damage():
    g, me, ops = new_game()
    bot = ops[0]
    bear, blk, decl = _ruxa_combat(g, me, bot, (2, 2))
    life = bot.life
    g._finish_combat(decl)
    assert blk not in bot.battlefield and bot.life == life      # matar al 2/2 vale más
    g, me, ops = new_game()
    bot = ops[0]
    bear, blk, decl = _ruxa_combat(g, me, bot, (0, 5))
    life, pw = bot.life, bear.power
    g._finish_combat(decl)
    assert bot.life == life - pw                # no lo puede matar: a la cara


def test_siege_behemoth_bot_lethal_goes_face():
    g, me, ops = new_game()
    bot = ops[0]
    sb = put(g, card("Siege Behemoth"), me)
    sb.summoning_sick = False
    blk = put(g, creature("Blk", "1B", 2, 2), bot)
    bot.life = 7
    g.active_index = 0
    decl = g._declare_attackers(me, [(sb, bot)])
    g._apply_block_pairs(decl, [(sb, blk)])
    g._finish_combat(decl)
    assert bot.lost or bot.life <= 0


def _ruxa_human(answer):
    ig, g, me, (bot,) = _ig()
    _hput(ig, card("Ruxa, Patient Professor"), me)
    bear = _hput(ig, creature("Bear", "1G", 2, 2), me)
    blk = _hput(ig, creature("Blk", "1B", 2, 2), bot)
    bot.policy.declare_blockers = lambda g, p, inc: [(bear, blk)]
    life = bot.life
    ig.attack([bear.uid], g.players.index(bot))
    ch = ig.state()["choice"]
    assert ch and ch["kind"] == "may" and "Bear" in ch["prompt"]
    pw = bear.power
    _choose_ig(ig, answer)
    return ig, bot, blk, life, pw


def test_ruxa_human_may_assign_as_unblocked():
    ig, bot, blk, life, pw = _ruxa_human("Sí")
    assert bot.life == life - pw and blk in bot.battlefield
    ig, bot, blk, life, pw = _ruxa_human("No")
    assert bot.life == life and blk not in bot.battlefield
    assert ig.phase == "main"


def _ds_human(answers):
    ig, g, me, (bot,) = _ig()
    sb = _hput(ig, card("Siege Behemoth"), me)
    duel = _hput(ig, build("Duelist", "{1}{R}{W}", "Creature — Human Knight", "Double strike", 2, 2,
                              keywords=["Double strike"]), me)
    wall = _hput(ig, creature("Wall", "1G", 0, 5), bot)
    bot.policy.declare_blockers = lambda g, p, inc: [(duel, wall)]
    life = bot.life
    ig.attack([sb.uid, duel.uid], g.players.index(bot))
    asked = []
    for ans in answers:
        ch = ig.state()["choice"]
        assert ch and ch["kind"] == "may" and "Duelist" in ch["prompt"]
        asked.append(ch["prompt"])
        _choose_ig(ig, ans)
    assert ig.state()["choice"] is None and ig.phase == "main"
    return bot, wall, life, asked


def test_double_strike_unblocked_choice_per_damage_step_human():
    bot, wall, life, asked = _ds_human(["No", "Sí"])
    assert "primer golpe" in asked[0] and "normal" in asked[1]
    assert wall.damage == 2 and bot.life == life - 7 - 2
    bot, wall, life, asked = _ds_human(["Sí", "No"])
    assert wall.damage == 2 and bot.life == life - 7 - 2


def test_double_strike_unblocked_bot_per_step_and_dead_blocker():
    g, me, ops = new_game()
    bot = ops[0]
    sb = put(g, card("Siege Behemoth"), me)
    ds = put(g, build("Duelist", "{1}{R}{W}", "Creature — Human Knight", "Double strike", 3, 3,
                     keywords=["Double strike"]), me)
    for x in (sb, ds):
        x.summoning_sick = False
    bear = put(g, creature("Bear", "1G", 2, 2), bot)
    g.active_index = 0
    decl = g._declare_attackers(me, [(sb, bot), (ds, bot)])
    g._apply_block_pairs(decl, [(ds, bear)])
    life = bot.life
    g._finish_combat(decl)
    # primer golpe: mata al oso; paso normal: sin bloqueadores vivos, asigna al jugador
    assert bear not in bot.battlefield and bot.life == life - 7 - 3


def test_no_abilities_statics():
    import cardsdb
    g, me, ops = new_game()
    put(g, card("Ruxa, Patient Professor"), me)
    bear = put(g, creature("Bear", "1G", 2, 2), me)
    bird = put(g, build("Bird", "{1}{U}", "Creature — Bird", "Flying", 1, 1), me)
    obear = put(g, creature("OBear", "1G", 2, 2), ops[0])
    assert (bear.power, bear.toughness) == (3, 3) and bird.power == 1 and obear.power == 2
    pet = build("Muraganda Petroglyphs", "{3}{G}", "Enchantment", "Creatures with no abilities get +2/+2.")
    put(g, pet, ops[0])
    assert bear.power == 5 and obear.power == 4 and bird.power == 1
    dew = put(g, build("Muraganda Eldrazi", "{7}{G}{G}", "Creature — Eldrazi", "Devoid (This card has no "
                       "color.)\nDeworded (This creature counts as having no abilities.)", 6, 6), me)
    assert cardsdb._no_abilities(dew) and dew.power == 6 + 1 + 2
    jas = build("Jasmine Boreal of the Seven", "{2}{G}{W}", "Legendary Creature — Human Druid",
                "{T}: Add {G}{W}. Spend this mana only to cast creature spells with no abilities.\nCreatures you "
                "control with no abilities can't be blocked by creatures with abilities.", 4, 5)
    put(g, jas, me)
    oflier = put(g, build("OBird", "{1}{U}", "Creature — Bird", "Flying", 1, 1), ops[0])
    assert not g._can_block_evasion(bear, oflier) and g._can_block_evasion(bear, obear)
    assert g._can_block_evasion(bird, oflier)


# ========================================================================= #
# 3. Costes con elección
# ========================================================================= #
def _art(name, p, t):
    return build(name, "{2}", "Artifact Creature — Construct", "", p, t)


def test_curie_cost_bot_and_human():
    g, me, ops = new_game()
    give_lands(g, me, 2, colors=(U,))
    cu = put(g, card("Curie, Emergent Intelligence"), me)
    put(g, _art("Small", 1, 1), me)
    big = put(g, _art("Big", 4, 4), me)
    g.activate_ability(cu, 0)
    run(g)
    assert big not in me.battlefield and cu.name == "Big"
    ig, g, me, _ops = _ig()
    give_lands(g, me, 2, colors=(U,))
    cu = _hput(ig, card("Curie, Emergent Intelligence"), me)
    small = _hput(ig, _art("Small", 1, 1), me)
    big = _hput(ig, _art("Big", 4, 4), me)
    ig.activate_ability(cu.uid, 0)
    ch = ig.state()["choice"]
    assert ch["kind"] == "cost_pick" and len(ch["options"]) == 2
    _choose_ig(ig, "Small")
    assert small not in me.battlefield and big in me.battlefield and cu.name == "Small"


def test_night_soil_cost_human_picks_graveyard_and_cards():
    ig, g, me, (bot,) = _ig()
    give_lands(g, me, 1)
    ns = _hput(ig, card("Night Soil"), me)
    mine = [creature(f"Mine{i}", "G", 1, 1) for i in range(2)]
    theirs = [creature(f"Their{i}", "B", 1, 1) for i in range(3)]
    me.graveyard.extend(mine)
    bot.graveyard.extend(theirs)
    ig.activate_ability(ns.uid, 0)
    _choose_ig(ig, me.name)                     # elijo MI cementerio
    assert ig.state()["choice"]["kind"] == "cost_pick"
    _choose_ig(ig, "Mine1")                     # la segunda queda sola: se toma sola
    assert me.graveyard == [] and len(bot.graveyard) == 3
    assert any(pm.name == "Saproling" for pm in me.battlefield)
    # bot: exilia del cementerio rival
    g, me, ops = new_game()
    give_lands(g, me, 1)
    ns = put(g, card("Night Soil"), me)
    me.graveyard.extend([creature("Mine0", "G", 1, 1), creature("Mine1", "G", 1, 1)])
    ops[0].graveyard.extend([creature("T0", "B", 1, 1), creature("T1", "B", 1, 1)])
    g.activate_ability(ns, 0)
    run(g)
    assert ops[0].graveyard == [] and len(me.graveyard) == 2


def test_primordial_mist_cost_human_picks_face_down():
    ig, g, me, _ops = _ig()
    mist = _hput(ig, card("Primordial Mist"), me)
    me.library += [build("Cheap", "{1}", "Sorcery", "Draw a card."),
                   build("Pricey", "{5}", "Sorcery", "Draw a card.")]   # arriba de la biblioteca
    fds = g.manifest(me, 2)
    assert len(fds) == 2
    ig.activate_ability(mist.uid, 0)
    ch = ig.state()["choice"]
    assert ch["kind"] == "cost_pick"
    _choose_ig(ig, "Cheap")
    gone = [c.name for c in list(me.exile) + list(me.exile_play)]
    assert "Cheap" in gone and "Pricey" not in gone
    assert sum(1 for pm in me.battlefield if getattr(pm.card, "_real", None) is not None) == 1


def test_void_attendant_cost_human_picks_exiled_card():
    ig, g, me, (bot,) = _ig()
    give_lands(g, me, 2)
    va = _hput(ig, card("Void Attendant"), me)
    a, b = creature("ExA", "B", 1, 1), creature("ExB", "B", 5, 5)
    bot.exile.extend([a, b])
    ig.activate_ability(va.uid, 0)
    _choose_ig(ig, "ExA")
    assert a in bot.graveyard and b in bot.exile
    assert any(pm.name == "Eldrazi Scion" for pm in me.battlefield)
    # bot: la de más valor
    g, me, ops = new_game()
    give_lands(g, me, 2)
    va = put(g, card("Void Attendant"), me)
    a, b = creature("ExA", "B", 1, 1), creature("ExB", "B", 5, 5)
    ops[0].exile.extend([a, b])
    g.activate_ability(va, 0)
    run(g)
    assert b in ops[0].graveyard and a in ops[0].exile


SOLDIERS = ("{1}{W}", "Sorcery", "Create two 1/1 white Soldier creature tokens.")


def test_jinnie_fay_bot_replaces_tokens():
    g, me, ops = new_game()
    put(g, card("Jinnie Fay, Jetmir's Second"), me)
    g.active_index = 0
    s = build("Muster", *SOLDIERS)
    s.on_cast_resolve(g, me, [])
    run(g)
    toks = [pm for pm in me.battlefield if pm.is_token]
    assert len(toks) == 2 and all(t.name in ("Cat", "Dog") for t in toks)


def test_jinnie_fay_human_asked_before_tokens_exist():
    ig, g, me, _ops = _ig()
    give_lands(g, me, 2, colors=(W,))
    _hput(ig, card("Jinnie Fay, Jetmir's Second"), me)
    s = build("Muster", *SOLDIERS)
    me.hand.append(s)
    seen = []
    g.log_lines_before = len(g.log_lines)
    ig.cast(me.hand.index(s))
    ch = ig.state()["choice"]
    assert ch and ch["kind"] == "replace" and "Gatos" in " ".join(o["name"] for o in ch["options"])
    # todavía no existe ninguna ficha y la jugada no ocurrió (se repite con la respuesta)
    me = ig.human()
    assert not any(pm.is_token for pm in me.battlefield)
    seen.append(len([c for c in me.hand if c.name == "Muster"]))
    _choose_ig(ig, "Perros")
    me = ig.human()
    toks = [pm for pm in me.battlefield if pm.is_token]
    assert [t.name for t in toks] == ["Dog", "Dog"] and all(t.has("vigilance") for t in toks)
    assert not any("Soldier" in ln for ln in ig.g.log_lines)
    assert ig.state()["choice"] is None and seen == [1]


def test_esix_human_asked_before_tokens_exist():
    ig, g, me, _ops = _ig()
    give_lands(g, me, 2, colors=(W,))
    _hput(ig, card("Esix, Fractal Bloom"), me)
    _hput(ig, creature("Hydra", "4GG", 6, 6), me)
    me.hand.append(build("Muster", *SOLDIERS))
    ig.cast(len(me.hand) - 1)
    ch = ig.state()["choice"]
    assert ch and ch["kind"] == "replace"
    assert not any(pm.is_token for pm in ig.human().battlefield)
    _choose_ig(ig, "Hydra")
    toks = [pm for pm in ig.human().battlefield if pm.is_token]
    assert [t.name for t in toks] == ["Hydra", "Hydra"]


# ========================================================================= #
# 4. Ventanas de prioridad del humano
# ========================================================================= #
def test_desert_end_of_combat_window_human():
    ig, g, me, (bot,) = _ig()
    de = _hput(ig, card("Desert"), me)
    x = _hput(ig, creature("X", "R", 1, 1), bot)
    _attack_me(bot, me)
    ig.end_turn()
    assert ig.mode == "defense"
    # en la defensa (declarar atacantes) el Desierto no se ofrece: es de fin de combate
    assert not any(a["uid"] == de.uid for a in ig.state()["combat"]["abilities"])
    ig.resolve_defense([])
    st = ig.state()
    assert ig.mode == "react" and st["react"]["window"] == "end_combat"
    ab = next(a for a in st["react"]["abilities"] if a["uid"] == de.uid)
    assert [t["uid"] for t in ab["targets"]] == [x.uid]
    ig.react("ability", uid=de.uid, index=ab["index"], target_uids=[x.uid])
    assert x not in bot.battlefield and de.tapped
    ig.react()
    assert ig.phase == "main" and ig._my_turn()


def test_desert_bot_end_of_combat():
    g, me, ops = new_game()
    bot = ops[0]
    put(g, card("Desert"), bot)
    x = put(g, creature("X", "R", 1, 1), me)
    x.summoning_sick = False
    g.active_index = 0
    g._resolve_combat(me, [(x, bot)])
    assert x not in me.battlefield


def test_stalking_leonin_human_activates_when_attacked():
    ig, g, me, (bot,) = _ig()
    leo = _hput(ig, card("Stalking Leonin"), me, pick=bot.name)
    assert leo._leonin_opp is bot
    x = _hput(ig, creature("X", "R", 4, 4), bot)
    _attack_me(bot, me)
    ig.end_turn()
    assert ig.mode == "defense"
    ab = next(a for a in ig.state()["combat"]["abilities"] if a["uid"] == leo.uid)
    assert [t["uid"] for t in ab["targets"]] == [x.uid]
    ig.activate_in_combat(leo.uid, ab["index"], [x.uid])
    assert x not in bot.battlefield
    life = me.life
    ig.resolve_defense([])
    assert me.life == life


def test_stalking_leonin_bot():
    g, me, ops = new_game()
    bot = ops[0]
    leo = put(g, card("Stalking Leonin"), bot)
    assert leo._leonin_opp is me
    x = put(g, creature("X", "R", 4, 4), me)
    x.summoning_sick = False
    g.active_index = 0
    life = bot.life
    g._resolve_combat(me, [(x, bot)])
    assert x not in me.battlefield and bot.life == life


def test_mirror_match_human_declare_blockers_step():
    ig, g, me, (bot,) = _ig()
    give_lands(g, me, 6, colors=(U,))
    mm = card("Mirror Match")
    me.hand.append(mm)
    _hput(ig, creature("A", "3R", 3, 3), bot)
    _hput(ig, creature("B", "3R", 4, 4), bot)
    _attack_me(bot, me)
    ig.end_turn()
    assert ig.mode == "defense"
    # antes de bloquear NO se puede (solo en el paso de declarar bloqueadores)
    assert not any(r["name"] == "Mirror Match" for r in ig.state()["combat"]["responses"])
    life = me.life
    ig.resolve_defense([])
    st = ig.state()
    assert ig.mode == "combat"
    r = next(r for r in st["combat"]["responses"] if r["name"] == "Mirror Match")
    ig.respond(r["i"])
    assert all(a["blocked_by"] for a in ig.state()["combat"]["attackers"])
    ig.finish_combat()
    assert me.life == life
    assert not any(pm.is_token for pm in me.battlefield)       # exiliadas al fin del combate


def test_mirror_match_bot_casts_when_attacked():
    g, me, ops = new_game()
    bot = ops[0]
    give_lands(g, bot, 6, colors=(U,))
    bot.hand.append(card("Mirror Match"))
    att = [put(g, creature(n, "3R", 3, 3), me) for n in ("A", "B")]
    for a in att:
        a.summoning_sick = False
    g.active_index = 0
    life = bot.life
    g._resolve_combat(me, [(a, bot) for a in att])
    assert bot.life == life and not bot.hand
    assert not any(pm.is_token for pm in bot.battlefield)


def _kill_spell():
    return build("Murder", "{1}{B}{B}", "Instant", "Destroy target creature.")


def _bot_casts_at(bot, spell, tgt):
    def mp(g, p, second=False):
        if not second and spell in p.hand:
            g.cast(p, spell, targets=[tgt])
    bot.policy.main_phase = mp


def test_emissary_of_grudges_human_reaction_window():
    ig, g, me, (bot,) = _ig()
    em = _hput(ig, card("Emissary of Grudges"), me, pick=bot.name)
    assert em.chosen_opp is bot
    mine = _hput(ig, creature("Mine", "1G", 2, 2), me)
    theirs = _hput(ig, creature("Theirs", "1B", 2, 2), bot)
    give_lands(g, bot, 3, colors=("B",))
    k = _kill_spell()
    bot.hand.append(k)
    _bot_casts_at(bot, k, mine)
    ig.end_turn()
    st = ig.state()
    assert ig.mode == "react" and st["react"]["spell"] == "Murder"
    ab = next(a for a in st["react"]["abilities"] if a["uid"] == em.uid)
    ig.react("ability", uid=em.uid, index=ab["index"])
    _choose_ig(ig, "Theirs")                    # nuevo objetivo
    assert mine in me.battlefield and theirs not in bot.battlefield


def test_guardian_archon_human_protection_in_reaction():
    ig, g, me, (bot,) = _ig()
    ar = _hput(ig, card("Guardian Archon"), me, pick=bot.name)
    mine = _hput(ig, creature("Mine", "1G", 2, 2), me)
    give_lands(g, bot, 3, colors=("B",))
    k = _kill_spell()
    bot.hand.append(k)
    _bot_casts_at(bot, k, mine)
    ig.end_turn()
    st = ig.state()
    assert ig.mode == "react"
    ab = next(a for a in st["react"]["abilities"] if a["uid"] == ar.uid)
    assert any(t["uid"] == mine.uid for t in ab["targets"])
    ig.react("ability", uid=ar.uid, index=ab["index"], target_uids=[mine.uid])
    assert mine in me.battlefield


def test_emissary_and_archon_bots_auto():
    g, me, ops = new_game()
    bot = ops[0]
    ar = put(g, card("Guardian Archon"), bot)
    assert ar.chosen_opp is me
    theirs = put(g, creature("Theirs", "1B", 2, 2), bot)
    give_lands(g, me, 3, colors=("B",))
    k = _kill_spell()
    me.hand.append(k)
    g.cast(me, k, targets=[theirs])
    run(g)
    assert theirs in bot.battlefield


def test_elsha_human_casts_from_top_at_instant_speed():
    ig, g, me, (bot,) = _ig()
    _hput(ig, card("Elsha of the Infinite"), me)
    give_lands(g, me, 3, colors=(U,))
    div = build("Divination", "{2}{U}", "Sorcery", "Draw two cards.")
    me.library.append(div)
    _hput(ig, creature("X", "R", 2, 2), bot)
    _attack_me(bot, me)
    ig.end_turn()
    assert ig.mode == "defense"
    r = next(r for r in ig.state()["combat"]["responses"] if r.get("zone") == "top")
    assert "Divination" in r["name"]
    hand = len(me.hand)
    ig.respond(r["i"], zone="top")
    assert div in me.graveyard and len(me.hand) == hand + 2


def test_elsha_bot_casts_from_top_on_opponent_turn():
    g, me, ops = new_game()
    bot = ops[0]
    put(g, card("Elsha of the Infinite"), bot)
    give_lands(g, bot, 3, colors=(U,))
    div = build("Divination", "{2}{U}", "Sorcery", "Draw two cards.")
    bot.library.append(div)
    x = put(g, creature("X", "R", 2, 2), me)
    x.summoning_sick = False
    g.active_index = 0
    g._resolve_combat(me, [(x, bot)])
    assert div in bot.graveyard


# ========================================================================= #
# 5. Greater Gargadon: habilidad de la carta suspendida
# ========================================================================= #
def test_gargadon_human_button_and_bot():
    ig, g, me, _ops = _ig()
    give_lands(g, me, 1, colors=(R,))
    gg = card("Greater Gargadon")
    me.hand.append(gg)
    assert g.suspend_card(me, gg)
    a = _hput(ig, creature("A", "G", 1, 1), me)
    b = _hput(ig, creature("B", "G", 2, 2), me)
    sa = ig.state()["legal"]["susp_abilities"]
    assert sa and sa[0]["name"] == "Greater Gargadon" and sa[0]["playable"]
    n0 = g.suspended[0]["n"]
    ig.activate_suspended(0)
    assert ig.state()["choice"]["kind"] == "sacrifice"
    _choose_ig(ig, "A")
    assert a not in me.battlefield and b in me.battlefield and g.suspended[0]["n"] == n0 - 1
    # bot: entrega solo fichas prescindibles
    g, me, ops = new_game()
    give_lands(g, me, 1, colors=(R,))
    gg = card("Greater Gargadon")
    me.hand.append(gg)
    assert g.suspend_card(me, gg)
    from cards import make_token
    make_token(g, me, "Thopter", 1, 1)
    real = put(g, creature("Real", "G", 3, 3), me)
    n0 = g.suspended[0]["n"]
    Policy()._use_extra_abilities(g, me, False)
    assert g.suspended[0]["n"] == n0 - 1 and real in me.battlefield


# ========================================================================= #
# determinismo headless
# ========================================================================= #
def test_headless_determinism():
    import run as runmod
    for s in (1, 2):
        assert runmod.one(["lorehold", "kang"], seed=s) == runmod.one(["lorehold", "kang"], seed=s)
