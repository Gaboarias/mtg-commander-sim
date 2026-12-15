"""Efectos por línea (grupo c): fichas y copias. Ver cardfx.py.

Cada manejador recibe (card, data, text, m) y completa la `Card` que armó el
parser genérico. Los disparos se suman (no pisan) a los que ya tenga la carta.
"""
import copy as _cp
import re

import cards
import cardsdb as cdb
from cardfx import line, pattern  # noqa: F401
from engine import Cost, Game, Permanent, Player, StackObject, parse_cost


# --------------------------------------------------------------------------- #
# utilidades
# --------------------------------------------------------------------------- #

def _add_trig(card, key, fn):
    """Suma un disparo a `card.triggers[key]` sin pisar el que ya hubiera."""
    trg = dict(card.triggers or {})
    prev = trg.get(key)
    if prev is None:
        trg[key] = fn
    else:
        trg[key] = (lambda g, perm, _a=prev, _b=fn, **kw: (_a(g, perm, **kw), _b(g, perm, **kw)))
    card.triggers = trg


def _named_wired(card, key):
    """¿cardsdb ya cablea esta habilidad por NOMBRE (_wire_*)? Entonces no se duplica;
    se deja una marca para que la auditoría vea la línea como cubierta."""
    fn = card.on_etb if key == "on_etb" else (card.triggers or {}).get(key)
    if fn is not None and "_wire_" in getattr(fn, "__qualname__", ""):
        card.fx_named_wiring = tuple(sorted(set(getattr(card, "fx_named_wiring", ()) or ()) | {key}))
        return True
    return False


def _sig(card):
    out = {}
    for k, v in vars(card).items():
        if k == "name":
            continue
        if callable(v):
            out[k] = "fn"
        elif isinstance(v, dict):
            out[k] = tuple(sorted(map(str, v.keys())))
        elif isinstance(v, (set, frozenset, list, tuple)):
            out[k] = len(v)
        else:
            out[k] = repr(v)
    return out


def _parser_handles(data, text):
    """¿El parser genérico (sin la capa fx) ya le da efecto a esta línea? Para los
    manejadores por patrón: no duplicar lo que cardsdb ya cablea por texto."""
    base = {k: v for k, v in (data or {}).items() if k not in ("produced_mana", "card_faces")}
    base.update(oracle_text="", keywords=[], _no_choose=True)
    try:
        b = _sig(cdb.build_card_from_data(base))
        ln = _sig(cdb.build_card_from_data(dict(base, oracle_text=text)))
    except Exception:  # noqa: BLE001
        return False
    return b != ln


def _add_etb(card, fn):
    prev = card.on_etb

    def etb(game, ctrl, perm, _p=prev, _f=fn):
        if _p is not None:
            _p(game, ctrl, perm)
        _f(game, ctrl, perm)
    card.on_etb = etb


def _add_leave(card, fn):
    prev = card.on_leave

    def lv(game, ctrl, perm, _p=prev, _f=fn):
        if _p is not None:
            _p(game, ctrl, perm)
        _f(game, ctrl, perm)
    card.on_leave = lv


def _add_cast_trigger(card, fn):
    """'When you cast this spell, …' (disparo propio encima del hechizo)."""
    prev = getattr(card, "cast_trigger", None)

    def ct(game, ctrl, _p=prev, _f=fn):
        if _p is not None:
            _p(game, ctrl)
        _f(game, ctrl)
    card.cast_trigger = ct


def _human(game, p):
    return p is not None and p is getattr(game, "interactive_human", None)


def _on_bf(pm):
    return pm is not None and pm in pm.controller.battlefield


def _sub(pm_or_card, s):
    """¿Tiene el subtipo `s`? (permanente: honra changeling y tipos otorgados)."""
    if hasattr(pm_or_card, "has_subtype"):
        return pm_or_card.has_subtype(s)
    c = pm_or_card
    return s.lower() in {x.lower() for x in (c.subtypes or ())} or bool(getattr(c, "changeling", False))


def _cmc(c):
    c = getattr(c, "card", c)
    return c.cost.cmc if getattr(c, "cost", None) is not None else 0


def _val(pm):
    return ((pm.power + pm.toughness) if pm.is_creature() else 0, _cmc(pm))


def _ap(game):
    try:
        return game.ap()
    except Exception:  # noqa: BLE001
        return None


def _push(game, ctrl, fn, src=None, label="fx_c"):
    """Pone en la pila un efecto (disparo reflejo / retrasado) de `ctrl`."""
    game.stack.append(StackObject(ctrl, fn, source=src, label=f"{label}", kind="trigger",
                                  perm=src if isinstance(src, Permanent) else None))


def _may(game, ctrl, prompt, do, auto=True):
    """'You may …': el humano elige Sí/No; el bot hace `do` si `auto` es verdadero."""
    if _human(game, ctrl):
        cdb._human_may(game, ctrl, prompt, do)
    elif (auto() if callable(auto) else auto):
        do()


def _pay_may(game, ctrl, cost, prompt, do, auto=True):
    """'You may pay {X}. If you do, …'."""
    if isinstance(cost, str):
        cost = parse_cost(cost)
    if not ctrl.can_pay(cost):
        return

    def _go():
        if ctrl.can_pay(cost) and ctrl.pay(cost):
            do()
    _may(game, ctrl, prompt, _go, auto)


def _choose(game, ctrl, prompt, options, apply_one, allow_none=False, on_none=None, kind="etb_target"):
    """Elección genérica: `options` = [(etiqueta, objeto)] ordenadas por preferencia
    del bot (toma la primera). El humano elige por modal (en turno de un bot se encola)."""
    if not options:
        if on_none is not None:
            on_none()
        return
    if kind in ("etb_target", "player_target"):
        apply_one = cdb._announced(game, ctrl, apply_one, opp_only=True)   # disparos: anuncian su objetivo
    if _human(game, ctrl):
        cdb._route_choice(game, ctrl, lambda: cdb._human_target_choice(
            game, ctrl, kind, prompt, options, apply_one, allow_none=allow_none, on_none=on_none),
            lambda: apply_one(options[0][1]))
    else:
        apply_one(options[0][1])


def _lbl(game, pm):
    return cdb._tgt_label(game, pm)


def _snap(game):
    return {id(pm) for pl in game.players for pm in pl.battlefield}


def _new_perms(game, before):
    return [pm for pl in game.players for pm in pl.battlefield if id(pm) not in before]


def _owner_of(game, perm):
    """Dueño de un permanente: el de la ficha (quien la creó), el comandante, la carta
    del mazo de cada jugador, o la marca dejada por un efecto de control."""
    if perm.is_token:
        return getattr(perm, "_tok_owner", None) or perm.controller
    own = getattr(perm, "_fx_owner", None)
    if own is not None:
        return own
    card = getattr(perm.card, "_real", None) or perm.card
    o = game.commander_owner(card)
    if o is not None:
        return o
    for pl in game.players:
        if any(c is card for c in (getattr(pl, "deck_template", None) or ())):
            return pl
    o = getattr(card, "_owner", None) or getattr(perm.card, "_owner", None)
    if o is not None:
        return o
    rt = getattr(perm, "return_to", None)
    return rt if rt is not None else perm.controller


def _gain_control(game, pm, new_ctrl, why=""):
    old = pm.controller
    if old is new_ctrl or pm not in old.battlefield:
        return
    old.battlefield.remove(pm)
    pm.controller = new_ctrl
    new_ctrl.battlefield.append(pm)
    pm.summoning_sick = True
    pm.attacking = None
    pm.blocking = []
    pm.blocked_by = []
    game.log(f"{new_ctrl.name} gana el control de {pm.name}{why}")


# -- fichas ------------------------------------------------------------------ #

_TPL = {}


def _tpl(name, pt=None, colors="", types="Creature", subs=None, text="", legendary=False, decayed=False):
    """Plantilla de ficha (cacheada) armada por el parser desde su texto real."""
    key = (name, pt, colors, types, subs, text, legendary, decayed)
    t = _TPL.get(key)
    if t is None:
        subs = name if subs is None else subs
        tl = "Token " + ("Legendary " if legendary else "") + types + (f" — {subs}" if subs else "")
        d = {"name": name, "type_line": tl, "oracle_text": text, "mana_cost": "",
             "keywords": [k.strip().title() for k in re.split(r"[,\n]", text.split('"')[0]) if k.strip()
                          and k.strip().lower().replace(" ", "_") in cdb.KEYWORDS]}
        if pt is not None:
            d["power"], d["toughness"] = str(pt[0]), str(pt[1])
        t = cdb.build_card_from_data(d)
        t.cost = None
        cols = {c for c in colors if c in "WUBRG"}
        t.colors = cols or {"C"}
        t.color_id = set(cols)
        if decayed:
            _make_decayed(t)
        _TPL[key] = t
    return t


def _make_decayed(card):
    """Decayed: no puede bloquear; cuando ataca, se sacrifica al final del combate."""
    card.decayed = True
    card.keywords = set(card.keywords) | {"decayed"}
    card.cant_block_static = True

    def _att(game, perm, **_kw):
        def _sac(g, _p=perm):
            if _on_bf(_p):
                g.to_graveyard(_p, "sacrificio (decayed)")
        game.end_combat_fx = list(getattr(game, "end_combat_fx", None) or []) + [_sac]
    _add_trig(card, "attacks", _att)


def _create(game, ctrl, tpl, n=1, tapped=False, attacking=None):
    """Crea `n` fichas de la plantilla (con dobladores y reemplazos) como UNA creación.
    Devuelve los permanentes creados. `attacking`: jugador/planeswalker al que atacan."""
    if ctrl is None or ctrl.lost or n <= 0:
        return []
    before = _snap(game)
    mult = game.token_multiplier(ctrl)
    force = getattr(game, "_tok_batch_force", None)
    if force is None:
        game._tok_batch_force = (game.turn, getattr(game, "_res_seq", 0), game._tok_batch)
    try:
        for _ in range(n * mult):
            if cards._token_cap(game, ctrl):
                break
            game.move_to_battlefield(_cp.deepcopy(tpl), ctrl, is_token=True)
    finally:
        if force is None:
            game._tok_batch_force = None
    made = _new_perms(game, before)
    for pm in made:
        if tapped or attacking is not None:
            pm.tapped = True
        if attacking is not None:
            _set_attacking(game, pm, attacking)
    if made:
        if any(pm.is_creature() for pm in made):
            game.emit("token_created", player=ctrl, n=len(made))
        game.log(f"{ctrl.name} crea {len(made)} ficha(s) {tpl.name}")
    return made


def _resource(game, ctrl, kind, n=1, tapped=False):
    """Treasure/Food/Clue/Blood/Junk/Mutagen (con sus habilidades reales) como una sola creación."""
    if ctrl is None or ctrl.lost or n <= 0:
        return []
    k = kind.lower()
    if k == "junk":
        return _create(game, ctrl, _tpl("Junk", types="Artifact", subs="Junk",
                                        text="{T}, Sacrifice this token: Exile the top card of your library. You may "
                                             "play that card this turn. Activate only as a sorcery."), n, tapped)
    if k == "mutagen":
        return _create(game, ctrl, _tpl("Mutagen", types="Artifact", subs="Mutagen",
                                        text="{1}, {T}, Sacrifice this token: Put a +1/+1 counter on target creature. "
                                             "Activate only as a sorcery."), n, tapped)
    before = _snap(game)
    force = getattr(game, "_tok_batch_force", None)
    if force is None:
        game._tok_batch_force = (game.turn, getattr(game, "_res_seq", 0), getattr(game, "_tok_batch", 0) + 1)
    try:
        for _ in range(n):
            cards.make_resource_token(game, ctrl, k)
    finally:
        if force is None:
            game._tok_batch_force = None
    made = _new_perms(game, before)
    if tapped:
        for pm in made:
            pm.tapped = True
    if made:
        game.log(f"{ctrl.name} crea {len(made)} ficha(s) {k.capitalize()}")
    return made


def _set_attacking(game, pm, defender):
    """La ficha entra 'tapped and attacking' (se suma al combate en curso)."""
    if defender is None or not _on_bf(pm):
        return
    pm.tapped = True
    pm.attacking = defender
    dl = getattr(game, "_cur_declared", None)
    if dl is not None and pm not in dl:
        dl.append(pm)


def _declared(game):
    dl = getattr(game, "_cur_declared", None)
    if dl is None:
        dl = getattr(game, "_last_declared", None) or []
    return [a for a in dl if _on_bf(a)]


def _default_defender(game, ctrl, att=None):
    """Defensor para una ficha que entra atacando: el del atacante de referencia o el
    rival vivo con menos vida."""
    if att is not None and getattr(att, "attacking", None) is not None:
        return att.attacking
    for a in _declared(game):
        if a.controller is ctrl and a.attacking is not None:
            return a.attacking
    opps = [o for o in game.opponents(ctrl) if not o.lost]
    return min(opps, key=lambda o: o.life) if opps else None


_COPY_DROP = ("_real", "_extra_cards", "_bestow", "_fd_kind", "_resolving_cast", "_kicked", "_fx_prev",
              "_cast_from_hand", "_owner", "_cz_perm", "_gy_stand")


def _clean_copy(card):
    """Copia de los valores copiables de una carta (sin historial de zona/proxy)."""
    c = _cp.copy(getattr(card, "card", card))
    for a in _COPY_DROP:
        c.__dict__.pop(a, None)
    return _cp.deepcopy(c)


def _copy_tok(game, ctrl, src_card, n=1, mod=None, tapped=False, attacking=None):
    """Ficha(s) que son copia de `src_card` (con excepciones `mod(card)`)."""
    c = _clean_copy(src_card)
    if mod is not None:
        mod(c)
    return _create(game, ctrl, c, n, tapped=tapped, attacking=attacking)


def _at_your_next_end_step(game, ctrl, fn, label="fin de turno"):
    """'At the beginning of your next end step, …' (disparo retrasado de `ctrl`)."""
    ent = {}

    def _t(g, player=None, **_kw):
        if player is not ctrl or ent.get("done"):
            return
        ent["done"] = True
        g.temp_triggers = [e for e in g.temp_triggers if e is not ent.get("e")]
        fn(g)
    game.add_temp_trigger("end_step", _t, ctrl, until="manual", label=label)
    ent["e"] = game.temp_triggers[-1]


def _sac_unless_pay(game, ctrl, pm, cost, prompt, pay_fn=None, can_fn=None):
    """Sacrificá `pm` a menos que pagues `cost` (el bot paga si puede)."""
    if not _on_bf(pm):
        return
    if isinstance(cost, str):
        cost = parse_cost(cost)
    can = can_fn or (lambda: ctrl.can_pay(cost))
    pay = pay_fn or (lambda: ctrl.pay(cost))

    def _sac():
        if _on_bf(pm):
            game.to_graveyard(pm, "sacrificio (no pagó)")

    def _pay():
        if can() and pay() is not False:
            game.log(f"{ctrl.name} paga para conservar {pm.name}")
        else:
            _sac()
    if not can():
        _sac()
        return
    if _human(game, ctrl):
        cdb._route_choice(game, ctrl, lambda: cdb._human_target_choice(
            game, ctrl, "may", prompt, [("Pagar", True), ("No pagar (se sacrifica)", False)],
            lambda v: _pay() if v else _sac()), _pay)
    else:
        _pay()


# -- copiar hechizos / habilidades / permanentes ------------------------------ #

def _spell_obj(game, card):
    """StackObject del hechizo `card` en la pila (el original, no una copia)."""
    if card is None:
        return None
    return next((o for o in reversed(game.stack) if getattr(o, "source", None) is card
                 and str(getattr(o, "label", "")).startswith("spell:")), None)


def _retarget(game, ctrl, obj, spec=None, src_card=None):
    """'You may choose new targets for the copy': el humano elige (o deja el mismo);
    el bot apunta a otro objetivo rival si el original era rival."""
    tg = list(getattr(obj, "targets", None) or [])
    if not tg:
        return
    src_card = src_card or getattr(obj, "source", None)
    spec = spec or getattr(src_card, "target_spec", None)
    ok = Game._SPEC_OK.get(spec or "")
    if ok is None:
        return
    pool = [pm for pl in game.players for pm in pl.battlefield if ok(pm) and game.can_target(ctrl, pm)]
    pool += [pl for pl in game.players if not pl.lost and ok(pl)]
    if spec and spec.startswith("own"):
        pool = [x for x in pool if getattr(x, "controller", x) is ctrl]
    elif spec and spec.startswith("opp"):
        pool = [x for x in pool if getattr(x, "controller", x) is not ctrl]
    first = tg[0]
    pool = [x for x in pool if x is not first]
    if not pool:
        return

    def _set(x):
        obj.targets = [x] + tg[1:]
    if _human(game, ctrl):
        opts = [(_lbl(game, x) if isinstance(x, Permanent) else x.name, x) for x in pool]
        cdb._route_choice(game, ctrl, lambda: cdb._human_target_choice(
            game, ctrl, "etb_target", "Nuevo objetivo para la copia (Ninguno = el mismo)", opts, _set,
            allow_none=True), lambda: None)
        return
    if getattr(first, "controller", first) is not ctrl:
        others = [x for x in pool if getattr(x, "controller", x) is not ctrl]
        if others:
            _set(max(others, key=lambda x: _val(x) if isinstance(x, Permanent) else (0, -x.life)))


def _install_retarget():
    def _rt(game, ctrl, cp):
        _retarget(game, ctrl, cp)
    Game.copy_retarget = staticmethod(_rt)


_install_retarget()


def _copy_spell(game, ctrl, obj, mod=None, retarget=True):
    if obj is None or obj not in game.stack:
        return None
    return game.copy_spell_on_stack(obj, controller=ctrl, mod=mod, retarget=retarget)


def _copy_ability(game, ctrl, info, retarget=True):
    """Copia una habilidad ACTIVADA aún en la pila (datos del disparo you_activated)."""
    obj, ab, perm = info.get("obj"), info.get("ability") or {}, info.get("subject")
    eff = ab.get("effect")
    if obj is None or eff is None or obj not in game.stack:
        return None
    holder = {}

    def _res(g, _e=eff, _c=ctrl, _p=perm, _x=getattr(obj, "x_value", 0)):
        prev = getattr(g, "_trigger_source", None)
        g._trigger_source = _p
        try:
            # la copia conserva el X de la original (707.10)
            g._run_with_x(_x, lambda: _e(g, _c, _p, list(holder["o"].targets or [])))
        finally:
            g._trigger_source = prev
    cp = StackObject(ctrl, _res, source=getattr(perm, "card", None), targets=list(obj.targets or []),
                     label=f"copy:{getattr(obj, 'label', '')}", kind="ability", perm=perm, is_copy_ability=True)
    cp.x_value = getattr(obj, "x_value", 0)
    holder["o"] = cp
    game.stack.append(cp)
    game.log(f"{ctrl.name} copia la habilidad de {getattr(perm, 'name', '?')}")
    if retarget and cp.targets:
        _retarget(game, ctrl, cp, spec=ab.get("target_spec"))
    return cp


def _is_permanent_card(c):
    return bool({"creature", "artifact", "enchantment", "planeswalker", "land", "battle"} & set(c.types or ()))


def _historic(c):
    return "artifact" in c.types or "legendary" in (c.supertypes or set()) or _sub(c, "saga")


def _become_copy(game, perm, src_card, name=None, extra=None, until_eot=False):
    """`perm` pasa a ser una copia de `src_card` (se conserva el Permanent; la carta
    real queda en `_real` para volver a su zona como la original). `name`: 'except its
    name is …'. `extra(card)`: otras excepciones. `until_eot`: se revierte en la limpieza."""
    prev = perm.card
    real = getattr(prev, "_real", None) or prev
    nc = _clean_copy(src_card)
    nc._real = real
    nc._owner = getattr(prev, "_owner", None) or perm.controller
    nc._fd_kind = "copy"
    nc._fx_prev = prev
    if name:
        nc.name = name
    if extra is not None:
        extra(nc)
    game._proxies.append(nc)
    perm.card = nc
    if until_eot:
        def _rev(g, pm, _nc=nc):
            if pm.card is _nc:
                pm.card = _nc._fx_prev
                g._drop_proxy(_nc)
        old = getattr(perm, "_eot_revert", None)
        perm._eot_revert = (lambda g, pm, _o=old, _r=_rev: (_r(g, pm), _o(g, pm) if _o else None))
    return nc


# -- descripción de fichas ("two 1/1 green and white Citizen creature tokens") -- #

_TOK_RX = re.compile(
    r"(a|an|one|two|three|four|five|six|seven|eight|nine|ten) (tapped )?(\d+)/(\d+) "
    r"((?:(?:white|blue|black|red|green|colorless)(?:,? and |, | ))+)"
    r"([a-z' ]+?) ((?:artifact |enchantment )?creature) tokens?(?: with (.+?))?\.?$")


def _desc(desc):
    """(n, plantilla, tapped) de una descripción de ficha de criatura, o None."""
    d = desc.strip().rstrip(".").lower()
    m = _TOK_RX.fullmatch(d)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an") else cdb._count_word(m.group(1))
    cols = "".join(_c for w, _c in (("white", "W"), ("blue", "U"), ("black", "B"), ("red", "R"), ("green", "G"))
                   if w in m.group(5))
    subs = " ".join(w.capitalize() for w in m.group(6).split())
    types = " ".join(w.capitalize() for w in m.group(7).split())
    text, decayed = "", False
    w = (m.group(8) or "").strip()
    if w:
        q = re.match(r'"(.+)"$', w)
        if q:
            text = re.sub(r"this token", "this creature", q.group(1))
            text = text[0].upper() + text[1:]
        else:
            kws = [k.strip() for k in re.split(r",\s*(?:and\s+)?|\s+and\s+", w) if k.strip()]
            if "decayed" in kws:
                decayed = True
                kws.remove("decayed")
            text = "\n".join(k.capitalize() for k in kws)
    name = subs.split()[-1] if subs else "Token"
    return n, _tpl(name if len(subs.split()) == 1 else subs, (int(m.group(3)), int(m.group(4))), cols, types,
                   subs, text, decayed=decayed), bool(m.group(2))


def _mk(game, ctrl, desc, n=None, **kw):
    """Crea las fichas descritas por `desc` (texto real de la carta)."""
    r = _desc(desc)
    if r is None:
        raise ValueError(f"ficha no reconocida: {desc}")
    k, tpl, tp = r
    return _create(game, ctrl, tpl, k if n is None else n, tapped=tp or kw.pop("tapped", False), **kw)


def _check_desc(desc):
    if _desc(desc) is None:
        raise ValueError(f"ficha no reconocida: {desc}")
    return desc


def _pick_opp(game, ctrl, fn, bot=None):
    """'target opponent': el humano elige; el bot usa `bot(opps)` (por defecto el de más vida)."""
    opps = [o for o in game.opponents(ctrl) if not o.lost and not o.has_hexproof()]
    if not opps:
        return
    fn = cdb._announced(game, ctrl, fn)
    if len(opps) == 1:
        fn(opps[0])
        return
    if _human(game, ctrl):
        cdb._route_choice(game, ctrl, lambda: cdb._human_target_choice(
            game, ctrl, "player_target", "Elegí un rival", [(f"{o.name} ({o.life} de vida)", o) for o in opps], fn),
            lambda: fn(opps[0]))
        return
    fn((bot or (lambda os: max(os, key=lambda o: o.life)))(opps))


# =========================================================================== #
# disparos que crean fichas
# =========================================================================== #

# --- ETB simples ("when ~ enters, create …") ---------------------------------
@pattern(r"when (?:~|this creature|trostani) enters, create (.+? creature tokens?\b.*)")
def _etb_tokens(card, data, text, m):
    if _parser_handles(data, text):
        return
    if card.on_etb is not None or _desc(m.group(1)) is None:
        return                                # el parser ya armó la entrada (o no es una ficha)
    desc = m.group(1)
    _add_etb(card, lambda g, c, pm, _d=desc: _mk(g, c, _d))


# --- ETB: un rival objetivo crea fichas (Hunted Lammasu/Troll, Dowsing Dagger) ---
@pattern(r"when (?:~|this creature|this equipment|this artifact) enters, target opponent creates (.+? creature tokens?\b.*)")
def _etb_opp_tokens(card, data, text, m):
    if _parser_handles(data, text):
        return
    desc = m.group(1)
    if _desc(desc) is None:
        return

    def etb(g, c, pm, _d=desc):
        # el bot le da las fichas al rival que menos lo amenaza (el de más vida)
        _pick_opp(g, c, lambda o: _mk(g, o, _d))
    _add_etb(card, etb)


# --- Forbidden Orchard ---------------------------------------------------------
@line("whenever you tap this land for mana, target opponent creates a 1/1 colorless spirit creature token.")
def _forbidden_orchard(card, data, text, m):
    def trig(g, perm, **_kw):
        _pick_opp(g, perm.controller, lambda o: _mk(g, o, "a 1/1 colorless spirit creature token"))
    _add_trig(card, "mana_tapped", trig)


# --- "at the beginning of your end step, each player creates …" (Grismold) -----
@pattern(r"at the beginning of your end step, each player creates (.+? creature tokens?\.?)")
def _eot_each_player_tokens(card, data, text, m):
    if _parser_handles(data, text):
        return
    desc = m.group(1)
    if _desc(desc) is None:
        return

    def trig(g, perm, player=None, _d=desc, **_kw):
        if player is not None and player is not perm.controller:
            return
        for pl in [perm.controller] + [o for o in g.opponents(perm.controller)]:
            if not pl.lost:
                _mk(g, pl, _d)
    _add_trig(card, "end_step", trig)


# --- Jadar ---------------------------------------------------------------------
@line("at the beginning of your end step, if you control no creatures with decayed, create a 2/2 black zombie "
      "creature token with decayed.")
def _jadar(card, data, text, m):
    def trig(g, perm, player=None, **_kw):
        c = perm.controller
        if player is not None and player is not c:
            return
        if any(pm.is_creature() and (getattr(pm.card, "decayed", False) or "decayed" in pm.keywords)
               for pm in c.battlefield):
            return
        _mk(g, c, "a 2/2 black zombie creature token with decayed")
    _add_trig(card, "end_step", trig)


# --- Lictor --------------------------------------------------------------------
@line("pheromone trail — when this creature enters, if a creature entered the battlefield under an opponent's "
      "control this turn, create a 3/3 green tyranid warrior creature token with trample.")
def _lictor(card, data, text, m):
    def etb(g, c, pm):
        if any((getattr(o, "_entered_kinds", None) or (None, {}))[0] == g.turn
               and o._entered_kinds[1].get("creature", 0) > 0 for o in g.opponents(c)):
            _mk(g, c, "a 3/3 green tyranid warrior creature token with trample")
    _add_etb(card, etb)


# --- Teyo / Trostani (ETB con nombre corto) se cubren con _etb_tokens ------------

# --- The Goose Mother ------------------------------------------------------------
@line("when ~ enters, create half x food tokens, rounded up.")
def _goose_mother(card, data, text, m):
    def etb(g, c, pm):
        x = int(getattr(pm.card, "_cast_x", 0) or 0) if getattr(pm, "_was_cast", False) else 0
        n = (x + 1) // 2
        if n:
            _resource(g, c, "food", n)
    _add_etb(card, etb)


# --- The Third Doctor -------------------------------------------------------------
@line("when ~ enters, create your choice of a clue token, a food token, or a treasure token.")
def _third_doctor(card, data, text, m):
    def etb(g, c, pm):
        big = sum(1 for x in c.battlefield if x.card.is_land()) < 6
        order = (["treasure", "clue", "food"] if big else ["clue", "treasure", "food"]) if c.life > 15 \
            else ["food", "treasure", "clue"]
        _choose(g, c, f"{pm.name}: elegí qué ficha crear",
                [(k.capitalize(), k) for k in order], lambda k: _resource(g, c, k), kind="mode")
    _add_etb(card, etb)


# --- Marneus Calgar: Chapter Master -------------------------------------------------
@line("chapter master — {6}: create two 2/2 white astartes warrior creature tokens with vigilance.")
def _marneus(card, data, text, m):
    def eff(g, c, perm, targets):
        _mk(g, c, "two 2/2 white astartes warrior creature tokens with vigilance")
    card.activated_abilities = tuple(card.activated_abilities or ()) + (
        {"cost": parse_cost("6"), "tap": False, "sacrifice_self": False, "sacrifice_other": None,
         "pay_life": 0, "discard": 0, "label": "Chapter Master: dos Astartes 2/2", "effect": eff,
         "target_spec": None, "target_count": 1, "is_copy_ability": False},)
    card.tags = set(card.tags) | {"tokens"}


# --- Halo Fountain -------------------------------------------------------------------
@pattern(r"(\{[^:]+\}), \{t\}, untap (a|two|fifteen) tapped creatures? you control: (.+)")
def _halo_fountain(card, data, text, m):
    if _parser_handles(data, text):
        return
    cost = parse_cost(cdb.mana_cost_to_str(m.group(1).upper()))
    n = 1 if m.group(2) == "a" else cdb._count_word(m.group(2))
    body = m.group(3).strip()
    if body.lower().startswith("you win the game"):
        def eff(g, c, perm, targets):
            for o in g.opponents(c):
                o.lost = True
            g.log(f"{c.name} gana la partida ({perm.name})")
        label = "Ganar la partida"
    elif body.lower().startswith("create"):
        _d = _check_desc(body[len("create "):])

        def eff(g, c, perm, targets, _d=_d):
            _mk(g, c, _d)
        label = "Crear un Citizen 1/1"
    else:
        _e = cdb._effect_any(body[0].upper() + body[1:])
        if _e is None:
            raise ValueError(body)

        def eff(g, c, perm, targets, _e=_e):
            _e(g, c)
        label = body.rstrip(".").capitalize()
    card.activated_abilities = tuple(card.activated_abilities or ()) + (
        {"cost": cost, "tap": True, "sacrifice_self": False, "sacrifice_other": None, "pay_life": 0,
         "discard": 0, "label": label, "effect": eff, "target_spec": None, "target_count": 1,
         "is_copy_ability": False, "extra_cost": [("untap_tapped", "creature", n)]},)


# --- muertes ---------------------------------------------------------------------
@line("whenever this creature or another creature you control with mana value 4 or greater dies, create two 1/1 "
      "green and white citizen creature tokens.")
def _caldaia(card, data, text, m):
    def cb(g, perm, player=None, self_death=False, subject=None, **_kw):
        if not self_death and (subject is None or subject is perm or player is not perm.controller
                               or _cmc(subject) < 4):
            return
        _mk(g, perm.controller, "two 1/1 green and white citizen creature tokens")
    _add_trig(card, "death", cb)


@line("whenever this creature or another human creature you control dies, create a tapped 2/2 black zombie "
      "creature token.")
def _xathrid(card, data, text, m):
    def cb(g, perm, player=None, self_death=False, subject=None, **_kw):
        if not self_death and (subject is None or subject is perm or player is not perm.controller
                               or not _sub(subject, "human")):
            return
        _mk(g, perm.controller, "a tapped 2/2 black zombie creature token")
    _add_trig(card, "death", cb)


@line("negative energy cone — whenever an attacking creature you control or a blocking creature an opponent "
      "controls dies, create a 2/2 black zombie creature token.")
def _death_tyrant(card, data, text, m):
    def cb(g, perm, player=None, self_death=False, subject=None, **_kw):
        sj = perm if self_death else subject
        if sj is None:
            return
        me = perm.controller
        att = getattr(sj, "attacking", None) is not None and (player or sj.controller) is me
        blk = bool(getattr(sj, "blocking", None)) and (player or sj.controller) in g.opponents(me)
        if att or blk:
            _mk(g, me, "a 2/2 black zombie creature token")
    _add_trig(card, "death", cb)


def _modified(pm, ctrl):
    """Modificada: con contadores, equipada o encantada por un Aura de su controlador."""
    if any(v > 0 for v in (pm.counters or {}).values()):
        return True
    for s in (getattr(pm, "_attached_lki", None) or []):
        subs = {x.lower() for x in s.card.subtypes}
        if "equipment" in subs or ("aura" in subs and s.controller is ctrl):
            return True
    return False


@line("whenever enchanted creature or another modified creature you control dies, create x 1/1 colorless spirit "
      "creature tokens, where x is that creature's power.")
def _one_with_the_kami(card, data, text, m):
    def cb(g, perm, player=None, subject=None, **_kw):
        if subject is None:
            return
        me = perm.controller
        host = perm in (getattr(subject, "_attached_lki", None) or []) or getattr(perm, "enchanting", None) is subject
        if not host and not (player is me and _modified(subject, me)):
            return
        x = max(0, subject.power)
        if x:
            _mk(g, me, "a 1/1 colorless spirit creature token", n=x)
    _add_trig(card, "death", cb)


# --- dejar el campo ("~ or another nontoken creature you control leaves") -----------
@pattern(r"whenever ~ or another nontoken creature you control leaves the battlefield, create (.+)")
def _leaves_tokens(card, data, text, m):
    if _parser_handles(data, text):
        return
    body = m.group(1).strip().rstrip(".")
    res = re.fullmatch(r"an? (mutagen|junk|treasure|food|clue|blood) token", body)
    if not res and _desc(body) is None:
        return

    def cb(g, perm, subject=None, player=None, _b=body, _r=res, **_kw):
        if subject is None:
            return
        if subject is not perm and (subject.is_token or not subject.is_creature()
                                    or (player or subject.controller) is not perm.controller):
            return
        if _r:
            _resource(g, perm.controller, _r.group(1))
        else:
            _mk(g, perm.controller, _b)
    _add_trig(card, "perm_leaves", cb)
    card.leaves_self_too = True


@line("whenever one or more artifacts you control leave the battlefield during your turn, create a 1/1 colorless "
      "construct artifact creature token. this ability triggers only once each turn.")
def _oni_cult_anvil(card, data, text, m):
    def cb(g, perm, subject=None, player=None, **_kw):
        me = perm.controller
        if subject is None or "artifact" not in subject.card.types or (player or subject.controller) is not me:
            return
        if _ap(g) is not me or getattr(perm, "_anvil_turn", None) == g.turn:
            return
        perm._anvil_turn = g.turn
        _mk(g, me, "a 1/1 colorless construct artifact creature token")
    _add_trig(card, "perm_leaves", cb)
    card.leaves_self_too = True


# --- entradas de otros permanentes -----------------------------------------------------
@line("whenever one or more other elves you control enter, create a 1/1 green elf warrior creature token. this "
      "ability triggers only once each turn.")
def _elvish_warmaster(card, data, text, m):
    def cb(g, perm, entered=None, **_kw):
        if entered is None or entered is perm or entered.controller is not perm.controller \
                or not _sub(entered, "elf"):
            return
        if getattr(perm, "_ew_turn", None) == g.turn:
            return
        perm._ew_turn = g.turn
        _mk(g, perm.controller, "a 1/1 green elf warrior creature token")
    _add_trig(card, "creature_enters", cb)


@line("whenever an aura or equipment you control enters, create a 2/2 red spirit creature token with menace.")
def _chishiro(card, data, text, m):
    def cb(g, perm, entered=None, **_kw):
        if entered is None or entered.controller is not perm.controller:
            return
        if _sub(entered.card, "aura") or _sub(entered.card, "equipment"):
            _mk(g, perm.controller, "a 2/2 red spirit creature token with menace")
    _add_trig(card, "perm_enters", cb)


@line("whenever a land enchanted player controls enters, you create a 2/2 black zombie creature token with decayed.")
def _curse_restless_dead(card, data, text, m):
    def cb(g, perm, entered=None, **_kw):
        ep = getattr(perm, "enchanting_player", None)
        if entered is None or ep is None or not entered.card.is_land() or entered.controller is not ep:
            return
        _mk(g, perm.controller, "a 2/2 black zombie creature token with decayed")
    _add_trig(card, "perm_enters", cb)


@line("whenever an aura you control becomes attached to a creature you control, create a 1/1 white human soldier "
      "creature token.")
def _siona(card, data, text, m):
    # evento genérico "attached": al entrar anexada o al anexarse después (moverla, reanexar)
    def cb(g, perm, subject=None, host=None, **_kw):
        me = perm.controller
        if subject is None or subject.controller is not me or not _sub(subject.card, "aura"):
            return
        if host is None or not isinstance(host, Permanent) or host.controller is not me or not host.is_creature():
            return
        _mk(g, me, "a 1/1 white human soldier creature token")
    _add_trig(card, "attached", cb)


@line("whenever an artifact or creature an opponent controls enters untapped, they may tap that permanent. if they "
      "don't, you create a 1/1 white vampire creature token with lifelink.")
def _charismatic_conqueror(card, data, text, m):
    def cb(g, perm, entered=None, **_kw):
        me = perm.controller
        if entered is None or entered.controller not in g.opponents(me):
            return
        if not ({"artifact", "creature"} & set(entered.card.types) or entered.is_creature()):
            return
        if getattr(entered, "_entered_tapped", entered.tapped):
            return
        opp = entered.controller

        def _no():
            _mk(g, me, "a 1/1 white vampire creature token with lifelink")

        def _tap():
            if _on_bf(entered) and not entered.tapped:
                entered.tapped = True
                g.log(f"{opp.name} gira {entered.name} ({perm.name})")
            else:
                _no()
        if entered.tapped or not _on_bf(entered):
            _no()
            return
        if _human(g, opp):
            cdb._route_choice(g, opp, lambda: cdb._human_target_choice(
                g, opp, "may", f"{perm.name}: ¿girás {entered.name}? (si no, {me.name} crea un Vampiro 1/1)",
                [("Girarlo", True), ("No girarlo", False)], lambda v: _tap() if v else _no()), _tap)
            return
        # bot: no gira lo que da maná o tiene habilidades de {T}
        uses_tap = entered.card.produces is not None or any(
            a.get("tap") for a in (entered.card.activated_abilities or ()))
        _no() if uses_tap else _tap()
    _add_trig(card, "perm_enters", cb)


def _fabricate(g, ctrl, pm, n=1):
    """Fabricate N: contadores +1/+1 sobre la criatura o N Servos 1/1."""
    def _ctr():
        if _on_bf(pm):
            g.add_counters(pm, "+1/+1", n)

    def _servo():
        _create(g, ctrl, _tpl("Servo", (1, 1), "", "Artifact Creature", "Servo"), n)
    opts = [(f"{n} contador(es) +1/+1 sobre {pm.name}", _ctr), (f"{n} Servo(s) 1/1", _servo)]
    if not (pm.power >= 2 or len(ctrl.creatures()) <= 2):
        opts.reverse()
    _choose(g, ctrl, f"Fabricate {n} ({pm.name})", opts, lambda f: f(), kind="mode")


@line("other nontoken creatures you control have fabricate 1.")
def _cayth(card, data, text, m):
    def cb(g, perm, entered=None, **_kw):
        if entered is None or entered is perm or entered.is_token or entered.controller is not perm.controller:
            return
        _fabricate(g, perm.controller, entered, 1)
    _add_trig(card, "creature_enters", cb)


@line("whenever another nontoken legendary permanent you control enters, you may pay {1}. if you do, create a "
      "token that's a copy of it. that token gains haste. sacrifice it at the beginning of the next end step.")
def _cadric(card, data, text, m):
    def cb(g, perm, entered=None, **_kw):
        me = perm.controller
        if entered is None or entered is perm or entered.is_token or entered.controller is not me \
                or not entered.card.is_legendary():
            return

        def _do():
            for tk in _copy_tok(g, me, entered.card):
                tk.perma_keywords.add("haste")
                g.delayed_end.append(lambda gg, _t=tk: _on_bf(_t) and gg.to_graveyard(_t, "sacrificio (fin de turno)"))
        _pay_may(g, me, "1", f"{perm.name}: ¿pagás {{1}} para copiar {entered.name}?", _do)
    _add_trig(card, "perm_enters", cb)


@line("the \"legend rule\" doesn't apply to tokens you control.")
def _no_legend_rule_tokens(card, data, text, m):
    card.no_legend_rule_tokens = True


# --- ataques ---------------------------------------------------------------------------
def _cmdr_attacking(g, me, declared):
    return [a for a in declared if a.controller is me and (
        me.is_commander(getattr(a.card, "_real", None) or a.card) or me.is_commander(a.card))]


@line("whenever you attack with this creature and/or your commander, for each opponent, create a 1/1 red goblin "
      "creature token that's tapped and attacking that player.")
def _ainok(card, data, text, m):
    def cb(g, perm, player=None, **_kw):
        me = perm.controller
        if player is not None and player is not me:
            return
        dec = _declared(g)
        if perm not in dec and not _cmdr_attacking(g, me, dec):
            return
        for o in g.opponents(me):
            if not o.lost:
                _mk(g, me, "a 1/1 red goblin creature token", attacking=o)
    _add_trig(card, "you_attack", cb)


@line("whenever you attack with your commander, if you control an artifact with mana value 4 or greater, create a "
      "4/4 green rhino creature token with trample.")
def _wkabi(card, data, text, m):
    def cb(g, perm, player=None, **_kw):
        me = perm.controller
        if player is not None and player is not me:
            return
        if not _cmdr_attacking(g, me, _declared(g)):
            return
        if any("artifact" in x.card.types and _cmc(x) >= 4 for x in me.battlefield):
            _mk(g, me, "a 4/4 green rhino creature token with trample")
    _add_trig(card, "you_attack", cb)


@pattern(r"whenever one or more (nontoken )?(goblins|vampires|vehicles) you control attack, create (.+)")
def _one_or_more_attack(card, data, text, m):
    if _parser_handles(data, text):
        return
    nontoken = bool(m.group(1))
    sub = m.group(2)[:-1]
    body = m.group(3).strip().rstrip(".")
    attacking = body.endswith("that's tapped and attacking")
    if attacking:
        body = body[: -len(" that's tapped and attacking")]
    if _desc(body) is None:
        return

    def cb(g, perm, player=None, _b=body, _s=sub, _nt=nontoken, _at=attacking, **_kw):
        me = perm.controller
        if player is not None and player is not me:
            return
        ats = [a for a in _declared(g) if a.controller is me and _sub(a, _s) and not (_nt and a.is_token)]
        if not ats:
            return
        _mk(g, me, _b, attacking=(_default_defender(g, me, ats[0]) if _at else None))
    _add_trig(card, "you_attack", cb)


@line("whenever a creature you control that's enchanted or equipped attacks, create a junk token.")
def _dogmeat(card, data, text, m):
    def cb(g, perm, attacker=None, **_kw):
        if attacker is None or attacker.controller is not perm.controller:
            return
        if any(getattr(s, "enchanting", None) is attacker for pl in g.players for s in pl.battlefield
               if _sub(s.card, "aura") or _sub(s.card, "equipment")):
            _resource(g, perm.controller, "junk")
    _add_trig(card, "creature_attacks", cb)


@line("whenever a zombie token you control with power 6 or greater attacks, it gains lifelink until end of turn.")
def _dreadhorde_lifelink(card, data, text, m):
    if _named_wired(card, "creature_attacks"):
        return
    def cb(g, perm, attacker=None, **_kw):
        if attacker is None or attacker.controller is not perm.controller or not attacker.is_token:
            return
        if _sub(attacker, "zombie") and attacker.power >= 6:
            attacker.temp_keywords.add("lifelink")
            g.log(f"{attacker.name} gana vínculo vital ({perm.name})")
    _add_trig(card, "creature_attacks", cb)


@line("whenever ~ attacks, populate. the token enters tapped and attacking.")
def _ghired(card, data, text, m):
    def cb(g, perm, defender=None, **_kw):
        me = perm.controller
        toks = sorted([x for x in me.battlefield if x.is_token and x.is_creature()], key=_val, reverse=True)
        if not toks:
            return
        d = defender or _default_defender(g, me, perm)
        _choose(g, me, f"{perm.name}: elegí qué ficha poblar", [(_lbl(g, t), t) for t in toks],
                lambda t: _copy_tok(g, me, t.card, attacking=d))
    _add_trig(card, "attacks", cb)


@line("whenever this creature enters or attacks, create a number of 1/1 colorless gnome artifact creature tokens "
      "equal to its power.")
def _thunderhulk(card, data, text, m):
    if _named_wired(card, "attacks"):
        return
    def go(g, perm):
        n = max(0, perm.power)
        if n:
            _create(g, perm.controller, _tpl("Gnome", (1, 1), "", "Artifact Creature", "Gnome"), n)
    _add_etb(card, lambda g, c, pm: go(g, pm))
    _add_trig(card, "attacks", lambda g, perm, **_kw: go(g, perm))


_ELEMENTAL_PT = "a green and white elemental creature token with \"this token's power and toughness are each " \
                "equal to the number of creatures you control.\""


@line("whenever this creature enters or attacks, create a green and white elemental creature token with \"this "
      "token's power and toughness are each equal to the number of creatures you control.\"")
def _vernal_sovereign(card, data, text, m):
    _add_etb(card, lambda g, c, pm: _elemental(g, c))
    _add_trig(card, "attacks", lambda g, perm, **_kw: _elemental(g, perm.controller))


def _elemental(g, ctrl):
    t = _tpl("Elemental", (0, 0), "GW", "Creature", "Elemental",
             "This creature's power and toughness are each equal to the number of creatures you control.")
    return _create(g, ctrl, t)


@line("whenever an opponent casts a spell during your turn and when this creature dies, create a green and white "
      "elemental creature token with \"this token's power and toughness are each equal to the number of creatures "
      "you control.\"")
def _voice_of_resurgence(card, data, text, m):
    def cast(g, perm, caster=None, **_kw):
        me = perm.controller
        if caster is None or caster is me or caster not in g.opponents(me) or _ap(g) is not me:
            return
        _elemental(g, me)
    _add_trig(card, "opp_cast", cast)

    def death(g, perm, self_death=False, **_kw):
        if self_death:
            _elemental(g, perm.controller)
    _add_trig(card, "death", death)


@line("whenever a player attacks one or more of your opponents, that attacking player creates a treasure token.")
def _jolene(card, data, text, m):
    def cb(g, perm, attacker=None, defender=None, **_kw):
        me = perm.controller
        if attacker is None or defender is None or defender not in g.opponents(me):
            return
        key = (g.turn, id(attacker))
        if getattr(perm, "_jolene_key", None) == key:
            return
        perm._jolene_key = key
        _resource(g, attacker, "treasure")
    _add_trig(card, "player_attacks", cb)


@line("whenever ~ attacks, you may sacrifice two blood tokens. if you do, you may put a vampire card from your "
      "hand onto the battlefield tapped and attacking. it gains indestructible until end of turn.")
def _strefan(card, data, text, m):
    def cb(g, perm, defender=None, **_kw):
        me = perm.controller
        blood = [x for x in me.battlefield if x.is_token and _sub(x.card, "blood")]
        if len(blood) < 2:
            return
        vamps = sorted([c for c in me.hand if c.is_creature() and _sub(c, "vampire")], key=_cmc, reverse=True)

        def _sac():
            for b in blood[:2]:
                if _on_bf(b):
                    g.to_graveyard(b, "sacrificio (coste)")
            hand_v = [c for c in vamps if c in me.hand]
            if not hand_v:
                return

            def _put(c):
                if c not in me.hand:
                    return
                me.hand.remove(c)
                pm = g.move_to_battlefield(c, me)
                if pm is None:
                    return
                pm.summoning_sick = False
                _set_attacking(g, pm, defender or _default_defender(g, me, perm))
                pm.temp_keywords.add("indestructible")
                g.log(f"{me.name} pone {c.name} atacando ({perm.name})")
            _choose(g, me, f"{perm.name}: ¿qué Vampiro ponés atacando?", [(c.name, c) for c in hand_v], _put,
                    allow_none=True)
        _may(g, me, f"{perm.name}: ¿sacrificás dos fichas Blood?", _sac, auto=bool(vamps))
    _add_trig(card, "attacks", cb)


@line("whenever ~ attacks a player, for each other opponent, create a token that's a copy of ~ tapped and attacking "
      "that player, except it isn't legendary. sacrifice those tokens at end of combat.")
def _shredder(card, data, text, m):
    def cb(g, perm, defender=None, **_kw):
        me = perm.controller
        if not isinstance(defender, Player):
            return

        def _nonleg(c):
            c.supertypes = set(c.supertypes) - {"legendary"}
        made = []
        for o in g.opponents(me):
            if o is defender or o.lost:
                continue
            made += _copy_tok(g, me, perm.card, mod=_nonleg, attacking=o)

        def _sac(gg, _ms=made):
            for t in _ms:
                if _on_bf(t):
                    gg.to_graveyard(t, "sacrificio (fin del combate)")
        if made:
            g.end_combat_fx = list(getattr(g, "end_combat_fx", None) or []) + [_sac]
    _add_trig(card, "attacks", cb)


@line("whenever this creature attacks, for each creature token you control that entered this turn, create a "
      "tapped and attacking token that's a copy of that token. at the beginning of the next end step, sacrifice "
      "those tokens.")
def _redoubled_stormsinger(card, data, text, m):
    def cb(g, perm, defender=None, **_kw):
        me = perm.controller
        src = [x for x in me.battlefield if x.is_token and x.is_creature() and getattr(x, "_etb_turn", None) == g.turn]
        made = []
        d = defender or _default_defender(g, me, perm)
        for t in src:
            made += _copy_tok(g, me, t.card, attacking=d)
        if made:
            g.delayed_end.append(lambda gg, _ms=made: [gg.to_graveyard(t, "sacrificio (fin de turno)")
                                                       for t in _ms if _on_bf(t)])
    _add_trig(card, "attacks", cb)


@line("whenever ~ attacks, create a tapped and attacking token that's a copy of up to one other target nontoken "
      "creature you control. you get {e}{e}. at the beginning of the next end step, sacrifice that token unless you "
      "pay an amount of {e} equal to its mana value.")
def _satya(card, data, text, m):
    def cb(g, perm, defender=None, **_kw):
        me = perm.controller
        pool = sorted([x for x in me.creatures() if x is not perm and not x.is_token and g.can_target(me, x)],
                      key=_val, reverse=True)
        d = defender or _default_defender(g, me, perm)

        def _copy(x):
            if x is not None and _on_bf(x):
                for t in _copy_tok(g, me, x.card, attacking=d):
                    mv = _cmc(t)

                    def _end(gg, _t=t, _mv=mv):
                        def _pay_e():
                            me.energy = getattr(me, "energy", 0) - _mv
                            return True
                        _sac_unless_pay(gg, me, _t, Cost(0, ()), f"Satya: ¿pagás {_mv} de energía para conservar "
                                        f"{_t.name}?", pay_fn=_pay_e,
                                        can_fn=lambda: getattr(me, "energy", 0) >= _mv)
                    g.delayed_end.append(_end)
            me.energy = getattr(me, "energy", 0) + 2
            g.log(f"{me.name} obtiene {{E}}{{E}}")
        if not pool:
            _copy(None)
            return
        _choose(g, me, f"{perm.name}: elegí qué copiar (hasta una)", [(_lbl(g, x), x) for x in pool], _copy,
                allow_none=True, on_none=lambda: _copy(None))
    _add_trig(card, "attacks", cb)


@line("whenever you attack, you may create a tapped and attacking token that's a copy of target attacking "
      "legendary creature you control other than ~, except it's not legendary and it's a synth artifact creature "
      "in addition to its other types.")
def _shaun(card, data, text, m):
    def cb(g, perm, player=None, **_kw):
        me = perm.controller
        if player is not None and player is not me:
            return
        pool = sorted([a for a in _declared(g) if a.controller is me and a is not perm and a.card.is_legendary()
                       and a.is_creature() and g.can_target(me, a)], key=_val, reverse=True)

        def _mod(c):
            c.supertypes = set(c.supertypes) - {"legendary"}
            c.types = set(c.types) | {"artifact", "creature"}
            c.subtypes = set(c.subtypes) | {"Synth"}

        def _do(x):
            if _on_bf(x):
                _copy_tok(g, me, x.card, mod=_mod, attacking=x.attacking or _default_defender(g, me))
        if pool:
            _choose(g, me, f"{perm.name}: ¿copiar una criatura legendaria atacante?", [(_lbl(g, x), x) for x in pool],
                    _do, allow_none=True)
    _add_trig(card, "you_attack", cb)


# --- daño ("__x_damage": source, target, amount, combat) --------------------------------
def _dmg_key(g, combat):
    return (g.turn, getattr(g, "_dmg_step", 0)) if combat else (g.turn, "nc", getattr(g, "_res_seq", 0))


@line("whenever a kraken, leviathan, octopus, or serpent you control deals combat damage to a player, create a 9/9 "
      "blue kraken creature token.")
def _spawning_kraken(card, data, text, m):
    def cb(g, perm, source=None, target=None, amount=0, combat=False, **_kw):
        if not combat or amount <= 0 or not isinstance(target, Player) or not isinstance(source, Permanent):
            return
        if source.controller is not perm.controller:
            return
        if any(_sub(source, s) for s in ("kraken", "leviathan", "octopus", "serpent")):
            _mk(g, perm.controller, "a 9/9 blue kraken creature token")
    _add_trig(card, "__x_damage", cb)


_OUTLAWS = ("assassin", "mercenary", "pirate", "rogue", "warlock")


@line("whenever one or more outlaws you control deal combat damage to a player, create a treasure token.")
def _olivia(card, data, text, m):
    def cb(g, perm, source=None, target=None, amount=0, combat=False, **_kw):
        if not combat or amount <= 0 or not isinstance(target, Player) or not isinstance(source, Permanent):
            return
        if source.controller is not perm.controller or not any(_sub(source, s) for s in _OUTLAWS):
            return
        key = (_dmg_key(g, True), id(target))
        seen = perm.__dict__.setdefault("_olivia_seen", set())
        if key in seen:
            return
        seen.add(key)
        _resource(g, perm.controller, "treasure")
    _add_trig(card, "__x_damage", cb)


@line("whenever one or more pirates you control deal damage to your opponents, you create a treasure token for each "
      "opponent dealt damage.")
def _malcolm(card, data, text, m):
    def cb(g, perm, source=None, target=None, amount=0, combat=False, **_kw):
        me = perm.controller
        if amount <= 0 or not isinstance(target, Player) or target not in g.opponents(me):
            return
        if not isinstance(source, Permanent) or source.controller is not me or not _sub(source, "pirate"):
            return
        key = (_dmg_key(g, combat), id(target))
        seen = perm.__dict__.setdefault("_malcolm_seen", set())
        if key in seen:
            return
        seen.add(key)
        _resource(g, me, "treasure")
    _add_trig(card, "__x_damage", cb)


@line("when this creature enters and whenever one or more creature tokens you control deal combat damage to a "
      "player, this creature becomes prepared.")
def _inspired_skypainter(card, data, text, m):
    def etb(g, c, pm):
        pm._prepared = True
    _add_etb(card, etb)

    def cb(g, perm, source=None, target=None, amount=0, combat=False, **_kw):
        if combat and amount > 0 and isinstance(target, Player) and isinstance(source, Permanent) \
                and source.is_token and source.is_creature() and source.controller is perm.controller:
            perm._prepared = True
    _add_trig(card, "__x_damage", cb)


@line("when ~ deals combat damage to a player, sacrifice it and create that many treasure tokens.")
def _rms_titanic(card, data, text, m):
    def cb(g, perm, amount=0, **_kw):
        if _on_bf(perm):
            g.to_graveyard(perm, "sacrificio (RMS Titanic)")
        if amount > 0:
            _resource(g, perm.controller, "treasure", amount)
    _add_trig(card, "combat_damage_to_player", cb)


@line("whenever this creature deals combat damage to a player or planeswalker, copy the next loyalty ability you "
      "activate this turn when you activate it. you may choose new targets for the copy.")
def _jayas_phoenix(card, data, text, m):
    def cb(g, perm, source=None, target=None, amount=0, combat=False, **_kw):
        if source is not perm or not combat or amount <= 0:
            return
        if not (isinstance(target, Player) or (isinstance(target, Permanent) and target.is_planeswalker())):
            return
        me = perm.controller
        ent = {}

        def _on_loy(gg, player=None, perm=None, **_k):
            if player is not me or ent.get("done") or perm is None:
                return
            ent["done"] = True
            gg.temp_triggers = [e for e in gg.temp_triggers if e is not ent.get("e")]
            eff = getattr(perm, "_last_loy_eff", None)
            if eff is None:
                return
            gg.log(f"{me.name} copia la habilidad de lealtad de {perm.name}")
            gg.stack.append(StackObject(me, (lambda g3, _e=eff, _p=perm: _e(g3, me, _p)), source=perm.card,
                                        label=f"copy:loyalty:{perm.name}", kind="ability", perm=perm,
                                        is_copy_ability=True))
        g.add_temp_trigger("loyalty_act", _on_loy, me, until="eot", label="Jaya's Phoenix")
        ent["e"] = g.temp_triggers[-1]
    _add_trig(card, "__x_damage", cb)


# --- mantenimiento / final de turno / combate -----------------------------------------
@line("at the beginning of your upkeep, you lose 1 life and amass zombies 1.")
def _dreadhorde_upkeep(card, data, text, m):
    if _named_wired(card, "upkeep"):
        return
    def cb(g, perm, player=None, **_kw):
        me = perm.controller
        if player is not None and player is not me:
            return
        me.life -= 1
        g.log(f"{me.name} pierde 1 de vida ({perm.name})")
        _amass(g, me, "Zombie", 1)
    _add_trig(card, "upkeep", cb)


def _amass(g, me, kind, n):
    army = next((pm for pm in me.battlefield if _sub(pm, "army")), None)
    if army is None:
        made = _create(g, me, _tpl("Army", (0, 0), "B", "Creature", f"{kind} Army"))
        army = made[0] if made else None
    if army is not None:
        army.added_subtypes.add(kind)
        g.add_counters(army, "+1/+1", n)
        g.log(f"Amasar {kind} {n}: {army.name} crece")


@line("at the beginning of each upkeep, if you don't control a pest creature token, create a 1/1 black and green "
      "pest creature token with \"when this token dies, you gain 1 life.\"")
def _pest_rescuer(card, data, text, m):
    def cb(g, perm, **_kw):
        me = perm.controller
        if any(x.is_token and x.is_creature() and _sub(x, "pest") for x in me.battlefield):
            return
        _mk(g, me, "a 1/1 black and green pest creature token with \"when this token dies, you gain 1 life.\"")
    _add_trig(card, "each_upkeep", cb)


@line("at the beginning of your end step, each player loses 4 life unless they sacrifice a nontoken creature of "
      "their choice.")
def _bellowing_mauler(card, data, text, m):
    def cb(g, perm, player=None, **_kw):
        me = perm.controller
        if player is not None and player is not me:
            return
        order = [me] + [o for o in g.opponents(me)]
        for pl in order:
            if pl.lost:
                continue
            pool = sorted([x for x in pl.creatures() if not x.is_token and not g._unsacrificable(x)], key=_val)

            def _lose(_pl=pl):
                _pl.life -= 4
                g.log(f"{_pl.name} pierde 4 de vida ({perm.name})")

            def _sac(x, _pl=pl):
                if _on_bf(x):
                    g.to_graveyard(x, "sacrificio forzado")
                    g.log(f"{_pl.name} sacrifica {x.name} ({perm.name})")
                else:
                    _lose(_pl)
            if not pool:
                _lose()
                continue
            if _human(g, pl):
                opts = [("Perder 4 de vida", None)] + [(f"Sacrificar {_lbl(g, x)}", x) for x in pool]
                cdb._route_choice(g, pl, lambda _o=opts, _s=_sac, _l=_lose: cdb._human_target_choice(
                    g, pl, "sacrifice", f"{perm.name}: perdé 4 de vida o sacrificá una criatura no ficha", _o,
                    lambda x, _s=_s, _l=_l: _l() if x is None else _s(x)), _lose)
                continue
            weak = pool[0]
            if pl.life <= 8 or (weak.power + weak.toughness) <= 3 and pl.life <= 20:
                _sac(weak)
            else:
                _lose()
    _add_trig(card, "end_step", cb)


@line("at the beginning of combat on your turn, bolster x, where x is the number of differently named artifact "
      "tokens you control.")
def _sandsteppe(card, data, text, m):
    def cb(g, perm, player=None, **_kw):
        me = perm.controller
        if player is not None and player is not me:
            return
        x = len({t.name for t in me.battlefield if t.is_token and "artifact" in t.card.types})
        crs = me.creatures()
        if not x or not crs:
            return
        lo = min(c.toughness for c in crs)
        pool = sorted([c for c in crs if c.toughness == lo], key=_val, reverse=True)
        _choose(g, me, f"Reforzar {x}: elegí la criatura", [(_lbl(g, c), c) for c in pool],
                lambda c: g.add_counters(c, "+1/+1", x))
    _add_trig(card, "begin_combat", cb)


@line("raid — at end of combat on your turn, if you attacked this turn, create a junk token for each opponent you "
      "attacked.")
def _rose(card, data, text, m):
    def cb(g, perm, player=None, **_kw):
        me = perm.controller
        if player is not me or _ap(g) is not me or getattr(me, "attacked_turn", None) != g.turn:
            return
        opps = {id(a.attacking): a.attacking for pl in g.players for a in pl.battlefield
                if a.controller is me and isinstance(a.attacking, Player)}
        opps.update({id(a.attacking): a.attacking for a in (getattr(g, "_last_declared", None) or [])
                     if a.controller is me and isinstance(a.attacking, Player)})
        n = len(opps)
        if n:
            _resource(g, me, "junk", n)
    _add_trig(card, "end_combat", cb)


def _control_back(g, perm, what):
    for pl in g.players:
        for pm in list(pl.battlefield):
            if what == "nontoken permanents" and pm.is_token:
                continue
            if what == "creatures" and not pm.is_creature():
                continue
            own = _owner_of(g, pm)
            if own is not pm.controller and not own.lost:
                _gain_control(g, pm, own, f" ({perm.name})")


@line("at the beginning of each end step, each player gains control of all nontoken permanents they own.")
def _brooding_saurian(card, data, text, m):
    _add_trig(card, "each_end_step", lambda g, perm, **_kw: _control_back(g, perm, "nontoken permanents"))


@line("at the beginning of your end step, each player gains control of all creatures they own.")
def _trostani_control(card, data, text, m):
    def cb(g, perm, player=None, **_kw):
        if player is not None and player is not perm.controller:
            return
        _control_back(g, perm, "creatures")
    _add_trig(card, "end_step", cb)


# --- lanzar hechizos ------------------------------------------------------------------
@line("whenever you cast a noncreature spell, create an x/x blue shark creature token with flying, where x is that "
      "spell's mana value.")
def _shark_typhoon(card, data, text, m):
    if _named_wired(card, "cast"):
        return
    def cb(g, perm, player=None, card=None, **_kw):
        if player is not perm.controller or card is None or card.is_creature():
            return
        x = _cmc(card) + (int(getattr(card, "_cast_x", 0) or 0) if getattr(card, "x_spell", False) else 0)
        if x <= 0:
            g.log(f"{perm.name}: el hechizo tiene valor de maná 0 (Tiburón 0/0)")
        t = _tpl("Shark", (x, x), "U", "Creature", "Shark", "Flying")
        _create(g, perm.controller, t)
    _add_trig(card, "cast", cb)


@line("whenever a player casts their first spell each turn, they create a treasure token.")
def _pain_distributor(card, data, text, m):
    def cb(g, perm, caster=None, card=None, **_kw):
        if caster is None or card is None or getattr(card, "_cast_n", 0) != 1:
            return
        _resource(g, caster, "treasure")
    _add_trig(card, "any_cast", cb)


def _copy_on_cast(card, pred, mod=None, once=False, may=False, retarget=False, gate=None):
    """'Whenever you cast <pred> spell, copy it' (copias de permanentes -> fichas)."""
    def cb(g, perm, player=None, card=None, **_kw):
        me = perm.controller
        if player is not me or card is None or not pred(card):
            return
        if gate is not None and not gate(g, perm, card):
            return
        if once and getattr(perm, "_copy_once_turn", None) == g.turn:
            return
        obj = _spell_obj(g, card)
        if obj is None:
            return

        def _do():
            if once:
                perm._copy_once_turn = g.turn
            _copy_spell(g, me, obj, mod=mod, retarget=retarget)
        if may:
            _may(g, me, f"{perm.name}: ¿copiás {card.name}?", _do)
        else:
            _do()
    return cb


@line("whenever you cast a faerie or wizard permanent spell, copy it.")
def _archmage_of_echoes(card, data, text, m):
    _add_trig(card, "cast", _copy_on_cast(
        card, lambda c: _is_permanent_card(c) and (_sub(c, "faerie") or _sub(c, "wizard"))))


@line("solved — whenever you cast a nonlegendary creature spell, copy that spell.")
def _case_shifting_visage(card, data, text, m):
    _add_trig(card, "cast", _copy_on_cast(
        card, lambda c: c.is_creature() and not c.is_legendary(), gate=lambda g, perm, c: getattr(perm, "solved", False)))


def _nonleg(c):
    c.supertypes = set(c.supertypes) - {"legendary"}


@line("time lord's prerogative — whenever you cast a historic spell, copy it, except the copy isn't legendary. this "
      "ability triggers only once each turn.")
def _sixth_doctor(card, data, text, m):
    _add_trig(card, "cast", _copy_on_cast(card, _historic, mod=_nonleg, once=True))


def _spirit11(c):
    c.power, c.toughness = 1, 1
    c.subtypes = set(c.subtypes) | {"Spirit"}
    c.__dict__.pop("cda_pt", None)


@line("whenever you cast a nonlegendary creature spell with flying, you may copy it, except the copy is a 1/1 spirit "
      "in addition to its other types. do this only once each turn.")
def _donal(card, data, text, m):
    _add_trig(card, "cast", _copy_on_cast(
        card, lambda c: c.is_creature() and not c.is_legendary() and "flying" in (c.keywords or ()),
        mod=_spirit11, once=True, may=True))


@line("whenever you cast an instant or sorcery spell from your library, copy it. you may choose new targets for the "
      "copy.")
def _melek(card, data, text, m):
    _add_trig(card, "cast", _copy_on_cast(
        card, lambda c: bool({"instant", "sorcery"} & set(c.types)), retarget=True,
        gate=lambda g, perm, c: getattr(c, "_lib_cast", None) == (g.turn, getattr(c, "_cast_n", None))))


@line("when you cast this spell while you control your commander, copy this spell. you may choose a new target for "
      "the copy.")
def _ancestral_communion(card, data, text, m):
    def ct(g, ctrl):
        if not any(ctrl.is_commander(getattr(pm.card, "_real", None) or pm.card) for pm in ctrl.battlefield):
            return
        obj = _spell_obj(g, getattr(g, "_cast_trig_card", None))
        if obj is not None:
            _copy_spell(g, ctrl, obj, retarget=True)
    _add_cast_trigger(card, ct)


def _spell_without_line(card, data, text):
    """El parser arma mal el efecto del hechizo cuando hay una línea 'when you cast
    this spell': se rearma el efecto con el resto del texto."""
    oracle = cdb._strip_reminder(data.get("oracle_text") or "")
    rest = "\n".join(ln for ln in cdb._ability_lines(oracle) if ln.strip() != text.strip())
    if not rest.strip():
        return
    c2 = cdb.build_card_from_data(dict(data, oracle_text=rest))
    if c2.on_cast_resolve is not None:
        card.on_cast_resolve = c2.on_cast_resolve
        card.target_spec = c2.target_spec
        card.target_count = c2.target_count


@line("morbid — when you cast this spell, if a creature died this turn, you may copy ~ and may choose a new target "
      "for the copy.")
def _malicious_affliction(card, data, text, m):
    _spell_without_line(card, data, text)
    def ct(g, ctrl):
        if getattr(g, "death_turn", None) != g.turn:
            return
        obj = _spell_obj(g, getattr(g, "_cast_trig_card", None))
        if obj is None:
            return
        _may(g, ctrl, "¿Copiás el hechizo (mórbido)?", lambda: _copy_spell(g, ctrl, obj, retarget=True))
    _add_cast_trigger(card, ct)


def _could_target(g, caster, card, pm):
    spec = getattr(card, "target_spec", None)
    ok = Game._SPEC_OK.get(spec or "")
    if ok is None or not ok(pm) or not g.can_target(caster, pm):
        return False
    if spec and spec.startswith("own") and pm.controller is not caster:
        return False
    if spec and spec.startswith("opp") and pm.controller is caster:
        return False
    return True


@line("whenever a player casts an instant or sorcery spell that targets only this creature, that player copies that "
      "spell for each other creature they control that the spell could target. each copy targets a different one "
      "of those creatures.")
def _mirrorwing(card, data, text, m):
    def cb(g, perm, caster=None, card=None, **_kw):
        if caster is None or card is None or not ({"instant", "sorcery"} & set(card.types)):
            return
        obj = _spell_obj(g, card)
        if obj is None or not obj.targets or any(t is not perm for t in obj.targets):
            return
        for cr in [x for x in caster.creatures() if x is not perm and _could_target(g, caster, card, x)]:
            cp = g.copy_spell_on_stack(obj, controller=caster)
            if cp is not None:
                cp.targets = [cr]
    _add_trig(card, "any_cast", cb)


@line("whenever you cast a noncreature spell that targets only ~, you may choose any number of other creatures that "
      "spell could target and pay {2} for each of those creatures. if you do, for each of those creatures, copy that "
      "spell. the copy targets that creature.")
def _feather(card, data, text, m):
    def cb(g, perm, player=None, card=None, **_kw):
        me = perm.controller
        if player is not me or card is None or card.is_creature():
            return
        obj = _spell_obj(g, card)
        if obj is None or not obj.targets or any(t is not perm for t in obj.targets):
            return
        cands = [x for pl in g.players for x in pl.battlefield
                 if x is not perm and x.is_creature() and _could_target(g, me, card, x)]
        if not cands:
            return

        def _done(chosen):
            for cr in chosen:
                if not me.can_pay(Cost(2, ())):
                    break
                me.pay(Cost(2, ()))
                cp = g.copy_spell_on_stack(obj, controller=me)
                if cp is not None:
                    cp.targets = [cr]
        if _human(g, me):
            cdb._multi_pick(g, me, f"{perm.name}: elegí criaturas para copiar {card.name} ({{2}} c/u)",
                            [(_lbl(g, x), x) for x in cands], _done)
        else:
            # bot: el hechizo apuntaba a su propia criatura -> beneficio: copia a las suyas
            mine = sorted([x for x in cands if x.controller is me], key=_val, reverse=True)
            _done(mine[:max(0, me.available_mana() // 2)])
    _add_trig(card, "cast", cb)


@line("whenever you cast an eldrazi spell, you may pay {c}{c}. if you do, copy all spells you control, then copy "
      "all other activated and triggered abilities you control. you may choose new targets for the copies.")
def _ulalek(card, data, text, m):
    def cb(g, perm, player=None, card=None, **_kw):
        me = perm.controller
        if player is not me or card is None or not _sub(card, "eldrazi"):
            return
        def _do():
            spells = [o for o in g.stack if o.controller is me and str(o.label).startswith(("spell:", "copy:"))
                      and getattr(o, "kind", "") == "spell"]
            abils = [o for o in g.stack if o.controller is me and getattr(o, "kind", "") in ("ability", "trigger")
                     and not str(o.label).startswith("spell:")]
            for o in spells:
                g.copy_spell_on_stack(o, controller=me, retarget=True)
            for o in abils:
                g.copy_ability_on_stack(o, controller=me)
        _pay_may(g, me, Cost(0, ("C", "C")), f"{perm.name}: ¿pagás {{C}}{{C}} para copiar todo?", _do)
    _add_trig(card, "cast", cb)


@line("if you would copy a spell one or more times, instead copy it that many times plus an additional time. you "
      "may choose new targets for the additional copy.")
def _twinning_staff(card, data, text, m):
    card.spell_copy_extra = 1


@line("{2}, return ~ to its owner's hand: copy target instant or sorcery spell you control. you may choose new "
      "targets for the copy.")
def _rootha(card, data, text, m):
    def _mine(g, c):
        return [o for o in g.stack if o.controller is c and getattr(o, "kind", "") == "spell"
                and {"instant", "sorcery"} & set(getattr(getattr(o, "source", None), "types", ()) or ())]

    def eff(g, c, perm, targets):
        objs = [o for o in (targets or []) if isinstance(o, StackObject) and o in _mine(g, c)] or _mine(g, c)
        if not objs:
            g.log(f"{c.name}: no hay instantáneo/conjuro propio para copiar")
            return
        _choose(g, c, "Elegí el hechizo a copiar", [(o.source.name, o) for o in objs],
                lambda o: _copy_spell(g, c, o, retarget=True))
    card.activated_abilities = tuple(card.activated_abilities or ()) + (
        {"cost": parse_cost("2"), "tap": False, "sacrifice_self": False, "sacrifice_other": None, "pay_life": 0,
         "discard": 0, "label": "Copiar un instantáneo/conjuro propio", "effect": eff, "target_spec": None,
         "target_count": 1, "is_copy_ability": False, "extra_cost": [("bounce_self", None, 1)],
         "only_if": lambda g, c: bool(_mine(g, c))},)


# --- descartar / ciclar / moler / tirar dados -----------------------------------------
@line("whenever you discard a creature card, you may pay {2}{u}. if you do, create a tapped token that's a copy of "
      "that card, except it's a 4/4 black zombie.")
def _hashaton(card, data, text, m):
    def cb(g, perm, player=None, card=None, **_kw):
        me = perm.controller
        if player is not me or card is None or not card.is_creature():
            return

        def _mod(c):
            c.power, c.toughness = 4, 4
            c.__dict__.pop("cda_pt", None)
            c.colors = {"B"}
            c.color_id = {"B"}
            c.subtypes = {"Zombie"}

        _pay_may(g, me, "2U", f"{perm.name}: ¿pagás {{2}}{{U}} para crear una copia Zombi 4/4 de {card.name}?",
                 lambda: _copy_tok(g, me, card, mod=_mod, tapped=True))
    _add_trig(card, "discarded", cb)


@line("whenever you discard a creature card, you may pay {2}. if you do, create a 3/2 colorless eldrazi horror "
      "creature token.")
def _wharf_infiltrator(card, data, text, m):
    def cb(g, perm, player=None, card=None, **_kw):
        me = perm.controller
        if player is not me or card is None or not card.is_creature():
            return
        _pay_may(g, me, "2", f"{perm.name}: ¿pagás {{2}} para crear un Eldrazi Horror 3/2?",
                 lambda: _mk(g, me, "a 3/2 colorless eldrazi horror creature token"))
    _add_trig(card, "discarded", cb)


@line("whenever you discard one or more nonland cards for the first time each turn, create a junk token.")
def _veronica(card, data, text, m):
    def cb(g, perm, player=None, card=None, **_kw):
        me = perm.controller
        if player is not me or card is None or card.is_land():
            return
        if getattr(perm, "_veronica_turn", None) == g.turn:
            return
        perm._veronica_turn = g.turn
        _resource(g, me, "junk")
    _add_trig(card, "discarded", cb)


@line("whenever an opponent discards a creature card, create a 2/2 black zombie creature token.")
def _waste_not_zombie(card, data, text, m):
    def cb(g, perm, player=None, card=None, **_kw):
        if player is None or player not in g.opponents(perm.controller) or card is None or not card.is_creature():
            return
        _mk(g, perm.controller, "a 2/2 black zombie creature token")
    _add_trig(card, "opp_discarded", cb)


@line("whenever an opponent discards a land card, add {b}{b}.")
def _waste_not_mana(card, data, text, m):
    def cb(g, perm, player=None, card=None, **_kw):
        if player is None or player not in g.opponents(perm.controller) or card is None or not card.is_land():
            return
        perm.controller.add_mana("BB", g)
        g.log(f"{perm.controller.name} agrega {{B}}{{B}} ({perm.name})")
    _add_trig(card, "opp_discarded", cb)


@line("whenever you cycle another card for the first time each turn, create a 1/1 white human soldier creature token.")
def _valiant_rescuer(card, data, text, m):
    def cb(g, perm, player=None, card=None, **_kw):
        me = perm.controller
        if player is not me or card is None or card is perm.card:
            return
        if getattr(perm, "_vr_turn", None) == g.turn:
            return
        perm._vr_turn = g.turn
        _mk(g, me, "a 1/1 white human soldier creature token")
    _add_trig(card, "cycled", cb)


@line("hive mind — whenever a player mills one or more creature cards, you create a 1/1 black horror creature token.")
def _zellix(card, data, text, m):
    def cb(g, perm, cards=None, **_kw):
        if any(c.is_creature() for c in (cards or ())):
            _mk(g, perm.controller, "a 1/1 black horror creature token")
    _add_trig(card, "milled", cb)


@line("whenever you roll a 4 or higher, create a 3/3 colorless robot artifact creature token. if you rolled 6 or "
      "higher, instead create that token and a treasure token.")
def _mr_house(card, data, text, m):
    def cb(g, perm, player=None, value=0, **_kw):
        me = perm.controller
        if player is not me or (value or 0) < 4:
            return
        _create(g, me, _tpl("Robot", (3, 3), "", "Artifact Creature", "Robot"))
        if value >= 6:
            _resource(g, me, "treasure")
    _add_trig(card, "die_roll", cb)


# --- sacrificios / fichas creadas -------------------------------------------------------
@line("whenever you sacrifice a nontoken elemental, create a token that's a copy of it. the token gains haste until "
      "end of turn. at the beginning of your next end step, sacrifice it unless you pay {w}{u}{b}{r}{g}.")
def _ashling(card, data, text, m):
    def cb(g, perm, player=None, subject=None, **_kw):
        me = perm.controller
        if player is not me or subject is None or subject.is_token or not _sub(subject, "elemental"):
            return
        for tk in _copy_tok(g, me, subject.card):
            tk.temp_keywords.add("haste")
            _at_your_next_end_step(g, me, lambda gg, _t=tk: _sac_unless_pay(
                gg, me, _t, "WUBRG", f"¿Pagás {{W}}{{U}}{{B}}{{R}}{{G}} para conservar {_t.name}?"), "Ashling")
    _add_trig(card, "sacrificed", cb)


@line("whenever an opponent sacrifices a nontoken permanent, put that card onto the battlefield under your control.")
def _it_that_betrays(card, data, text, m):
    def cb(g, perm, player=None, subject=None, **_kw):
        me = perm.controller
        if player is None or player not in g.opponents(me) or subject is None or subject.is_token:
            return
        real = getattr(subject.card, "_real", None) or subject.card
        for pl in g.players:
            if real in pl.graveyard:
                pl.graveyard.remove(real)
                g.emit("leaves_graveyard", player=pl, card=real)
                pm = g.move_to_battlefield(real, me)
                if pm is not None:
                    pm._fx_owner = pl
                    g.log(f"{me.name} pone {real.name} en el campo bajo su control ({perm.name})")
                return
    _add_trig(card, "sacrificed", cb)


@line("whenever you create or sacrifice a token, each opponent loses 1 life.")
def _mirkwood_bats(card, data, text, m):
    def _drain(g, perm):
        def _r(gg, _p=perm):
            for o in gg.opponents(_p.controller):
                o.life -= 1
            gg.log(f"{_p.name}: cada rival pierde 1 de vida")
        _push(g, perm.controller, _r, perm, f"trigger:{perm.name}")

    def plus(g, src, tok, batch):
        _drain(g, src)
    card.token_plus = plus

    def sac(g, perm, player=None, subject=None, **_kw):
        if player is perm.controller and subject is not None and subject.is_token:
            for o in g.opponents(perm.controller):
                o.life -= 1
            g.log(f"{perm.name}: cada rival pierde 1 de vida")
    _add_trig(card, "sacrificed", sac)


# --- activar habilidades -----------------------------------------------------------------
@line("whenever an opponent activates an ability of a permanent that isn't a mana ability, you create a 1/1 white "
      "zombie creature token. this ability triggers only once each turn.")
def _wizened_mentor(card, data, text, m):
    def go(g, perm):
        if getattr(perm, "_wm_turn", None) == g.turn:
            return
        perm._wm_turn = g.turn
        _mk(g, perm.controller, "a 1/1 white zombie creature token")

    def cb(g, perm, activator=None, **_kw):
        if _kw.get("mana_ability"):
            return                                   # "that isn't a mana ability"
        if activator is not None and activator in g.opponents(perm.controller):
            go(g, perm)
    _add_trig(card, "opp_activated", cb)

    def loy(g, perm, player=None, **_kw):           # las de lealtad también son activadas
        if player is not None and player in g.opponents(perm.controller):
            go(g, perm)
    _add_trig(card, "loyalty_act", loy)


@line("whenever you activate an ability of an artifact or creature that isn't a mana ability, if one or more "
      "permanents were sacrificed to activate it, you may copy that ability. you may choose new targets for the copy.")
def _ashnod(card, data, text, m):
    def cb(g, perm, **info):
        sj = info.get("subject")
        if info.get("mana_ability") or info.get("obj") is None:
            return                                   # "that isn't a mana ability"
        if sj is None or not (sj.is_creature() or "artifact" in sj.card.types) or not info.get("sacrificed"):
            return
        me = perm.controller
        _may(g, me, f"{perm.name}: ¿copiás la habilidad de {sj.name}?", lambda: _copy_ability(g, me, info))
    _add_trig(card, "you_activated", cb)


@line("whenever an ability of equipped creature is activated, if it isn't a mana ability, you may pay {1}. if you "
      "do, copy that ability. you may choose new targets for the copy.")
def _battlemage_bracers(card, data, text, m):
    def cb(g, perm, **info):
        if info.get("mana_ability") or info.get("obj") is None:
            return                                   # "if it isn't a mana ability"
        me = perm.controller
        _pay_may(g, me, "1", f"{perm.name}: ¿pagás {{1}} para copiar la habilidad?",
                 lambda: _copy_ability(g, me, info))
    _add_trig(card, "ench_activated", cb)


@line("whenever you activate an ability that isn't a mana ability, if life was paid to activate it, you may pay "
      "that much life again. if you do, copy that ability. you may choose new targets for the copy.")
def _verrak(card, data, text, m):
    def cb(g, perm, **info):
        if info.get("mana_ability") or info.get("obj") is None:
            return                                   # "that isn't a mana ability"
        n = info.get("life_paid") or 0
        me = perm.controller
        if n <= 0 or me.life <= n:
            return

        def _do():
            me.life -= n
            g.log(f"{me.name} paga {n} de vida otra vez ({perm.name})")
            _copy_ability(g, me, info)
        _may(g, me, f"{perm.name}: ¿pagás {n} de vida para copiar la habilidad?", _do, auto=me.life - n > 10)
    _add_trig(card, "you_activated", cb)


# =========================================================================== #
# reemplazos de creación de fichas
# =========================================================================== #

def _extra_tokens(g, src, batch, fn, nomult=False, inherit=True):
    """Crea fichas ADICIONALES de un reemplazo: mismo lote (no re-dispara reemplazos
    por lote), sin re-aplicar este mismo reemplazo y, si `nomult`, sin dobladores.
    `inherit=False` (reemplazos de una vez por evento): las fichas extra quedan
    expuestas a los demás reemplazos aunque se creen dentro de otro."""
    skip = set(getattr(g, "_tok_repl_skip", None) or ()) if inherit else set()
    prev = (getattr(g, "_tok_repl_skip", None), getattr(g, "_tok_batch_force", None), getattr(g, "_tok_nomult", False))
    g._tok_repl_skip = skip | {id(src)}
    g._tok_batch_force = batch
    g._tok_nomult = nomult or prev[2]
    try:
        fn()
    finally:
        g._tok_repl_skip, g._tok_batch_force, g._tok_nomult = prev


@line("if one or more tokens would be created under your control, those tokens plus that many 1/1 green squirrel "
      "creature tokens are created instead.")
def _chatterfang(card, data, text, m):
    def plus(g, src, tok, batch):
        _extra_tokens(g, src, batch, lambda: _mk(g, src.controller, "a 1/1 green squirrel creature token"),
                      nomult=True)
    card.token_plus = plus


def _once_per_batch(src, batch):
    done = src.__dict__.setdefault("_tok_batches", set())
    if batch in done:
        return False
    done.add(batch)
    if len(done) > 64:
        done.clear()
        done.add(batch)
    return True


@line("if one or more tokens would be created under your control, those tokens plus a mutagen token are created "
      "instead.")
def _donatello(card, data, text, m):
    def plus(g, src, tok, batch):
        if _once_per_batch(src, batch):
            _extra_tokens(g, src, batch, lambda: _resource(g, src.controller, "mutagen"), inherit=False)
    card.token_plus = plus


@line("if one or more artifact tokens would be created under your control, those tokens plus an additional 1/1 "
      "colorless thopter artifact creature token with flying are created instead.")
def _stridehangar(card, data, text, m):
    def plus(g, src, tok, batch):
        if "artifact" in tok.card.types and _once_per_batch(src, batch):
            _extra_tokens(g, src, batch, lambda: _create(
                g, src.controller, _tpl("Thopter", (1, 1), "", "Artifact Creature", "Thopter", "Flying")),
                inherit=False)
    card.token_plus = plus


@line("when this creature enters, each token that would be created under an opponent's control this turn is "
      "created under your control instead.")
def _crafty_cutpurse(card, data, text, m):
    def etb(g, c, pm):
        g.token_redirects = [e for e in (getattr(g, "token_redirects", None) or []) if e[1] == g.turn] + [(c, g.turn)]
        g.log(f"{c.name}: este turno las fichas de sus rivales se crean bajo su control")
    _add_etb(card, etb)


def _tok_event(batch):
    """Evento de creación de fichas: (turno, resolución). Un "Create two …" del parser
    genérico crea cada ficha por separado (lotes distintos) pero es UNA creación."""
    return batch[:2] if isinstance(batch, tuple) and len(batch) == 3 else batch


def _batch_choice(src, batch, decide):
    """Elección cacheada por lote (una por creación de fichas)."""
    batch = _tok_event(batch)
    ch = src.__dict__.setdefault("_tok_choice", {})
    if batch not in ch:
        if len(ch) > 32:
            ch.clear()
        ch[batch] = decide()
    return ch[batch]


_JINNIE = {"cat": ("Cat", (2, 2), "Haste"), "dog": ("Dog", (3, 1), "Vigilance")}


def _jinnie_tpl(k):
    nm, pt, kw = _JINNIE[k]
    return _tpl(nm, pt, "G", "Creature", nm, kw)


@line("if you would create one or more tokens, you may instead create that many 2/2 green cat creature tokens with "
      "haste or that many 3/1 green dog creature tokens with vigilance.")
def _jinnie_fay(card, data, text, m):
    def bot_pick(g, src, tok_card):
        # reemplaza fichas de criatura chicas sin habilidades; no toca recursos (Treasure, etc.)
        if not tok_card.is_creature() or (tok_card.power or 0) + (tok_card.toughness or 0) >= 4 \
                or tok_card.triggers or tok_card.activated_abilities or tok_card.on_etb or tok_card.static_mod:
            return None
        return "cat" if _ap(g) is src.controller and getattr(src.controller, "attacked_turn", None) != g.turn \
            else "dog"

    _JF_OPTS = [("Dejar las fichas como son", None), ("Gatos 2/2 verdes con prisa", "cat"),
                ("Perros 3/1 verdes con vigilancia", "dog")]

    def repl(g, src, tok_card, player, batch):
        if player is not src.controller:
            return None
        if _human(g, player):
            # el humano decide COMO PARTE del reemplazo, antes de que existan las fichas
            # (Game.sync_choice); sin punto de reintento, se le pregunta tras crearlas
            k = _batch_choice(src, batch, lambda: g.sync_choice(
                player, f"jinnie:{src.name}",
                f"{src.name}: vas a crear fichas ({tok_card.name}). ¿Crear en su lugar esa cantidad de Gatos "
                f"2/2 con prisa o de Perros 3/1 con vigilancia?", _JF_OPTS, lambda: None))
        else:
            k = _batch_choice(src, batch, lambda: bot_pick(g, src, tok_card))
        if k is None or k is NotImplemented:
            return None
        return _cp.deepcopy(_jinnie_tpl(k)), player
    card.token_replace = repl
    card.sync_choice_src = True

    # humano sin punto de reintento (p. ej. en una ventana de combate): se le pregunta
    # tras crear el lote y las fichas pasan a ser Gatos/Perros
    def plus(g, src, tok, batch):
        me = src.controller
        if not _human(g, me) or tok.controller is not me:
            return
        if (src.__dict__.get("_tok_choice") or {}).get(_tok_event(batch), NotImplemented) is not NotImplemented:
            return                       # ya decidió antes de crearlas
        pend = src.__dict__.setdefault("_jf_pending", {})
        batch = _tok_event(batch)
        if batch in pend:
            pend[batch].append(tok)
            return
        pend[batch] = [tok]

        def _apply(k, _b=batch):
            toks = [t for t in pend.pop(_b, []) if _on_bf(t)]
            if k is None:
                return
            for t in toks:
                t.card = _cp.deepcopy(_jinnie_tpl(k))
            g.log(f"{me.name}: las fichas se crean como {_JINNIE[k][0]}s ({src.name})")
        cdb._route_choice(g, me, lambda: cdb._human_target_choice(
            g, me, "mode", f"{src.name}: ¿crear en su lugar Gatos 2/2 con prisa o Perros 3/1 con vigilancia?",
            [("Dejar las fichas como son", None), ("Gatos 2/2 con prisa", "cat"), ("Perros 3/1 con vigilancia", "dog")],
            _apply), lambda: _apply(None))
    card.token_plus = plus


@line("the first time you would create one or more tokens during each of your turns, you may instead choose a "
      "creature other than ~ and create that many tokens that are copies of that creature.")
def _esix(card, data, text, m):
    def _first(g, src, batch):
        me = src.controller
        if _ap(g) is not me:
            return False
        fb = getattr(src, "_esix_first", None)
        if fb is None or fb[0] != g.turn:
            src._esix_first = (g.turn, _tok_event(batch))
            return True
        return fb[1] == _tok_event(batch)

    def _pool(g, src):
        return sorted([x for pl in g.players for x in pl.battlefield if x.is_creature() and x is not src],
                      key=lambda x: (_cmc(x), _val(x)), reverse=True)

    def repl(g, src, tok_card, player, batch):
        if player is not src.controller or not _first(g, src, batch):
            return None
        if _human(g, player):
            # el humano decide COMO PARTE del reemplazo, antes de que existan las fichas
            pool = _pool(g, src)
            if not pool:
                return None
            tgt = _batch_choice(src, batch, lambda: g.sync_choice(
                player, f"esix:{src.name}",
                f"{src.name}: vas a crear fichas ({tok_card.name}). ¿Crear en su lugar esa cantidad de copias "
                f"de otra criatura?", [("No, crear las fichas como son", None)] + [(_lbl(g, x), x) for x in pool],
                lambda: None))
            if tgt is None or tgt is NotImplemented:
                return None
            return _clean_copy(tgt.card), player
        tgt = _batch_choice(src, batch, lambda: next(iter(_pool(g, src)), None))
        if tgt is None or (tok_card.is_creature() and (tok_card.power or 0) >= tgt.power
                           and not tgt.card.triggers and not tgt.card.on_etb):
            return None
        return _clean_copy(tgt.card), player
    card.token_replace = repl
    card.sync_choice_src = True

    # humano sin punto de reintento: se le pregunta tras crear el lote
    def plus(g, src, tok, batch):
        me = src.controller
        if not _human(g, me) or tok.controller is not me or not _first(g, src, batch):
            return
        if (src.__dict__.get("_tok_choice") or {}).get(_tok_event(batch), NotImplemented) is not NotImplemented:
            return                       # ya decidió antes de crearlas
        pend = src.__dict__.setdefault("_esix_pending", {})
        batch = _tok_event(batch)
        if batch in pend:
            pend[batch].append(tok)
            return
        pend[batch] = [tok]
        pool = _pool(g, src)

        def _apply(x, _b=batch):
            toks = [t for t in pend.pop(_b, []) if _on_bf(t)]
            if x is None:
                return
            for t in toks:
                t.card = _clean_copy(x.card)
                if t.card.on_etb:
                    t.card.on_etb(g, me, t)
            g.log(f"{me.name}: las fichas se crean como copias de {x.name} ({src.name})")
        if pool:
            cdb._route_choice(g, me, lambda: cdb._human_target_choice(
                g, me, "etb_target", f"{src.name}: ¿crear copias de otra criatura en lugar de esas fichas?",
                [(_lbl(g, x), x) for x in pool], _apply, allow_none=True, on_none=lambda: _apply(None)),
                lambda: _apply(None))
    card.token_plus = plus


# =========================================================================== #
# copias de permanentes
# =========================================================================== #

def _enter_as_copy_etb(types, extra=None, tapped=False, bot_pool=None):
    """'You may have this <x> enter as a copy of any <tipos> on the battlefield':
    el permanente pasa a ser la copia y se resuelve el ETB de lo copiado."""
    def _ok(pm):
        return any((t == "creature" and pm.is_creature()) or t in pm.card.types for t in types)

    def etb(g, ctrl, perm):
        pool = [pm for pl in g.players for pm in pl.battlefield if pm is not perm and _ok(pm)]
        if bot_pool is not None:
            pool = bot_pool(g, ctrl, perm, pool)
        else:
            pool.sort(key=lambda pm: (_val(pm)[0] if pm.is_creature() else 0, _cmc(pm)), reverse=True)
        if not pool:
            return
        guard = _human(g, ctrl) and perm.is_creature()
        if guard:
            perm.temp_pt[1] += 1000          # que no muera por SBA mientras el humano elige

        def _become(tg):
            if guard:
                perm.temp_pt[1] -= 1000
            if not _on_bf(perm):
                return
            nc = _become_copy(g, perm, tg.card, extra=extra)
            if tapped:
                perm.tapped = True
            if "planeswalker" in nc.types and nc.loyalty:
                perm.counters["loyalty"] = nc.loyalty
            g.log(f"{ctrl.name}: {perm.name} entra como copia de {tg.name}")
            if nc.on_etb:
                nc.on_etb(g, ctrl, perm)
            g.sba()

        def _none():
            if guard:
                perm.temp_pt[1] -= 1000
                g.sba()
        _choose(g, ctrl, "Elegí qué copiar al entrar", [(_lbl(g, pm), pm) for pm in pool], _become,
                allow_none=True, on_none=_none)
    return etb


@line("you may have this enchantment enter as a copy of any enchantment on the battlefield.")
def _copy_enchantment(card, data, text, m):
    _add_etb(card, _enter_as_copy_etb(("enchantment",)))


@line("you may have this enchantment enter as a copy of any artifact or enchantment on the battlefield.")
def _mirrormade(card, data, text, m):
    _add_etb(card, _enter_as_copy_etb(("artifact", "enchantment")))


@line("polymorphine — you may have this creature enter tapped as a copy of any creature on the battlefield, except "
      "it has \"when this creature enters, destroy up to one other target creature with the same name as this "
      "creature.\"")
def _callidus(card, data, text, m):
    def _extra(nc):
        def _destroy(g, ctrl, perm):
            pool = sorted([x for pl in g.players for x in pl.battlefield if x is not perm and x.is_creature()
                           and x.name == perm.name and g.can_target(ctrl, x)],
                          key=lambda x: (x.controller is not ctrl, _val(x)), reverse=True)
            if not _human(g, ctrl):
                pool = [x for x in pool if x.controller is not ctrl]
            _choose(g, ctrl, f"{perm.name}: destruí hasta una criatura con el mismo nombre",
                    [(_lbl(g, x), x) for x in pool], lambda x: g.destroy(x, "Callidus Assassin"), allow_none=True)
        prev = nc.on_etb
        nc.on_etb = (lambda g, c, pm, _p=prev, _d=_destroy: (_p(g, c, pm) if _p else None, _d(g, c, pm)))

    def _bot_pool(g, ctrl, perm, pool):
        # el bot copia la mejor criatura rival (y destruye la original)
        return sorted(pool, key=lambda pm: (pm.controller is not ctrl, _val(pm)), reverse=True)
    _add_etb(card, _enter_as_copy_etb(("creature",), extra=_extra, tapped=True, bot_pool=_bot_pool))


@line("when this aura enters attached to a creature, each other nontoken creature you control becomes a copy of "
      "that creature.")
def _infinite_reflection_etb(card, data, text, m):
    card.copy_host_on_etb = True
    def etb(g, ctrl, perm):
        host = getattr(perm, "enchanting", None)
        if not isinstance(host, Permanent) or not host.is_creature() or not _on_bf(host):
            return
        for x in list(ctrl.battlefield):
            if x is not host and x.is_creature() and not x.is_token:
                _become_copy(g, x, host.card)
        g.log(f"{ctrl.name}: sus criaturas no ficha se vuelven copias de {host.name}")
    _add_etb(card, etb)


@line("nontoken creatures you control enter as a copy of enchanted creature.")
def _infinite_reflection_static(card, data, text, m):
    def repl(g, src, ecard, player, is_token):
        host = getattr(src, "enchanting", None)
        if is_token or player is not src.controller or not isinstance(host, Permanent) or not _on_bf(host):
            return None
        if not (ecard.is_creature() or "creature" in ecard.types):
            return None
        real = getattr(ecard, "_real", None) or ecard
        nc = _clean_copy(host.card)
        nc._real = real
        nc._owner = player
        nc._fd_kind = "copy"
        for a in ("_resolving_cast", "_cast_from_hand", "_kicked", "_cast_x"):
            if a in ecard.__dict__:
                nc.__dict__[a] = ecard.__dict__[a]
        g._proxies.append(nc)
        return nc
    card.enter_replace = repl


@line("at the beginning of combat on your turn, you may have ~ become a copy of another target creature you control "
      "until end of turn, except its name is ~. if you do, ~ and that creature each get +2/+0 and gain haste until "
      "end of turn and attack this turn if able.")
def _gogo(card, data, text, m):
    nm = data.get("name") or card.name

    def cb(g, perm, player=None, **_kw):
        me = perm.controller
        if player is not None and player is not me:
            return
        pool = sorted([x for x in me.creatures() if x is not perm and g.can_target(me, x)], key=_val, reverse=True)
        if not pool:
            return

        def _do(x):
            if not _on_bf(x) or not _on_bf(perm):
                return
            _become_copy(g, perm, x.card, name=nm, until_eot=True)
            for c in (perm, x):
                c.temp_pt[0] += 2
                c.temp_keywords.add("haste")
                c.must_attack = True
            g.log(f"{perm.name} se vuelve copia de {x.name} hasta el final del turno")
        if _human(g, me):
            _choose(g, me, f"{nm}: ¿volverte copia de otra criatura?", [(_lbl(g, x), x) for x in pool], _do,
                    allow_none=True)
        elif pool[0].power >= max(2, perm.power):
            _do(pool[0])
    _add_trig(card, "begin_combat", cb)


@line("whenever a dragon you control enters, you may have ~ become a copy of it until end of turn, except its name "
      "is ~ and it's legendary in addition to its other types.")
def _sarkhan_soul_aflame(card, data, text, m):
    nm = data.get("name") or card.name

    def cb(g, perm, entered=None, **_kw):
        me = perm.controller
        if entered is None or entered.controller is not me or not entered.is_creature() or not _sub(entered, "dragon"):
            return

        def _do():
            if _on_bf(perm) and _on_bf(entered):
                _become_copy(g, perm, entered.card, name=nm, until_eot=True,
                             extra=lambda c: setattr(c, "supertypes", set(c.supertypes) | {"legendary"}))
                g.log(f"{nm} se vuelve copia de {entered.name} hasta el final del turno")
        _may(g, me, f"{nm}: ¿volverte copia de {entered.name}?", _do, auto=entered.power > perm.power)
    _add_trig(card, "creature_enters", cb)


@line("whenever this creature attacks, you may have it become a copy of another target dinosaur you control, except "
      "its name is ~ and it has this ability.")
def _sunfrill(card, data, text, m):
    nm = data.get("name") or card.name

    def cb(g, perm, **_kw):
        me = perm.controller
        pool = sorted([x for x in me.creatures() if x is not perm and _sub(x, "dinosaur") and g.can_target(me, x)],
                      key=_val, reverse=True)
        if not pool:
            return

        def _do(x):
            if _on_bf(x) and _on_bf(perm):
                _become_copy(g, perm, x.card, name=nm, extra=lambda c: _add_trig(c, "attacks", cb))
                g.log(f"{nm} se vuelve copia de {x.name}")
        if _human(g, me):
            _choose(g, me, f"{nm}: ¿volverte copia de otro Dinosaurio?", [(_lbl(g, x), x) for x in pool], _do,
                    allow_none=True)
        elif _val(pool[0]) > _val(perm):
            _do(pool[0])
    _add_trig(card, "attacks", cb)


@line("choose target creature you control. each other creature becomes a copy of that creature until end of turn, "
      "except it isn't legendary.")
def _nanogene(card, data, text, m):
    def eff(g, ctrl, targets):
        tg = next((t for t in (targets or []) if isinstance(t, Permanent) and _on_bf(t) and t.controller is ctrl), None)
        if tg is None:
            pool = sorted([x for x in ctrl.creatures() if g.can_target(ctrl, x)], key=_val, reverse=True)
            tg = pool[0] if pool else None
        if tg is None:
            return
        for pl in g.players:
            for x in list(pl.battlefield):
                if x is not tg and x.is_creature():
                    _become_copy(g, x, tg.card, until_eot=True, extra=_nonleg)
        g.log(f"Cada otra criatura se vuelve copia de {tg.name} hasta el final del turno")
    card.on_cast_resolve = eff
    card.target_spec = "own_creature"
    card.target_count = 1


@line("whenever this creature attacks or blocks, target opponent reveals cards from the top of their library until "
      "they reveal a creature card. this creature becomes a copy of that card until end of turn. then that player "
      "puts all cards revealed this way on the bottom of their library in a random order.")
def _nascent_metamorph(card, data, text, m):
    def go(g, perm, **_kw):
        me = perm.controller

        def _rev(o):
            revealed, hit = [], None
            while o.library:
                c = o.library.pop()
                revealed.append(c)
                if c.is_creature():
                    hit = c
                    break
            if hit is not None and _on_bf(perm):
                _become_copy(g, perm, hit, until_eot=True)
                g.log(f"{perm.name} se vuelve copia de {hit.name} hasta el final del turno")
            g.rng.shuffle(revealed)
            o.library[0:0] = revealed
        _pick_opp(g, me, _rev, bot=lambda os: max(os, key=lambda o: len(o.library)))
    _add_trig(card, "attacks", go)
    _add_trig(card, "blocks", go)


@line("as this creature enters or is turned face up, you may choose another creature on the battlefield. if you do, "
      "until this creature is turned face down, it becomes a copy of that creature, except it has \"at the "
      "beginning of your upkeep, you may turn this creature face down.\"")
def _vesuvan(card, data, text, m):
    def _choose_copy(g, ctrl, perm):
        pool = sorted([x for pl in g.players for x in pl.battlefield if x is not perm and x.is_creature()],
                      key=_val, reverse=True)
        if not pool:
            return

        def _extra(nc):
            def _up(gg, pm, player=None, **_k):
                c = pm.controller
                if player is not None and player is not c:
                    return

                def _down():
                    if not _on_bf(pm):
                        return
                    real = getattr(pm.card, "_real", None) or pm.card
                    old = pm.card
                    pm.card = gg._face_down_proxy(real, c, "morph")
                    gg._drop_proxy(old)
                    gg.log(f"{c.name} pone boca abajo {real.name}")
                _may(gg, c, "¿Poner esta criatura boca abajo?", _down, auto=False)
            _add_trig(nc, "upkeep", _up)

        def _become(x):
            if _on_bf(x) and _on_bf(perm):
                _become_copy(g, perm, x.card, extra=_extra)
                g.log(f"{perm.name} se vuelve copia de {x.name}")
        guard = _human(g, ctrl)
        if guard:
            perm.temp_pt[1] += 1000

        def _b(x):
            if guard:
                perm.temp_pt[1] -= 1000
            _become(x)

        def _n():
            if guard:
                perm.temp_pt[1] -= 1000
                g.sba()
        _choose(g, ctrl, "Elegí qué copiar", [(_lbl(g, x), x) for x in pool], _b, allow_none=True, on_none=_n)
    _add_etb(card, _choose_copy)
    prev = getattr(card, "on_turn_face_up", None)
    card.on_turn_face_up = (lambda g, p, pm, _p=prev: (_p(g, p, pm) if _p else None, _choose_copy(g, p, pm)))


@line("as this creature enters, turn all other nontoken creatures face down.")
def _ixidron_etb(card, data, text, m):
    def etb(g, ctrl, perm):
        for pl in g.players:
            for x in list(pl.battlefield):
                if x is perm or x.is_token or not x.is_creature() or x.card.name == g.FACE_DOWN_NAME:
                    continue
                real = getattr(x.card, "_real", None) or x.card
                old = x.card
                x.card = g._face_down_proxy(real, _owner_of(g, x), "ixidron")
                if old is not real:
                    g._drop_proxy(old)
        g.log(f"{perm.name}: las demás criaturas no ficha quedan boca abajo")
    _add_etb(card, etb)


@line("~'s power and toughness are each equal to the number of face-down creatures on the battlefield.")
def _ixidron_pt(card, data, text, m):
    def cda(g, ctrl):
        n = sum(1 for pl in g.players for x in pl.battlefield
                if x.is_creature() and x.card.name == g.FACE_DOWN_NAME)
        return (n, n)
    card.cda_pt = cda


@line("whenever this creature evolves, create a token that's a copy of it.")
def _watchful_radstag(card, data, text, m):
    has_evolve = any(k.lower() == "evolve" for k in (data.get("keywords") or ()))
    prev = None if has_evolve else (card.triggers or {}).get("creature_enters")

    def cb(g, perm, entered=None, **kw):
        before = perm.counters.get("+1/+1", 0)
        if has_evolve:
            # evolve: si la que entra tiene más fuerza o resistencia, +1/+1 (y "evoluciona")
            if entered is not None and entered is not perm and entered.controller is perm.controller \
                    and entered.is_creature() and (entered.power > perm.power or entered.toughness > perm.toughness):
                g.add_counters(perm, "+1/+1", 1)
                g.log(f"{perm.name} evoluciona")
        elif prev is not None:
            prev(g, perm, entered=entered, **kw)
        if perm.counters.get("+1/+1", 0) > before and _on_bf(perm):
            _push(g, perm.controller, lambda gg, _p=perm: _copy_tok(gg, _p.controller, _p.card), perm,
                  f"trigger:{perm.name}:evoluciona")
    trg = dict(card.triggers or {})
    trg["creature_enters"] = cb
    card.triggers = trg


@line("when this artifact enters, if it was kicked, create two tapped tokens that are copies of this artifact.")
def _skyclave_relic(card, data, text, m):
    def etb(g, ctrl, perm):
        if getattr(perm, "_was_cast", False) and getattr(perm.card, "_kicked", False):
            _copy_tok(g, ctrl, perm.card, n=2, tapped=True)
    _add_etb(card, etb)


@line("when this artifact enters, if it was cast, target opponent creates a token that's a copy of it.")
def _wedding_ring(card, data, text, m):
    def etb(g, ctrl, perm):
        if getattr(perm, "_was_cast", False):
            _pick_opp(g, ctrl, lambda o: _copy_tok(g, o, perm.card), bot=lambda os: min(os, key=lambda o: o.life))
    _add_etb(card, etb)


@line("whenever an opponent who controls an artifact named ~ gains life during their turn, you gain that much life.")
def _wedding_ring_life(card, data, text, m):
    nm = (data.get("name") or card.name).lower()

    def cb(g, perm, player=None, amount=0, **_kw):
        me = perm.controller
        if player is None or player not in g.opponents(me) or _ap(g) is not player or amount <= 0:
            return
        if any("artifact" in x.card.types and x.name.lower() == nm for x in player.battlefield):
            g.gain_life(me, amount)
    _add_trig(card, "__x_any_gain_life", cb)


@line("when you cast this spell, for each opponent, choose a creature that player controls. create a token that's a "
      "copy of one of those creatures, except its power is equal to the total power of those creatures, its "
      "toughness is equal to the total toughness of those creatures, and it's a colorless eldrazi creature.")
def _benthic_anomaly(card, data, text, m):
    def ct(g, ctrl):
        opps = [o for o in g.opponents(ctrl) if not o.lost and o.creatures()]
        chosen = []

        def _final():
            live = [x for x in chosen if _on_bf(x)] or chosen
            if not live:
                return
            tp = sum(max(0, x.power) for x in live)
            tt = sum(max(0, x.toughness) for x in live)

            def _make(base):
                def _mod(c, _p=tp, _t=tt):
                    c.power, c.toughness = _p, _t
                    c.__dict__.pop("cda_pt", None)
                    c.colors = {"C"}
                    c.color_id = set()
                    c.types = set(c.types) | {"creature"}
                    c.subtypes = {"Eldrazi"}
                _copy_tok(g, ctrl, base.card, mod=_mod)
            best = sorted(live, key=lambda x: (len(x.card.triggers or {}) + len(x.card.activated_abilities or ())
                                               + len(x.keywords), _cmc(x)), reverse=True)
            _choose(g, ctrl, "Elegí cuál copiar", [(_lbl(g, x), x) for x in best], _make)

        def _step(i):
            if i >= len(opps):
                _final()
                return
            o = opps[i]
            pool = sorted(o.creatures(), key=_val, reverse=True)
            _choose(g, ctrl, f"Elegí una criatura de {o.name}", [(_lbl(g, x), x) for x in pool],
                    lambda x: (chosen.append(x), _step(i + 1)))
        _step(0)
    _add_cast_trigger(card, ct)


@line("each player reveals the top card of their library. for each creature card revealed this way, create a token "
      "that's a copy of that card, except it's 1/1, it's a spirit in addition to its other types, and it has flying. "
      "if no creature cards were revealed this way, return ~ to its owner's hand.")
def _haunting_imitation(card, data, text, m):
    prev = card.on_cast_resolve

    def eff(g, ctrl, targets):
        if prev is not None:
            prev(g, ctrl, targets)
        found = []
        for pl in [ctrl] + g.opponents(ctrl):
            if pl.library:
                top = pl.library[-1]
                g.log(f"{pl.name} revela {top.name}")
                if top.is_creature():
                    found.append(top)

        def _mod(c):
            c.power, c.toughness = 1, 1
            c.__dict__.pop("cda_pt", None)
            c.subtypes = set(c.subtypes) | {"Spirit"}
            c.keywords = set(c.keywords) | {"flying"}
        for c in found:
            _copy_tok(g, ctrl, c, mod=_mod)
        if not found:
            src = getattr(g, "_resolving_card", None)
            if src is not None:
                src._hand_after_cast = True
                g.log(f"{src.name} vuelve a la mano de su dueño")
    card.on_cast_resolve = eff


@line("for each player, choose friend or foe. each friend creates a token that's a copy of a creature they control. "
      "each foe returns a creature they control to its owner's hand.")
def _zndrsplt_judgment(card, data, text, m):
    def eff(g, ctrl, targets):
        players = [ctrl] + [o for o in g.opponents(ctrl) if not o.lost]
        role = {}

        def _resolve_all():
            for pl in players:
                crs = pl.creatures()
                if not crs:
                    continue
                if role.get(id(pl)) == "friend":
                    best = sorted(crs, key=_val, reverse=True)
                    _choose(g, pl, "Amigo: elegí qué criatura tuya copiar", [(_lbl(g, x), x) for x in best],
                            lambda x, _p=pl: _copy_tok(g, _p, x.card))
                else:
                    worst = sorted(crs, key=_val)
                    _choose(g, pl, "Enemigo: elegí qué criatura tuya devolver a la mano", [(_lbl(g, x), x) for x in worst],
                            lambda x: cdb._bounce_pm(g, x, "vuelve a la mano de su dueño"))

        def _step(i):
            if i >= len(players):
                _resolve_all()
                return
            pl = players[i]
            dflt = "friend" if pl is ctrl else "foe"
            opts = [("Amigo", "friend"), ("Enemigo", "foe")]
            if dflt == "foe":
                opts.reverse()
            _choose(g, ctrl, f"{pl.name}: ¿amigo o enemigo?", opts,
                    lambda v, _p=pl: (role.__setitem__(id(_p), v), _step(i + 1)), kind="mode")
        _step(0)
    card.on_cast_resolve = eff


@line("whenever you attack, you may pay {2} and sacrifice an aura attached to ~. when you sacrifice an aura this way, "
      "for each other attacking creature you control, create a token that's a copy of that aura attached to that "
      "creature.")
def _three_dog(card, data, text, m):
    def cb(g, perm, player=None, **_kw):
        me = perm.controller
        if player is not None and player is not me:
            return
        auras = [s for pl in g.players for s in pl.battlefield if getattr(s, "enchanting", None) is perm
                 and _sub(s.card, "aura") and s.controller is me]
        others = [a for a in _declared(g) if a.controller is me and a is not perm and a.is_creature()]
        if not auras or not me.can_pay(Cost(2, ())) or (not others and not _human(g, me)):
            return

        def _go(aura):
            if not _on_bf(aura) or not me.can_pay(Cost(2, ())):
                return
            me.pay(Cost(2, ()))
            acard = aura.card
            g.to_graveyard(aura, "sacrificio (coste)")

            def _reflex(gg, _ac=acard):
                for cr in [a for a in _declared(gg) if a.controller is me and a is not perm and a.is_creature()]:
                    c = _clean_copy(_ac)
                    c.on_etb = None
                    for t in _create(gg, me, c):
                        t.enchanting = cr
                        cdb._grant_to_host(gg, t, cr)
                        gg.log(f"{me.name} crea una copia de {_ac.name} anexada a {cr.name}")
            _push(g, me, _reflex, perm, f"trigger:{perm.name}:reflejo")
        _choose(g, me, f"{perm.name}: ¿pagás {{2}} y sacrificás un Aura para copiarla?",
                [(a.name, a) for a in auras], _go, allow_none=True)
    _add_trig(card, "you_attack", cb)


def _perm_to_library(g, pm):
    """Un permanente va a la biblioteca de su dueño (las fichas dejan de existir)."""
    ctrl = pm.controller
    if pm not in ctrl.battlefield:
        return None
    owner = _owner_of(g, pm)
    ctrl.battlefield.remove(pm)
    g.note_departure(pm, "library")
    if pm.card.on_leave:
        pm.card.on_leave(g, ctrl, pm)
    g.emit("leave", perm=pm)
    g.emit("other_leaves", perm=pm)
    if pm.is_token:
        return None
    real = getattr(pm.card, "_real", None) or pm.card
    if getattr(pm.card, "_real", None) is not None:
        g._drop_proxy(pm.card)
    cmd = g.commander_owner(real)
    if cmd is not None:
        cmd.command.append(real)             # el comandante puede ir a la zona de mando
        g.log(f"{real.name} vuelve a la zona de mando")
        return None
    owner.library.append(real)
    return owner


@line("each player shuffles all creatures they own into their library. each player who shuffled a nontoken creature "
      "into their library this way reveals cards from the top of their library until they reveal a creature card, "
      "then puts that card onto the battlefield and the rest on the bottom of their library in a random order.")
def _collision_of_realms(card, data, text, m):
    def eff(g, ctrl, targets):
        shuffled = set()
        for pl in g.players:
            for pm in list(pl.battlefield):
                if pm.is_creature():
                    own = _perm_to_library(g, pm)
                    if own is not None:
                        shuffled.add(id(own))
        order = [ctrl] + g.opponents(ctrl)
        for pl in order:
            g.rng.shuffle(pl.library)
        for pl in order:
            if id(pl) not in shuffled or pl.lost:
                continue
            revealed, hit = [], None
            while pl.library:
                c = pl.library.pop()
                if c.is_creature():
                    hit = c
                    break
                revealed.append(c)
            g.rng.shuffle(revealed)
            pl.library[0:0] = revealed
            if hit is not None:
                g.move_to_battlefield(hit, pl)
                g.log(f"{pl.name} pone {hit.name} en el campo ({card.name})")
    card.on_cast_resolve = eff


@line("return all nonland permanents to their owners' hands. if you return four or more nontoken permanents you "
      "control this way, you may put a permanent card from your hand onto the battlefield.")
def _flood_of_tears(card, data, text, m):
    def eff(g, ctrl, targets):
        mine = 0
        for pl in g.players:
            for pm in list(pl.battlefield):
                if pm.card.is_land():
                    continue
                if pm.controller is ctrl and not pm.is_token:
                    mine += 1
                owner = _owner_of(g, pm)
                ok = cdb._bounce_pm(g, pm, "vuelve a la mano de su dueño")
                if ok and not pm.is_token and owner is not pm.controller:
                    real = getattr(pm.card, "_real", None) or pm.card
                    if real in pm.controller.hand:
                        pm.controller.hand.remove(real)
                        owner.hand.append(real)
        if mine >= 4:
            pool = sorted([c for c in ctrl.hand if _is_permanent_card(c)], key=_cmc, reverse=True)

            def _put(c):
                if c in ctrl.hand:
                    ctrl.hand.remove(c)
                    g.move_to_battlefield(c, ctrl)
                    g.log(f"{ctrl.name} pone {c.name} en el campo ({card.name})")
            _choose(g, ctrl, "¿Poner una carta de permanente de tu mano en el campo?", [(c.name, c) for c in pool],
                    _put, allow_none=True)
    card.on_cast_resolve = eff


@line("roll two d12 and choose one result. ~ deals damage equal to that result to each creature. then create a "
      "number of treasure tokens equal to the other result.")
def _reckless_endeavor(card, data, text, m):
    def eff(g, ctrl, targets):
        rolls = []
        for _ in range(2):
            r = g.rng.randint(1, 12)
            ctrl.last_roll = r
            rolls.append(r)
            g.log(f"{ctrl.name} tira un d12: sale {r}")
            g.emit("die_roll", player=ctrl, value=r)
        a, b = rolls
        src = getattr(g, "_resolving_card", None)

        def _apply(dmg_first):
            dmg, tre = (a, b) if dmg_first else (b, a)
            for pl in g.players:
                for pm in list(pl.battlefield):
                    if pm.is_creature():
                        g.deal_damage(src, pm, dmg)
            g.sba()
            _resource(g, ctrl, "treasure", tre)

        def _score(dmg, tre):
            s = 1.5 * tre
            for pl in g.players:
                for pm in pl.creatures():
                    if pm.toughness - pm.damage <= dmg:
                        s += (sum(_val(pm)) * (-1 if pm.controller is ctrl else 1))
            return s
        opts = [(f"Daño {a}, {b} Tesoros", True), (f"Daño {b}, {a} Tesoros", False)]
        if _score(b, a) > _score(a, b):
            opts.reverse()
        _choose(g, ctrl, "Elegí qué resultado es el daño", opts, _apply, kind="mode")
    card.on_cast_resolve = eff


@line("discover 10. if the discovered card's mana value is less than 10, create a number of tapped treasure tokens "
      "equal to the difference.")
def _hit_the_mother_lode(card, data, text, m):
    def eff(g, ctrl, targets):
        before = {id(c) for c in ctrl.library}
        lib0 = list(ctrl.library)
        g.discover(ctrl, 10)
        gone = [c for c in lib0 if c not in ctrl.library and not c.is_land()]
        hit = next((c for c in reversed(gone) if _cmc(c) <= 10), None)
        _ = before
        if hit is not None and _cmc(hit) < 10:
            _resource(g, ctrl, "treasure", 10 - _cmc(hit), tapped=True)
    card.on_cast_resolve = eff


@line("join forces — starting with you, each player may pay any amount of mana. each player creates x 1/1 white "
      "soldier creature tokens, where x is the total amount of mana paid this way.")
def _alliance_of_arms(card, data, text, m):
    def eff(g, ctrl, targets):
        order = [ctrl] + [o for o in g.opponents(ctrl) if not o.lost]
        total = [0]

        def _maxpay(pl):
            n = 0
            while n < 40 and pl.can_pay(Cost(n + 1, ())):
                n += 1
            return n

        def _pay(pl, n):
            if n > 0 and pl.can_pay(Cost(n, ())) and pl.pay(Cost(n, ())):
                total[0] += n
                g.log(f"{pl.name} paga {n} (Join forces)")

        def _finish():
            x = total[0]
            if x:
                for pl in order:
                    if not pl.lost:
                        _mk(g, pl, "a 1/1 white soldier creature token", n=x)

        def _step(i):
            if i >= len(order):
                _finish()
                return
            pl = order[i]
            mx = _maxpay(pl)
            if _human(g, pl) and mx > 0:
                cdb._route_choice(g, pl, lambda: cdb._human_target_choice(
                    g, pl, "mode", f"Join forces: ¿cuánto maná pagás? (máx. {mx})",
                    [(str(k), k) for k in range(mx + 1)], lambda k: (_pay(pl, k), _step(i + 1))),
                    lambda: _step(i + 1))
                return
            _pay(pl, mx if pl is ctrl else 0)     # el bot que lo lanza paga todo; los rivales no
            _step(i + 1)
        _step(0)
    card.on_cast_resolve = eff


@line("you may reveal the first card you draw each turn as you draw it. whenever you reveal an instant or sorcery "
      "card this way, create cherubael, a legendary 4/4 black demon creature token with flying.")
def _eisenhorn(card, data, text, m):
    def cb(g, perm, player=None, count=0, **_kw):
        me = perm.controller
        if player is not me or count != 1:
            return
        c = getattr(me, "_first_drawn", None)
        if c is None or not ({"instant", "sorcery"} & set(c.types)) or getattr(c, "_drawn_turn", None) != g.turn:
            return

        def _rev():
            g.log(f"{me.name} revela {c.name} ({perm.name})")
            _create(g, me, _tpl("Cherubael", (4, 4), "B", "Creature", "Demon", "Flying", legendary=True))
        _may(g, me, f"{perm.name}: ¿revelás {c.name}?", _rev)
    _add_trig(card, "draw", cb)


@line("whenever a dwarf you control becomes tapped, create a treasure token.")
def _magda(card, data, text, m):
    def cb(g, perm, subject=None, **_kw):
        if subject is not None and subject.controller is perm.controller and _sub(subject, "dwarf"):
            _resource(g, perm.controller, "treasure")
    _add_trig(card, "ally_becomes_tapped", cb)


@line("when this creature enters, each opponent sacrifices a nontoken enchantment of their choice, then sacrifices "
      "a nontoken creature of their choice.")
def _vile_mutilator(card, data, text, m):
    def etb(g, ctrl, perm):
        for o in g.opponents(ctrl):
            if o.lost:
                continue
            ench = sorted([x for x in o.battlefield if "enchantment" in x.card.types and not x.is_token
                           and not g._unsacrificable(x)], key=_cmc)
            if ench:
                cdb._human_or_auto_sacrifice(g, o, f"{perm.name}: sacrificá un encantamiento no ficha", pool=ench)
        for o in g.opponents(ctrl):
            if o.lost:
                continue
            crs = [x for x in o.creatures() if not x.is_token and not g._unsacrificable(x)]
            if crs:
                cdb._human_or_auto_sacrifice(g, o, f"{perm.name}: sacrificá una criatura no ficha", pool=crs)
    _add_etb(card, etb)


# =========================================================================== #
# estáticas
# =========================================================================== #

@line("creatures you control that are zombies and/or tokens get +1/+1 and have flying.")
def _on_wings_of_gold(card, data, text, m):
    def _ok(t):
        return t.is_creature() and (t.is_token or t.has_subtype("zombie"))
    prev = card.static_mod

    def mod(src, tgt, _p=prev):
        d = _p(src, tgt) if _p else (0, 0)
        d = d or (0, 0)
        if tgt.controller is src.controller and _ok(tgt):
            return (d[0] + 1, d[1] + 1)
        return d
    card.static_mod = mod
    card.kind_grants = tuple(getattr(card, "kind_grants", None) or ()) + ((_ok, {"flying"}, "you", False),)
    card.tags = set(card.tags) | {"anthem"}


@line("during your turn, creature tokens you control get +1/+4.")
def _prava(card, data, text, m):
    prev = card.static_mod

    def mod(src, tgt, _p=prev):
        d = (_p(src, tgt) if _p else None) or (0, 0)
        g = src.game
        if g is not None and tgt.controller is src.controller and tgt.is_token and tgt.is_creature() \
                and _ap(g) is src.controller:
            return (d[0] + 1, d[1] + 4)
        return d
    card.static_mod = mod


def _sync_granted(g, src, key, pred, make):
    """Otorga (o quita) a cada permanente del controlador que cumple `pred` lo que
    arma `make(card)`: se marca con `key` para no duplicar."""
    for pm in list(src.controller.battlefield):
        if pred(pm) and not getattr(pm.card, key, False):
            make(pm)


@line("lands you control have \"{t}: create a treasure token.\"")
def _bootleggers_stash(card, data, text, m):
    card.stash_grant = True

    def _gate(g, c):
        return any(getattr(x.card, "stash_grant", False) and not x.abilities_off() for x in c.battlefield)

    def _eff(g, c, perm, targets):
        _resource(g, c, "treasure")

    def _give(pm):
        pm.card.activated_abilities = tuple(pm.card.activated_abilities or ()) + (
            {"cost": Cost(0, ()), "tap": True, "sacrifice_self": False, "sacrifice_other": None, "pay_life": 0,
             "discard": 0, "label": "Crear un Tesoro (Bootleggers' Stash)", "effect": _eff, "target_spec": None,
             "target_count": 1, "is_copy_ability": False, "only_if": _gate},)
        pm.card._stash_given = True

    def _sync(g, perm):
        _sync_granted(g, perm, "_stash_given", lambda x: x.card.is_land(), _give)
    _add_etb(card, lambda g, c, pm: _sync(g, pm))
    _add_trig(card, "perm_enters", lambda g, perm, entered=None, **_kw: _sync(g, perm))
    _add_trig(card, "upkeep", lambda g, perm, **_kw: _sync(g, perm))


@line("blood tokens you control are equipment in addition to their other types and have \"equipped creature gets "
      "+2/+0\" and equip {2}.")
def _arterial_alchemy(card, data, text, m):
    card.blood_equipment = True
    eq = cdb.build_card_from_data({"name": "Blood", "type_line": "Artifact — Equipment", "mana_cost": "",
                                   "oracle_text": "Equipped creature gets +2/+0.\nEquip {2}"})
    equip_abs = tuple(eq.activated_abilities or ())

    def _gate(g, c):
        return any(getattr(x.card, "blood_equipment", False) and not x.abilities_off() for x in c.battlefield)

    def _blood(pm):
        return pm.is_token and _sub(pm.card, "blood")

    def _give(pm):
        c = pm.card
        c._alchemy_eq = True
        c.activated_abilities = tuple(c.activated_abilities or ()) + tuple(
            dict(a, only_if=(lambda g, ctl, _o=a.get("only_if"): _gate(g, ctl) and (_o is None or _o(g, ctl))))
            for a in equip_abs)
        prev = c.static_mod

        def mod(src, tgt, _p=prev):
            d = (_p(src, tgt) if _p else None) or (0, 0)
            if getattr(src, "enchanting", None) is tgt and src.game is not None and _gate(src.game, src.controller):
                return (d[0] + 2, d[1])
            return d
        c.static_mod = mod

    def _sync(g, perm):
        _sync_granted(g, perm, "_alchemy_eq", _blood, _give)
        for x in perm.controller.battlefield:
            if getattr(x.card, "_alchemy_eq", False) and "Equipment" not in x.card.subtypes:
                x.card.subtypes = set(x.card.subtypes) | {"Equipment"}

    def _unsync(g, ctrl, perm):
        if _gate(g, ctrl):
            return
        for x in ctrl.battlefield:
            if getattr(x.card, "_alchemy_eq", False):
                x.card.subtypes = set(x.card.subtypes) - {"Equipment"}
                x.enchanting = None
    _add_etb(card, lambda g, c, pm: _sync(g, pm))
    _add_trig(card, "perm_enters", lambda g, perm, entered=None, **_kw: _sync(g, perm))
    _add_leave(card, _unsync)


def _patch_card(g, pm, fn, mark):
    """Cambia las características de `pm` con una carta sustituta (la real vuelve a
    su zona como era): `fn(nueva_carta)`; `mark` identifica el parche."""
    prev = pm.card
    nc = _cp.copy(prev)
    nc.types = set(prev.types)
    nc.subtypes = set(prev.subtypes)
    nc._real = getattr(prev, "_real", None) or prev
    nc._fd_kind = getattr(prev, "_fd_kind", None) or "copy"
    nc._fx_prev = prev
    nc.__dict__[mark] = True
    fn(nc)
    g._proxies.append(nc)
    pm.card = nc


def _unpatch_card(g, pm, mark):
    c = pm.card
    if c.__dict__.get(mark):
        pm.card = c._fx_prev
        g._drop_proxy(c)


@line("nontoken creatures you control are forest lands in addition to their other types.")
def _ashaya(card, data, text, m):
    card.ashaya_forests = True
    mark = "_ashaya_patch"

    def _forest(nc):
        nc.types = set(nc.types) | {"land"}
        nc.subtypes = set(nc.subtypes) | {"Forest"}
        base = nc.produces

        def prod(perm, pl, _b=base):
            o = dict((_b(perm, pl) if _b else None) or {})
            o["G"] = max(o.get("G", 0), 1)
            return o
        nc.produces = prod

    def _has(g, pl):
        return any(getattr(x.card, "ashaya_forests", False) and not x.abilities_off() for x in pl.battlefield)

    def _sync(g, *_a, **_k):
        for pl in g.players:
            on = _has(g, pl)
            for pm in list(pl.battlefield):
                patched = bool(pm.card.__dict__.get(mark))
                want = on and not pm.is_token and pm.is_creature()
                if want and not patched:
                    _patch_card(g, pm, _forest, mark)
                elif patched and not want:
                    _unpatch_card(g, pm, mark)

    _add_etb(card, lambda g, c, pm: _sync(g))
    _add_trig(card, "perm_enters", lambda g, perm, **_kw: _sync(g))
    _add_trig(card, "upkeep", lambda g, perm, **_kw: _sync(g))

    def _leave(g, ctrl, perm):
        _sync(g)                              # ya salió del campo: se quitan los parches
    _add_leave(card, _leave)


@line("slivers you control and nontoken creatures you control are the chosen type in addition to their other "
      "creature types. the same is true for creature spells you control and creature cards you own that aren't on "
      "the battlefield.")
def _rukarumel(card, data, text, m):
    card.ruka_types = True

    def _owned_cards(g, pl):
        seen = {}
        for c in list(getattr(pl, "deck_template", None) or []) + list(pl.commanders) + list(pl.hand) + \
                list(pl.library) + list(pl.graveyard) + list(pl.exile) + list(pl.command):
            seen[id(c)] = c
        for o in g.stack:
            s = getattr(o, "source", None)
            if o.controller is pl and hasattr(s, "types") and getattr(o, "kind", "") == "spell":
                seen[id(s)] = s
        return list(seen.values())

    def _clear(g, pl):
        for c in _owned_cards(g, pl):
            add = c.__dict__.pop("_ruka_added", None)
            if add:
                c.subtypes = set(c.subtypes) - {add}
        for pm in pl.battlefield:
            add = pm.__dict__.pop("_ruka_added", None)
            if add:
                pm.added_subtypes.discard(add)

    def _sync(g, perm):
        pl = perm.controller
        ct = getattr(perm, "chosen_type", None)
        _clear(g, pl)
        if not ct or not _on_bf(perm):
            return
        for c in _owned_cards(g, pl):
            if (c.is_creature() or "creature" in c.types) and ct not in c.subtypes:
                c.subtypes = set(c.subtypes) | {ct}
                c._ruka_added = ct
        for pm in pl.battlefield:
            if pm.is_creature() and (not pm.is_token or pm.has_subtype("sliver")) and ct not in pm.added_subtypes \
                    and not pm.has_subtype(ct):
                pm.added_subtypes.add(ct)
                pm._ruka_added = ct

    _add_etb(card, lambda g, c, pm: _sync(g, pm))
    for ev in ("perm_enters", "upkeep", "cast", "end_step"):
        _add_trig(card, ev, lambda g, perm, **_kw: _sync(g, perm))
    _add_leave(card, lambda g, ctrl, perm: _clear(g, ctrl))


@line("{t}, pay 2 life, tap x untapped tokens you control: add x mana in any combination of colors.")
def _hazel(card, data, text, m):
    def _toks(perm, pl):
        return [x for x in pl.battlefield if x.is_token and not x.tapped and x is not perm
                and x.card.produces is None]

    def prod(perm, pl):
        if perm is None or pl is None or pl.life <= 2:
            return {}
        n = len(_toks(perm, pl))
        return {c: n for c in ("W", "U", "B", "R", "G")} if n else {}
    card.produces = prod
    card._cond_mana = True
    card.mana_any_combo = True          # "X mana in any combination of colors"
    card.mana_x_var = True              # X a elección: al pagar, el menor que alcanza

    def _float(game, ctrl, perm, targets):   # el humano elige X y lo deja flotando
        toks = sorted(_toks(perm, ctrl), key=lambda x: (x.is_creature(), _val(x)))
        k = min(max(1, getattr(game, "_ability_x", 0) or 1), len(toks))
        for t in toks[:k]:
            t.tapped = True
        game.log(f"{ctrl.name} gira {k} ficha(s) ({perm.name})")
        game.add_mana_any(ctrl, k, src=perm.name)
    card.activated_abilities = tuple(card.activated_abilities or ()) + ({
        "cost": Cost(0, ()), "tap": True, "pay_life": 2,
        "label": "Pagar 2 de vida y girar X fichas: agregar X maná", "effect": _float,
        "target_spec": None, "target_count": 1, "mana_ab": True,
        "x_free": lambda g, pm: len(_toks(pm, pm.controller))},)

    def fx(g, perm, amt):
        pl = perm.controller
        n = max(1, int(amt or 1))
        for t in sorted(_toks(perm, pl), key=lambda x: (x.is_creature(), _val(x)))[:n]:
            t.tapped = True
        pl.life -= 2
        g.log(f"{pl.name} paga 2 de vida y gira {n} ficha(s) ({perm.name})")
    card.mana_cost_fx = fx


@line("would you like a...? — once each turn, you may play a historic land or cast a historic spell from the top of "
      "your library. when you do, create a food token.")
def _fourth_doctor(card, data, text, m):
    def cond(g, p):
        if getattr(p, "_doctor4_turn", None) == g.turn or not p.library:
            return False
        return _historic(p.library[-1])
    card.cast_top = "any"
    card.play_lands_top = True
    card.cast_top_cond = cond

    def hook(g, pm, played):
        p = pm.controller
        p._doctor4_turn = g.turn
        _push(g, p, lambda gg, _p=p: _resource(gg, _p, "food"), pm, f"trigger:{pm.name}:comida")
    card.top_play_hook = hook
