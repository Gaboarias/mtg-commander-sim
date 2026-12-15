"""Motor de reglas de Magic: The Gathering (formato Commander).

Este modulo NO conoce ninguna carta concreta. Si para implementar una carta
hace falta editarlo, lo que falta es un gancho generico (ver ARCHITECTURE.md).

Python puro, sin dependencias externas.
"""
from __future__ import annotations

import copy
import random
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

import carddesc as _carddesc     # descripción legible de habilidades (puro)

# Margen de recursión: algunas partidas (deepcopy de tableros grandes en el juego
# interactivo, parseo de cartas modales/clon anidadas, cadenas de disparos) superan
# el tope por defecto de Python (1000) y reventaban con "maximum recursion depth
# exceeded". 3000 frames (~3 MB de pila) es holgado y seguro en CPython.
# OJO: bajo Pyodide (WASM, navegador) la pila es MUCHO más chica; subir el límite ahí
# puede provocar un desborde FATAL (no capturable) en vez de un RecursionError. Por
# eso solo lo subimos fuera de Pyodide; en el navegador confiamos en los topes de
# re-entrancia (_fx_depth, _BUILD_DEPTH) y en los fallbacks a carta vainilla.
_IS_PYODIDE = (sys.platform == "emscripten") or ("pyodide" in sys.modules)
if not _IS_PYODIDE:
    if sys.getrecursionlimit() < 3000:
        sys.setrecursionlimit(3000)
elif sys.getrecursionlimit() > 1200:
    # en el navegador, un tope más bajo garantiza un RecursionError CAPTURABLE
    # (los builders de carta lo atrapan y caen a vainilla) antes de desbordar WASM.
    sys.setrecursionlimit(1200)

# --------------------------------------------------------------------------- #
# Constantes
# --------------------------------------------------------------------------- #

W, U, B, R, G, C = "W", "U", "B", "R", "G", "C"
COLORS = (W, U, B, R, G)

KEYWORDS = {
    "flying", "reach", "trample", "deathtouch", "lifelink", "vigilance",
    "haste", "first_strike", "double_strike", "menace", "indestructible",
    "hexproof", "defender", "flash",
    "shroud", "protection", "prowess", "infect", "toxic", "wither",
    "unblockable", "ward",
    "fear", "intimidate", "shadow", "skulk", "horsemanship", "flanking",
    # landwalk: no puede ser bloqueada si el defensor controla una tierra así
    "islandwalk", "swampwalk", "forestwalk", "mountainwalk", "plainswalk",
    "desertwalk", "nonbasic_landwalk", "legendary_landwalk", "split_second",
    "phasing", "ingest",
}

# contadores de habilidad (flying/indestructible/… counter): mientras esté el contador,
# el permanente tiene esa habilidad (y la pierde al quitarlo; proliferar los suma).
KW_COUNTERS = {"flying", "first_strike", "double_strike", "deathtouch", "hexproof", "indestructible",
               "lifelink", "menace", "reach", "trample", "vigilance", "shadow"}

_PROT_COLORS = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}
_PROT_TYPES = {"creatures": "creature", "artifacts": "artifact", "enchantments": "enchantment",
               "instants": "instant", "sorceries": "sorcery", "planeswalkers": "planeswalker", "lands": "land",
               "creature": "creature", "artifact": "artifact", "enchantment": "enchantment", "instant": "instant",
               "sorcery": "sorcery", "planeswalker": "planeswalker", "land": "land", "battle": "battle", "battles": "battle"}


def _obj_card(src):
    """Carta de un objeto fuente (permanente, carta, hechizo en la pila)."""
    if src is None:
        return None
    if hasattr(src, "card") and not hasattr(src, "types"):
        return src.card
    if hasattr(src, "source") and hasattr(src, "resolve"):
        return getattr(src.source, "card", src.source)
    return src


def _obj_colors(card) -> set:
    if card is None:
        return set()
    _xc = getattr(card, "__dict__", {}).get("_bf_add_colors")
    if _xc and card.__dict__.get("_zone") == "battlefield":
        # "… in addition to its other colors" mientras es ESE permanente (se borra al re-entrar)
        return _obj_colors_base(card) | set(_xc)
    return _obj_colors_base(card)


def _obj_colors_base(card) -> set:
    cols = getattr(card, "colors", None)
    if cols:
        return set(cols)
    if getattr(card, "cost", None) is not None and card.cost.pips:
        return {c for p in card.cost.pips for c in pip_colors(p)}
    return {c for c in (getattr(card, "color_id", None) or ()) if c in COLORS} if getattr(card, "cost", None) is None else set()


def prot_matches(quals, src) -> bool:
    """¿La fuente `src` tiene alguna de las cualidades de protección `quals`?"""
    if not quals:
        return False
    if "everything" in quals:
        return True
    if "ring-bearers" in quals and getattr(src, "_ring_bearer", False):
        return True                      # Lord of the Nazgûl: "protection from Ring-bearers"
    if any(hasattr(q, "life") and getattr(src, "controller", None) is q for q in quals):
        return True                          # protección de un jugador: fuentes que controla
    card = _obj_card(src)
    if card is None:
        return False
    cols = _obj_colors(card)
    types = set(getattr(card, "types", set()) or ())
    for q in quals:
        if hasattr(q, "life"):               # protección de un JUGADOR (True-Name Nemesis)
            if getattr(src, "controller", None) is q:
                return True
            continue
        if q in _PROT_COLORS and _PROT_COLORS[q] in cols:
            return True
        if q == "multicolored" and len(cols) >= 2:
            return True
        if q == "monocolored" and len(cols) == 1:
            return True
        if q in ("all colors", "each color") and cols:
            return True
        if q == "colorless" and not cols:
            return True
        if q in _PROT_TYPES and _PROT_TYPES[q] in types:
            return True
        if q.startswith("player:"):          # "protection from <jugador>" (Eon Frolicker)
            _c = getattr(src, "controller", None)
            if _c is not None and getattr(_c, "name", None) == q[7:]:
                return True
        if q.startswith("sub:") and q[4:] in {x.lower() for x in (getattr(card, "subtypes", ()) or ())}:
            return True                  # "protection from Rats" (subtipo)
    return False


_LANDWALK = {"islandwalk": "island", "swampwalk": "swamp", "forestwalk": "forest",
             "mountainwalk": "mountain", "plainswalk": "plains", "desertwalk": "desert"}


class HumanChoicePause(BaseException):
    """La lanza `Game.sync_choice` cuando el humano debe decidir en medio de un
    efecto: la capa interactiva restaura el estado previo a la acción, pregunta y
    la repite con la respuesta. BaseException: no la tragan los `except Exception`
    de los manejadores de cartas."""
    def __init__(self, question):
        super().__init__("human_choice")
        self.question = question


class ReactionPause(Exception):
    """Se lanza cuando un rival pone un hechizo en la pila y el humano puede
    responder: la partida interactiva la captura, muestra la ventana de reacción
    y reanuda el turno del bot tras la respuesta (o el paso)."""
    def __init__(self, spell):
        super().__init__("reaction")
        self.spell = spell


class Zone(Enum):
    LIBRARY = "library"
    HAND = "hand"
    BATTLEFIELD = "battlefield"
    GRAVEYARD = "graveyard"
    EXILE = "exile"
    COMMAND = "command"
    STACK = "stack"


class Step(Enum):
    UNTAP = "untap"
    UPKEEP = "upkeep"
    DRAW = "draw"
    MAIN1 = "main1"
    BEGIN_COMBAT = "begin_combat"
    DECLARE_ATTACKERS = "declare_attackers"
    DECLARE_BLOCKERS = "declare_blockers"
    FIRST_STRIKE = "first_strike"
    COMBAT_DAMAGE = "combat_damage"
    END_COMBAT = "end_combat"
    MAIN2 = "main2"
    END_STEP = "end_step"
    CLEANUP = "cleanup"


# --------------------------------------------------------------------------- #
# Coste de mana
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Cost:
    generic: int = 0
    pips: tuple = ()  # tuple[str] de simbolos de color

    @property
    def cmc(self) -> int:
        # híbrido {2/W} vale 2 de valor de maná; {R/G} y {W/P} valen 1
        return self.generic + sum(2 if str(p).startswith("2/") else 1 for p in self.pips)

    def color_identity(self) -> set:
        return {c for p in self.pips for c in pip_colors(p)}


def pip_colors(pip) -> tuple:
    """Colores de un símbolo de maná: 'R' -> (R,), 'R/G' -> (R, G), '2/W' -> (W,),
    'W/P' -> (W,). 'C' (incoloro) no es un color."""
    return tuple(c for c in str(pip).split("/") if c in COLORS)


def is_hybrid(pip) -> bool:
    return "/" in str(pip)


class ManaUnit:
    """Un maná en la reserva flotante (regla 106.4): color W/U/B/R/G/C, una
    restricción de gasto opcional ("spend this mana only to …": `only(obj)` recibe
    el hechizo (Card) o el permanente cuya habilidad se paga) y, para "until end of
    turn, you don't lose this mana", el turno hasta el que no se pierde.
    color "*" = maná "of any color" del HUMANO cuyo color se fija al gastarlo (uno de
    `any_of`): cuando no puede elegir en el momento (turno de un bot)."""
    __slots__ = ("color", "only", "keep_turn", "src", "any_of")

    def __init__(self, color, only=None, keep_turn=None, src="", any_of=""):
        self.color = color
        self.only = only
        self.keep_turn = keep_turn
        self.src = src
        self.any_of = any_of

    def __repr__(self):
        return "{%s}" % ("/".join(self.any_of) if self.color == "*" else self.color)


def _unit_pays(pip, color, any_cols=(), any_of="") -> bool:
    """¿Un maná de `color` paga el símbolo `pip`? ({C} solo con incoloro; un color de
    `any_cols` se gasta 'as though it were mana of any color' en símbolos de color;
    "*" = de cualquiera de `any_of`, a elegir al gastarlo)."""
    if color == "*":
        return any(_unit_pays(pip, c, any_cols) for c in any_of)
    if str(pip) == color:
        return True
    cols = pip_colors(pip)
    return color in cols or bool(cols and color in any_cols)


def _cmc_card(card) -> int:
    return card.cost.cmc if getattr(card, "cost", None) is not None else 0


def _cost_txt(c) -> str:
    """'{2}{R}' legible a partir de un Cost."""
    if c is None:
        return "{0}"
    out = f"{{{c.generic}}}" if c.generic or not c.pips else ""
    return out + "".join(f"{{{x}}}" for x in c.pips)


def parse_cost(s: str) -> Cost:
    """Lee TODOS los digitos como un solo numero generico y cada letra como
    un simbolo de color. No soporta hibridos, Phyrexianos ni X.

    parse_cost("2RW")   -> Cost(generic=2, pips=("R","W"))  cmc 4
    parse_cost("UUU")   -> Cost(generic=0, pips=("U","U","U"))
    parse_cost("1")     -> Cost(generic=1, pips=())
    """
    generic_digits = ""
    pips = []
    # símbolos híbridos / phyrexianos entre paréntesis: "(R/G)", "(2/W)", "(W/P)"
    for hy in re.findall(r"\(([^)]+)\)", s):
        parts = hy.upper().split("/")
        if len(parts) < 2 or not all(x in (W, U, B, R, G, C, "P", "2") for x in parts):
            raise ValueError(f"simbolo híbrido no soportado: {hy!r} en {s!r}")
        pips.append("/".join(parts))
    s = re.sub(r"\([^)]+\)", "", s)
    for ch in s:
        if ch.isdigit():
            generic_digits += ch
        elif ch.upper() in (W, U, B, R, G, C):
            pips.append(ch.upper())
        else:
            raise ValueError(f"simbolo de mana no soportado: {ch!r} en {s!r}")
    generic = int(generic_digits) if generic_digits else 0
    return Cost(generic=generic, pips=tuple(pips))


# --------------------------------------------------------------------------- #
# Card (definicion inmutable)
# --------------------------------------------------------------------------- #

@dataclass
class Card:
    name: str
    types: set = field(default_factory=set)
    cost: Optional[Cost] = None
    power: int = 0
    toughness: int = 0
    keywords: set = field(default_factory=set)
    subtypes: set = field(default_factory=set)
    supertypes: set = field(default_factory=set)  # "legendary", "basic"
    loyalty: int = 0
    color_id: set = field(default_factory=set)    # identidad explicita
    enters_tapped: bool = False
    tags: set = field(default_factory=set)

    # Ganchos
    produces: Optional[Callable] = None            # (perm, player) -> dict[color,int] OPCIONES
    on_etb: Optional[Callable] = None              # (game, controller, perm) -> None
    on_death: Optional[Callable] = None            # (game, controller, perm) -> None
    on_leave: Optional[Callable] = None            # (game, controller, perm) -> None (deja el campo)
    on_cast_resolve: Optional[Callable] = None     # (game, controller, targets) -> None
    triggers: dict = field(default_factory=dict)   # {evento: (game, perm, **kw)}
    activated: Optional[Callable] = None           # declarado, sin invocar todavia
    counter_modifier: Optional[Callable] = None    # (game, perm, kind, n) -> n' (reemplazo)
    token_double: bool = False                     # dobla las fichas que creás (Doubling Season)
    damage_double: Optional[str] = None            # "you"|"all": dobla el daño (Furnace of Rath)
    die_exile: Optional[str] = None                # "all"|"you"|"opp": muertes van al exilio
    static_mod: Optional[Callable] = None          # (fuente, objetivo) -> (dP, dT) anthem/capas
    loyalty_abilities: tuple = ()                  # planeswalker: ((coste_lealtad, efecto), ...)
    loyalty_texts: tuple = ()                       # texto legible por habilidad de lealtad
    target_spec: Optional[str] = None              # "opp_creature" | "stack_spell" | None
    target_count: int = 1                          # cuántos objetivos (remoción múltiple)
    modes: tuple = ()                              # modal "elegí una": cada modo es
    #   {"label", "effect"(g,ctrl,targets), "target_spec", "target_count"}
    mode_pick: int = 1                             # cuántos modos elige el jugador
    activated_abilities: tuple = ()                # habilidades activadas con maná:
    #   {"cost"(Cost), "tap"(bool), "label", "effect"(g,ctrl,perm,targets),
    #    "target_spec", "target_count"}
    additional_cost: dict = field(default_factory=dict)  # coste extra al lanzar:
    #   {"pay_life": int, "discard": int, "sacrifice": bool}
    cost_reduction: int = 0                        # "cuesta {N} menos" (genérico)
    gy_play: dict = field(default_factory=dict)    # jugar desde el CEMENTERIO:
    #   {"mode": flashback|escape|unearth|embalm|disturb|recur, "cost": Cost,
    #    "after": exile|exile_eot|token|hand|battlefield, "exile_n": int}
    foretell: Optional[Cost] = None                # coste para lanzarla ya predicha (exilio)
    gy_abilities: tuple = ()                        # habilidades activadas DESDE el cementerio:
    #   {"cost"(Cost), "label", "effect"(g,ctrl,card), "exile_self"(bool)}
    gy_triggers: dict = field(default_factory=dict)  # disparos MIENTRAS está en cementerio/exilio:
    #   {evento: callback(game, player, card, **kw)}
    x_spell: bool = False                            # el coste tiene {X} (se elige al lanzar)
    etb_counters: dict = field(default_factory=dict)  # "entra con N contadores": {kind: n}
    aura_keywords: set = field(default_factory=set)   # aura: keywords que da al huésped
    aura_pt_set: tuple = ()                            # aura: fija P/T base del huésped (p,t)
    aura_abilities_off: bool = False                   # aura: el huésped pierde sus habilidades
    anthem_keywords: set = field(default_factory=set)  # anthem: keyword a tus criaturas
    anthem_others: bool = False                       # el anthem excluye a la fuente
    gy_grant: dict = field(default_factory=dict)     # habilidad ESTÁTICA desde el cementerio
    #   (Anger/Brawn/Wonder): {"keyword": str, "need_subtype": str|None}. Mientras esta
    #   carta está en tu cementerio (y controlás un need_subtype si aplica), tus criaturas
    #   tienen `keyword`.

    def identity(self) -> set:
        """Identidad de color: explicita si existe, si no se deduce del coste."""
        if self.color_id:
            return set(self.color_id)
        ident = set()
        if self.cost:
            ident |= self.cost.color_identity()
        return ident

    def is_land(self) -> bool:
        if "land" in self.types:
            return True
        _li = self.__dict__.get("land_if")      # "as long as ~ has a slumber counter on it, it's a land"
        return bool(_li is not None and _li())

    def is_creature(self) -> bool:
        return "creature" in self.types

    def is_legendary(self) -> bool:
        if "legendary" in self.supertypes:
            return True
        _lg = self.__dict__.get("legendary_if")  # "becomes a legendary … until end of turn"
        return bool(_lg is not None and _lg())


# --------------------------------------------------------------------------- #
# Permanent (instancia en el campo de batalla)
# --------------------------------------------------------------------------- #

_UID = 0
_PT_CTR = re.compile(r"([+-]\d+)/([+-]\d+)")


def _next_uid() -> int:
    global _UID
    _UID += 1
    return _UID


class LoyaltyX(int):
    """Coste de lealtad "−X" (vale 0 en comparaciones; `activate_loyalty` le pide X)."""
    is_x = True

    def __new__(cls):
        return super().__new__(cls, 0)

    def __repr__(self):
        return "-X"

    def __format__(self, spec):
        return "-X"

    def __deepcopy__(self, memo):
        return self


class Permanent:
    def __init__(self, card: Card, controller: "Player", is_token: bool = False):
        self.card = card
        self.controller = controller
        self._tapped = False
        self.summoning_sick = True
        self.damage = 0
        self.counters: dict = {}
        self.attacking: Optional[Player] = None
        self.blocking: list = []
        self.blocked_by: list = []
        self.is_token = is_token
        self.uid = _next_uid()
        self.temp_pt = [0, 0]            # +P/+T "hasta el fin del turno" (prowess, pumps)
        self.temp_keywords = set()       # keywords otorgadas "hasta el fin del turno"
        self.temp_creature = False       # vehículo tripulado (crew): criatura este turno
        self.perma_keywords = set()      # keywords persistentes (soulbond, etc.)
        self.set_base_pt = None          # P/T FIJADA por un efecto ("es un 1/1 …")
        self.added_subtypes = set()      # subtipos otorgados (p. ej. Spirit) "además"
        self.temp_subtypes = set()       # subtipos "hasta el fin del turno" (tierras animadas)
        self.goaded = False              # goad: debe atacar en su próximo turno
        self.must_attack = False
        self._cant_block = False
        self.game = None                 # backref, lo pone move_to_battlefield
        self.activated_this_turn = False  # planeswalker: una activacion por turno
        self.enchanting = None           # si es un aura: el permanente al que anexó

    @property
    def goaded(self) -> bool:
        """Goad: marca propia (efecto puntual) o estática de algún permanente
        (`card.static_goad(game, fuente, perm) -> bool`: Baeloth, auras…)."""
        if self.__dict__.get("_goaded"):
            return True
        return bool(self.static_goaders())

    @goaded.setter
    def goaded(self, v):
        self.__dict__["_goaded"] = bool(v)
        if not v:
            self.__dict__["_goaded_by"] = []

    def static_goaders(self) -> list:
        """Jugadores que provocan a este permanente por una habilidad ESTÁTICA."""
        g = self.game
        _gw = self.__dict__.get("goad_while")          # goad con duración puesto sobre ESTE permanente
        out = [x for x in (_gw(self) if _gw is not None else ()) if x is not None]
        if g is None or not getattr(g, "_any_static_goad", False):
            return out
        for pl in g.players:
            for pm in pl.battlefield:
                f = getattr(pm.card, "static_goad", None)
                if f is not None and not pm.abilities_off():
                    try:
                        if f(g, pm, self) and pm.controller not in out:
                            out.append(pm.controller)
                    except Exception:  # noqa: BLE001
                        pass
        return out

    def goaders(self) -> list:
        """Quiénes provocaron a esta criatura (debe atacar a OTRO jugador si puede)."""
        return list(self.__dict__.get("_goaded_by") or ()) + [
            x for x in self.static_goaders() if x not in (self.__dict__.get("_goaded_by") or ())]

    @property
    def tapped(self) -> bool:
        return self.__dict__.get("_tapped", False)

    @tapped.setter
    def tapped(self, v):
        old = self.__dict__.get("_tapped", False)
        g = self.__dict__.get("game")
        _live = g is not None and self in getattr(self.controller, "battlefield", ())
        if old and not v and _live and self.counters.get("stun", 0) > 0:
            # 122.1d: si un permanente con contador de aturdimiento fuera a enderezarse, en su
            # lugar se le quita uno (en CUALQUIER enderezar). Si no se pueden quitar
            # ("stun counters can't be removed"), sigue girado.
            if not g.stun_locked(self):
                self.counters["stun"] -= 1
            return
        self.__dict__["_tapped"] = bool(v)
        if v and not old and g is not None and g.__dict__.get("_any_tap_watch") and g.listens("perm_tapped"):
            # "whenever a creature an opponent controls becomes tapped" (Rhoda): cualquier giro
            g.emit("perm_tapped", player=self.controller, perm=self,
                   declaring=bool(g.__dict__.get("_declaring_attack")))
        if old and not v and _live:
            # "whenever ~ becomes untapped": cualquier enderezar, no solo el paso de enderezar
            _us = g.__dict__.get("_in_untap_step")
            g._push_self_trigger(self, "untapped", "se endereza (inspired)",
                                 untap_step=_us is not None and _us is self.controller)

    @property
    def enchanting(self):
        return self.__dict__.get("_enchanting")

    @enchanting.setter
    def enchanting(self, v):
        old = self.__dict__.get("_enchanting")
        self.__dict__["_enchanting"] = v
        g = self.__dict__.get("game")
        if v is not None and v is not old and g is not None and self in getattr(self.controller, "battlefield", ()):
            g._emit_attached(self, v)       # "whenever an Aura/Equipment becomes attached to …"

    @property
    def cant_block(self) -> bool:
        """No puede bloquear: marca propia, 'this creature can't block' de la carta
        o 'can't block this turn' (keyword temporal)."""
        _cbi = getattr(self.card, "cant_block_if", None)
        if _cbi is not None and self.game is not None and _cbi(self):
            return True
        if self.game is not None and getattr(self.game, "_any_no_block_pred", False) and any(
                getattr(pm.card, "no_block_pred", None) is not None and not pm.abilities_off()
                and pm.card.no_block_pred(self.game, pm, self)
                for pl in self.game.players for pm in pl.battlefield):
            return True                  # "goaded creatures your opponents control can't block" (global)
        if self.game is not None and any(t == self.game.turn and f(self)
                                         for t, f in (self.game.__dict__.get("noblock_rules") or ())):
            return True                  # "creatures with odd mana value can't block this turn"
        return (self._cant_block or getattr(self.card, "cant_block_static", False)
                or "cant_block" in self.temp_keywords
                or (getattr(self.card, "unleash", False)
                    and self.counters.get("+1/+1", 0) > 0)
                or getattr(self, "_detained_by", None) is not None
                or getattr(self, "suspected", False)
                or getattr(self, "_od_lock", False)
                or self.aura_flag("aura_no_block")
                or self._color_cant_block()
                or (self.game is not None and any(getattr(pm.card, "global_no_block", False) and not pm.abilities_off()
                                                  for pl in self.game.players for pm in pl.battlefield)))

    def _color_cant_block(self) -> bool:
        if self.game is None:
            return False
        bans = [getattr(pm.card, "no_block_color", None) for pl in self.game.players for pm in pl.battlefield]
        bans = [b for b in bans if b]
        if not bans:
            return False
        pips = {x for pp in (getattr(self.card.cost, "pips", None) or ()) for x in str(pp).upper()}
        return any(b in pips for b in bans)

    @cant_block.setter
    def cant_block(self, v):
        self._cant_block = bool(v)

    def _mutation(self):
        """Auras de 'cambio de características' anexadas a este permanente
        (Darksteel Mutation, Kenrith's Transformation, Lignify…): devuelve
        (pt_set|None, abilities_off). La última anexada gana."""
        pt, off = None, False
        if self.game is None:
            return pt, off
        for src in self.game.all_permanents():
            if getattr(src, "enchanting", None) is self:
                if getattr(src.card, "aura_pt_set", ()):
                    pt = src.card.aura_pt_set
                if getattr(src.card, "aura_abilities_off", False):
                    off = True
        return pt, off

    def abilities_off(self) -> bool:
        if self.game is not None and getattr(self, "_abil_off_turn", None) == self.game.turn:
            return True                  # "loses all abilities until end of turn"
        if getattr(self, "_abil_off_perm", False):
            return True                  # Opportunistic Dragon: pierde sus habilidades
        if self.counters and self._counter_locked():
            return True                  # Sludge Monster: "with slime counters … lose all abilities"
        return self._mutation()[1]

    def _counter_locked(self):
        """counter_lock = (tipo de contador, subtipo exento, (P, T)) en algún permanente en juego."""
        g = self.game
        if g is None or not g.__dict__.get("_any_ctr_lock"):
            return None
        for pl in g.players:
            for pm in pl.battlefield:
                cl = getattr(pm.card, "counter_lock", None)
                if cl and pm is not self and self.counters.get(cl[0], 0) > 0 and self.is_creature() \
                        and not (cl[1] and self.has_subtype(cl[1])):
                    return cl
        return None

    def _static_delta(self):
        """Suma (dP, dT) de los modificadores estaticos (anthems/capas) que
        aplican a este permanente. Una fuente con habilidades anuladas no aporta."""
        dp = dt = 0
        mate = getattr(self, "_paired", None)
        if mate is not None and self.game is not None and mate in mate.controller.battlefield:
            for c in (self.card, mate.card):
                b = getattr(c, "soulbond_pt", None)
                if b:
                    dp += b[0]
                    dt += b[1]
        if self.game is not None and self.is_creature():
            for src in self.game.all_permanents():
                sm = src.card.static_mod
                if sm is not None and not src.abilities_off():
                    d = sm(src, self)
                    if d:
                        dp += d[0]
                        dt += d[1]
        return dp, dt

    # -- propiedades derivadas -------------------------------------------- #
    def _eq_set(self, attr):
        """Equipo que fija el nombre/tipo de criatura del equipado (Psychic Paper)."""
        g = self.game
        if g is None or not getattr(g, "_any_eq_set", False) or self.controller is None:
            return None
        for src in self.controller.battlefield:
            if getattr(src, "enchanting", None) is self and getattr(src, attr, None):
                return getattr(src, attr)
        return None

    @property
    def name(self) -> str:
        return self._eq_set("_eq_set_name") or self.card.name

    def _base_pt(self):
        pt, _off = self._mutation()
        if pt:
            return pt
        _cl = self._counter_locked() if self.counters else None
        if _cl:
            return _cl[2]
        _tb = getattr(self, "_temp_base", None)
        if _tb is not None and self.game is not None and _tb[0] == self.game.turn:
            return _tb[1]                        # "until end of turn, this land becomes a 2/3 …"
        if self.game is not None and getattr(self.game, "_any_base_static", False):
            for _pl in self.game.players:        # "non-Archon creatures have base P/T 3/3" (estático)
                for _src in _pl.battlefield:
                    _bs = getattr(_src.card, "base_pt_static", None)
                    if _bs is not None and not _src.abilities_off() and _bs[0](_src, self):
                        return _bs[1]
        if self.set_base_pt is not None:         # "es un 1/1 …" fija la P/T base
            return self.set_base_pt
        if self.game is not None and getattr(self.game, "_any_animate_rule", False):
            _rp = self._rule_pt()
            if _rp is not None:
                return _rp               # "has base power and base toughness each equal to its mana value"
        cda = getattr(self.card, "cda_pt", None)  # P/T variable ("… equal to the number of")
        if cda is not None and self.game is not None:
            try:
                return cda(self.game, self.controller)
            except Exception:  # noqa: BLE001
                pass
        return (self.card.power, self.card.toughness)

    @property
    def power(self) -> int:
        if self.__dict__.get("_pt_switch") and self._pt_switched():
            return self._raw_toughness()         # 613.4e: P/T intercambiadas (capa 7e)
        return self._raw_power()

    @property
    def toughness(self) -> int:
        if self.__dict__.get("_pt_switch") and self._pt_switched():
            return self._raw_power()
        return self._raw_toughness()

    def _pt_switched(self) -> bool:
        """"Switch power and toughness until end of turn": un número impar de intercambios
        activos este turno (`_pt_switch` = turnos en que se aplicó cada uno)."""
        g = self.game
        sw = [t for t in self.__dict__.get("_pt_switch") or () if g is None or t == g.turn]
        self.__dict__["_pt_switch"] = sw
        return len(sw) % 2 == 1

    def _raw_power(self) -> int:
        _dp = getattr(self.card, "dyn_power", None)
        if _dp is not None and getattr(self, "game", None) is not None:
            try:
                base = _dp(self.game, self)    # "~'s power is equal to …" (Nighthawk Scavenger)
            except Exception:  # noqa: BLE001
                base = self._base_pt()[0]
        else:
            base = self._base_pt()[0]
        return (base + self.counters.get("+1/+1", 0)
                - self.counters.get("-1/-1", 0) + self._odd_pt_counters()[0]
                + self._static_delta()[0] + self.temp_pt[0])

    def _raw_toughness(self) -> int:
        return (self._base_pt()[1] + self.counters.get("+1/+1", 0)
                - self.counters.get("-1/-1", 0) + self._odd_pt_counters()[1]
                + self._static_delta()[1] + self.temp_pt[1])

    def _odd_pt_counters(self):
        """Contadores de P/T distintos de +1/+1 y -1/-1 ("-0/-1" de Wall of Roots,
        "+1/+0", "+2/+2"…): suman su valor por cada contador."""
        dp = dt = 0
        for k, v in self.counters.items():
            if v and k not in ("+1/+1", "-1/-1") and "/" in k:
                m = _PT_CTR.fullmatch(k)
                if m:
                    dp += int(m.group(1)) * v
                    dt += int(m.group(2)) * v
        return dp, dt

    @property
    def keywords(self) -> set:
        if self.abilities_off():
            return set()
        ks = set(self.card.keywords) | self.temp_keywords | self.perma_keywords
        ks |= {k for k, v in self.counters.items() if v > 0 and k in KW_COUNTERS}
        if getattr(self.card, "cond_keywords", None) or getattr(self, "_paired", None):
            ks |= self._cond_kws()
        return ks

    def _mooned(self) -> bool:
        """Imprisoned in the Moon: el permanente encantado es una tierra incolora con {T}: {C}."""
        g = self.game
        if g is None or not getattr(g, "_any_moon", False):
            return False
        return any(getattr(src, "enchanting", None) is self and getattr(src.card, "aura_moon", False)
                   for pl in g.players for src in pl.battlefield)

    def can_block_now(self) -> bool:
        """¿Puede bloquear este combate? (enderezada, criatura, sin 'can't block')."""
        g = self.game
        return (self.is_creature() and not self.tapped and not self.cant_block
                and not (g is not None and getattr(self, "_no_block_turn", None) == g.turn)
                and getattr(self, "_pacify_by", None) is None)

    def is_planeswalker(self) -> bool:
        """¿Es planeswalker AHORA? (In Too Deep lo convierte en una Clue: deja de serlo)."""
        return "planeswalker" in self.card.types and not self._clued()

    def _rule_pt(self):
        """P/T base que le da una estática "X are creatures with base P/T …" (Starfield of Nyx):
        card.animate_rule(fuente, permanente) -> (p, t) o None."""
        if self.controller is None:
            return None
        for src in self.controller.battlefield:
            _ar = getattr(src.card, "animate_rule", None)
            if _ar is not None and not src.abilities_off():
                r = _ar(src, self)
                if r is not None:
                    return r
        return None

    def _aura_treasure(self) -> bool:
        """Minimus Containment: el permanente encantado es un Treasure ("{T}, Sacrifice this
        artifact: Add one mana of any color") y pierde el resto de sus habilidades."""
        g = self.game
        if g is None:
            return False
        if getattr(g, "_any_aura_ntc", False) and self.aura_flag("aura_treasure"):
            return True
        # "Foods you control have '{T}, Sacrifice this artifact: Add one mana of any color'" (Ninja Pizza)
        return getattr(g, "_any_treasure_grant", False) and self.controller is not None and any(
            getattr(src.card, "treasure_grant", None) is not None and not src.abilities_off()
            and src.card.treasure_grant(self) for src in self.controller.battlefield)

    def _clued(self) -> bool:
        """In Too Deep: el permanente encantado es una Clue artefacto (no criatura ni PW)."""
        g = self.game
        return bool(g is not None and getattr(g, "_any_aura_ntc", False) and self.aura_flag("aura_not_creature"))

    def is_creature(self) -> bool:
        if self._mooned() or self._clued():
            return False
        if self.game is not None and self.__dict__.get("_not_creature_turn") == self.game.turn:
            return False                 # "isn't a creature until end of turn"
        if getattr(self.card, "creature_off_bf", False) and not (self.temp_creature or getattr(self, "animated", False)):
            return False                 # Grist: es criatura solo FUERA del campo
        _nci = getattr(self.card, "not_creature_if", None)
        if _nci is not None and _nci(self):
            return False                 # Arixmethes: no es criatura mientras tenga contadores de letargo
        dv = getattr(self.card, "devotion_req", None)
        if dv and self.controller is not None and self.controller.devotion(dv[0]) < dv[1]:
            return False                 # dioses de Theros: no es criatura sin devoción
        _nci = getattr(self.card, "noncreature_if", None)
        if _nci is not None and self.game is not None and not self.abilities_off() and _nci(self.game, self):
            return False                 # "~ isn't a creature unless/as long as …" (Arvinox, Warring Triad)
        if getattr(self.card, "impending_n", 0) and getattr(self, "_impending", False) \
                and self.counters.get("time", 0) > 0:
            return False                 # impending: todavía no es criatura
        if getattr(self.card, "reconfigure", False) and getattr(self, "enchanting", None) is not None:
            return False                 # reconfigure: mientras está anexada no es criatura
        if self.game is not None and getattr(self.game, "_any_aura_ntc", False) and self.aura_flag("aura_vehicle") \
                and not self.temp_creature:
            return False                 # Swift Reconfiguration: es un Vehículo (criatura solo si se tripula)
        if self.game is not None and getattr(self.game, "_any_animate_rule", False) and self._rule_pt() is not None:
            return True                  # Starfield of Nyx: los encantamientos son criaturas
        if self.card.is_creature() or self.temp_creature or getattr(self, "animated", False):
            return True
        st = getattr(self.card, "station_creature_at", 0)
        return bool(st) and self.counters.get("charge", 0) >= st

    def has_subtype(self, sub: str) -> bool:
        """¿Tiene el subtipo `sub`? Honra changeling y el contador 'everything'
        (Omo): una criatura con esos es de TODOS los tipos de criatura; una tierra
        con 'everything' es de todos los tipos de tierra."""
        s = sub.lower()
        _est = self._eq_set("_eq_set_type") if s not in _NON_CREATURE_SUBS else None
        if _est:
            return s == _est.lower()     # "its creature type is the last chosen creature type"
        if s in {x.lower() for x in self.card.subtypes}:
            return True
        if self.game is not None and getattr(self.game, "_any_land_type_add", False) and self.card.is_land() and any(
                getattr(pm.card, "lands_add_type", None) == s and not pm.abilities_off()
                for pl in self.game.players for pm in pl.battlefield):
            return True                  # "all lands are Islands in addition to their other types"
        if getattr(self, "_changeling", False) and s not in _NON_CREATURE_SUBS:
            return True                  # Oko, Lorwyn Liege: "gains all creature types"
        if self.game is not None and getattr(self.game, "_any_eq_sub", False) and any(
                getattr(x, "enchanting", None) is self and getattr(x.card, "eq_subtype", None) == s
                for x in self.controller.battlefield):
            return True                  # "equipped creature is an Assassin in addition…" (Reaper's Scythe)
        if self.game is not None and self.is_creature():
            if getattr(self.card, "is_chosen_type", None) == "self" and \
                    (getattr(self, "chosen_type", None) or "").lower() == s:
                return True
            for _src in (self.controller.battlefield if getattr(self.game, "_ct_all", False) else ()):
                if getattr(_src.card, "is_chosen_type", None) == "all" and \
                        (getattr(_src, "chosen_type", None) or "").lower() == s:
                    return True
        if s in {x.lower() for x in self.added_subtypes}:
            return True
        _tic = getattr(self, "_type_if_counter", None)        # "is an Island … as long as it has a flood counter"
        if _tic and s in _tic and self.counters.get(_tic[s], 0) > 0:
            return True
        if self.game is not None and getattr(self.game, "_any_all_types", False) and self.is_creature() and any(
                getattr(x.card, "all_types_own", False) and not x.abilities_off() for x in self.controller.battlefield):
            return True                          # Maskwood Nexus: tus criaturas son de todos los tipos
        if s in {x.lower() for x in self.temp_subtypes}:
            return True
        if self.counters.get("everything", 0) > 0 and self._everything_applies(s):
            return True
        if self.is_creature() and getattr(self.card, "changeling", False):
            return True
        return False

    def _everything_applies(self, s: str) -> bool:
        """Contador 'everything' (Omo, Queen of Vesuva): una tierra con él es de todos los tipos
        de tierra y una criatura no tierra, de todos los tipos de criatura — mientras haya en
        juego un permanente que lo diga (everything_lands / everything_creatures)."""
        g = self.game
        if g is None:
            return False
        is_lt = s in _LAND_TYPES
        if not is_lt and s in _NON_CREATURE_SUBS:
            return False
        flag = "everything_lands" if is_lt else "everything_creatures"
        if is_lt and not self.card.is_land():
            return False
        if not is_lt and (not self.is_creature() or self.card.is_land()):
            return False
        return any(getattr(pm.card, flag, False) and not pm.abilities_off() for pl in g.players for pm in pl.battlefield)

    def _cond_kws(self) -> set:
        out = set()
        mate = getattr(self, "_paired", None)
        if mate is not None and self.game is not None and \
                mate in mate.controller.battlefield:
            for c in (self.card, mate.card):
                out |= set(getattr(c, "soulbond_kws", ()) or ())
        for k, cond in (getattr(self.card, "cond_keywords", None) or ()):
            try:
                if self.game is not None and cond(self):
                    out.add(k)
            except Exception:  # noqa: BLE001
                pass
        return out

    def has(self, kw: str) -> bool:
        if self.abilities_off():
            return False                 # perdió todas sus habilidades (mutación)
        if self.game is not None and getattr(self.game, "_any_archetype", False) and any(
                getattr(pm.card, "archetype_lose", None) == kw and not pm.abilities_off()
                for o in self.game.opponents(self.controller) for pm in o.battlefield):
            return False                 # Archetype: "creatures your opponents control lose <kw>"
        _lk = getattr(self, "_lost_kw", None)
        if _lk and self.game is not None and _lk[0] == self.game.turn and kw in _lk[1]:
            return False                 # "loses flying until end of turn"
        if kw in self.card.keywords or kw in self.temp_keywords or kw in self.perma_keywords:
            return True
        if kw in KW_COUNTERS and self.counters.get(kw, 0) > 0:
            return True                  # contador de habilidad
        if (getattr(self.card, "cond_keywords", None) or getattr(self, "_paired", None)) \
                and kw in self._cond_kws():
            return True
        # keywords otorgadas por efectos estáticos (p. ej. Anger desde el cementerio)
        return self.game is not None and self.game.grants_keyword(self, kw)

    def protections(self) -> set:
        """Cualidades de protección: impresas ("protection from white and from blue") y otorgadas
        (Serra's Emissary: el tipo elegido para vos y tus criaturas)."""
        if self.abilities_off():
            return set()
        q = set(getattr(self.card, "prot_from", ()) or ())
        # "has protection from … as long as …": `cond_prot` = (cualidades, cond(perm)) o
        # fn(perm) -> cualidades
        _cpf = getattr(self.card, "cond_prot", None)
        if _cpf is not None and self.game is not None:
            if callable(_cpf):
                q |= set(_cpf(self) or ())
            elif _cpf[1](self):
                q |= set(_cpf[0])
        _dpf = getattr(self.card, "dyn_prot", None)
        if _dpf is not None and self.game is not None:
            q |= set(_dpf(self.game, self) or ())    # protección condicional (Cairn Wanderer)
        q |= set(getattr(self, "_temp_prot", None) or ()) if getattr(self, "_temp_prot_turn", None) == getattr(
            self.game, "turn", None) else set()
        if self.controller is not None and self.is_creature():
            for pm in self.controller.battlefield:
                t = getattr(pm, "_prot_grant", None)
                if t and not pm.abilities_off():
                    q.add(t)
                for _pp, _pq in (getattr(pm.card, "prot_grants", None) or ()):   # "Wraiths you control have protection from …"
                    if not pm.abilities_off() and _pp(self):
                        q |= set(_pq)
                _pk = getattr(pm.card, "prot_grant_kind", None)     # "Cats you control have protection from Rats"
                if _pk and not pm.abilities_off() and _pk[0](self):
                    q |= set(_pk[1])
        if self.controller is not None:
            for pm in self.controller.battlefield:
                _pg = getattr(pm.card, "prot_grant_pred", None)   # "commanders you control have protection …"
                if _pg is not None and not pm.abilities_off() and _pg[0](self):
                    q |= set(_pg[1])
        if self.game is not None and getattr(self.game, "_any_grant_prot", False):
            for pl in self.game.players:                  # auras/equipos: "… has protection from X"
                for src in pl.battlefield:
                    if getattr(src, "enchanting", None) is self and not src.abilities_off():
                        q |= set(getattr(src.card, "aura_prot", None) or ())
                        q |= set(getattr(src, "_grant_prot", None) or ())
        if self.controller is not None and "planeswalker" in self.card.types and \
                self.controller.__dict__.get("_prot_players_pw"):
            q |= self.controller.player_prots()
        return q

    def loyalty_abils(self):
        """Habilidades de lealtad de este permanente: las propias + las que le dan
        las auras anexadas (Talents: 'Enchanted planeswalker has "[+1]: …"').
        Devuelve (((coste, efecto), ...), (texto, ...)). Si perdió sus habilidades
        o un aura le prohíbe activarlas, no tiene ninguna usable."""
        if self.abilities_off() or self.aura_flag("aura_abilities_off"):
            return (), ()
        abil = list(self.card.loyalty_abilities or ())
        texts = list(self.card.loyalty_texts or ())
        texts += [""] * (len(abil) - len(texts))
        if self.game is not None:
            for pl in self.game.players:
                for src in pl.battlefield:
                    if getattr(src, "enchanting", None) is self:
                        for cost, eff, txt in (getattr(src.card, "aura_grant_loyalty", None) or ()):
                            abil.append((cost, eff))
                            texts.append(txt)
        return tuple(abil), tuple(texts)

    def aura_flag(self, flag: str) -> bool:
        """¿Algún aura anexada a este permanente tiene `flag`? (Pacifism, Claustrophobia…)"""
        if self.game is None:
            return False
        return any(getattr(src, "enchanting", None) is self and getattr(src.card, flag, False)
                   for pl in self.game.players for src in pl.battlefield)

    def _ignores_defender(self) -> bool:
        """'can attack as though it didn't have defender' (propia o de un ancla)."""
        if getattr(self.card, "self_ignore_defender", False) and not self.abilities_off():
            return True
        for pm in self.controller.battlefield:
            k = getattr(pm.card, "ignore_defender", None)
            if k and not pm.abilities_off() and (k == "all" or pm is not self):
                return True
        return False

    def can_attack(self) -> bool:
        if not self.is_creature() or self.tapped:
            return False
        if self.aura_flag("aura_no_attack") or getattr(self.card, "cant_attack_static", False) \
                or getattr(self, "_od_lock", False):
            return False
        _aud = getattr(self.card, "attack_unless_def", None)
        if _aud and self.game is not None and not any(
                (o.poison > 0 if _aud == "poisoned" else getattr(self.game, "monarch", None) is o)
                for o in self.game.opponents(self.controller) if not o.lost):
            return False                 # "can't attack unless defending player is poisoned / the monarch"
        if self.game is not None and getattr(self, "_no_attack_turn", None) == self.game.turn:
            return False                 # "target creature can't attack this turn"
        if getattr(self, "_pacify_by", None) is not None:
            return False                 # "can't attack or block until your next turn"
        _cai = getattr(self.card, "cant_attack_if", None)
        if _cai is not None and self.game is not None and _cai(self):
            return False                 # "can't attack unless/if <condición>"
        ca = getattr(self.card, "attack_needs_land", None)
        if ca and self.game is not None and not any(
                pm.has_subtype(ca) for o in self.game.opponents(self.controller)
                for pm in o.battlefield if pm.card.is_land()):
            return False                 # "can't attack unless defending player controls an Island"
        if getattr(self, "_detained_by", None) is not None:
            return False
        if self.has("defender") and not self._ignores_defender():
            return False
        if self.summoning_sick and not self.has("haste"):
            return False
        return True

    def lethal(self) -> int:
        """Dano que falta para matarla (considerando deathtouch se calcula fuera)."""
        return max(0, self.toughness - self.damage)

    def __repr__(self) -> str:
        return f"<{self.name} {self.power}/{self.toughness}{' T' if self.tapped else ''}>"


# --------------------------------------------------------------------------- #
# Player
# --------------------------------------------------------------------------- #

_LAND_TYPES = {"plains", "island", "swamp", "mountain", "forest", "desert", "gate", "lair", "locus", "cave",
               "sphere", "mine", "tower", "power-plant", "urza's", "town"}
_NON_CREATURE_SUBS = {"plains", "island", "swamp", "mountain", "forest", "equipment", "aura", "vehicle",
                      "treasure", "clue", "food", "saga", "class", "shrine", "curse", "gate", "desert"}


class _GYList(list):
    """Cementerio con reemplazos "if a card would be put into a graveyard from
    anywhere, exile it instead" (Rest in Peace, Leyline of the Void…)."""
    __slots__ = ("owner",)

    def __init__(self, owner, items=()):
        super().__init__(items)
        self.owner = owner
        _zstamp(self, "graveyard")

    def _redir(self, c):
        o = self.owner
        g = o.__dict__.get("_game") if o is not None else None
        if g is None or not getattr(g, "_any_gy_replace", False) or not hasattr(c, "types"):
            return False
        for pl in g.players:
            for pm in pl.battlefield:
                rep = getattr(pm.card, "gy_replace", None)
                if not rep or pm.abilities_off():
                    continue
                scope, kind = rep
                if (scope == "you" and pl is not o) or (scope == "opp" and pl is o):
                    continue
                if kind == "instant or sorcery" and not ({"instant", "sorcery"} & c.types):
                    continue
                if kind == "creature" and not c.is_creature():
                    continue
                if callable(kind) and not kind(c):
                    continue                 # reemplazo con predicado propio (Abandoned Sarcophagus)
                return True
        return False

    def _count_in(self, c):
        _zstamp((c,), "graveyard")
        o = self.owner
        g = o.__dict__.get("_game") if o is not None else None
        if g is not None and hasattr(c, "types"):
            n = o.__dict__.get("_gy_in")
            o.__dict__["_gy_in"] = (g.turn, (n[1] if n and n[0] == g.turn else 0) + 1)   # Fraying Sanity

    def append(self, c):
        if self._redir(c):
            self.owner.exile.append(c)
            return
        super().append(c)
        self._count_in(c)

    def insert(self, i, c):
        if self._redir(c):
            self.owner.exile.append(c)
            return
        super().insert(i, c)
        self._count_in(c)

    def extend(self, cs):
        for c in list(cs):
            self.append(c)

    # toda salida del cementerio queda registrada: el motor emite después UN
    # "leaves_graveyard" por jugador ("whenever one or more cards leave your
    # graveyard", "if a card left your graveyard this turn") aunque el efecto que
    # la sacó no lo haya avisado
    def _left(self, cs):
        o = self.owner
        if o is not None and cs:
            o.__dict__.setdefault("_gy_left_pending", []).extend(c for c in cs if hasattr(c, "types"))
            _g = o.__dict__.get("_game")
            for c in cs:
                if hasattr(c, "__dict__"):
                    c.__dict__["_just_left_gy"] = True     # "enters from a graveyard" (lo consume la entrada)
                    if _g is not None and hasattr(c, "is_creature") and c.is_creature():
                        o.__dict__["_gy_left_cr_turn"] = _g.turn   # "if a creature card left your graveyard this turn"

    def remove(self, c):
        if c in self:
            super().remove(c)
            self._left([c])

    def pop(self, i=-1):
        c = super().pop(i)
        self._left([c])
        return c

    def __delitem__(self, i):
        gone = self[i] if isinstance(i, slice) else [self[i]]
        super().__delitem__(i)
        self._left(gone)

    def clear(self):
        gone = list(self)
        super().clear()
        self._left(gone)

    def __reduce_ex__(self, proto):
        return (_GYList, (self.owner, list(self)))


def _zstamp(cs, z):
    """Marca la zona actual de cada carta (`card._zone`): así el exilio sabe de dónde
    viene una carta ("put into exile from your hand / library / graveyard / anywhere")."""
    for c in cs:
        d = getattr(c, "__dict__", None)
        if d is not None and hasattr(c, "types"):
            d["_zone"] = z
            if z in ("hand", "library"):
                d.pop("_kept_ctrs", None)    # "counters remain … other than a hand or library"
            if z not in ("battlefield", "stack") and d.get("_bf_add_types"):
                # tipos agregados por una estática mientras era hechizo/permanente: fuera, no aplican
                c.types = set(c.types) - set(d.pop("_bf_add_types"))


class _ZoneList(list):
    """Mano / biblioteca: cada carta que entra queda marcada con la zona (`_zstamp`)."""
    __slots__ = ("owner",)
    ZONE = ""

    def __init__(self, owner, items=()):
        super().__init__(items)
        self.owner = owner
        _zstamp(self, self.ZONE)

    def append(self, c):
        super().append(c)
        _zstamp((c,), self.ZONE)

    def insert(self, i, c):
        super().insert(i, c)
        _zstamp((c,), self.ZONE)

    def extend(self, cs):
        cs = list(cs)
        super().extend(cs)
        _zstamp(cs, self.ZONE)

    def __iadd__(self, cs):
        self.extend(cs)
        return self

    def __setitem__(self, i, v):
        if isinstance(i, slice):
            v = list(v)
            super().__setitem__(i, v)
            _zstamp(v, self.ZONE)
        else:
            super().__setitem__(i, v)
            _zstamp((v,), self.ZONE)

    def __reduce_ex__(self, proto):
        return (type(self), (self.owner, list(self)))


class _HandList(_ZoneList):
    __slots__ = ()
    ZONE = "hand"


class _LibList(_ZoneList):
    __slots__ = ()
    ZONE = "library"


class _ExileList(list):
    """Exilio que anota cada carta que llega ("note the mana value of each card as it's put
    into exile", Bell Borca): `game._exiled_log` = [(turno, secuencia, carta)]."""
    __slots__ = ("owner",)

    def __init__(self, owner, items=()):
        super().__init__(items)
        self.owner = owner
        _zstamp(self, "exile")

    def _note(self, cs):
        g = self.owner.__dict__.get("_game") if self.owner is not None else None
        if g is not None:
            g.note_exiled(cs, owner=self.owner)     # evento de exilio (de dónde vino: `_zone`)
        else:
            _zstamp(cs, "exile")
        if g is None or not getattr(g, "_track_exile", False):
            return
        log = g.__dict__.setdefault("_exiled_log", [])
        for c in cs:
            if hasattr(c, "types"):
                g._exile_seq = getattr(g, "_exile_seq", 0) + 1
                log.append((g.turn, g._exile_seq, c))
        if len(log) > 400:
            del log[:-200]

    def append(self, c):
        super().append(c)
        self._note([c])

    def insert(self, i, c):
        super().insert(i, c)
        self._note([c])

    def extend(self, cs):
        cs = list(cs)
        super().extend(cs)
        self._note(cs)

    def __iadd__(self, cs):
        self.extend(cs)
        return self

    def remove(self, c):
        super().remove(c)
        if hasattr(c, "__dict__"):
            c.__dict__["_just_left_exile"] = True    # "enter from exile" (lo consume la entrada)

    def pop(self, i=-1):
        c = super().pop(i)
        if hasattr(c, "__dict__"):
            c.__dict__["_just_left_exile"] = True
        return c

    def __reduce_ex__(self, proto):
        return (_ExileList, (self.owner, list(self)))


class Player:
    @property
    def exile(self):
        return self.__dict__["_ex"]

    @exile.setter
    def exile(self, v):
        self.__dict__["_ex"] = v if isinstance(v, _ExileList) and v.owner is self else _ExileList(self, v or ())

    # "impulse" y "jugables desde el exilio" también son el exilio: anotan lo que llega
    @property
    def impulse(self):
        return self.__dict__["_imp"]

    @impulse.setter
    def impulse(self, v):
        self.__dict__["_imp"] = v if isinstance(v, _ExileList) and v.owner is self else _ExileList(self, v or ())

    @property
    def exile_play(self):
        return self.__dict__["_exp"]

    @exile_play.setter
    def exile_play(self, v):
        self.__dict__["_exp"] = v if isinstance(v, _ExileList) and v.owner is self else _ExileList(self, v or ())

    # mano y biblioteca marcan la zona de cada carta que entra (origen de un exilio)
    @property
    def hand(self):
        return self.__dict__["_hand"]

    @hand.setter
    def hand(self, v):
        self.__dict__["_hand"] = v if isinstance(v, _HandList) and v.owner is self else _HandList(self, v or ())

    @property
    def library(self):
        return self.__dict__["_lib"]

    @library.setter
    def library(self, v):
        self.__dict__["_lib"] = v if isinstance(v, _LibList) and v.owner is self else _LibList(self, v or ())

    @property
    def graveyard(self):
        return self.__dict__["_gy"]

    @graveyard.setter
    def graveyard(self, v):
        old = self.__dict__.get("_gy")
        self.__dict__["_gy"] = v if isinstance(v, _GYList) and v.owner is self else _GYList(self, v or ())
        if old:
            keep = {id(x) for x in self.__dict__["_gy"]}
            gone = [x for x in old if id(x) not in keep and hasattr(x, "types")]
            if gone:
                self.__dict__.setdefault("_gy_left_pending", []).extend(gone)

    @property
    def life(self):
        return self.__dict__.get("_life", 0)

    @life.setter
    def life(self, v):
        # toda pérdida de vida (daño, drenaje, pagar vida) pasa por acá: dispara
        # "whenever an opponent / a player / you lose(s) life" (Exquisite Blood…)
        old = self.__dict__.get("_life")
        if old is not None and v != old and self.__dict__.get("_life_lock"):
            return                       # Teferi's Reproach: "their life total can't change"
        self.__dict__["_life"] = v
        g = self.__dict__.get("_game")
        if g is not None and old is not None and v < old:
            g._on_life_lost(self, old - v)

    @property
    def energy(self):
        return self.__dict__.get("_energy", 0)

    @energy.setter
    def energy(self, v):
        # toda ganancia/pago de {E} pasa por acá: reemplazos de contadores de jugador
        # ("if you would get one or more counters, you get that many plus N"), "you get
        # that many plus one" de energía (Izzet Generatorium), disparo "whenever you get
        # {E}" y registro de lo pagado/perdido en el turno
        old = self.__dict__.get("_energy", 0)
        g = self.__dict__.get("_game")
        if g is not None and v > old:
            v = old + g.player_counter_gain(self, "energy", v - old)
            if v > old:
                v = old + g._energy_gain(self, v - old)
        elif g is not None and v < old:
            _el = self.__dict__.get("_energy_lost")
            self.__dict__["_energy_lost"] = (g.turn, (_el[1] if _el and _el[0] == g.turn else 0) + old - v)
        self.__dict__["_energy"] = v

    # contadores del JUGADOR (veneno, rad, energía, experiencia): al RECIBIR
    # contadores se aplican los reemplazos "if you would get one or more counters,
    # you get that many plus N" (`player_ctr_plus` en un permanente propio).
    def _pctr_get(self, k):
        return self.__dict__.get("_pc_" + k, 0)

    def _pctr_set(self, k, v):
        old = self.__dict__.get("_pc_" + k, 0)
        if v > old:
            g = self.__dict__.get("_game")
            if g is not None:
                v = old + g.player_counter_gain(self, k, v - old)
        self.__dict__["_pc_" + k] = v

    poison = property(lambda s: s._pctr_get("poison"), lambda s, v: s._pctr_set("poison", v))
    rad = property(lambda s: s._pctr_get("rad"), lambda s, v: s._pctr_set("rad", v))
    experience = property(lambda s: s._pctr_get("experience"), lambda s, v: s._pctr_set("experience", v))

    def __init__(self, name: str, deck: list, commander: Card, policy=None, partner=None):
        self.name = name
        self.deck_template = deck            # lista de Card (99, o 98 con partner)
        self.commander_card = commander
        if partner is None:
            partner = getattr(commander, "_partner", None)
        # 1 o 2 comandantes (partner / background / friends forever)
        self.commanders: list = [commander] + ([partner] if partner is not None else [])
        self.cmdr_taxes: list = [0] * len(self.commanders)
        self.life = 40
        self.poison = 0
        self.rad = 0                 # contadores rad (Fallout)
        self.library: list = []
        self.hand: list = []
        self.graveyard: list = []
        self.exile: list = []
        self.impulse: list = []              # exiliadas por "impulse", jugables este turno
        self.exile_play: list = []           # jugables desde el exilio de forma persistente
        #   (predichas por foretell, etc.); cada carta lleva ._play_cost (Cost)
        self.command: list = list(self.commanders)
        # emblemas (zona de mando): objetos con habilidades que no se pueden destruir
        self.emblems: list = []
        # companion: fuera del juego; {3} a velocidad de conjuro lo pone en la mano
        self.companion = getattr(commander, "_companion", None)
        _cc = getattr(self.companion, "companion_cond", None)
        if _cc is not None and not _cc(list(deck) + list(self.commanders)):
            self.companion = None            # condición de compañero incumplida: no se puede usar
        self.speed = 0                       # velocidad (Start your engines!)
        self.dungeon_room = 0                # sala actual del dungeon (0 = fuera)
        self.dungeon_kind = None
        self.dungeons_completed = 0
        self.initiative = False
        self.citys_blessing = False          # ascend
        self.battlefield: list = []          # lista de Permanent
        self.cmdr_damage: dict = {}          # {nombre_comandante: int}; 21 elimina
        self.lands_played = 0
        self.pool: list = []         # reserva de maná flotante (ManaUnit por color); se vacía al final
        #                              de cada paso y fase (500.4) — Game.empty_mana_pools
        self.prevent = 0             # escudo de prevención de daño (hasta fin de turno)
        self.gy_cast_until = -1      # turno hasta el que puede lanzar desde el cementerio
        self.prevent_all = False     # previene TODO el daño a este jugador este turno
        self.draws_this_turn = 0     # se reinicia cada turno (para efectos "2do robo")
        self.lost = False
        self.policy = policy
        # telemetria de la partida (para analitica en bulk)
        self.stats = {"commander_turn": None, "cast_counts": Counter()}

    # -- preparacion ------------------------------------------------------ #
    def setup(self, rng: random.Random):
        self.library = [c for c in self.deck_template]
        for _c in self.library + list(self.commanders):
            try:
                _c.__dict__["_owner_pl"] = self     # dueño (Game.owner_of)
            except Exception:  # noqa: BLE001
                pass
        rng.shuffle(self.library)
        self.hand = []
        for _ in range(7):
            if self.library:
                self.hand.append(self.library.pop())

    def devotion(self, colors) -> int:
        """Devoción: símbolos de maná de esos colores entre los costes de tus
        permanentes (un híbrido cuenta una vez)."""
        n = 0
        for pm in self.battlefield:
            for pp in (getattr(pm.card.cost, "pips", None) or ()):
                if set(str(pp).upper()) & set(colors):
                    n += 1
            n += getattr(pm.card, "devotion_bonus", 0) or 0   # Altar of the Pantheon
        return n

    def player_prots(self) -> set:
        """'Until your next turn, you … gain protection from that player': {"player:<nombre>"}
        mientras no empiece el próximo turno de este jugador (`_prot_players` = {nombre: turnos})."""
        pp = self.__dict__.get("_prot_players")
        if not pp:
            return set()
        n = self.__dict__.get("_own_turns", 0)
        return {"player:" + nm for nm, n0 in pp.items() if n0 == n}

    def has_hexproof(self) -> bool:
        """'You have hexproof' (Leyline of Sanctity, Aegis of the Gods…)."""
        if self.__dict__.get("_life_lock"):
            return True                  # protección de todo (Teferi's Reproach): nadie lo apunta
        _ht = self.__dict__.get("_hexproof_turn")
        if _ht is not None and _ht == getattr(self.__dict__.get("_game"), "turn", None):
            return True                  # "you … gain hexproof until end of turn" (Lazotep Plating)
        return any(getattr(pm.card, "player_hexproof", False) and not pm.abilities_off()
                   for pm in self.battlefield)

    def protections(self) -> set:
        q = {"everything"} if self.__dict__.get("_life_lock") else set()
        _tp = self.__dict__.get("_temp_prot")          # "you gain protection from <color> until end of turn"
        _g = self.__dict__.get("_game")
        if _tp and _g is not None and _tp[0] == _g.turn:
            q |= set(_tp[1])
        q |= self.player_prots()
        for pm in self.battlefield:
            t = getattr(pm, "_prot_grant", None)
            if t and not pm.abilities_off():
                q.add(t)                 # Serra's Emissary: "you … have protection from the chosen type"
        return q

    def draw(self, n: int, game: "Game"):
        for _ in range(n):
            if getattr(game, "_any_draw_lock", False) and game._draw_locked(self):
                return
            if not self.library:
                if not game.cant_lose(self) and not game.lose_replaced(self):
                    self.lost = True     # perder por deckout
                return
            drawn = self.library.pop(0) if any(getattr(pm.card, "draw_bottom", False) and not pm.abilities_off()
                                               for pm in self.battlefield) else self.library.pop()
            self.hand.append(drawn)
            drawn._drawn_turn = game.turn
            self.draws_this_turn += 1
            _dtn = self.__dict__.get("_drawn_n")
            self._drawn_n = (game.turn, (_dtn[1] if _dtn and _dtn[0] == game.turn else 0) + 1)   # robadas ESTE turno
            _dtn = self.__dict__.get("_drawn_turn_n")
            self._drawn_turn_n = (game.turn, (_dtn[1] if _dtn and _dtn[0] == game.turn else 0) + 1)
            # Miracle: la PRIMERA carta que robás en el turno (de cualquiera)
            if getattr(self, "_first_draw_turn", None) != game.turn:
                self._first_draw_turn = game.turn
                self._first_drawn = drawn        # "the first card you draw each turn"
                if game.miracle_cost_of(self, drawn) is not None:
                    game.try_miracle(self, drawn)
            # `count` = cuantas cartas van robadas este turno (para efectos como
            # el drenaje de Kang, que mira la SEGUNDA carta robada del turno).
            game.emit("draw", player=self, count=self.draws_this_turn)
            if game.listens("any_draw"):         # "whenever a player draws their second card each turn"
                _dsf = getattr(game, "_draw_step_of", None) is self and not getattr(self, "_dstep_drew", False)
                if getattr(game, "_draw_step_of", None) is self:
                    self._dstep_drew = True
                game.emit("any_draw", player=self, count=self.draws_this_turn, step_first=_dsf)
            # evento sin scope para "whenever an opponent draws a card" (Smothering
            # Tithe): se despacha a los permanentes de TODOS; el callback filtra.
            game.emit("opp_draw", drawer=self)

    # -- consultas -------------------------------------------------------- #
    def creatures(self) -> list:
        return [p for p in self.battlefield if p.is_creature()]

    def lands(self) -> list:
        return [p for p in self.battlefield if p.card.is_land()]

    def identity(self) -> set:
        ident = set()
        for c in self.commanders:
            ident |= set(c.identity())
        return ident

    # -- comandantes ------------------------------------------------------ #
    def is_commander(self, card) -> bool:
        """¿`card` es uno de MIS comandantes? (por identidad: Card compara por valor)"""
        return card is not None and any(c is card for c in self.commanders)

    def _cmdr_index(self, card) -> int:
        for i, c in enumerate(self.commanders):
            if c is card:
                return i
        return 0

    def tax_for(self, card) -> int:
        """Impuesto de comandante de ESA carta (+2 por cada lanzamiento previo
        desde la zona de mando; cada partner lleva el suyo)."""
        return self.cmdr_taxes[self._cmdr_index(card)]

    def add_tax(self, card):
        self.cmdr_taxes[self._cmdr_index(card)] += 2

    @property
    def cmdr_tax(self) -> int:
        """Impuesto del comandante principal (compatibilidad)."""
        return self.cmdr_taxes[0]

    @cmdr_tax.setter
    def cmdr_tax(self, v):
        self.cmdr_taxes[0] = v

    # -- reserva de maná flotante (106.4) --------------------------------- #
    @property
    def mana_pool(self) -> int:
        """Cuánto maná flotante hay (de cualquier color) en la reserva."""
        return len(self.__dict__.get("pool") or ())

    @mana_pool.setter
    def mana_pool(self, v):
        """Compatibilidad: `mana_pool += n` agrega n {C}; bajarlo quita maná (incoloro primero)."""
        pool = self.__dict__.setdefault("pool", [])
        d = int(v) - len(pool)
        if d > 0:
            pool.extend(ManaUnit("C") for _ in range(d))
        elif d < 0:
            pool.sort(key=lambda u: (u.color != "C", u.only is None))
            del pool[:-d]

    def add_mana(self, mana, game=None, only=None, keep_eot=False, src="") -> str:
        """Agrega maná a la reserva: `mana` = "BB", "RRR", "C" o lista de colores.
        `only(obj)` = "spend this mana only to …" (obj: el hechizo o el permanente cuya
        habilidad se paga); `keep_eot` = "until end of turn, you don't lose this mana".
        Devuelve el texto "{B}{B}" (para el log)."""
        g = game if game is not None else self.__dict__.get("_game")
        kt = g.turn if (keep_eot and g is not None) else None
        cols = [c for c in (mana.upper() if isinstance(mana, str) else mana) if c in ("W", "U", "B", "R", "G", "C")]
        pool = self.__dict__.setdefault("pool", [])
        for c in cols:
            pool.append(ManaUnit(c, only, kt, src))
        return "".join("{%s}" % c for c in cols)

    def add_mana_wild(self, n, allowed="WUBRG", game=None, only=None, keep_eot=False, src="",
                      one_color=False) -> str:
        """`n` maná "of any color" (de `allowed`) cuyo color se fija al gastarlo: el del
        humano cuando no puede elegirlo en el momento (turno de un bot). Al gastarlo
        el motor le da el color que el pago necesita (lo que el humano elegiría).
        `one_color` ("any one color"): el lote comparte la lista `any_of`; el primero
        que se gasta fija el color de todos."""
        g = game if game is not None else self.__dict__.get("_game")
        kt = g.turn if (keep_eot and g is not None) else None
        pool = self.__dict__.setdefault("pool", [])
        shared = list(allowed) if one_color else None
        units = [ManaUnit("*", only, kt, src, any_of=(shared if one_color else allowed))
                 for _ in range(max(0, int(n)))]
        pool.extend(units)
        return "".join(repr(u) for u in units)

    def pool_str(self) -> str:
        """La reserva como texto ("{B}{B}{R}"), para el log y la UI."""
        order = {c: i for i, c in enumerate("WUBRGC")}
        return "".join(repr(u) for u in sorted(self.__dict__.get("pool") or (),
                                               key=lambda u: order.get(u.color, 9)))

    def _pool_usable(self) -> list:
        """El maná flotante que se puede gastar en lo que se está pagando ahora."""
        pf = self.__dict__.get("_paying_for")
        return [u for u in (self.__dict__.get("pool") or ()) if u.only is None or (pf is not None and u.only(pf))]

    def _pool_alloc(self, cost):
        """Reparte la reserva sobre `cost`: primero los símbolos de color (con maná de
        ese color), después el genérico. Devuelve (coste que falta pagar, maná usado)."""
        return self._pool_alloc3(cost)[:2]

    def _pool_alloc3(self, cost):
        """_pool_alloc + el color que toma cada maná "*" usado ({id(unidad): color})."""
        if cost is None or not self.__dict__.get("pool"):
            return cost, [], {}
        units = self._pool_usable()
        if not units:
            return cost, [], {}
        anyc = self.__dict__.get("_spend_any") or ()
        # lo restringido y lo que se pierde al terminar el paso, antes; el comodín al final
        units.sort(key=lambda u: (u.color == "*", u.only is None, u.keep_turn is not None))
        used, left, picks, grp = [], [], {}, {}

        def _ao(u):                      # colores posibles del comodín (un lote "any one color" ya fijado)
            return grp.get(id(u.any_of), u.any_of) if isinstance(u.any_of, list) else u.any_of

        def _pick(u, c):
            picks[id(u)] = c
            if isinstance(u.any_of, list):
                grp[id(u.any_of)] = [c]
        for pip in sorted(cost.pips, key=lambda x: len(pip_colors(x)) if "/" in str(x) else 0):
            u = next((u for u in units if u.color != "*" and _unit_pays(pip, u.color)), None)
            if u is None:
                u = next((u for u in units if u.color == "*" and _unit_pays(pip, "*", (), _ao(u))), None)
                if u is not None:
                    _pick(u, next(c for c in _ao(u) if _unit_pays(pip, c)))
            if u is None and anyc:
                u = next((u for u in units if _unit_pays(pip, u.color, anyc, _ao(u))), None)
                if u is not None and u.color == "*":
                    _pick(u, next(c for c in _ao(u) if _unit_pays(pip, c, anyc)))
            if u is None:
                left.append(pip)
                continue
            units.remove(u)
            used.append(u)
        gen = cost.generic
        if gen > 0 and units:
            units.sort(key=lambda u: (u.color == "*", u.only is None, u.keep_turn is not None, u.color != "C"))
            k = min(gen, len(units))
            for u in units[:k]:
                if u.color == "*":       # genérico: un color que todavía no se gastó (converge/sunburst)
                    seen = {x.color for x in used if x.color != "*"} | set(picks.values())
                    _pick(u, next((c for c in _ao(u) if c not in seen), (list(_ao(u)) or ["C"])[0]))
            used += units[:k]
            gen -= k
        if not used:
            return cost, [], {}
        return Cost(gen, tuple(left)), used, picks

    def can_pay_for(self, cost, obj, spend_any=None, exclude=None) -> bool:
        """can_pay sabiendo QUÉ se paga (`obj`: el hechizo o el permanente de la
        habilidad): cuenta el maná restringido ("spend only to …") y "spend <color>
        mana as though it were mana of any color" (`spend_any`)."""
        d = self.__dict__
        prev = (d.get("_paying_for"), d.get("_spend_any"))
        d["_paying_for"], d["_spend_any"] = obj, spend_any
        try:
            return self.can_pay(cost, exclude)
        finally:
            d["_paying_for"], d["_spend_any"] = prev

    def choose_mana_colors(self, n, allowed="WUBRG", one_color=False) -> list:
        """Colores que elige un BOT para `n` maná "of any color" / "in any combination
        of colors" (todos iguales con one_color): primero los símbolos del coste que se
        está buscando pagar (`_mana_want`) o del hechizo más caro que alcanzaría, que
        las fuentes sin girar no cubren; el resto, del color más pedido en la mano."""
        allowed = [c for c in allowed if c in ("W", "U", "B", "R", "G", "C")] or ["C"]
        if n <= 0:
            return []
        if len(allowed) == 1:
            return allowed * n
        supply = Counter()
        for p in self.mana_sources():
            for col in (self.produced(p) or {}):
                supply[col] += 1
        for u in self.__dict__.get("pool") or ():
            supply[u.color] += 1
        cards = [c for c in list(self.hand) + [c for c in self.command if self.is_commander(c)]
                 if not c.is_land() and getattr(c, "cost", None) is not None]
        tally = Counter()
        for c in cards:
            for pp in c.cost.pips:
                for col in pip_colors(pp) or ((str(pp),) if str(pp) == "C" else ()):
                    if col in allowed:
                        tally[col] += 1
        want = self.__dict__.get("_mana_want")
        target = want
        if target is None:
            budget = self.available_mana() + n
            fits = [c.cost for c in cards if c.cost.cmc <= budget and not self.can_pay(c.cost)]
            target = max(fits, key=lambda k: k.cmc, default=None)
        deficit = []
        if target is not None:
            sup = Counter(supply)
            for pp in sorted(target.pips, key=lambda x: len(pip_colors(x)) if "/" in str(x) else 0):
                cs = [c for c in (pip_colors(pp) or ((str(pp),) if str(pp) == "C" else ())) if c in allowed]
                if not cs:
                    continue
                c = max(cs, key=lambda k: (sup[k] > 0, sup[k]))
                if sup[c] > 0:
                    sup[c] -= 1
                else:
                    deficit.append(min(cs, key=lambda k: sup[k]))
        ident = [c for c in "WUBRG" if c in allowed and c in self.identity()] if hasattr(self, "identity") else []
        fill = max(allowed, key=lambda k: (tally[k], k in ident, -allowed.index(k)))
        if one_color:
            return [deficit[0] if deficit else fill] * n
        out = deficit[:n]
        return out + [fill] * (n - len(out))

    def mana_sources(self, exclude=None) -> list:
        """Fuentes de maná utilizables: sin girar, sin mareo de invocación si son
        criaturas (un elfo de maná no se gira el turno que entra, salvo prisa) y
        sin las de `exclude` (p. ej. el permanente que se gira como coste de su
        propia habilidad, o las criaturas ya giradas para convoke)."""
        _g = next((pm.game for pm in self.battlefield if pm.game is not None), None)
        _art_off = _g is not None and any(
            getattr(pm.card, "artifact_act_off", False) and not pm.abilities_off()
            for pl in _g.players for pm in pl.battlefield)
        _pf = self.__dict__.get("_paying_for")      # maná restringido: "spend this mana only to cast …"
        return [p for p in self.battlefield
                if (p.card.produces is not None or p._mooned() or p._aura_treasure()) and (not p.tapped or getattr(p.card, "mana_no_tap", False))
                and (getattr(p.card, "mana_only_for", None) is None or (_pf is not None and p.card.mana_only_for(_pf)))
                and (not getattr(p.card, "mana_tap_other", False) or any(
                    x.is_creature() and not x.tapped and x is not p for x in self.battlefield))
                and not (_art_off and "artifact" in p.card.types)
                and not (exclude and p in exclude)
                and not (p.is_creature() and p.summoning_sick and not p.has("haste")
                         and not getattr(p.card, "mana_no_tap", False)
                         and not any(getattr(x.card, "haste_abilities", False) for x in self.battlefield))
                and (not getattr(p.card, "_cond_mana", False) or self.produced(p))]

    def produced(self, p, _no_any=False) -> dict:
        """Opciones de maná de la fuente `p`, con los bonos por tierra: auras de
        tierra (Wild Growth, Utopia Sprawl), 'whenever you tap a land for mana, add
        one more' (Mana Reflection/Zendikar Resurgent) y los globales (Mana Flare)."""
        if p._mooned():
            return {"C": 1}
        if p._aura_treasure():
            return {"W": 1, "U": 1, "B": 1, "R": 1, "G": 1}   # Minimus Containment: es un Treasure
        opts = p.card.produces(p, self)
        if opts is not None and p.card.is_land():
            _xt = {"plains": "W", "island": "U", "swamp": "B", "mountain": "R", "forest": "G"}
            _add = {c for t, c in _xt.items() if t in {x.lower() for x in p.added_subtypes}
                    or p.counters.get((getattr(p, "_type_if_counter", None) or {}).get(t, ""), 0) > 0}
            if _add:
                opts = dict(opts or {})
                for c in _add:
                    opts[c] = max(opts.get(c, 0), max(opts.values()) if opts else 1)   # "is an Island in addition"
        if opts and p.card.is_land() and p.counters.get("everything", 0) > 0 and p._everything_applies("plains"):
            opts = {c: max(opts.values()) for c in ("W", "U", "B", "R", "G")}   # Omo: todos los tipos de tierra
        if not opts or getattr(p, "game", None) is None:
            return opts
        if p.card.is_land():
            for _src in self.battlefield:
                _ya = getattr(_src.card, "your_lands_are", None)
                if _ya and not _src.abilities_off():
                    return {_ya: 1}              # Celestial Dawn: "lands you control are Plains"
            for _pl in p.game.players:
                for _src in _pl.battlefield:
                    _nb = getattr(_src.card, "nonbasic_are", None)
                    if _nb and "basic" not in p.card.supertypes and not _src.abilities_off():
                        return {_nb: 1}          # Blood Moon: las no básicas son Montañas
                    _ac = getattr(_src.card, "lands_add_color", None)
                    if _ac and not _src.abilities_off():
                        opts = dict(opts)
                        opts[_ac] = max(opts.get(_ac, 0), max(opts.values()))
        if p.card.is_land() and any(getattr(src.card, "lands_any_color_n", 0) and not src.abilities_off()
                                    and sum(1 for x in self.battlefield if x.card.is_land()) >= src.card.lands_any_color_n
                                    for src in self.battlefield):
            opts = {c: max(opts.values()) for c in ("W", "U", "B", "R", "G")}   # The World Tree
        if p.card.name == "Treasure" and p.is_token and any(getattr(src.card, "treasure_double", False)
                                                            for src in self.battlefield):
            opts = {k: v * 2 for k, v in opts.items()}                        # Goldspan Dragon
        if p.card.is_land() and any(getattr(src.card, "lands_any_color", False) and not src.abilities_off()
                                    for src in self.battlefield):
            opts = dict(opts)
            for c in ("W", "U", "B", "R", "G"):
                opts[c] = max(opts.get(c, 0), max(opts.values()))      # Chromatic Lantern
        if p.card.is_land() and any(getattr(src.card, "all_basic_types", False) for src in self.battlefield):
            opts = {c: max(opts.values()) for c in ("W", "U", "B", "R", "G")}   # Dryad of the Ilysian Grove
        if p.card.is_land():
            for pl in p.game.players:
                for src in pl.battlefield:
                    lt = getattr(src.card, "aura_land_type", None)
                    if lt and getattr(src, "enchanting", None) is p:
                        return {lt: 1}            # "enchanted land is a Swamp"
        mult = 1
        for src in self.battlefield:                # Mana Reflection / Nyxbloom Ancient
            mult *= getattr(src.card, "mana_mult", 1) or 1
        if mult > 1:
            opts = {k: v * mult for k, v in opts.items()}
        for src in self.battlefield:                # Crypt Ghast / "tap a creature for mana, add an additional"
            tb = getattr(src.card, "tap_bonus", None)
            if tb and ((tb == "creature" and p.is_creature()) or (tb == "nonland" and not p.card.is_land())
                       or (tb not in ("creature", "nonland") and p.has_subtype(tb))):
                opts = {k: v + 1 for k, v in opts.items()}
        if not p.card.is_land():
            return opts
        bonus = 0
        _any_b = False
        for pl in p.game.players:
            for src in pl.battlefield:
                c = src.card
                if getattr(src, "enchanting", None) is p:
                    bonus += getattr(c, "land_mana_bonus", 0)
                if pl is self:
                    bonus += getattr(c, "your_land_bonus", 0)
                    _ylf = getattr(c, "your_land_bonus_fn", None)
                    if _ylf is not None and not src.abilities_off():
                        bonus += _ylf(p.game, src) or 0      # "while you're the monarch" (condicional)
                    _yla = getattr(c, "your_land_bonus_any_fn", None)
                    if _yla is not None and not src.abilities_off() and not _no_any:
                        _ab = _yla(p.game, src) or 0         # "an additional one mana of any color"
                        bonus += _ab
                        _any_b = _any_b or _ab > 0
                bonus += getattr(c, "any_land_bonus", 0)
                _ltb = getattr(c, "land_tap_bonus", None)     # Barbflare Gremlin: condicional
                if _ltb is not None and not src.abilities_off():
                    bonus += _ltb(src, p) or 0
        if bonus:
            opts = {k: v + bonus for k, v in opts.items()}
        if _any_b and opts:              # el extra de cualquier color paga un símbolo que la tierra no da
            _mx = max(opts.values())
            for c in ("W", "U", "B", "R", "G"):
                opts.setdefault(c, _mx)
        return opts

    def available_mana(self) -> int:
        """Cota superior: suma de max(opciones) por fuente sin tapear + pool flotante."""
        total = self.mana_pool + self._channel_room()
        for p in self.mana_sources():
            opts = self.produced(p)
            if opts:
                total += max(opts.values())
        return total

    # -- pago de mana ----------------------------------------------------- #
    def _assign(self, cost: Cost, exclude=None):
        """Empareja fuentes de mana con el coste. Devuelve un plan (lista de
        (permanente, color, cantidad)) o None si no alcanza.

        `produces` devuelve OPCIONES: una tierra dual {R:1,W:1} vale UN mana
        (rojo O blanco), no dos.

        Primero el reparto voraz de siempre (mismo resultado que antes cuando
        alcanza); si falla, una búsqueda con vuelta atrás sobre los colores: el
        voraz daba falsos negativos (Plateau W/R + Tundra W/U no pagaban {W}{R}).
        """
        return self._assign_full(cost, exclude)[0]

    def _assign_full(self, cost: Cost, exclude=None):
        """Como _assign, pero entiende los símbolos alternativos y devuelve (plan, vida):
        {2/W} se paga con W o con 2 genéricos; {W/P} con W o con 2 de vida. Se prueba
        primero pagar con color (sin vida ni genérico extra)."""
        sources = []
        for p in self.mana_sources(exclude):
            opts = self.produced(p)
            if opts:
                sources.append((p, dict(opts)))
        _phc = {getattr(pm.card, "phyrexian_color", None) for pm in self.battlefield
                if getattr(pm.card, "phyrexian_color", None) and not pm.abilities_off()}
        if _phc and cost is not None:              # K'rrik: "for each {B} in a cost, you may pay 2 life"
            cost = Cost(cost.generic, tuple(f"{pp}/P" if pp in _phc else pp for pp in cost.pips))
        alts = [i for i, pp in enumerate(cost.pips) if str(pp).startswith("2/") or str(pp).endswith("/P")]
        if not alts:
            return self._assign_plain(cost, sources), 0
        import itertools as _it
        combos = list(_it.product((False, True), repeat=len(alts))) if len(alts) <= 6 else \
            [tuple([False] * len(alts)), tuple([True] * len(alts))]

        def _price(combo):
            life = sum(2 for k, use in zip(alts, combo) if use and str(cost.pips[k]).endswith("/P"))
            gen = sum(2 for k, use in zip(alts, combo) if use and str(cost.pips[k]).startswith("2/"))
            return life, gen
        combos.sort(key=_price)
        for combo in combos:
            life, gen = _price(combo)
            if life and self.life <= life:
                continue                       # no se paga vida hasta morir
            alt_on = {k for k, use in zip(alts, combo) if use}
            pips = []
            for k, pp in enumerate(cost.pips):
                if k in alt_on:
                    continue
                if k in alts:                  # pagado con su color: queda como pip (híbrido si hay 2)
                    cols = pip_colors(pp)
                    pips.append(cols[0] if len(cols) == 1 else "/".join(cols))
                else:
                    pips.append(pp)
            plan = self._assign_plain(Cost(cost.generic + gen, tuple(pips)), sources)
            if plan is not None:
                return plan, life
        return None, 0

    def _leftover(self, p, col, amt) -> str:
        """Colores posibles de lo que SOBRA de la fuente `p` tras pagar un símbolo con
        `col` ("*" = cualquiera; "RW" = rojo o blanco)."""
        if getattr(p.card, "mana_any_combo", False):
            return "*"
        b = self._land_any_bonus(p)
        if b:
            nat = "".join(k for k in (self.produced(p, _no_any=True) or {}))
            if col in nat:
                return "*" if b >= amt - 1 else col
            return nat or "*"                # el extra pagó el símbolo: queda el maná propio de la tierra
        return col

    def _land_any_bonus(self, p) -> int:
        """Maná extra 'of any color' al girar la tierra `p` (Regal Behemoth)."""
        if not p.card.is_land() or getattr(p, "game", None) is None:
            return 0
        return sum((src.card.your_land_bonus_any_fn(p.game, src) or 0) for src in self.battlefield
                   if getattr(src.card, "your_land_bonus_any_fn", None) is not None and not src.abilities_off())

    def _assign_plain(self, cost, sources):
        _sa = self.__dict__.get("_spend_any")
        if _sa and cost is not None and cost.pips:
            # "spend <color> mana as though it were mana of any color": ese color paga cualquier símbolo de color
            cost = Cost(cost.generic, tuple(
                "/".join(dict.fromkeys(list(pip_colors(pp)) + list(_sa))) if pip_colors(pp) else pp
                for pp in cost.pips))
        plan = self._assign_greedy(cost, sources)
        if plan is None and cost.pips:
            plan = self._assign_search(cost, sources)
        # "Add X mana" con X a elección (Hazel: girar X fichas; quitar X contadores): el
        # menor X que alcanza, no siempre el máximo
        for perm, _col, amt in list(plan or ()):
            if not getattr(perm.card, "mana_x_var", False) or (amt or 1) <= 1:
                continue
            for k in range(1, amt):
                src2 = [(q, ({c: min(v, k) for c, v in o.items()} if q is perm else o)) for q, o in sources]
                p2 = self._assign_greedy(cost, src2)
                if p2 is None and cost.pips:
                    p2 = self._assign_search(cost, src2)
                if p2 is not None:
                    plan, sources = p2, src2
                    break
        return plan

    @staticmethod
    def _pip_pay(pip, opts):
        """Color con el que la fuente `opts` paga `pip` (None si no puede). Híbrido
        {R/G}: cualquiera de sus colores (el que más produzca)."""
        if pip in opts:
            return pip
        if "/" in str(pip):
            cs = [c for c in pip_colors(pip) if c in opts]
            if cs:
                return max(cs, key=lambda c: opts[c])
        return None

    @staticmethod
    def _generic_plan(cost, sources, used, surplus):
        """Completa el genérico con las fuentes no usadas (las que más producen
        primero). Devuelve la parte del plan o None si no alcanza."""
        need = cost.generic - surplus
        plan = []
        if need <= 0:
            return plan
        rest = sorted((i for i in range(len(sources)) if i not in used),
                      key=lambda i: -max(sources[i][1].values()))
        for i in rest:
            if need <= 0:
                break
            p, opts = sources[i]
            _pc = getattr(p.card, "pain_colors", None) or ()
            color = max(opts, key=lambda k: (opts[k], k not in _pc))     # genérico: sin dolor si se puede
            plan.append((p, color, opts[color]))
            need -= opts[color]
        return plan if need <= 0 else None

    def _assign_search(self, cost, sources, max_nodes=3000):
        """Vuelta atrás sobre los pips (el más restringido primero)."""
        cands = {}
        for pip in set(cost.pips):
            cands[pip] = sorted((i for i, (_p, o) in enumerate(sources) if self._pip_pay(pip, o)),
                                key=lambda i: (len(sources[i][1]), max(sources[i][1].values())))
        if any(not cands[pip] for pip in cands):
            return None
        pips = sorted(cost.pips, key=lambda c: len(cands[c]))
        nodes = [0]

        def rec(k, used, surplus, plan):
            if k == len(pips):
                g = self._generic_plan(cost, sources, used, surplus)
                return None if g is None else plan + g
            nodes[0] += 1
            if nodes[0] > max_nodes:
                return None
            pip = pips[k]
            for i in cands[pip]:
                if i in used:
                    continue
                col = self._pip_pay(pip, sources[i][1])
                amt = sources[i][1][col]
                r = rec(k + 1, used | {i}, surplus + amt - 1,
                        plan + [(sources[i][0], col, amt)])
                if r is not None:
                    return r
            return None
        return rec(0, frozenset(), 0, [])

    def _assign_greedy(self, cost, sources):
        """Reparto voraz: cada pip con la fuente MENOS flexible que sirva."""
        used = set()
        plan = []
        generic_pool = 0  # mana sobrante de fuentes usadas para pips

        # 1) simbolos de color: el mas restrictivo primero conceptualmente,
        #    resuelto con la fuente MENOS flexible que sirva.
        # los híbridos (más flexibles) después de los pips de un solo color
        left = {}       # fuente ya usada -> (color, maná que le sobra): Black Lotus paga {R}{R}{R}
        for pip in sorted(cost.pips, key=lambda x: len(pip_colors(x)) if "/" in str(x) else 0):
            _reuse = next((i for i, (col, amt) in left.items()
                           if amt > 0 and (col == "*" or self._pip_pay(pip, {c: amt for c in col}))), None)
            if _reuse is not None:
                col, amt = left[_reuse]
                left[_reuse] = (col, amt - 1)
                generic_pool -= 1
                continue
            best = None
            best_key = None
            for i, (p, opts) in enumerate(sources):
                if i in used or self._pip_pay(pip, opts) is None:
                    continue
                flexibility = (len(opts), max(opts.values()))
                if best is None or flexibility < best_key:
                    best = i
                    best_key = flexibility
            if best is None:
                return None
            p, opts = sources[best]
            used.add(best)
            col = self._pip_pay(pip, opts)
            amt = opts[col]
            plan.append((p, col, amt))
            generic_pool += amt - 1  # 1 paga el pip, el resto va a generico
            if amt > 1:     # "two mana in any combination of colors": lo que sobra es de cualquier color
                left[best] = (self._leftover(p, col, amt), amt - 1)

        # 2) generico: primero el sobrante, luego las fuentes que mas produzcan.
        need = cost.generic - generic_pool
        if need > 0:
            rest = sorted(
                (i for i in range(len(sources)) if i not in used),
                key=lambda i: -max(sources[i][1].values()),
            )
            for i in rest:
                if need <= 0:
                    break
                p, opts = sources[i]
                color = max(opts, key=lambda k: opts[k])
                amt = opts[color]
                plan.append((p, color, amt))
                used.add(i)
                need -= amt
            if need > 0:
                return None
        return plan

    def _channel_room(self) -> int:
        """Channel: 'hasta el fin del turno, podés pagar 1 vida para agregar {C}' cuando
        podrías activar una habilidad de maná. Cuánta vida se puede convertir (sin morir)."""
        ch = getattr(self, "_channel", None)
        if not ch or ch[0].turn != ch[1] or self.__dict__.get("_life_lock"):
            return 0
        return max(0, self.life - 1)

    def _channel_plan(self, cost: Cost, exclude=None):
        """(plan, vida) mínimos: primero con maná; lo genérico que falte, con vida
        (Channel). La vida incluye la de los símbolos phyrexianos."""
        plan, life = self._assign_full(cost, exclude)
        if plan is not None or cost is None:
            return plan, life
        room = min(self._channel_room(), cost.generic)
        for k in range(1, room + 1):
            plan, life = self._assign_full(Cost(cost.generic - k, cost.pips), exclude)
            if plan is not None and self.life > k + life:
                return plan, k + life
        return None, 0

    def can_pay(self, cost: Cost, exclude=None) -> bool:
        if cost is None:
            return True
        return self._channel_plan(self._pool_reduced(cost), exclude)[0] is not None

    def _pool_reduced(self, cost: Cost) -> Cost:
        """Lo que queda del coste después de usar el maná flotante (por color)."""
        return self._pool_alloc(cost)[0]

    def _float_surplus(self, plan, cost, life_paid):
        """106.4: lo que las fuentes giradas produjeron de más queda en la reserva
        (Sol Ring para un coste {1} deja {C} flotando). Solo cuando el reparto es
        inequívoco (sin símbolos alternativos ni vida pagada). Lo que sobra "de
        cualquier color" lo elige el bot (choose_mana_colors) o el humano (Game.add_mana_any)."""
        if not plan or cost is None or life_paid or any(
                str(pp).startswith("2/") or str(pp).endswith("/P") for pp in cost.pips):
            return
        anyc = self.__dict__.get("_spend_any") or ()
        made = []
        for perm, col, amt in plan:
            a = max(1, int(amt or 1))
            lo = self._leftover(perm, col, a) if a > 1 else col
            only = getattr(perm.card, "mana_only_for", None)
            made.append([col, only])
            made += [[lo, only] for _ in range(a - 1)]
        if len(made) <= cost.generic + len(cost.pips):
            return

        def _cs(m):
            return "WUBRG" if m[0] == "*" else m[0]
        for pip in sorted(cost.pips, key=lambda x: len(pip_colors(x)) if "/" in str(x) else 0):
            m = next((m for m in made if len(m[0]) == 1 and m[0] != "*" and _unit_pays(pip, m[0], anyc)), None) or \
                next((m for m in made if (len(m[0]) > 1 or m[0] == "*")
                      and any(_unit_pays(pip, c, anyc) for c in _cs(m))), None)
            if m is None:
                return
            made.remove(m)
        made.sort(key=lambda m: (m[0] == "*", len(m[0]) > 1, m[0] != "C"))
        made = made[cost.generic:]
        groups = {}
        for m in made:
            if len(m[0]) == 1 and m[0] != "*":
                self.add_mana(m[0], only=m[1], src="sobrante")
            else:
                groups.setdefault((_cs(m), m[1]), []).append(m)
        g = self.__dict__.get("_game")
        for (allowed, only), ms in groups.items():
            if g is not None and self is getattr(g, "interactive_human", None):
                g.add_mana_any(self, len(ms), allowed=allowed, only=only, src="maná sobrante")
            else:
                for c in self.choose_mana_colors(len(ms), allowed):
                    self.add_mana(c, only=only, src="sobrante")

    def pay(self, cost: Cost, exclude=None) -> bool:
        if cost is None:
            return True
        _residual, _pool_used, _wild = self._pool_alloc3(cost)
        plan, _life_paid = self._channel_plan(_residual, exclude)
        if plan is None:
            return False
        for _u in _pool_used:                  # el maná "*" toma el color con que se gasta
            if id(_u) in _wild:
                _u.color = _wild[id(_u)]
                if isinstance(_u.any_of, list):
                    _u.any_of[:] = [_u.color]  # "any one color": el resto del lote queda de ese color
                    for _o in self.pool:
                        if _o.color == "*" and _o.any_of is _u.any_of:
                            _o.color = _u.color
        self._last_phy_life = _life_paid
        if _life_paid:
            # Channel (1 vida por {C}) y maná phyrexiano (2 vida por símbolo)
            self.life -= _life_paid
            _gl = next((getattr(p_, "game", None) for p_, _c, _a in plan if getattr(p_, "game", None) is not None), None) \
                or (self._channel[0] if getattr(self, "_channel", None) else None)
            if _gl is not None:
                _gl.log(f"{self.name} paga {_life_paid} de vida como parte del coste de maná")
        _sac_after = []
        for perm, _color, _amt in plan:
            if not getattr(perm.card, "mana_no_tap", False):     # Wall of Roots: no se gira
                perm.tapped = True
            _me = getattr(perm.card, "mana_energy", 0)
            if _me:
                self.energy = max(0, getattr(self, "energy", 0) - _me)    # "{T}, Pay {E}: Add …"
            if getattr(perm.card, "sac_on_mana", False) or perm._aura_treasure():
                _sac_after.append(perm)
        for perm, _color, _amt in plan:          # "{T}, Tap an untapped creature you control: Add …"
            if getattr(perm.card, "mana_tap_other", False):
                _ot = sorted([x for x in self.battlefield if x.is_creature() and not x.tapped and x is not perm],
                             key=lambda x: (not x.summoning_sick, x.power))
                if _ot:
                    _ot[0].tapped = True
            _omt = getattr(perm.card, "on_mana_tap", None)    # coste extra de la habilidad de maná
            if _omt is not None and getattr(perm, "game", None) is not None:
                _omt(perm.game, perm)
        self._last_plan_colors = [c for _p, c, a in plan for _ in range(max(1, a or 1))] + \
            [u.color for u in _pool_used]
        self._last_plan_perms = [_p for _p, c, a in plan]
        self._last_plan_treasure = any(getattr(_p, "is_token", False) and _p.has_subtype("treasure")
                                       for _p, _c, _a in plan)
        self._last_plan_art = sum(max(1, a or 1) for _p, c, a in plan if "artifact" in _p.card.types)
        _gx = next((getattr(p, "game", None) for p, _c, _a in plan if getattr(p, "game", None) is not None), None)
        if _gx is not None:
            if getattr(self, "_spent_turn", None) != _gx.turn:
                self._spent_turn, self._spent_amt = _gx.turn, 0
            _b4 = self._spent_amt
            self._spent_amt += cost.cmc
            for _th in (4, 6, 8):
                if _b4 < _th <= self._spent_amt:
                    for _w in self.battlefield:
                        if f"expend{_th}" in (_w.card.triggers or {}):
                            _gx._push_self_trigger(_w, f"expend{_th}", f"expend {_th}")
        g = next((getattr(p, "game", None) for p, _c, _a in plan if getattr(p, "game", None) is not None), None)
        if g is not None and plan:
            # girar por maná también es "becomes tapped" (Psychic Venom, Overgrowth…)
            _ench = getattr(g, "_any_tap_watch", False) or any("ench_becomes_tapped" in (pm.card.triggers or {})
                                                                for pl in g.players for pm in pl.battlefield)
            _seen = set()
            for perm, _color, _amt in plan:
                if id(perm) in _seen:
                    continue
                _seen.add(id(perm))
                if getattr(perm.card, "solar_array", False):
                    self._solar_turn = g.turn      # Solar Array: el próximo artefacto gana sunburst
                if getattr(perm.card, "mana_tap_charge", False) and perm in perm.controller.battlefield:
                    g.add_counters(perm, "charge", 1)   # Empowered Autogenerator (el X ya lo contó)
            if any("tapped_for_mana" in (x.card.triggers or {}) for pl in g.players for x in pl.battlefield):
                for perm in {id(x): x for x, _c, _a in plan}.values():
                    if "artifact" in perm.card.types or perm.card.is_land():
                        # "whenever an opponent taps an artifact for mana" (Treasure Nabber)
                        g.emit("tapped_for_mana", player=self, perm=perm)
            _ally = any("ally_becomes_tapped" in (pm.card.triggers or {}) for pm in self.battlefield)
            _watch = [x for q in g.players for x in q.battlefield
                      if getattr(x.card, "on_land_mana", None) is not None and not x.abilities_off()]
            for perm in {id(pp): pp for pp, _c, _a in plan}.values():
                _tm = getattr(perm.card, "on_tapped_for_mana", None)   # "whenever you tap this creature for mana"
                if _tm is not None and not perm.abilities_off():
                    _tm(g, perm)
                if perm.card.is_land():                                # "whenever a player taps a land for mana"
                    for _w in _watch:
                        _w.card.on_land_mana(g, _w, perm, self)
            for perm, _color, _amt in plan:
                _mtf = getattr(perm.card, "mana_tap_fx", None)
                if _mtf is not None and perm in perm.controller.battlefield:
                    _mtf(g, perm, _color, _amt)         # coste extra de la habilidad de maná (quitar contadores…)
            for perm, _color, _amt in plan:
                if _color in (getattr(perm.card, "pain_colors", None) or ()):
                    g.deal_damage(perm, self, 1)        # painland / Talismán: "deals 1 damage to you"
                if perm.card.is_land():                 # "then that land deals 1 damage to that player"
                    for _pl in g.players:
                        for _src in _pl.battlefield:
                            _ltp = getattr(_src.card, "land_tap_pain", None)
                            if _ltp is not None and not _src.abilities_off() and _ltp(_src, perm):
                                g.deal_damage(perm, self, 1)
                if _ench or _ally or "becomes_tapped" in (perm.card.triggers or {}):
                    g._push_self_trigger(perm, "becomes_tapped", "se gira")
                if "mana_tapped" in (perm.card.triggers or {}):      # "whenever you tap ~ for mana"
                    g._push_self_trigger(perm, "mana_tapped", "se gira por maná")
                _mcf = getattr(perm.card, "mana_cost_fx", None)
                if _mcf is not None:                 # costes extra de la habilidad de maná
                    _mcf(g, perm, _amt)
        for _u in _pool_used:                  # el maná flotante gastado sale de la reserva
            if _u in self.pool:
                self.pool.remove(_u)
        self._float_surplus(plan, _residual, _life_paid)
        for perm in _sac_after:                 # Treasure / Black Lotus / Etherium Cell: se sacrifican al dar maná
            _gs = getattr(perm, "game", None)
            if _gs is not None and perm in self.battlefield:
                _gs.to_graveyard(perm, "sacrificada por maná")
        return True


# --------------------------------------------------------------------------- #
# Stack
# --------------------------------------------------------------------------- #

class StackObject:
    def __init__(self, controller, resolve, source=None, targets=None, label="",
                 chosen_modes=None, kind="spell", perm=None, is_copy_ability=False):
        self.controller = controller
        self.resolve = resolve          # (game) -> None
        self.source = source
        self.targets = targets or []
        self.label = label
        self.chosen_modes = list(chosen_modes) if chosen_modes else None
        # kind: "spell" | "ability" | "trigger" — para responder/copiar habilidades.
        # Disparos apilados sin kind explícito (attacks:, creature_enters:, cdmg:…)
        # son habilidades disparadas, no hechizos.
        if kind == "spell" and label and not label.startswith(("spell:", "copy:", "cipher")):
            kind = "trigger"
        self.kind = kind
        if kind == "spell" and source is not None and hasattr(source, "types"):
            _zstamp((source,), "stack")  # el hechizo está en la pila (origen de un exilio posterior)
        self.perm = perm                # permanente fuente si es una habilidad activada
        self.is_copy_ability = is_copy_ability  # la propia habilidad de copia (no copiable)
        self.copied = False             # ya fue copiada (evita copiarla de nuevo)


# --------------------------------------------------------------------------- #
# Game
# --------------------------------------------------------------------------- #

class Game:
    SELF_SCOPED = {"upkeep", "end_step", "draw", "landfall", "cast", "begin_combat",
                   "gain_life", "token_created", "cards_exiled", "main2", "scry", "surveil",
                   "ring_tempts", "you_attack", "main1", "discarded", "crime",
                   "dungeon_completed", "ventured", "land_played",
                   "energy_gained", "investigated", "land_from_exile"}
    # descripción amigable de cada evento, para el resumen de habilidades
    EVENT_KIND = {
        "etb": "cuando algo entra al campo", "landfall": "al jugar una tierra",
        "attacks": "al atacar", "death": "cuando muere una criatura",
        "to_graveyard": "cuando algo va al cementerio",
        "leaves_graveyard": "cuando algo deja el cementerio",
        "upkeep": "en tu mantenimiento", "end_step": "al final del turno",
        "each_upkeep": "en cada mantenimiento", "each_end_step": "al final de cada turno",
        "cast": "cuando lanzás un hechizo", "draw": "al robar",
        "begin_combat": "al empezar el combate",
        "any_blocks": "cuando una criatura bloquea", "any_cast": "cuando alguien lanza un hechizo",
        "any_discarded": "cuando alguien descarta", "any_gain_life": "cuando alguien gana vida",
        "become_monarch": "al volverse monarca", "cards_exiled": "cuando se exilian cartas",
        "crime": "al cometer un crimen", "cycled": "al ciclar", "damage": "al hacer daño",
        "damage_prevented": "al prevenirse daño", "discarded": "al descartar",
        "each_combat": "al empezar cada combate", "gain_life": "al ganar vida", "leave": "al dejar el campo",
        "loyalty_act": "al activar lealtad", "main1": "en tu fase principal", "main2": "en tu segunda fase principal",
        "opp_cast": "cuando un rival lanza un hechizo", "opp_crime": "cuando un rival comete un crimen",
        "opp_discarded": "cuando un rival descarta", "opp_draw": "cuando un rival roba",
        "other_leaves": "cuando otro permanente deja el campo", "perm_leaves": "cuando un permanente deja el campo",
        "ring_tempts": "cuando el Anillo te tienta", "sacrificed": "al sacrificar",
        "turned_face_up": "al darse vuelta", "you_attack": "cuando atacás", "creature_attacks": "cuando una criatura tuya ataca",
        "any_creature_attacks": "cuando una criatura ataca", "player_attacks": "cuando un jugador ataca",
        "becomes_tapped": "al girarse", "token_created": "al crear fichas", "scry": "al adivinar", "surveil": "al vigilar",
        "attacks_you": "cuando te atacan", "attacks_alone": "al atacar sola",
    }

    def __init__(self, players: list, seed: int = 0, max_turns: int = 60,
                 log: bool = False, mulligan: bool = False, trace: bool = False):
        self.players = players
        for _p in players:
            _p.__dict__["_game"] = self
        self._any_phoenix = any(getattr(c, "phoenix_return", False) for _p in players
                                for c in list(getattr(_p, "deck_template", None) or []) + list(_p.commanders))
        self.rng = random.Random(seed)
        self.max_turns = max_turns
        self.log_enabled = log
        self.log_lines: list = []
        self.turn = 0
        # turnos JUGADOS (los asientos de jugadores eliminados no cuentan): el tope
        # max_turns se aplica sobre esto. Antes contaba `turn`, que avanza también
        # por los asientos muertos: con 2 de 4 eliminados los vivos jugaban la mitad
        # de turnos y los empates se inflaban.
        self.turns_played = 0
        self.active_index = 0
        self.stack: list = []
        self._in_priority = False    # evita recursion al lanzar en respuesta
        self.trace_enabled = trace   # graba snapshots del estado (replay visual)
        self.trace: list = []
        # registro de habilidades que se activaron (para el resumen de la partida):
        # {turn, controller, card, kind}. No crea pasos en la traza.
        self.ability_events: list = []
        self.table_events: list = []    # jugadas estructuradas para la mesa de la UI (lanzar, tierra, habilidad, ataque)
        self._tev_seq = 0
        # salidas del campo (para avisar/animar en la UI): {seq, turn, uid, name,
        # player, kind (destroyed|died|sacrificed|exiled|bounced|library), source}
        self.departures: list = []
        self._dep_seq = 0
        self._dep_snap = 0
        # nombre de la carta cuyo efecto se está resolviendo ahora (ETB, disparo o
        # hechizo en la pila): se usa para ATRIBUIR en el registro quién causó una
        # pérdida de vida / daño ("cada rival pierde 2 [Fuente]").
        self._fx_source = None
        # controlador del objeto que se está resolviendo: el daño de un hechizo
        # (deal_damage con fuente None) cuenta como fuente de ese jugador para los
        # dobladores "de fuentes que controlás" (Torbran, Fiery Emancipation)
        self._fx_controller = None
        # profundidad de efectos INLINE re-entrantes (ETB/muerte que disparan ETB/
        # muerte...). Corta bucles patológicos de una carta mal modelada antes de que
        # revienten la pila de Python ("maximum recursion depth exceeded").
        self._fx_depth = 0
        self._fx_max_depth = 60
        # decisión pendiente del humano (juego interactivo): el motor pausa un
        # efecto que requiere elegir (revelar, etc.) hasta resolve_choice().
        self.interactive_human = None
        self.pending_choice = None
        # cola de decisiones del humano diferidas (forzadas durante el turno de un
        # bot, donde no se puede pausar la pila): thunks que arman pending_choice.
        self.choice_queue: list = []
        # control temporal (Threaten): permanentes a devolver al fin del turno
        self.control_returns: list = []
        # turnos extra pendientes (para el mismo jugador)
        self.extra_turns: list = []
        self.extra_combats = 0     # fases de combate adicionales este turno (Aggravated Assault…)
        self.day_night = None      # None / "day" / "night" (daybound/nightbound)
        self.spell_x = 0            # X elegido del último hechizo con {X} lanzado
        self.spells_this_turn = 0   # hechizos lanzados este turno (storm)
        self.damaged_players: set = set()   # jugadores dañados este turno (bloodthirst)
        self.suspended: list = []   # cartas suspendidas: {card, player, n}
        # cartas "sustitutas" en juego: criaturas boca abajo (morph, disguise,
        # manifest, cloak) y criaturas lanzadas con bestow como Aura. Cada una
        # guarda la carta real en `_real`; si sale del campo vuelve la real.
        self._proxies: list = []
        self.rebound: list = []          # (jugador, carta) a relanzar en su mantenimiento
        # disparos TEMPORALES de habilidades de lealtad / hechizos ("until end of turn,
        # whenever …", "until your next turn, whenever …"): dict(event, fn, owner, until)
        self.temp_triggers: list = []
        self.epic: list = []             # (jugador, carta) épicas: se copian en su mantenimiento
        self.paradigm: list = []         # (jugador, carta) paradigma: copia gratis por turno
        self.phased: list = []           # (permanente, controlador) fuera de fase
        self.warp_eot: list = []         # (jugador, carta) lanzadas por warp este turno
        self.dash_return: list = [] # criaturas jugadas por dash a devolver al fin de turno
        self.blitz_sac: list = []   # criaturas jugadas por blitz a sacrificar al fin de turno
        self.delayed_end: list = []  # fn(game): "at the beginning of the next end step"
        self.pact_due: list = []     # (jugador, Cost): pactos a pagar en su próximo mantenimiento
        self.no_prevention_turn = False   # "el daño no se puede prevenir este turno"
        self.no_block_turn = False        # "las criaturas no pueden bloquear este turno"
        # última habilidad activada resuelta (para copiarla: Strionic Resonator):
        # (perm, ability_dict, targets)
        self.last_activated = None
        # última habilidad COPIABLE (activada O disparada) para Strionic Resonator:
        # {"source": card, "perm": perm, "label": str, "run": callable(game)}
        self.last_ability = None
        for p in players:
            p.setup(self.rng)
            if getattr(getattr(p, "policy", None), "level", None) == "experto":
                self._experto_bonus(p)
        if mulligan:
            for p in players:
                self._mulligan(p)
        if self.trace_enabled:
            self._snapshot("inicio de la partida")

    def _experto_bonus(self, p: "Player"):
        """Nivel EXPERTO: ventajas de recursos explícitas (además de jugar como Avanzado):
        mano inicial "ideal" (re-baraja gratis hasta tener 3-4 tierras), una carta más y
        vida extra. Los valores salen de `policy.tune` (exp_cards, exp_life)."""
        tune = getattr(p.policy, "tune", {}) or {}
        for _ in range(int(tune.get("exp_redraws", 4))):
            lands = sum(1 for c in p.hand if c.is_land())
            if 3 <= lands <= 4:
                break
            p.library.extend(p.hand)
            p.hand = []
            self.rng.shuffle(p.library)
            for _ in range(7):
                if p.library:
                    p.hand.append(p.library.pop())
        for _ in range(int(tune.get("exp_cards", 1))):
            if p.library:
                p.hand.append(p.library.pop())
        p.life += int(tune.get("exp_life", 10))
        p.experto = True

    # -- mulligan (regla de Londres, P2.5) -------------------------------- #
    def _mulligan(self, p: "Player", max_mulls: int = 3):
        mulls = 0
        while (mulls < max_mulls and p.policy is not None
               and hasattr(p.policy, "should_mulligan")
               and p.policy.should_mulligan(p.hand, p)):
            p.library.extend(p.hand)
            p.hand = []
            self.rng.shuffle(p.library)
            for _ in range(7):
                if p.library:
                    p.hand.append(p.library.pop())
            mulls += 1
        # Londres: por cada mulligan, poner una carta al fondo
        for _ in range(mulls):
            if not p.hand:
                break
            card = self._bottom_choice(p)
            p.hand.remove(card)
            p.library.insert(0, card)   # el fondo (pop() saca del final = tope)
        if mulls:
            self.log(f"{p.name} hizo {mulls} mulligan(s)")

    def _bottom_choice(self, p: "Player"):
        lands = [c for c in p.hand if c.is_land()]
        if len(lands) > 3:
            return lands[0]
        nonlands = [c for c in p.hand if not c.is_land()]
        if nonlands:
            return max(nonlands, key=lambda c: c.cost.cmc if c.cost else 0)
        return p.hand[0]

    # -- registro de habilidades activadas (resumen) ---------------------- #
    def table_event(self, kind: str, player=None, card=None, targets=None, text=None, **extra):
        """Jugada para mostrar en el centro de la mesa (la UI anima la última)."""
        def _tn(t):
            if hasattr(t, "battlefield"):
                return {"name": t.name, "player": True}
            nm = getattr(t, "name", None) or getattr(getattr(t, "source", None), "name", None)
            ctl = getattr(getattr(t, "controller", None), "name", None)
            return {"name": nm or "?", "owner": ctl}
        self._tev_seq += 1
        ev = {"seq": self._tev_seq, "turn": self.turn, "kind": kind,
              "player": getattr(player, "name", player),
              "card": getattr(card, "name", card) if card is not None else None,
              "targets": [_tn(t) for t in (targets or [])][:4], "text": text}
        ev.update(extra)
        self.table_events.append(ev)
        if len(self.table_events) > 200:
            del self.table_events[:-120]

    def note_ability(self, card, kind: str, controller=None):
        """Anota que se activó una habilidad de `card` (kind = descripción corta
        del disparo: 'entra al campo', 'al morir una criatura', 'lealtad +1'...)."""
        name = getattr(card, "name", None)
        if not name:
            return
        who = getattr(controller, "name", None)
        if kind and re.fullmatch(r"[a-z0-9_]+", kind):
            kind = self.EVENT_KIND.get(kind) or ("disparo: " + kind.replace("_", " "))   # nada de claves internas
        self.table_event("ability", who, name, text=kind)
        self.ability_events.append({
            "turn": self.turn, "controller": who, "card": name, "kind": kind,
        })

    def flash_granted(self, card) -> bool:
        """'You may cast creature/sorcery spells as though they had flash' del dueño
        de la mano donde está `card`."""
        _fif = getattr(card, "flash_if", None)       # "as though it had flash if it targets a commander"
        if _fif is not None:
            for pl in self.players:
                if card in pl.hand and _fif(self, pl):
                    return True
        _ftp = getattr(card, "flash_tap", None)      # "as though it had flash by tapping N untapped …"
        if _ftp is not None:
            for pl in self.players:
                if card in pl.hand and len([pm for pm in pl.battlefield if not pm.tapped and _ftp[1](pm)]) >= _ftp[0]:
                    return True
        for pl in self.players:
            if card in pl.hand:
                _fg = pl.__dict__.get("_flash_grant")
                if _fg and (card.types & _fg):
                    return True              # Teferi / Arlinn: "until your next turn … as though they had flash"
                for pm in pl.battlefield:
                    k = getattr(pm.card, "grant_flash", None)
                    if callable(k):              # condicional: (game, src, player, card) o (card) -> bool
                        if not pm.abilities_off():
                            _co = getattr(k, "__code__", None)
                            _req = (_co.co_argcount - len(k.__defaults__ or ())) if _co is not None else 4
                            if (k(self, pm, pl, card) if _req >= 4 else k(card)):
                                return True
                        continue
                    if k and not pm.abilities_off() and (k == "all" or k in card.types):
                        return True
                if any(getattr(pm.card, "global_flash", False) and not pm.abilities_off()
                       for q in self.players for pm in q.battlefield):
                    return True              # "any player may cast spells as though they had flash"
        return False

    def try_regenerate(self, perm) -> bool:
        """Regeneración: si tiene un escudo (o 'if it would be destroyed,
        regenerate it'), en vez de destruirse se gira, sale del combate y se le
        quita el daño."""
        _src = getattr(self, "_resolving_card", None) or getattr(getattr(self, "_trigger_source", None), "card", None)
        if getattr(self, "_no_regen_fx", False) or getattr(_src, "no_regen_fx", False) \
                or getattr(perm, "_no_regen_turn", None) == self.turn:
            return False                 # "can't be regenerated"
        auto = getattr(perm.card, "auto_regen", False) and not perm.abilities_off()
        if not auto and getattr(perm, "regen_shields", 0) <= 0:
            return False
        if not auto:
            perm.regen_shields -= 1
        perm.tapped = True
        perm.damage = 0
        perm.attacking = None
        for other in list(getattr(perm, "blocking", []) or []):
            if perm in getattr(other, "blocked_by", []):
                other.blocked_by.remove(perm)
        perm.blocking = []
        self.log(f"{perm.name} se regenera")
        return True

    def apply_riot(self, perm):
        """Riot: entra con prisa O con un contador +1/+1. En el turno de su
        controlador conviene la prisa (puede atacar ya); si no, el contador."""
        if getattr(perm, "_riot_done", False):
            return
        perm._riot_done = True
        ctrl = perm.controller
        mine = bool(self.players) and self.players[self.active_index] is ctrl
        if mine and not perm.has("defender") and perm.summoning_sick and perm.power >= 1:
            perm.perma_keywords.add("haste")
            self.log(f"Motín (riot): {perm.name} entra con prisa")
        else:
            self.add_counters(perm, "+1/+1", 1)
            self.log(f"Motín (riot): {perm.name} entra con un +1/+1")

    def note_departure(self, perm, kind: str):
        """Registra que `perm` dejó el campo (kind: destroyed/died/sacrificed/
        exiled/bounced/library) y quién lo causó, para la UI."""
        self._dep_seq += 1
        perm.controller.left_turn = self.turn   # revolt: cualquier salida del campo (rebote incluido)
        self.departures.append({
            "seq": self._dep_seq, "turn": self.turn, "uid": perm.uid, "name": perm.name,
            "player": perm.controller.name, "kind": kind,
            "source": (lambda s: s if s and s != perm.name else None)(
                self._fx_source or getattr(getattr(self, "_resolving_card", None), "name", None)),
            "creature": perm.is_creature(), "token": perm.is_token,
        })
        if len(self.departures) > 80:
            del self.departures[:-60]
        # "whenever ~ or another creature you control leaves the battlefield" (Vela, Twilight Drover)
        if any((x.card.triggers or {}).get("perm_leaves") for pl in self.players for x in pl.battlefield):
            self.emit("perm_leaves", player=perm.controller, perm=perm)
        if getattr(perm.card, "leaves_self_too", False):      # "whenever Vela OR another … leaves"
            _lc = (perm.card.triggers or {}).get("perm_leaves")
            if _lc:
                self.stack.append(StackObject(
                    perm.controller, (lambda g, _cb=_lc, _p=perm: g._run_trigger(_cb, _p, {"subject": _p})),
                    source=perm, label=f"perm_leaves:{perm.name}"))

    def _departures_since_snapshot(self):
        out = [d for d in self.departures if d["seq"] > self._dep_snap]
        self._dep_snap = self._dep_seq
        return out

    def src_tag(self) -> str:
        """Sufijo con la carta-fuente del efecto en curso, para atribuir en el
        registro quién causó una pérdida de vida o daño. Vacío si no se conoce."""
        s = getattr(self, "_fx_source", None)
        return f" [{s}]" if s else ""

    def _run_fx(self, label, fn, src=None):
        """Corre un efecto INLINE (ETB / muerte / al dejar el campo) con tope de
        re-entrancia. Si una carta mal modelada se auto-dispara en cadena, corta el
        bucle y sigue, en vez de reventar la pila de Python (RecursionError).
        `src`: carta dueña del efecto (las decisiones que abra se atribuyen a ella)."""
        if self._fx_depth >= self._fx_max_depth:
            self.log(f"aviso: se cortó una cadena de efectos ({label}) por posible bucle")
            return None
        self._fx_depth += 1
        prev_card = getattr(self, "_fx_card", None)
        if src is not None:
            self._fx_card = getattr(src, "card", src)
        prev_ro = self.__dict__.get("_resolving_obj")
        if label.startswith(("ETB", "on_death", "on_leave")):
            # disparo de entrada / muerte / salida resuelto en línea: es su propia habilidad
            # (sus objetivos se anuncian contra ella, ver announce_target)
            self._resolving_obj = StackObject(None, (lambda g: None), source=src,
                                              label=f"trigger:{label}", kind="trigger")
        try:
            return fn()
        finally:
            self._fx_depth -= 1
            self._fx_card = prev_card
            self._resolving_obj = prev_ro

    # -- logging ---------------------------------------------------------- #
    def log(self, msg: str):
        line = f"T{self.turn} {msg}"
        self.log_lines.append(line)
        if self.log_enabled:
            print(line)
        if self.trace_enabled:
            self._snapshot(msg)

    # -- traza para replay visual (Fase 1) -------------------------------- #
    def _snapshot(self, label: str):
        """Guarda un estado serializable de la mesa en el momento de `label`.
        Se dispara desde log(): cada linea de relato queda emparejada con el
        tablero resultante, listo para reproducir paso a paso."""
        self.trace.append({
            "turn": self.turn,
            "active": self.active_index,
            "label": label,
            "stack": [getattr(o.source, "name", "?") for o in self.stack],
            "gone": self._departures_since_snapshot(),
            "players": [self._player_state(p) for p in self.players],
        })

    def _perm_state(self, pm: "Permanent") -> dict:
        creature = pm.is_creature()
        pw = pm.is_planeswalker()
        loy_abils = []
        if pw:
            _la, texts = pm.loyalty_abils()
            for i, (cost, _eff) in enumerate(_la):
                loy_abils.append({"i": i, "cost": "-X" if getattr(cost, "is_x", False) else cost,
                                  "text": texts[i] if i < len(texts) else ""})
        return {
            "uid": pm.uid,
            "name": pm.name,
            "tapped": pm.tapped,
            "power": pm.power if creature else None,
            "toughness": pm.toughness if creature else None,
            "damage": pm.damage,
            "counters": {k: v for k, v in pm.counters.items() if v},
            "is_land": pm.card.is_land(),
            "is_creature": creature,
            "is_planeswalker": pw,
            "loyalty": pm.counters.get("loyalty", 0) if pw else None,
            "loyalty_abilities": loy_abils,
            "activated": pm.activated_this_turn,
            "is_token": pm.is_token,
            "attacking": bool(pm.attacking),
            "sick": pm.summoning_sick,
            "keywords": sorted(pm.keywords),
            "types": sorted(pm.card.types),
            "subtypes": sorted(set(pm.card.subtypes) | pm.added_subtypes),
            "abilities": _carddesc.describe(pm.card),
            # equipo/aura anexado: a qué permanente (la UI lo agrupa con su huésped)
            "attached_to": (pm.enchanting.uid if isinstance(getattr(pm, "enchanting", None), Permanent)
                            and pm.enchanting in pm.enchanting.controller.battlefield else None),
            "attached_name": (pm.enchanting.name if isinstance(getattr(pm, "enchanting", None), Permanent)
                              and pm.enchanting in pm.enchanting.controller.battlefield else None),
            "sector": getattr(pm, "_sector", None) if pm.is_creature() else None,
            # prepared: el hechizo que la criatura puede copiar y si está preparada ahora
            "prepared": (dict(pm.card.prepared_spell, ready=bool(getattr(pm, "_prepared", False)))
                         if getattr(pm.card, "prepared_spell", None) else None),
            # station: carga actual, próximo umbral y en cuál pasa a ser criatura (la UI lo muestra)
            "station": ({"charge": pm.counters.get("charge", 0),
                         "tiers": list(getattr(pm.card, "station_tiers", ()) or ()),
                         "creature_at": getattr(pm.card, "station_creature_at", 0) or None,
                         "next": next((t for t in (getattr(pm.card, "station_tiers", ()) or ())
                                       if t > pm.counters.get("charge", 0)), None)}
                        if getattr(pm.card, "station_max", 0) else None),
        }

    def _cmdr_state(self, p: "Player", i: int, c) -> dict:
        """Dónde está cada comandante (zona de mando, en juego, cementerio, exilio, mano, pila…) y su impuesto."""
        def _is(x):
            return x is c or getattr(x, "_real", None) is c
        zone = "unknown"
        if any(_is(x) for x in p.command):
            zone = "command"
        elif any(_is(pm.card) for pl in self.players for pm in pl.battlefield):
            zone = "battlefield"
        elif any(_is(getattr(o, "source", None)) for o in self.stack):
            zone = "stack"
        elif any(_is(x) for x in p.graveyard):
            zone = "graveyard"
        elif any(_is(x) for x in p.exile):
            zone = "exile"
        elif any(_is(x) for x in p.hand):
            zone = "hand"
        elif any(_is(x) for x in p.library):
            zone = "library"
        tax = p.cmdr_taxes[i] if i < len(p.cmdr_taxes) else 0
        return {"name": c.name, "zone": zone, "cost": _cost_txt(c.cost) if c.cost is not None else "",
                "tax": tax, "power": c.power if c.is_creature() else None,
                "toughness": c.toughness if c.is_creature() else None}

    def _player_state(self, p: "Player") -> dict:
        return {
            "name": p.name,
            "life": p.life,
            "lost": p.lost,
            "hand": len(p.hand),
            "library": len(p.library),
            "commander": [c.name for c in p.command],
            "cmdr_tax": p.cmdr_tax,
            "cmdr_damage": dict(p.cmdr_damage),   # daño de comandante RECIBIDO
            "poison": p.poison,
            "experience": getattr(p, "experience", 0),   # contadores de experiencia (Ezuri…)
            "energy": getattr(p, "energy", 0),            # contadores de energía
            "graveyard": [c.name for c in p.graveyard],
            "exile": [c.name for c in p.exile],
            "commanders": [self._cmdr_state(p, i, c) for i, c in enumerate(p.commanders)],
            # emblemas en la zona de mando (texto completo para la UI)
            "emblems": [{"name": e.name, "text": getattr(e.card, "emblem_text", "") or ""}
                        for e in (getattr(p, "emblems", ()) or ())],
            "battlefield": [self._perm_state(pm) for pm in p.battlefield],
            **({"revealed": [c.name for c in p.hand]} if self._hand_revealed(p) else {}),
        }

    _LIFE_KEYS = ("opp_loses_life", "player_loses_life", "you_lose_life")

    def _on_life_lost(self, p: "Player", n: int):
        """Encola los disparos por pérdida de vida (con amount = n)."""
        if getattr(p, "life_lost_turn", None) != self.turn:
            p.life_lost_amt = 0
        p.life_lost_turn = self.turn
        p.life_lost_amt = getattr(p, "life_lost_amt", 0) + n
        for pl in self.players:
            if pl.lost:
                continue
            for pm in pl.battlefield:
                trs = pm.card.triggers or {}
                for key in self._LIFE_KEYS:
                    cb = trs.get(key)
                    if cb is None or pm.abilities_off():
                        continue
                    if (key == "opp_loses_life" and pl is p) or (key == "you_lose_life" and pl is not p):
                        continue
                    self.stack.append(StackObject(
                        pl, (lambda g, _cb=cb, _pm=pm, _kw={"amount": n, "player": p}:
                             g._run_trigger(_cb, _pm, _kw)),
                        source=pm, label=f"{key}:{pm.name}", kind="trigger", perm=pm))
                    self.note_ability(pm.card, "pierde vida", controller=pl)

    def _hand_revealed(self, p: "Player") -> bool:
        """'Players play with their hands revealed' / 'your opponents play with …'."""
        for pl in self.players:
            for pm in pl.battlefield:
                k = getattr(pm.card, "hands_revealed", None)
                if k and not pm.abilities_off() and (k == "all" or pl is not p):
                    return True
        return False

    # -- helpers de jugadores -------------------------------------------- #
    def alive(self) -> list:
        return [p for p in self.players if not p.lost]

    def ap(self) -> "Player":
        return self.players[self.active_index]

    # Decisión pendiente del humano. Si un efecto pide OTRA decisión mientras ya
    # hay una abierta (p. ej. dos "scry" que resuelven seguidos en la pila), la
    # nueva espera en choice_queue en vez de pisar a la primera: antes la primera
    # se perdía junto con las cartas que ya había sacado de la biblioteca.
    @property
    def pending_choice(self):
        return getattr(self, "_pending_choice", None)

    @pending_choice.setter
    def pending_choice(self, value):
        # toda decisión dice DE QUÉ CARTA viene (un disparo de muerte durante una
        # barrida no debe parecer parte del hechizo que se está resolviendo)
        if isinstance(value, dict) and not value.get("card"):
            src = getattr(self, "_fx_card", None)
            nm = getattr(src, "name", None)
            if nm:
                value["card"] = nm
                value.setdefault("card_obj", src)
        if value is not None and getattr(self, "_pending_choice", None) is not None:
            self.choice_queue.append(value)
            return
        self._pending_choice = value

    def commander_owner(self, card):
        """Jugador DUEÑO de `card` si es un comandante (aunque lo controle otro)."""
        for p in self.players:
            if p.is_commander(card):
                return p
        return None

    def cmdr_key(self, owner, card=None) -> str:
        """Clave del daño de comandante: el nombre de ESE comandante (con partners
        cada uno cuenta aparte), y el dueño si otro jugador tiene un comandante con
        el mismo nombre (antes dos Kang sumaban juntos)."""
        name = (card if card is not None else owner.commander_card).name
        if sum(1 for p in self.players for c in p.commanders if c.name == name) > 1:
            return f"{name} ({owner.name})"
        return name

    def opponents(self, p: "Player") -> list:
        return [o for o in self.players if o is not p and not o.lost]

    def all_permanents(self) -> list:
        """Fuentes de efectos continuos: permanentes en juego + emblemas (los
        emblemas no son permanentes, pero sus estáticos aplican igual)."""
        out = []
        for pl in self.players:
            out.extend(pl.battlefield)
            out.extend(getattr(pl, "emblems", ()) or ())
        return out

    def add_temp_trigger(self, event: str, fn, owner, until: str = "eot", label: str = ""):
        """Disparo temporal: `fn(game, **kw)` cada vez que se emite `event`, hasta el
        fin del turno (until='eot') o hasta el próximo turno de `owner` ('next_turn')."""
        self.temp_triggers.append({"event": event, "fn": fn, "owner": owner, "until": until,
                                   "turn": self.turn, "label": label})

    def _expire_temp(self, kind: str, player=None):
        if kind == "eot":
            self.temp_triggers = [e for e in self.temp_triggers if e["until"] != "eot" and not (
                e["until"] == "end_next" and e.get("until_player") is player and e["turn"] < self.turn)]
        else:
            self.temp_triggers = [e for e in self.temp_triggers
                                  if not (e["until"] == "next_turn" and e["owner"] is player)]

    def create_emblem(self, player, text: str, source_name: str = ""):
        """'You get an emblem with "<texto>"': crea el emblema en la zona de mando de
        `player`. Sus habilidades se arman con el mismo parser que las cartas."""
        import cardsdb as _cdb
        nm = f"Emblema de {source_name.split(' // ')[0].split(',')[0]}" if source_name else "Emblema"
        txt = re.sub(r"\bthis emblem\b", nm, text or "", flags=re.I)
        # los efectos estáticos se cablean para tipos de permanente: se lee como
        # encantamiento y después se le quita el tipo (no es un permanente)
        card = _cdb.build_card_from_data({"name": nm, "type_line": "Enchantment — Emblem",
                                          "oracle_text": txt, "mana_cost": ""})
        card.types = {"emblem"}
        card.subtypes = set()
        card.emblem_text = text
        perm = Permanent(card, player)
        perm.game = self
        perm.summoning_sick = False
        player.emblems.append(perm)
        self.log(f"{player.name} obtiene un emblema: «{text}»")
        self.table_event("ability", player.name, source_name or nm, text=f"emblema: {text}")
        return perm

    def mode_pick_for(self, player, card) -> int:
        """Cuántos modos puede elegir `player` para `card` ("if you control a commander as
        you cast this spell, you may choose both instead")."""
        n = max(1, getattr(card, "mode_pick", 1) or 1)
        if getattr(card, "mode_pick_cmdr", False) and any(player.is_commander(pm.card) for pm in player.battlefield):
            n = max(n, len(getattr(card, "modes", ()) or ()))
        return n

    def may(self, ctrl: "Player", prompt: str, on_yes) -> None:
        """Decisión OPCIONAL ('podés hacer X'). El humano elige sí/no vía
        pending_choice; los bots auto-aceptan (heurística: suele convenir).
        `on_yes(game, ctrl)` corre solo si se acepta."""
        if ctrl is getattr(self, "interactive_human", None):
            self.pending_choice = {
                "kind": "may", "prompt": prompt,
                "options": [{"i": 0, "name": "Sí"}, {"i": 1, "name": "No"}],
                "allow_none": False,
                "_apply": (lambda idx, _f=on_yes, _c=ctrl:
                           _f(self, _c) if idx == 0 else None),
            }
        else:
            on_yes(self, ctrl)

    def grants_keyword(self, perm: "Permanent", kw: str) -> bool:
        """¿Alguna habilidad estática le OTORGA `kw` a `perm`? Hoy cubre las
        estáticas desde el cementerio (Anger/Brawn/Wonder): 'mientras esta carta
        esté en tu cementerio (y controles un <subtipo>), tus criaturas tienen
        <keyword>'."""
        ctrl = perm.controller
        # "<tipo> (you control) have <kw>" (Greater Auramancy, Akroma's Devoted, Aysen Highway…)
        for src in self.all_permanents():
            _gg = getattr(src.card, "grant_gate_charge", 0)
            if _gg and src.counters.get("charge", 0) < _gg:
                continue                 # station: lo que otorga solo vale desde N contadores de carga
            for _gp, _gk, _gs, _go in (getattr(src.card, "kind_grants", None) or ()):
                if kw in _gk and not src.abilities_off() and (_gs == "all" or src.controller is ctrl) \
                        and not (_go and src is perm):
                    try:
                        if _gp(perm):
                            return True
                    except Exception:  # noqa: BLE001
                        pass
        if not perm.is_creature():
            return False
        # auras anexadas a este permanente que otorgan la keyword
        for src in self.all_permanents():
            if src.enchanting is perm and kw in (getattr(src.card, "aura_keywords", None) or set()):
                return True
            if src.enchanting is perm and not src.abilities_off():
                for _aks, _acf in (getattr(src.card, "aura_kw_cond", None) or ()):
                    if kw in _aks and _acf(src):
                        return True      # "as long as this Equipment has N+ counters, equipped … has X"
        # anthems estáticos que dan keyword a las criaturas de su controlador
        for src in self.all_permanents():
            ak = getattr(src.card, "anthem_keywords", None)
            _gg = getattr(src.card, "grant_gate_charge", 0)
            if ak and kw in ak and src.controller is ctrl and not (_gg and src.counters.get("charge", 0) < _gg):
                asub = getattr(src.card, "anthem_subtype", None)
                if asub and not perm.has_subtype(asub):
                    continue                    # lord por subtipo: solo ese tipo
                if not (getattr(src.card, "anthem_others", False) and src is perm):
                    return True
        # anthem de keywords CONDICIONAL ("creatures you control have flying as long as …")
        for src in self.all_permanents():
            for (_oth, _sub, _scope, _kws, _cnd) in (getattr(src.card, "cond_anthem_kw", None) or ()):
                if kw not in _kws or src.abilities_off():
                    continue
                if (_scope == "you") != (src.controller is ctrl) or (_oth and src is perm):
                    continue
                if _sub and not perm.has_subtype(_sub):
                    continue
                import cardsdb as _cdb
                if _cdb._cond_eval(_cnd, src):
                    return True
        # Deathleaper: "creatures you control that entered this turn have double strike"
        if kw == "double_strike" and getattr(perm, "_etb_turn", None) == self.turn and any(
                getattr(x.card, "_dl_entered", False) and not x.abilities_off() for x in ctrl.battlefield):
            return True
        # "each creature you control with a +1/+1 counter on it has trample"
        for src in ctrl.battlefield:
            cg = getattr(src.card, "counter_grants", None)
            if cg and kw in cg[1] and (perm.counters.get(cg[0], 0) > 0 or (
                    cg[0] == "any" and any(v > 0 for v in perm.counters.values()))) and not src.abilities_off():
                return True
        # "All creatures have haste" / "All Sliver creatures have flying": globales
        for src in self.all_permanents():
            for gk, gsub in (getattr(src.card, "global_keywords", None) or ()):
                if gk == kw and (gsub is None or perm.has_subtype(gsub)) \
                        and not src.abilities_off():
                    return True
        for card in ctrl.graveyard:
            g = getattr(card, "gy_grant", None)
            if not g or g.get("keyword") != kw:
                continue
            sub = g.get("need_subtype")
            if sub:
                sl = sub.lower()
                have = any(sl in {s.lower() for s in pm.card.subtypes}
                           or pm.card.name.lower() == sl   # tierras básicas: subtipo = nombre
                           for pm in ctrl.battlefield)
                if not have:
                    continue
            return True
        return False

    # -- objetivos (P2.2) ------------------------------------------------- #
    def targetable_opponents(self, p: "Player") -> list:
        """Rivales que pueden ser objetivo (sin 'you have hexproof')."""
        return [o for o in self.opponents(p) if not o.has_hexproof() and "player:" + p.name not in o.player_prots()]

    def can_target(self, caster: "Player", perm: "Permanent") -> bool:
        """Reglas de objetivo. hexproof/protección: no puede ser objetivo de un
        OPONENTE. shroud: nadie. ward NO bloquea el objetivo (es un impuesto que se
        cobra al resolver, ver `ward_ok`)."""
        if perm.has("shroud"):            # ni su propio controlador lo apunta
            return False
        _ppl = perm.__dict__.get("_prot_pl")       # protección contra un jugador (Guardian Archon)
        if _ppl and _ppl[0] == self.turn and caster in _ppl[1]:
            return False
        _pq = perm.protections()
        if _pq:
            src = getattr(self, "_targeting_src", None) or getattr(self, "_trigger_source", None) \
                or getattr(self, "_resolving_card", None)
            if src is not None and prot_matches(_pq, src):
                return False             # protección: no puede ser objetivo de esa fuente (ni propia)
            if caster is not None and "player:" + caster.name in _pq:
                return False             # protección de un jugador (Eon Frolicker)
            if src is None and "everything" in _pq:
                return False
        if _pq and any(q is caster for q in _pq):
            return False                 # protección del jugador que apunta
        if perm.controller is caster:
            return True
        if perm.has("hexproof"):
            return False
        if perm.has("protection") and not getattr(perm.card, "prot_from", None) and not _pq:
            return False                 # protección sin cualidad conocida: como antes
        if _pq and getattr(self, "_targeting_src", None) is None and getattr(self, "_trigger_source", None) is None \
                and getattr(self, "_resolving_card", None) is None:
            return False                 # fuente desconocida: como antes (un rival no la apunta)
        return True

    def ward_ok(self, caster: "Player", perm: "Permanent") -> bool:
        """Ward: al RESOLVER un efecto de un rival sobre `perm`, se cobra el coste de
        ward. Si el rival no puede pagarlo, el efecto se contrarresta sobre ese
        objetivo (devuelve False). El propio controlador no paga ward."""
        if perm.controller is caster:
            return True
        w = getattr(perm.card, "ward", None)
        if not w or not perm.has("ward"):
            return True
        if w.get("life"):
            n = w["life"]
            if caster.life > n:           # no puede quedar en 0 o menos por ward
                caster.life -= n
                self.log(f"{caster.name} paga {n} de vida (ward de {perm.name})")
                return True
            self.log(f"{perm.name}: ward no pagado — el efecto falla")
            return False
        cost = w.get("mana")
        if cost is not None and caster.can_pay(cost):
            caster.pay(cost)
            self.log(f"{caster.name} paga el ward de {perm.name}")
            return True
        self.log(f"{perm.name}: ward no pagado — el efecto falla")
        return False

    def legal_creature_targets(self, caster: "Player",
                               opponents_only: bool = True) -> list:
        pool = []
        players = self.opponents(caster) if opponents_only else self.players
        for pl in players:
            for perm in pl.creatures():
                if self.can_target(caster, perm):
                    pool.append(perm)
        return pool

    # -- eventos ---------------------------------------------------------- #
    def emit(self, event: str, **kw):
        """Encola en la pila los disparadores registrados para `event`.

        Alcance: si el evento es SELF_SCOPED y viene con `player`, solo
        disparan permanentes de ese jugador.
        """
        who = kw.get("player")
        if event == "main2":
            self.empty_mana_pools()      # 500.4: terminó la fase de combate
        for _e in list(getattr(self, "temp_triggers", ()) or ()):
            if _e["event"] == event and not _e["owner"].lost:
                self.stack.append(StackObject(
                    _e["owner"], (lambda g, _f=_e["fn"], _k=dict(kw): _f(g, **_k)),
                    source=None, label=f"temp:{_e['label'] or event}", kind="trigger"))
        if event == "death" and getattr(self, "_death_watch", None):
            # disparos retrasados "whenever a creature dies this turn" (Massacre Girl): duran el turno
            self._death_watch = [w for w in self._death_watch if w[0] == self.turn]
            for _t, _ctl, _fn in list(self._death_watch):
                self.stack.append(StackObject(_ctl, (lambda g, _f=_fn, _s=kw.get("perm"): _f(g, _s)),
                                              source=None, label="death_watch"))
        if event in ("to_graveyard", "discarded"):
            _cd = kw.get("card")
            if _cd is not None:
                if event == "to_graveyard":
                    _cd._gy_turn = self.turn     # "put there from anywhere this turn" (Garna)
                    if id(_cd) in getattr(self, "_lib_snap", ()) and getattr(_cd, "_drawn_turn", None) != self.turn \
                            and getattr(_cd, "_cast_turn", None) != self.turn:
                        _cd._from_lib_turn = self.turn   # vino de una biblioteca (Coram)
                _cd._evt_batch = (self.turn, getattr(self, "_res_seq", 0))   # "one or more … at once"
        # Centaur Vinecrasher: "whenever a land card is put into a graveyard from anywhere, you may
        # pay {G}{G}. If you do, return this card from your graveyard to your hand" (dispara desde el cementerio)
        if event == "to_graveyard" and getattr(kw.get("card"), "is_land", lambda: False)():
            for _pl in self.players:
                for _gc in [x for x in _pl.graveyard if getattr(x, "gy_land_ret", None)]:
                    self.stack.append(StackObject(
                        _pl, (lambda g, _c=_gc, _p=_pl: _c.gy_land_ret(g, _p, _c)),
                        source=_gc, label=f"gy_land_ret:{_gc.name}"))
        # registro genérico para condiciones "if a card left your graveyard this turn"
        if event == "leaves_graveyard" and who is not None:
            who.gy_left_turn = self.turn
            who.__dict__["_gy_left_pending"] = []     # este aviso cubre las salidas pendientes
        for pl in self.players:
            if pl.lost:
                continue
            if event in self.SELF_SCOPED and who is not None and pl is not who:
                continue
            # además del disparo principal, cada carta puede tener disparos EXTRA
            # para el mismo evento ("__x_<evento>") sin pisar al principal
            for perm, cb in [(p_, c_) for p_ in list(pl.battlefield) + list(getattr(pl, "emblems", ()) or ())
                             for c_ in (p_.card.triggers.get(event),
                                        p_.card.triggers.get("__x_" + event)) if c_ is not None]:
                # El callback recibe (game, perm, **kw): `perm` es el permanente que
                # OBSERVA; el permanente SUJETO del evento (el que entra/muere) llega
                # como `subject` (antes se descartaba y Hofri nunca sabía quién murió).
                inner = {k: v for k, v in kw.items() if k != "perm"}
                if "perm" in kw:
                    inner["subject"] = kw["perm"]
                # Teysa / Drivnod: los disparos por muerte se disparan otra vez
                copies = 1 + (self._death_extra(pl) if event == "death" else 0)
                if event == "turned_face_up":        # Panoptic Projektor: disparan una vez más
                    copies += self.trig_extra(pl, "face_up_trig_extra")
                if event == "damage" and isinstance(kw.get("target"), Permanent) and kw["target"].controller is pl \
                        and kw["target"].is_creature():  # Wayta: daño a tu criatura que dispara lo tuyo
                    copies += self.trig_extra(pl, "dmg_trig_extra")
                if event in ("draw", "opp_draw", "any_draw"):   # Krang: los disparos por robar, una vez más
                    copies += sum(getattr(x.card, "draw_trigger_extra", 0) or 0 for x in pl.battlefield
                                  if not x.abilities_off())
                if event == "cast" and who is pl and {"instant", "sorcery"} & set(getattr(kw.get("card"), "types", ())) \
                        and any(getattr(x.card, "veyran", False) and not x.abilities_off() for x in pl.battlefield):
                    copies += 1                  # Veyran: los disparos por lanzar instantáneo/conjuro, x2
                copies += self._trig_extra(pl, perm, event, kw)
                for _ in range(copies):
                    self.stack.append(StackObject(
                        controller=pl,
                        resolve=(lambda g, _cb=cb, _perm=perm, _kw=inner:
                                 g._run_trigger(_cb, _perm, _kw)),
                        source=perm,
                        label=f"trigger:{event}:{perm.name}",
                        kind="trigger", perm=perm,
                    ))
                self.note_ability(perm.card, self.EVENT_KIND.get(event, event),
                                  controller=pl)
                # registrar esta disparada como la última habilidad COPIABLE
                # (Strionic Resonator puede copiar "activated OR triggered").
                self.last_ability = {
                    "source": perm.card, "perm": perm,
                    "label": self.EVENT_KIND.get(event, event),
                    "run": (lambda g, _cb=cb, _perm=perm, _kw=inner:
                            g._run_trigger(_cb, _perm, _kw)),
                }
            # Eminence: comandantes con eminencia disparan desde la zona de mando
            for card in list(pl.command):
                # cz_triggers: disparos que SOLO funcionan desde la zona de mando ("if ~ is in the
                # command zone", Oloro); eminence: todos sus disparos funcionan también desde ahí
                cb = (getattr(card, "cz_triggers", None) or {}).get(event)
                if cb is None and not getattr(card, "eminence", False):
                    continue
                cb = cb or (card.triggers or {}).get(event)
                if cb is None:
                    continue
                stand = getattr(card, "_cz_perm", None)
                if stand is None:
                    stand = Permanent(card, pl)
                    stand.game = self
                    card._cz_perm = stand
                stand.controller = pl
                inner = {k: v for k, v in kw.items() if k != "perm"}
                if "perm" in kw:
                    inner["subject"] = kw["perm"]
                self.stack.append(StackObject(
                    controller=pl,
                    resolve=(lambda g, _cb=cb, _perm=stand, _kw=inner:
                             g._run_trigger(_cb, _perm, _kw)),
                    source=stand, label=f"eminence:{event}:{card.name}", kind="trigger"))
            # disparos de líneas que funcionan DESDE el cementerio (Ghastly Remains,
            # Akoum Firebird, Spellpyre Phoenix…): el callback normal sobre un sustituto
            for card in list(pl.graveyard):
                _gpt = getattr(card, "gy_perm_triggers", None)
                if not _gpt:
                    continue
                for _cb in (_gpt.get(event), _gpt.get("__x_" + event)):
                    if _cb is None:
                        continue
                    stand = card.__dict__.get("_gy_stand")
                    if stand is None:
                        stand = Permanent(card, pl)
                        card.__dict__["_gy_stand"] = stand
                    stand.game = self
                    stand.controller = pl
                    inner = {k: v for k, v in kw.items() if k != "perm"}
                    if "perm" in kw:
                        inner["subject"] = kw["perm"]
                    self.stack.append(StackObject(
                        controller=pl,
                        resolve=(lambda g, _c=_cb, _s=stand, _cd=card, _p=pl, _kw=inner:
                                 g._run_trigger(_c, _s, _kw) if _cd in _p.graveyard else None),
                        source=stand, label=f"gy_trigger:{event}:{card.name}", kind="trigger"))
                    self.note_ability(card, "desde el cementerio", controller=pl)
            # Fase D: disparos MIENTRAS la carta está en el cementerio/exilio.
            for zone in (pl.graveyard, pl.exile):
                for card in list(zone):
                    cb = getattr(card, "gy_triggers", {}).get(event)
                    if cb is None:
                        continue
                    # el dueño va posicional (_p); evitamos duplicar 'player'/'perm' del kw
                    inner = {k: v for k, v in kw.items() if k not in ("perm", "player")}
                    if event == "death":
                        inner["dying"] = kw.get("perm")      # recover: de quién era
                    self.stack.append(StackObject(
                        controller=pl,
                        resolve=(lambda g, _cb=cb, _p=pl, _c=card, _kw=inner: _cb(g, _p, _c, **_kw)),
                        source=card,
                        label=f"gy_trigger:{event}:{card.name}",
                        kind="trigger",
                    ))
                    self.note_ability(card, "desde el cementerio", controller=pl)
        # disparos de cartas SUSPENDIDAS ("if this card is suspended, …": Deep-Sea Kraken,
        # Nihilith): `susp_triggers[evento](game, entry, **kw)` mientras siga suspendida
        for _se in list(getattr(self, "suspended", ()) or ()):
            _scb = (getattr(_se["card"], "susp_triggers", None) or {}).get(event)
            _sow = _se["player"]
            if _scb is None or _sow.lost or (event in self.SELF_SCOPED and who is not None and _sow is not who):
                continue
            self.stack.append(StackObject(
                _sow, (lambda g, _cb=_scb, _e=_se, _k=dict(kw): _cb(g, _e, **_k) if _e in g.suspended else None),
                source=_se["card"], label=f"susp_trigger:{event}:{_se['card'].name}", kind="trigger"))

    def resolve_stack(self, stop=None):
        """Vacia la pila en orden LIFO (`stop()`: corta antes cuando da True)."""
        if self.__dict__.get("_exile_pend"):
            self._flush_exiled()             # exilios hechos fuera de la pila (costes, efectos directos)
        guard = 0
        while self.stack and not (stop is not None and stop()):
            guard += 1
            if guard > 5000:            # cortafuegos anti-bucle (nunca en juego normal)
                self.log("aviso: se cortó el vaciado de la pila (límite de seguridad)")
                self.stack.clear()
                break
            obj = self.stack.pop()
            self._res_seq = getattr(self, "_res_seq", 0) + 1
            if obj.controller.lost:
                continue
            prev = self._fx_source
            prev_c = self._fx_controller
            self._fx_source = getattr(getattr(obj, "source", None), "name", None)
            self._fx_controller = obj.controller
            prev_ss = getattr(self, "_stack_src", None)
            self._stack_src = getattr(obj, "source", None)
            prev_fc = getattr(self, "_fx_card", None)
            _src = getattr(obj, "source", None)
            self._fx_card = getattr(_src, "card", _src) if _src is not None else None
            prev_rk = getattr(self, "_res_kind", None)
            self._res_kind = (getattr(obj, "kind", None), obj.controller)
            prev_ro = self.__dict__.get("_resolving_obj")
            self._resolving_obj = obj
            try:
                obj.resolve(self)
            finally:
                self._res_kind = prev_rk
                self._resolving_obj = prev_ro
                self._fx_source = prev
                self._fx_controller = prev_c
                self._stack_src = prev_ss
                self._fx_card = prev_fc
            self.sba()

    # -- movimiento de cartas -------------------------------------------- #
    # -- efectos de reemplazo (dobladores / muerte->exilio) -------------- #
    def token_multiplier(self, player: "Player") -> int:
        """×2 por cada permanente del jugador que doble sus fichas (Doubling
        Season, Parallel Lives, Anointed Procession)."""
        # cada llamada abre un "lote" de creación de fichas (para los reemplazos
        # "if one or more tokens would be created …": uno por lote, no por ficha)
        self._tok_batch = getattr(self, "_tok_batch", 0) + 1
        if getattr(self, "_tok_nomult", False):
            return 1                         # fichas extra de un reemplazo ya multiplicado
        mult = 1
        for pm in player.battlefield:
            if getattr(pm.card, "token_double", False):
                mult *= 2
        if getattr(player, "_tok_double_turn", None) == self.turn:
            mult *= 2                        # Kaya, Geist Hunter −2 (hasta el fin del turno)
        return mult

    def damage_multiplier(self, source) -> int:
        """×2 por cada doblador de daño en juego cuyo alcance cubra a `source`.
        'all' cubre cualquier fuente; 'you' solo fuentes del controlador."""
        mult = 1
        src_ctrl = (source.controller if isinstance(source, Permanent)
                    else getattr(self, "_fx_controller", None))
        for pl in self.players:
            for pm in pl.battlefield:
                scope = getattr(pm.card, "damage_double", None)
                if scope == "all" or (scope == "you" and src_ctrl is pm.controller):
                    mult *= 2
                _ddi = getattr(pm.card, "dmg_double_if", None)     # Raphael: criaturas tuyas con contadores
                if _ddi is not None and not pm.abilities_off() and _ddi(pm, source):
                    mult *= 2
                tsc = getattr(pm.card, "damage_triple", None)
                if tsc == "all" or (tsc == "you" and src_ctrl is pm.controller):
                    mult *= 3
        return mult

    def _draw_locked(self, pl) -> bool:
        """"Players can't draw cards" / Leovold ("each opponent can't draw more than one
        card each turn")."""
        for q in self.players:
            for pm in q.battlefield:
                if pm.abilities_off():
                    continue
                if getattr(pm.card, "draw_lock", None) == "all":
                    return True
                cap = getattr(pm.card, "draw_cap_opp", 0)
                if cap and q is not pl and pl.draws_this_turn >= cap:
                    return True
        return False

    def _addcost_tappers(self, player, card, qual, kind, excl):
        """Permanentes que pueden girarse para un coste adicional "tap N untapped …":
        primero los que no atacarían ni dan maná."""
        _cw = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}
        out = []
        for pm in player.battlefield:
            if pm.tapped or pm.card is card or (excl and pm in excl):
                continue
            if kind == "creature" and not pm.is_creature():
                continue
            if kind == "any" and not (pm.is_creature() or pm.card.is_land() or "artifact" in pm.card.types):
                continue
            if qual in _cw and _cw[qual] not in {x for pp in (getattr(pm.card.cost, "pips", None) or ())
                                                 for x in str(pp).upper()}:
                continue
            if qual and qual not in _cw and not pm.has_subtype(qual):
                continue
            out.append(pm)
        out.sort(key=lambda pm: (pm.card.produces is not None, not pm.summoning_sick, pm.power if pm.is_creature() else 0))
        return out

    # -- decisiones del HUMANO al lanzar/activar (las arma la capa interactiva) -- #
    def _hpref(self, player):
        """Preferencias que eligió el jugador humano para ESTE lanzamiento/activación
        (qué sacrificar, si paga kicker/bargain/…). None para bots o sin preferencias."""
        hp = getattr(self, "_human_pref", None)
        if hp is None or player is not getattr(self, "interactive_human", None):
            return None
        return hp

    def _hopt(self, player, key, default=True):
        """¿El humano quiere pagar el coste opcional `key`? (bots: `default`)."""
        hp = self._hpref(player)
        if hp is None or key not in hp:
            return default
        return bool(hp[key])

    def addcost_sac_pool(self, player, card):
        """Permanentes que sirven para el coste adicional "sacrifice a …" de `card`."""
        sk = (getattr(card, "additional_cost", None) or {}).get("sacrifice")
        if not sk:
            return []
        kinds = {"creature"} if sk is True else set(str(sk).split("|"))
        _cw = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}

        def _pips(pm):
            return {x for pp in (getattr(pm.card.cost, "pips", None) or ()) for x in str(pp).upper()}

        def _sac_ok(pm, _k=kinds):
            if pm.card is card or player.is_commander(pm.card):
                return False
            _qk = next((k for k in _k if k.startswith("qual:")), None)
            if _qk:                      # "sacrifice a green/legendary/nontoken creature"
                q = _qk[5:]
                if not pm.is_creature():
                    return False
                if q in _cw:
                    return _cw[q] in _pips(pm)
                if q == "legendary":
                    return "legendary" in pm.card.supertypes
                if q == "nontoken":
                    return not pm.is_token
                return q in pm.card.types
            if "nonland_permanent" in _k:
                return not pm.card.is_land()
            _ck = next((k for k in _k if k.startswith("color:")), None)
            if _ck:
                return _cw.get(_ck[6:]) in _pips(pm)
            if "nontoken_creature" in _k:
                return pm.is_creature() and not pm.is_token
            return ("permanent" in _k or ("creature" in _k and pm.is_creature())
                    or any(pm.has_subtype(k) for k in _k)
                    or any(k in pm.card.types for k in _k if k != "creature")
                    or ("token" in _k and pm.is_token))
        return [pm for pm in player.battlefield if _sac_ok(pm)]

    def _pay_opt_add(self, player, card, oa):
        """Costes adicionales OPCIONALES (teamwork, blight, collect evidence, waterbend
        opcional). Los bots los pagan si tienen con qué sin perder algo valioso."""
        kind, n = oa
        if not self._hopt(player, "opt_add"):
            return False
        if kind == "teamwork":
            pool = sorted((pm for pm in player.creatures() if not pm.tapped),
                          key=lambda pm: (not pm.summoning_sick, pm.power))
            tot, use = 0, []
            for pm in pool:
                if tot >= n:
                    break
                if pm.power > 0:
                    use.append(pm)
                    tot += pm.power
            if tot < n:
                return False
            for pm in use:
                pm.tapped = True
            self.log(f"{player.name} usa teamwork ({len(use)} criatura(s))")
            return True
        if kind == "blight":
            pool = [pm for pm in player.creatures() if pm.is_token or pm.toughness > n]
            if not pool:
                return False
            pm = min(pool, key=lambda x: (not x.is_token, x.power + x.toughness))
            self.add_counters(pm, "-1/-1", n)
            self.log(f"{player.name} plaga {n} sobre {pm.name}")
            self.sba()
            return True
        if kind == "evidence":
            pool = sorted((c for c in player.graveyard if c.cost is not None and c.cost.cmc > 0
                           and c is not card), key=lambda c: -c.cost.cmc)
            pick, tot = [], 0
            for c in pool:
                if tot >= n:
                    break
                pick.append(c)
                tot += c.cost.cmc
            if tot < n:
                return False
            for c in pick:
                player.graveyard.remove(c)
                player.exile.append(c)
            self.log(f"{player.name} reúne evidencia {n}")   # 'cards_exiled': lo emite el exilio
            return True
        if kind == "waterbend":
            pool = sorted((pm for pm in player.battlefield if not pm.tapped and pm.card.produces is None and (
                "artifact" in pm.card.types or (pm.is_creature() and pm.summoning_sick))), key=lambda pm: pm.is_creature())
            if len(pool) < n:
                return False
            for pm in pool[:n]:
                pm.tapped = True
            self.log(f"{player.name} paga waterbend {n} girando permanentes")
            return True
        return False

    def _dmg_replace(self, source, target, amount, combat):
        """Reemplazos/prevenciones genéricos de daño: `card.dmg_replace(game, fuente, src,
        objetivo, n, combate) -> n'` en permanentes y escudos `game.dmg_shields` (fn igual
        sin fuente; None = no aplica; cada escudo se quita solo de la lista al caducar)."""
        for pl in self.players:
            for pm in list(pl.battlefield):
                f = getattr(pm.card, "dmg_replace", None)
                if f is None or pm.abilities_off() or amount <= 0:
                    continue
                amount = f(self, pm, source, target, amount, combat)
        for sh in list(self.__dict__.get("dmg_shields") or ()):
            if amount <= 0:
                break
            r = sh(self, source, target, amount, combat)
            if r is not None:
                amount = r
        return amount

    def _dmg_mods(self, source, target, amount, combat):
        """Reemplazos de daño de batch 25: "+N damage" (Torbran, Fiery Emancipation
        aditivo) y redirección "all damage that would be dealt to you is dealt to
        this creature instead"."""
        src_perm = isinstance(source, Permanent)
        src_ctrl = source.controller if src_perm else getattr(self, "_fx_controller", None)
        tgt_ctrl = target if isinstance(target, Player) else getattr(target, "controller", None)
        for pl in self.players:
            for pm in pl.battlefield:
                dp = getattr(pm.card, "dmg_plus", None)
                if not dp or pm.abilities_off():
                    continue
                n, color, other, tscope = dp
                if src_ctrl is not pm.controller or (other and source is pm):
                    continue
                if color and not (src_perm and color in {x for pp in (getattr(source.card.cost, "pips", None) or ())
                                                         for x in str(pp).upper()}):
                    continue
                if tscope == "opp" and (tgt_ctrl is None or tgt_ctrl is pm.controller):
                    continue
                amount += n
        owner = target if isinstance(target, Player) else getattr(target, "controller", None)
        if owner is not None:
            for pm in owner.battlefield:
                rd = getattr(pm.card, "dmg_redirect", None)
                if not rd or pm.abilities_off():
                    continue
                dest = pm.attached_to if rd[1] == "attached" else pm
                if not isinstance(dest, Permanent) or dest is target or dest not in dest.controller.battlefield:
                    continue
                if isinstance(target, Player) or (rd[0] == "you_perms" and target is not pm):
                    self.log(f"el daño a {target.name} se redirige a {dest.name}")
                    return dest, amount
        # "all damage that would be dealt this turn to you and permanents you control is dealt to
        # the chosen permanent instead" (Gideon's Sacrifice): `_dmg_redirect` = (turno, permanente)
        _own = target if isinstance(target, Player) else getattr(target, "controller", None)
        _rdx = _own.__dict__.get("_dmg_redirect") if _own is not None else None
        if _rdx and _rdx[0] == self.turn and target is not _rdx[1] and _rdx[1] in _rdx[1].controller.battlefield:
            self.log(f"el daño a {target.name} se redirige a {_rdx[1].name}")
            target = _rdx[1]
        # reemplazos de daño de una carta: `dmg_fn(game, src_perm, source, target, amount)
        # -> (target, amount)` (Bitter Feud: el doble entre los dos jugadores elegidos)
        for pl in self.players:
            for pm in list(pl.battlefield):
                _df = getattr(pm.card, "dmg_fn", None)
                if _df is None or pm.abilities_off():
                    continue
                target, amount = _df(self, pm, source, target, amount)
                if target is None or amount <= 0:
                    return target, amount
        owner = target if isinstance(target, Player) else getattr(target, "controller", None)
        # Gisela, Blade of Goldnight: doble a rivales y sus permanentes; la mitad (redondeo
        # arriba) prevenida a su controlador y sus permanentes
        if owner is not None:
            for pl in self.players:
                for pm in pl.battlefield:
                    if getattr(pm.card, "gisela", False) and not pm.abilities_off():
                        if owner is pm.controller:
                            amount = amount // 2
                        else:
                            amount *= 2
        return target, amount

    def _coveted_check(self, declared):
        """Coveted Jewel: si criaturas de un rival atacan a su dueño y no son bloqueadas, ese
        rival roba 3 y gana el control del artefacto (lo endereza)."""
        hits = {}
        for a in declared:
            d = a.attacking if isinstance(a.attacking, Player) else None
            if d is not None and not a.blocked_by and a in a.controller.battlefield:
                hits.setdefault(id(d), (d, a.controller))
        for _k, (d, att) in hits.items():
            for jw in [x for x in d.battlefield if getattr(x.card, "coveted", False)]:
                att.draw(3, self)
                d.battlefield.remove(jw)
                jw.controller = att
                att.battlefield.append(jw)
                jw.tapped = False
                self.log(f"{att.name} roba 3 y toma {jw.name}")

    def _dies_to_exile(self, perm: "Permanent") -> bool:
        """¿Una muerte de `perm` se reemplaza por exilio? (odio de cementerio)."""
        for pl in self.players:
            for pm in pl.battlefield:
                scope = getattr(pm.card, "die_exile", None)
                if not scope:
                    continue
                _dif = getattr(pm.card, "die_exile_if", None)      # "if a NONTOKEN creature would die"
                if _dif is not None and (pm.abilities_off() or not _dif(perm)):
                    continue
                if scope == "all" or (scope == "you" and perm.controller is pm.controller) or \
                        (scope == "opp" and perm.controller is not pm.controller):
                    self._die_exile_src = pm
                    return True
        return False

    def gain_life(self, player: "Player", n: int, reason: str = ""):
        """Suma vida y dispara 'gain_life' (soul sisters, Ajani's Pridemate,
        Heliod…). Sólo cuenta ganancia real (n > 0). Respeta la prohibición de
        ganar vida (Erebos, Archfiend of Despair, Sulfuric Vortex…)."""
        if n <= 0:
            return
        for pl in self.players:
            for pm in pl.battlefield:
                if getattr(pm.card, "gain_to_loss", False) and pl is not player and not pm.abilities_off():
                    self.log(f"{player.name} pierde {n} vida en vez de ganarla ({pm.name})")
                    player.life -= n
                    return
                stop = getattr(pm.card, "stops_lifegain", None)
                if stop == "all" or (stop == "opponents" and pl is not player):
                    self.log(f"{player.name} no puede ganar vida ({pm.name})")
                    return
        # reemplazo "si ganarías vida, ganás esa cantidad +N" (Angel of Vitality,
        # Boon Reflection…): +N por evento, por cada fuente del controlador.
        bonus = 0
        for pm in player.battlefield:
            b = getattr(pm.card, "life_gain_bonus", 0)
            if b and not pm.abilities_off():
                bonus += b
        n += bonus
        for pm in player.battlefield:          # "gain twice that much life instead"
            if getattr(pm.card, "life_gain_double", False) and not pm.abilities_off():
                n *= 2
        player.life += n
        if self._x_listen("any_gain_life"):
            self.emit("any_gain_life", player=player, amount=n)   # "whenever an opponent gains life"
        _ga = getattr(player, "gained_amt", None)
        player.gained_amt = (self.turn, (_ga[1] if _ga and _ga[0] == self.turn else 0) + n)
        player.gained_turn = self.turn
        self.emit("gain_life", player=player, amount=n)

    def player_counter_gain(self, player: "Player", kind: str, n: int) -> int:
        """Reemplazos al darle `n` contadores `kind` a un JUGADOR: cada permanente suyo
        con `player_ctr_plus` (Winding Constrictor) suma esa cantidad. Emite
        'player_counters' (quién recibió qué) para los disparos que lo escuchan."""
        for pm in list(player.battlefield):
            k = getattr(pm.card, "player_ctr_plus", 0)
            if k and n > 0 and not pm.abilities_off():
                n += k
        if n > 0 and self.listens("player_counters"):
            self.emit("player_counters", target=player, kind=kind, n=n)
        return n

    def note_milled(self, player: "Player", cards_: list):
        """Registra que `player` molió `cards_` (este turno) y emite 'milled' (sin scope:
        "whenever a player / an opponent mills a nonland card", "one or more … are milled")."""
        for c in cards_:
            c._milled_turn = self.turn
        if cards_ and self.listens("milled"):
            self.emit("milled", player=player, cards=list(cards_))

    def note_fight(self, a, b):
        """Registra una pelea entre `a` y `b` (después del daño): emite 'fights' por cada
        criatura que pelea ("whenever a creature you control fights")."""
        if self.listens("fights"):
            for x, y in ((a, b), (b, a)):
                if isinstance(x, Permanent):
                    self.emit("fights", perm=x, other=y)

    def note_hand_exiled(self, player, cards_):
        """Cartas puestas en el exilio desde la mano de `player` (suspender, predecir…)."""
        self.note_exiled(cards_, origin="hand", owner=player)

    def note_exiled(self, cards_, origin=None, owner=None):
        """Anota cartas que llegan al exilio (cualquier camino: listas de exilio, suspender…).
        `origin` = zona de la que vienen (por defecto la marca `_zone`: hand / library /
        graveyard / battlefield / stack). Se emiten en tanda en `_flush_exiled`."""
        pend = self.__dict__.setdefault("_exile_pend", [])
        by = getattr(self, "_fx_controller", None)
        for c in cards_ or ():
            d = getattr(c, "__dict__", None)
            if d is None or not hasattr(c, "types"):
                continue
            prev = d.get("_zone")
            if prev == "exile":
                continue                     # ya estaba en el exilio (otra sublista) o ya anotada
            d["_zone"] = "exile"
            pend.append((c, origin or prev or "other", owner, by))

    def _flush_exiled(self):
        """Emite los eventos de exilio pendientes, una vez por tanda ("one or more cards"):
        'hand_exiled' (desde la mano, por dueño), 'cards_exiled' (desde biblioteca o
        cementerio, por dueño) y 'any_exiled' (desde cualquier zona)."""
        pend = self.__dict__.get("_exile_pend")
        if not pend:
            return
        self._exile_pend = []
        by_owner = {}
        for c, origin, owner, by in pend:
            ow = owner if owner is not None else self.owner_of(c)
            by_owner.setdefault(id(ow), (ow, []))[1].append((c, origin))
        for ow, items in by_owner.values():
            if ow is None or ow.lost:
                continue
            hs = [c for c, o in items if o == "hand"]
            if hs and self.listens("hand_exiled"):
                self.emit("hand_exiled", player=ow, cards=hs)
            lg = [c for c, o in items if o in ("library", "graveyard")]
            if lg and self.listens("cards_exiled"):
                self.emit("cards_exiled", player=ow, count=len(lg), cards=lg)
        if self.listens("any_exiled"):
            self.emit("any_exiled", cards=[c for c, _o, _w, _b in pend],
                      origins=[o for _c, o, _w, _b in pend])

    def note_search(self, player):
        """`player` buscó en su biblioteca ("whenever an opponent searches their library")."""
        if self.listens("library_searched"):
            self.emit("library_searched", player=player)

    def listens(self, event) -> bool:
        """¿Algún permanente en juego tiene un disparo para `event`? (evita recorrer la
        pila de disparos en eventos frecuentes como poner contadores)."""
        return any(event in (pm.card.triggers or {}) or ("__x_" + event) in (pm.card.triggers or {})
                   for pl in self.players for pm in pl.battlefield)

    def add_counters(self, perm: Permanent, kind: str, n: int, by=None):
        """Pone `n` contadores de tipo `kind` sobre `perm`, aplicando los
        modificadores de reemplazo (doblar, sumar) de los permanentes de su
        controlador. Gancho generico: las cartas definen `counter_modifier`.
        `by`: jugador que los pone (por defecto, el controlador del efecto en curso);
        emite 'counters_put' (perm, kind, n, by) si alguien lo escucha.
        """
        if n > 0 and getattr(perm.card, "no_counters", False) and not perm.abilities_off():
            return                      # "this creature can't have counters put on it"
        if n > 0 and kind == "-1/-1" and perm.is_creature() and any(
                getattr(pm.card, "no_minus_counters", False) and not pm.abilities_off()
                for pm in perm.controller.battlefield):
            return                      # Melira: "can't have -1/-1 counters put on them"
        if n > 0 and perm.is_creature():
            perm.controller.ctr_put_turn = self.turn   # "if you put a counter on a creature this turn"
        if n > 0:
            perm._ctr_turn = self.turn                 # "if you put a counter on this creature this turn"
        _cps = (perm.card.triggers or {}).get("ctr_put_self")
        if _cps is not None and kind == "+1/+1" and n >= 1:
            self._push_self_trigger(perm, "ctr_put_self", "recibe contadores", amount=n)
        if n > 0:
            for other in perm.controller.battlefield:
                mod = other.card.counter_modifier
                if mod is not None:
                    n = mod(self, perm, kind, n)
        perm.counters[kind] = perm.counters.get(kind, 0) + n
        if n > 0 and self.listens("counters_put"):
            self.emit("counters_put", perm=perm, kind=kind, n=n,
                      by=by or getattr(self, "_fx_controller", None) or perm.controller)
        if n > 0 and kind == "+1/+1" and perm.is_creature():
            for _sa in perm.controller.battlefield:      # Simic Ascendancy
                if getattr(_sa.card, "growth_from_counters", False) and not _sa.abilities_off():
                    _sa.counters["growth"] = _sa.counters.get("growth", 0) + n
        _ce = getattr(perm.card, "counter_exile", None)
        if _ce and kind == _ce[0] and perm.counters.get(kind, 0) >= _ce[1] and perm in perm.controller.battlefield:
            self.exile_permanent(perm, "contadores")          # Mazemind Tome
            self.gain_life(perm.controller, _ce[2])
            return n
        # Enduring Scalelord: "whenever one or more +1/+1 counters are put on another creature
        # you control, you may put a +1/+1 counter on ~" (los suyos no re-disparan: sin bucles)
        if n > 0 and kind == "+1/+1" and perm.is_creature() and not getattr(self, "_scale_busy", False):
            for src in list(perm.controller.battlefield):
                if src is not perm and getattr(src.card, "counters_on_other_bonus", False) and not src.abilities_off():
                    self.stack.append(StackObject(
                        src.controller, (lambda g, _s=src: g._scale_bonus(_s)),
                        source=src, label=f"scalelord:{src.name}", kind="trigger", perm=src))
        return n

    def _scale_bonus(self, src):
        if src in src.controller.battlefield:
            self._scale_busy = True
            try:
                self.add_counters(src, "+1/+1", 1)
            finally:
                self._scale_busy = False

    def _run_trigger(self, cb, perm, kw, subject=None):
        """Resuelve una disparada dejando a mano la FUENTE (el permanente que
        observa) y el SUJETO del evento, para efectos que dicen '~' / 'that
        creature' / 'equipped creature' sin recibirlos como argumento."""
        prev = (getattr(self, "_trigger_source", None),
                getattr(self, "_trigger_subject", None),
                getattr(self, "_trigger_kw", None))
        self._trigger_source = perm
        self._trigger_subject = subject if subject is not None else kw.get("subject")
        self._trigger_kw = kw
        try:
            return cb(self, perm, **kw)
        finally:
            self._trigger_source, self._trigger_subject, self._trigger_kw = prev

    def move_to_battlefield(self, card: Card, player: "Player",
                            is_token: bool = False) -> Permanent:
        # salvaguarda: un instantáneo/conjuro NUNCA puede entrar al campo. Si algún
        # efecto lo intenta (reanimación mal parseada, etc.), va al cementerio.
        host = getattr(card, "_mutate_onto", None)
        if host is not None:
            card._mutate_onto = None
            real = getattr(card, "_real", None) or card
            self._drop_proxy(card)
            if (host in host.controller.battlefield and host.is_creature()
                    and not host.has_subtype("human") and host.controller is player):
                return self._do_mutate(real, host, player)
            card = real                   # objetivo ilegal: entra como criatura
        perm_types = {"creature", "artifact", "enchantment", "planeswalker",
                      "land", "battle"}
        if not (set(card.types) & perm_types):
            if not is_token and card not in player.graveyard:
                player.graveyard.append(card)
            self.log(f"{card.name} no puede entrar al campo (no es permanente)")
            return None
        # Containment Priest: una criatura no ficha que entra sin haber sido lanzada se exilia
        if not is_token and card.is_creature() and not getattr(card, "_resolving_cast", False) and \
                getattr(card, "_real", None) is None and any(
                    getattr(pm.card, "containment", False) and not pm.abilities_off()
                    for pl in self.players for pm in pl.battlefield):
            for pl in self.players:
                for z in (pl.graveyard, pl.hand, pl.exile):
                    if card in z:
                        z.remove(card)
            owner = self.commander_owner(card) or player
            (owner.command if self.commander_owner(card) else owner.exile).append(card)
            self.log(f"{card.name} se exilia en vez de entrar (Containment Priest)")
            return None
        _tok_post = None
        if is_token:
            # reemplazos de creación de fichas (genérico): permanentes con
            # card.token_replace(game, src, card, player, batch) -> (card, player) y
            # card.token_plus(game, src, perm, batch) (fichas adicionales tras crearla)
            if getattr(card, "_not_created", False):
                card._not_created = False        # copia de hechizo de permanente: no se "crea"
            else:
                card, player, _tok_post = self._token_replacements(card, player)
        # "<X> enter(s) as a copy of …" (reemplazo de entrada, genérico):
        # card.enter_replace(game, src, card, player, is_token) -> carta nueva o None
        for _pl in list(self.players):
            for _src in list(_pl.battlefield):
                _er = getattr(_src.card, "enter_replace", None)
                if _er is not None and not _src.abilities_off():
                    _nc = _er(self, _src, card, player, is_token)
                    if _nc is not None:
                        card = _nc
        if not is_token and getattr(card, "enter_only_if_paid", False) and not (
                getattr(card, "_resolving_cast", False) and getattr(card, "_mana_spent", 0) > 0):
            # Primeval Spawn: "if this creature would enter and it wasn't cast or no mana was spent to cast it,
            # exile it instead"
            _ow = self.owner_of(card, player)
            _ow.exile.append(card)
            self.log(f"{card.name} se exilia en vez de entrar")
            return None
        _from_ex = (not is_token) and (bool(card.__dict__.pop("_just_left_exile", False)) or (
            getattr(card, "_resolving_cast", False) and getattr(card, "_cast_from", None) == "exile"))
        if _from_ex and card.is_creature() and getattr(self, "_exile_enter_shuffle_turn", None) == self.turn:
            # Don't Blink: "if one or more creatures would enter from exile or after being cast from exile,
            # their owners shuffle them into their libraries instead"
            _ow = self.owner_of(card, player)
            card.__dict__.pop("_just_left_gy", None)
            _ow.library.append(card)
            self.rng.shuffle(_ow.library)
            self.log(f"{card.name} se baraja en la biblioteca de {_ow.name} en vez de entrar")
            return None
        perm = Permanent(card, player, is_token=is_token)
        if is_token:
            perm._tok_owner = player
        elif "_owner_pl" not in card.__dict__ and self.commander_owner(card) is None:
            card.__dict__["_owner_pl"] = player     # dueño desconocido: quien la pone en juego
        perm.game = self
        perm._from_gy = (not is_token) and bool(card.__dict__.pop("_just_left_gy", False))
        _oeo = None if is_token else card.__dict__.pop("_on_enter_once", None)
        if _oeo is not None:
            _oeo(self, perm)                  # "if you do, it gains …" (permiso que la lanzó)
        # Blind Obedience: artefactos y criaturas de los rivales entran girados
        if ({"artifact", "creature"} & set(card.types)) and any(
                getattr(pm.card, "opp_enter_tapped", False) and not pm.abilities_off()
                for pl in self.players if pl is not player for pm in pl.battlefield):
            perm.tapped = True
        if is_token:
            player._token_turn = self.turn      # "if you created a token this turn"
        if getattr(card, "aura_moon", False):
            self._any_moon = True
        if getattr(card, "counter_lock", None):
            self._any_ctr_lock = True
        if "perm_tapped" in (card.triggers or {}):
            self._any_tap_watch = True
        if getattr(card, "global_wither", False):
            self._any_gwither = True
        if getattr(card, "eq_subtype", None):
            self._any_eq_sub = True
        if getattr(card, "archetype_lose", None):
            self._any_archetype = True
        if getattr(card, "all_types_own", False):
            self._any_all_types = True
        if getattr(card, "gy_replace", None):
            self._any_gy_replace = True
        if getattr(card, "sba_sync", None) is not None:
            self._any_sba_sync = True
        if getattr(card, "sac_no_creatures", False):
            self._any_sac_nocr = True
        if getattr(card, "static_grants", None):
            self._any_sgrant = True
        if getattr(card, "sba_hook", None):
            self._any_sba_hook = True
        if "perm_tapped" in (card.triggers or {}):
            self._any_tap_watch = True
        if getattr(card, "base_pt_static", None):
            self._any_base_static = True
        if getattr(card, "draw_lock", None) or getattr(card, "draw_cap_opp", 0):
            self._any_draw_lock = True
        if (getattr(card, "dmg_plus", None) or getattr(card, "dmg_redirect", None)
                or getattr(card, "no_prev_from", False) or getattr(card, "prevent_from_blocked", False)
                or getattr(card, "gisela", False) or getattr(card, "dmg_fn", None)):
            self._any_dmg_mod = True
        for _fa, _fg in (("static_goad", "_any_static_goad"), ("no_block_pred", "_any_no_block_pred"),
                         ("attack_forbid", "_any_attack_forbid"), ("dmg_replace", "_any_dmg_replace"),
                         ("cost_mod_target", "_any_cost_mod_target"), ("ability_cost_mod", "_any_ability_cost_mod"),
                         ("dmg_no_lifeloss", "_any_dmg_no_lifeloss"), ("cast_forbid", "_any_cast_forbid"),
                         ("alt_cost_grant", "_any_alt_grant"), ("spell_pip_discount", "_any_pip_discount")):
            if getattr(card, _fa, None) is not None:     # ganchos genéricos (fx_*.py): se activan al entrar
                setattr(self, _fg, True)
        if card.enters_tapped:
            perm.tapped = True
        if perm.tapped and card.is_land() and any(getattr(pm.card, "lands_enter_untapped", False)
                                                  and not pm.abilities_off() for pm in player.battlefield):
            perm.tapped = False          # "lands you control enter untapped"
        _ems = getattr(card, "etb_counters_mana_spent", None)
        if _ems and getattr(card, "_mana_spent", 0):
            perm.counters[_ems] = perm.counters.get(_ems, 0) + card._mana_spent
            card._mana_spent = 0         # "enters with … equal to the amount of mana spent"
        if getattr(card, "_flash_sac_pending", False):
            card._flash_sac_pending = False
            self.delayed_end.append(lambda g, _p=perm: _p in _p.controller.battlefield
                                    and g.to_graveyard(_p, "sacrificio (destello)"))
        # "entra girada A MENOS QUE …" (checklands, fastlands, shocks…): condición
        # evaluada al entrar (antes de sumarse al campo: 'other lands')
        cond = getattr(card, "etb_untapped_if", None)
        if cond is not None:
            try:
                perm.tapped = not cond(self, player)
            except Exception:  # noqa: BLE001
                perm.tapped = True
        # reglas estáticas "X enter tapped / untapped" de otros permanentes (False Floor,
        # Gond Gate, Archelos): `enter_tap_rule(game, src, perm) -> True|False|None`
        for _pl in self.players:
            for _src in _pl.battlefield:
                _emd = getattr(_src.card, "enter_mod", None)     # "as a <X> you control enters, it becomes …"
                if _emd is not None and _src is not perm and not _src.abilities_off():
                    try:
                        _emd(self, _src, perm)
                    except Exception:  # noqa: BLE001
                        pass
                _etr = getattr(_src.card, "enter_tap_rule", None)
                if _etr is None or _src is perm or _src.abilities_off():
                    continue
                try:
                    _v = _etr(self, _src, perm)
                except Exception:  # noqa: BLE001
                    _v = None
                if _v is not None:
                    perm.tapped = bool(_v)
        # planeswalker: entra con su lealtad inicial
        if "planeswalker" in card.types and card.loyalty:
            perm.counters["loyalty"] = card.loyalty
        if getattr(card, "_escaping", False):          # escape: "escapes with N counters"
            card._escaping = False
            perm._escaped = True
            _en = getattr(card, "escape_counters", 0) or 0
            if _en:
                perm.counters["+1/+1"] = perm.counters.get("+1/+1", 0) + _en
        # "entra con N contadores" (efecto de reemplazo: antes de los disparos ETB).
        # N == "X" -> usa el X elegido al lanzar (Hydras con {X}).
        for kind, n in (getattr(card, "etb_counters", None) or {}).items():
            if n == "X":
                n = max(0, getattr(self, "spell_x", 0) or 0)
            elif callable(n):
                n = max(0, int(n(self, perm) or 0))   # "enters with twice X / a number equal to …"
            if n:
                perm.counters[kind] = perm.counters.get(kind, 0) + n
        # Sunburst / Converge: un contador por cada COLOR de maná gastado al lanzarla
        # (+1/+1 si es criatura, de carga si no). Lux Artillery / Solar Array lo otorgan.
        if getattr(card, "_resolving_cast", False) and (getattr(card, "sunburst", False)
                                                       or getattr(card, "_sunburst_grant", False)
                                                       or getattr(card, "converge_ctr", None)):
            _ncol = len({c for c in (getattr(card, "_colors_spent", None) or ()) if c in ("W", "U", "B", "R", "G")})
            _kind = getattr(card, "converge_ctr", None) or ("+1/+1" if card.is_creature() else "charge")
            if _ncol:
                perm.counters[_kind] = perm.counters.get(_kind, 0) + _ncol
                self.log(f"{card.name} entra con {_ncol} contador(es) {_kind} (sunburst/converge)")
            card._sunburst_grant = False
        # estáticas que cambian lo que entra bajo tu control, YA al entrar ("nonland permanents you
        # control are enchantments"): enter_static_other(game, src, perm)
        for _src in list(player.battlefield):
            _eso = getattr(_src.card, "enter_static_other", None)
            if _eso is not None and not _src.abilities_off():
                _eso(self, _src, perm)
        # "each other creature/<tipo> you control enters with N additional <kind> counters" (Arwen,
        # Dragonstorm Globe, Oath of Gideon…): enter_counters_other(game, src, perm, is_token) -> {kind: n}
        for _src in list(player.battlefield):
            _eco = getattr(_src.card, "enter_counters_other", None)
            if _eco is not None and not _src.abilities_off():
                for _k, _n in (_eco(self, _src, perm, is_token) or {}).items():
                    if _n and _n > 0:
                        perm.counters[_k] = perm.counters.get(_k, 0) + _n
        _ecs = getattr(card, "enter_counters_self", None)   # "counters remain on ~ as it moves…" (Skullbriar)
        if _ecs is not None:
            for _k, _n in (_ecs(self, perm) or {}).items():
                if _n and _n > 0:
                    perm.counters[_k] = perm.counters.get(_k, 0) + _n
        _xe = getattr(card, "_enter_extra", None)       # "that creature enters with X additional …"
        if _xe:
            card._enter_extra = None
            for _k, _n in _xe.items():
                if _n and _n > 0:
                    perm.counters[_k] = perm.counters.get(_k, 0) + _n
        if card.is_creature() or "creature" in card.types:
            # "nontoken creatures you control have riot" (Rhythm of the Wild)
            if any((gr := getattr(src.card, "grant_riot", None)) and src is not perm and not src.abilities_off()
                   and not (("nontoken" in gr) and perm.is_token) for src in player.battlefield):
                self.apply_riot(perm)
            for src in player.battlefield:
                eb = getattr(src.card, "etb_counter_bonus", None)
                if eb is None or src.abilities_off():
                    continue
                kind, val = eb
                if kind == "power":                       # Master Biomancer
                    n = max(0, src.power)
                elif kind == "nonhuman":                  # Grumgully
                    n = 0 if "human" in {x.lower() for x in card.subtypes} else val
                elif kind == "nontoken":                  # Tromell
                    n = 0 if is_token else val
                elif kind == "self_p1":                   # Bloodspore Thrinax: X = sus contadores +1/+1
                    n = src.counters.get("+1/+1", 0)
                elif kind == "angels":                    # Giada: por cada Ángel que ya controlás
                    n = (sum(1 for x in player.battlefield if x.is_creature() and x.has_subtype("angel"))
                         if "angel" in {x.lower() for x in card.subtypes} else 0)
                else:
                    n = val
                if n:
                    perm.counters["+1/+1"] = perm.counters.get("+1/+1", 0) + n
            # Dearly Departed: "as long as this is in your graveyard, each Human creature you
            # control enters with an additional +1/+1 counter on it"
            _dd = sum(1 for c in player.graveyard if getattr(c, "gy_human_bonus", False))
            if _dd and "human" in {x.lower() for x in card.subtypes}:
                perm.counters["+1/+1"] = perm.counters.get("+1/+1", 0) + _dd
            if player.__dict__.get("_enter_counter_until"):     # Arlinn +1: "until your next turn"
                perm.counters["+1/+1"] = perm.counters.get("+1/+1", 0) + 1
        _xc = card.__dict__.pop("_etb_extra_counters", None)
        if _xc:                                  # "enters with that many additional +1/+1 counters"
            for _k, _n in _xc.items():
                perm.counters[_k] = perm.counters.get(_k, 0) + _n
        perm._entered_tapped = perm.tapped       # "enters untapped" (estado al entrar)
        player.battlefield.append(perm)
        _zstamp((card, getattr(card, "_real", None)) + tuple(getattr(card, "_extra_cards", None) or ()),
                "battlefield")
        card.__dict__.pop("_bf_add_colors", None)   # objeto nuevo: no hereda colores agregados
        if perm.enchanting is not None:          # entra ya anexada: también "becomes attached"
            self._emit_attached(perm, perm.enchanting)
        if perm.counters and self.listens("counters_put"):   # entrar con contadores = "ponerlos"
            for _k, _v in list(perm.counters.items()):
                if _v > 0:
                    self.emit("counters_put", perm=perm, kind=_k, n=_v, by=player)
        if getattr(card, "prevent_static", None):
            self._prev_static_on = True
        self._etb_seq = getattr(self, "_etb_seq", 0) + 1
        perm._etb_seq = self._etb_seq            # "it" de "… onto the battlefield. It gains haste"
        perm._etb_turn = self.turn
        _es = player.__dict__.get("_etb_subs")
        if not _es or _es[0] != self.turn:
            _es = player.__dict__["_etb_subs"] = (self.turn, set())
        _es[1].update(str(x).lower() for x in perm.card.subtypes)
        perm._entry_batch = (self.turn, getattr(self, "_res_seq", 0))   # "one or more … enter" (mismo evento)
        self._last_entered = perm
        _ek = getattr(player, "_entered_kinds", None)
        if not _ek or _ek[0] != self.turn:
            _ek = player._entered_kinds = (self.turn, {})
        for _k in ({"artifact", "enchantment", "land", "planeswalker"} & set(card.types)) | (
                {"creature"} if card.is_creature() else set()):
            _ek[1][_k] = _ek[1].get(_k, 0) + 1
        if card.is_creature() and not is_token:
            _ek[1]["nontoken_creature"] = _ek[1].get("nontoken_creature", 0) + 1   # Gyome
        if getattr(card, "_resolving_cast", False):   # "if you cast it" / "if it was kicked"
            card._resolving_cast = False
            perm._was_cast = True
            perm._cast_from_hand = bool(getattr(card, "_cast_from_hand", False))
        if not card.is_land():                # celebration: permanentes no tierra que entraron
            if getattr(player, "_entered_turn", None) != self.turn:
                player._entered_turn, player.entered_nonland = self.turn, 0
            player.entered_nonland += 1
        _torp = card.on_etb and perm.is_creature() and any(
            getattr(pm.card, "torpor", False) and not pm.abilities_off() for pl in self.players for pm in pl.battlefield)
        if _torp:
            self.log(f"{card.name} entra sin disparar habilidades (Torpor Orb)")
        if card.on_etb and not _torp:
            self.note_ability(card, "entra al campo", controller=player)
            prev = self._fx_source
            prev_c = self._fx_controller
            prev_ep = getattr(self, "_etb_perm", None)
            self._etb_perm = perm
            self._fx_source = card.name
            self._fx_controller = player
            try:
                self._run_fx(f"ETB {card.name}",
                             lambda: card.on_etb(self, player, perm), src=card)
                # Panharmonicon / Yarok: el disparo de entrada se dispara otra vez
                for _ in range(self._etb_extra(player, perm)):
                    if perm in player.battlefield:
                        self._run_fx(f"ETB extra {card.name}",
                                     lambda: card.on_etb(self, player, perm), src=card)
            finally:
                self._fx_source = prev
                self._fx_controller = prev_c
                self._etb_perm = prev_ep
        if getattr(card, "_impending_cast", False):
            card._impending_cast = False
            perm._impending = True
            perm.counters["time"] = perm.counters.get("time", 0) + card.impending_n
        if getattr(card, "_enter_converted", False):
            card._enter_converted = False
            self.transform(perm)
        if perm.is_creature():
            self._soulbond_pair(perm)
        self.emit("etb", player=player, perm=perm)
        # Offspring (1 copia 1/1) / Squad (una copia por pago), si se pagaron
        if not is_token and (getattr(card, "_offspring_paid", False)
                             or getattr(card, "_squad_n", 0)):
            import cards as _cards
            n_off = 1 if card._offspring_paid else 0
            n_sq = card._squad_n
            card._offspring_paid, card._squad_n = False, 0
            for _ in range(n_off):
                c2 = copy.deepcopy(card)
                c2.power = c2.toughness = 1
                _cards.make_copy_token(self, player, c2)
                self.log(f"{player.name} crea una copia 1/1 de {card.name} (offspring)")
            for _ in range(n_sq):
                _cards.make_copy_token(self, player, copy.deepcopy(card))
            if n_sq:
                self.log(f"{player.name} crea {n_sq} copia(s) de {card.name} (squad)")
        # daybound/nightbound: si entra una carta así y no es ni de día ni de noche,
        # se vuelve de día (regla 502/711).
        if self.day_night is None and (getattr(card, "daybound", False)
                                       or getattr(card, "nightbound", False)
                                       or getattr(card, "etb_day", False)):
            self.set_day_night("day")
        # disparadores "cuando entra una criatura (que controlás)": necesitan la
        # criatura que entró, así que se despachan aparte (emit no la pasa).
        if card.is_creature() and any(getattr(pm.card, "opp_creatures_enter_tapped", False)
                                      and not pm.abilities_off()
                                      for o in self.opponents(player) for pm in o.battlefield):
            perm.tapped = True
        if card.is_creature():
            for w in self.all_permanents():
                cb = w.card.triggers.get("creature_enters")
                if cb is None:
                    continue
                self.stack.append(StackObject(
                    controller=w.controller,
                    resolve=(lambda g, _cb=cb, _w=w, _e=perm: _cb(g, _w, entered=_e)),
                    source=w, label=f"creature_enters:{w.name}"))
                self.note_ability(w.card, "cuando entra una criatura",
                                  controller=w.controller)
            # eminence: también desde la zona de mando
            for pl in self.players:
                for cz in list(pl.command):
                    cb = (cz.triggers or {}).get("creature_enters") \
                        if getattr(cz, "eminence", False) else None
                    if cb is None:
                        continue
                    stand = getattr(cz, "_cz_perm", None)
                    if stand is None:
                        stand = Permanent(cz, pl)
                        stand.game = self
                        cz._cz_perm = stand
                    stand.controller = pl
                    self.stack.append(StackObject(
                        controller=pl,
                        resolve=(lambda g, _cb=cb, _w=stand, _e=perm: _cb(g, _w, entered=_e)),
                        source=stand, label=f"eminence:creature_enters:{cz.name}"))
        for w in self.all_permanents():
            cb = (w.card.triggers or {}).get("perm_enters")
            if cb is None:
                continue
            self.stack.append(StackObject(
                controller=w.controller,
                resolve=(lambda g, _cb=cb, _w=w, _e=perm: _cb(g, _w, entered=_e)),
                source=w, label=f"perm_enters:{w.name}", kind="trigger"))
        if card.is_land():
            self.emit("landfall", player=player)
        for _src, _fn, _b in (_tok_post or ()):
            if _src in _src.controller.battlefield:
                self._run_fx("token_plus", lambda _f=_fn, _s=_src, _bb=_b: _f(self, _s, perm, _bb))
        return perm

    def _token_replacements(self, card, player):
        """Aplica los reemplazos de creación de fichas de los permanentes en juego.
        Devuelve (card, player, post) con `post` = [(src, token_plus, lote)]. Un
        reemplazo no se aplica a las fichas que él mismo agrega (regla 614.5)."""
        batch = getattr(self, "_tok_batch_force", None) or (
            self.turn, getattr(self, "_res_seq", 0), getattr(self, "_tok_batch", 0))
        skip = getattr(self, "_tok_repl_skip", None) or ()
        post = []
        # "each token that would be created under an opponent's control this turn is
        # created under your control instead" (efecto de un solo turno)
        for _ben, _t in list(getattr(self, "token_redirects", None) or ()):
            if _t == self.turn and not _ben.lost and player is not _ben and player in self.opponents(_ben):
                player = _ben
        for _pl in list(self.players):
            for src in list(_pl.battlefield):
                if id(src) in skip or src.abilities_off():
                    continue
                rf = getattr(src.card, "token_replace", None)
                if rf is not None:
                    try:
                        res = rf(self, src, card, player, batch)
                    except Exception:  # noqa: BLE001
                        res = None
                    if res:
                        card, player = res
        for src in list(player.battlefield):
            if id(src) in skip or src.abilities_off():
                continue
            pf = getattr(src.card, "token_plus", None)
            if pf is not None:
                post.append((src, pf, batch))
        return card, player, post

    def destroy(self, perm: Permanent, reason: str = ""):
        """Respeta indestructible y umbra armor."""
        if perm.has("indestructible") and getattr(perm, "_no_indestr_turn", None) != self.turn:
            return
        if perm.counters.get("shield", 0) > 0:          # contador escudo: se quita en su lugar
            perm.counters["shield"] -= 1
            self.log(f"{perm.name} pierde un contador escudo en vez de ser destruida")
            return
        if self._umbra_save(perm):
            return
        if self.try_regenerate(perm):
            return
        self._dep_kind = "destroyed"
        try:
            self.to_graveyard(perm, reason)
        finally:
            self._dep_kind = None

    def _umbra_save(self, perm: Permanent) -> bool:
        """Umbra armor / totem armor: si la criatura encantada sería destruida, en
        su lugar se le quita todo el daño y se destruye el Aura."""
        for src in self.all_permanents():
            if src.enchanting is perm and getattr(src.card, "umbra_armor", False):
                perm.damage = 0
                self.log(f"{src.name} se destruye en lugar de {perm.name} (umbra armor)")
                self.to_graveyard(src, "umbra armor")
                return True
        return False

    def ring_tempt(self, p: "Player"):
        """'The Ring tempts you': sube el nivel del Anillo (máx. 4) y elegís
        portador (la criatura de más fuerza). Nivel 1: no la bloquean criaturas con
        más fuerza; 2: al atacar roba y descarta; 3: quien la bloquea sacrifica al
        bloqueador; 4: al hacer daño de combate cada rival pierde 3."""
        p.ring_level = min(4, getattr(p, "ring_level", 0) + 1)
        for pm in p.battlefield:
            pm._ring_bearer = False
        cr = p.creatures()
        if cr:
            bearer = max(cr, key=lambda x: (x.power, x.toughness))
            bearer._ring_bearer = True
            self.log(f"El Anillo tienta a {p.name} (nivel {p.ring_level}): portador {bearer.name}")
        else:
            self.log(f"El Anillo tienta a {p.name} (nivel {p.ring_level})")
        self.emit("ring_tempts", player=p)

    def combat_power(self, perm) -> int:
        """Daño de combate que asigna: su fuerza, o su resistencia con Doran
        ('each creature assigns combat damage equal to its toughness'), para todas
        o solo las tuyas / las que tienen más resistencia que fuerza."""
        for pl in self.players:
            for src in pl.battlefield:
                k = getattr(src.card, "toughness_damage", None)
                if not k or src.abilities_off():
                    continue
                if k == "you" and perm.controller is not pl:
                    continue
                if k == "you_tough" and (perm.controller is not pl or perm.toughness <= perm.power):
                    continue
                if k == "your_turn" and self.ap() is not pl:
                    continue                     # Baldin: "during your turn, each creature …"
                return max(0, perm.toughness)
        return max(0, perm.power)

    def extra_land_plays(self, p: "Player") -> list:
        """Tierras jugables fuera de la mano: del cementerio (Crucible of Worlds) y
        la de arriba de la biblioteca (Courser of Kruphix, Oracle of Mul Daya)."""
        out = []
        if any(getattr(pm.card, "play_lands_gy", False) for pm in p.battlefield):
            out += [c for c in p.graveyard if c.is_land()]
        if p.library and p.library[-1].is_land() and any(
                getattr(pm.card, "play_lands_top", False) and self._top_ok(pm, p) for pm in p.battlefield):
            out.append(p.library[-1])
        return out

    def _pay_alt_nonmana(self, player, card, ak):
        """Paga un coste alternativo no de maná: ('sac', tipo, n) / ('bounce', tipo, n) /
        ('exile_hand', color, n)."""
        kind, what, n = ak
        if kind == "tap_creature":
            pool = sorted([pm for pm in player.battlefield if pm.is_creature() and not pm.tapped],
                          key=lambda pm: pm.power)
            for pm in pool[:n]:
                pm.tapped = True
        if kind in ("sac", "bounce"):
            pool = [pm for pm in player.battlefield if pm.has_subtype(what) or what in pm.card.types
                    or (what == "basic land" and pm.card.is_land() and "basic" in pm.card.supertypes)]
            pool.sort(key=lambda pm: (not pm.tapped,))
            for pm in pool[:n]:
                if kind == "sac":
                    self.to_graveyard(pm, "coste alternativo: sacrificio")
                else:
                    player.battlefield.remove(pm)
                    player.hand.append(getattr(pm.card, "_real", None) or pm.card)
        elif kind == "life":
            player.life -= n
        elif kind == "exile_hand":
            pool = [c for c in player.hand if c is not card and what in {
                x for pp in (getattr(c.cost, "pips", None) or ()) for x in str(pp).upper()}]
            pool.sort(key=lambda c: c.cost.cmc if c.cost else 0)
            for c in pool[:n]:
                player.hand.remove(c)
                player.exile.append(c)
        self.log(f"{player.name} paga el coste alternativo de {card.name}")

    def max_hand_size(self, p: "Player") -> int:
        """Tamaño máximo de mano: 7 ± modificadores ('your maximum hand size is
        reduced by N', 'each opponent's …', 'no maximum hand size')."""
        if any(getattr(pm.card, "no_max_hand", False) for pm in list(p.battlefield) + list(p.emblems)) or any(
                getattr(pm.card, "no_max_hand_all", False) for pl in self.players for pm in pl.battlefield):
            return 10 ** 6
        n, fixed = 7, None
        for pm in p.battlefield:                 # "your maximum hand size is eleven"
            if getattr(pm.card, "max_hand_set", None) and not pm.abilities_off():
                fixed = pm.card.max_hand_set
        for pl in self.players:
            for pm in pl.battlefield:
                hm = getattr(pm.card, "hand_size_mod", None)
                if not hm or pm.abilities_off():
                    continue
                scope, kind, v = hm
                if (scope == "you" and pl is p) or (scope == "opp" and pl is not p) or scope == "all":
                    if kind == "set":
                        fixed = v
                    else:
                        n += v
        return max(0, fixed if fixed is not None else n)

    def _kharn_betray(self, perm):
        """Khârn the Betrayer: se previene el daño y un rival (elegido por su controlador)
        gana el control; el que lo pierde roba dos cartas."""
        old = perm.controller
        opps = [o for o in self.opponents(old) if not o.lost]
        if not opps or perm not in old.battlefield:
            return

        def _give(o, _p=perm, _old=old):
            if _p not in _old.battlefield or o.lost:
                return
            _old.battlefield.remove(_p)
            _p.controller = o
            o.battlefield.append(_p)
            _p.attacking = None
            _p.summoning_sick = True
            self.log(f"Se previene el daño a {_p.name}: {o.name} gana su control; {_old.name} roba 2")
            _old.draw(2, self)
        import cardsdb as _cdb
        opps.sort(key=lambda o: o.life)
        _cdb._human_target_choice(self, old, "player_target", f"{perm.name}: ¿qué rival gana su control?",
                                  [(o.name, o) for o in opps], _give) if old is getattr(self, "interactive_human", None) \
            else _give(opps[0])

    def attack_tax(self, defender) -> int:
        """Ghostly Prison / Propaganda: cuánto cuesta atacar a `defender` por criatura."""
        tot = 0
        for pm in defender.battlefield:
            if pm.abilities_off():
                continue
            tot += getattr(pm.card, "attack_tax", 0) or 0
            if getattr(pm.card, "tithes_tax", False) and not pm.tapped:
                tot += 1                         # Archangel of Tithes (mientras esté enderezada)
            if getattr(pm.card, "attack_tax_ench", False):     # Sphere of Safety: X = tus encantamientos
                tot += sum(1 for x in defender.battlefield if "enchantment" in x.card.types)
        return tot

    def _etb_extra(self, player, perm) -> int:
        """Copias extra de los disparos de entrada (Panharmonicon: artefacto o
        criatura; Yarok: cualquier permanente) que controla `player`."""
        n = self._trig_extra(player, perm, "self_etb", {"subject": perm})
        for src in player.battlefield:
            k = getattr(src.card, "etb_double", None)
            if not k or src.abilities_off():
                continue
            if k == "permanent" or (k == "artifact_creature" and (
                    perm.is_creature() or "artifact" in perm.card.types)) or \
                    (k == "creature" and perm.is_creature()):
                n += 1
        return n

    def cant_lose(self, p) -> bool:
        """'You can't lose the game' (Platinum Angel) / 'your opponents can't lose the
        game' (Abyssal Persecutor: `opp_cant_lose` en un permanente de un rival)."""
        if any(getattr(pm.card, "cant_lose", False) and not pm.abilities_off() for pm in p.battlefield):
            return True
        return any(getattr(pm.card, "opp_cant_lose", False) and not pm.abilities_off()
                   for o in self.players if o is not p and not o.lost for pm in o.battlefield)

    def _energy_gain(self, p, n: int) -> int:
        """Reemplazos al obtener {E} ('you get that many plus one') y disparo
        'whenever you get one or more {E}' (evento `energy_gained`, propio)."""
        n += sum(1 for pm in p.battlefield if getattr(pm.card, "energy_plus", False) and not pm.abilities_off())
        if n > 0:
            self.emit("energy_gained", player=p, amount=n)
        return n

    def casualty_of(self, player, card) -> int:
        """Casualty N del hechizo: el propio o el OTORGADO por un permanente
        (`grant_casualty` = (N, pred(game, player, card)): Anhelo, Ashad)."""
        n = getattr(card, "casualty", 0) or 0
        for pm in player.battlefield:
            gc = getattr(pm.card, "grant_casualty", None)
            if gc and not pm.abilities_off():
                try:
                    if gc[1](self, player, card):
                        n = max(n, gc[0])
                except Exception:  # noqa: BLE001
                    pass
        return n

    def cast_banned(self, player, card) -> bool:
        """Prohibiciones de lanzar de permanentes: `cast_ban(game, src, player, card) -> bool`
        (Archon of Valor's Reach: 'players can't cast spells of the chosen type')."""
        for pl in self.players:
            for pm in pl.battlefield:
                fn = getattr(pm.card, "cast_ban", None)
                if fn is not None and not pm.abilities_off():
                    try:
                        if fn(self, pm, player, card):
                            return True
                    except Exception:  # noqa: BLE001
                        pass
        return False

    def search_allowed(self, p) -> bool:
        """'Players can't search libraries. Any player may pay {N} for that player to
        ignore this effect until end of turn' (Leonin Arbiter: `search_tax` = Cost). Paga
        sola si puede (es lo que querría quien busca)."""
        for pl in self.players:
            for pm in pl.battlefield:
                tax = getattr(pm.card, "search_tax", None)
                if tax is None or pm.abilities_off():
                    continue
                paid = pm.__dict__.setdefault("_search_paid", {})
                if paid.get(id(p)) == self.turn:
                    continue
                if p.can_pay(tax) and p.pay(tax):
                    paid[id(p)] = self.turn
                    self.log(f"{p.name} paga {{{tax.cmc}}} para ignorar {pm.name} este turno")
                    continue
                self.log(f"{p.name} no puede buscar en bibliotecas ({pm.name})")
                return False
        return True

    def search_window(self, p):
        """'If an opponent would search a library, that player searches the top N cards of
        that library instead' (Aven Mindcensor: `opp_search_top` = N). None = toda."""
        ns = [getattr(pm.card, "opp_search_top", 0) for o in self.players if o is not p
              for pm in o.battlefield if getattr(pm.card, "opp_search_top", 0) and not pm.abilities_off()]
        return min(ns) if ns else None

    def extra_blocks_of(self, pm) -> int:
        """Bloqueos adicionales: propios ('can block an additional creature') u otorgados
        a tus criaturas (`grant_extra_blocks` en un permanente: Brave the Sands)."""
        n = getattr(pm.card, "extra_blocks", 0) or 0
        for src in pm.controller.battlefield:
            k = getattr(src.card, "grant_extra_blocks", 0)
            if k and not src.abilities_off():
                n += k
        return n

    def max_blockers_of(self, pm):
        """'Can't be blocked by more than N creatures': propio u otorgado
        (`grant_max_blockers` = (N, pred(perm)): Challenger Troll)."""
        mb = getattr(pm.card, "max_blockers", None)
        for src in pm.controller.battlefield:
            gm = getattr(src.card, "grant_max_blockers", None)
            if gm and not src.abilities_off():
                try:
                    if gm[1](pm):
                        mb = gm[0] if mb is None else min(mb, gm[0])
                except Exception:  # noqa: BLE001
                    pass
        return mb

    def instant_equip(self, p) -> bool:
        """'You may activate equip abilities any time you could cast an instant' (Leonin Shikari)."""
        return any(getattr(pm.card, "instant_equip", False) and not pm.abilities_off() for pm in p.battlefield)

    def cant_win(self, p) -> bool:
        """'You can't win the game' (Abyssal Persecutor): un permanente propio lo impide."""
        return any(getattr(pm.card, "cant_win", False) and not pm.abilities_off() for pm in p.battlefield)

    def lose_game(self, p, why: str = "") -> bool:
        """Efecto 'that player loses the game' respetando 'can't lose'."""
        if p.lost or self.cant_lose(p):
            return False
        p.lost = True
        self.log(f"{p.name} pierde la partida" + (f" ({why})" if why else ""))
        return True

    def win_game(self, p, why: str = "") -> bool:
        """Efecto 'you win the game': todos los rivales pierden (salvo 'can't win/lose')."""
        if p.lost or self.cant_win(p):
            return False
        for o in self.opponents(p):
            self.lose_game(o, why)
        self.log(f"{p.name} gana la partida" + (f" ({why})" if why else ""))
        return True

    def owner_of(self, obj, default=None):
        """Dueño de una carta o permanente (regla 108.3): el comandante es de quien lo
        trae; las cartas del mazo, de quien las barajó; las fichas, de quien las creó.
        `_owner_pl` puede ser el Player o su nombre (marcas de efectos "under your
        control"). Sin dueño conocido: el controlador del permanente, o `default`; un
        dueño que ya perdió también cae en `default` si se da."""
        card = getattr(obj, "card", obj)
        real = getattr(card, "_real", None) or card
        o = self.commander_owner(real)
        if o is None:
            v = (getattr(real, "__dict__", None) or {}).get("_owner_pl")
            if v is None and real is not card:
                v = (getattr(card, "__dict__", None) or {}).get("_owner_pl")
            if v is not None and not isinstance(v, str) and all(v is not x for x in self.players):
                v = getattr(v, "name", None)     # marca de OTRA partida (misma carta reusada)
            if isinstance(v, str):
                v = next((x for x in self.players if x.name == v), None)
            o = v
        if o is None and isinstance(obj, Permanent):
            o = obj.__dict__.get("_tok_owner") or obj.controller
        if o is None:
            return default
        if default is not None and getattr(o, "lost", False):
            return default
        return o

    def _trig_extra(self, pl, perm, event, kw) -> int:
        """Copias EXTRA de un disparo de `perm` (controlado por `pl`) por permanentes con
        `trig_double(game, src, perm, event, kw) -> bool` ('if a triggered ability of … triggers,
        that ability triggers an additional time': Annie Joins Up, Ancient Greenwarden…)."""
        n = 0
        for src in (pl.battlefield if pl is not None else ()):
            fn = getattr(src.card, "trig_double", None)
            if fn is None or src.abilities_off():
                continue
            try:
                if fn(self, src, perm, event, kw or {}):
                    n += 1
            except Exception:  # noqa: BLE001
                pass
        return n
    def trig_extra(self, player, attr: str) -> int:
        """Disparos adicionales que otorgan los permanentes de `player` (card.<attr> = N)."""
        return sum(getattr(pm.card, attr, 0) or 0 for pm in player.battlefield if not pm.abilities_off())

    def _death_extra(self, player) -> int:
        """Teysa / Drivnod: los disparos por muerte de criatura se disparan otra vez."""
        return sum(1 for src in player.battlefield
                   if getattr(src.card, "death_double", False) and not src.abilities_off())

    def exile_permanent(self, perm: Permanent, reason: str = "") -> bool:
        """Exilia un permanente del campo: on_leave, 'leave', fichas desaparecen,
        el comandante va a la zona de mando y las cartas de un proxy (boca abajo,
        bestow, mutate) van todas al exilio."""
        ctrl = perm.controller
        if perm not in ctrl.battlefield:
            return False
        if self.token_trigger_safe(perm):
            return False
        ctrl.battlefield.remove(perm)
        self.note_departure(perm, "exiled")
        _hold = (getattr(self, "_trigger_source", None) or getattr(self, "_etb_perm", None)
                 or getattr(self, "_stack_src", None))
        if (isinstance(_hold, Permanent) and _hold is not perm and not perm.is_token
                and getattr(_hold.card, "returns_exiled", None)):
            _hold._exiled_with = list(getattr(_hold, "_exiled_with", None) or []) + [
                (getattr(perm.card, "_real", None) or perm.card, ctrl)]
        if perm.card.on_leave:
            self._run_fx(f"on_leave {perm.name}",
                         lambda: perm.card.on_leave(self, ctrl, perm), src=perm.card)
        ctrl.left_turn = self.turn
        if not perm.card.is_land():
            self.nonland_left_turn = self.turn
        self.emit("leave", perm=perm)
        self.emit("other_leaves", perm=perm)
        self.note_perm_exiled(perm)            # "whenever a creature is exiled from the battlefield"
        if perm.is_token:
            return True
        card = perm.card
        extra = []
        if getattr(card, "_real", None) is not None:
            self._drop_proxy(card)
            extra = [x for x in (getattr(card, "_extra_cards", None) or []) if x is not card._real]
            card = card._real
        owner = self.commander_owner(card)
        _own = perm.__dict__.get("_owner_pl")
        if _own is not None and not _own.lost:
            ctrl = _own                       # al exilio de su DUEÑO (control prestado)
        ctrl.exile.extend(extra)
        if owner is not None:
            owner.command.append(card)
            self.log(f"{card.name} vuelve a la zona de mando")
        else:
            self.owner_of(card, ctrl).exile.append(card)
        return True

    def note_perm_exiled(self, perm, by="fx"):
        """Un permanente fue exiliado del campo (cualquier camino, también los que no pasan por
        `exile_permanent`): evento 'perm_exiled'. `by` = quien lo exilia con un hechizo o
        habilidad (por defecto, el controlador del efecto en curso; None si fue un coste)."""
        if self.listens("perm_exiled"):
            self.emit("perm_exiled", perm=perm,
                      by=getattr(self, "_fx_controller", None) if by == "fx" else by)

    def token_trigger_safe(self, perm, reason="") -> bool:
        """The Master, Multiplied: "triggered abilities you control can't cause you to sacrifice or exile
        creature tokens you control". True si `perm` está protegida del efecto que se resuelve ahora."""
        if not perm.is_token or not perm.is_creature():
            return False
        rk = getattr(self, "_res_kind", None)
        if not rk or rk[0] != "trigger" or (rk[1] is not None and rk[1] is not perm.controller):
            return False
        return any(getattr(x.card, "protect_tokens_from_triggers", False) and not x.abilities_off()
                   for x in perm.controller.battlefield)

    _SAC_REASONS = ("sacrif", "bargain", "casualty", "aniquilador", "exploit", "emerge",
                    "blitz", "fin de turno", "mantenimiento impago", "sin tierra requerida",
                    "devour", "fling")

    def note_bf_to_gy(self):
        """Cuenta permanentes puestos en un cementerio desde el campo este turno (gravestorm)."""
        _c = getattr(self, "_bf_gy_count", None)
        self._bf_gy_count = (self.turn, (_c[1] if _c and _c[0] == self.turn else 0) + 1)

    def bf_to_gy_this_turn(self) -> int:
        _c = getattr(self, "_bf_gy_count", None)
        return _c[1] if _c and _c[0] == self.turn else 0

    def to_graveyard(self, perm: Permanent, reason: str = ""):
        """Ignora indestructible. El comandante vuelve a la zona de mando.
        Los tokens desaparecen."""
        ctrl = perm.controller
        if perm not in ctrl.battlefield:
            return
        if any(k in (reason or "").lower() for k in self._SAC_REASONS) and self._unsacrificable(perm):
            self.log(f"{perm.name} no puede ser sacrificada (Assault Suit)")
            return
        if (any(k in (reason or "").lower() for k in self._SAC_REASONS) or "encore" in (reason or "").lower()) \
                and self.token_trigger_safe(perm):
            return
        ctrl.battlefield.remove(perm)
        if not perm.is_token:
            ctrl.descended_turn = self.turn  # descend: una carta de permanente fue a tu cementerio
            _gk = getattr(ctrl, "_gy_from_bf", None)
            if not _gk or _gk[0] != self.turn:
                _gk = ctrl._gy_from_bf = (self.turn, set())
            _gk[1].update(perm.card.types)
        _r = (reason or "").lower()
        self.note_departure(perm, "sacrificed" if (any(k in _r for k in self._SAC_REASONS) or "coste" in _r)
                            else getattr(self, "_dep_kind", None) or (
                                "destroyed" if "destru" in _r else "died"))
        if any(k in _r for k in self._SAC_REASONS):
            if not perm.is_token:
                ctrl._ntsac_turn = self.turn                  # "if you've sacrificed a nontoken permanent this turn"
            self.emit("sacrificed", player=ctrl, perm=perm)   # "whenever you sacrifice ..."
        self.emit("other_leaves", perm=perm)
        if perm.card.on_leave:                # "cuando deja el campo" (muerte/exilio)
            self._run_fx(f"on_leave {perm.name}",
                         lambda: perm.card.on_leave(self, ctrl, perm), src=perm.card)
        if getattr(perm, "_blitz", False):    # blitz: su muerte roba una carta
            ctrl.draw(1, self)
            self.log(f"{ctrl.name} roba una carta (blitz de {perm.name})")
        relocated = False
        if perm.card.on_death:
            # on_death puede devolver True (persist/undying) para indicar que la
            # carta ya volvió al campo y NO debe ir al cementerio.
            relocated = bool(self._run_fx(f"on_death {perm.name}",
                                          lambda: perm.card.on_death(self, ctrl, perm), src=perm.card))
        # undying / persist OTORGADOS (temporales o por estáticas: Haunted One, Mikaeus…)
        if not relocated and perm.is_creature() and not perm.is_token and not perm.abilities_off() \
                and self.commander_owner(getattr(perm.card, "_real", None) or perm.card) is None:
            for _ukw, _uck in (("undying", "+1/+1"), ("persist", "-1/-1")):
                if _ukw in perm.card.keywords or perm.counters.get(_uck, 0) > 0:
                    continue
                if _ukw in perm.temp_keywords or _ukw in perm.perma_keywords or self.grants_keyword(perm, _ukw):
                    _uc = getattr(perm.card, "_real", None) or perm.card
                    _un = self.move_to_battlefield(_uc, ctrl)
                    if _un is not None:
                        self.add_counters(_un, _uck, 1)
                        self.log(f"{_uc.name} vuelve al campo ({_ukw})")
                        relocated = True
                    break
        # "muere" = una CRIATURA va del campo al cementerio. Antes se emitía también
        # para artefactos/fichas no-criatura (sacrificar una Treasure disparaba a
        # los aristócratas) y para criaturas exiliadas por un reemplazo.
        _lx = bool(perm.__dict__.get("_leave_exile")) or \
            perm.__dict__.get("_die_exile_turn") == self.turn   # "… exile it instead" (Chandra −X)
        # "if a permanent you control would be put into a graveyard from the battlefield this turn,
        # exile it instead" (Cosmic Intervention): `ctrl._bf_gy_exile` = (turno, fn(game, carta, dueño))
        _bge = ctrl.__dict__.get("_bf_gy_exile")
        _bge = _bge[1] if _bge and _bge[0] == self.turn else None
        _lx = _lx or _bge is not None
        exiled_instead = _lx or perm.card.is_creature() and (
            self._dies_to_exile(perm) or perm.counters.get("finality"))
        dies = perm.is_creature() and not exiled_instead
        ctrl.left_turn = self.turn            # revolt: un permanente tuyo dejó el campo
        if not exiled_instead:                # gravestorm: permanentes al cementerio desde el campo este turno
            _gb = getattr(self, "_gy_from_bf", None)
            self._gy_from_bf = (self.turn, (_gb[1] if _gb and _gb[0] == self.turn else 0) + 1)
        if not perm.card.is_land():
            self.nonland_left_turn = self.turn   # void
        if dies:
            if getattr(self, "_deaths_turn", None) != self.turn:
                self._deaths_turn, self.deaths_count = self.turn, 0
            self.deaths_count += 1
            ctrl.cr_died_turn = self.turn      # "if a creature died under your control this turn"
            _dn = getattr(ctrl, "_died_n", None)
            ctrl._died_n = (self.turn, (_dn[1] if _dn and _dn[0] == self.turn else 0) + 1)
            _dk = getattr(ctrl, "_died_kinds", None)
            if not _dk or _dk[0] != self.turn:
                _dk = ctrl._died_kinds = (self.turn, set())
            _dk[1].update(s.lower() for s in (set(perm.card.subtypes) | perm.added_subtypes))
            _dk[1].add("creature")
            if not perm.is_token:
                ctrl._cr_card_gy_turn = self.turn
            self.death_turn = self.turn       # morbid: murió una criatura este turno
            perm._attached_lki = [s_ for pl_ in self.players for s_ in pl_.battlefield
                                  if getattr(s_, "enchanting", None) is perm]   # auras/equipos al morir
            self.emit("death", player=ctrl, perm=perm)
            # "when enchanted creature dies, …" de las auras anexadas (mirando atrás)
            for pl in self.players:
                for src in pl.battlefield:
                    if getattr(src, "enchanting", None) is perm and \
                            (src.card.triggers or {}).get("enchanted_dies"):
                        self._push_self_trigger(src, "enchanted_dies", "muere la encantada",
                                                subject=perm)
        elif not exiled_instead:
            # "when enchanted land dies / is put into a graveyard, …" (no criatura)
            for pl in self.players:
                for src in pl.battlefield:
                    if getattr(src, "enchanting", None) is perm and \
                            (src.card.triggers or {}).get("enchanted_dies"):
                        self._push_self_trigger(src, "enchanted_dies", "va al cementerio la encantada",
                                                subject=perm)
        # disparo de muerte PROPIA: emit() escanea el campo y la carta ya no está,
        # así que su propio triggers["death"] (aristócratas "this creature or ...",
        # criaturas que vuelven al morir) se despacha aparte.
        _own_death = (perm.card.triggers or {}).get("death") if dies else None
        if _own_death:
            for _ in range(1 + self._death_extra(ctrl)):
                self.stack.append(StackObject(
                    ctrl,
                    (lambda g, _cb=_own_death, _p=perm, _pl=ctrl: _cb(g, _p, player=_pl,
                                                                     self_death=True)),
                    source=perm, label=f"death-self:{perm.name}", kind="trigger"))
        if not exiled_instead:
            self._push_self_trigger(perm, "self_to_gy", "va al cementerio")
            if perm.is_planeswalker():
                self.emit("pw_dies", player=ctrl, perm=perm)      # "whenever a planeswalker you control dies"
            # "whenever a/another <permanente> is put into a graveyard from the battlefield" (también
            # fichas y no-criaturas; `player` = quien lo controlaba)
            self.emit("bf_to_gy", player=ctrl, perm=perm)
        for owner, heff in (getattr(perm, "_haunted_by", None) or []):
            self.log(f"Muere {perm.name}: se dispara su fantasma (haunt)")
            self._run_fx("haunt", lambda _e=heff, _o=owner: _e(self, _o))
        if perm.is_token:
            if not exiled_instead:
                self.note_bf_to_gy()          # la ficha va al cementerio (y deja de existir)
            return
        if relocated:
            return
        # comandante: vuelve a la zona de mando de su DUEÑO (eleccion; aqui siempre)
        owner = self.commander_owner(perm.card)
        if owner is not None:
            owner.command.append(perm.card)
            self.log(f"{perm.name} vuelve a la zona de mando")
            return
        # reemplazo "si moriría, exíliala en su lugar" (odio de cementerio) o
        # contador de finalidad (finality counter): se exilia en vez de ir al GY.
        _gyo = self.owner_of(getattr(perm.card, "_real", None) or perm.card, ctrl)
        if _lx or perm.card.is_creature() and (self._dies_to_exile(perm)
                                               or perm.counters.get("finality")):
            _xc = getattr(perm.card, "_real", None) or perm.card
            _gyo.exile.append(_xc)
            self.log(f"{perm.name} es exiliada en vez de ir al cementerio")
            if _bge is not None:
                _bge(self, _xc, _gyo)
            _dsrc = getattr(self, "_die_exile_src", None)
            _dfx = getattr(getattr(_dsrc, "card", None), "die_exile_fx", None)
            if _dfx is not None and not perm.counters.get("finality"):
                _dfx(self, _dsrc, perm, _xc)      # Kalitas: ficha Zombie; Rayami: contador de sangre…
            return
        card = perm.card
        extra_cards = []
        if getattr(card, "_real", None) is not None:   # boca abajo / bestow / mutate
            self._drop_proxy(card)
            extra_cards = [x for x in (getattr(card, "_extra_cards", None) or [])
                           if x is not card._real]
            card = card._real
        _own = perm.__dict__.get("_owner_pl")
        if _own is not None and not _own.lost:
            ctrl = _own                               # va al cementerio de su DUEÑO (control prestado)
        for x in extra_cards:                         # el resto de la pila mutada
            ctrl.graveyard.append(x)
        _gyo.graveyard.append(card)
        card._left_bf_turn = self.turn          # "whenever a permanent you control is put into a graveyard"
        self.note_bf_to_gy()
        self.emit("to_graveyard", player=_gyo, card=card)
        card._bf_batch = getattr(card, "_evt_batch", None)   # este aviso fue "desde el campo"
        if getattr(perm, "_earthbent", False) and card in ctrl.graveyard:
            ctrl.graveyard.remove(card)
            np = self.move_to_battlefield(card, ctrl)
            if np is not None:
                np.tapped = True
                self.log(f"{card.name} vuelve al campo girada (tierra-control)")

    def _sacrifice_candidates(self, ctrl, typ, n, exclude=None):
        """Permanentes propios que sirven para pagar un coste 'Sacrifice a <tipo>'.
        Devuelve los `n` menos valiosos (para no tirar lo mejor). No sacrifica al
        comandante si hay alternativa."""
        def match(pm):
            if pm is exclude or self._unsacrificable(pm):
                return False
            if "|" in typ:
                return any(_m1(pm, k) for k in typ.split("|"))
            return _m1(pm, typ)

        def _m1(pm, typ):
            t = pm.card.types
            if typ.startswith("color:"):
                cw = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}
                cols = {x for pp in (getattr(pm.card.cost, "pips", None) or ()) for x in str(pp).upper()} & set("WUBRG")
                return pm.is_creature() and (not cols if typ == "color:colorless" else cw[typ[6:]] in cols)
            if typ.startswith("kw:"):
                return pm.is_creature() and pm.has(typ[3:])   # "Sacrifice a creature with defender"
            if typ == "nontoken_creature":
                return pm.is_creature() and not pm.is_token
            if typ == "creature":
                return pm.is_creature()
            if typ == "land":
                return pm.card.is_land()
            if typ == "token":
                return pm.is_token
            if typ in ("artifact", "enchantment"):
                return typ in t
            if typ == "permanent":
                return True
            if typ == "nonland":
                return not pm.card.is_land()
            return pm.has_subtype(typ)        # "Sacrifice a Goblin / Food / Desert"
        pool = [pm for pm in ctrl.battlefield if match(pm)]
        # valor aproximado: comandante y tokens/criaturas fuertes valen más; ofrecemos
        # primero lo más barato de perder.
        def worth(pm):
            v = pm.card.power + pm.card.toughness if pm.is_creature() else 0
            if ctrl.is_commander(pm.card):
                v += 100
            return v
        pool.sort(key=worth)
        hp = self._hpref(ctrl)
        if hp and hp.get("sac"):
            chosen = [pm for pm in hp["sac"] if pm in pool]
            pool = chosen + [pm for pm in pool if pm not in chosen]
        return pool[:n]

    def discard_card(self, ctrl, card):
        """Descarta una carta ya quitada de la mano. Madness (regla 702.35): la
        carta se descarta AL EXILIO y su dueño puede lanzarla por el coste de
        madness; si no lo hace, va al cementerio. El humano elige; los bots la
        lanzan si pueden pagarla."""
        card._discarded_turn = self.turn
        ctrl.discarded_turn = self.turn
        _dn = ctrl.__dict__.get("_disc_n")
        ctrl._disc_n = (self.turn, (_dn[1] if _dn and _dn[0] == self.turn else 0) + 1)   # "each card you've discarded this turn"
        if card.is_creature():
            ctrl._cr_card_gy_turn = self.turn
        if self._x_listen("any_discarded"):
            self.emit("any_discarded", player=ctrl, card=card)   # "whenever a player discards a card"
        if card.types & {"creature", "artifact", "enchantment", "land", "planeswalker", "battle"}:
            ctrl.descended_turn = self.turn
        self.emit("discarded", player=ctrl, card=card)    # "whenever you discard a card"
        self.emit("opp_discarded", player=ctrl, card=card)
        fxc = getattr(self, "_fx_controller", None)
        if getattr(card, "discard_to_bf", False) and fxc is not None and fxc is not ctrl:
            self.log(f"{card.name} entra al campo al ser descartada por un rival")
            self.move_to_battlefield(card, ctrl)
            return
        mad = getattr(card, "madness", None)
        if mad is None:
            for _src in list(ctrl.battlefield):
                _f = getattr(_src.card, "madness_grant", None)
                if _f is not None and not _src.abilities_off():
                    mad = _f(self, _src, ctrl, card) or mad   # "each Vampire creature card you own has madness"
        if mad is None:
            ctrl.graveyard.append(card)
            self.emit("to_graveyard", player=ctrl, card=card)
            return
        ctrl.exile.append(card)
        self.log(f"{ctrl.name} descarta {card.name} al exilio (madness)")

        def _decline(g=self, c=ctrl):
            if card in c.exile:
                c.exile.remove(card)
                c.graveyard.append(card)
                g.emit("to_graveyard", player=c, card=card)

        _ml = getattr(card, "madness_life", 0) or 0          # "Madness—{2}{B}, Pay 8 life"

        def _cast(g=self, c=ctrl):
            if card not in c.exile or not c.can_pay(mad) or (_ml and c.life <= _ml):
                _decline()
                return
            if _ml:
                c.life -= _ml
                g.log(f"{c.name} paga {_ml} de vida (madness)")
            c.exile.remove(card)
            targets = None
            pol = c.policy
            if getattr(card, "target_spec", None) and pol is not None \
                    and hasattr(pol, "choose_targets"):
                try:
                    targets = pol.choose_targets(g, c, card)
                except Exception:  # noqa: BLE001
                    targets = None
            orig = card.cost
            ok = False
            try:
                card.cost = mad
                card._madness_paid = True            # "if its madness cost was paid"
                g.log(f"{c.name} lanza {card.name} por madness")
                ok = g.cast(c, card, targets=targets)
            except ReactionPause:
                ok = True
                raise
            finally:
                card.cost = orig
                if ok is False and card not in c.graveyard:
                    c.graveyard.append(card)
                    g.emit("to_graveyard", player=c, card=card)

        if not ctrl.can_pay(mad) or (_ml and ctrl.life <= _ml):
            _decline()
            return
        if ctrl is getattr(self, "interactive_human", None):
            self.pending_choice = {
                "kind": "may", "card": card.name,
                "prompt": f"Madness: ¿lanzar {card.name} por {_cost_txt(mad)}? "
                          f"(si no, va al cementerio)",
                "options": [{"i": 0, "name": "Lanzarla"},
                            {"i": 1, "name": "Al cementerio"}],
                "allow_none": False,
                "_apply": lambda idx: _cast() if idx == 0 else _decline(),
            }
            return
        _cast()

    def _pay_discard(self, ctrl, n):
        """Descarta `n` cartas (o toda la mano si n<0) como coste. Usa la política
        del jugador si expone choose_discard; si no, descarta las últimas."""
        count = len(ctrl.hand) if n < 0 else n
        for _ in range(count):
            if not ctrl.hand:
                break
            if ctrl.policy and hasattr(ctrl.policy, "choose_discard"):
                card = ctrl.policy.choose_discard(self, ctrl)
            else:
                card = ctrl.hand[-1]
            ctrl.hand.remove(card)
            self.discard_card(ctrl, card)
        self.log(f"{ctrl.name} descarta {count} carta(s) (coste)")

    def leave_graveyard(self, player: "Player", card: Card, dest: str = "exile") -> bool:
        """Saca una carta del cementerio. Emite leaves_graveyard. Devuelve bool."""
        if card not in player.graveyard:
            return False
        player.graveyard.remove(card)
        if dest == "exile":
            player.exile.append(card)            # 'cards_exiled': lo emite el exilio (origen cementerio)
        elif dest == "hand":
            player.hand.append(card)
        self.emit("leaves_graveyard", player=player, card=card)
        return True

    # -- dano ------------------------------------------------------------- #
    def deal_damage(self, source, target, amount: int, combat: bool = False):
        _tv = getattr(source, "_triple_vs", None) if combat else None
        if _tv is not None and isinstance(target, Player) and target in self.opponents(_tv):
            amount *= 3                              # Jeska, Thrice Reborn: el triple a los rivales
        if amount <= 0:
            return
        # protección (DEBT: daño): de un color/tipo/todo — se previene todo el daño de esa fuente
        _pq = target.protections() if hasattr(target, "protections") else None
        _pqc = source.controller if isinstance(source, Permanent) else getattr(self, "_fx_controller", None)
        if _pq and (prot_matches(_pq, source) or ("everything" in _pq) or (
                _pqc is not None and "player:" + _pqc.name in _pq)) and not getattr(self, "no_prevention_turn", False):
            self.log(f"protección: se previene el daño a {target.name}")
            return
        # Tamiyo, Upriser Crowned: daño de combate al monarca -> girar y aturdir a esas criaturas
        if combat and isinstance(target, Player) and isinstance(source, Permanent) and source.is_creature() \
                and getattr(self, "monarch", None) is target and any(
                    getattr(pm.card, "monarch_stun", False) and not pm.abilities_off() for pm in target.battlefield):
            _src_t = next(pm for pm in target.battlefield if getattr(pm.card, "monarch_stun", False))

            def _stun(g, _s=source, _n=_src_t):
                if _s in _s.controller.battlefield:
                    _s.tapped = True
                    _s.counters["stun"] = _s.counters.get("stun", 0) + 1
                    g.log(f"{_n.name}: {_s.name} queda girada con un contador de aturdimiento")
            self.stack.append(StackObject(target, _stun, source=_src_t.card, label=f"trigger:{_src_t.name}:stun",
                                          kind="trigger", perm=_src_t))
        # dobladores de daño (Furnace of Rath / Gratuitous Violence) — reemplazo
        # que se aplica antes de la prevención.
        mult = self.damage_multiplier(source)
        if mult > 1:
            amount *= mult
        _dm = getattr(self, "_any_dmg_mod", False)
        if _dm:
            target, amount = self._dmg_mods(source, target, amount, combat)
            if amount <= 0 or target is None:
                return
        # "el daño no se puede prevenir este turno" (Skullcrack, Flames of the Blood
        # Hand…): ignora todos los escudos de prevención.
        no_prev = getattr(self, "no_prevention_turn", False) or any(
            getattr(pm.card, "no_prevention_static", False) for pl in self.players
            for pm in pl.battlefield) or (_dm and isinstance(source, Permanent)
                                          and getattr(source.card, "no_prev_from", False))
        if (_dm and not no_prev and combat and isinstance(target, Permanent) and isinstance(source, Permanent)
                and getattr(target.card, "prevent_from_blocked", False) and source in (getattr(target, "blocking", None) or ())):
            return                       # "prevent all damage … by creatures it's blocking"
        # protección de un JUGADOR (Guardian Archon): se previene el daño de sus fuentes
        _ppl = (target.__dict__.get("_prot_pl") if isinstance(target, (Player, Permanent)) else None)
        if _ppl and _ppl[0] == self.turn and not no_prev:
            _sctl = source.controller if isinstance(source, Permanent) else getattr(self, "_fx_controller", None)
            if _sctl in _ppl[1]:
                self.log(f"se previene el daño a {target.name} (protección contra {_sctl.name})")
                return
        # prevención de daño (escudos "hasta el fin del turno")
        if not no_prev and isinstance(target, Player):
            if getattr(target, "prevent_all", False):
                self.log(f"se previene el daño a {target.name}")
                self.emit("damage_prevented", player=target, amount=amount)   # Selfless Squire
                return
            pv = getattr(target, "prevent", 0)
            if pv > 0:
                blocked = min(pv, amount)
                target.prevent = pv - blocked
                amount -= blocked
                self.emit("damage_prevented", player=target, amount=blocked)
                if amount <= 0:
                    return
        elif not no_prev and isinstance(target, Permanent):
            pv = getattr(target, "prevent", 0)
            if pv > 0:
                blocked = min(pv, amount)
                target.prevent = pv - blocked
                amount -= blocked
                if amount <= 0:
                    return
        if not no_prev and getattr(self, "_prev_static_on", False):
            amount = self._static_prevention(source, target, amount, combat)
            if amount <= 0:
                return
        if not no_prev and (getattr(self, "_any_dmg_replace", False) or self.__dict__.get("dmg_shields")):
            amount = self._dmg_replace(source, target, amount, combat)
            if amount <= 0:
                return
        src_perm = isinstance(source, Permanent)
        if isinstance(target, Permanent) and target.counters.get("shield", 0) > 0 and not no_prev:
            target.counters["shield"] -= 1           # contador escudo: previene el daño
            self.log(f"{target.name} pierde un contador escudo (daño prevenido)")
            return
        if combat and isinstance(target, Permanent) and getattr(target.card, "prevent_combat_to", False) \
                and not no_prev:
            return
        if combat and src_perm and getattr(source, "_no_cdmg_turn", None) == self.turn:
            return                    # "it assigns no combat damage this turn"
        if not no_prev and combat and src_perm and getattr(source.card, "prevent_combat_from", False):
            return                    # Fog Bank: no hace daño de combate
        if not no_prev and src_perm and (source.aura_flag("aura_no_dmg_out") or (
                combat and source.aura_flag("aura_no_combat_dmg_out"))):
            return                    # "prevent all damage that would be dealt by enchanted creature"
        if not no_prev and combat and isinstance(target, Permanent) and target.aura_flag("aura_no_combat_dmg_out"):
            return
        # Undead Alchemist: "if a Zombie you control would deal combat damage to a player, instead that player
        # mills that many cards"
        if combat and src_perm and isinstance(target, Player) and any(
                getattr(x.card, "combat_dmg_mill", None) is not None and not x.abilities_off()
                and x.card.combat_dmg_mill(source) for x in source.controller.battlefield):
            import cards as _cards
            self.log(f"{source.name}: en vez de daño, {target.name} muele {amount}")
            _cards.mill(self, target, amount)
            return
        # Szadek: "if ~ would deal combat damage to a player, instead put that many +1/+1 counters on ~
        # and that player mills that many cards"
        if combat and src_perm and isinstance(target, Player) and getattr(source.card, "szadek", False) \
                and not source.abilities_off():
            import cards as _cards
            self.add_counters(source, "+1/+1", amount)
            self.log(f"{source.name}: en vez de daño, {amount} contador(es) +1/+1 y {target.name} muele {amount}")
            _cards.mill(self, target, amount)
            return
        # Khârn the Betrayer: previene el daño y un rival elegido gana su control
        if not no_prev and isinstance(target, Permanent) and getattr(target.card, "kharn", False) \
                and not target.abilities_off():
            self._kharn_betray(target)
            return
        if src_perm and isinstance(target, Permanent):
            # "whenever a creature dealt damage by this creature this turn dies"
            if getattr(target, "_dmg_by_turn", None) != self.turn:
                target._dmg_by_turn, target._dmg_by = self.turn, set()
            target._dmg_by.add(id(source))
        if combat and src_perm and amount > 0:
            _st = (self.turn, getattr(self, "_dmg_step", 0))
            _ct = getattr(source, "_cdmg_tot", None)
            source._cdmg_tot = (_st, (_ct[1] if _ct and _ct[0] == _st else 0) + amount)
        if self._x_listen("damage"):
            self.emit("damage", source=source, target=target, amount=amount, combat=combat,
                      src_ctrl=(source.controller if isinstance(source, Permanent)
                                else getattr(self, "_fx_controller", None)))
        if combat and amount > 0 and getattr(self, "_cdmg_log", None) is not None:
            self._cdmg_log.append((source, target, amount))
        if isinstance(target, Player):
            if amount > 0:
                self.damaged_players.add(target)   # bloodthirst: rival dañado este turno
                _dtk = target.__dict__.get("_dmg_taken")
                target._dmg_taken = (self.turn, (_dtk[1] if _dtk and _dtk[0] == self.turn else 0) + amount)
                if combat and src_perm:            # prowl: daño de combate con <tipo>
                    sc = source.controller
                    if getattr(sc, "_prowl_turn", None) != self.turn:
                        sc._prowl_turn, sc.prowl_types = self.turn, set()
                    sc.prowl_types |= {x.lower() for x in source.card.subtypes}
                    sc.prowl_types.add("*")
            _nll = getattr(self, "_any_dmg_no_lifeloss", False) and any(
                getattr(x.card, "dmg_no_lifeloss", None) is not None and not x.abilities_off()
                and x.card.dmg_no_lifeloss(self, x, target) for x in target.battlefield)
            if src_perm and source.has("infect"):
                target.poison += amount            # infect: veneno en vez de vida
            elif src_perm and source.has("toxic"):
                if not _nll:
                    target.life -= amount          # toxic: daño normal
                if combat:                         # + N veneno SOLO por daño de combate
                    target.poison += getattr(source.card, "toxic_n", 1)
            elif not _nll:                         # "damage doesn't cause you to lose life" (Archon of Coronation)
                target.life -= amount
            # Chandra's Phoenix: "whenever an opponent is dealt damage by a red instant or sorcery spell you
            # control or by a red planeswalker you control, return this card from your graveyard to your hand"
            if amount > 0 and getattr(self, "_any_phoenix", False):
                _pc = None
                if src_perm and source.is_planeswalker() and "R" in _obj_colors(source.card):
                    _pc = source.controller
                elif not src_perm:
                    _rc = source if (source is not None and hasattr(source, "types")) else getattr(self, "_resolving_card", None)
                    if _rc is not None and {"instant", "sorcery"} & set(_rc.types) and "R" in _obj_colors(_rc):
                        _pc = getattr(self, "_resolving_ctrl", None)
                if _pc is not None and target in self.opponents(_pc):
                    for _ph in [c for c in _pc.graveyard if getattr(c, "phoenix_return", False)]:
                        def _ret(g, _c=_ph, _o=_pc):
                            if _c in _o.graveyard:
                                _o.graveyard.remove(_c)
                                _o.hand.append(_c)
                                g.emit("leaves_graveyard", player=_o, card=_c)
                                g.log(f"{_c.name} vuelve del cementerio a la mano de {_o.name}")
                        self.stack.append(StackObject(_pc, _ret, source=_ph, label=f"trigger:{_ph.name}:gy",
                                                      kind="trigger"))
            # "whenever you're dealt damage" (Darien, Sun Droplet)
            for _w in list(target.battlefield):
                _wc = (_w.card.triggers or {}).get("you_dealt_damage")
                if _wc and not _w.abilities_off():
                    self.stack.append(StackObject(
                        target, (lambda g, _cb=_wc, _s=_w, _n=amount, _src=source:
                                 g._run_trigger(_cb, _s, {"amount": _n, "source": _src})),
                        source=_w, label=f"you_dealt_damage:{_w.name}", kind="trigger", perm=_w))
            # dano de comandante
            # dano de comandante (por identidad: cuenta aunque lo controle otro)
            _cc = source.card if src_perm else None
            cowner = self.commander_owner(_cc) if (combat and src_perm) else None
            if cowner is None and combat and src_perm and getattr(_cc, "_real", None) is not None:
                _cc = _cc._real                       # comandante boca abajo / mutado / proxy
                cowner = self.commander_owner(_cc)
            if cowner is not None:
                key = self.cmdr_key(cowner, _cc)
                target.cmdr_damage[key] = target.cmdr_damage.get(key, 0) + amount
            # Cipher: al pegar daño de combate a un jugador, lanzar una copia GRATIS
            # de cada hechizo cifrado en esta criatura.
            if combat and src_perm and getattr(target, "initiative", False) \
                    and source.controller is not target:
                self.take_initiative(source.controller)
            # monarca: el daño de combate le roba la corona
            if (combat and src_perm and getattr(self, "monarch", None) is target
                    and source.controller is not target):
                self.set_monarch(source.controller)
            if combat and src_perm and getattr(source, "_ciphered", None):
                for ceff in list(source._ciphered):
                    self.stack.append(StackObject(
                        source.controller,
                        (lambda g, _e=ceff, _c=source.controller: _e(g, _c, [])),
                        source=source, label=f"cipher:{source.name}"))
                self.note_ability(source.card, "cifrado (cipher)",
                                  controller=source.controller)
            # Renombre N: al pegar daño de combate a un jugador, si no está renombrada,
            # recibe N contadores +1/+1 y queda renombrada.
            if combat and src_perm and getattr(source.card, "renown", 0):
                if not getattr(source, "_renowned", False):
                    n = source.card.renown
                    self.add_counters(source, "+1/+1", n)
                    source._renowned = True
                    self._push_self_trigger(source, "renowned", "se vuelve renombrada")
                    self.log(f"Renombre: {source.name} recibe {n} contador(es) +1/+1")
                    self.note_ability(source.card, f"renombre {source.card.renown}",
                                      controller=source.controller)
            if combat and src_perm and source.has("ingest") and target.library:
                ex = target.library.pop()
                target.exile.append(ex)
                self.log(f"{target.name} exilia la carta de arriba (ingest)")
            if combat and src_perm and getattr(source.controller, "_prowl_turn", None) == self.turn \
                    and source.controller.is_commander(getattr(source.card, "_real", None) or source.card):
                source.controller.prowl_types.add("commander")   # freerunning
            if combat and src_perm:
                step = (self.turn, getattr(self, "_dmg_step", 0))
                for w in list(source.controller.battlefield):
                    if (w.card.triggers or {}).get("group_combat_damage") and \
                            getattr(w, "_gcd_step", None) != step:
                        w._gcd_step = step
                        self._push_self_trigger(w, "group_combat_damage",
                                                "daño de combate de tus criaturas",
                                                damaged=target)
            # El Anillo nivel 4: el portador hace daño de combate -> cada rival pierde 3
            if combat and src_perm and getattr(source, "_ring_bearer", False) and \
                    getattr(source.controller, "ring_level", 0) >= 4:
                for o in self.opponents(source.controller):
                    o.life -= 3
                self.log("El Anillo: cada rival pierde 3 vida")
            if combat and src_perm:
                source._last_cdmg = ((self.turn, getattr(self, "_dmg_step", 0)), target, amount)
                if self.listens("any_cdmg_player"):   # "whenever one or more <X> you control deal combat damage"
                    self.emit("any_cdmg_player", source=source, defender=target, amount=amount)
            # disparo "cuando ~ hace daño de combate a un jugador"
            if combat and src_perm and self.temp_triggers:
                self.emit("tmp_cdmg_player", source=source, defender=target, amount=amount)
            if combat and src_perm and (self.temp_triggers or any(
                    "cdmg_player" in (x.card.triggers or {}) for pl in self.players for x in pl.battlefield)):
                # "whenever one or more <X> you control deal combat damage to a player" (genérico):
                # cada oyente filtra por controlador/tipo y agrupa por paso de daño (_dmg_step)
                self.emit("cdmg_player", source=source, defender=target, amount=amount,
                          step=(self.turn, getattr(self, "_dmg_step", 0)))
            if combat and src_perm:
                source._cdmg_player_turn = self.turn   # "if it dealt combat damage to a player this turn"
            if combat and src_perm:             # "whenever a creature you control deals combat damage to a player"
                for _w in list(source.controller.battlefield):
                    _ac = (_w.card.triggers or {}).get("ally_cdmg_player")
                    if _ac and not _w.abilities_off():
                        self.stack.append(StackObject(
                            source.controller, (lambda g, _cb=_ac, _s=_w, _a=source, _t=target, _n=amount:
                                                g._run_trigger(_cb, _s, {"attacker": _a, "defender": _t, "amount": _n},
                                                               subject=_a)),
                            source=_w, label=f"ally_cdmg:{_w.name}", kind="trigger", perm=_w))
            if combat and src_perm:
                for _gcb in self.gained_triggers(source, "combat_damage_to_player"):
                    self.stack.append(StackObject(
                        source.controller,
                        (lambda g, _cb=_gcb, _p=source, _t=target, _n=amount:
                         g._run_trigger(_cb, _p, {"defender": _t, "amount": _n})),
                        source=source, label=f"cdmg:{source.name}"))
                cb = source.card.triggers.get("combat_damage_to_player")
                for _ in range(self._trig_extra(source.controller, source, "combat_damage_to_player",
                                                {"defender": target, "amount": amount, "source": source})
                               if cb else 0):
                    self.stack.append(StackObject(
                        source.controller,
                        (lambda g, _cb=cb, _p=source, _t=target, _n=amount:
                         g._run_trigger(_cb, _p, {"defender": _t, "amount": _n})),
                        source=source, label=f"cdmg:{source.name}"))
                if cb:
                    self.stack.append(StackObject(
                        source.controller,
                        (lambda g, _cb=cb, _p=source, _t=target, _n=amount:
                         g._run_trigger(_cb, _p, {"defender": _t, "amount": _n})),
                        source=source, label=f"cdmg:{source.name}"))
                    self.note_ability(source.card, "daño de combate a un jugador",
                                      controller=source.controller)
                # "whenever equipped/enchanted creature deals combat damage to a player": el
                # disparo vive en el equipo/aura anexado (Swords, Masks, Bloodforged Battle-Axe…)
                for src in self.all_permanents():
                    if getattr(src, "enchanting", None) is source and getattr(src.card, "host_cdmg", False) \
                            and not src.abilities_off():
                        hcb = (src.card.triggers or {}).get("combat_damage_to_player")
                        if hcb:
                            self.stack.append(StackObject(
                                src.controller,
                                (lambda g, _cb=hcb, _s=src, _t=target, _n=amount, _h=source:
                                 g._run_trigger(_cb, _s, {"defender": _t, "amount": _n, "host": _h}, subject=_h)),
                                source=src, label=f"cdmg:{src.name}", kind="trigger", perm=src))
                            self.note_ability(src.card, "daño de combate de la criatura equipada",
                                              controller=src.controller)
                # Hunter's Insight y similares: "whenever that creature deals combat damage … this turn"
                for _hx in list(getattr(source, "_cdmg_this_turn", None) or ()):
                    if _hx[0] == self.turn:
                        self.stack.append(StackObject(
                            _hx[1], (lambda g, _f=_hx[2], _t=target, _n=amount, _s=source: _f(g, _s, _t, _n)),
                            source=source, label=f"cdmg_turn:{source.name}"))
        elif isinstance(target, Permanent):
            if target.is_planeswalker():
                # el dano a un planeswalker le quita lealtad (P2.3)
                target.counters["loyalty"] = target.counters.get("loyalty", 0) - amount
                if src_perm and source.is_creature() and target.aura_flag("aura_pw_dmg_destroy"):
                    self.log(f"{source.name} se destruye por hacerle daño a {target.name}")
                    self.destroy(source, "Liliana's Talent")
                if self.temp_triggers and src_perm and combat:
                    self.emit("tmp_cdmg_pw", source=source, planeswalker=target, amount=amount)
                if src_perm and combat and amount > 0:   # "deals combat damage to a player or planeswalker"
                    self._push_self_trigger(source, "combat_damage_pw", "daño de combate a un planeswalker",
                                            planeswalker=target, amount=amount)
            elif src_perm and (source.has("infect") or source.has("wither")) or (
                    getattr(self, "_any_gwither", False) and any(
                        getattr(pm.card, "global_wither", False) and not pm.abilities_off()
                        for pl in self.players for pm in pl.battlefield)):
                # infect/wither: el daño se pone como contadores -1/-1 (no cura al
                # enderezar). Con deathtouch, alcanza para matarla.
                self.add_counters(target, "-1/-1", amount, by=source.controller if src_perm else None)
                if src_perm and source.has("deathtouch") and target.toughness > 0:
                    self.add_counters(target, "-1/-1", target.toughness, by=source.controller)
            elif getattr(target.card, "dmg_to_counters", None) and not target.abilities_off() and (
                    not target.card.dmg_to_counters[1] or (combat and src_perm and source.is_creature())):
                # "if damage would be dealt to this creature, put that many +1/+1 counters on it instead"
                _dk, _dcomb, _dfix = target.card.dmg_to_counters
                self.add_counters(target, _dk, _dfix or amount)
                self.log(f"{target.name}: el daño se convierte en contadores {_dk}")
                amount = 0
            elif getattr(target.card, "small_dmg_immune", 0) and amount <= target.card.small_dmg_immune \
                    and not target.abilities_off():
                amount = 0                       # Callous Giant: "N or less damage … prevent that damage"
            elif getattr(target.card, "phantom", False):
                # Phantom: se previene el daño y pierde un contador +1/+1
                if target.counters.get("+1/+1", 0) > 0:
                    target.counters["+1/+1"] -= 1
                self.log(f"{target.name} previene el daño y pierde un contador")
                amount = 0
            else:
                target.damage += amount
                if src_perm and source.has("deathtouch") and amount > 0:
                    target.damage = max(target.damage, target.toughness)
            if amount > 0:
                # Wayta: "if a creature you control being dealt damage causes a triggered ability of a
                # permanent you control to trigger, that ability triggers an additional time"
                for _ in range(1 + (self.trig_extra(target.controller, "dmg_trig_extra") if target.is_creature() else 0)):
                    self._push_self_trigger(target, "dealt_damage", "recibe daño (enrage)",
                                            amount=amount, dmg_source=source)
                if combat and src_perm:
                    self._push_self_trigger(source, "combat_damage_creature",
                                            "daño de combate a una criatura",
                                            subject=target, amount=amount)
        # lifelink: la fuente gana vida = daño hecho, contra CUALQUIER objetivo
        if src_perm and source.has("lifelink"):
            self.gain_life(source.controller, amount)

    # -- acciones basadas en estado -------------------------------------- #
    def _return_commander(self, p) -> bool:
        return any([self._return_one_commander(p, c) for c in p.commanders])

    def _return_one_commander(self, p, cmd) -> bool:
        if cmd is None or any(c is cmd for c in p.command):
            return False
        for pl in self.players:
            for pm in pl.battlefield:
                c = pm.card
                if c is cmd or getattr(c, "_real", None) is cmd or \
                        any(x is cmd for x in (getattr(c, "_extra_cards", None) or ())):
                    return False         # en juego (también mutado / bestow / boca abajo)
            if any(c is cmd for c in pl.hand) or any(c is cmd for c in pl.library):
                return False            # en mano/biblioteca: se queda ahí
        if any(getattr(o, "source", None) is cmd for o in self.stack):
            return False                # se está lanzando
        if any(pm.card is cmd for pm, _c in self.phased):
            return False                # fuera de fase (phasing): sigue siendo suyo
        for pl in self.players:
            for zone in (pl.graveyard, pl.exile, pl.exile_play, pl.impulse):
                zone[:] = [c for c in zone if c is not cmd]
        p.command.append(cmd)
        self.log(f"{cmd.name} vuelve a la zona de mando")
        return True

    def aura_has_host(self, player, card) -> bool:
        """¿Hay un permanente al que este Aura se pueda anexar? (para no lanzarla al vacío)."""
        kinds = getattr(card, "aura_enchant_kinds", None)
        if "aura" not in (card.tags or set()) or not kinds:
            return True
        own = getattr(card, "aura_enchant_own", False)
        for pl in self.players:
            if own and pl is not player:
                continue
            for pm in pl.battlefield:
                if any((k == "creature" and pm.is_creature()) or (k in pm.card.types)
                       or (k not in ("creature", "artifact", "land", "planeswalker", "enchantment")
                           and pm.has_subtype(k.capitalize())) for k in kinds):
                    return True
        return False

    def sector_of(self, pm):
        """Sector (0 α, 1 β, 2 γ) de una criatura bajo Space Beleren; None si no tiene."""
        return getattr(pm, "_sector", None)

    def _assign_sectors(self):
        """Space sculptor: toda criatura sin sector la asigna su controlador (primero
        los rivales de quien controla a Space Beleren). El bot reparte parejo; el
        humano elige."""
        sculptors = [pm for pl in self.players for pm in pl.battlefield
                     if getattr(pm.card, "space_sculptor", False) and not pm.abilities_off()]
        if not sculptors:
            if getattr(self, "_had_sectors", False):      # Space Beleren se fue: ya no hay sectores
                self._had_sectors = False
                for pl in self.players:
                    pl.__dict__.pop("_sector_auto", None)
                    for pm in pl.battlefield:
                        pm._sector = None
                        pm._sector_pending = False
            return
        self._had_sectors = True
        owner = sculptors[0].controller
        order = [pl for pl in self.players if pl is not owner and not pl.lost] + [owner]
        hu = getattr(self, "interactive_human", None)
        for pl in order:
            if pl is hu and any(getattr(x, "_sector_pending", False) for x in pl.battlefield):
                continue                         # de a una: ya hay una pregunta abierta
            for pm in pl.battlefield:
                if not pm.is_creature() or getattr(pm, "_sector", None) is not None or getattr(pm, "_sector_pending", False):
                    continue
                if pl is hu and any(getattr(x, "_sector_pending", False) for x in pl.battlefield):
                    break
                if pl is hu and not pl.__dict__.get("_sector_auto"):
                    pm._sector_pending = True
                    import cardsdb as _cdb

                    def _ap(sec, _pm=pm, _pl=pl):
                        _pm._sector_pending = False
                        if sec == "auto":            # "repartir parejo": esta y las que vengan
                            _pl.__dict__["_sector_auto"] = True
                            counts = [sum(1 for x in _pl.battlefield if getattr(x, "_sector", None) == k) for k in range(3)]
                            sec = counts.index(min(counts))
                        _pm._sector = sec
                        self.log(f"{_pm.name} va al sector {_cdb.SECTOR_NAMES[sec]}")
                        self._assign_sectors()
                    _opts = []
                    for k, n in enumerate(_cdb.SECTOR_NAMES):
                        here = [x.name for x in pl.battlefield if getattr(x, "_sector", None) == k]
                        _opts.append((f"{n} — tuyas ahí: {', '.join(here) or 'ninguna'}", k))
                    _opts.append(("Repartir parejo (esta y las que vengan)", "auto"))
                    _cdb._human_target_choice(self, pl, "sector", f"Space Beleren: ¿a qué sector va {pm.name}?",
                                              _opts, _ap)
                else:
                    counts = [sum(1 for x in pl.battlefield if getattr(x, "_sector", None) == k) for k in range(3)]
                    pm._sector = counts.index(min(counts))

    def lose_replaced(self, p) -> bool:
        """"If you would lose the game, instead …" (The Golden Throne): un permanente de `p` con
        `lose_replace(game, player, perm)` reemplaza la derrota. True si la reemplazó."""
        for pm in list(p.battlefield):
            fn = getattr(pm.card, "lose_replace", None)
            if fn is not None and not pm.abilities_off():
                fn(self, p, pm)
                return True
        return False

    def _flush_gy_left(self):
        """Emite 'leaves_graveyard' por cada jugador con salidas del cementerio que
        ningún efecto avisó (una vez por tanda: 'one or more cards')."""
        for pl in self.players:
            pend = pl.__dict__.get("_gy_left_pending")
            if pend and not pl.lost:
                cs = list(pend)
                pl.__dict__["_gy_left_pending"] = []
                self.emit("leaves_graveyard", player=pl, card=cs[0], cards=cs)

    def _sync_static_grants(self):
        """Habilidades y subtipos OTORGADOS por estáticas de otros permanentes ('All Slivers
        have "{2}: Regenerate…"', 'Clues you control are Equipment … and have equip {2}').
        `card.static_grants` = [(pred(src, pm), habilidades, subtipos)]: se agregan a los
        permanentes que cumplen el predicado y se quitan cuando dejan de cumplirlo."""
        live = [(src, i, gr) for pl in self.players for src in pl.battlefield
                for i, gr in enumerate(getattr(src.card, "static_grants", None) or ()) if not src.abilities_off()]
        for pl in self.players:
            for pm in pl.battlefield:
                want = []
                for src, i, gr in live:
                    try:
                        if gr[0](src, pm):
                            want.append((src, i, gr))
                    except Exception:  # noqa: BLE001
                        pass
                cur = tuple(pm.card.activated_abilities or ())
                have_k = [a.get("_sgrant") for a in cur if a.get("_sgrant") is not None]
                # habilidades fijas o dinámicas (callable(src, pm) -> tupla: Conspicuous Snoop)
                _wab = [(src, i, (gr[1](src, pm) if callable(gr[1]) else gr[1]) or ()) for src, i, gr in want]
                want_k = [(src.uid, i, j, id(a)) for src, i, abs_ in _wab for j, a in enumerate(abs_)]
                if have_k != want_k:
                    base = [a for a in cur if a.get("_sgrant") is None]
                    pm.card.activated_abilities = tuple(base) + tuple(
                        dict(a, granted_by=src, _sgrant=(src.uid, i, j, id(a)))
                        for src, i, abs_ in _wab for j, a in enumerate(abs_))
                subs = {x for _s, _i, gr in want for x in (gr[2] or ())}
                old = getattr(pm, "_sgrant_subs", set())
                if subs != old:
                    pm.added_subtypes = (set(pm.added_subtypes) - (old - subs)) | subs
                    pm._sgrant_subs = subs
                # tipos de carta otorgados ("creatures you control are artifacts in addition…")
                tys = {x for _s, _i, gr in want for x in ((gr[3] if len(gr) > 3 else ()) or ())}
                oldt = getattr(pm, "_sgrant_types", set())
                if tys != oldt:
                    base_t = set(pm.card.types) - (oldt - tys)
                    pm._sgrant_types = {t for t in tys if t not in base_t} | (oldt & tys)
                    pm.card.types = base_t | tys

    def sba(self):
        self._flush_gy_left()
        self._flush_exiled()
        self._assign_sectors()
        if getattr(self, "_any_sgrant", False):
            self._sync_static_grants()
        if getattr(self, "_any_sba_hook", False):
            # efectos continuos que se mantienen al chequear el estado (`sba_hook(game, perm)`)
            for _pl in self.players:
                for _pm in list(_pl.battlefield):
                    _h = getattr(_pm.card, "sba_hook", None)
                    if _h is not None and not _pm.abilities_off():
                        _h(self, _pm)
        for _pl in self.players:              # "you may cast this card from exile" (Squee): jugable desde el exilio
            for _c in [c for c in _pl.exile if getattr(c, "self_exile_cast", False)]:
                _pl.exile.remove(_c)
                _c._play_cost = _c.cost
                _pl.exile_play.append(_c)
        # efectos continuos que se recalculan (The Flesh Is Weak: "creatures you control with +1/+1
        # counters on them are artifacts"): sba_sync(game, perm)
        for _pl in self.players:
            for _pm in list(_pl.battlefield):
                _ss = getattr(_pm.card, "sba_sync", None)
                if _ss is not None:
                    _ss(self, _pm)
        # disparos de ESTADO ("when ~ has two or fewer loyalty counters on him, …"): state_trigger =
        # (cond(game, perm), efecto(game, perm)); dispara una vez hasta que la condición deja de cumplirse
        for _pl in self.players:
            for _pm in list(_pl.battlefield):
                _stt = getattr(_pm.card, "state_trigger", None)
                if _stt is None or _pl.lost or _pm.abilities_off():
                    continue
                if _stt[0](self, _pm):
                    if not getattr(_pm, "_st_on", False):
                        _pm._st_on = True
                        self.stack.append(StackObject(
                            _pl, (lambda g, _e=_stt[1], _p=_pm: _e(g, _p) if _p in _p.controller.battlefield else None),
                            source=_pm, label=f"state:{_pm.name}", kind="trigger", perm=_pm))
                else:
                    _pm._st_on = False
        # "when this artifact has twenty or more charge counters on it, you win the game" (Darksteel Reactor)
        for _pl in self.players:
            if _pl.lost:
                continue
            for _pm in _pl.battlefield:
                _wc = getattr(_pm.card, "win_charge", 0)
                if _wc and _pm.counters.get("charge", 0) >= _wc and not _pm.abilities_off():
                    if self.cant_win(_pl):
                        continue
                    for _o in self.opponents(_pl):
                        if not self.cant_lose(_o):
                            _o.lost = True
                    self.log(f"{_pl.name} gana la partida ({_pm.name}: {_pm.counters['charge']} contadores de carga)")
        changed = True
        while changed:
            changed = False
            if self._normalize_proxies():
                changed = True
            if getattr(self, "_any_sac_nocr", False) and not any(pm.is_creature() for pl in self.players
                                                                   for pm in pl.battlefield):
                for pl in self.players:
                    for pm in list(pl.battlefield):
                        if getattr(pm.card, "sac_no_creatures", False):
                            self.to_graveyard(pm, "sacrificio (sin criaturas)")
                            changed = True
            for _p in self.players:
                if not _p.citys_blessing and not _p.lost:
                    self._check_ascend(_p)
            # perdida por vida / veneno / dano de comandante
            for p in self.players:
                if p.lost:
                    continue
                _cant = self.cant_lose(p)
                _life_ok = _cant or any(getattr(pm.card, "no_life_loss", False)
                                        and not pm.abilities_off() for pm in p.battlefield)
                if _cant:
                    continue                      # Platinum Angel: no puede perder
                if ((p.life <= 0 and not _life_ok) or p.poison >= 10
                        or any(v >= 21 for v in p.cmdr_damage.values())) and self.lose_replaced(p):
                    changed = True
                    continue
                if (p.life <= 0 and not _life_ok) or p.poison >= 10:
                    p.lost = True
                    changed = True
                    self.log(f"{p.name} pierde (vida {p.life}, veneno {p.poison})")
                    self.emit("player_lost", loser=p)        # "whenever an opponent loses the game"
                    continue
                if any(v >= 21 for v in p.cmdr_damage.values()):
                    p.lost = True
                    changed = True
                    self.log(f"{p.name} pierde por dano de comandante")
                    self.emit("player_lost", loser=p)
            # comandante en un cementerio o exilio (de cualquiera: lo pudo robar otro)
            # o fuera de toda zona (efectos que exilian y no lo ubican): vuelve a la
            # zona de mando de su dueño. Antes un "exiliá todas las criaturas" o un
            # comandante robado que moría lo perdían para siempre.
            for p in self.players:
                if not p.lost and self._return_commander(p):
                    changed = True
            # el monarca que deja el juego: la corona pasa al jugador activo
            mon = getattr(self, "monarch", None)
            if mon is not None and mon.lost:
                ap = self.players[self.active_index]
                self.monarch = None
                if not ap.lost:
                    self.set_monarch(ap)
            # un jugador ELIMINADO deja el juego: todos sus objetos se van (regla
            # 800.4a). Así ninguna habilidad puede apuntar a sus cartas (campo,
            # cementerio, exilio) ni siguen activos sus efectos estáticos/disparos.
            for p in self.players:
                if not p.lost:
                    continue
                if p.battlefield or p.graveyard or p.exile or p.impulse or p.exile_play:
                    if p.battlefield:
                        changed = True          # sus estáticos/anthems dejan de aplicar
                    p.battlefield = []
                    p.graveyard = []
                    p.exile = []
                    p.impulse = []
                    p.exile_play = []
                    p.hand = []
                    p.library = []
                    p.command = []
            # contadores +1/+1 y -1/-1 se aniquilan de a pares
            for p in self.players:
                for perm in p.battlefield:
                    plus = perm.counters.get("+1/+1", 0)
                    minus = perm.counters.get("-1/-1", 0)
                    n = min(plus, minus)
                    if n:
                        perm.counters["+1/+1"] = plus - n
                        perm.counters["-1/-1"] = minus - n
                        changed = True
            # criaturas muertas: resistencia <= 0 muere SIEMPRE (no es destrucción);
            # el daño letal la destruye SALVO que sea indestructible.
            for p in self.players:
                for perm in list(p.battlefield):
                    if not perm.is_creature():
                        continue
                    if perm.toughness <= 0:
                        self.to_graveyard(perm, "resistencia 0")
                        changed = True
                    elif perm.damage >= perm.toughness and not perm.has("indestructible"):
                        if not self._umbra_save(perm) and not self.try_regenerate(perm):
                            self.to_graveyard(perm, "daño letal")
                        changed = True
            # planeswalkers sin lealtad
            for p in self.players:
                for perm in list(p.battlefield):
                    if (perm.is_planeswalker()
                            and perm.counters.get("loyalty", 0) <= 0):
                        self.to_graveyard(perm, "loyalty 0")
                        changed = True
            # estado: "cuando ~ no tenga contadores <X>, sacrifícala y crea <ficha>"
            # (Dark Depths -> Marit Lage). Se dispara una sola vez por permanente.
            for p in self.players:
                for perm in list(p.battlefield):
                    spec = getattr(perm.card, "sac_when_no_counter", None)
                    if not spec or getattr(perm, "_no_counter_fired", False):
                        continue
                    cname, tok = spec
                    if perm.counters.get(cname, 0) <= 0:
                        perm._no_counter_fired = True
                        self.to_graveyard(perm, f"sin contadores {cname}")
                        if tok:
                            import cards as _cards
                            _cards.make_token(
                                self, p, tok["name"], tok["power"], tok["toughness"],
                                kw=tuple(tok.get("keywords", ())),
                                subtypes=tuple(tok.get("subtypes", ())))
                            self.log(f"{p.name} crea {tok['name']} "
                                     f"{tok['power']}/{tok['toughness']}")
                        changed = True
            # Eldrazi: "when ~ is put into a graveyard from anywhere, shuffle it into its
            # owner's library" (Ulamog, Kozilek, Emrakul, Progenitus…)
            for p in self.players:
                back = [c for c in p.graveyard if getattr(c, "shuffle_from_gy", False)]
                if any(getattr(c, "shuffle_from_gy", None) == "all" for c in back):
                    back = list(p.graveyard)          # Kozilek/Ulamog: todo el cementerio
                if back:
                    for c in back:
                        p.graveyard.remove(c)
                        p.library.append(c)
                    self.rng.shuffle(p.library)
                    self.log(f"{', '.join(c.name for c in back)} se baraja en la biblioteca de {p.name}")
            # "When you control no Islands, sacrifice this creature" (Dandân, Serpents)
            for p in self.players:
                for perm in list(p.battlefield):
                    need = getattr(perm.card, "sac_without_land", None)
                    if need and not any(pm.card.is_land() and pm.has_subtype(need)
                                        for pm in p.battlefield):
                        self.log(f"{perm.name} se sacrifica (no controlás {need})")
                        self.to_graveyard(perm, "sin tierra requerida")
                        changed = True
            # aura sin huésped válido -> al cementerio (bestow: vuelve a ser criatura). Animate Dead
            # esperando que el humano elija la criatura todavía no tiene huésped: no se descarta.
            for p in self.players:
                for perm in list(p.battlefield):
                    subs = {s.lower() for s in perm.card.subtypes}
                    host = perm.enchanting
                    if "aura" in subs and getattr(perm.card, "_bestow", False):
                        if (host is None or host not in host.controller.battlefield
                                or not host.is_creature()):
                            self._unbestow(perm, "su huésped dejó el campo")
                            changed = True
                        continue
                    if "aura" in subs:
                        ep = getattr(perm, "enchanting_player", None)
                        if ep is not None:          # aura de JUGADOR (curse): vive mientras no pierda
                            if ep.lost:
                                self.to_graveyard(perm, "su jugador perdió")
                                changed = True
                            continue
                        if getattr(perm, "_awaiting_host", False) and host is None:
                            continue
                        if host is None or host not in host.controller.battlefield:
                            self.to_graveyard(perm, "aura sin objetivo")
                            changed = True
                    elif ("equipment" in subs or "equipment" in {s.lower() for s in perm.added_subtypes}) \
                            and host is not None:
                        # el equipo NO muere: si su criatura se fue, se desanexa
                        if host not in host.controller.battlefield:
                            perm.enchanting = None
                            changed = True
                    elif host is not None and "fortification" not in subs:
                        # dejó de ser Aura/Equipo (se transformó en criatura): se desanexa
                        perm.enchanting = None
                        changed = True
            # regla de legendarios: el controlador elige cuál conserva. El humano
            # decide (pending_choice); los bots conservan la "mejor" copia.
            human = getattr(self, "interactive_human", None)
            for p in self.players:
                by_name = {}
                if any(getattr(x.card, "no_legend_rule", False) and not x.abilities_off() for x in p.battlefield):
                    continue                     # "the legend rule doesn't apply to permanents you control"
                _nlt = any(getattr(x.card, "no_legend_rule_tokens", False) and not x.abilities_off()
                           for x in p.battlefield)   # "the legend rule doesn't apply to tokens you control"
                _lx = [x for x in p.battlefield if getattr(x.card, "legend_exempt", None) is not None
                       and not x.abilities_off()]
                for perm in list(p.battlefield):
                    if perm.card.is_legendary() and not (_nlt and perm.is_token) \
                            and not any(x.card.legend_exempt(perm) for x in _lx):
                        by_name.setdefault(perm.name, []).append(perm)
                for _name, dupes in by_name.items():
                    if len(dupes) < 2:
                        continue
                    if p is human and self.pending_choice is None:
                        self._legend_choice(p, dupes)   # se resuelve por elección
                    else:
                        keep = max(dupes, key=lambda x: (x.power, x.toughness))
                        for perm in dupes:
                            if perm is not keep:
                                self.to_graveyard(perm, "legend rule")
                                changed = True
        self._normalize_proxies()
        # "whenever a player loses the game" (Blood Tyrant): un aviso por jugador eliminado
        _ls = self.__dict__.setdefault("_lost_seen", set())
        for _p in self.players:
            if _p.lost and _p.name not in _ls:
                _ls.add(_p.name)
                if self.listens("player_loses"):
                    self.emit("player_loses", player=_p)

    def _legend_choice(self, p: "Player", dupes: list):
        """El humano elige cuál copia legendaria conserva; el resto va al cementerio."""
        keep_list = list(dupes)

        def _apply(idx):
            keep = keep_list[idx] if idx is not None and 0 <= idx < len(keep_list) else keep_list[0]
            for perm in keep_list:
                if perm is not keep and perm in p.battlefield:
                    self.to_graveyard(perm, "legend rule")
            self.sba()

        self.pending_choice = {
            "kind": "legend",
            "prompt": f"Tenés {len(dupes)} copias de {dupes[0].name}: elegí cuál conservás "
                      f"(las otras van al cementerio).",
            "options": [{"i": i, "name": f"{d.name} ({d.power}/{d.toughness})"}
                        for i, d in enumerate(dupes)],
            "allow_none": False, "_apply": _apply,
        }

    # -- lanzar hechizos -------------------------------------------------- #
    def _free_once_src(self, player, card):
        """"Once during each of your turns, you may cast a spell from your hand or the top of
        your library without paying its mana cost": el permanente que lo permite (o None)."""
        if card.is_land() or self.ap() is not player:
            return None
        if not (card in player.hand or (player.library and player.library[-1] is card)):
            return None
        for pm in player.battlefield:
            if getattr(pm.card, "free_cast_once_turn", False) and not pm.abilities_off() \
                    and getattr(pm, "_free_once_turn", None) != self.turn:
                if player is not getattr(self, "interactive_human", None) and _cmc_card(card) < 3:
                    return None              # el bot guarda el lanzamiento gratis para algo caro
                return pm
        return None

    def effective_cost(self, player: "Player", card: Card, from_command: bool = False):
        """Coste a pagar de verdad: impuesto de comandante, reducciones ("cuesta {N}
        menos", "{1} menos por cada criatura…", descuentos de permanentes) e
        impuestos (stax). La IA y /play lo usan para saber qué es lanzable."""
        cost = card.cost
        if cost is None:
            return None
        if getattr(card, "_free_turn", None) == self.turn and getattr(card, "_free_for", None) is player:
            return Cost(0, ())               # "you may cast it without paying its mana cost" (este turno)
        card.__dict__.pop("_free_once_by", None)
        _fo = self._free_once_src(player, card)
        if _fo is not None:                  # One with the Multiverse: una vez por turno, gratis
            card._free_once_by = _fo
            return Cost(0, ())
        # surge / spectacle / prowl: coste alternativo si se cumple la condición
        # (solo sobre el coste impreso: no cuando ya se lanza por otro coste)
        card._alt_kind = None
        for _kind, alt, cond in (getattr(card, "alt_costs", None) or ()):
            if card.cost is getattr(card, "_printed_cost", None) and alt.cmc < cost.cmc:
                try:
                    if cond(self, player, card):
                        cost = alt
                        card._alt_kind = _kind
                except Exception:  # noqa: BLE001
                    pass
        # costes alternativos OTORGADOS por permanentes (`card.alt_cost_grant(game, fuente, jugador,
        # hechizo) -> Cost`: As Foretold, Fist of Suns, Rooftop Storm…), solo sobre el coste impreso
        card.__dict__["_alt_grant"] = None
        if getattr(self, "_any_alt_grant", False) and card._alt_kind is None \
                and card.cost is card.__dict__.get("_mc_printed", card.cost):
            for _src in list(player.battlefield):
                _f = getattr(_src.card, "alt_cost_grant", None)
                if _f is None or _src.abilities_off():
                    continue
                _alt = _f(self, _src, player, card)
                if _alt is not None and (_alt.cmc < cost.cmc or (not player.can_pay(cost) and player.can_pay(_alt))):
                    cost = _alt
                    card.__dict__["_alt_grant"] = _src
        # costes alternativos NO de maná otorgados (Demon of Fate's Design: "cast an enchantment
        # spell by paying life equal to its mana value"): grant_alt_cost(game, src, player, card)
        # -> (tipo_no_maná, Cost) | None
        for _gpm in (player.battlefield if card.__dict__.get("_alt_grant") is None else ()):
            _ga = getattr(_gpm.card, "grant_alt_cost", None)
            if _ga is None or _gpm.abilities_off() or card.cost is not getattr(card, "_printed_cost", card.cost):
                continue
            try:
                _gr = _ga(self, _gpm, player, card)
            except Exception:  # noqa: BLE001
                _gr = None
            if _gr and _gr[1].cmc < cost.cmc:
                cost = _gr[1]
                card._alt_kind = _gr[0]
                card._alt_src = _gpm
        # "si controlás un comandante, podés lanzarlo sin pagar su coste de maná"
        if getattr(card, "free_with_commander", False) and any(
                player.is_commander(pm.card) for pm in player.battlefield):
            return Cost(generic=0, pips=())
        extra = player.tax_for(card) if from_command else 0
        red = (getattr(card, "cost_reduction", 0) or 0) + self._static_cost_reduction(player, card)
        fn = getattr(card, "cost_reduction_fn", None)
        if fn is not None:
            red += fn(self, player)
        tax = self._static_cost_increase(player, card)      # stax: "cuesta {N} más"
        ft = getattr(card, "flash_tax", None)
        if ft is not None and getattr(self, "_fast_cast", None) is player:
            tax += ft.cmc                # "as though it had flash if you pay {N} more"
        if getattr(self, "_any_pip_discount", False):
            # "cost {W}{U}{B}{R}{G} less … reduces only the amount of colored mana" (Morophon)
            _pips = list(cost.pips)
            for _src in list(player.battlefield):
                _f = getattr(_src.card, "spell_pip_discount", None)
                if _f is None or _src.abilities_off():
                    continue
                for _c in (_f(self, _src, player, card) or ()):
                    if _c in _pips:
                        _pips.remove(_c)
            if len(_pips) != len(cost.pips):
                cost = Cost(generic=cost.generic, pips=tuple(_pips))
        if card.__dict__.get("_any_mana") and cost.pips:
            # "mana of any type can be spent to cast that spell" (Gonti): los símbolos de color se pagan con cualquiera
            cost = Cost(generic=cost.generic + len(cost.pips), pips=())
        if extra or red or tax:
            return Cost(generic=max(0, cost.generic + extra - red + tax), pips=cost.pips)
        return cost

    def cast(self, player: "Player", card: Card, from_command: bool = False,
             targets=None, chosen_modes=None, x_value=None):
        prev = getattr(self, "_targeting_src", None)
        self._targeting_src = card         # protección: los objetivos se validan contra este hechizo
        _ppf = player.__dict__.get("_paying_for")
        player.__dict__["_paying_for"] = card
        prev_ctx = player.__dict__.get("_pay_ctx")
        player._pay_ctx = card             # para qué se paga (maná restringido: Smokebraider)
        try:
            return self._cast_impl(player, card, from_command, targets, chosen_modes, x_value)
        finally:
            self._targeting_src = prev
            player.__dict__["_paying_for"] = _ppf
            player._pay_ctx = prev_ctx

    def _cast_impl(self, player: "Player", card: Card, from_command: bool = False,
                   targets=None, chosen_modes=None, x_value=None):
        if getattr(player, "epic_locked", False):
            return False                 # epic: no podés lanzar hechizos por el resto
        if player.__dict__.get("_no_cast_lock", False):
            return False                 # "you can't cast spells until your next turn" (Innocuous Researcher)
        if getattr(self, "_combat_on", False) and any(
                (getattr(pm.card, "no_cast_combat", None) == "all"
                 or (getattr(pm.card, "no_cast_combat", None) == "opp" and pl is not player))
                and not pm.abilities_off() for pl in self.players for pm in pl.battlefield):
            return False                 # Marisi / Basandra: no se lanzan hechizos durante el combate
        _lim = [getattr(pm.card, "spell_limit", 0) for pl in self.players for pm in pl.battlefield
                if getattr(pm.card, "spell_limit", 0) and not pm.abilities_off()]
        if _lim and getattr(player, "spells_cast_turn", 0) >= min(_lim):
            return False                 # Rule of Law / Arcane Laboratory
        for _pl in self.players:              # Meddling Mage / Nevermore: nombre elegido
            for _pm in _pl.battlefield:
                _nl = getattr(_pm.card, "name_lock_cast", None)
                if _nl and getattr(_pm, "chosen_name", None) == card.name and not _pm.abilities_off() \
                        and (_nl == "all" or _pl is not player):
                    return False
        if card.is_creature() and any(getattr(pm.card, "self_no_creature_cast", False) and not pm.abilities_off()
                                      for pm in player.battlefield):
            return False                 # "you can't cast creature spells"
        if self.cast_banned(player, card):
            return False                 # "players can't cast spells of the chosen type"
        if not card.is_creature() and any(getattr(pm.card, "self_no_noncreature_cast", False)
                                          and not pm.abilities_off() for pm in player.battlefield):
            return False                 # "you can't cast noncreature spells"
        if any(getattr(pm.card, "self_spell_limit", 0) and not pm.abilities_off()
               and getattr(player, "spells_cast_turn", 0) >= pm.card.self_spell_limit
               for pm in player.battlefield):
            return False                 # "you can't cast more than one spell each turn"
        if getattr(self, "_any_cast_forbid", False) and any(
                getattr(pm.card, "cast_forbid", None) is not None and not pm.abilities_off()
                and pm.card.cast_forbid(self, pm, player, card) for pl in self.players for pm in pl.battlefield):
            return False                 # "each opponent who attacked this turn can't cast spells" (genérico)
        for _nc in list(getattr(self, "_no_cast_types", None) or ()):
            _types, _valid = _nc
            if not _valid(self):
                self._no_cast_types.remove(_nc)
            elif card.types & _types:
                return False             # "players can't cast creature or planeswalker spells until …"
        if getattr(card, "gy_target_only", False) and not self.gy_targetable():
            return False                 # sus únicos objetivos serían cartas en cementerios
        _coi = getattr(card, "cast_only_if", None)
        if _coi is not None:
            try:
                if not _coi(self, player):
                    return False         # "cast this spell only if …"
            except Exception:  # noqa: BLE001
                return False
        _act = self.players[self.active_index] if self.players else None
        _cz = getattr(card, "_cast_zone", None)
        for _q in self.players:
            for _pm in _q.battlefield:
                if _pm.abilities_off():
                    continue
                _ngc = getattr(_pm.card, "no_gy_cast", None)
                if _ngc and _cz in ("graveyard", "library") and (_ngc == "all" or _q is not player):
                    return False         # Grafdigger's Cage
                if getattr(_pm.card, "abolisher", None) is not None and _q is not player and _act is _q:
                    return False         # Grand Abolisher: no lanzan hechizos en tu turno
        if (self.stack or getattr(self, "_fast_cast", None) is player or _act is not player) and any(
                getattr(pm.card, "opp_sorcery_only", False) and not pm.abilities_off()
                for _o in self.opponents(player) for pm in _o.battlefield):
            return False                 # "each opponent can cast spells only any time they could cast a sorcery"
        for _o in self.opponents(player):
            if getattr(_o, "silence_turn", None) == self.turn:
                return False             # "your opponents can't cast spells this turn"
            if _o is _act and any(getattr(pm.card, "opp_no_cast_your_turn", False)
                                  and not pm.abilities_off()
                                  and (not getattr(pm.card, "ncast_attached", False)
                                       or getattr(pm, "enchanting", None) is not None)
                                  for pm in _o.battlefield):
                return False             # "your opponents can't cast spells during your turn"
        cost = card.cost
        # impuesto de comandante + reducciones + stax
        pay_cost = self.effective_cost(player, card, from_command)
        if pay_cost is not None and targets and getattr(self, "_any_cost_mod_target", False):
            # "spells (your opponents) cast that target X cost {N} more/less" (`card.cost_mod_target`)
            _tm = 0
            for _pl in self.players:
                for _src in _pl.battlefield:
                    _f = getattr(_src.card, "cost_mod_target", None)
                    if _f is not None and not _src.abilities_off():
                        _tm += _f(self, _src, player, card, list(targets)) or 0
            if _tm:
                pay_cost = Cost(generic=max(0, pay_cost.generic + _tm), pips=pay_cost.pips)
        # hechizos con {X}: se elige X = maná sobrante tras pagar el coste base.
        # X se guarda EN ESTE lanzamiento (cast_x) y se expone como game.spell_x
        # solo mientras resuelve: antes era global, así que un hechizo lanzado en
        # respuesta lo pisaba (la Hydra entraba 0/0) y una criatura reanimada
        # después recibía la X del último hechizo.
        cast_x = 0
        if getattr(card, "x_spell", False) and cost is not None:
            base = pay_cost if pay_cost is not None else cost
            xc = max(1, getattr(card, "x_count", 1))   # {X}{X}... -> xc maná por X
            # X elegido (humano) o, si no, el máximo pagable (auto para bots)
            x = (x_value if x_value is not None
                 else max(0, (player.available_mana() - base.cmc) // xc))
            x = max(0, x)
            _xmf = getattr(card, "x_max_fn", None)
            if _xmf is not None:
                x = min(x, _xmf(self, player))     # "X can't be greater than …"
            _ad = getattr(card, "additional_cost", None) or {}
            if _ad.get("pay_life_x"):
                x = min(x, max(0, player.life - 1))        # pagar X vida
            if _ad.get("discard_x"):
                x = min(x, sum(1 for c in player.hand if c is not card))
            if _ad.get("exile_gy_x"):
                x = min(x, sum(1 for c in player.graveyard if c is not card))   # Skeletal Scrying
            if x:
                cast_x = x
                pay_cost = Cost(generic=base.generic + x * xc, pips=base.pips)
                self.log(f"{player.name} elige X = {x} para {card.name}")
        # reducciones dinámicas: affinity (artefactos), convoke (girar criaturas),
        # delve (exiliar del cementerio). Bajan el genérico y consumen recursos.
        convoke_tap, delve_n = [], 0
        tags = getattr(card, "tags", set()) or set()
        wb = getattr(card, "waterbend_req", 0) or 0
        if wb and pay_cost is not None:
            pay_cost = Cost(generic=pay_cost.generic + wb, pips=pay_cost.pips)
        if pay_cost is not None and ((tags & {"affinity_art", "convoke", "delve", "improvise"}) or wb):
            gen = pay_cost.generic
            if wb:                       # waterbend: girar artefactos/criaturas, cada uno paga {1}
                tappers = sorted((pm for pm in player.battlefield if not pm.tapped and (
                    pm.is_creature() or "artifact" in pm.card.types)),
                    key=lambda pm: (pm.card.produces is not None, pm.is_creature()))
                use = min(gen, wb, len(tappers))
                convoke_tap = tappers[:use]
                gen -= use
            if "affinity_art" in tags:
                arts = sum(1 for pm in player.battlefield if "artifact" in pm.card.types)
                gen = max(0, gen - arts)
            if "convoke" in tags:
                # primero las criaturas que NO dan maná: girar un elfo de maná para
                # convoke o como fuente paga lo mismo, pero no puede hacer ambas
                creqs = sorted((pm for pm in player.battlefield
                                if pm.is_creature() and not pm.tapped),
                               key=lambda pm: pm.card.produces is not None)
                use = min(gen, len(creqs))
                convoke_tap = creqs[:use]
                gen -= use
            if "improvise" in tags:      # como convoke pero girando ARTEFACTOS
                arts = sorted((pm for pm in player.battlefield
                               if "artifact" in pm.card.types and not pm.tapped
                               and pm not in convoke_tap),
                              key=lambda pm: pm.card.produces is not None)
                use = min(gen, len(arts))
                convoke_tap += arts[:use]
                gen -= use
            if "delve" in tags:
                delve_n = min(gen, len(player.graveyard))
                gen -= delve_n
            pay_cost = Cost(generic=gen, pips=pay_cost.pips)
        # Entwine: si se eligieron TODOS los modos de una carta modal, se suma el coste.
        ent = getattr(card, "_entwine_cost", 0) or 0
        if (ent and pay_cost is not None and chosen_modes
                and getattr(card, "modes", None)
                and len(set(chosen_modes)) >= len(card.modes)):
            pay_cost = Cost(generic=pay_cost.generic + ent, pips=pay_cost.pips)
        # Strive: "cuesta {X} más por cada objetivo más allá del primero"
        _sv = getattr(card, "strive_cost", None)
        if _sv is not None and pay_cost is not None and targets and len(targets) > 1:
            _ex = len(targets) - 1
            pay_cost = Cost(generic=pay_cost.generic + _sv.generic * _ex, pips=tuple(pay_cost.pips) + tuple(_sv.pips) * _ex)
        # Kicker: coste adicional OPCIONAL; si se paga, se resuelve el bono "if kicked".
        card._kicked = False
        kick = getattr(card, "_kicker_cost", 0) or 0
        card._kick_n = 0
        if kick and pay_cost is not None and getattr(card, "_multikicker", False):
            # Multikicker: se paga {N} adicional cualquier cantidad de veces
            n_max = 0
            while n_max < 12 and player.can_pay(Cost(generic=pay_cost.generic + kick * (n_max + 1), pips=pay_cost.pips)):
                n_max += 1
            hp = self._hpref(player)
            if hp is not None and "kicker" in hp:
                want = hp["kicker"]
                n = int(want) if isinstance(want, int) and not isinstance(want, bool) else (n_max if want else 0)
            else:
                cap = getattr(card, "_multikick_cap", None)
                n = cap(self, player) if cap is not None else n_max
            n = max(0, min(n, n_max))
            if n:
                pay_cost = Cost(generic=pay_cost.generic + kick * n, pips=pay_cost.pips)
                card._kicked = True
                card._kick_n = n
        elif kick and pay_cost is not None:
            k_cost = Cost(generic=pay_cost.generic + kick, pips=pay_cost.pips)
            if player.can_pay(k_cost) and self._hopt(player, "kicker"):
                pay_cost = k_cost
                card._kicked = True
                card._kick_n = 1
        card._kick_victims = None
        _ks = getattr(card, "_kicker_sac", None)
        if _ks and not card._kicked and self._hopt(player, "kicker"):
            _n, _k = _ks
            _vic = self._sacrifice_candidates(player, _k, _n)
            _lands = sum(1 for pm in player.battlefield if pm.card.is_land())
            # bot: solo si sobra (tierras de más o fichas/criaturas chicas)
            if len(_vic) >= _n and not any(player.is_commander(v.card) for v in _vic) and (
                    _k != "land" or _lands - _n >= 6) and all(
                    v.card.is_land() or v.is_token or (v.is_creature() and v.power <= 2)
                    or not v.is_creature() for v in _vic):
                card._kicked = True
                card._kick_victims = _vic
        card._kick_tappers = None
        _ktp = getattr(card, "_kicker_tap", None)     # "Kicker—Tap an untapped Vampire you control"
        if _ktp and not card._kicked and self._hopt(player, "kicker"):
            _tp = sorted([pm for pm in player.battlefield if not pm.tapped and _ktp[1](pm)],
                         key=lambda pm: (pm.attacking is not None, pm.power))
            if len(_tp) >= _ktp[0]:
                card._kicked = True
                card._kick_n = 1
                card._kick_tappers = _tp[:_ktp[0]]
        # Buyback: coste adicional de maná; si se paga, la carta vuelve a la mano al
        # resolver. Auto: se paga si el jugador puede afrontar coste base + buyback.
        card._buyback_used = False
        bb = getattr(card, "_buyback_cost", 0) or 0
        if bb and pay_cost is not None:
            bb_cost = Cost(generic=pay_cost.generic + bb, pips=pay_cost.pips)
            if player.can_pay(bb_cost) and self._hopt(player, "buyback"):
                pay_cost = bb_cost
                card._buyback_used = True
        # Fuse: lanzar ambas mitades de una carta partida desde la mano.
        card._fused = False
        _bf = getattr(card, "back_face", None)
        if (getattr(card, "fuse", False) and _bf is not None and _bf.cost is not None and pay_cost is not None
                and card in player.hand and _bf.on_cast_resolve is not None):
            fc = Cost(generic=pay_cost.generic + _bf.cost.generic, pips=pay_cost.pips + _bf.cost.pips)
            if player.can_pay(fc) and self._hopt(player, "fuse"):
                pay_cost = fc
                card._fused = True
        # Spree: cada modo elegido suma su coste. Escalate: cada modo extra suma.
        if pay_cost is not None and chosen_modes:
            sc = getattr(card, "spree_costs", None)
            if sc:
                for mi in set(chosen_modes):
                    if 0 <= mi < len(sc) and sc[mi] is not None:
                        pay_cost = Cost(generic=pay_cost.generic + sc[mi].generic,
                                        pips=pay_cost.pips + sc[mi].pips)
            if getattr(card, "escalate_tap", False) and len(set(chosen_modes)) > 1:
                # Collective Effort: cada modo extra = girar una criatura tuya sin girar
                _pool = sorted([pm for pm in player.creatures() if not pm.tapped], key=lambda x: x.power)
                _k = min(len(set(chosen_modes)) - 1, len(_pool))
                chosen_modes = list(dict.fromkeys(chosen_modes))[:_k + 1]
                for pm in _pool[:_k]:
                    pm.tapped = True
            ec = getattr(card, "escalate_cost", None)
            if ec is not None and len(set(chosen_modes)) > 1:
                k = len(set(chosen_modes)) - 1
                pay_cost = Cost(generic=pay_cost.generic + ec.generic * k,
                                pips=pay_cost.pips + ec.pips * k)
        # Splice onto Arcane: otras cartas de la mano con splice suman su efecto
        card._spliced = []
        if pay_cost is not None and "arcane" in {x.lower() for x in card.subtypes}:
            for sp in list(player.hand):
                spc = getattr(sp, "splice_cost", None)
                if sp is card or spc is None:
                    continue
                trial = Cost(generic=pay_cost.generic + spc.generic, pips=pay_cost.pips + spc.pips)
                if player.can_pay(trial) and sp.on_cast_resolve is not None:
                    pay_cost = trial
                    card._spliced.append(sp)
        # Offspring {N} / Squad {N}: costes adicionales opcionales (auto si alcanza):
        # al entrar crea 1 copia 1/1 (offspring) o una copia por pago (squad).
        card._offspring_paid = False
        card._squad_n = 0
        _sqx = getattr(card, "squad_exile", 0) or 0       # "Squad—Exile four cards from your graveyard"
        if _sqx:
            _gyq = [c for c in player.graveyard if c is not card]
            _nq = min(3, len(_gyq) // _sqx)
            for _ in range(_nq):
                for c in sorted([c for c in player.graveyard if c is not card],
                                key=lambda c: (c.is_creature(), _cmc_card(c)))[:_sqx]:
                    player.graveyard.remove(c)
                    player.exile.append(c)
                card._squad_n += 1
            if _nq:
                self.log(f"{player.name} paga squad {_nq} vez(ces) exiliando del cementerio")
        for _attr in ("offspring_cost", "squad_cost"):
            oc = getattr(card, _attr, None)
            if oc is None and _attr == "offspring_cost" and card.is_creature():
                oc = next((pm.card.grant_offspring for pm in player.battlefield     # Zinnia: "creature spells you
                           if getattr(pm.card, "grant_offspring", None) is not None  # cast gain offspring {2}"
                           and not pm.abilities_off()), None)
            if oc is None or pay_cost is None:
                continue
            reps_ = 1 if _attr == "offspring_cost" else 3
            for _ in range(reps_):
                trial = Cost(generic=pay_cost.generic + oc.generic, pips=pay_cost.pips + oc.pips)
                if not player.can_pay(trial):
                    break
                pay_cost = trial
                if _attr == "offspring_cost":
                    card._offspring_paid = True
                else:
                    card._squad_n += 1
        # Replicate {N}: se paga cuantas veces se pueda (auto); cada pago copia el
        # hechizo. Se suma al genérico y se anota el número de copias.
        card._replicate_copies = 0
        card._replicate_tappers = []
        _rtp = getattr(card, "_replicate_tap", None)     # "Replicate—Tap an untapped <tipo> you control"
        if isinstance(_rtp, str):
            _rtp = (lambda pm, _s=_rtp: pm.is_creature() and pm.has_subtype(_s))
        if _rtp:
            _rp = sorted([pm for pm in player.battlefield if not pm.tapped and _rtp(pm)],
                         key=lambda pm: (pm.attacking is not None, pm.power))
            _hpr = self._hpref(player)
            _nr = len(_rp) if _hpr is None or "replicate" not in _hpr else max(0, min(len(_rp), int(_hpr["replicate"] or 0)))
            card._replicate_tappers = _rp[:_nr]
            card._replicate_copies = _nr
        rep = getattr(card, "_replicate_cost", 0) or 0
        _repc = getattr(card, "replicate_full", None)       # replicate con coste de color
        if _repc is None and not rep:
            for _src in list(player.battlefield):
                _f = getattr(_src.card, "replicate_grant", None)
                if _f is not None and not _src.abilities_off():
                    _repc = _f(self, _src, player, card) or _repc
        if _repc is not None and pay_cost is not None:
            _k = 0
            while _k < 10 and player.can_pay(Cost(generic=pay_cost.generic + _repc.generic * (_k + 1),
                                                  pips=tuple(pay_cost.pips) + tuple(_repc.pips) * (_k + 1))):
                _k += 1
            if _k:
                pay_cost = Cost(generic=pay_cost.generic + _repc.generic * _k,
                                pips=tuple(pay_cost.pips) + tuple(_repc.pips) * _k)
                card._replicate_copies = _k
        if rep and pay_cost is not None:
            remaining = player.available_mana() - pay_cost.cmc
            copies = max(0, remaining // rep) if rep else 0
            if copies:
                pay_cost = Cost(generic=pay_cost.generic + rep * copies, pips=pay_cost.pips)
                card._replicate_copies = copies
        # lo girado para convoke/improvise no puede además girarse por maná
        excl = set(convoke_tap)
        # costes adicionales/opcionales genéricos: `card.opt_cost(game, jugador, hechizo, coste)` del
        # propio hechizo y `card.spell_opt_cost(game, fuente, jugador, hechizo, coste)` de permanentes
        # -> None (no se puede lanzar) o (±genérico, pagar()) (Gorex, Chorus, reveal…)
        _opt_pay = []
        if pay_cost is not None:
            _ocs = [(getattr(card, "opt_cost", None), None)] + [
                (getattr(_s.card, "spell_opt_cost", None), _s) for _s in list(player.battlefield)
                if not _s.abilities_off()]
            for _oc, _s in _ocs:
                if _oc is None:
                    continue
                _r = _oc(self, player, card, pay_cost) if _s is None else _oc(self, _s, player, card, pay_cost)
                if _r is None:
                    if _s is None:
                        return False
                    continue
                _d, _pf = _r
                if _d:
                    pay_cost = Cost(generic=max(0, pay_cost.generic + _d), pips=pay_cost.pips)
                if _pf is not None:
                    _opt_pay.append(_pf)
        if not player.can_pay(pay_cost, exclude=excl):
            return False
        # Casualty N / Bargain: sacrificios OPCIONALES (auto: solo fichas o lo de
        # menor valor que no sea el comandante).
        card._casualty_copy = False
        card._bargained = False
        cas_victim = barg_victim = None
        _hp = self._hpref(player)
        _cas = self.casualty_of(player, card)
        if _cas and _hp is not None and "casualty" in _hp:
            v = _hp.get("casualty")
            if v is not None and v in player.battlefield and v.power >= _cas:
                cas_victim = v
        elif _cas:
            cands = [pm for pm in player.creatures() if pm.power >= _cas
                     and not player.is_commander(pm.card) and pm.card is not card]
            cands = [pm for pm in cands if pm.is_token or pm.power + pm.toughness <= 4]
            if cands:
                cas_victim = min(cands, key=lambda pm: (not pm.is_token,
                                                        pm.power + pm.toughness))
        if getattr(card, "bargain", False) and _hp is not None and "bargain" in _hp:
            v = _hp.get("bargain")
            if v is not None and v in player.battlefield and v is not cas_victim:
                barg_victim = v
        elif getattr(card, "bargain", False):
            cands = [pm for pm in player.battlefield if pm.is_token or (
                not pm.is_creature() and not pm.card.is_land()
                and ({"artifact", "enchantment"} & pm.card.types)
                and not player.is_commander(pm.card))]
            cands = [pm for pm in cands if pm is not cas_victim
                     and (pm.is_token or pm.card.produces is None)]
            if cands:
                barg_victim = min(cands, key=lambda pm: (not pm.is_token,
                                                         _cmc_card(pm.card)))
        # coste adicional al lanzar (pagar vida / descartar / sacrificar): se
        # VALIDA todo antes de pagar nada; si falta algo, el hechizo no se lanza
        # (antes se lanzaba igual sin víctima, o el sacrificio se llevaba la fuente
        # de maná y el pago fallaba en silencio: el hechizo salía gratis).
        add = getattr(card, "additional_cost", None) or {}
        victim = None
        if add:
            if add.get("pay_life") and player.life < add["pay_life"]:
                return False
            n_disc = add.get("discard", 0) or 0
            if n_disc and sum(1 for c in player.hand if c is not card) < n_disc:
                return False
            exg = add.get("exile_gy")
            if exg:
                _n, _k = exg
                gy_ok = [c for c in player.graveyard if (not _k or
                         (_k == "creature" and c.is_creature()) or
                         (_k == "instant or sorcery" and {"instant", "sorcery"} & c.types))]
                if len(gy_ok) < _n:
                    return False
            if add.get("sacrifice_n"):
                if sum(1 for pm in player.creatures() if pm.card is not card
                       and not player.is_commander(pm.card)) < add["sacrifice_n"]:
                    return False
            if add.get("sacrifice_nk"):
                _nk, _kk = add["sacrifice_nk"]
                if sum(1 for pm in player.battlefield if (_kk == "permanent" or _kk in pm.card.types)
                       and not player.is_commander(pm.card)) < _nk:
                    return False
            if add.get("bounce_own") or add.get("exile_own"):
                _bk = add.get("bounce_own") or add.get("exile_own")
                if sum(1 for pm in player.battlefield if self._addcost_kind_ok(pm, _bk, card, player)) \
                        < (add.get("bounce_n") or 1):
                    return False
            card._beheld = False
            card._behold_exile = None
            if add.get("behold"):
                _bk, _balt, _bopt, _bex = add["behold"]
                _bh = [c for c in player.hand if c is not card and (
                    _bk in c.types or any(s.lower() == _bk for s in c.subtypes))]
                _bb = [pm for pm in player.battlefield if _bk in pm.card.types or pm.has_subtype(_bk)]
                if _bh or _bb:
                    card._beheld = True          # "a <tipo> was beheld"
                    if _bex:
                        card._behold_exile = _bh[0] if _bh else min(_bb, key=lambda x: _cmc_card(x.card))
                elif _balt is not None and pay_cost is not None:
                    pay_cost = Cost(generic=pay_cost.generic + _balt.generic,
                                    pips=tuple(pay_cost.pips) + tuple(_balt.pips))
                elif not _bopt:
                    return False
            if add.get("reveal"):
                _rk = add["reveal"]
                if not any(c is not card and (_rk in c.types or any(s.lower() == _rk for s in c.subtypes)
                                              or (_rk == "colorless" and not c.identity()))
                           for c in player.hand):
                    return False
            if add.get("tap_n"):
                _tn, _tq, _tk = add["tap_n"]
                if len(self._addcost_tappers(player, card, _tq, _tk, excl)) < _tn:
                    return False
            if add.get("minus_ctr") and not any(pm.card is not card for pm in player.creatures()):
                return False
            if add.get("blight_or"):
                if not any(pm.card is not card for pm in player.creatures()) and pay_cost is not None:
                    _bc = add["blight_or"][1]
                    pay_cost = Cost(generic=pay_cost.generic + _bc.generic, pips=tuple(pay_cost.pips) + tuple(_bc.pips))
                    card._blight_paid_mana = True
                else:
                    card._blight_paid_mana = False
            if add.get("sacrifice"):
                creqs = self.addcost_sac_pool(player, card)
                if not creqs:
                    return False
                victim = min(creqs, key=lambda c: (not c.is_token, c.card.is_land(),
                                                   c.power + c.toughness if c.is_creature() else 0,
                                                   _cmc_card(c.card)))
                if _hp and _hp.get("sac") and _hp["sac"][0] in creqs:
                    victim = _hp["sac"][0]           # el humano eligió qué sacrificar
        # maná primero: una fuente girada (p. ej. un elfo) igual puede sacrificarse
        if not player.pay(pay_cost, exclude=excl):
            return False
        for _pf in _opt_pay:
            _pf()
        _ag = card.__dict__.pop("_alt_grant", None)
        if _ag is not None and getattr(_ag.card, "alt_cost_used", None) is not None:
            _ag.card.alt_cost_used(self, _ag, player, card)     # "once each turn" / pagar energía
        card._mana_spent = pay_cost.cmc if pay_cost is not None else 0
        card._phy_life = getattr(player, "_last_phy_life", 0) or 0     # compleated
        card._colors_spent = list(getattr(player, "_last_plan_colors", []) or [])
        card._mana_sources = list(getattr(player, "_last_plan_perms", []) or [])
        card._treasure_spent = bool(getattr(player, "_last_plan_treasure", False)) and bool(pay_cost and pay_cost.cmc)
        card._art_mana_spent = getattr(player, "_last_plan_art", 0) or 0   # maná de fuentes artefacto (Coin of Mastery)
        # Solar Array: "when you next cast an artifact spell this turn, that spell gains sunburst"
        if getattr(player, "_solar_turn", None) == self.turn and "artifact" in card.types:
            card._sunburst_grant = True
            player._solar_turn = None
        _bx = getattr(card, "_behold_exile", None)
        if _bx is not None:                       # "behold a <tipo> and exile it"
            card._behold_exile = None
            if _bx in player.hand:
                player.hand.remove(_bx)
                player.exile.append(_bx)
            elif _bx in player.battlefield:
                self.exile_permanent(_bx) if hasattr(self, "exile_permanent") else None
        for _v in (getattr(card, "_rep_tap_victims", None) or ()):
            _v.tapped = True                     # replicate pagado girando criaturas
        _ftp = getattr(card, "flash_tap", None)
        if _ftp is not None and getattr(self, "_fast_cast", None) is player and "flash" not in card.keywords:
            for _v in [pm for pm in player.battlefield if not pm.tapped and _ftp[1](pm)][:_ftp[0]]:
                _v.tapped = True                 # coste del destello: girar N criaturas
        for _v in (getattr(card, "_kick_victims", None) or ()):
            if _v in _v.controller.battlefield:
                self.to_graveyard(_v, "kicker (sacrificio)")
        for _v in list(getattr(card, "_kick_tappers", None) or ()) + list(getattr(card, "_replicate_tappers", None) or ()):
            if _v in _v.controller.battlefield and not _v.tapped:
                _v.tapped = True
                self.log(f"{player.name} gira {_v.name} (kicker)")
                self._push_self_trigger(_v, "becomes_tapped", "se gira")
        _ak = getattr(card, "_alt_kind", None)
        if isinstance(_ak, tuple):               # coste alternativo NO de maná
            self._pay_alt_nonmana(player, card, _ak)
        if add.get("exile_gy"):                  # "exile N (creature) cards from your graveyard"
            _n, _k = add["exile_gy"]
            gy_ok = [c for c in player.graveyard if (not _k or
                     (_k == "creature" and c.is_creature()) or
                     (_k == "instant or sorcery" and {"instant", "sorcery"} & c.types))]
            for c in sorted(gy_ok, key=lambda c: c.cost.cmc if c.cost else 0)[:_n]:
                player.graveyard.remove(c)
                player.exile.append(c)
        if add.get("sacrifice_nk"):              # "sacrifice N lands/artifacts"
            _nk, _kk = add["sacrifice_nk"]
            vs = sorted([pm for pm in player.battlefield if (_kk == "permanent" or _kk in pm.card.types)
                         and not player.is_commander(pm.card)],
                        key=lambda pm: (not pm.is_token, pm.tapped is False, _cmc_card(pm.card)))[:_nk]
            for v in vs:
                self.to_graveyard(v, "coste: sacrificio")
        for _key in ("bounce_own", "exile_own"):
            if add.get(_key):
                pool = sorted([pm for pm in player.battlefield if self._addcost_kind_ok(pm, add[_key], card, player)],
                              key=lambda pm: (not pm.is_token, not (pm.card.is_land() and pm.tapped), _cmc_card(pm.card)))
                for v in pool[:(add.get("bounce_n") or 1) if _key == "bounce_own" else 1]:
                    if _key == "bounce_own":
                        player.battlefield.remove(v)
                        if not v.is_token:
                            player.hand.append(getattr(v.card, "_real", None) or v.card)
                        self.log(f"{player.name} devuelve {v.name} a la mano (coste)")
                    else:
                        self.exile_permanent(v, "coste")
        if add.get("tap_n"):                     # "tap N untapped creatures you control"
            _tn, _tq, _tk = add["tap_n"]
            for pm in self._addcost_tappers(player, card, _tq, _tk, None)[:_tn]:
                pm.tapped = True
            self.log(f"{player.name} gira {_tn} permanente(s) como coste de {card.name}")
        if add.get("minus_ctr"):                 # "put a -1/-1 counter on a creature you control"
            pool = [pm for pm in player.creatures() if pm.card is not card]
            if pool:
                pm = min(pool, key=lambda x: (not x.is_token, x.toughness <= 1, x.power + x.toughness))
                self.add_counters(pm, "-1/-1", 1)
        if add.get("blight_or") and not getattr(card, "_blight_paid_mana", False):
            pool = [pm for pm in player.creatures() if pm.card is not card]
            if pool:
                pm = min(pool, key=lambda x: (not x.is_token, x.toughness <= add["blight_or"][0], x.power + x.toughness))
                self.add_counters(pm, "-1/-1", add["blight_or"][0])
                self.log(f"{player.name} plaga {add['blight_or'][0]} sobre {pm.name}")
        if add.get("sacrifice_n"):               # "sacrifice N creatures"
            vs = sorted([pm for pm in player.creatures() if pm.card is not card
                         and not player.is_commander(pm.card)],
                        key=lambda pm: (not pm.is_token, pm.power + pm.toughness))[:add["sacrifice_n"]]
            for v in vs:
                self.to_graveyard(v, "coste: sacrificio")
        # Conspire: girar dos criaturas que compartan color -> copia
        card._conspired = False
        _gcs = any(getattr(pm.card, "grant_conspire", None) is not None and not pm.abilities_off()
                   and pm.card.grant_conspire(self, player, card) for pm in player.battlefield)
        if getattr(card, "conspire", False) or _gcs:     # Rassilon: "each noncreature spell you cast from exile has conspire"
            ident = card.identity()
            cr = [pm for pm in player.creatures() if not pm.tapped and pm.attacking is None
                  and (pm.card.identity() & ident)
                  and (pm.summoning_sick or getattr(player, "attacked_turn", None) == self.turn)]
            if len(cr) >= 2:
                for pm in cr[:2]:
                    pm.tapped = True
                card._conspired = True
                self.log(f"{player.name} conspira con {cr[0].name} y {cr[1].name}")
        card._demonstrated = bool(getattr(card, "demonstrate", False))
        # Gift: prometer el regalo a un rival (no se promete un turno extra)
        card._gift_promised = False
        gk = getattr(card, "gift_kind", None)
        if gk and gk != "extra turn":
            card._gift_promised = True
        if cas_victim is not None and cas_victim in player.battlefield:
            self.to_graveyard(cas_victim, "casualty")
            card._casualty_copy = True
            self.log(f"{player.name} sacrifica {cas_victim.name} (casualty): copia el hechizo")
        if barg_victim is not None and barg_victim in player.battlefield:
            self.to_graveyard(barg_victim, "bargain")
            card._bargained = True
            self.log(f"{player.name} sacrifica {barg_victim.name} (bargain)")
        # consumir recursos de las reducciones dinámicas
        for pm in convoke_tap:
            pm.tapped = True
        if convoke_tap:
            self.log(f"{player.name} gira {len(convoke_tap)} criatura(s) (convoke)")
        card._delved = []
        if delve_n:
            for _ in range(delve_n):
                if player.graveyard:
                    _dc = player.graveyard.pop()
                    player.exile.append(_dc)
                    card._delved.append(_dc)      # "cards exiled with this creature" (Ethereal Forager)
            self.log(f"{player.name} exilia {delve_n} del cementerio (delve)")

        # quitar de la zona de origen
        if from_command:
            if card in player.command:
                player.command.remove(card)
            player.add_tax(card)
            # Skyfire Phoenix / Jocasta: "when you cast your commander, return this card from your graveyard"
            for _ph in [x for x in player.graveyard if getattr(x, "cmdr_cast_return", False)]:
                self.stack.append(StackObject(
                    player, (lambda g, _c=_ph, _p=player: (
                        _c in _p.graveyard and (_p.graveyard.remove(_c), g.move_to_battlefield(_c, _p),
                                                g.log(f"{_c.name} vuelve del cementerio al campo")))),
                    source=_ph, label=f"cmdr_cast_return:{_ph.name}"))
        else:
            card._cast_from_hand = card in player.hand and card is not getattr(self, "_casting_from_top", None)
            if card._cast_from_hand and getattr(player, "_rebound_next", None) == self.turn \
                    and {"instant", "sorcery"} & set(card.types):
                player._rebound_next = None
                card._rebound_once = True            # Narset −2: este hechizo gana rebote
            if card in player.hand:
                player.hand.remove(card)

        # costes adicionales, ya con la carta fuera de la mano (no se descarta a sí
        # misma) y con el maná pagado
        if add:
            if add.get("pay_life"):
                player.life -= add["pay_life"]
            if add.get("pay_life_x") and cast_x:
                player.life -= cast_x
            if add.get("exile_gy_x") and cast_x:
                _pool = [c for c in player.graveyard if c is not card]
                _pool.sort(key=lambda c: (c.is_creature() or {"instant", "sorcery"} & c.types != set(), _cmc_card(c)))
                for c in _pool[:cast_x]:
                    player.graveyard.remove(c)
                    player.exile.append(c)
                self.log(f"{player.name} exilia {cast_x} carta(s) de su cementerio (coste adicional)")
            for _ in range((add.get("discard", 0) or 0) + (cast_x if add.get("discard_x") else 0)):
                if player.hand:
                    player.graveyard.append(player.hand.pop())
            if victim is not None and victim in player.battlefield:
                card._sac_lki = (victim.power, victim.toughness, victim.name)   # "the sacrificed creature's power"
                self.to_graveyard(victim, "coste adicional")
            self.log(f"{player.name} paga el coste adicional de {card.name}")
        card._opt_paid = False
        if getattr(card, "opt_add", None):
            card._opt_paid = self._pay_opt_add(player, card, card.opt_add)

        _fob = card.__dict__.pop("_free_once_by", None)
        if _fob is not None:
            _fob._free_once_turn = self.turn     # se usó el lanzamiento gratis de este turno
        self.log(f"{player.name} lanza {card.name}")
        self.table_event("cast", player, card, targets=[t for t in (targets or []) if t is not None])
        # telemetria: registrar el lanzamiento y el turno del comandante
        st = getattr(player, "stats", None)
        if st is not None:
            st["cast_counts"][card.name] += 1
            if player.is_commander(card) and st["commander_turn"] is None:
                st["commander_turn"] = self.turn
        # Storm: copias = hechizos ya lanzados este turno ANTES de este.
        # Replicate: copias = pagos extra ya calculados arriba. Ambas repiten efecto.
        _gst = player.__dict__.get("_storm_next")        # "the next instant or sorcery spell you cast
        _gst = _gst == self.turn and bool({"instant", "sorcery"} & card.types)   # this turn has storm"
        if _gst:
            player._storm_next = None
        storm_copies = self.spells_this_turn if ((getattr(card, "tags", set())
                                                  and "storm" in card.tags) or _gst) else 0
        storm_copies += getattr(card, "_replicate_copies", 0) or 0
        storm_copies += 1 if getattr(card, "_casualty_copy", False) else 0
        storm_copies += 1 if getattr(card, "_conspired", False) else 0
        storm_copies += card.__dict__.pop("_fx_copies", 0) or 0      # "copy this spell for each …"
        if getattr(card, "gravestorm", False):  # gravestorm: una copia por permanente al cementerio este turno
            storm_copies += self.bf_to_gy_this_turn()
        self.spells_this_turn += 1
        card._cast_turn = self.turn
        card._cast_from = getattr(card, "_cast_zone", None) or (
            "command" if from_command else "hand" if getattr(card, "_cast_from_hand", False) else None)
        card.__dict__.pop("_just_left_gy", None)          # lanzada: ya no "entra desde un cementerio"
        card.__dict__.pop("_just_left_exile", None)
        _cl = getattr(player, "_cast_log", None)      # "your first instant or sorcery spell each turn"
        if not _cl or _cl[0] != self.turn:
            _cl = player._cast_log = (self.turn, [])
        _cl[1].append(card)
        player.spells_cast_turn = getattr(player, "spells_cast_turn", 0) + 1
        _clog = getattr(player, "_cast_log", None)
        player._cast_log = (self.turn, (list(_clog[1]) if _clog and _clog[0] == self.turn else []) + [card])
        if "artifact" in card.types or "legendary" in card.supertypes or "saga" in {x.lower() for x in card.subtypes}:
            player._historic_turn = self.turn
        if getattr(card, "flash_sac", False) and getattr(self, "_fast_cast", None) is player:
            card._flash_sac_pending = True   # lanzado a velocidad de instantáneo: se sacrifica
        if not card.is_creature():
            if getattr(player, "_noncr_cast_turn", None) != self.turn:
                player._noncr_n = 0
            player._noncr_n = getattr(player, "_noncr_n", 0) + 1     # Lyse Hext
            player._noncr_cast_turn = self.turn
        if {"instant", "sorcery"} & card.types:
            player._is_cast_turn = self.turn
        if card.is_creature():
            _ct = getattr(player, "_cr_cast", None)
            player._cr_cast = (self.turn, (_ct[1] if _ct and _ct[0] == self.turn else 0) + 1)
        card._cast_n = player.spells_cast_turn            # "if it was the second spell you cast this turn"
        card._alt_paid = getattr(card, "_alt_kind", None)  # "if its spectacle/surge cost was paid"
        if card in player.hand or getattr(card, "_cast_from_hand", False):
            player._hand_cast_turn = self.turn
        # Buyback: si se pagó el coste adicional de buyback, la carta vuelve a la mano.
        buyback_used = bool(getattr(card, "_buyback_used", False))
        if getattr(card, "x_spell", False):
            _xs = getattr(player, "_x_spells", None)
            player._x_spells = (self.turn, (_xs[1] if _xs and _xs[0] == self.turn else 0) + 1)
            card._x_nth = player._x_spells[1]          # "your first spell with {X} each turn"
            for _src in list(player.battlefield):
                _f = getattr(_src.card, "x_mod", None)
                if _f is not None and not _src.abilities_off():
                    cast_x = _f(self, _src, player, card, cast_x)    # "double the value of X"
        card._cast_x = cast_x            # las copias del hechizo conservan su X

        _caster = player

        def _resolve(g):
            nonlocal player, targets
            # el hechizo resuelve para quien lo CONTROLA ahora y con sus objetivos actuales
            # (Sudden Substitution cambia el control; "choose new targets" cambia objetivos)
            player = spell_obj.controller or player
            targets = spell_obj.targets
            prev_x = g.spell_x
            g.spell_x = cast_x
            prev_rc = getattr(g, "_resolving_card", None)
            g._resolving_card = card
            g._resolving_ctrl = player
            try:
                if getattr(card, "_gift_promised", False):
                    g._give_gift(player, card)
                if getattr(card, "ascend", False):
                    g._check_ascend(player, force=True)
                _resolve_spell(g)
            finally:
                g.spell_x = prev_x
                g._resolving_card = prev_rc

        def _resolve_spell(g):
            if card.is_land():  # las tierras no se lanzan, pero por seguridad
                g.move_to_battlefield(card, player)
            elif {"instant", "sorcery"} & card.types:
                if card.modes:
                    picks = chosen_modes if chosen_modes else [0]
                    _extra_t = {}
                    if getattr(card, "modes_all_if_opt", False) and getattr(card, "_opt_paid", False):
                        for _mi, _md in enumerate(card.modes):     # modos agregados: objetivos automáticos
                            if _mi not in picks and _md.get("target_spec"):
                                _px = copy.copy(card)
                                _px.target_spec, _px.target_count = _md["target_spec"], _md.get("target_count", 1)
                                _extra_t[_mi] = g._auto_targets(player, _px) or []
                        picks = list(range(len(card.modes)))
                    per_mode = g.split_mode_targets(card.modes, picks, targets or [])
                    per_mode.update({k: v for k, v in _extra_t.items() if not per_mode.get(k)})
                    for mi in picks:
                        if 0 <= mi < len(card.modes):
                            m = card.modes[mi]
                            g.note_ability(card, f"modo «{m.get('label', '')}»", controller=player)
                            eff = m.get("effect")
                            if eff:
                                eff(g, player, per_mode.get(mi, []))
                elif card.on_cast_resolve:
                    g.note_ability(card, "resuelve su efecto", controller=player)
                    reps = 1 + storm_copies      # storm: repetir el efecto por copia
                    if storm_copies:
                        g.log(f"Storm: {card.name} se copia {storm_copies} vez(ces)")
                    eff = card.on_cast_resolve
                    if getattr(card, "_cleaved", False) and \
                            getattr(card, "cleave_effect", None) is not None:
                        eff = card.cleave_effect
                    if getattr(card, "_overloaded", False) and \
                            getattr(card, "overload_effect", None) is not None:
                        eff = card.overload_effect
                        g.log(f"{card.name} con sobrecarga (overload)")
                    if getattr(card, "_bargained", False) and \
                            getattr(card, "bargain_effect", None) is not None:
                        be = card.bargain_effect
                        eff = be if getattr(card, "bargain_instead", False) else (
                            lambda gg, pp, tt, _a=eff, _b=be: (_a(gg, pp, tt), _b(gg, pp, tt)))
                    for _ in range(reps):
                        eff(g, player, targets or [])
                    if getattr(card, "_fused", False):     # fuse: también la otra mitad
                        card._fused = False
                        _bk = card.back_face
                        g.log(f"{card.name}: fusionada, resuelve también {_bk.name}")
                        _bk.on_cast_resolve(g, player, g._auto_targets(player, _bk) or [])
                    # demonstrate: un rival también copia el hechizo
                    if getattr(card, "_demonstrated", False):
                        card._demonstrated = False
                        opps = g.opponents(player)
                        if opps:
                            o = min(opps, key=lambda x: sum(pm.power for pm in x.creatures()))
                            eff(g, player, targets or [])
                            g.log(f"{player.name} demuestra: copia para sí y para {o.name}")
                            eff(g, o, g._auto_targets(o, card) or [])
                    # epic: desde ahora no lanzás hechizos; se copia cada mantenimiento
                    if getattr(card, "epic", False):
                        player.epic_locked = True
                        g.epic.append((player, card))
                        g.log(f"{player.name}: épico — ya no lanza hechizos")
                    # paradigm: primera vez -> exiliada y copia gratis cada turno
                    if getattr(card, "paradigm", False) and not any(
                            c is card for _p, c in g.paradigm):
                        g.paradigm.append((player, card))
                        card._exile_after_cast = True
                    # splice: los efectos empalmados se suman
                    for sp in getattr(card, "_spliced", None) or []:
                        g.log(f"{card.name}: se empalma {sp.name} (splice)")
                        stg = g._auto_targets(player, sp) or []
                        sp.on_cast_resolve(g, player, stg)
                    card._spliced = []
                    # awaken: una tierra tuya se vuelve criatura con N contadores
                    if getattr(card, "_awakened", False):
                        card._awakened = False
                        g.animate_land(player, getattr(card, "awaken_n", 0))
                else:
                    # carta sin efecto modelado (mecánica compleja): que al menos se
                    # vea que se resolvió, en vez de "no pasó nada".
                    g.log(f"{player.name} resuelve {card.name} "
                          f"(efecto complejo: no se simula en detalle)")
                # Kicker: bono adicional si se pagó el coste de kicker.
                if getattr(card, "_kicked", False) and getattr(card, "_kicked_effect", None):
                    g.log(f"{card.name} fue kickeado: bono")
                    card._kicked_effect(g, player)
                card._overloaded = False
                card._cleaved = False
                # Rebound: lanzada desde la mano -> al exilio y en tu próximo
                # mantenimiento se lanza gratis.
                if ((getattr(card, "rebound", False) or getattr(card, "_rebound_once", False))
                        and getattr(card, "_cast_from_hand", False) and player is _caster
                        and not getattr(card, "_exile_after_cast", False)):
                    card._cast_from_hand = False
                    card._rebound_once = False
                    player.exile.append(card)
                    g.rebound.append((player, card))
                    g.log(f"{card.name} se exilia (rebound): se relanza en el próximo mantenimiento")
                elif card.__dict__.get("_spell_copy") or getattr(card, "_copy_spell", False):
                    pass                         # copia de una carta lanzada: deja de existir
                # Flashback/escape: al dejar la pila va al exilio (aunque la
                # resolución ocurra después de una pausa de reacción del humano).
                elif getattr(card, "_exile_after_cast", False):
                    card._exile_after_cast = False
                    g.owner_of(card, player).exile.append(card)
                    g.log(f"{card.name} se exilia tras lanzarse desde el cementerio")
                elif getattr(card, "_shuffle_after_cast", False):   # "shuffle ~ into its owner's library"
                    card._shuffle_after_cast = False
                    g.owner_of(card, player).library.append(card)
                    g.rng.shuffle(g.owner_of(card, player).library)
                elif getattr(card, "_hand_after_cast", False):      # "return ~ to its owner's hand"
                    card._hand_after_cast = False
                    g.owner_of(card, player).hand.append(card)
                # Buyback: vuelve a la mano (de su DUEÑO) en vez de al cementerio.
                elif buyback_used:
                    g.owner_of(card, player).hand.append(card)
                    g.log(f"{card.name} vuelve a la mano (buyback)")
                elif any(getattr(_sx.card, "spell_exile_hook", None) is not None and not _sx.abilities_off()
                         and _sx.card.spell_exile_hook(g, _sx, player, card)
                         for _pl in g.players for _sx in list(_pl.battlefield)):
                    pass   # "exile it instead of putting it into a graveyard as it resolves" (Rod of Absorption)
                else:
                    _gyo = g.owner_of(card, player)
                    _gyo.graveyard.append(card)
                    g.emit("to_graveyard", player=_gyo, card=card)
                    # haunt (hechizo): tras resolver se exilia rondando una criatura
                    if getattr(card, "haunt_effect", None) is not None:
                        g._haunt(player, card, card.haunt_effect)
            else:
                card._resolving_cast = True
                g.move_to_battlefield(card, player, is_token=bool(getattr(card, "_copy_spell", False)))
                card._resolving_cast = False
                # copias de un hechizo de PERMANENTE (casualty, replicate…): cada copia es una ficha (707.10)
                for _ in range((1 if getattr(card, "_casualty_copy", False) else 0)
                               + (getattr(card, "_replicate_copies", 0) or 0)):
                    card._casualty_copy = False
                    _tc = copy.deepcopy(card)
                    g.move_to_battlefield(_tc, player, is_token=True)
                    g.log(f"{player.name}: la copia de {card.name} entra como ficha")

        if targets and isinstance(targets[0], Permanent) and "aura" in {str(x).lower() for x in card.subtypes} \
                and not card.is_creature():
            card._aura_host_pref = targets[0]    # 303.4a: el Aura se anexa a lo que apuntó al lanzarse
        spell_obj = StackObject(player, _resolve, source=card, targets=targets,
                                label=f"spell:{card.name}", chosen_modes=chosen_modes)
        spell_obj._follows_ctrl = True         # resuelve con su controlador / objetivos actuales
        self.stack.append(spell_obj)
        self._targeted_triggers(player, targets, spell=True)
        # Ripple N: revelá N de arriba; las del mismo nombre se lanzan gratis
        rn = getattr(card, "ripple", 0)
        if rn and getattr(card, "_cast_from_hand", False):
            top = player.library[-rn:]
            del player.library[-rn:]
            same = [c for c in top if c.name == card.name]
            rest = [c for c in top if c.name != card.name]
            player.library[0:0] = rest
            for c in same:
                self.log(f"Ripple: {player.name} lanza otra {c.name}")
                self.stack.append(StackObject(
                    player, (lambda g, _c=c: (_c.on_cast_resolve(g, player,
                             g._auto_targets(player, _c) or []) if _c.on_cast_resolve
                             else None, player.graveyard.append(_c))),
                    source=c, label=f"ripple:{c.name}", kind="trigger"))
        # "When you cast this spell, <efecto>" (Eldrazi, Bloodbraid…): disparo propio
        # encima del hechizo (resuelve antes que él)
        ct = getattr(card, "cast_trigger", None)
        if ct is not None:
            self.stack.append(StackObject(
                player, (lambda g, _e=ct, _p=player, _c=card: (setattr(g, "_cast_trig_card", _c), _e(g, _p))),
                source=card, label=f"cast-self:{card.name}", kind="trigger"))
            self.note_ability(card, "al lanzarlo", controller=player)
        # disparos "cuando lanzás un hechizo" DESPUÉS de apilar el hechizo: quedan
        # encima y resuelven antes que él (magecraft, "copiá ese hechizo"...).
        for _pm in list(player.battlefield):    # estáticas sobre los hechizos que lanzás (Secret Arcade)
            _pc = getattr(_pm.card, "own_spell_static", None)
            if _pc is not None and not _pm.abilities_off():
                _pc(self, _pm, card)
        self.emit("cast", player=player, card=card)
        if getattr(player, "_affinity_next_turn", None) == self.turn:
            player._affinity_next_turn = None    # la afinidad era solo para el próximo hechizo
        if getattr(player, "_copy_all_turn", None) == self.turn:     # Jace Reawakened −6
            _ob2 = next((o for o in reversed(self.stack) if getattr(o, "source", None) is card), None)
            if _ob2 is not None:
                self.copy_spell_on_stack(_ob2, controller=player)
        _coc = card.__dict__.pop("_copies_on_cast", 0)   # "copy each of those spells twice" (Finale of Promise)
        if _coc:
            _ob3 = next((o for o in reversed(self.stack) if getattr(o, "source", None) is card), None)
            for _ in range(_coc if _ob3 is not None else 0):
                self.copy_spell_on_stack(_ob3, controller=player)
        _cn = getattr(player, "_copy_next", None)   # "copy the next instant or sorcery spell you cast this turn"
        if _cn and _cn[0] == self.turn and (not _cn[1] or (_cn[1] == "instant or sorcery" and {"instant", "sorcery"} & card.types)
                                            or _cn[1] in card.types):
            _ob = next((o for o in reversed(self.stack) if getattr(o, "source", None) is card), None)
            if _ob is not None:
                player._copy_next = None
                self.copy_spell_on_stack(_ob, controller=player)
        # disparos "cuando un RIVAL lanza un hechizo": evento sin scope; el callback
        # sólo actúa si el permanente que observa NO es del que lanzó.
        self.emit("opp_cast", caster=player, card=card)
        self.emit("any_cast", caster=player, card=card)  # "whenever a player casts a spell"
        # prowess: al lanzar un hechizo no-criatura, +1/+1 a las criaturas con prowess
        if {"instant", "sorcery"} & card.types:
            for perm in player.battlefield:
                if perm.has("prowess"):
                    perm.temp_pt[0] += 1
                    perm.temp_pt[1] += 1
        # la ventana de reacción es sobre el HECHIZO (no sobre un disparo de encima)
        return self._after_stack_push(player, spell_obj, obj=spell_obj)

    def _after_stack_push(self, player, react_arg, obj=None):
        """Tras poner un objeto en la pila (hechizo o habilidad): si ya estamos en
        una ventana de prioridad, dejarlo para el bucle externo; si hay un humano
        que puede reaccionar, pausar (ReactionPause); si no, drenar con prioridad."""
        if self._in_priority:
            return True   # puesto en respuesta: el bucle externo lo resolverá
        # ventana de reacción del humano: si un rival hace algo que el humano
        # podría responder, pausamos (la capa interactiva reanuda tras responder).
        rc = getattr(self, "reaction_check", None)
        if rc is not None and rc(player, react_arg):
            raise ReactionPause(obj if obj is not None else self.stack[-1])
        self._run_priority_and_resolve()
        return True

    def in_step(self, step: str) -> bool:
        """¿Estamos en ese paso de combate? begin_combat | declare_attackers |
        declare_blockers | end_combat (para "activate/cast only during …")."""
        on = bool(getattr(self, "_combat_on", False))
        eoc = bool(getattr(self, "_eoc_step", False))
        if step == "end_combat":
            return eoc
        if step == "declare_blockers":
            return on and bool(getattr(self, "_blocks_done", False)) and not eoc
        if step == "declare_attackers":
            return on and not getattr(self, "_blocks_done", False)
        if step == "begin_combat":
            return bool(getattr(self, "_boc_step", False))
        return False

    def sync_choice(self, player, key, prompt, options, auto):
        """Decisión que el jugador toma EN MEDIO de un efecto (reemplazo "you may
        instead …"), antes de que el evento ocurra. Bots/headless: `auto()`. Humano:
        si la capa interactiva armó un punto de reintento (`_sync_armed`), devuelve
        la respuesta ya dada (índice en `options`) o lanza HumanChoicePause para que
        la capa pregunte y repita la acción con la respuesta. Sin reintento posible
        devuelve NotImplemented (el llamador decide cómo preguntar)."""
        hu = getattr(self, "interactive_human", None)
        if hu is None or player is not hu:
            return auto()
        if not getattr(self, "_sync_armed", False):
            return NotImplemented
        q = {"key": (key, tuple(lbl for lbl, _v in options)), "prompt": prompt,
             "options": [lbl for lbl, _v in options]}
        ans = self.__dict__.setdefault("_sync_answers", [])
        if ans and ans[0][0] == q["key"]:
            idx = ans.pop(0)[1]
            return options[idx][1] if idx is not None and 0 <= idx < len(options) else None
        raise HumanChoicePause(q)

    def ability_allowed(self, perm: Permanent, index: int, ab: dict) -> bool:
        """Exhaust / Power-up: una sola vez. Boast: solo si atacó este turno y una
        vez por turno. 'Activate only if …': la condición."""
        if perm.aura_flag("aura_no_activate"):
            return False                 # "its activated abilities can't be activated"
        if ab.get("gy_target_only") and not self.gy_targetable():
            return False                 # sus únicos objetivos serían cartas en cementerios
        if "artifact" in perm.card.types and any(getattr(pm.card, "artifact_act_off", False) and not pm.abilities_off()
                                                 for pl in self.players for pm in pl.battlefield):
            return False                 # Null Rod / Stony Silence
        _go = ab.get("grant_ok")
        if _go is not None and not _go(self, perm):
            return False                 # habilidad otorgada por una estática que ya no aplica
        gb = ab.get("granted_by")
        if gb is not None and (gb not in gb.controller.battlefield or (
                getattr(gb, "enchanting", None) is not perm and ab.get("_sgrant") is None)):
            return False                 # habilidad otorgada por un aura/equipo que ya no está anexado
        _gok = ab.get("grant_ok")
        if _gok is not None and not _gok(self, perm):
            return False                 # habilidad prestada cuya fuente ya no la otorga
        if ab.get("upkeep_only") and getattr(self, "_upkeep_of", None) is not perm.controller:
            return False                 # "activate only during your upkeep"
        if ab.get("timing") is not None and not self.in_step(ab["timing"]):
            return False                 # "activate only during the end of combat step" (Desert)
        lr = ab.get("level_band")
        if lr and not (lr[0] <= perm.counters.get("level", 0) <= lr[1]):
            return False                 # habilidad de una banda de nivel (leveler)
        used = getattr(perm, "_abil_used", None) or {}
        if ab.get("once") and used.get(index):
            return False
        if ab.get("boast"):
            if getattr(perm, "attacked_turn", None) != self.turn:
                return False
            if used.get(index) == self.turn:
                return False
        if ab.get("once_turn") and used.get(index) == self.turn:
            return False
        sr = ab.get("station_req")
        if sr and perm.counters.get("charge", 0) < sr:
            return False
        if ab.get("solved_req") and not getattr(perm, "solved", False):
            return False
        cond = ab.get("only_if")
        if cond is not None:
            try:
                if not cond(self, perm.controller):
                    return False
            except Exception:  # noqa: BLE001
                return False
        return True

    def _mark_ability_used(self, perm: Permanent, index: int, ab: dict):
        if ab.get("once") or ab.get("boast") or ab.get("once_turn"):
            if getattr(perm, "_abil_used", None) is None:
                perm._abil_used = {}
            perm._abil_used[index] = True if ab.get("once") else self.turn

    def announce_target(self, ctrl, t) -> bool:
        """Una habilidad DISPARADA elige su objetivo al resolverse (los efectos eligen recién
        ahí): se anuncia como si se hubiera elegido al ponerla en la pila. Se emiten los
        eventos de "becomes the target" (opp_targets, valiant, crimen…) con la habilidad en
        la pila, y lo que eso dispara se resuelve antes que ella (Frost Titan, Diffusion
        Sliver…). Devuelve False si la habilidad quedó contrarrestada: el efecto no se aplica.
        Disparos en línea (entrar / morir / dejar el campo, `_run_fx`) son su propia habilidad."""
        if not isinstance(t, (Player, Permanent)) or self.__dict__.get("_announce_off"):
            return True
        obj = self.__dict__.get("_resolving_obj")
        if obj is None or getattr(obj, "kind", None) != "trigger":
            return True                      # hechizos / activadas: anunciados al apilarse
        if obj.controller is None:
            obj.controller = ctrl            # disparo en línea: lo controla quien elige
        if obj.__dict__.get("_ann_countered"):
            return False
        ann = obj.__dict__.setdefault("_announced", set())
        if id(t) in ann:
            return True
        ann.add(id(t))
        self.stack.append(obj)
        try:
            self._targeted_triggers(ctrl, [t], spell=False)
            self.resolve_stack(stop=lambda: obj not in self.stack or self.stack[-1] is obj)
        finally:
            ok = obj in self.stack
            if ok:
                self.stack.remove(obj)
        if not ok:
            obj._ann_countered = True
        return ok

    def _targeted_triggers(self, caster, targets, spell=True):
        """Heroic ('whenever you cast a spell that targets ~') y valiant ('becomes
        the target of a spell or ability you control for the first time each turn')."""
        if any((isinstance(t, Player) and t is not caster) or
               (isinstance(t, Permanent) and t.controller is not caster) for t in (targets or [])):
            caster._crime_turn = self.turn
            self.emit("crime", player=caster)        # "whenever you commit a crime"
            self.emit("opp_crime", criminal=caster)  # "whenever an opponent commits a crime"
            # "whenever you / a permanent you control becomes the target of a spell or ability an
            # opponent controls" (Frost Titan, Unsettled Mariner…): el objeto que apunta es el
            # tope de la pila (el hechizo/habilidad recién apilado).
            if self.listens("opp_targets"):
                _tobj = self.stack[-1] if self.stack else None
                for t in (targets or []):
                    if isinstance(t, (Player, Permanent)) and (t if isinstance(t, Player) else t.controller) is not caster:
                        self.emit("opp_targets", target=t, caster=caster, obj=_tobj)
        for t in (targets or []):
            if isinstance(t, Permanent) and t in t.controller.battlefield:
                self._push_self_trigger(t, "becomes_target_spell" if spell else "becomes_target_ability",
                                        "es objetivo", caster=caster)
            # Thunderbreak Regent: "whenever a Dragon you control becomes the target of a spell or
            # ability an opponent controls, ~ deals 3 damage to that player"
            if isinstance(t, Permanent) and t.controller is not caster:
                for src in list(t.controller.battlefield):
                    tp = getattr(src.card, "targeted_punish", None)
                    if tp and t.has_subtype(tp[0]) and not src.abilities_off():
                        self.stack.append(StackObject(
                            t.controller, (lambda g, _s=src, _c=caster, _n=tp[1]: g.deal_damage(_s, _c, _n)),
                            source=src, label=f"targeted:{src.name}", kind="trigger", perm=src))
            if isinstance(t, Permanent) and getattr(t.card, "sac_when_targeted", False) \
                    and (spell or t.card.sac_when_targeted is True) \
                    and t in t.controller.battlefield:
                self.log(f"{t.name} es objetivo: se sacrifica")
                self.to_graveyard(t, "objetivo (se sacrifica)")
                continue
            if not isinstance(t, Permanent) or t.controller is not caster:
                continue
            if spell:
                self._push_self_trigger(t, "targeted_by_spell", "heroico")
            if getattr(t, "_valiant_turn", None) != self.turn and \
                    (t.card.triggers or {}).get("targeted_first"):
                t._valiant_turn = self.turn
                self._push_self_trigger(t, "targeted_first", "valiente")

    def _x_listen(self, event) -> bool:
        """¿Algún permanente escucha este evento como disparo extra? (evita recorrer
        la pila de disparos en cada daño)."""
        k = "__x_" + event
        return any(k in (pm.card.triggers or {}) for pl in self.players for pm in pl.battlefield)

    def gained_triggers(self, perm, key) -> list:
        """Disparos GANADOS por un permanente concreto ("it gains 'When this permanent is put
        into a graveyard…'", "until end of turn, creatures you control gain 'Whenever this
        creature deals combat damage…'"): `perm._gained_triggers` = [(clave, fn, hasta_turno|None)]."""
        out = []
        for e in perm.__dict__.get("_gained_triggers") or ():
            if e[0] == key and (e[2] is None or e[2] >= self.turn):
                out.append(e[1])
        return out

    def _push_self_trigger(self, perm, key, label, **kw):
        """Encola el disparo `key` del propio permanente (enrage, inspired,
        heroic, battalion…). El callback recibe (game, perm, **kw)."""
        cb = (perm.card.triggers or {}).get(key)
        if cb is not None and not perm.abilities_off():
            for _ in range(1 + self._trig_extra(perm.controller, perm, key, kw)):
                self.stack.append(StackObject(
                    perm.controller,
                    (lambda g, _cb=cb, _p=perm, _kw=kw: g._run_trigger(_cb, _p, _kw)),
                    source=perm, label=f"{key}:{perm.name}", kind="trigger", perm=perm))
            self.note_ability(perm.card, label, controller=perm.controller)
        # "whenever a creature you control becomes tapped" (Captain America): lo emite el
        # setter de Permanent.tapped (evento perm_tapped, cualquier giro)
        for gcb in self.gained_triggers(perm, key):
            self.stack.append(StackObject(
                perm.controller,
                (lambda g, _cb=gcb, _p=perm, _kw=kw: g._run_trigger(_cb, _p, _kw)),
                source=perm, label=f"{key}:{perm.name}", kind="trigger", perm=perm))
        # "whenever ENCHANTED/EQUIPPED creature blocks / is dealt damage / becomes
        # tapped …": el disparo vive en el aura/equipo anexado (clave "ench_<key>")
        if key == "becomes_tapped":
            # "whenever a <tipo> you control becomes tapped" (vive en otro permanente)
            for src in list(perm.controller.battlefield):
                acb = (src.card.triggers or {}).get("ally_becomes_tapped")
                if acb is not None and not src.abilities_off():
                    self.stack.append(StackObject(
                        src.controller, (lambda g, _cb=acb, _s=src, _p=perm: g._run_trigger(_cb, _s, {"subject": _p})),
                        source=src, label=f"ally_becomes_tapped:{src.name}", kind="trigger", perm=src))
        if key in ("blocks", "becomes_blocked", "dealt_damage", "becomes_tapped"):
            for src in self.all_permanents():
                if getattr(src, "enchanting", None) is not perm or src.abilities_off():
                    continue
                ecb = (src.card.triggers or {}).get("ench_" + key)
                if ecb is None:
                    continue
                self.stack.append(StackObject(
                    src.controller,
                    (lambda g, _cb=ecb, _s=src, _kw=dict(kw, subject=perm): g._run_trigger(_cb, _s, _kw)),
                    source=src, label=f"ench_{key}:{src.name}", kind="trigger", perm=src))
                self.note_ability(src.card, label, controller=src.controller)

    def split_second_on_stack(self) -> bool:
        return any(str(getattr(o, "label", "")).startswith("spell:")
                   and ("split_second" in (getattr(getattr(o, "source", None), "keywords",
                                                   None) or ())
                        or (getattr(getattr(o, "source", None), "split_second_kicked", False)
                            and getattr(getattr(o, "source", None), "_kicked", False)))
                   for o in self.stack)

    def _uncounterable(self, obj, card) -> bool:
        if getattr(card, "uncounterable", False):
            return True
        if any((getattr(pm.card, "global_uncounterable", None) == "all" or (
                card.is_creature() and getattr(pm.card, "global_uncounterable", None) == "creature"))
               and not pm.abilities_off() for pm in self.all_permanents()):
            return True                  # Lier: "spells can't be countered"
        ctrl = getattr(obj, "controller", None)
        for pm in (ctrl.battlefield if ctrl is not None else []):
            g = getattr(pm.card, "grants_uncounterable", None)
            if g == "any" or (g == "creature" and card.is_creature()):
                return True
            if callable(g) and not pm.abilities_off() and g(card):
                return True              # Spellbreaker Behemoth: "creature spells … with power 5 or greater"
        return False

    def counter_spell(self, obj) -> bool:
        """Contrarresta el objeto `obj` de la pila y manda su carta a donde
        corresponde: nada si es una COPIA (la carta original sigue en la pila o ya
        resolvió), exilio si se lanzó con flashback/escape, zona de mando si es el
        comandante, cementerio en otro caso. Devuelve False si ya no estaba."""
        if obj not in self.stack:
            return False
        card = getattr(obj, "source", None)
        # "can't be countered" (la carta o un permanente de su controlador)
        if card is not None and hasattr(card, "types") and self._uncounterable(obj, card):
            self.log(f"{card.name} no puede ser contrarrestado")
            return False
        self.stack.remove(obj)
        if card is None or card.is_land() or str(getattr(obj, "label", "")).startswith("copy:") \
                or (hasattr(card, "__dict__") and card.__dict__.get("_spell_copy")) \
                or getattr(card, "_copy_spell", False):
            return True
        ctrl = obj.controller
        _own = self.owner_of(card, ctrl)
        if getattr(card, "_exile_after_cast", False):
            card._exile_after_cast = False
            _own.exile.append(card)
        elif self.commander_owner(card) is not None:
            self.commander_owner(card).command.append(card)
            self.log(f"{card.name} vuelve a la zona de mando")
        else:
            _own.graveyard.append(card)
            self.emit("to_graveyard", player=_own, card=card)
        return True

    def _respond_order(self):
        """Jugadores que pueden responder al tope de la pila (los oponentes de
        quien controla el tope), en orden de turno."""
        top = self.stack[-1]
        n = len(self.players)
        order = []
        for k in range(n):
            pl = self.players[(self.active_index + k) % n]
            if pl is not top.controller and not pl.lost:
                order.append(pl)
        return order

    def _run_priority_and_resolve(self):
        """Ventana de prioridad (P2.1): tras poner algo en la pila, cada
        oponente puede responder (instantaneos). Cuando todos pasan, resuelve
        el tope. Repite hasta vaciar la pila."""
        self._in_priority = True
        guard = 0
        try:
            while self.stack:
                guard += 1
                if guard > 5000:        # cortafuegos anti-bucle (nunca en juego normal)
                    self.log("aviso: se cortó la ventana de prioridad (límite de seguridad)")
                    self.stack.clear()
                    break
                responded = False
                # split second: mientras esté en la pila, nadie puede responder
                if self.split_second_on_stack():
                    top = self.stack.pop()
                    if not top.controller.lost:
                        top.resolve(self)
                    self.sba()
                    continue
                # el controlador del tope puede copiar su PROPIO hechizo (Fork/Twincast)
                top = self.stack[-1]
                ctrl = getattr(top, "controller", None)
                if ctrl is not None and not ctrl.lost:
                    pol = ctrl.policy
                    if pol is not None and hasattr(pol, "respond_copy"):
                        if pol.respond_copy(self, ctrl, top):
                            continue
                    # A3: el controlador puede copiar su PROPIA habilidad con un
                    # permanente 'copiar habilidad' (Strionic) si vale la pena.
                    if pol is not None and hasattr(pol, "respond_ability"):
                        if pol.respond_ability(self, ctrl, top):
                            continue
                for pl in self._respond_order():
                    pol = pl.policy
                    if pol is not None and hasattr(pol, "respond"):
                        if pol.respond(self, pl, self.stack[-1]):
                            responded = True
                            break
                if responded:
                    continue
                top = self.stack.pop()
                self._res_seq = getattr(self, "_res_seq", 0) + 1
                if not top.controller.lost:
                    prev_c = self._fx_controller
                    self._fx_controller = top.controller
                    prev_rk = getattr(self, "_res_kind", None)
                    self._res_kind = (getattr(top, "kind", None), top.controller)
                    try:
                        top.resolve(self)
                    finally:
                        self._fx_controller = prev_c
                        self._res_kind = prev_rk
                self.sba()
        finally:
            self._in_priority = False

    def activate_loyalty(self, perm: Permanent, index: int, x=None) -> bool:
        """Activa una habilidad de lealtad (P2.3). Una por turno. `index`
        selecciona la habilidad en card.loyalty_abilities = ((coste, efecto),..)
        con coste +N (sube) o -N (baja, exige lealtad suficiente)."""
        _xa = getattr(perm, "_extra_loy_acts", None)
        if perm.activated_this_turn and _xa and _xa[0] == self.turn and _xa[1] > 0:
            perm._extra_loy_acts = (_xa[0], _xa[1] - 1)      # Comet: "two more times this turn"
            perm.activated_this_turn = False
        if perm.activated_this_turn or not perm.is_planeswalker():
            return False
        if perm.aura_flag("aura_no_activate"):
            return False                     # "its activated abilities can't be activated" (Nahiri's Binding…)
        abilities = perm.loyalty_abils()[0]
        if not abilities or not (0 <= index < len(abilities)):
            return False
        cost, eff = abilities[index]
        _mx = getattr(eff, "_minus_x", None)  # "−X: …": X elegido al activar (eff._minus_x = elector del bot)
        if _mx is not None and not perm.activated_this_turn:
            _loy0 = perm.counters.get("loyalty", 0)
            if x is None and perm.controller is getattr(self, "interactive_human", None):
                self.pending_choice = {
                    "kind": "amount", "prompt": f"{perm.name}: elegí X (lealtad {_loy0})",
                    "options": [{"i": i, "name": str(i), "ok": True} for i in range(0, _loy0 + 1)],
                    "allow_none": True,
                    "_apply": (lambda idx, _pm=perm, _ix=index: self.activate_loyalty(_pm, _ix, x=idx)
                               if idx is not None else None)}
                return True
            xv = max(0, min(int(_mx(self, perm) if x is None else x), _loy0))
            cost = -xv
            eff = (lambda g, c, p, _e=eff, _x=xv: (setattr(g, "_loyalty_x", _x), _e(g, c, p)))
        perm._last_loy_eff = eff             # Rowan's Talent: "copy that ability"
        loy = perm.counters.get("loyalty", 0)
        if getattr(cost, "is_x", False):
            # "−X: …": X lo elige quien activa (el bot: `eff._x_auto`); el efecto lo lee en perm._loy_x
            if x is None:
                _xa = getattr(eff, "_x_auto", None)
                x = _xa(self, perm.controller, perm) if _xa is not None else 0
            x = max(0, min(int(x), loy))
            perm._loy_x = x
            cost = -x
        if cost < 0 and loy + cost < 0:
            return False
        # el coste de lealtad se paga al activar (una por turno), pero el EFECTO
        # va a la pila y se resuelve con prioridad (refactor A: habilidades en pila).
        perm.counters["loyalty"] = loy + cost
        perm.activated_this_turn = True
        perm.controller._loy_act_turn = self.turn   # "if you didn't activate a loyalty ability this turn"
        _ln = getattr(perm, "_loy_n", None)
        perm._loy_n = (self.turn, (_ln[1] if _ln and _ln[0] == self.turn else 0) + 1)
        if perm._loy_n[1] < 1 + min(1, self.trig_extra(perm.controller, "loyalty_twice")):
            perm.activated_this_turn = False     # Oath of Teferi: dos veces por turno
        self.emit("loyalty_act", player=perm.controller, perm=perm)
        self.log(f"{perm.controller.name}: {perm.name} activa {cost:+d} "
                 f"(lealtad {perm.counters['loyalty']})")
        self.note_ability(perm.card, f"lealtad {cost:+d}", controller=perm.controller)
        ctrl = perm.controller

        def _resolve(g, _eff=eff, _c=ctrl, _p=perm, _cost=cost):
            if _eff:
                _eff(g, _c, _p)
            g.last_ability = {
                "source": _p.card, "perm": _p, "label": f"lealtad {_cost:+d}",
                "run": (lambda gg, __e=_eff, __c=_c, __p=_p: __e(gg, __c, __p) if __e else None),
            }

        self.stack.append(StackObject(
            ctrl, _resolve, source=perm.card, label=f"ability:{perm.name}:loyalty",
            kind="ability", perm=perm))
        return self._after_stack_push(ctrl, self.stack[-1])

    def activate_ability(self, perm: Permanent, index: int, targets=None, x=0) -> bool:
        prev = getattr(self, "_targeting_src", None)
        self._targeting_src = perm
        _pc = perm.controller
        _ppf = _pc.__dict__.get("_paying_for")
        _pc.__dict__["_paying_for"] = perm
        _psa = _pc.__dict__.get("_spend_any")
        _abl = perm.card.activated_abilities or ()
        _pc.__dict__["_spend_any"] = (_abl[index].get("spend_as_any") if 0 <= index < len(_abl) else None)
        prev_ctx = _pc.__dict__.get("_pay_ctx") if _pc is not None else None
        if _pc is not None:
            _pc._pay_ctx = perm            # para qué se paga (maná restringido: Smokebraider)
        try:
            return self._activate_ability_impl(perm, index, targets, x)
        finally:
            self._targeting_src = prev
            _pc.__dict__["_paying_for"] = _ppf
            _pc.__dict__["_spend_any"] = _psa
            if _pc is not None:
                _pc._pay_ctx = prev_ctx

    def _activate_ability_impl(self, perm: Permanent, index: int, targets=None, x=0) -> bool:
        """Activa una habilidad con coste de maná (y opcionalmente girar) de un
        permanente. El coste se paga al activar; el EFECTO va a la pila y se
        resuelve con prioridad (refactor A). Se puede repetir mientras haya con
        qué pagar. `x` es el valor de X para habilidades con {X} en el coste."""
        abils = perm.card.activated_abilities
        if not abils or not (0 <= index < len(abils)):
            return False
        ab = abils[index]
        for _pl in self.players:              # Pithing Needle / Phyrexian Revoker
            for _pm in _pl.battlefield:
                if getattr(_pm.card, "name_lock_abilities", None) and getattr(_pm, "chosen_name", None) == perm.name \
                        and not _pm.abilities_off():
                    return False
        if ab.get("tap") and perm.tapped:
            return False
        if perm.card.types & {"artifact", "creature", "enchantment"}:
            _act = self.players[self.active_index] if self.players else None
            if _act is not None and _act is not perm.controller and any(
                    getattr(_pm.card, "abolisher", False) and not _pm.abilities_off() for _pm in _act.battlefield):
                return False             # Grand Abolisher
        # {T} de una criatura con mareo de invocación (sin prisa): no se puede
        if ab.get("tap") and perm.is_creature() and perm.summoning_sick \
                and not perm.has("haste") and not any(getattr(x.card, "haste_abilities", False)
                                                      for x in perm.controller.battlefield):
            return False
        ctrl = perm.controller
        # si la habilidad gira el permanente, éste no puede además girarse como
        # fuente de maná para pagarla (Mind Stone sola activaba {1},{T})
        excl = {perm} if ab.get("tap") else None
        if excl is None and perm.card.is_land() and perm.card.produces is not None and not perm.tapped:
            excl = {perm}                # una tierra que se anima no se gira a sí misma para pagarse (si alcanza)
            _bc = ab.get("cost")
            if _bc is not None and not ctrl.can_pay(_bc, exclude=excl):
                excl = None
        # Clase: una habilidad de "subir a nivel N" solo se puede activar estando en
        # el nivel N-1 (si no, antes pagaba el maná y no hacía nada).
        lr = ab.get("level_req")
        if lr is not None and perm.counters.get("level", 1) != lr - 1:
            return False
        if not self.ability_allowed(perm, index, ab):
            return False
        if getattr(perm, "_detained_by", None) is not None:
            return False                     # detenido: no activa habilidades
        # habilidad con {X}: el coste efectivo suma X maná genérico.
        base_cost = ab.get("cost")
        xv = max(0, int(x)) if (ab.get("x_cost") or ab.get("x_energy")) else 0
        if ab.get("x_energy") and getattr(perm.controller, "energy", 0) < xv:
            return False                 # "Pay X {E}"
        _xc = ab.get("x_counters")
        _xsrc = None
        if _xc:
            # "Remove X counters from an artifact or creature you control" (Moxite Refinery): X lo
            # elige quien activa; no es maná. Fuente: la elegida (UI) o la de más contadores.
            xv = max(0, int(x or 0))
            _pool = [pm for pm in ctrl.battlefield if (pm.is_creature() or "artifact" in pm.card.types)
                     and sum(v for v in pm.counters.values() if v > 0) >= max(1, xv)]
            _xsrc = getattr(self, "_xctr_src", None)
            if _xsrc not in _pool:
                _xsrc = max(_pool, key=lambda pm: sum(v for v in pm.counters.values() if v > 0), default=None)
            if _xsrc is None or xv < 1:
                return False
        if ab.get("x_free"):
            # X que no es maná ("Sacrifice X other creatures"): el humano lo elige; el bot usa x_auto
            _mx = ab["x_free"](self, perm)
            xv = min(_mx, int(x)) if x else (ab["x_auto"](self, perm) if ab.get("x_auto") else _mx)
            if xv < 1:
                return False
            self._ability_x = xv
        _xrs = ab.get("x_rm_self")              # "{X}, Remove X <kind> counters from ~" (Marath)
        if _xrs and (xv < 1 or perm.counters.get(_xrs, 0) < xv):
            return False
        pay_cost = Cost(base_cost.generic + xv, base_cost.pips) if (xv and base_cost and ab.get("x_cost")) else base_cost
        _red, _floor1 = 0, False
        for _pm in ctrl.battlefield:
            _r = getattr(_pm.card, "ab_cost_red", None)
            if not _r or _pm.abilities_off():
                continue
            if (_r[0] == "creature" and perm.is_creature()) or (_r[0] == "equip" and ab.get("label") == "Equipar"):
                _red += _r[1]
                _floor1 = _floor1 or _r[2]
        if ab.get("label") == "Equipar" and pay_cost is not None and any(
                getattr(_pm.card, "metalcraft_equip0", False) and not _pm.abilities_off() for _pm in ctrl.battlefield) \
                and sum(1 for _pm in ctrl.battlefield if "artifact" in _pm.card.types) >= 3:
            pay_cost = Cost(0, ())               # Puresteel Paladin (metalcraft): equip {0}
        if _red and pay_cost is not None and pay_cost.generic:
            _g = max(0, pay_cost.generic - _red)
            if _floor1 and _g == 0 and not pay_cost.pips:
                _g = 1                   # "can't reduce … to less than one mana"
            pay_cost = Cost(_g, pay_cost.pips)
        _abm = []
        if getattr(self, "_any_ability_cost_mod", False) and pay_cost is not None:
            # `card.ability_cost_mod(game, fuente, quien, perm, ab, objetivos) -> ±N` (Fluctuator,
            # Tithe Taker, Kopala…); `card.ability_cost_paid(...)` se avisa si se activó con su ajuste
            _am = 0
            for _pl in self.players:
                for _src in _pl.battlefield:
                    _f = getattr(_src.card, "ability_cost_mod", None)
                    if _f is not None and not _src.abilities_off():
                        _d = _f(self, _src, ctrl, perm, ab, list(targets or ())) or 0
                        if _d:
                            _am += _d
                            _abm.append(_src)
            if _am:
                pay_cost = Cost(max(0, pay_cost.generic + _am), pay_cost.pips)
        _phy_life = 0
        for _pc in (ab.get("phy_pips") or ()):
            # maná phyrexiano ({U/P}): con maná del color si alcanza, si no 2 de vida
            _trial = Cost(pay_cost.generic, tuple(pay_cost.pips) + (_pc,))
            if ctrl.can_pay(_trial, exclude=excl):
                pay_cost = _trial
            else:
                _phy_life += 2
        if _phy_life and ctrl.life <= _phy_life:
            return False
        if not ctrl.can_pay(pay_cost, exclude=excl):
            return False
        # "Tap X untapped artifacts you control" (coste con X: Necron Overlord)
        _xtk = ab.get("x_tap")
        if _xtk:
            _xpool = [pm for pm in ctrl.battlefield if pm is not perm and not pm.tapped
                      and (_xtk in pm.card.types or pm.has_subtype(_xtk))]
            if len(_xpool) < xv:
                return False
            _xpool.sort(key=lambda pm: (pm.card.produces is not None, pm.is_creature()))
            ab = dict(ab, tap_others={"type": _xtk, "n": xv}) if xv else ab
        # "girá N <tipo> enderezados que controles" (cohort, etc.)
        to = ab.get("tap_others")
        tap_victims = []
        if to:
            k = to["type"]
            pool = [pm for pm in ctrl.battlefield if pm is not perm and not pm.tapped and any(
                pm.is_creature() if kk == "creature" else
                (kk in pm.card.types) if kk in ("artifact", "land", "enchantment")
                else pm.card.is_legendary() if kk == "legendary"
                else (pm.card.is_legendary() and pm.is_creature()) if kk == "legendary_creature"
                else pm.has_subtype(kk) for kk in k.split("|"))]
            pool.sort(key=lambda x: (not x.summoning_sick, x.power))
            _tn = to["n"]
            if _tn == "X":                   # "tap X untapped <tipo>": X elegido, o todos los que haya
                _tn = max(0, int(x or 0)) or len(pool)
                xv = _tn
            if len(pool) < _tn:
                return False
            tap_victims = pool[:_tn]
        # costes adicionales: verificar que se pueden pagar ANTES de tocar nada.
        sac_o = ab.get("sacrifice_other")
        pay_life = self.life_cost(ctrl, ab)
        disc = ab.get("discard") or 0
        sac_victims = []
        if sac_o:
            _sot = sac_o["type"]
            if _sot == "@chosen_type":           # "Sacrifice a creature of the chosen type"
                _sot = (getattr(perm, "chosen_type", None) or "@none").lower()
            sac_victims = self._sacrifice_candidates(ctrl, _sot,
                                                     sac_o["count"], exclude=perm)
            if len(sac_victims) < sac_o["count"]:
                return False
        if pay_life and ctrl.life <= pay_life:
            return False   # pagar vida no puede dejarte en 0 o menos
        if disc > 0 and len(ctrl.hand) < disc:
            return False
        rmc = ab.get("rm_counter")
        if rmc and rmc["name"] == "*any*":
            if sum(perm.counters.values()) < rmc["n"]:
                return False
        elif rmc and perm.counters.get(rmc["name"], 0) < rmc["n"]:
            return False   # sin contadores suficientes para pagar el coste
        _xpay = self._extra_cost_plan(ctrl, perm, ab.get("extra_cost") or [])
        if _xpay is None:
            return False   # coste extra impagable (devolver/exiliar/quitar contadores)
        _eng = (ab.get("energy") or 0) + (xv if ab.get("x_energy") else 0)
        if _eng and getattr(ctrl, "energy", 0) < _eng:
            return False   # sin energía suficiente
        if ab.get("can") is not None and not ab["can"](self, perm):
            return False   # coste no-maná propio impagable (exiliar del cementerio, etc.)
        ctrl.pay(pay_cost, exclude=excl)
        for _src in _abm:
            _f = getattr(_src.card, "ability_cost_paid", None)
            if _f is not None:
                _f(self, _src, ctrl, perm, ab)
        _dep0 = self._dep_seq                    # sacrificios del coste (no los de maná)
        if ab.get("pay") is not None:
            ab["pay"](self, perm)        # paga ese coste no-maná (parte del coste: antes de la pila)
        for tv in tap_victims:
            tv.tapped = True
        if _xsrc is not None:
            _left = xv
            for _ck in sorted(_xsrc.counters, key=lambda k: (k in ("+1/+1", "loyalty"), -_xsrc.counters[k])):
                _t = min(_left, max(0, _xsrc.counters.get(_ck, 0)))
                _xsrc.counters[_ck] -= _t
                _left -= _t
            self.log(f"{ctrl.name} quita {xv} contador(es) de {_xsrc.name} (coste)")
        self._mark_ability_used(perm, index, ab)
        if _xrs:
            perm.counters[_xrs] = perm.counters.get(_xrs, 0) - xv
        if ab.get("tap") and not perm.tapped:
            self._push_self_trigger(perm, "becomes_tapped", "se gira")
        if ab.get("exert_self"):
            perm.exerted = True          # no se endereza en tu próximo enderezar
        if rmc and rmc["name"] == "*any*":
            _left = rmc["n"]
            for _ck in sorted(perm.counters, key=lambda k: k != "+1/+1"):
                _t = min(_left, perm.counters.get(_ck, 0))
                perm.counters[_ck] -= _t
                _left -= _t
        elif rmc:
            perm.counters[rmc["name"]] = perm.counters.get(rmc["name"], 0) - rmc["n"]
            self.log(f"{ctrl.name} quita {rmc['n']} contador(es) {rmc['name']} "
                     f"de {perm.name} (coste)")
        if ab.get("tap"):
            perm.tapped = True
        # pagar los costes adicionales (todos son parte del coste, no van a la pila)
        for v in sac_victims:
            self.to_graveyard(v, "coste: sacrificio")
        if pay_life:
            ctrl.life -= pay_life
            self.log(f"{ctrl.name} paga {pay_life} de vida (coste)")
        if _phy_life:
            ctrl.life -= _phy_life
            self.log(f"{ctrl.name} paga {_phy_life} de vida (maná phyrexiano)")
        for _act in _xpay:
            _act()
        if _eng:
            ctrl.energy -= _eng
            self.log(f"{ctrl.name} paga {_eng} de energía (coste)")
        if disc:
            self._pay_discard(ctrl, disc)
        if ab.get("sacrifice_self"):
            # el sacrificio es parte del COSTE: se paga al activar (el efecto ya
            # está en la pila y no necesita al permanente).
            self.to_graveyard(perm, "coste: sacrificio")
        if ab.get("exile_self"):
            # exiliar ESTE permanente como coste (Perpetual Timepiece, etc.).
            if perm in ctrl.battlefield:
                ctrl.battlefield.remove(perm)
                if not perm.is_token and not ctrl.is_commander(perm.card):
                    ctrl.exile.append(perm.card)
                self.note_perm_exiled(perm, by=None)
                self.log(f"{ctrl.name} exilia {perm.name} (coste)")
        self.log(f"{ctrl.name}: {perm.name} activa «{ab.get('label', '')}»")
        self.note_ability(perm.card, f"habilidad: {ab.get('label', '')}", controller=ctrl)
        eff = ab.get("effect")
        _t = list(targets or [])
        is_copy = bool(ab.get("is_copy_ability"))

        def _resolve(g, _eff=eff, _c=ctrl, _p=perm, _tg=_t, _ab=ab, _is_copy=is_copy, _x=xv):
            if _eff:
                g._ability_x = _x            # valor de X para habilidades {X}
                prev = getattr(g, "_trigger_source", None)
                g._trigger_source = _p       # '~' / 'this creature' = la fuente
                try:
                    _eff(g, _c, _p, _tg)
                finally:
                    g._trigger_source = prev
                    g._ability_x = 0
            # recordar esta habilidad para "copiá la última habilidad" (Strionic).
            # La propia habilidad de copia NO se registra (evita copiarse a sí misma).
            if not _is_copy:
                g.last_activated = (_p, _ab, list(_tg))
                if _eff:
                    g.last_ability = {
                        "source": _p.card, "perm": _p, "label": _ab.get("label", ""),
                        "run": (lambda gg, __e=_eff, __c=_c, __p=_p, __tg=_tg, __x=_x:
                                gg._run_with_x(__x, lambda: __e(gg, __c, __p, list(__tg)))),
                    }

        _mana_ab = bool(ab.get("mana_ab") or ab.get("mana_ability"))
        if _mana_ab:
            _resolve(self)               # 605.3: las habilidades de maná no usan la pila
            obj = None                   # (pero SON habilidades activadas: los disparos de abajo sí van)
        else:
            self.stack.append(StackObject(
                ctrl, _resolve, source=perm.card, targets=_t,
                label=f"ability:{perm.name}:{ab.get('label', '')}", kind="ability",
                perm=perm, is_copy_ability=is_copy))
            obj = self.stack[-1]
            obj.x_value = xv                 # las copias de la habilidad conservan su X
        # "whenever you activate an ability …" (dueño del permanente que observa) y
        # "whenever an ability of equipped creature is activated" (equipo anexado):
        # el disparo recibe la habilidad, su objeto en la pila y lo pagado
        _wat = [(src, "you_activated") for src in ctrl.battlefield] + \
            [(src, "ench_activated") for pl in self.players for src in pl.battlefield
             if getattr(src, "enchanting", None) is perm]
        _wat = [(src, k, (src.card.triggers or {}).get(k)) for src, k in _wat]
        _wat = [w for w in _wat if w[2] is not None and not w[0].abilities_off()]
        if _wat:
            _info = {"subject": perm, "ability": ab, "obj": obj, "activator": ctrl,
                     "sacrificed": sum(1 for d in self.departures if d["seq"] > _dep0 and d["kind"] == "sacrificed"),
                     "life_paid": (pay_life or 0) + (_phy_life or 0), "mana_ability": _mana_ab}
            for src, _k, cb in _wat:
                self.stack.append(StackObject(
                    src.controller, (lambda g, _cb=cb, _s=src, _kw=dict(_info): g._run_trigger(_cb, _s, _kw)),
                    source=src, label=f"{_k}:{src.name}", kind="trigger", perm=src))
        # Harsh Mentor / Avalanche of Sector 7: "whenever an opponent activates an ability of …"
        if any((pm.card.triggers or {}).get("opp_activated") for pl in self.players if pl is not ctrl
               for pm in pl.battlefield):
            for pl in self.players:
                if pl is ctrl or pl.lost:
                    continue
                for src in list(pl.battlefield):
                    cb = (src.card.triggers or {}).get("opp_activated")
                    if cb and not src.abilities_off():
                        self.stack.append(StackObject(
                            pl, (lambda g, _cb=cb, _s=src, _pm=perm, _c=ctrl, _ma=_mana_ab:
                                 g._run_trigger(_cb, _s, {"activator": _c, "subject": _pm, "mana_ability": _ma})),
                            source=src, label=f"opp_activated:{src.name}", kind="trigger", perm=src))
        self._targeted_triggers(ctrl, _t, spell=False)
        if obj is None:                  # habilidad de maná: solo sus disparos (y los del coste) usan la pila
            return self._after_stack_push(ctrl, self.stack[-1]) if self.stack else True
        return self._after_stack_push(ctrl, obj)

    _SPEC_OK = {
        "opp_creature": lambda o: isinstance(o, Permanent) and o.is_creature(),
        "own_creature": lambda o: isinstance(o, Permanent) and o.is_creature(),
        "any_creature": lambda o: isinstance(o, Permanent) and o.is_creature(),
        "opp_player": lambda o: isinstance(o, Player) and not o.has_hexproof(),
        "any_artifact": lambda o: isinstance(o, Permanent) and "artifact" in o.card.types,
        "any_enchantment": lambda o: isinstance(o, Permanent) and "enchantment" in o.card.types,
        "any_art_ench": lambda o: isinstance(o, Permanent)
        and bool({"artifact", "enchantment"} & o.card.types),
        "any_planeswalker": lambda o: isinstance(o, Permanent)
        and o.is_planeswalker(),
        "any_nonland": lambda o: isinstance(o, Permanent) and not o.card.is_land(),
        "any_perm": lambda o: isinstance(o, Permanent),
        "any_acel": lambda o: isinstance(o, Permanent) and (
            o.is_creature() or bool({"artifact", "enchantment", "land"} & set(o.card.types))),
        "own_perm": lambda o: isinstance(o, Permanent),
        "ben_artifact": lambda o: isinstance(o, Permanent) and "artifact" in o.card.types,
        "ben_creature": lambda o: isinstance(o, Permanent) and o.is_creature(),
        "own_nt_artifact": lambda o: isinstance(o, Permanent) and "artifact" in o.card.types and not o.is_token,
        "own_nonpilot": lambda o: isinstance(o, Permanent) and o.is_creature() and not o.has_subtype("Pilot"),
        "stack_spell": lambda o: isinstance(o, StackObject),
        "stack_ability": lambda o: isinstance(o, StackObject),
    }

    def split_mode_targets(self, modes, picks, targets) -> dict:
        """Reparte los objetivos de un hechizo MODAL entre los modos elegidos según
        el tipo que pide cada uno (antes cada modo recibía TODOS: 'destruí un
        artefacto' destruía también la criatura y apuntaba al jugador)."""
        rest = list(targets or [])
        out = {}
        for mi in picks:
            if not (0 <= mi < len(modes)):
                continue
            spec = modes[mi].get("target_spec")
            if not spec:
                out[mi] = []
                continue
            ok = self._SPEC_OK.get(spec, lambda o: True)
            n = max(1, modes[mi].get("target_count", 1) or 1)
            mine = [o for o in rest if ok(o)][:n]
            for o in mine:
                rest.remove(o)
            out[mi] = mine
        return out

    # gancho opcional (lo instala la capa de efectos): fn(game, ctrl, copy_obj) para
    # "you may choose new targets for the copy"
    copy_retarget = None

    def copy_spell_on_stack(self, obj, controller=None, mod=None, retarget=False):
        """Pone en la pila una COPIA del hechizo `obj` (StackObject). La copia se
        resuelve con el mismo efecto y objetivos y luego deja de existir (no va a
        ninguna zona). Cubre Fork / Twincast / Reverberate. La copia de un hechizo
        de PERMANENTE se vuelve una ficha al resolverse (regla 707.10); `mod(card)`
        aplica las excepciones de la copia ("except it isn't legendary").
        `retarget`: quien copia puede elegir nuevos objetivos. Devuelve la copia."""
        src = getattr(obj, "source", None)
        if src is None or getattr(src, "uncopyable", False):
            return None
        ctrl = controller or obj.controller
        tgts = list(getattr(obj, "targets", None) or [])
        picks = list(getattr(obj, "chosen_modes", None) or [])
        _perm_types = {"creature", "artifact", "enchantment", "planeswalker", "land", "battle"}

        _hold = {}

        def _resolve(g, _src=src, _ctrl=ctrl, _tgts=tgts, _picks=picks):
            prev_x = g.spell_x
            g.spell_x = getattr(_src, "_cast_x", 0) or 0     # la copia conserva X
            _co = _hold.get("o")
            if _co is not None:
                _tgts = list(_co.targets or [])        # objetivos (nuevos) de la copia
            try:
                _resolve_copy(g, _src, _ctrl, _tgts, _picks)
            finally:
                g.spell_x = prev_x

        def _resolve_copy(g, _src, _ctrl, _tgts, _picks):
            g.note_ability(_src, "copia del hechizo se resuelve", controller=_ctrl)
            if set(getattr(_src, "types", ()) or ()) & _perm_types:
                c2 = copy.deepcopy(getattr(_src, "_real", None) or _src)
                c2._resolving_cast = False
                c2._not_created = True          # se vuelve ficha: no es "crear" (dobladores no aplican)
                if mod is not None:
                    mod(c2)
                g.move_to_battlefield(c2, _ctrl, is_token=True)
                g.log(f"la copia de {_src.name} entra como ficha")
                return
            if getattr(_src, "modes", None):
                # la copia reproduce los MISMOS modos que eligió el original
                idxs = _picks if _picks else [0]
                per_mode = g.split_mode_targets(_src.modes, idxs, _tgts)
                for mi in idxs:
                    if 0 <= mi < len(_src.modes):
                        e = _src.modes[mi].get("effect")
                        if e:
                            e(g, _ctrl, per_mode.get(mi, []))
            elif _src.on_cast_resolve:
                _src.on_cast_resolve(g, _ctrl, _tgts)
            else:
                g.log(f"copia de {_src.name} (efecto complejo: no se simula en detalle)")
            # una copia no se pone en ninguna zona: deja de existir al resolverse

        cp = StackObject(ctrl, _resolve, source=src, targets=tgts, label=f"copy:{src.name}")
        _hold["o"] = cp
        self.stack.append(cp)
        self.log(f"{ctrl.name} copia el hechizo {src.name}")
        if retarget and tgts and Game.copy_retarget is not None:
            Game.copy_retarget(self, ctrl, cp)
        # "if you would copy a spell one or more times, instead copy it that many times
        # plus an additional time" (una vez por efecto de copia: misma resolución)
        _ex = sum(getattr(pm.card, "spell_copy_extra", 0) or 0 for pm in ctrl.battlefield
                  if not pm.abilities_off())
        _key = (self.turn, getattr(self, "_res_seq", 0), id(obj))
        if _ex and not getattr(self, "_copy_extra_on", False) and getattr(self, "_copy_extra_key", None) != _key:
            self._copy_extra_key = _key
            self._copy_extra_on = True
            try:
                for _ in range(_ex):
                    self.copy_spell_on_stack(obj, controller=ctrl, mod=mod, retarget=True)
            finally:
                self._copy_extra_on = False
        if self.listens("spell_copied"):          # "whenever you copy a spell" (Kalamax, Parnesse…)
            self.emit("spell_copied", player=ctrl, card=src, obj=obj, copy=cp)
        return cp

    def copy_ability_on_stack(self, obj, controller=None):
        """Pone en la pila una COPIA de una habilidad `obj` (StackObject de tipo
        'ability'/'trigger') que aún está en la pila. Re-ejecuta el mismo efecto
        (misma fuente y objetivos). Cubre Strionic Resonator apuntando a una
        habilidad concreta (no solo 'la última')."""
        if obj is None or getattr(obj, "resolve", None) is None:
            return
        ctrl = controller or obj.controller
        src = getattr(obj, "source", None)
        label = getattr(obj, "label", "")

        def _resolve(g, _r=obj.resolve):
            _r(g)   # re-ejecuta el efecto de la habilidad copiada (con su mismo X)

        self.stack.append(StackObject(
            ctrl, _resolve, source=src, label=f"copy:{label}", kind="ability",
            perm=getattr(obj, "perm", None)))
        self.stack[-1].x_value = getattr(obj, "x_value", 0)
        self.log(f"{ctrl.name} copia la habilidad ({label})")

    def _run_with_x(self, x, fn):
        """Corre `fn` con el X de una habilidad activada (`_ability_x`): las copias conservan
        el X de la original (regla 707.10)."""
        prev = self.__dict__.get("_ability_x", 0)
        self._ability_x = x or 0
        try:
            return fn()
        finally:
            self._ability_x = prev

    def copy_last_ability(self, ctrl):
        """Copia (vuelve a ejecutar) la última habilidad COPIABLE resuelta —
        activada O disparada— sin volver a pagar su coste. Aproximación de Strionic
        Resonator: como el motor resuelve las habilidades al instante y sin ventana
        de prioridad, se copia la más reciente registrada en `last_ability`."""
        la = self.last_ability
        if not la or not la.get("run"):
            self.log(f"{ctrl.name}: no hay habilidad reciente para copiar")
            return
        label = la.get("label", "")
        self.note_ability(la.get("source"), f"copia de «{label}»", controller=ctrl)
        self.log(f"{ctrl.name} copia la habilidad «{label}»")
        la["run"](self)
        self.sba()

    def _extra_cost_plan(self, ctrl, perm, extra):
        """Costes extra de activadas (batch 21): devuelve una lista de acciones a
        ejecutar al pagar, o None si alguno no se puede pagar."""
        acts = []
        for kind, cls, n in extra:
            if kind == "bounce":
                def ok(pm, _c=cls):
                    return pm is not perm and (pm.is_creature() if _c == "creature" else
                                               pm.card.is_land() if _c == "land" else
                                               _c in pm.card.types or _c == "permanent" or pm.has_subtype(_c)
                                               or pm.name.lower() == _c)
                pool = sorted([pm for pm in ctrl.battlefield if ok(pm) and not ctrl.is_commander(pm.card)],
                              key=lambda pm: (not pm.tapped, _cmc_card(pm.card)))
                if len(pool) < n:
                    return None
                for v in pool[:n]:
                    acts.append(lambda _v=v: (ctrl.battlefield.remove(_v) if _v in ctrl.battlefield else None,
                                              None if _v.is_token else ctrl.hand.append(getattr(_v.card, "_real", None) or _v.card)))
            elif kind == "bounce_self":
                acts.append(lambda: (ctrl.battlefield.remove(perm) if perm in ctrl.battlefield else None,
                                     None if perm.is_token else ctrl.hand.append(getattr(perm.card, "_real", None) or perm.card)))
            elif kind == "exile_gy":
                pool = [c for c in ctrl.graveyard if (not cls or (cls == "creature" and c.is_creature())
                                                      or (cls == "instant or sorcery" and {"instant", "sorcery"} & c.types)
                                                      or cls in c.types)]
                if len(pool) < n:
                    return None
                for c in pool[-n:]:
                    acts.append(lambda _c=c: (ctrl.graveyard.remove(_c), ctrl.exile.append(_c)) if _c in ctrl.graveyard else None)
            elif kind == "rm_counter_any":
                pool = [pm for pm in ctrl.battlefield if (sum(pm.counters.values()) if cls is None else pm.counters.get(cls, 0)) >= n]
                if not pool:
                    return None
                v = min(pool, key=lambda pm: pm.counters.get(cls or "+1/+1", 0))

                def _rm(_v=v, _k=cls, _n=n):
                    kk = _k or next((k for k, c in _v.counters.items() if c > 0), None)
                    if kk:
                        _v.counters[kk] = _v.counters.get(kk, 0) - _n
                acts.append(_rm)
            elif kind == "rm_ctr_among":
                # "Remove N counters from among other artifacts, creatures, and planeswalkers you control"
                # (Tekuthal): se reparten entre varios; primero los contadores malos y la carga sobrante.
                def _okp(pm, _c=cls):
                    return pm is not perm and (pm.is_creature() or bool({"artifact", "planeswalker"} & pm.card.types))
                units = []
                for pm in ctrl.battlefield:
                    if not _okp(pm):
                        continue
                    for k, c in pm.counters.items():
                        for i in range(max(0, c)):
                            _smax = getattr(pm.card, "station_max", 0) or 0
                            pri = (0 if k in ("-1/-1", "stun") else
                                   1 if k == "charge" and _smax and c - i > _smax else
                                   2 if k == "charge" and not _smax and not getattr(pm.card, "uses_charge", False) else
                                   4 if k in ("loyalty", "+1/+1") else 3)
                            units.append((pri, -c, pm.uid, pm, k))
                if len(units) < n:
                    return None
                units.sort(key=lambda u: u[:3])

                def _rma(_us=[(u[3], u[4]) for u in units[:n]]):
                    for _v, _k in _us:
                        if _v.counters.get(_k, 0) > 0:
                            _v.counters[_k] -= 1
                    self.log(f"{ctrl.name} quita {len(_us)} contadores de entre sus permanentes (coste)")
                acts.append(_rma)
            elif kind == "fn":
                # coste extra a medida: cls(game, ctrl, perm) -> acción a ejecutar al pagar, o None
                _fa = cls(self, ctrl, perm)
                if _fa is None:
                    return None
                acts.append(_fa)
            elif kind == "rm_all_counters":
                # "Remove all <kind> counters from ~" (Jar of Eyeballs, Vish Kal): X = los quitados
                def _rmall(_k=cls):
                    perm._removed_x = max(0, perm.counters.get(_k, 0))
                    perm.counters[_k] = 0
                acts.append(_rmall)
            elif kind == "put_counter_self":
                acts.append(lambda _k=cls, _n=n: self.add_counters(perm, _k, _n))
            elif kind == "untap_tapped":
                # "Untap N tapped <tipo> you control" como coste (Halo Fountain)
                pool = sorted([pm for pm in ctrl.battlefield if pm.tapped and pm is not perm and (
                    pm.is_creature() if cls == "creature" else cls in pm.card.types)], key=lambda pm: -pm.power)
                if len(pool) < n:
                    return None
                for v in pool[:n]:
                    acts.append(lambda _v=v: setattr(_v, "tapped", False))
            elif kind == "hand_top":
                if not ctrl.hand:
                    return None
                acts.append(lambda: ctrl.library.append(ctrl.hand.pop(
                    min(range(len(ctrl.hand)), key=lambda i: (not ctrl.hand[i].is_land(), 0)))) if ctrl.hand else None)
            else:
                return None
        return acts

    def _static_prevention(self, source, target, amount, combat):
        """'If a source would deal damage to you, prevent N of that damage' y
        'prevent all damage that would be dealt to X by Y' (batch 21)."""
        cw = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}
        s_ctrl = getattr(source, "controller", None) if source is not None else getattr(self, "_fx_controller", None)
        for pl in self.players:
            for pm in pl.battlefield:
                for who, n, src_f, kind in (getattr(pm.card, "prevent_static", None) or ()):
                    if pm.abilities_off() or amount <= 0:
                        continue
                    if kind == "combat" and not combat or kind == "noncombat" and combat:
                        continue
                    ok_t = ((who == "you" and target is pl) or
                            (who in ("this creature", "~") and target is pm) or
                            (who == "enchanted creature" and target is getattr(pm, "enchanting", None)) or
                            (who in ("creatures you control", "other creatures you control") and isinstance(target, Permanent)
                             and target.controller is pl and target.is_creature() and
                             (who == "creatures you control" or target is not pm)) or
                            (who.startswith("you ") and (target is pl or (isinstance(target, Permanent)
                                                                          and target.controller is pl))))
                    if not ok_t:
                        continue
                    if "opponent" in src_f and (s_ctrl is None or s_ctrl is pl):
                        continue
                    if "don't control" in src_f and (s_ctrl is None or s_ctrl is pl):
                        continue
                    if "creature" in src_f and not (isinstance(source, Permanent) and source.is_creature()):
                        continue
                    if src_f.startswith("artifact") and not (isinstance(source, Permanent) and "artifact" in source.card.types):
                        continue
                    _c = next((v for k, v in cw.items() if k in src_f), None)
                    if _c and not (source is not None and _c in {x for pp in (getattr(getattr(source, "card", source).cost,
                                                                                     "pips", None) or ())
                                                                 for x in str(pp).upper()}):
                        continue
                    amount -= min(n, amount)
        return amount

    def _addcost_kind_ok(self, pm, kind, card, player) -> bool:
        if pm.card is card or player.is_commander(pm.card):
            return False
        if kind == "nonland permanent":
            return not pm.card.is_land()
        if kind == "creature":
            return pm.is_creature()
        return kind == "permanent" or kind in pm.card.types or pm.has_subtype(kind)

    def _static_cost_reduction(self, player: "Player", card: Card) -> int:
        """Reducción de coste genérico que dan permanentes del jugador a los
        hechizos que lanza ('creature spells you cast cost {N} less', etc.).
        card.spell_discount = (monto, filtro) con filtro any/creature/noncreature/
        instant_sorcery/artifact."""
        types = getattr(card, "types", set())
        total = 0
        if getattr(player, "_affinity_next_turn", None) == self.turn:
            # Saheeli, the Gifted +1: el próximo hechizo tiene afinidad por artefactos
            total += sum(1 for pm in player.battlefield if "artifact" in pm.card.types)
        for cz in getattr(player, "command", ()) or ():
            _ed = getattr(cz, "spell_discount", None) if getattr(cz, "eminence", False) else None
            if _ed and callable(_ed[1]) and cz is not card and _ed[1](card):
                total += _ed[0]          # eminence: también desde la zona de mando (The Ur-Sphinx)
        for _h in player.__dict__.get("cost_red_hooks") or ():
            total += _h(self, player, card) or 0       # "the next spell you cast this turn costs {N} less"
        for pm in list(player.battlefield) + list(getattr(player, "emblems", ()) or ()):
            disc = getattr(pm.card, "spell_discount", None)
            if not disc:
                continue
            amt, filt = disc
            if getattr(filt, "_wp", False):          # filtro que mira al jugador (orden del hechizo)
                ok = filt(card, player, self)
            elif getattr(filt, "_pm", False):        # filtro que depende del permanente (Cloud Key: tipo elegido)
                ok = filt(card, pm)
            else:
                ok = filt(card) if callable(filt) else (filt == "any"
                  or (filt == "creature" and "creature" in types)
                  or (filt == "noncreature" and "creature" not in types)
                  or (filt == "instant_sorcery" and ({"instant", "sorcery"} & types))
                  or (filt == "artifact" and "artifact" in types))
            if ok:
                total += amt(self, player, card, pm) if callable(amt) else amt   # monto variable (fx_*)
        return total

    def castable_from_top(self, p: "Player"):
        """Carta de arriba de la biblioteca lanzable ('you may cast creature spells
        from the top of your library': Future Sight, Elven Chorus…), o None."""
        _r = self._top_permit(p)
        return _r[0] if _r else None

    def _top_permit(self, p: "Player"):
        """(carta de arriba, permanente que lo permite) o None. Prefiere los permisos sin
        coste adicional (`cast_top_extra` = (puede_pagar(game, p), pagar(game, p)))."""
        if not p.library:
            return None
        top = p.library[-1]
        if top.is_land():
            return None
        found = []
        for pm in p.battlefield:
            k = getattr(pm.card, "cast_top", None)
            if not k or pm.abilities_off() or not self._top_ok(pm, p):
                continue
            if getattr(self, "_top_nohook", False) and getattr(pm.card, "top_play_hook", None):
                continue
            ok = False
            if callable(k):
                ok = bool(k(top))            # "creature spells with power 4 or greater" (Thundermane)
            elif k == "any" or (k == "creature" and top.is_creature()) or (
                    k in top.types) or (k == "noncreature" and not top.is_creature()):
                ok = True
            elif k == "art_colorless" and ("artifact" in top.types or not (
                    top.cost is not None and set("WUBRG") & {x for pp in top.cost.pips for x in str(pp).upper()})):
                ok = True                    # Mystic Forge: artefactos y hechizos incoloros
            elif isinstance(k, str) and k.startswith("sub:") and any(
                    x in top.types or x.lower() in {st.lower() for st in top.subtypes} for x in k[4:].split("|")):
                ok = True
            _xt = getattr(pm.card, "cast_top_extra", None)
            if ok and (_xt is None or _xt[0](self, p)):
                found.append((_xt is not None, pm))
        if not found:
            return None
        found.sort(key=lambda x: x[0])
        return top, found[0][1]

    def _top_ok(self, pm, p) -> bool:
        cond = getattr(pm.card, "cast_top_cond", None)
        if cond is None:
            return True
        try:
            return bool(cond(self, p))
        except Exception:  # noqa: BLE001
            return False

    def _top_hook_src(self, p: "Player", top, land=False):
        """Permiso 'jugar desde la cima' con disparo/límite propio (card.top_play_hook):
        se usa solo si ningún permiso sin límite cubre la carta."""
        hooks = [pm for pm in p.battlefield if getattr(pm.card, "top_play_hook", None)
                 and not pm.abilities_off() and self._top_ok(pm, p)]
        if not hooks:
            return None
        if land:
            plain = any(getattr(pm.card, "play_lands_top", False) and not getattr(pm.card, "top_play_hook", None)
                        and self._top_ok(pm, p) for pm in p.battlefield)
        else:
            self._top_nohook = True
            try:
                plain = self.castable_from_top(p) is top
            finally:
                self._top_nohook = False
        return None if plain else hooks[0]

    def cast_from_top(self, p: "Player", targets=None) -> bool:
        _r = self._top_permit(p)
        if _r is None:
            return False
        top, _via = _r
        _hk = self._top_hook_src(p, top)
        top._lib_cast = (self.turn, getattr(p, "spells_cast_turn", 0) + 1)   # "cast … from your library"
        p.library.pop()
        p.hand.append(top)
        ok = False
        _prev_ct = getattr(self, "_casting_from_top", None)
        self._casting_from_top = top
        top._cast_top_via = _via
        top._cast_top_turn = self.turn           # "if you cast a creature spell this way, …"
        try:
            ok = self.cast(p, top, targets=targets)
        finally:
            self._casting_from_top = _prev_ct
            if not ok and top in p.hand:
                p.hand.remove(top)
                p.library.append(top)
                top._cast_top_turn = None
        if ok:
            top._cast_top_turn = self.turn
            _xt = getattr(_via.card, "cast_top_extra", None)
            if _xt is not None:
                _xt[1](self, p)              # coste adicional del permiso (Into the Pit: sacrificar)
        if ok:
            self.log(f"{p.name} lanza {top.name} desde la cima de la biblioteca")
            if _hk is not None:
                _hk.card.top_play_hook(self, _hk, top)
        return ok

    def _static_cost_increase(self, player: "Player", card: Card) -> int:
        """Impuesto de coste (stax) que dan permanentes EN JUEGO a los hechizos que
        lanza `player`. card.spell_tax = (monto, filtro, quien) con quien in
        {'all','opponents'} y filtro any/creature/noncreature/instant_sorcery/artifact."""
        types = getattr(card, "types", set())
        total = 0
        for pm in self.all_permanents():
            tx = getattr(pm.card, "spell_tax", None)
            if not tx:
                continue
            amt, filt, whose = tx
            if whose == "opponents" and pm.controller is player:
                continue
            if callable(amt):
                amt = amt(self, pm, player, card) or 0     # monto/condición variable (fx_*)
            ok = filt(card) if callable(filt) else (filt == "any"
                  or (filt == "creature" and "creature" in types)
                  or (filt == "noncreature" and "creature" not in types)
                  or (filt == "instant_sorcery" and ({"instant", "sorcery"} & types))
                  or (filt == "artifact" and "artifact" in types))
            if ok:
                total += amt
        return total

    def set_day_night(self, value: str):
        """Cambia a 'day'/'night' y transforma las cartas daybound/nightbound a la
        cara correcta (daybound: frente=día, dorso=noche; nightbound al revés)."""
        if value == self.day_night:
            return
        self.day_night = value
        self.log(f"Ahora es de {'día' if value == 'day' else 'noche'}")
        for _pl in self.players:
            for _pm in list(_pl.battlefield):
                if "daynight" in (_pm.card.triggers or {}):
                    self._push_self_trigger(_pm, "daynight", "cambia día/noche")
        for pl in self.players:
            for perm in list(pl.battlefield):
                faces = getattr(perm, "_dfc_faces", None)
                if faces:
                    front = faces[0]
                else:
                    # aún no transformado: la cara actual es el frente
                    if getattr(perm.card, "back_face", None) is None:
                        continue
                    front = perm.card
                # sólo las cartas daybound/nightbound se transforman con el día/noche
                if not (getattr(front, "daybound", False)
                        or getattr(front, "nightbound", False)):
                    continue
                # frente = cara de día; dorso = cara de noche
                want_front = (value == "day")
                idx = getattr(perm, "_dfc_idx", 0)
                if (idx == 0) != want_front:
                    self.transform(perm)

    def _update_day_night(self, active: "Player"):
        """Regla simplificada: si el jugador activo no lanzó hechizos este turno,
        se hace de noche; si alguien lanzó 2+ hechizos, se hace de día."""
        if self.day_night is None:
            return
        casts = getattr(self, "spells_this_turn", 0)
        if self.day_night == "day" and casts == 0:
            self.set_day_night("night")
        elif self.day_night == "night" and casts >= 2:
            self.set_day_night("day")

    def transform(self, perm: "Permanent") -> bool:
        """Da vuelta un permanente de doble cara (transform): intercambia su carta
        actual con la cara trasera, conservando contadores/estado. Devuelve True si
        transformó."""
        faces = getattr(perm, "_dfc_faces", None)
        if faces is None:
            back = getattr(perm.card, "back_face", None)
            if back is None:
                return False
            faces = perm._dfc_faces = [perm.card, back]
            perm._dfc_idx = 0
        perm._dfc_idx ^= 1
        perm.card = faces[perm._dfc_idx]
        self.log(f"{perm.name} se transforma")
        self.sba()
        return True

    def play_dfc_back(self, player: "Player", front: Card, targets=None,
                      chosen_modes=None, x_value=None):
        """Juega la cara TRASERA de un DFC modal desde la mano (Pathway, DFC modal
        tierra/hechizo). Sólo modal: la trasera tiene su propio coste."""
        back = getattr(front, "back_face", None)
        if back is None or getattr(front, "dfc", None) != "modal":
            return False
        if front not in player.hand:
            return False
        # canjeamos el frente por el dorso en la mano y jugamos el dorso
        idx = player.hand.index(front)
        player.hand[idx] = back
        if back.is_land():
            ok = self.play_land(player, back)
        else:
            ok = self.cast(player, back, targets=targets,
                           chosen_modes=chosen_modes, x_value=x_value)
        if ok is False and back in player.hand:      # revertir si no se pudo
            player.hand[player.hand.index(back)] = front
        return ok

    def land_limit(self, player: "Player") -> int:
        """Cuántas tierras puede jugar este turno: 1 + las 'additional land' que
        le den sus permanentes en juego (Exploration, Azusa, etc.)."""
        extra = sum(getattr(pm.card, "extra_land", 0) or 0
                    for pm in player.battlefield)
        extra += sum(getattr(pm.card, "extra_land_all", 0) or 0
                     for pl in self.players for pm in pl.battlefield)      # Rites of Flourishing
        if any(getattr(pm.card, "self_no_lands", False) and not pm.abilities_off() for pm in player.battlefield):
            return 0                     # "you can't play lands"
        if getattr(player, "no_land_turn", None) == self.turn or any(
                getattr(pm.card, "global_no_lands", False) and not pm.abilities_off()
                for pl in self.players for pm in pl.battlefield):
            return 0
        elt = getattr(player, "extra_land_turn", None)
        if elt and elt[0] == self.turn:          # "you may play an additional land this turn"
            extra += elt[1]
        return 1 + extra

    def play_land(self, player: "Player", card: Card) -> bool:
        if player.lands_played >= self.land_limit(player):
            return False
        if card in player.hand:
            player.hand.remove(card)
        elif card in player.graveyard:            # Crucible of Worlds / Ramunap
            player.graveyard.remove(card)
        elif player.library and player.library[-1] is card:   # Courser / Oracle of Mul Daya
            _hk = self._top_hook_src(player, card, land=True)
            player.library.pop()
            if _hk is not None:
                _hk.card.top_play_hook(self, _hk, card)
        player.lands_played += 1
        self.log(f"{player.name} juega tierra {card.name}")
        self.table_event("land", player, card)
        _lp = self.move_to_battlefield(card, player)
        if _lp is not None:
            _lp._played_turn = self.turn          # "lands that enter without being played"
        self.emit("land_played", player=player, card=card)     # "whenever you play a card …"
        return True

    # -- jugar/activar fuera del campo (compartido por humano y bots) ------ #
    def play_from_graveyard(self, p: "Player", card: Card,
                            targets=None, chosen_modes=None) -> bool:
        """Juega una carta desde el cementerio según su `gy_play` (flashback,
        escape, unearth, embalm, disturb, recursión). Devuelve True si se jugó."""
        import cards as _cards
        gp = self.gy_play_of(p, card)
        cost = gp.get("cost")
        if not gp or card not in p.graveyard:
            return False
        if gp.get("cond") is not None:
            try:
                if not gp["cond"](self, p):
                    return False         # "you may cast this card from your graveyard if …"
            except Exception:  # noqa: BLE001
                return False
        if cost is not None and not p.can_pay(cost):
            return False
        _gtn = gp.get("tap_n")              # "Flashback—Tap three untapped white creatures you control"
        _gtv = []
        if _gtn:
            _gtv = sorted([x for x in p.battlefield if not x.tapped and _gtn[1](x)],
                          key=lambda x: (x.attacking is not None, x.power))
            if len(_gtv) < _gtn[0]:
                return False
            _gtv = _gtv[:_gtn[0]]
        # retrace (descartar una tierra) / jump-start (descartar una carta)
        disc_kind = gp.get("discard")
        disc_n = max(1, int(gp.get("discard_n", 1) or 1))
        disc_pool = []
        if disc_kind:
            disc_pool = [c for c in p.hand if disc_kind == "any" or c.is_land()]
            if len(disc_pool) < disc_n:
                return False
        m, after = gp.get("mode"), gp.get("after")
        if m == "mayhem" and getattr(card, "_discarded_turn", None) != self.turn:
            return False
        if m == "harmonize" and cost is not None:
            cr = [pm for pm in p.creatures() if not pm.tapped and pm.attacking is None]
            if cr:
                best = max(cr, key=lambda x: x.power)
                red = min(cost.generic, max(0, best.power))
                if red:
                    best.tapped = True
                    cost = Cost(cost.generic - red, cost.pips)
                    self.log(f"{p.name} gira {best.name} para armonizar (-{red})")
        def _discard_for_play():
            for _k in range(disc_n if disc_pool else 0):
                _discard_one()
            if gp.get("on_cast") is not None:
                gp["on_cast"](self, p, card)   # p. ej. marcar "una vez por turno" del permiso

        def _discard_one():
            disc_pool[:] = [c for c in disc_pool if c in p.hand]
            if not disc_pool:
                return
            pol = p.policy
            pick = None
            if disc_kind == "any" and pol is not None and hasattr(pol, "choose_discard"):
                try:
                    pick = pol.choose_discard(self, p)
                except Exception:  # noqa: BLE001
                    pick = None
                if pick not in disc_pool:
                    pick = None
            pick = pick or min(disc_pool, key=lambda c: (not c.is_land(), _cmc_card(c)))
            p.hand.remove(pick)
            self.log(f"{p.name} descarta {pick.name} ({m})")
            self.discard_card(p, pick)
        if gp.get("alt_haste"):
            return self.cast_alt_haste(p, card, gp["alt_haste"])     # "cast this card from your graveyard using blitz"
        if gp.get("grant"):
            return self._play_gy_granted(p, card, gp, cost, targets, chosen_modes, _discard_for_play)
        if m == "aftermath":
            # secuela: se lanza SÓLO desde el cementerio, resuelve su efecto y exilia.
            if cost is not None:
                p.pay(cost)
            p.graveyard.remove(card)
            eff = gp.get("effect")
            if eff:
                eff(self, p, targets or [])
            p.exile.append(card)
            self.log(f"{p.name} lanza la secuela de {card.name}")
            self.sba()
            return True
        for _x in _gtv:
            _x.tapped = True
            self._push_self_trigger(_x, "becomes_tapped", "se gira")
        if _gtv:
            self.log(f"{p.name} gira {', '.join(x.name for x in _gtv)} ({m})")
        if gp.get("energy"):
            if getattr(p, "energy", 0) < gp["energy"]:
                return False             # "Unearth—Pay eight {E}"
            p.energy -= gp["energy"]
            self.log(f"{p.name} paga {gp['energy']} de energía ({m})")
        if gp.get("tap_creature"):
            # "Flashback—Tap an untapped white creature you control" (Prismatic Strands)
            _tq = gp["tap_creature"]
            _tc = [x for x in p.creatures() if not x.tapped and (_tq == "any" or _tq in _obj_colors(x.card))]
            if not _tc:
                return False
            _tv = min(_tc, key=lambda x: (x.attacking is not None, x.power))
            _tv.tapped = True
            self.log(f"{p.name} gira {_tv.name} (coste de {m})")
        if gp.get("sac_n"):
            # "Flashback—Sacrifice N creatures" (Dread Return)
            _sv = sorted([x for x in p.creatures() if not p.is_commander(x.card)], key=lambda x: (x.power, x.toughness))
            if len(_sv) < gp["sac_n"]:
                return False
            for x in _sv[:gp["sac_n"]]:
                self.to_graveyard(x, "sacrificio (flashback)")
        if m == "escape":
            others = [x for x in p.graveyard if x is not card]
            need = gp.get("exile_n", 0) or 0
            if len(others) < need:
                return False
            card._escaping = True
            card._escape_exiled = list(others[:need])     # "cards exiled with this creature" (Skyway Robber)
            for x in others[:need]:
                p.graveyard.remove(x)
                p.exile.append(x)
            if need:
                self.log(f"{p.name} exilia {need} carta(s) del cementerio (escape)")
        if gp.get("adventure"):
            # "you may cast it from your graveyard as an Adventure" (Hildibrand)
            p.graveyard.remove(card)
            p.hand.append(card)
            ok = self.cast_adventure(p, card, targets=targets)
            if not ok and card in p.hand:
                p.hand.remove(card)
                p.graveyard.append(card)
            return ok
        if m == "embalm":
            if cost is not None:
                p.pay(cost)
            p.graveyard.remove(card)
            p.exile.append(card)
            _cards.make_token(self, p, card.name, card.power, card.toughness,
                              kw=tuple(getattr(card, "keywords", ()) or ()),
                              subtypes=tuple(getattr(card, "subtypes", ()) or ()))
            self.log(f"{p.name} crea una ficha de {card.name} (embalm/eternalize)")
            self.sba()
            return True
        is_spell = bool({"instant", "sorcery"} & card.types) and not card.is_creature()
        if not is_spell and after != "hand" and not gp.get("cast"):
            if cost is not None:
                p.pay(cost)
            _discard_for_play()
            p.graveyard.remove(card)
            perm = self.move_to_battlefield(card, p)
            if perm is None:
                return False        # no era permanente: no se pudo poner en juego
            if m == "unearth":
                perm.summoning_sick = False
                lst = getattr(self, "unearth_eot", None)
                if lst is None:
                    lst = self.unearth_eot = []
                lst.append((p, card))
            self.log(f"{p.name} devuelve {card.name} del cementerio al campo ({m})")
            self.sba()
            return True
        if after == "hand":
            if gp.get("pay_life") and p.life <= gp["pay_life"]:
                return False
            if cost is not None:
                p.pay(cost)
            if gp.get("pay_life"):
                p.life -= gp["pay_life"]
                self.log(f"{p.name} paga {gp['pay_life']} de vida")
            _discard_for_play()
            p.graveyard.remove(card)
            p.hand.append(card)
            self.emit("leaves_graveyard", player=p, card=card)
            self.log(f"{p.name} devuelve {card.name} del cementerio a la mano")
            return True
        # hechizo (flashback / escape / disturb): lanzar por el coste alternativo,
        # luego exiliar. Se reusa cast() sobreescribiendo el coste temporalmente.
        # La carta queda marcada para ir al exilio cuando deje la pila: si cast()
        # pausa por una reacción del humano (ReactionPause), el código de abajo no
        # corre, y antes la carta volvía al cementerio y se relanzaba.
        _discard_for_play()
        p.graveyard.remove(card)
        orig = card.cost
        card._exile_after_cast = after != "graveyard"
        ok = False
        card._cast_zone = "graveyard"
        try:
            if cost is not None:
                card.cost = cost
            ok = self.cast(p, card, targets=targets, chosen_modes=chosen_modes)
        except ReactionPause:
            ok = True            # está en la pila esperando la reacción
            raise
        finally:
            card.cost = orig
            card._cast_zone = None
            if ok is False:      # no se pudo lanzar (p. ej. impuesto stax): no se pierde
                card._escaping = False
                card._exile_after_cast = False
                if card not in p.graveyard:
                    p.graveyard.append(card)
        if ok is False:
            return False
        self.sba()
        return True

    def _play_gy_granted(self, p, card, gp, cost, targets, chosen_modes, discard_fn) -> bool:
        """Jugar desde el cementerio con un permiso de `gy_play` con "grant": True (Karador,
        Muldrotha, Kess, Eye of Duskmantle, Squee…). Las tierras se JUEGAN (usan la jugada de
        tierra del turno); todo lo demás se LANZA de verdad (pila, disparos de lanzar).
        Claves: "land", "life_cost" (paga vida en vez de maná), "exile_other" (n, pred) coste
        adicional, "ai" (fn: el bot decide si conviene), "on_play" (fn tras jugarla)."""
        _ai = gp.get("ai")
        if _ai is not None and p is not getattr(self, "interactive_human", None):
            try:
                if not _ai(self, p, card):
                    return False
            except Exception:  # noqa: BLE001
                return False
        if gp.get("land") or card.is_land():
            if not card.is_land() or p.lands_played >= self.land_limit(p) or self.ap() is not p or self.stack:
                return False
            p.graveyard.remove(card)
            self.emit("leaves_graveyard", player=p, card=card)
            self.play_land(p, card)
            if gp.get("on_play"):
                gp["on_play"](self, p, card)
            self.sba()
            return True
        lc = gp.get("life_cost")
        if lc is not None and p.life < lc:
            return False
        xo = gp.get("exile_other")
        pool = []
        if xo:
            pool = [c for c in p.graveyard if c is not card and (xo[1] is None or xo[1](c))]
            if len(pool) < xo[0]:
                return False
        discard_fn()
        p.graveyard.remove(card)
        if xo:
            for x in sorted(pool, key=lambda c: (c.is_creature(), _cmc_card(c)))[:xo[0]]:
                if x in p.graveyard:
                    p.graveyard.remove(x)
                    p.exile.append(x)
            self.log(f"{p.name} exilia {xo[0]} carta(s) de su cementerio (coste adicional)")
        if lc:
            p.life -= lc
            self.log(f"{p.name} paga {lc} de vida para lanzar {card.name}")
        orig = card.cost
        card._exile_after_cast = gp.get("after") == "exile"
        card._cast_zone = "graveyard"
        if gp.get("on_play"):
            gp["on_play"](self, p, card)      # "once each turn": se marca al lanzarla
        ok = False
        try:
            card.cost = Cost(0, ()) if lc is not None else cost
            ok = self.cast(p, card, targets=targets, chosen_modes=chosen_modes)
        except ReactionPause:
            ok = True
            raise
        finally:
            card.cost = orig
            card._cast_zone = None
            if ok is False:
                card._exile_after_cast = False
                card.__dict__.pop("_on_enter_once", None)
                if gp.get("on_undo"):
                    gp["on_undo"](self, p, card)
                if card not in p.graveyard:
                    p.graveyard.append(card)
        if ok is False:
            return False
        self.emit("leaves_graveyard", player=p, card=card)
        self.sba()
        return True

    def life_cost(self, p, ab) -> int:
        """Vida a pagar por una habilidad: número fijo o 'cmd_colors' (War Room: tantos como
        colores de tu identidad de comandante)."""
        v = (ab or {}).get("pay_life") or 0
        if v == "cmd_colors":
            return len(p.identity())
        try:
            return int(v)
        except (TypeError, ValueError):
            return 0

    def _unsacrificable(self, perm) -> bool:
        """Assault Suit: 'equipped creature … can't be sacrificed'; Hithlain Rope: 'this
        artifact can't be sacrificed' (`no_sacrifice`)."""
        if perm.__dict__.get("_no_sac"):
            return True                  # "this permanent can't be sacrificed" (otorgado con duración)
        if getattr(perm.card, "no_sacrifice", False) and not perm.abilities_off():
            return True
        return any(getattr(x.card, "suit_no_sac", False) and getattr(x, "enchanting", None) is perm
                   and not x.abilities_off() for pl in self.players for x in pl.battlefield)

    def gy_play_of(self, p: "Player", card: Card) -> dict:
        """Cómo se juega `card` desde el cementerio de `p`: su `gy_play` propio, o flashback
        otorgado (Lier: 'each instant and sorcery card in your graveyard has flashback; the
        flashback cost is equal to that card's mana cost')."""
        gp = getattr(card, "gy_play", None) or {}
        if getattr(card, "_gy_cast_turn", None) == self.turn and getattr(card, "_gy_cast_by", None) is p:
            return {"mode": "gy_cast", "cost": card.cost, "after": "graveyard"}   # Emry: "you may cast that card this turn"
        if gp:
            return gp
        _tg = card.__dict__.get("_gy_play_tmp")
        if _tg and _tg[0] >= self.turn and _tg[1] is p:
            return _tg[2]                 # "gains escape until end of turn" / "until the end of your next turn"
        for _src in list(p.battlefield):
            _f = getattr(_src.card, "gy_play_grant", None)
            if _f is not None and not _src.abilities_off():
                _gp = _f(self, _src, p, card)
                if _gp:
                    return _gp            # flashback / escape otorgados (Return the Past, The Master of Keys)
        if {"instant", "sorcery"} & card.types and card.cost is not None and any(
                getattr(pm.card, "grant_flashback", False) and not pm.abilities_off() for pm in p.battlefield):
            return {"mode": "flashback", "cost": card.cost, "after": "exile"}
        # permisos ESTÁTICOS de un permanente ("you may cast creature spells from your graveyard",
        # "you may play lands from your graveyard"…): `gy_cast_grant(game, player, card, perm)` -> gp | None
        for pm in list(p.battlefield):
            _gf = getattr(pm.card, "gy_cast_grant", None)
            if _gf is not None and not pm.abilities_off():
                try:
                    _g = _gf(self, p, card, pm)
                except Exception:  # noqa: BLE001
                    _g = None
                if _g:
                    return _g
        # permisos de JUGADOR con duración ("target … card in your graveyard gains jump-start until end of
        # turn", "you may cast it from your graveyard this turn"): `p._gy_grants` = [fn(game, p, card)]
        for _gf in list(p.__dict__.get("_gy_grants") or ()):
            try:
                _g = _gf(self, p, card)
            except Exception:  # noqa: BLE001
                _g = None
            if _g:
                return _g
        return {}

    # Patron cycle (Patron of the Nezumi…): "<Tipo> offering" — lanzar en cualquier momento
    # que se pueda lanzar un instantáneo sacrificando un <Tipo> y pagando la diferencia de coste
    def offering_option(self, p: "Player", card: Card, victim=None):
        sub = getattr(card, "offering_sub", None)
        if not sub or card not in p.hand or card.cost is None:
            return None
        best = None
        for pm in ([victim] if victim is not None else p.battlefield):
            if pm is None or pm not in p.battlefield or not pm.has_subtype(sub) or not pm.is_creature():
                continue
            vc = (getattr(pm.card, "_real", None) or pm.card).cost
            pips = list(card.cost.pips)
            gen = card.cost.generic - (vc.generic if vc else 0)
            for pp in (vc.pips if vc else ()):
                if pp in pips:
                    pips.remove(pp)
                else:
                    gen -= 1                      # el color sobrante del sacrificado descuenta genérico
            cost = Cost(generic=max(0, gen), pips=tuple(pips))
            if not p.can_pay(cost):
                continue
            key = (pm.power + pm.toughness, cost.cmc)
            if best is None or key < best[0]:
                best = (key, pm, cost)
        return (best[1], best[2]) if best else None

    def cast_offering(self, p: "Player", card: Card, victim=None) -> bool:
        opt = self.offering_option(p, card, victim)
        if opt is None:
            return False
        vic, cost = opt
        self.to_graveyard(vic, f"sacrificio ({card.offering_sub} offering)")
        self.log(f"{p.name} sacrifica {vic.name} ({card.offering_sub} offering)")
        return self._cast_with(p, card, cost)

    def play_from_exile(self, p: "Player", card: Card,
                        targets=None, chosen_modes=None) -> bool:
        """Juega una carta desde el exilio persistente (foretell / impulse no
        acotado) pagando su coste alternativo `_play_cost`."""
        if card not in p.exile_play:
            return False
        if getattr(card, "_plot_turn", None) == self.turn:
            return False                 # plot: en un turno POSTERIOR
        # Coram: la carta sigue en un cementerio (puesta ahí desde una biblioteca este turno);
        # una tierra y un hechizo por turno
        _src = getattr(card, "_coram_src", None)
        if _src is not None:
            _k = "_coram_land_turn" if card.is_land() else "_coram_spell_turn"
            if card not in _src.graveyard or getattr(p, _k, None) == self.turn or self.ap() is not p:
                return False
        cost = getattr(card, "_play_cost", None) or card.cost
        if cost is not None and not p.can_pay(cost):
            return False
        # permiso condicionado ("during your turn, if …", "one spell this way each turn") y
        # coste en vida en vez de maná (Xander's Pact, Nashi)
        _epc = getattr(card, "_ep_cond", None)
        if _epc is not None and not _epc(self, p, card):
            return False
        _epl = getattr(card, "_ep_life", None)
        if _epl is not None and not card.is_land() and p.life < _epl:
            return False

        def _take_from_gy():
            _xo = getattr(card, "_exile_owner", None)      # exiliada de OTRO jugador (Pako, Ixhel)
            if _xo is not None and card in _xo.exile:
                _xo.exile.remove(card)
            if _src is not None and card in _src.graveyard:
                _src.graveyard.remove(card)
                setattr(p, "_coram_land_turn" if card.is_land() else "_coram_spell_turn", self.turn)
                for _x in list(p.exile_play):           # se usó: las otras referencias del mismo tipo caducan
                    if getattr(_x, "_coram_src", None) is not None and _x.is_land() == card.is_land() and _x is not card:
                        p.exile_play.remove(_x)
                        _x._coram_src = None
                card._coram_src = None
        if card.is_land():
            if p.lands_played >= self.land_limit(p):
                return False
            p.exile_play.remove(card)
            _take_from_gy()
            self.play_land(p, card)
            self._ep_done(p, card)
            self.emit("land_from_exile", player=p, card=card)   # "whenever you play a land from exile"
            self.sba()
            return True
        # sacarla del exilio ANTES de lanzar: si cast() pausa por una reacción
        # del humano, antes quedaba a la vez en el exilio y en la pila (duplicada)
        p.exile_play.remove(card)
        _take_from_gy()
        orig = card.cost
        ok = False
        if _epl:
            p.life -= _epl
            self.log(f"{p.name} paga {_epl} de vida para lanzar {card.name}")
        _was_zone = getattr(card, "_cast_zone", None)
        if _src is None:
            card._cast_zone = "exile"
        _ep_snap = {k: card.__dict__.get(k) for k in ("_ep_cond", "_ep_life", "_ep_on_play", "_ep_until",
                                                        "_ep_owner", "_play_cost")}
        try:
            card.cost = cost
            card._cast_zone = "exile"
            ok = self.cast(p, card, targets=targets, chosen_modes=chosen_modes)
        except ReactionPause:
            ok = True
            self._ep_done(p, card, _ep_snap)
            raise
        finally:
            card.cost = orig
            card._cast_zone = _was_zone
            if ok is False and _epl:
                p.life += _epl
            if ok is False and card not in p.exile_play:
                if _src is not None:
                    _src.graveyard.append(card)         # Coram: no se lanzó, vuelve al cementerio
                    setattr(p, "_coram_spell_turn", None)
                else:
                    p.exile_play.append(card)     # no se lanzó: vuelve al exilio
        if ok is not False and card not in p.exile_play:
            self._ep_done(p, card, _ep_snap)
        self.sba()
        return ok is not False

    def _ep_done(self, p, card, snap=None):
        """Tras jugar una carta desde `exile_play`: corre su `_ep_on_play` ("when they do, …",
        "you can't cast more than one spell this way each turn") y limpia los permisos."""
        snap = snap if snap is not None else {k: card.__dict__.get(k) for k in ("_ep_on_play",)}
        fn = snap.get("_ep_on_play") if "_ep_on_play" in snap else card.__dict__.get("_ep_on_play")
        for k in ("_ep_cond", "_ep_life", "_ep_on_play"):
            card.__dict__.pop(k, None)
        if fn is not None:
            fn(self, p, card)

    def suspend_card(self, p: "Player", card: Card, x=None) -> bool:
        """Suspende una carta de la mano: paga el coste de suspend, la exilia con N
        contadores de tiempo. Cada mantenimiento se quita uno; a 0 se lanza gratis.
        "Suspend X—{X}{…}. X can't be 0" (`sus["x"]`): X contadores y X maná más; `x` lo
        elige quien suspende (sin elegir: el mayor pagable)."""
        sus = getattr(card, "suspend", None)
        if not sus or card not in p.hand:
            return False
        cost = sus["cost"]
        n = sus["n"]
        if sus.get("x"):
            base = cost if cost is not None else Cost(0, ())
            if x is None:
                x = max(0, p.available_mana() - base.cmc)
            x = int(x)
            if x < 1:
                return False                 # "X can't be 0"
            cost = Cost(base.generic + x, base.pips)
            n = x
        if cost is not None and not p.can_pay(cost):
            return False
        if cost is not None:
            p.pay(cost)
        p.hand.remove(card)
        self.suspended.append({"card": card, "player": p, "n": n})
        self.note_hand_exiled(p, [card])
        self.log(f"{p.name} suspende {card.name} ({n} contadores)")
        return True

    def _tick_suspended(self, p: "Player"):
        """Quita un contador de tiempo a las cartas suspendidas de `p`; las que llegan
        a 0 se lanzan gratis (con prisa si son criaturas)."""
        for entry in [e for e in list(self.suspended) if e["player"] is p]:
            self.remove_time_counters(entry, 1, by=p, cast_now=False)
        ready = [e for e in list(self.suspended) if e["player"] is p and e["n"] <= 0]
        for entry in ready:
            self._suspend_cast(entry)

    def suspend_exile(self, p: "Player", card: Card, n: int):
        """'Exile it with N time counters on it. It gains suspend' (Epochrasite, Kang
        Prime…): la carta (de su dueño `p`) queda suspendida con N contadores."""
        for z in (p.hand, p.graveyard, p.exile, p.library):
            if card in z:
                z.remove(card)
        entry = {"card": card, "player": p, "n": max(0, int(n))}
        self.suspended.append(entry)
        self.log(f"{card.name} queda suspendida con {entry['n']} contador(es) de tiempo")
        if self.listens("suspended_card"):
            self.emit("suspended_card", player=p, card=card)
        return entry

    def remove_time_counters(self, entry, k: int = 1, by=None, cast_now: bool = True) -> int:
        """Quita hasta `k` contadores de tiempo de una carta suspendida. Dispara su
        'time_removed' (susp_triggers) y, si quitó el último, se lanza gratis."""
        if entry not in self.suspended:
            return 0
        k = min(int(k), entry["n"])
        if k <= 0:
            return 0
        entry["n"] -= k
        cb = (getattr(entry["card"], "susp_triggers", None) or {}).get("time_removed")
        if cb is not None:
            self.stack.append(StackObject(
                entry["player"], (lambda g, _cb=cb, _e=entry, _k=k, _b=by: _cb(g, _e, k=_k, by=_b)),
                source=entry["card"], label=f"susp:{entry['card'].name}", kind="trigger"))
        if cast_now and entry["n"] <= 0:
            self._suspend_cast(entry)
        return k

    def _suspend_cast(self, entry):
        """Se quitó el último contador de tiempo: se lanza gratis (prisa si es criatura)."""
        if entry not in self.suspended:
            return
        self.suspended.remove(entry)
        p, card = entry["player"], entry["card"]
        if p.lost:
            return
        orig = card.cost
        try:
            card.cost = None                 # se lanza sin pagar su coste
            card._cast_zone = "exile"
            self.log(f"{p.name} lanza {card.name} desde suspensión (gratis)")
            self.cast(p, card)
        finally:
            card.cost = orig
            card._cast_zone = None
        # prisa: si entró como criatura, puede atacar ya
        for pm in p.battlefield:
            if pm.card is card:
                pm.summoning_sick = False

    def _tick_upkeep_counters(self, p: "Player"):
        """Fading, vanishing y cumulative upkeep en el mantenimiento de `p`."""
        for perm in list(p.battlefield):
            if perm not in p.battlefield:
                continue
            # Fading N: quita un contador fade; si no puede (0), se sacrifica.
            if getattr(perm.card, "fading", 0):
                if perm.counters.get("fade", 0) > 0:
                    perm.counters["fade"] -= 1
                else:
                    self.log(f"Fading: {perm.name} se sacrifica")
                    self.to_graveyard(perm, "fading")
                continue
            # Vanishing N: quita un contador de tiempo; al quitar el último, sacrificio.
            if getattr(perm.card, "vanishing", 0):
                if perm.counters.get("time", 0) > 0:
                    perm.counters["time"] -= 1
                    _tr = (perm.card.triggers or {}).get("time_removed")
                    if perm.counters["time"] <= 0:
                        if _tr is not None:
                            # el sacrificio también es un disparo: queda DEBAJO del "time_removed"
                            self.stack.append(StackObject(
                                p, (lambda g, _p=perm: g.to_graveyard(_p, "vanishing")
                                    if _p in _p.controller.battlefield else None),
                                source=perm, label=f"vanishing:{perm.name}", kind="trigger", perm=perm))
                        else:
                            self.log(f"Vanishing: {perm.name} se sacrifica")
                            self.to_graveyard(perm, "vanishing")
                    if _tr is not None:
                        self._push_self_trigger(perm, "time_removed", "pierde contadores de tiempo", k=1)
                continue
            # Cumulative upkeep: +1 contador de edad; pagar coste × edad o sacrificar.
            cu = getattr(perm.card, "cumulative_upkeep", None)
            if cu:
                perm.counters["age"] = perm.counters.get("age", 0) + 1
                age = perm.counters["age"]
                paid = False
                need = cu["amount"] * age
                if cu.get("kind") == "life":
                    if p.life > need:               # no se suicida
                        p.life -= need
                        paid = True
                else:                               # maná genérico (aprox, sin tapear)
                    paid = p.available_mana() >= need
                if not paid:
                    self.log(f"Cumulative upkeep: {perm.name} se sacrifica")
                    self.to_graveyard(perm, "cumulative upkeep")
        self.sba()

    def activate_from_hand(self, p: "Player", card: Card, index: int = 0, targets=None) -> bool:
        """Habilidad de la MANO con coste 'discard this card' (Channel, Boseiju…):
        paga, descarta la carta y el efecto va a la pila."""
        abils = getattr(card, "hand_abilities", None) or ()
        if card not in p.hand or not (0 <= index < len(abils)):
            return False
        ab = abils[index]
        _pl = self.life_cost(p, ab)
        if not p.can_pay(ab["cost"]) or (_pl and p.life <= _pl):
            return False
        p.pay(ab["cost"])
        if _pl:
            p.life -= _pl
        p.hand.remove(card)
        if ab.get("exile_from_hand"):
            p.exile.append(card)
            self.log(f"{p.name} exilia {card.name} de la mano: {ab.get('label', '')}")
        else:
            self.log(f"{p.name} descarta {card.name}: {ab.get('label', '')}")
            self.discard_card(p, card)
        eff = ab.get("effect")
        tg = list(targets or [])

        def _resolve(g, _e=eff, _p=p, _tg=tg):
            if _e is not None:
                _e(g, _p, None, _tg)
        self.stack.append(StackObject(p, _resolve, source=card, targets=tg,
                                      label=f"ability:{card.name}:mano", kind="ability"))
        self._targeted_triggers(p, tg, spell=False)
        return self._after_stack_push(p, self.stack[-1])

    def special_cost(self, p: "Player", card: Card, kind: str, cost):
        """Coste de una acción especial/alternativa (`kind`: cycling, plot, foretell, blitz,
        dash) con los ajustes de tus permanentes: `card.special_cost_mod(game, fuente,
        jugador, carta, kind, coste) -> coste` (Fluctuator, Gavi, Doc Aurlock, Ranar, Henzie)."""
        if cost is None:
            return None
        for _src in list(p.battlefield):
            _f = getattr(_src.card, "special_cost_mod", None)
            if _f is not None and not _src.abilities_off():
                cost = _f(self, _src, p, card, kind, cost) or cost
        return cost

    def special_cost_paid(self, p: "Player", card: Card, kind: str):
        for _src in list(p.battlefield):
            _f = getattr(_src.card, "special_cost_paid", None)
            if _f is not None and not _src.abilities_off():
                _f(self, _src, p, card, kind)

    def cycling_cost(self, p: "Player", card: Card):
        return self.special_cost(p, card, "cycling", getattr(card, "cycling", None))

    def alt_haste_cost(self, p: "Player", card: Card, mode: str):
        """Coste de dash/blitz: el propio o uno otorgado (`card.blitz_grant(game, fuente,
        jugador, carta) -> Cost`, Henzie) y sus ajustes."""
        cost = getattr(card, {"dash": "dash_cost", "blitz": "blitz_cost"}.get(mode, ""), None)
        if cost is None and mode == "blitz":
            for _src in list(p.battlefield):
                _f = getattr(_src.card, "blitz_grant", None)
                if _f is not None and not _src.abilities_off():
                    cost = _f(self, _src, p, card) or cost
        return self.special_cost(p, card, mode, cost)

    def cycle_card(self, p: "Player", card: Card) -> bool:
        """Cycling: paga el coste de cycling, descarta esta carta (madness aplica) y
        roba una. Es una habilidad de la MANO."""
        cost = self.cycling_cost(p, card)
        if cost is not None and len(p.hand) >= 7 and self.trig_extra(p, "free_cycling_7"):
            cost = Cost(0, ())           # New Perspectives: {0} en vez del coste de ciclo
        if cost is None or card not in p.hand or not p.can_pay(cost):
            return False
        p.pay(cost)
        self.special_cost_paid(p, card, "cycling")
        p.hand.remove(card)
        self.log(f"{p.name} cicla {card.name}")
        _cy = getattr(p, "_cycles", None)
        p._cycles = (self.turn, (_cy[1] if _cy and _cy[0] == self.turn else 0) + 1)
        card._cycling_now = True       # "…and it wasn't cycled" (Abandoned Sarcophagus)
        try:
            self.discard_card(p, card)     # respeta madness
        finally:
            card._cycling_now = False
        if self._x_listen("cycled"):
            self.emit("cycled", player=p, card=card)
        p.draw(1, self)
        ct = getattr(card, "cycle_trigger", None)       # "when you cycle this card, …"
        if ct is not None:
            self.stack.append(StackObject(p, (lambda g, _e=ct, _p=p: _e(g, _p)),
                                          source=card, label=f"cycle:{card.name}", kind="trigger"))
            self.resolve_stack()
        return True

    def cast_alt_haste(self, p: "Player", card: Card, mode: str) -> bool:
        """Lanza una criatura por un coste alternativo con PRISA. `mode`:
        - 'dash': vuelve a la mano al fin del turno.
        - 'blitz': se sacrifica al fin del turno; su muerte roba una carta.
        (Ninjutsu es aparte: Game.ninjutsu, después de declarar bloqueos.)"""
        cost = self.alt_haste_cost(p, card, mode)
        _zone = p.hand if card in p.hand else (p.graveyard if mode == "blitz" and getattr(card, "blitz_from_gy", False)
                                              and card in p.graveyard else None)
        if cost is None or _zone is None or not p.can_pay(cost):
            return False
        _bd = getattr(card, "blitz_discard", 0) if mode == "blitz" else 0   # "Blitz—{2}{R}{R}, Discard a card"
        if _bd and sum(1 for c in p.hand if c is not card) < _bd:
            return False
        p.pay(cost)
        self.special_cost_paid(p, card, mode)
        _zone.remove(card)
        if _bd:
            self._pay_discard(p, _bd)
        self.log(f"{p.name} lanza {card.name} por {mode}")
        perm = self.move_to_battlefield(card, p)
        if perm is None:
            return False
        perm.summoning_sick = False          # prisa
        if mode == "dash":
            self.dash_return.append((p, card))
        elif mode == "blitz":
            perm._blitz = True
            self.blitz_sac.append((p, card))
        self.sba()
        return True

    def cast_evoke(self, p: "Player", card: Card) -> bool:
        """Lanza una criatura por su coste de evoke: entra (dispara su ETB) y se
        sacrifica de inmediato."""
        ec = getattr(card, "evoke_cost", None)
        if ec is None or card not in p.hand or not p.can_pay(ec):
            return False
        _ex = getattr(card, "evoke_exile", None)       # "Evoke—Exile a green card from your hand"
        _pool = [c for c in p.hand if c is not card and _ex in _obj_colors(c)] if _ex else []
        if _ex and not _pool:
            return False
        p.pay(ec)
        p.hand.remove(card)
        if _ex:
            _x = min(_pool, key=lambda c: (_cmc_card(c), c.is_creature()))
            p.hand.remove(_x)
            p.exile.append(_x)
            self.log(f"{p.name} exilia {_x.name} de su mano (evoke)")
        self.log(f"{p.name} lanza {card.name} por evoke")
        perm = self.move_to_battlefield(card, p)   # dispara ETB
        if perm is not None and perm in p.battlefield:
            self.to_graveyard(perm, "evoke")
        self.sba()
        return True

    def cast_adventure(self, p: "Player", card: Card, targets=None) -> bool:
        """Lanza la cara de Aventura de una carta: paga su coste, resuelve el efecto
        y exilia la carta como jugable después (la criatura queda disponible)."""
        adv = getattr(card, "adventure", None)
        if not adv or card not in p.hand:
            return False
        cost = adv["cost"]
        if cost is not None and not p.can_pay(cost):
            return False
        if cost is not None:
            p.pay(cost)
        p.hand.remove(card)
        self.log(f"{p.name} lanza la aventura {adv['label']} de {card.name}")
        eff = adv.get("effect")
        if eff:
            eff(self, p, targets or [])
        # la carta va al exilio, jugable después como criatura por su coste normal
        p.exile_play.append(card)
        self.sba()
        return True

    def foretell_card(self, p: "Player", card: Card) -> bool:
        """Predice (foretell) una carta de la mano: paga {2}, la exilia y queda
        jugable después por su coste de foretell."""
        fc = getattr(card, "foretell", None)
        _fcost = self.special_cost(p, card, "foretell", Cost(2, ()))
        if fc is None or card not in p.hand or not p.can_pay(_fcost):
            return False
        p.pay(_fcost)
        self.special_cost_paid(p, card, "foretell")
        p.hand.remove(card)
        card._play_cost = fc
        p.exile_play.append(card)
        self.note_hand_exiled(p, [card])
        self.log(f"{p.name} predice una carta (foretell)")
        self.sba()
        return True

    # -- caras boca abajo: morph / megamorph / disguise / manifest / cloak -- #
    FACE_DOWN_NAME = "Criatura boca abajo"

    def _drop_proxy(self, px):
        """Quita una sustituta de la lista POR IDENTIDAD (Card es un dataclass:
        dos criaturas boca abajo son 'iguales' campo a campo)."""
        self._proxies = [x for x in self._proxies if x is not px]

    def _face_down_proxy(self, card: Card, owner: "Player", kind: str) -> Card:
        """Carta sustituta de una criatura boca abajo: 2/2 incolora, sin nombre,
        sin habilidades ni tipos de criatura (regla 708). Disguise y cloak además
        tienen ward {2}. La carta real queda en `_real`."""
        px = Card(name=self.FACE_DOWN_NAME, types={"creature"}, cost=Cost(3, ()),
                  power=2, toughness=2, tags={"face_down", f"_px{_next_uid()}"})
        if kind in ("disguise", "cloak"):
            px.keywords = {"ward"}
            px.ward = {"mana": Cost(2, ())}
        px._real = card
        px._fd_kind = kind
        px._owner = owner
        self._proxies.append(px)
        return px

    def face_up_cost(self, perm: Permanent):
        """Coste para dar vuelta un permanente boca abajo, o None si no se puede:
        morph/megamorph/disguise, o su coste de maná si es una carta de criatura
        manifestada/encubierta (manifest/cloak)."""
        px = perm.card
        real = getattr(px, "_real", None)
        if real is None or getattr(px, "_bestow", False) or getattr(px, "_fd_kind", "") == "copy":
            return None
        opts = [c for c in (getattr(real, "morph_cost", None),
                            getattr(real, "disguise_cost", None)) if c is not None]
        _ma = getattr(real, "morph_alt", None)      # "Morph—<coste no de maná>" (Fathom Seer)
        if _ma is not None and not opts and _ma[0](self, perm.controller, perm):
            opts.append(Cost(0, ()))
        if (getattr(px, "_fd_kind", "") in ("manifest", "cloak") and real.is_creature()
                and real.cost is not None):
            opts.append(real.cost)
        return min(opts, key=lambda c: c.cmc) if opts else None

    def cast_face_down(self, p: "Player", card: Card) -> bool:
        """Lanza una carta con morph/megamorph/disguise BOCA ABAJO por {3} como una
        criatura 2/2 sin nombre (regla 702.37 / 702.168)."""
        if card not in p.hand:
            return False
        if getattr(card, "disguise_cost", None) is not None:
            kind = "disguise"
        elif getattr(card, "morph_cost", None) is not None or getattr(card, "morph_alt", None) is not None:
            kind = "morph"
        else:
            return False
        px = self._face_down_proxy(card, p, kind)
        if not p.can_pay(self.effective_cost(p, px)):
            self._drop_proxy(px)
            return False
        p.hand.remove(card)
        ok = False
        try:
            ok = self.cast(p, px)
        except ReactionPause:
            ok = True
            raise
        finally:
            if ok is False:
                self._drop_proxy(px)
                p.hand.append(card)
        return ok is not False

    def turn_face_up(self, p: "Player", perm: Permanent) -> bool:
        """Acción especial (no usa la pila): pagar el coste y dar vuelta la
        criatura. No 'entra' al campo (sin ETB) pero dispara 'cuando se da vuelta'.
        Megamorph: además recibe un contador +1/+1."""
        if perm.controller is not p or perm not in p.battlefield:
            return False
        cost = self.face_up_cost(perm)
        if cost is None or not p.can_pay(cost):
            return False
        p.pay(cost)
        px = perm.card
        real = px._real
        _ma = getattr(real, "morph_alt", None)
        if _ma is not None and getattr(real, "morph_cost", None) is None \
                and getattr(real, "disguise_cost", None) is None:
            _ma[1](self, p, perm)                   # pagar el coste no de maná
        perm.card = real
        self._drop_proxy(px)
        self.log(f"{p.name} da vuelta {real.name}")
        self.note_ability(real, "se da vuelta", controller=p)
        if getattr(real, "megamorph", False):
            self.add_counters(perm, "+1/+1", 1)
        cb = getattr(real, "on_turn_face_up", None)
        for _ in range(1 + self.trig_extra(p, "face_up_trig_extra") if cb is not None else 0):
            self._run_fx(f"face up {real.name}",
                         lambda: self._run_trigger(lambda g, pm, **kw: cb(g, p, pm),
                                                   perm, {}))
        self.emit("turned_face_up", player=p, perm=perm)
        # Deathmist Raptor: "whenever a permanent you control is turned face up, you may return
        # this card from your graveyard to the battlefield"
        for _c in [x for x in p.graveyard if getattr(x, "gy_face_up_return", False)]:
            def _ret(_c=_c):
                if _c in p.graveyard:
                    p.graveyard.remove(_c)
                    self.move_to_battlefield(_c, p)
                    self.log(f"{_c.name} vuelve del cementerio al campo")
            import cardsdb as _cdb
            _cdb._human_may(self, p, f"¿Devolver {_c.name} del cementerio al campo?", _ret)
        self.sba()
        return True

    def manifest(self, p: "Player", n: int = 1, kind: str = "manifest",
                 dread: bool = False) -> list:
        """Manifest / cloak: pone la primera carta de tu biblioteca en el campo boca
        abajo como 2/2 (cloak: con ward {2}). Manifest dread: mirá dos, manifestá
        una y la otra va al cementerio. Devuelve los permanentes creados."""
        out = []
        for _ in range(n):
            if not p.library:
                break
            if dread:
                look = p.library[-2:][::-1]          # las dos de ARRIBA (tope = final)
                del p.library[-2:]
                pick = max(look, key=lambda c: (c.is_creature(), c.power + c.toughness))
                for c in look:
                    if c is not pick:
                        p.graveyard.append(c)
                        self.emit("to_graveyard", player=p, card=c)
                card = pick
            else:
                card = p.library.pop()               # la de ARRIBA (tope = final)
            px = self._face_down_proxy(card, p, kind)
            perm = self.move_to_battlefield(px, p)
            if perm is not None:
                out.append(perm)
            self.log(f"{p.name} {'encubre' if kind == 'cloak' else 'manifiesta'} "
                     f"la carta de arriba de su biblioteca")
        self.sba()
        return out

    # -- bestow: criatura lanzada como Aura ------------------------------- #
    def cast_bestow(self, p: "Player", card: Card, host: Permanent) -> bool:
        """Lanza una criatura con bestow por su coste de bestow como Aura sobre
        `host` (regla 702.103). Mientras está anexada no es criatura: el huésped
        recibe su bono. Si el huésped deja el campo, vuelve a ser criatura."""
        bc = getattr(card, "bestow_cost", None)
        if bc is None or card not in p.hand or host is None:
            return False
        if not (host.is_creature() and host in host.controller.battlefield):
            return False
        if not self.can_target(p, host):
            return False
        px = copy.copy(card)
        px.types = {"enchantment"}
        px.subtypes = {"Aura"}
        px.power = px.toughness = 0
        px.keywords = set()
        px.cost = bc
        px.on_death = None              # una Aura no "muere"
        dp, dt, kws = getattr(card, "bestow_mod", (0, 0, ()))
        px.aura_keywords = set(kws)
        px.static_mod = (lambda src, target, _d=(dp, dt):
                         _d if target is getattr(src, "enchanting", None) else (0, 0))
        if getattr(card, "bestow_static", None) is not None:
            px.static_mod = card.bestow_static      # bono dinámico (Eidolon of Countless Battles)
        px.tags = set(px.tags) | {"bestowed", f"_px{_next_uid()}"}
        px._real = card
        px._bestow = True
        px._owner = p
        real_etb = card.on_etb

        def _attach(game, ctrl, perm, _h=host, _etb=real_etb):
            if _h.is_creature() and _h in _h.controller.battlefield:
                perm.enchanting = _h
                game.log(f"{ctrl.name}: {card.name} se anexa a {_h.name} (bestow)")
            else:
                game._unbestow(perm, "su objetivo ya no está")
            if _etb is not None:
                _etb(game, ctrl, perm)

        px.on_etb = _attach
        self._proxies.append(px)
        p.hand.remove(card)
        ok = False
        try:
            ok = self.cast(p, px, targets=[host])
        except ReactionPause:
            ok = True
            raise
        finally:
            if ok is False:
                self._drop_proxy(px)
                p.hand.append(card)
        return ok is not False

    def _unbestow(self, perm: Permanent, why: str = ""):
        """El Aura de bestow queda sin huésped: deja de ser Aura y es la criatura
        (no entra de nuevo: sin ETB)."""
        px = perm.card
        real = getattr(px, "_real", None)
        if real is None:
            return
        perm.card = real
        perm.enchanting = None
        self._drop_proxy(px)
        self.log(f"{real.name} vuelve a ser una criatura"
                 + (f" ({why})" if why else ""))

    def _normalize_proxies(self) -> bool:
        """Una sustituta (boca abajo / bestow) que salió del campo vuelve a ser la
        carta real en la zona a la que fue (mano, cementerio, exilio, biblioteca)."""
        if not self._proxies:
            return False
        on_bf = {id(pm.card) for pl in self.players for pm in pl.battlefield}
        on_stack = {id(getattr(o, "source", None)) for o in self.stack}
        changed = False
        for px in list(self._proxies):
            if id(px) in on_bf or id(px) in on_stack:
                continue
            real = px._real
            found = False
            for pl in self.players:
                for zname in ("hand", "graveyard", "exile", "library", "command",
                              "exile_play", "impulse"):
                    zone = getattr(pl, zname, None)
                    if not zone:
                        continue
                    for k, c in enumerate(zone):
                        if c is px:
                            zone[k] = real
                            extra = [x for x in (getattr(px, "_extra_cards", None) or [])
                                     if x is not real]
                            if extra:
                                zone[k + 1:k + 1] = extra
                            found = changed = True
                            break
            # si todavía no llegó a ninguna zona (está "en tránsito": un SBA corrió
            # en medio del movimiento), se conserva para normalizarla después
            if found:
                self._drop_proxy(px)
        return changed

    # -- ninjutsu (después de declarar bloqueos) -------------------------- #
    def ninjutsu_options(self, p: "Player", declared: list) -> list:
        """(carta, zona) con ninjutsu que `p` puede usar ahora y los atacantes
        suyos sin bloquear que puede devolver."""
        cards = [(c, "hand") for c in p.hand
                 if getattr(c, "ninjutsu_cost", None) is not None]
        cards += [(c, "command") for c in p.command
                  if getattr(c, "commander_ninjutsu", False)
                  and getattr(c, "ninjutsu_cost", None) is not None]
        return [(c, z) for c, z in cards if p.can_pay(c.ninjutsu_cost)]

    def unblocked_attackers(self, p: "Player", declared: list) -> list:
        return [a for a in declared if a.controller is p and a.attacking is not None
                and not a.blocked_by and a in p.battlefield]

    def ninjutsu(self, p: "Player", card: Card, attacker: Permanent,
                 declared: Optional[list] = None) -> Optional[Permanent]:
        """Ninjutsu (regla 702.49): pagá el coste y devolvé a la mano un atacante
        tuyo NO bloqueado; la carta entra girada y atacando al mismo defensor (no
        fue 'declarada' como atacante: no dispara 'cuando ataca')."""
        cost = getattr(card, "ninjutsu_cost", None)
        from_cmd = card in p.command and getattr(card, "commander_ninjutsu", False)
        if cost is None or not (card in p.hand or from_cmd):
            return None
        if (attacker.controller is not p or attacker.attacking is None
                or attacker.blocked_by or attacker not in p.battlefield):
            return None
        if not p.can_pay(cost):
            return None
        p.pay(cost)
        defender = attacker.attacking
        # el atacante vuelve a la mano de su dueño
        p.battlefield.remove(attacker)
        attacker.attacking = None
        if attacker.card.on_leave:
            self._run_fx(f"on_leave {attacker.name}",
                         lambda: attacker.card.on_leave(self, p, attacker))
        if declared is not None and attacker in declared:
            declared.remove(attacker)
        if not attacker.is_token:
            back = getattr(attacker.card, "_real", None) or attacker.card
            if getattr(attacker.card, "_real", None) is not None:
                self._drop_proxy(attacker.card)
            owner = self.commander_owner(back)
            (owner.command if owner is not None else p.hand).append(back)
        if from_cmd:
            p.command.remove(card)
        else:
            p.hand.remove(card)
        self.log(f"{p.name} usa ninjutsu: {attacker.name} vuelve y entra {card.name} atacando")
        perm = self.move_to_battlefield(card, p)
        if perm is None:
            return None
        perm.tapped = True
        perm.attacking = defender
        if declared is not None:
            declared.append(perm)
        self.sba()
        return perm

    def _after_blocks(self, declared: list):
        """Ventana tras declarar bloqueos: los bots usan ninjutsu y dan vuelta
        criaturas boca abajo (el humano lo hace desde su ventana de combate)."""
        for a in declared:                       # provoke: bloqueo forzado
            for pl in self.players:
                for pm in pl.battlefield:
                    if getattr(pm, "_must_block", None) is a:
                        pm._must_block = None
                        if not pm.blocking and not pm.tapped and pm.is_creature() \
                                and a not in pm.blocking:
                            self._apply_block_pairs([a], [(a, pm)])
        # lure: "all creatures able to block this creature do so" / "must be blocked
        # if able" — se fuerzan bloqueos con las criaturas del defensor que puedan
        for a in declared:
            lure = getattr(a.card, "lure_all", False) or getattr(a, "_lure_turn", None) == self.turn \
                or a.aura_flag("lure_all")       # "… this creature or enchanted creature do so" (Noble Quarry)
            must = getattr(a.card, "must_be_blocked", False)
            if not (lure or must) or a not in a.controller.battlefield:
                continue
            dfn = self._def_player(a)
            able = [pm for pm in dfn.battlefield if pm.is_creature() and not pm.tapped
                    and not pm.cant_block and not pm.attacking and a not in pm.blocking
                    and (not a.has("flying") or pm.has("flying") or pm.has("reach"))
                    and self._can_block_evasion(a, pm)]
            if lure:
                for pm in able:
                    for other in list(pm.blocking):          # deja lo que bloqueaba
                        if pm in other.blocked_by:
                            other.blocked_by.remove(pm)
                    pm.blocking = []
                    self._apply_block_pairs([a], [(a, pm)])
            elif must and not a.blocked_by:
                free = [pm for pm in able if not pm.blocking]
                if free:
                    self._apply_block_pairs([a], [(a, min(free, key=lambda x: x.power + x.toughness))])
        # "this creature blocks each combat if able" / "all creatures block each combat if able"
        _gmb = any(getattr(x.card, "global_must_block", False) and not x.abilities_off()
                   for x in self.all_permanents())
        for pl in self.players:
            for pm in pl.battlefield:
                if not (getattr(pm.card, "must_block_each", False) or _gmb
                        or getattr(pm, "_mb_turn", None) == self.turn) or pm.blocking or pm.tapped \
                        or not pm.is_creature() or pm.cant_block or pm.abilities_off():
                    continue
                opts = [a for a in declared if a in a.controller.battlefield and self._def_player(a) is pl
                        and (not a.has("flying") or pm.has("flying") or pm.has("reach"))
                        and self._can_block_evasion(a, pm)]
                if opts:
                    self._apply_block_pairs([opts[0]], [(min(opts, key=lambda x: x.power), pm)])
        human = getattr(self, "interactive_human", None)
        ap = self.players[self.active_index] if self.players else None
        order = ([ap] if ap else []) + [pl for pl in self.players if pl is not ap]
        for pl in order:
            if pl is None or pl.lost or pl is human:
                continue
            pol = pl.policy
            if pol is not None and hasattr(pol, "after_blocks"):
                try:
                    pol.after_blocks(self, pl, declared)
                except Exception:  # noqa: BLE001
                    pass

    # -- lanzamientos alternativos (batch 2) ------------------------------ #
    def _cast_with(self, p: "Player", card: Card, cost, targets=None, chosen_modes=None,
                   remove_from=None):
        """Lanza `card` pagando `cost` en vez de su coste (restaura el coste
        impreso). `remove_from`: zona de la que sale (si no es la mano)."""
        if remove_from is not None and card in remove_from:
            remove_from.remove(card)
        orig = card.cost
        ok = False
        try:
            card.cost = cost
            ok = self.cast(p, card, targets=targets, chosen_modes=chosen_modes)
        except ReactionPause:
            ok = True
            raise
        finally:
            card.cost = orig
            if ok is False and remove_from is not None and card not in remove_from:
                remove_from.append(card)
        return ok is not False

    def _auto_targets(self, p, card):
        pol = p.policy
        if getattr(card, "target_spec", None) and pol is not None \
                and hasattr(pol, "choose_targets"):
            try:
                return pol.choose_targets(self, p, card)
            except Exception:  # noqa: BLE001
                return None
        return None

    def _tick_rebound(self, p: "Player"):
        for entry in list(self.rebound):
            owner, card = entry
            if owner is not p:
                continue
            self.rebound.remove(entry)
            if card not in p.exile:
                continue
            p.exile.remove(card)
            self.log(f"{p.name} relanza {card.name} (rebound, gratis)")
            card._cast_from_hand = False
            card._exile_after_cast = False
            card._cast_zone = "exile"
            try:
                ok = self._cast_with(p, card, None, targets=self._auto_targets(p, card))
            finally:
                card._cast_zone = None
            if not ok and card not in p.graveyard:
                p.graveyard.append(card)

    def overload_targets(self, p: "Player", card: Card) -> list:
        """Todo lo que podría ser objetivo del hechizo (overload no apunta)."""
        pred = self._SPEC_OK.get(getattr(card, "target_spec", None) or "")
        if pred is None:
            return []
        if card.target_spec == "opp_player":
            return [o for o in self.opponents(p)]
        pls = self.opponents(p) if getattr(card, "overload_opp", False) else self.players
        return [pm for pl in pls for pm in pl.battlefield if pred(pm)]

    def cast_overload(self, p: "Player", card: Card) -> bool:
        """Overload: pagá el coste de sobrecarga; 'target' pasa a ser 'each' (el
        efecto se aplica a todo lo que podría ser objetivo)."""
        oc = getattr(card, "overload_cost", None)
        if oc is None or card not in p.hand or not p.can_pay(oc):
            return False
        tgs = self.overload_targets(p, card)
        card._overloaded = True
        self.log(f"{p.name} lanza {card.name} con sobrecarga")
        ok = self._cast_with(p, card, oc, targets=tgs)
        card._overloaded = False
        return ok

    def miracle_cost_of(self, p: "Player", card: Card):
        """Coste de milagro de `card` en la mano de `p`: el propio o el que le otorga un
        permanente ("nonland cards in your hand have miracle {0}": card.hand_miracle)."""
        mc = getattr(card, "miracle_cost", None)
        if mc is not None or card.is_land():
            return mc
        for pm in p.battlefield:
            hm = getattr(pm.card, "hand_miracle", None)
            if hm is not None and not pm.abilities_off():
                return hm
            _f = getattr(pm.card, "miracle_grant", None)
            if _f is not None and not pm.abilities_off():
                mc = _f(self, pm, p, card)          # "each enchantment card in your hand has miracle"
                if mc is not None:
                    return mc
        return None

    def try_miracle(self, p: "Player", card: Card):
        """Miracle: si es la primera carta que robás en el turno, podés lanzarla
        por su coste de milagro (humano elige; bots si pueden pagarla)."""
        mc = self.miracle_cost_of(p, card)
        if mc is None or card not in p.hand or not p.can_pay(mc):
            return

        def _do(g=self, c=p):
            if card in c.hand and c.can_pay(mc):
                g.log(f"{c.name} revela {card.name}: ¡milagro!")
                g._cast_with(c, card, mc, targets=g._auto_targets(c, card))
        if p is getattr(self, "interactive_human", None):
            self.may(p, f"Milagro: ¿lanzar {card.name} por {_cost_txt(mc)}?",
                     lambda g, c: _do())
            return
        _do()

    def plot_card(self, p: "Player", card: Card) -> bool:
        """Plot: pagá el coste de plot y exiliala; en un turno POSTERIOR la podés
        lanzar gratis (a velocidad de conjuro)."""
        pc = self.special_cost(p, card, "plot", getattr(card, "plot_cost", None))
        if pc is None or card not in p.hand or not p.can_pay(pc):
            return False
        p.pay(pc)
        self.special_cost_paid(p, card, "plot")
        p.hand.remove(card)
        card._play_cost = Cost(0, ())
        card._plot_turn = self.turn
        p.exile_play.append(card)
        self.note_hand_exiled(p, [card])
        self.log(f"{p.name} planea (plot) {card.name}")
        return True

    def cast_warp(self, p: "Player", card: Card, targets=None) -> bool:
        """Warp: lanzala por su coste de warp; al final del turno se exilia y la
        podés volver a lanzar después desde el exilio."""
        wc = getattr(card, "warp_cost", None)
        if wc is None or card not in p.hand or not p.can_pay(wc):
            return False
        ok = self._cast_with(p, card, wc, targets=targets)
        if ok:
            self.warped_turn = self.turn
            if card.is_creature() or {"artifact", "enchantment"} & card.types:
                self.warp_eot.append((p, card))
        return ok

    def cast_prototype(self, p: "Player", card: Card) -> bool:
        """Prototype: lanzala con el coste y la F/R menores (sustituta)."""
        pr = getattr(card, "prototype", None)
        if not pr or card not in p.hand or not p.can_pay(pr["cost"]):
            return False
        px = copy.copy(card)
        px.cost = pr["cost"]
        px.power, px.toughness = pr["p"], pr["t"]
        px.tags = set(px.tags) | {"prototype", f"_px{_next_uid()}"}
        px._real = card
        px._owner = p
        self._proxies.append(px)
        p.hand.remove(card)
        ok = False
        try:
            ok = self.cast(p, px)
        except ReactionPause:
            ok = True
            raise
        finally:
            if ok is False:
                self._drop_proxy(px)
                p.hand.append(card)
        return ok is not False

    def emerge_option(self, p: "Player", card: Card):
        """(víctima, coste) para Emerge: sacrificar una criatura y restar su valor de
        maná del coste de emerge. La IA elige la de mejor descuento entre las de
        menor valor (nunca el comandante)."""
        ec = getattr(card, "emerge_cost", None)
        if ec is None or card not in p.hand:
            return None
        best = None
        for pm in p.creatures():
            if p.is_commander(pm.card) or pm.is_token:
                continue
            red = _cmc_card(getattr(pm.card, "_real", None) or pm.card)
            cost = Cost(generic=max(0, ec.generic - red), pips=ec.pips)
            if not p.can_pay(cost):
                continue
            key = (pm.power + pm.toughness - red, cost.cmc)
            if best is None or key < best[0]:
                best = (key, pm, cost)
        return (best[1], best[2]) if best else None

    def cast_emerge(self, p: "Player", card: Card, victim=None) -> bool:
        opt = self.emerge_option(p, card)
        if opt is None:
            return False
        vic, cost = opt
        if victim is not None and victim in p.battlefield:
            red = _cmc_card(getattr(victim.card, "_real", None) or victim.card)
            vic, cost = victim, Cost(generic=max(0, card.emerge_cost.generic - red),
                                     pips=card.emerge_cost.pips)
        self.to_graveyard(vic, "emerge")
        self.log(f"{p.name} sacrifica {vic.name} (emerge)")
        return self._cast_with(p, card, cost)

    def exploit(self, ctrl: "Player", perm: Permanent, effect):
        """Exploit: al entrar, podés sacrificar una criatura; si lo hacés, su
        efecto. Bots: una ficha o una criatura chica (o ella misma si no hay
        otra y el efecto vale más). Humano: elige."""
        pool = [pm for pm in ctrl.creatures() if not ctrl.is_commander(pm.card)]

        def _sac(victim, g=self):
            if victim is None or victim not in victim.controller.battlefield:
                return
            g.to_graveyard(victim, "exploit")
            g.log(f"{ctrl.name} explota (exploit) {victim.name}")
            if effect is not None:
                g._run_trigger(lambda gg, pm, **kw: effect(gg, ctrl, pm), perm, {},
                               subject=victim)
            g.sba()
        if ctrl is getattr(self, "interactive_human", None):
            opts = [{"i": 0, "name": "No sacrificar"}] + [
                {"i": k + 1, "name": f"{pm.name} {pm.power}/{pm.toughness}"}
                for k, pm in enumerate(pool)]
            self.pending_choice = {
                "kind": "may", "prompt": "Exploit: ¿sacrificar una criatura?",
                "options": opts, "allow_none": False,
                "_apply": lambda idx, _p=pool: _sac(_p[idx - 1]) if idx else None,
            }
            return
        cheap = [pm for pm in pool if pm is not perm
                 and (pm.is_token or pm.power + pm.toughness <= 3)]
        if cheap:
            _sac(min(cheap, key=lambda pm: (not pm.is_token, pm.power + pm.toughness)))

    # -- batch 3: mutate / splice / saddle / station / phasing / champion -- #
    def _give_gift(self, p: "Player", card: Card):
        """Gift: el rival menos amenazante recibe el regalo prometido."""
        opps = self.opponents(p)
        if not opps:
            return
        o = min(opps, key=lambda x: (sum(pm.power for pm in x.creatures()), x.life))
        k = card.gift_kind
        import cards as _cards
        if k == "a card":
            o.draw(1, self)
        elif k in ("a food", "a treasure", "a clue"):
            _cards.make_resource_token(self, o, k.split()[-1])
        elif k == "a tapped fish":
            t = _cards.make_token(self, o, "Fish", 1, 1, subtypes=("Fish",))
            if t is not None:
                t.tapped = True
        elif k == "an octopus":
            _cards.make_token(self, o, "Octopus", 8, 8, subtypes=("Octopus",))
        self.log(f"{p.name} regala {k} a {o.name} (gift)")

    def _check_ascend(self, p: "Player", force=False):
        """Ascend: con 10+ permanentes obtenés la bendición de la ciudad (para
        siempre)."""
        if p.citys_blessing:
            return
        if force or any(getattr(pm.card, "ascend", False) for pm in p.battlefield):
            if len(p.battlefield) >= 10:
                p.citys_blessing = True
                self.log(f"{p.name} obtiene la bendición de la ciudad")

    # -- batch 4B: impending / MTMTE / provoke / haunt / forecast / soulbond -- #
    def cast_impending(self, p: "Player", card: Card) -> bool:
        ic = getattr(card, "impending_cost", None)
        if ic is None or card not in p.hand or not p.can_pay(ic):
            return False
        card._impending_cast = True
        ok = self._cast_with(p, card, ic)
        if not ok:
            card._impending_cast = False
        return ok

    def cast_converted(self, p: "Player", card: Card) -> bool:
        """More Than Meets the Eye: lanzala convertida (entra por su otra cara)."""
        mc = getattr(card, "mtmte_cost", None)
        if mc is None or card not in p.hand or not p.can_pay(mc):
            return False
        card._enter_converted = True
        ok = self._cast_with(p, card, mc)
        if not ok:
            card._enter_converted = False
        return ok

    def _forecast(self, p: "Player"):
        """Forecast: en tu mantenimiento, mostrás la carta y pagás su habilidad
        (los bots si la pueden pagar)."""
        if p is getattr(self, "interactive_human", None):
            return
        for c in list(p.hand):
            fc = getattr(c, "forecast", None)
            if fc and p.can_pay(fc["cost"]):
                p.pay(fc["cost"])
                self.log(f"{p.name} pronostica con {c.name}")
                fc["effect"](self, p)

    def _soulbond_pair(self, perm: Permanent):
        """Soulbond: empareja a la que entra con otra criatura tuya sin pareja."""
        ctrl = perm.controller
        if getattr(perm, "_paired", None) is not None or not perm.is_creature():
            return
        mates = [pm for pm in ctrl.creatures() if pm is not perm
                 and getattr(pm, "_paired", None) is None
                 and (getattr(perm.card, "soulbond", False) or getattr(pm.card, "soulbond", False))]
        if not mates:
            return
        mate = max(mates, key=lambda x: x.power + x.toughness)
        perm._paired, mate._paired = mate, perm
        self.log(f"{perm.name} se empareja con {mate.name} (soulbond)")

    def _provoke(self, attacker: Permanent, defender):
        dp = defender if isinstance(defender, Player) else defender.controller
        pool = [pm for pm in dp.creatures() if not pm.cant_block]
        if not pool:
            return
        kill = [pm for pm in pool if pm.toughness <= attacker.power]
        tgt = max(kill or pool, key=lambda x: x.power + x.toughness)
        tgt.tapped = False
        tgt._must_block = attacker
        self.log(f"{attacker.name} provoca a {tgt.name}")

    def _haunt(self, owner: "Player", card: Card, effect):
        """Haunt: la carta se exilia 'rondando' una criatura; cuando esa muere, se
        repite su efecto."""
        pool = [pm for o in self.opponents(owner) for pm in o.creatures()] or \
            [pm for pm in owner.creatures()]
        if not pool or card not in owner.graveyard:
            return
        tgt = max(pool, key=lambda x: x.power + x.toughness)
        owner.graveyard.remove(card)
        owner.exile.append(card)
        if getattr(tgt, "_haunted_by", None) is None:
            tgt._haunted_by = []
        tgt._haunted_by.append((owner, effect))
        self.log(f"{card.name} ronda a {tgt.name} (haunt)")

    # -- batch 4: roles / discover / clash ----------------------------------- #
    _ROLES = {
        "cursed": {"pt_set": (1, 1)},
        "monster": {"dp": 1, "dt": 1, "kw": {"trample"}},
        "royal": {"dp": 1, "dt": 1, "kw": {"ward"}},
        "sorcerer": {"dp": 1, "dt": 1},
        "virtuous": {"dp": 1, "dt": 1},
        "wicked": {"dp": 1, "dt": 1},
        "young hero": {"dp": 1, "dt": 1},
        "huntsman": {"dp": 1, "dt": 1},
    }

    def create_role(self, ctrl: "Player", host: Permanent, kind: str):
        """Ficha de Rol: Aura que da su bono al huésped. Un mismo jugador solo
        puede tener un Rol en cada criatura (el nuevo reemplaza al anterior)."""
        if host is None or host not in host.controller.battlefield:
            return None
        spec = self._ROLES.get(kind.lower(), {"dp": 1, "dt": 1})
        for pm in list(ctrl.battlefield):
            if pm.enchanting is host and getattr(pm.card, "_role", False):
                self.to_graveyard(pm, "rol reemplazado")
        dp, dt = spec.get("dp", 0), spec.get("dt", 0)
        rc = Card(name=f"{kind.title()} Role", types={"enchantment"}, subtypes={"Aura", "Role"},
                  cost=None)
        rc._role = True
        rc.aura_keywords = set(spec.get("kw", set()))
        if spec.get("pt_set"):
            rc.aura_pt_set = spec["pt_set"]
        if "ward" in rc.aura_keywords:
            host.card.ward = getattr(host.card, "ward", None) or {"mana": Cost(1, ())}
        rc.static_mod = (lambda src, target, _d=(dp, dt):
                         _d if target is getattr(src, "enchanting", None) else (0, 0))
        rp = self.move_to_battlefield(rc, ctrl, is_token=True)
        if rp is not None:
            rp.enchanting = host
            self.log(f"{ctrl.name}: Rol {kind} sobre {host.name}")
        return rp

    def discover(self, p: "Player", n: int):
        """Discover N: exiliá de arriba hasta una no-tierra de valor N o menos;
        lanzala gratis (o a la mano). El resto, al fondo."""
        revealed, hit = [], None
        while p.library:
            c = p.library.pop()
            if not c.is_land() and (c.cost.cmc if c.cost else 0) <= n:
                hit = c
                break
            revealed.append(c)
        self.rng.shuffle(revealed)
        p.library[0:0] = revealed
        if hit is None:
            return
        self.log(f"{p.name} descubre {hit.name}")
        if hit.is_land() or (getattr(hit, "target_spec", None) and not self._auto_targets(p, hit)):
            p.hand.append(hit)
            return
        p.hand.append(hit)
        self._cast_with(p, hit, None, targets=self._auto_targets(p, hit))

    def clash(self, p: "Player") -> bool:
        """Clash: vos y un rival revelan la de arriba; gana el mayor valor de maná
        (empate: nadie). Cada uno puede mandar la suya al fondo."""
        opps = self.opponents(p)
        if not opps or not p.library:
            return False
        o = opps[0]
        mine = p.library[-1]
        theirs = o.library[-1] if o.library else None
        mv = lambda c: c.cost.cmc if (c is not None and c.cost is not None) else 0  # noqa: E731
        win = mv(mine) > mv(theirs)
        for pl, c in ((p, mine), (o, theirs)):
            if c is not None and c.is_land() and sum(
                    1 for pm in pl.battlefield if pm.card.is_land()) >= 5:
                pl.library.remove(c)
                pl.library.insert(0, c)
        self.log(f"{p.name} hace clash con {o.name}: {'gana' if win else 'no gana'}")
        return win

    # -- acciones clave del batch 3 ---------------------------------------- #
    # Dungeons simplificados: cada sala aplica un efecto típico de su recorrido.
    _DUNGEON_ROOMS = {
        "lost mine": ["scry", "goblin", "drain", "draw"],
        "undercity": ["land", "skeleton", "scry2", "drain", "draw2"],
    }

    def venture(self, p: "Player", undercity: bool = False):
        """Venture into the dungeon (o Undercity con la iniciativa): avanza a la
        sala siguiente y aplica su efecto; al terminar, completás el dungeon."""
        import cards as _cards
        if p.dungeon_room == 0:
            p.dungeon_kind = "undercity" if undercity else "lost mine"
        rooms = self._DUNGEON_ROOMS[p.dungeon_kind]
        p.dungeon_room += 1
        eff = rooms[p.dungeon_room - 1]
        _reps = 1 + sum(1 for x in p.battlefield if getattr(x.card, "room_extra", False) and not x.abilities_off())
        for _ in range(_reps):               # "room abilities … trigger an additional time"
            self._room_effect(p, eff)
        self.log(f"{p.name} se aventura en el dungeon (sala {p.dungeon_room}/{len(rooms)})")
        if p.dungeon_room >= len(rooms):
            p.dungeon_room = 0
            p.dungeons_completed += 1
            self.log(f"{p.name} completa el dungeon")
            self.emit("dungeon_completed", player=p)    # "whenever you complete a dungeon"
        self.emit("ventured", player=p)
        self.sba()

    def _room_effect(self, p: "Player", eff):
        import cards as _cards
        if eff == "scry" or eff == "scry2":
            n = 1 if eff == "scry" else 2
            top = p.library[-n:]
            lands = sum(1 for pm in p.battlefield if pm.card.is_land())
            for c in list(top):
                if c.is_land() and lands >= 5:
                    p.library.remove(c)
                    p.library.insert(0, c)
        elif eff == "goblin":
            _cards.make_token(self, p, "Goblin", 1, 1, subtypes=("Goblin",))
        elif eff == "skeleton":
            _cards.make_token(self, p, "Skeleton", 4, 1, kw=("menace",), subtypes=("Skeleton",))
        elif eff == "drain":
            for o in self.opponents(p):
                o.life -= 1
            self.gain_life(p, 1)
        elif eff in ("draw", "draw2"):
            p.draw(1 if eff == "draw" else 2, self)
        elif eff == "land":
            for c in list(reversed(p.library)):
                if c.is_land() and "basic" in c.supertypes:
                    p.library.remove(c)
                    p.hand.append(c)
                    break

    def flip_coin(self, player) -> bool:
        """Tirar una moneda: True si `player` gana. Krark's Thumb (`card.flip_twice`):
        tira dos e ignora una (cada copia duplica). Emite flip_won / flip_lost."""
        n = 2 ** sum(1 for x in player.battlefield if getattr(x.card, "flip_twice", False) and not x.abilities_off())
        flips = [self.rng.random() < 0.5 for _ in range(n)]
        won = any(flips)                     # con varias monedas se ignora la perdedora
        self.log(f"{player.name} tira una moneda{f' ({n} monedas, se queda con una)' if n > 1 else ''}: "
                 f"{'gana' if won else 'pierde'}")
        self.emit("flip_won" if won else "flip_lost", player=player)
        return won

    def take_initiative(self, p: "Player"):
        for pl in self.players:
            pl.initiative = False
        p.initiative = True
        self.log(f"{p.name} toma la iniciativa")
        self.venture(p, undercity=True)

    def cast_mutate(self, p: "Player", card: Card, host: Permanent) -> bool:
        """Mutate: lanzala por su coste de mutar sobre una criatura NO Humana tuya.
        Al resolver se fusionan; si el objetivo ya no es legal, entra sola."""
        mc = getattr(card, "mutate_cost", None)
        if mc is None or card not in p.hand or host is None or not p.can_pay(mc):
            return False
        if host.controller is not p or host.has_subtype("human") or not host.is_creature():
            return False
        px = copy.copy(card)
        px.cost = mc
        px.tags = set(px.tags) | {"mutating", f"_px{_next_uid()}"}
        px._real = card
        px._owner = p
        px._mutate_onto = host
        self._proxies.append(px)
        p.hand.remove(card)
        ok = False
        try:
            ok = self.cast(p, px, targets=[host])
        except ReactionPause:
            ok = True
            raise
        finally:
            if ok is False:
                self._drop_proxy(px)
                p.hand.append(card)
        return ok is not False

    def _do_mutate(self, card: Card, host: Permanent, player: "Player"):
        """Fusiona `card` con `host`: arriba queda la de mayor cuerpo (la IA y el
        humano ponen arriba la mejor); la criatura tiene las características de
        la de arriba y TODAS las habilidades. No 'entra' (sin ETB ni mareo nuevo)."""
        stack = list(getattr(host, "_mutate_stack", None) or [])
        if not stack:
            base = getattr(host.card, "_real", None) if getattr(host.card, "_mutated", False) \
                else host.card
            stack = [base]
        on_top = (card.power + card.toughness) >= (stack[0].power + stack[0].toughness)
        stack = [card] + stack if on_top else stack + [card]
        host._mutate_stack = stack
        top = stack[0]
        merged = copy.copy(top)
        merged.tags = set(top.tags) | {"mutated", f"_px{_next_uid()}"}
        kws, acts, trig = set(), [], {}
        for c in stack:
            kws |= set(c.keywords)
            acts.extend(c.activated_abilities or ())
            for ev, cb in (c.triggers or {}).items():
                if ev in trig:
                    prev = trig[ev]
                    trig[ev] = (lambda g, pm, *a, _p=prev, _c=cb, **kw:
                                (_p(g, pm, *a, **kw), _c(g, pm, *a, **kw)))
                else:
                    trig[ev] = cb
        merged.keywords = kws
        merged.activated_abilities = tuple(acts)
        merged.triggers = trig
        merged.on_etb = None
        merged._mutated = True
        # cartas reales: la de arriba en _real, el resto en _extra_cards (las fichas
        # no son cartas y desaparecen al salir)
        real_cards = [c for c in stack if not getattr(c, "_is_token_card", False)]
        merged._real = top
        merged._extra_cards = [c for c in real_cards if c is not top]
        merged._owner = player
        old = host.card
        if getattr(old, "_mutated", False):
            self._drop_proxy(old)
        host.card = merged
        self._proxies.append(merged)
        self.log(f"{player.name} muta {card.name} {'sobre' if on_top else 'bajo'} "
                 f"{host.name}")
        for c in stack:
            eff = getattr(c, "on_mutate", None)
            if eff is not None:
                self._run_fx(f"mutate {c.name}",
                             lambda _e=eff: self._run_trigger(
                                 lambda g, pm, **kw: _e(g, player, pm), host, {}))
        self.sba()
        return host

    def phase_out(self, perm: Permanent):
        """Fuera de fase: se trata como si no existiera hasta el próximo enderezar
        de su controlador (con lo que tenga anexado)."""
        ctrl = perm.controller
        if perm not in ctrl.battlefield:
            return
        group = [perm] + [pm for pm in self.all_permanents() if pm.enchanting is perm]
        for pm in group:
            if pm in pm.controller.battlefield:
                pm.controller.battlefield.remove(pm)
                pm.attacking = None
                pm.blocking, pm.blocked_by = [], []
                pm._phased_now = True
                self.phased.append((pm, ctrl))
        self.log(f"{perm.name} queda fuera de fase")
        if self.listens("phased_out"):
            self.emit("phased_out", perm=perm)

    def _phase_step(self, p: "Player"):
        if p.__dict__.pop("_life_lock", None):
            self.log(f"{p.name} ya no tiene protección de todo (Teferi's Reproach)")
        def _held(pm):
            h = getattr(pm, "_phase_hold", None)
            if not h:
                return False
            # "until the end of your next turn": sigue fuera mientras no haya terminado
            # el siguiente turno de quien lo hizo
            if getattr(h[0], "_turn_done_after", None) and h[0]._turn_done_after > h[1]:
                pm._phase_hold = None
                return False
            return True
        back = [(pm, c) for pm, c in self.phased if c is p and not _held(pm)]
        self.phased = [(pm, c) for pm, c in self.phased if not (c is p and not _held(pm))]
        for pm, c in back:
            pm.controller.battlefield.append(pm)
            pm._phased_now = False
        if back:
            self.log(f"{p.name}: {len(back)} permanente(s) vuelven a estar en fase")
        returned = {id(pm) for pm, _c in back}
        for pm in list(p.battlefield):
            if pm.has("phasing") and id(pm) not in returned:
                self.phase_out(pm)

    def saddle(self, p: "Player", perm: Permanent, n: int) -> bool:
        """Saddle N: girá otras criaturas tuyas con fuerza total N o más; la Montura
        queda ensillada este turno."""
        if getattr(perm, "saddled_turn", None) == self.turn:
            return False
        avail = sorted((pm for pm in p.creatures() if pm is not perm and not pm.tapped
                        and pm.attacking is None),
                       key=lambda c: (not c.summoning_sick, c.power))
        used, total = [], 0
        for c in avail:
            if total >= n:
                break
            used.append(c)
            total += max(0, c.power)
        if total < n:
            return False
        for c in used:
            c.tapped = True
        perm.saddled_turn = self.turn
        perm.saddled_by = used
        self.log(f"{p.name} ensilla a {perm.name}")
        return True

    def station_pool(self, p: "Player", perm: Permanent) -> list:
        """Criaturas que pueden girarse para cargar `perm` (otra criatura tuya, enderezada;
        el mareo de invocación no importa: girarla es un coste, no su habilidad de {T})."""
        return [pm for pm in p.creatures() if pm is not perm and not pm.tapped
                and pm.attacking is None and pm.power > 0]

    def station(self, p: "Player", perm: Permanent, creature=None) -> bool:
        """Station: girá otra criatura tuya: pone contadores de carga iguales a su
        fuerza en la nave (Spacecraft). El humano elige cuál gira; el bot, una con mareo
        de invocación (no iba a atacar) y la de más fuerza."""
        avail = self.station_pool(p, perm)
        if not avail:
            return False

        def _do(c):
            if c not in p.battlefield or c.tapped or perm not in p.battlefield:
                return
            c.tapped = True
            self.add_counters(perm, "charge", max(0, c.power))
            self.log(f"{p.name} carga {perm.name} con {c.name} (+{c.power}: {perm.counters.get('charge', 0)} de carga)")
        if creature is not None and creature in avail:
            _do(creature)
            return True
        if p is getattr(self, "interactive_human", None):
            import cardsdb as _cdb
            avail.sort(key=lambda x: (-x.power, x.name))
            _cdb._choose_tgt(self, p, avail, f"Station: ¿qué criatura girás para cargar {perm.name}?", _do,
                             allow_none=True)
            return True
        _do(max(avail, key=lambda x: (x.summoning_sick, x.power)))
        return True

    def champion_etb(self, ctrl: "Player", perm: Permanent, kind: str):
        """Champion: exiliá otra criatura/permanente del tipo; si no, se sacrifica.
        Al dejar el campo, la exiliada vuelve."""
        k = kind.lower()

        def ok(pm):
            if pm is perm:
                return False
            if k in ("creature", "permanent"):
                return pm.is_creature() if k == "creature" else True
            return pm.has_subtype(k)
        pool = [pm for pm in ctrl.battlefield if ok(pm) and not ctrl.is_commander(pm.card)]
        if not pool:
            self.log(f"{perm.name}: no hay {kind} para campeonar — se sacrifica")
            self.to_graveyard(perm, "champion")
            return
        victim = min(pool, key=lambda pm: (not pm.is_token, pm.power + pm.toughness))
        ctrl.battlefield.remove(victim)
        self.note_perm_exiled(victim, by=ctrl)
        if not victim.is_token:
            card = getattr(victim.card, "_real", None) or victim.card
            ctrl.exile.append(card)
            perm._championed = (card, ctrl)
        self.log(f"{perm.name} campeona a {victim.name} (exiliada)")

    def companion_to_hand(self, p: "Player") -> bool:
        c = getattr(p, "companion", None)
        if c is None or not p.can_pay(Cost(3, ())):
            return False
        p.pay(Cost(3, ()))
        p.hand.append(c)
        p.companion = None
        self.log(f"{p.name} pone a su compañero {c.name} en la mano")
        return True

    def animate_land(self, p: "Player", n: int, haste: bool = True, earthbend=False):
        """Awaken / earthbend: una tierra tuya pasa a ser criatura 0/0 con prisa y N
        contadores +1/+1 (la IA elige una que no sea la última de su color)."""
        lands = [pm for pm in p.battlefield if pm.card.is_land()
                 and not getattr(pm, "animated", False)]
        if not lands:
            return None
        pm = max(lands, key=lambda x: (x.tapped, "basic" in x.card.supertypes))
        pm.animated = True
        pm.set_base_pt = (0, 0)
        if haste:
            pm.perma_keywords.add("haste")
        pm.added_subtypes.add("Elemental")
        if earthbend:
            pm._earthbent = True
        self.add_counters(pm, "+1/+1", n)
        self.log(f"{p.name}: {pm.name} se vuelve una criatura {n}/{n}")
        return pm

    def cast_alt_effect(self, p: "Player", card: Card, cost, flag: str,
                        targets=None) -> bool:
        """Lanzamiento con coste y efecto alternativos (cleave / awaken)."""
        if card not in p.hand or cost is None or not p.can_pay(cost):
            return False
        setattr(card, flag, True)
        ok = self._cast_with(p, card, cost, targets=targets)
        if not ok:
            setattr(card, flag, False)
        return ok

    def reinforce(self, p: "Player", card: Card, target: Permanent = None) -> bool:
        rf = getattr(card, "reinforce", None)
        if not rf or card not in p.hand or not p.can_pay(rf["cost"]):
            return False
        pool = [pm for pm in p.creatures()]
        if target is None or target not in pool:
            if not pool:
                return False
            target = max(pool, key=lambda pm: pm.power + pm.toughness)
        p.pay(rf["cost"])
        p.hand.remove(card)
        self.discard_card(p, card)
        self.add_counters(target, "+1/+1", rf["n"])
        self.log(f"{p.name} refuerza a {target.name} (+{rf['n']} contadores)")
        return True

    def transmute(self, p: "Player", card: Card) -> bool:
        tc = getattr(card, "transmute_cost", None)
        if tc is None or card not in p.hand or not p.can_pay(tc):
            return False
        mv = _cmc_card(card)
        pool = [c for c in p.library if _cmc_card(c) == mv]
        p.pay(tc)
        p.hand.remove(card)
        self.discard_card(p, card)
        if pool:
            pick = max(pool, key=lambda c: (not c.is_land(), c.power + c.toughness))
            p.library.remove(pick)
            p.hand.append(pick)
            self.rng.shuffle(p.library)
            self.log(f"{p.name} transmuta: busca {pick.name}")
        return True

    def cast_web_slinging(self, p: "Player", card: Card, back: Permanent = None) -> bool:
        wc = getattr(card, "web_slinging_cost", None)
        if wc is None or card not in p.hand or not p.can_pay(wc):
            return False
        pool = [pm for pm in p.creatures() if pm.tapped and not p.is_commander(pm.card)]
        if back is None or back not in pool:
            if not pool:
                return False
            back = min(pool, key=lambda pm: pm.power + pm.toughness)
        p.battlefield.remove(back)
        if not back.is_token:
            p.hand.append(getattr(back.card, "_real", None) or back.card)
        self.log(f"{p.name} devuelve {back.name} a la mano (web-slinging)")
        return self._cast_with(p, card, wc)

    def gy_abilities_of(self, p: "Player", card: Card) -> list:
        """Habilidades activables de `card` en el cementerio de `p`, con su coste ya ajustado:
        las propias (`cost_fn` opcional), las OTORGADAS (`card.gy_ability_grant(game, fuente, p,
        carta) -> [hab]`: encore, scavenge) y las reducciones (`card.gy_ability_cost_mod(game,
        fuente, p, carta, hab, coste) -> coste`)."""
        out = []
        for ab in tuple(getattr(card, "gy_abilities", ()) or ()):
            out.append(ab)
        for _src in list(p.battlefield):
            _f = getattr(_src.card, "gy_ability_grant", None)
            if _f is not None and not _src.abilities_off():
                out.extend(_f(self, _src, p, card) or ())
        res = []
        for ab in out:
            cost = ab.get("cost")
            if ab.get("cost_fn") is not None:
                cost = ab["cost_fn"](self, p, card)
            for _src in list(p.battlefield):
                _f = getattr(_src.card, "gy_ability_cost_mod", None)
                if _f is not None and not _src.abilities_off() and cost is not None:
                    cost = _f(self, _src, p, card, ab, cost) or cost
            res.append(dict(ab, cost=cost) if cost is not ab.get("cost") else ab)
        return res

    def activate_gy_ability(self, p: "Player", card: Card, index: int = 0) -> bool:
        """Activa una habilidad de una carta EN EL CEMENTERIO (`gy_abilities`)."""
        abs_ = self.gy_abilities_of(p, card)
        if card not in p.graveyard or not (0 <= index < len(abs_)):
            return False
        ab = abs_[index]
        cost = ab.get("cost")
        if cost is not None and not p.can_pay(cost):
            return False
        if ab.get("can") is not None and not ab["can"](self, p, card):
            return False                 # coste no-maná impagable (sacrificar, devolver tierras…)
        if ab.get("sorcery_speed") and (self.ap() is not p or self.stack):
            return False
        if cost is not None:
            p.pay(cost)
        if ab.get("pay") is not None:
            ab["pay"](self, p, card)     # costes no-maná (sacrificios, girar, devolver)
        if ab.get("exile_self") and card in p.graveyard:
            p.graveyard.remove(card)
            p.exile.append(card)
        self.note_ability(card, "habilidad desde el cementerio", controller=p)
        eff = ab.get("effect")
        if eff:
            eff(self, p, card)
        self.log(f"{p.name} activa {card.name} desde el cementerio")
        self.sba()
        return True

    # -- combate ---------------------------------------------------------- #
    def combat_chooser(self, kind: str, player):
        """Efecto activo "you choose which creatures attack/block" sobre `player`
        (atacante o defensor): devuelve fn(game, player, …) o None. Se registra en
        `self._combat_choice[kind] = (alcance, quien_elige, fn)`; el alcance es
        ("turn", n) o ("combat", n) (secuencia de combate). Si quien elige es el
        propio jugador, no cambia nada."""
        if self.combat_chooser_who(kind, player) is None:
            return None
        return self._combat_choice[kind][2]

    def combat_chooser_who(self, kind: str, player):
        """Jugador que elige los atacantes/bloqueadores de `player` (o None si los
        elige él mismo). `_combat_choice_skip == kind`: la elección ya la hizo quien
        elige (p. ej. el humano en la capa interactiva) y el plan llega armado."""
        if getattr(self, "_combat_choice_skip", None) == kind:
            return None
        ent = (getattr(self, "_combat_choice", None) or {}).get(kind)
        if not ent:
            return None
        (scope, n), chooser, fn = ent
        cur = self.turn if scope == "turn" else getattr(self, "_combat_seq", 0)
        if n != cur or chooser is player or chooser.lost:
            return None
        return chooser

    def gy_targetable(self) -> bool:
        """"Cards in graveyards can't be the targets of spells or abilities": algún permanente
        con `gy_untargetable` activo lo impide."""
        return not any(getattr(pm.card, "gy_untargetable", False) and not pm.abilities_off()
                       for pl in self.players for pm in pl.battlefield)

    def switch_pt(self, perm):
        """Intercambia fuerza y resistencia de `perm` hasta el fin del turno (capa 7e: se aplica
        sobre el resultado de todos los demás efectos y sigue valiendo si cambian)."""
        perm.__dict__.setdefault("_pt_switch", []).append(self.turn)

    def stun_locked(self, perm) -> bool:
        """"Stun counters can't be removed from permanents your opponents control":
        algún rival del controlador de `perm` tiene `stun_lock_opp` activo."""
        return any(getattr(x.card, "stun_lock_opp", False) and not x.abilities_off()
                   for o in self.opponents(perm.controller) for x in o.battlefield)

    def _emit_attached(self, att, host):
        """Evento genérico "attached" (aura/equipo/fortificación `att` se anexa a `host`,
        al entrar anexada o después): los disparos lo reciben como subject=att, host=host."""
        if self.listens("attached"):
            self.emit("attached", player=att.controller, perm=att, host=host)

    def untap_locked(self, perm) -> bool:
        """"doesn't untap during its controller's untap step for as long as you control
        <fuente>": `perm._untap_locks` = [(fuente, quien_la_controlaba)]."""
        locks = getattr(perm, "_untap_locks", None)
        if not locks:
            return False
        live = [(s, c) for s, c in locks if s.controller is c and s in c.battlefield]
        perm._untap_locks = live
        return bool(live)

    def _def_player(self, attacker: Permanent) -> "Player":
        """Jugador que defiende contra `attacker`: el jugador atacado, o el
        controlador del planeswalker atacado."""
        d = attacker.attacking
        if d is None:
            return None                  # sacada del combate ("end the combat phase")
        return d if isinstance(d, Player) else d.controller

    def combat(self, p: "Player"):
        self._begin_combat(p)
        if not self.opponents(p):
            return
        attackers = p.policy.declare_attackers(self, p) if p.policy else []
        self._resolve_combat(p, attackers)

    def _begin_combat(self, p: "Player"):
        self.empty_mana_pools()          # fin de la fase principal
        self._combat_seq = getattr(self, "_combat_seq", 0) + 1     # identifica "this combat"
        self.emit("begin_combat", player=p)
        self.emit("each_combat", active=p)       # "at the beginning of each combat"
        self.resolve_stack()
        self._boc_step = True                    # paso de inicio de combate (hasta declarar atacantes)

    def _declare_attackers(self, p: "Player", attackers: list) -> list:
        """Marca los atacantes válidos, los tapea (sin vigilancia) y dispara
        'attacks'. Devuelve la lista de Permanent que efectivamente atacan."""
        declared = []
        self._atk_declared_turn = self.turn          # "only before attackers are declared"
        self._boc_step = False
        self._combat_seq = getattr(self, "_combat_seq", 0) + 1
        _cn = getattr(self, "_combat_n", None)       # "if it's the first combat phase of your turn"
        self._combat_n = (self.turn, (_cn[1] if _cn and _cn[0] == self.turn else 0) + 1)
        _ach = self.combat_chooser("attack", p)      # "you choose which creatures attack" (Master Warcraft)
        if _ach is not None:
            attackers = _ach(self, p, list(attackers))
        # "each opponent must attack with at least one creature each combat if able" (Seeker of Slaanesh)
        if not any(pm.can_attack() for pm, _d in attackers) and any(
                getattr(x.card, "force_one_attack", False) and not x.abilities_off()
                for o in self.opponents(p) for x in o.battlefield):
            _ca = [pm for pm in p.creatures() if pm.can_attack()]
            _foes = [o for o in self.opponents(p) if not o.lost]
            if _ca and _foes:
                _pick = max(_ca, key=lambda x: (x.toughness, -x.power))
                _tgt = min(_foes, key=lambda o: sum(1 for c in o.creatures() if not c.tapped))
                attackers = list(attackers) + [(_pick, _tgt)]
                self.log(f"{p.name} debe atacar con al menos una criatura ({_pick.name})")
        _cap = min((getattr(pm.card, "max_attackers", 0) for pl in self.players for pm in pl.battlefield
                    if getattr(pm.card, "max_attackers", 0) and not pm.abilities_off()), default=0)
        if _cap and len(attackers) > _cap:      # "no more than one creature can attack each combat"
            attackers = sorted(attackers, key=lambda x: -x[0].power)[:_cap]
        # "no more than N creatures can attack you each combat" (Crawlspace, Judoon Enforcers)
        _pdc = {}
        for _dp in self.players:
            _cs = [getattr(pm.card, "max_attackers_you", 0) for pm in _dp.battlefield
                   if getattr(pm.card, "max_attackers_you", 0) and not pm.abilities_off()]
            if _cs:
                _pdc[id(_dp)] = min(_cs)
        if _pdc:
            _kept, _cnt = [], {}
            for _a, _d in sorted(attackers, key=lambda x: -x[0].power):
                _dpl = _d if isinstance(_d, Player) else getattr(_d, "controller", None)
                _k = id(_dpl)
                if _k in _pdc and _cnt.get(_k, 0) >= _pdc[_k]:
                    continue
                _cnt[_k] = _cnt.get(_k, 0) + 1
                _kept.append((_a, _d))
            attackers = _kept
        # "can't attack alone": fuera si sería la única atacante
        if sum(1 for pm, _d in attackers if pm.can_attack()) <= 1:
            attackers = [(pm, d) for pm, d in attackers
                         if not getattr(pm.card, "attack_not_alone", False)]
        # "attacks <that player> this turn/combat if able" (encore, Knight Rampager): `_forced_def`
        # = (turno, jugador) en el permanente; si puede atacar a ese jugador, lo ataca a él
        _fd2 = []
        for pm, d in attackers:
            _fdx = pm.__dict__.get("_forced_def")
            if _fdx and _fdx[0] == self.turn and not _fdx[1].lost and _fdx[1] is not p:
                d = _fdx[1]
            _fd2.append((pm, d))
        attackers = _fd2
        # "target creature attacks target opponent this turn if able" (Ravener, Raving Dead)
        _fx = []
        for pm, d in attackers:
            _mt = getattr(pm, "_must_attack_target", None)
            if _mt and (_mt[0] == self.turn or (callable(_mt[0]) and _mt[0](self))) \
                    and not _mt[1].lost and _mt[1] in self.opponents(p):
                d = _mt[1]
            _fx.append((pm, d))
        attackers = _fx
        # Gideon Jura +2: "creatures that player controls attack Gideon if able"
        _fp = p.__dict__.get("_must_attack_pw")
        if _fp and _fp[0] in _fp[0].controller.battlefield:
            attackers = [(pm, _fp[0]) for pm, _d in attackers]
        # Teyo −2: solo se puede atacar al rival más cercano en la dirección elegida
        _ad = getattr(self, "_attack_dir", None)
        if _ad and not _ad[1].lost:
            _alive = [x for x in self.players if not x.lost]
            _i = _alive.index(p)
            _near = _alive[(_i + (1 if _ad[0] == "left" else -1)) % len(_alive)]
            attackers = [(pm, d) for pm, d in attackers
                         if (d if isinstance(d, Player) else getattr(d, "controller", None)) is _near]
        # "each player may attack only the nearest opponent in the (last) chosen direction and
        # planeswalkers controlled by that opponent" (Pramikon, Mystic Barrier): perm._attack_dir
        for _src in self.all_permanents():
            _pd = getattr(_src, "_attack_dir", None)
            if not _pd or not getattr(_src.card, "attack_dir_rule", False) or _src.abilities_off():
                continue
            _alive = [x for x in self.players if not x.lost]
            if p not in _alive or len(_alive) < 2:
                continue
            _i = _alive.index(p)
            _near = _alive[(_i + (1 if _pd == "left" else -1)) % len(_alive)]
            _ok = []
            for pm, d in attackers:
                _dpl = d if isinstance(d, Player) else getattr(d, "controller", None)
                if _dpl is not _near:
                    self.log(f"{pm.name} solo puede atacar a {_near.name} ({_src.name})")
                    d = _near                    # se redirige al rival más cercano
                _ok.append((pm, d))
            attackers = _ok

        # "creatures with flying / named X can't attack you" (Sandwurm Convergence, Rite of the
        # Raging Storm): el defensor tiene un permanente que prohíbe a ese atacante
        def _forbid(pm, d):
            dpl = d if isinstance(d, Player) else getattr(d, "controller", None)
            return dpl is not None and any(
                (getattr(x.card, "no_attack_pred", None) is not None and not x.abilities_off()
                 and x.card.no_attack_pred(pm))
                or (getattr(x.card, "suit_no_attack_owner", False) and getattr(x, "enchanting", None) is pm)
                for x in dpl.battlefield) or (
                isinstance(d, Permanent) and d.has_subtype("Jace")
                and (self.turn, id(pm.controller)) in (getattr(dpl, "_jace_block", None) or ()))
        # restricciones genéricas de ataque (`card.attack_forbid(game, fuente, atacante, jugador, defensor)`,
        # de CUALQUIER permanente) y goad: una criatura provocada ataca a un jugador que no la
        # provocó si puede; si su ataque elegido es ilegal y debe atacar, se redirige.
        _afl = [x for pl in self.players for x in pl.battlefield
                if getattr(x.card, "attack_forbid", None) is not None and not x.abilities_off()] \
            if getattr(self, "_any_attack_forbid", False) else []
        _acc = []
        self._atk_accepted = _acc

        def _gforbid(pm, d):
            dpl = d if isinstance(d, Player) else getattr(d, "controller", None)
            if _forbid(pm, d):
                return True
            _sf = pm.__dict__.get("attack_forbid_self")     # restricción puesta sobre ESTE permanente
            if _sf is not None and _sf(self, pm, dpl, d):
                return True
            for x in _afl:
                try:
                    if x.card.attack_forbid(self, x, pm, dpl, d):
                        return True
                except Exception:  # noqa: BLE001
                    pass
            return False

        for pm, d in attackers:
            _must = pm.goaded or pm.must_attack or getattr(pm.card, "attacks_each_combat", False)
            _gd = pm.goaders() if pm.goaded else []
            dpl = d if isinstance(d, Player) else getattr(d, "controller", None)
            if _gforbid(pm, d) or (_gd and dpl in _gd):
                alts = [o for o in self.opponents(p) if not o.lost and o not in _gd and not _gforbid(pm, o)]
                if not alts and _gd and not _gforbid(pm, d):
                    alts = [d]                   # solo puede atacar a quien la provocó: igual ataca
                if not alts and _must:
                    alts = [o for o in self.opponents(p) if not o.lost and not _gforbid(pm, o)]
                if not alts:
                    continue
                if not (d in alts):
                    if not (_must or _gd) and (p is getattr(self, "interactive_human", None) or _forbid(pm, d)):
                        continue                 # ataque ilegal elegido (humano / restricción previa): no ataca
                    d = min(alts, key=lambda o: o.life)   # bot / obligada: a un defensor legal
            _acc.append((pm, d))
        attackers = _acc
        # "no more than one creature can attack <este planeswalker> each combat" (The Eternal Wanderer)
        _seen_pw = {}
        _cap_ok = []
        for pm, d in attackers:
            _mx = getattr(d.card, "max_attackers_self", 0) if isinstance(d, Permanent) else 0
            if _mx and not d.abilities_off():
                _seen_pw[id(d)] = _seen_pw.get(id(d), 0) + 1
                if _seen_pw[id(d)] > _mx:
                    d = d.controller             # el resto ataca a su controlador
            _cap_ok.append((pm, d))
        attackers = _cap_ok
        # Ghostly Prison / Propaganda: pagar {N} por cada criatura que ataca a ese jugador
        _paid = []
        for perm, defender in attackers:
            dpl = defender if isinstance(defender, Player) else getattr(defender, "controller", None)
            tax = self.attack_tax(dpl) if dpl is not None else 0
            for x in [x for pl in self.players for x in pl.battlefield
                      if getattr(x.card, "attack_tax_fn", None) is not None and not x.abilities_off()]:
                tax += x.card.attack_tax_fn(self, x, perm, dpl) or 0   # Nils: {X} por sus contadores
            if dpl is not None and isinstance(defender, Permanent):
                # Onakke Oathkeeper (y sus copias): {N} por criatura que ataca a un
                # planeswalker de ese jugador; cada copia suma su propio impuesto
                tax += sum(getattr(x.card, "attack_tax_pw", 0) or 0 for x in dpl.battlefield
                           if not x.abilities_off())
            _lt = dpl.__dict__.get("_attack_life_tax", 0) if dpl is not None else 0
            if _lt:                                   # Sivitri +1: pagar 2 de vida por criatura
                if p.life <= _lt:
                    self.log(f"{p.name} no puede pagar {_lt} de vida para atacar a {dpl.name} con {perm.name}")
                    continue
                p.life -= _lt
                self.log(f"{p.name} paga {_lt} de vida para atacar a {dpl.name} con {perm.name}")
            if tax and not p.pay(Cost(tax, ())):
                self.log(f"{p.name} no puede pagar el impuesto para atacar con {perm.name}")
                continue
            if tax:
                _src = next((x.name for x in dpl.battlefield if (getattr(x.card, "attack_tax", 0)
                                                                 or getattr(x.card, "attack_tax_ench", False))), "")
                self.log(f"{p.name} paga {{{tax}}} para atacar a {dpl.name} con {perm.name}"
                         + (f" ({_src})" if _src else ""))
            _paid.append((perm, defender))
        attackers = _paid
        _dbf = [q for q in self.players if getattr(q, "_att_debuff", None) and q is not p]
        for perm, defender in attackers:
            if not perm.can_attack():
                continue
            for q in _dbf:                    # Jace, Architect of Thought +1 / Reality Sculptor −3
                _n, _any = q._att_debuff
                _dpl = defender if isinstance(defender, Player) else getattr(defender, "controller", None)
                if _any or _dpl is q:
                    perm.temp_pt[0] -= _n
            if isinstance(defender, Player):
                if defender.lost:
                    continue
            else:  # planeswalker
                if (defender.controller.lost
                        or defender not in defender.controller.battlefield):
                    continue
            perm.attacking = defender
            _apl = defender if isinstance(defender, Player) else defender.controller
            if (perm.__dict__.get("_attacked_players") or (None,))[0] != self.turn:
                perm._attacked_players = (self.turn, set())
            perm._attacked_players[1].add(id(_apl))      # "can't attack a player it has already attacked this turn"
            if not perm.has("vigilance"):
                self._declaring_attack = True
                try:
                    perm.tapped = True
                finally:
                    self._declaring_attack = False
                self._push_self_trigger(perm, "becomes_tapped", "se gira")
            declared.append(perm)
            if getattr(perm.card, "provoke", False):
                self._provoke(perm, defender)
            if getattr(p, "attacked_turn", None) != self.turn:
                p._attackers_n = 0
            p._attackers_n = getattr(p, "_attackers_n", 0) + 1
            p.attacked_turn = self.turn          # raid: atacaste este turno
            perm.attacked_turn = self.turn       # boast: esta criatura atacó
            _ap = getattr(perm, "_attacked_pl", None)
            perm._attacked_pl = (self.turn, (set(_ap[1]) if _ap and _ap[0] == self.turn else set())
                                 | ({defender} if isinstance(defender, Player) else set()))
            _ac = getattr(perm, "_atk_count", None)  # "for each time it has attacked this turn" (Moraug)
            perm._atk_count = (self.turn, (_ac[1] if _ac and _ac[0] == self.turn else 0) + 1)
            # Enlist: girá una criatura que no ataca (sin mareo) y sumá su fuerza
            if getattr(perm.card, "enlist", False):
                atk_now = {id(x) for x, _d in attackers}
                helpers = [pm for pm in p.creatures() if id(pm) not in atk_now
                           and pm is not perm and not pm.tapped and not pm.summoning_sick
                           and pm.power > 0]
                if helpers:
                    h = max(helpers, key=lambda x: x.power)
                    h.tapped = True
                    perm.temp_pt[0] += h.power
                    self.log(f"{perm.name} recluta a {h.name} (enlist, +{h.power})")
            # Exert: "podés agotarla al atacar" -> no se endereza en tu próximo
            # enderezar y dispara su bono. Bots y humano la agotan (auto).
            _xw = [pm for pm in p.battlefield if "you_exert" in (pm.card.triggers or {}) and not pm.abilities_off()]
            if (getattr(perm.card, "exert_effect", None) is not None or (
                    getattr(perm.card, "can_exert", False) and _xw)) and \
                    not getattr(perm, "exerted", False):
                perm.exerted = True
                self.log(f"{p.name} agota (exert) a {perm.name}")
                ex = getattr(perm.card, "exert_effect", None)
                if ex is not None:
                    self._run_fx(f"exert {perm.name}",
                                 lambda _e=ex, _pm=perm: self._run_trigger(
                                     lambda g, pm, **kw: _e(g, p, pm), _pm, {}, subject=_pm))
                for _w in _xw:                   # "whenever you exert a creature, …"
                    self._push_self_trigger(_w, "you_exert", "agota una criatura", subject=perm)
            # registrar el ataque para que se vea en el relato/resumen (antes no
            # quedaba nada, y los ataques a un planeswalker parecían daño de la nada)
            if isinstance(defender, Player):
                self.log(f"{p.name}: {perm.name} ({perm.power}) ataca a {defender.name}")
            else:
                self.log(f"{p.name}: {perm.name} ({perm.power}) ataca al "
                         f"planeswalker {defender.name} de {defender.controller.name}")
            # El Anillo nivel 2+: el portador al atacar roba y descarta
            if getattr(perm, "_ring_bearer", False) and getattr(p, "ring_level", 0) >= 2:
                p.draw(1, self)
                if p.hand and p.policy and hasattr(p.policy, "choose_discard"):
                    dc = p.policy.choose_discard(self, p)
                    if dc in p.hand:
                        p.hand.remove(dc)
                        self.discard_card(p, dc)
                self.log(f"El Anillo: {perm.name} roba y descarta")
            cb = perm.card.triggers.get("attacks")
            _xat = 1 + sum(getattr(s.card, "attack_trig_extra", 0) or 0 for s in p.battlefield
                           if not s.abilities_off())     # Windcrag Siege (Mardu) / Isshin
            for _ in range((_xat + self._trig_extra(p, perm, "attacks", {"defender": defender})) if cb else 0):
                self.stack.append(StackObject(
                    p, (lambda g, _cb=cb, _perm=perm, _d=defender:
                        g._run_trigger(_cb, _perm, {"defender": _d}, subject=_perm)),
                    source=perm, label=f"attacks:{perm.name}"))
            for _gcb in self.gained_triggers(perm, "attacks"):
                self.stack.append(StackObject(
                    p, (lambda g, _cb=_gcb, _perm=perm, _d=defender:
                        g._run_trigger(_cb, _perm, {"defender": _d}, subject=_perm)),
                    source=perm, label=f"attacks:{perm.name}"))
            if self.temp_triggers:
                self.emit("tmp_attack", attacker=perm, defender=defender, attacker_ctrl=p)
            # disparos "whenever EQUIPPED creature attacks": viven en el equipo/aura
            # anexado al atacante, no en la criatura. Se disparan con el equipo.
            for src in self.all_permanents():
                if getattr(src, "enchanting", None) is perm:
                    ecb = src.card.triggers.get("attacks")
                    if ecb:
                        self.stack.append(StackObject(
                            p, (lambda g, _cb=ecb, _s=src, _d=defender, _a=perm:
                                g._run_trigger(_cb, _s, {"defender": _d}, subject=_a)),
                            source=src, label=f"attacks:{src.name}"))
            # disparos GLOBALES "whenever a creature you control attacks" (Hellrider…):
            # cuentan CADA criatura tuya que ataca, incluida la fuente si ella misma
            # ataca. (La clave es distinta de "attacks", así que no se duplica.)
            _dp = defender if isinstance(defender, Player) else getattr(defender, "controller", None)
            for src in (_dp.battlefield if _dp is not None else ()):
                acb = (src.card.triggers or {}).get("attacks_you")
                if acb and not src.abilities_off():
                    self.stack.append(StackObject(
                        _dp, (lambda g, _cb=acb, _s=src, _a=perm, _d=defender:
                              g._run_trigger(_cb, _s, {"attacker": _a, "defender": _d}, subject=_a)),
                        source=src, label=f"attacks_you:{src.name}", kind="trigger", perm=src))
            for src in p.battlefield:
                gcb = src.card.triggers.get("creature_attacks")
                for _ in range((_xat + self._trig_extra(p, src, "creature_attacks", {"attacker": perm}))
                               if gcb else 0):
                    self.stack.append(StackObject(
                        p, (lambda g, _cb=gcb, _s=src, _a=perm, _d=defender:
                            g._run_trigger(_cb, _s, {"attacker": _a, "defender": _d},
                                           subject=_a)),
                        source=src, label=f"creature_attacks:{src.name}"))
            # "whenever a creature attacks one of your opponents" (Gahiji, Frontier Warmonger):
            # cualquier criatura, de cualquier jugador
            for _ow in self.players:
                for src in _ow.battlefield:
                    acb2 = (src.card.triggers or {}).get("any_creature_attacks")
                    if acb2 and not src.abilities_off():
                        self.stack.append(StackObject(
                            _ow, (lambda g, _cb=acb2, _s=src, _a=perm, _d=defender:
                                  g._run_trigger(_cb, _s, {"attacker": _a, "defender": _d}, subject=_a)),
                            source=src, label=f"any_creature_attacks:{src.name}", kind="trigger", perm=src))
        # Exalted: si atacó UNA sola criatura, recibe +1/+1 por cada permanente
        # con exaltación que controle el atacante.
        if len(declared) == 1:
            bonus = sum(getattr(pm.card, "exalted", 0) or 0 for pm in p.battlefield)
            if bonus:
                lone = declared[0]
                lone.temp_pt[0] += bonus
                lone.temp_pt[1] += bonus
                self.log(f"Exaltación: {lone.name} recibe +{bonus}/+{bonus}")
        if len(declared) == 1:                    # "whenever a creature you control attacks alone"
            for _w in p.battlefield:
                if "attacks_alone" in (_w.card.triggers or {}):
                    self._push_self_trigger(_w, "attacks_alone", "ataca sola", subject=declared[0])
        if declared:
            self._combat_declare_triggers(p, declared)
            # "whenever a player attacks one of your opponents" (Breena, Combat Calligrapher)
            _dfs = []
            for _a in declared:
                _d = _a.attacking if isinstance(_a.attacking, Player) else getattr(_a.attacking, "controller", None)
                if _d is not None and _d not in _dfs:
                    _dfs.append(_d)
            for _d in _dfs:
                for _ow in self.players:
                    for src in _ow.battlefield:
                        pcb = (src.card.triggers or {}).get("player_attacks")
                        if pcb and not src.abilities_off():
                            self.stack.append(StackObject(
                                _ow, (lambda g, _cb=pcb, _s=src, _dd=_d:
                                      g._run_trigger(_cb, _s, {"attacker": p, "defender": _dd})),
                                source=src, label=f"player_attacks:{src.name}", kind="trigger", perm=src))
        if declared:
            _dmap = {}
            for _a in declared:
                _dn = getattr(_a.attacking, "name", "?")
                _dmap.setdefault(_dn, []).append({"name": _a.name, "power": self.combat_power(_a)
                                                   if hasattr(self, "combat_power") else _a.power})
            self.table_event("attack", p, None, text=f"ataca con {len(declared)}",
                             attacks=[{"defender": k, "attackers": v} for k, v in _dmap.items()])
        self._combat_on = bool(declared)         # Marisi: "can't cast spells during combat"
        if declared:
            if any(p.is_commander(getattr(a.card, "_real", None) or a.card) for a in declared):
                p._cmdr_attack_turn = self.turn          # "during any turn you attacked with a commander"
            if any(a.is_token for a in declared):
                p._token_attack_turn = self.turn         # "during any turn you attacked with a token"
            # "whenever you attack": se dispara al declarar (resuelve en esta misma ventana, y puede
            # poner criaturas "tapped and attacking" en el combate)
            self._last_declared = list(declared)
            self.emit("you_attack", player=p)
            self.emit("any_attack", attacker=p)  # "whenever one or more creatures attack" (cualquiera)
        self._cur_declared = declared            # "tapped and attacking" (Kaalia) se suma acá
        try:
            self.resolve_stack()
        finally:
            self._cur_declared = None
        if declared:
            self._last_declared = list(declared)
            self._curse_attack_triggers(p, declared)
        return declared

    def _curse_attack_triggers(self, p: "Player", declared: list):
        """Curses (auras de jugador): 'whenever enchanted player is attacked' y
        'whenever a creature attacks enchanted player'."""
        by_def = {}
        for a in declared:
            d = a.attacking
            if isinstance(d, Player):
                by_def.setdefault(id(d), (d, []))[1].append(a)
        if not by_def:
            return
        for src in self.all_permanents():
            ep = getattr(src, "enchanting_player", None)
            if ep is None or id(ep) not in by_def:
                continue
            _d, atks = by_def[id(ep)]
            pa = getattr(src.card, "curse_attacked", None)
            if pa is not None:
                self.stack.append(StackObject(
                    src.controller, (lambda g, _f=pa, _s=src, _p=p: _f(g, _s, _p)),
                    source=src, label=f"curse:{src.name}", kind="trigger"))
            ca = getattr(src.card, "curse_creature_attacks", None)
            if ca is not None:
                for a in atks:
                    self.stack.append(StackObject(
                        src.controller, (lambda g, _f=ca, _s=src, _a=a: _f(g, _s, _a)),
                        source=src, label=f"curse:{src.name}", kind="trigger"))
        self.resolve_stack()

    def _combat_declare_triggers(self, p: "Player", declared: list):
        """Disparos al declarar atacantes que necesitan la lista completa de
        atacantes: battle cry, mentor, melee, training, battalion, pack tactics."""
        if len(declared) >= 3:
            for a in declared:
                self._push_self_trigger(a, "battalion", "batallón")
        if sum(max(0, a.power) for a in declared) >= 6:
            for a in declared:
                self._push_self_trigger(a, "pack_tactics", "tácticas de manada")
        # battle cry: cada atacante con battle_cry da +1/+0 a CADA otro atacante.
        cries = sum(1 for a in declared if getattr(a.card, "battle_cry", False))
        if cries:
            for a in declared:
                boost = cries - (1 if getattr(a.card, "battle_cry", False) else 0)
                if boost:
                    a.temp_pt[0] += boost
            self.log(f"Grito de guerra: +{cries}/+0 al resto de atacantes")
        # myriad: por cada OTRO rival, una ficha copia girada y atacándolo; se
        # exilian al final del combate. Se agregan a `declared` (misma lista).
        for a in list(declared):
            if not (getattr(a.card, "myriad", False) or a.has("myriad")) or a.is_token and getattr(a, "_myriad", False):
                continue
            dfn = a.attacking if isinstance(a.attacking, Player) else a.attacking.controller
            for opp in self.opponents(p):
                if opp is dfn or opp.lost:
                    continue
                for _ in range(self.token_multiplier(p)):
                    tok = self.move_to_battlefield(copy.deepcopy(a.card), p, is_token=True)
                    if tok is None:
                        continue
                    tok._myriad = True
                    tok.tapped = True
                    tok.summoning_sick = False
                    tok.attacking = opp
                    declared.append(tok)
                    self.log(f"Miríada: copia de {a.name} ataca a {opp.name}")
        # melee: +1/+1 por cada jugador atacado este combate.
        opp_players = {(a.attacking if isinstance(a.attacking, Player)
                        else a.attacking.controller) for a in declared}
        nplayers = len(opp_players)
        for a in declared:
            if (getattr(a.card, "melee", False) or a.has("melee")) and nplayers:
                a.temp_pt[0] += nplayers
                a.temp_pt[1] += nplayers
                self.log(f"Melé: {a.name} recibe +{nplayers}/+{nplayers}")
        # mentor: pone un contador +1/+1 en otro atacante de menor poder.
        for a in declared:
            if not getattr(a.card, "mentor", False):
                continue
            cands = [o for o in declared if o is not a and o.power < a.power]
            if cands:
                tgt = max(cands, key=lambda o: o.power)
                self.add_counters(tgt, "+1/+1", 1)
                self.log(f"Mentor: {a.name} pone +1/+1 en {tgt.name}")
        # training: si ataca junto a una criatura de MAYOR poder, gana un +1/+1.
        for a in declared:
            if not getattr(a.card, "training", False):
                continue
            if any(o is not a and o.power > a.power for o in declared):
                self.add_counters(a, "+1/+1", 1)
                self.log(f"Entrenamiento: {a.name} recibe un contador +1/+1")
        # dethrone: al atacar al jugador con MÁS vida, un contador +1/+1.
        max_life = max((pl.life for pl in self.players if not pl.lost), default=0)
        for a in declared:
            if getattr(a.card, "dethrone", False) and isinstance(a.attacking, Player) \
                    and a.attacking.life >= max_life:
                self.add_counters(a, "+1/+1", 1)
                self.log(f"Destronar: {a.name} recibe un contador +1/+1")
        # annihilator N: el defensor sacrifica N permanentes al ser atacado.
        for a in declared:
            n = getattr(a.card, "annihilator", 0)
            if not n:
                continue
            defn = a.attacking if isinstance(a.attacking, Player) else a.attacking.controller
            victims = self._sacrifice_candidates(defn, "permanent", n)
            for v in victims:
                self.to_graveyard(v, "aniquilador")
            if victims:
                self.log(f"Aniquilador {n}: {defn.name} sacrifica "
                         f"{len(victims)} permanente(s)")
                self.sba()

    def _apply_block_pairs(self, incoming: list, pairs: list):
        """pairs: [(atacante, bloqueador), ...] ya como Permanent."""
        if getattr(self, "no_block_turn", False):     # "las criaturas no pueden bloquear"
            return
        # Archangel of Tithes atacando: cada bloqueador cuesta {1} a su controlador
        _tithe = any(getattr(a.card, "tithes_block", False) and not a.abilities_off() for a in incoming)
        _tpaid = set()
        _bcap = min((getattr(pm.card, "max_blockers_global", 0) for pl in self.players for pm in pl.battlefield
                     if getattr(pm.card, "max_blockers_global", 0) and not pm.abilities_off()), default=0)
        for attacker, blocker in pairs:
            if attacker not in incoming:
                continue
            if blocker.tapped or not blocker.is_creature() or blocker.attacking:
                continue
            if _bcap and not blocker.blocking and sum(1 for pl in self.players for pm in pl.battlefield
                                                      if pm.blocking) >= _bcap:
                continue                 # "no more than one creature can block each combat"
            if getattr(blocker, "_no_block_turn", None) == self.turn or getattr(blocker, "_pacify_by", None) is not None:
                continue                 # "can't block this turn" (Stoneshock Giant)
            if getattr(self, "_sector_block_turn", None) == self.turn and \
                    self.sector_of(attacker) != self.sector_of(blocker):
                continue                 # Space Beleren +1: solo bloquea alguien del mismo sector
            if len(blocker.blocking) >= 1 + self.extra_blocks_of(blocker):
                continue                 # ya bloquea todo lo que puede
            if blocker.cant_block:              # "can't block" (propia o este turno)
                continue
            _bc = blocker.controller.__dict__.get("_block_cap")
            if _bc and _bc[0] == self.turn and _bc[2] == getattr(self, "_combat_seq", 0) and not blocker.blocking and sum(
                    1 for x in blocker.controller.battlefield if x.blocking) >= _bc[1]:
                continue                 # "can't block with more than one creature this combat" (Mirri)
            # evasión: un atacante con volar solo puede bloquearse con volar o alcance
            if attacker.has("flying") and not (blocker.has("flying") or blocker.has("reach") or (
                    getattr(blocker.card, "reach_vs", None) and attacker.has_subtype(blocker.card.reach_vs))):
                continue
            if not self._can_block_evasion(attacker, blocker):
                continue
            mb = self.max_blockers_of(attacker)
            if mb is not None and len(attacker.blocked_by) >= mb:
                continue                 # "can't be blocked by more than N creatures"
            if _tithe and id(blocker) not in _tpaid and not blocker.blocking:
                if not blocker.controller.pay(Cost(1, ())):
                    self.log(f"{blocker.controller.name} no puede pagar {{1}} para bloquear con {blocker.name}")
                    continue
                _tpaid.add(id(blocker))
                self.log(f"{blocker.controller.name} paga {{1}} para bloquear con {blocker.name} (Archangel of Tithes)")
            attacker.blocked_by.append(blocker)
            blocker.blocking.append(attacker)

    def _bushido(self, perm) -> int:
        """Bushido N (fijo) o dinámico (Fumiko: N = criaturas atacando)."""
        if perm.abilities_off():
            return 0
        if getattr(perm.card, "bushido_dyn", None) == "attackers":
            return sum(1 for pl in self.players for x in pl.battlefield if x.attacking is not None)
        return getattr(perm.card, "bushido", 0) or 0

    def can_block_pair(self, attacker, blocker) -> bool:
        """¿`blocker` puede bloquear a `attacker`? (vuelo/alcance, imbloqueable,
        evasiones, protección, sectores de Space Beleren)."""
        if not blocker.can_block_now() or attacker.has("unblockable"):
            return False
        if attacker.has("flying") and not (blocker.has("flying") or blocker.has("reach")):
            return False
        return self._can_block_evasion(attacker, blocker)

    def _can_block_evasion(self, attacker, blocker) -> bool:
        """Reglas de evasión no-vuelo: fear, intimidate, shadow, horsemanship, skulk."""
        if prot_matches(attacker.protections(), blocker):
            return False             # protección (DEBT: bloqueo)
        _bf = blocker.__dict__.get("block_forbid_self")
        if _bf is not None and _bf(self, blocker, attacker):
            return False             # "can't block creatures you control" (puesta sobre el bloqueador)
        if getattr(self, "_sector_block_turn", None) == self.turn and \
                self.sector_of(attacker) != self.sector_of(blocker):
            return False             # Space Beleren +1: solo la bloquea alguien de su mismo sector
        if getattr(attacker, "_evade_haste_turn", None) == self.turn and not blocker.has("haste"):
            return False             # Gingerbrute: solo la bloquean criaturas con prisa
        b_art = "artifact" in blocker.card.types
        if getattr(attacker.card, "unblock_most_cr", False) and not attacker.abilities_off():
            _dc = sum(1 for x in blocker.controller.battlefield if x.is_creature())
            if all(_dc >= sum(1 for x in pl.battlefield if x.is_creature())
                   for pl in self.players if not pl.lost):
                return False         # Hooded Horror: el defensor tiene más criaturas (o empata)
        _equ = [x.card.eq_unblock_pow_le for x in attacker.controller.battlefield
                if getattr(x.card, "eq_unblock_pow_le", None) is not None and getattr(x, "enchanting", None) is attacker]
        if _equ and blocker.power <= max(_equ):
            return False             # Wrecking Ball Arm: no la bloquean las de fuerza 2 o menos
        if attacker.power <= 2 and not (blocker.has("flying") or blocker.has("reach")) and any(
                getattr(pm.card, "sidar", False) and not pm.abilities_off()
                for pm in attacker.controller.battlefield):
            return False             # Sidar Kondo: las de fuerza 2 o menos no las bloquean sin vuelo/alcance
        if attacker.has("shadow") and not blocker.has("shadow") and not getattr(blocker.card, "block_shadow", False):
            return False
        if blocker.has("shadow") and not attacker.has("shadow"):
            return False   # las de sombra solo bloquean a las de sombra
        if attacker.has("horsemanship") and not blocker.has("horsemanship"):
            return False
        if attacker.has("fear") and not (b_art or (B in blocker.card.identity())):
            return False
        if attacker.has("intimidate") and not (
                b_art or (attacker.card.identity() & blocker.card.identity())):
            return False
        if attacker.has("skulk") and blocker.power > attacker.power:
            return False
        if getattr(attacker.card, "unblock_by_walls", False) and blocker.has_subtype("wall"):
            return False
        if getattr(attacker, "_ring_bearer", False) and blocker.power > attacker.power:
            return False             # portador del Anillo: no la bloquean las de más fuerza
        if any(getattr(pm.card, "lambholt", False) and blocker.power < pm.power
               for pm in attacker.controller.battlefield):
            return False             # Champion of Lambholt
        if any((n := getattr(pm.card, "global_unblock_small", None)) is not None
               and (attacker.power <= n or attacker.toughness <= n)
               for pm in attacker.controller.battlefield):
            return False             # Tetsuko Umezawa
        ue = getattr(attacker.card, "unblock_except", None)
        if ue and not any(blocker.has(k) for k in ue):
            return False             # "can't be blocked except by creatures with flying"
        _up = getattr(attacker.card, "unblock_except_pred", None)
        if _up is not None and not attacker.abilities_off() and not _up(blocker):
            return False             # "except by artifact creatures and/or white creatures"
        _un = getattr(attacker.card, "unblock_by_pred", None)
        if _un is not None and not attacker.abilities_off() and _un(blocker):
            return False             # "can't be blocked by creatures with toughness 3 or greater"
        for _src in attacker.controller.battlefield:     # otorgadas: "Fish you control can't be blocked by Humans"
            _gb = getattr(_src.card, "grant_block_ban", None)
            if _gb is not None and not _src.abilities_off() and _gb(_src, attacker, blocker):
                return False
        uk = getattr(attacker.card, "unblock_by_kind", None)
        if uk:
            _kind, _v = uk
            if _kind == "color":
                _pips = set()
                for _pp in (getattr(blocker.card.cost, "pips", None) or ()):
                    _pips |= set(str(_pp).upper())
                if _v & _pips:
                    return False     # "can't be blocked by white creatures"
            elif _kind == "type" and _v in blocker.card.types:
                return False         # "can't be blocked by artifact creatures"
        if getattr(attacker.card, "unblock_by_flying", False) and blocker.has("flying"):
            return False             # "can't be blocked by creatures with flying"
        if getattr(attacker.card, "unblock_power_gt_self", False) and blocker.power > attacker.power:
            return False             # "can't be blocked by creatures with greater power"
        _ck = getattr(blocker.card, "cant_block_kind", None)
        if _ck:
            _cw = {"white": "W", "blue": "U", "black": "B", "red": "R", "green": "G"}
            if (_ck == "artifact" and "artifact" in attacker.card.types) or (
                    _ck in _cw and _cw[_ck] in {x for pp in (getattr(attacker.card.cost, "pips", None) or ())
                                                 for x in str(pp).upper()}):
                return False
        if getattr(blocker.card, "block_only_flying", False) and not attacker.has("flying"):
            return False
        _ues = getattr(attacker.card, "unblock_except_sub", None)
        if _ues and not blocker.has_subtype(_ues):
            return False             # "can't be blocked except by Walls/Rogues"
        _uec = getattr(attacker.card, "unblock_except_color", None)
        if _uec and _uec not in {x for pp in (getattr(blocker.card.cost, "pips", None) or ()) for x in str(pp).upper()}:
            return False
        if getattr(attacker.card, "unblock_by_tokens", False) and blocker.is_token:
            return False
        _bl = getattr(blocker.card, "cant_block_pow_le", None)
        if _bl is not None and attacker.power <= _bl:
            return False             # "can't block creatures with power N or less"
        _bg = getattr(blocker.card, "cant_block_pow_ge", None)
        if _bg is not None and attacker.power >= _bg:
            return False
        if getattr(attacker.card, "unblock_alone", False) and sum(
                1 for x in attacker.controller.battlefield if x.attacking is not None) == 1:
            return False             # "can't be blocked as long as it's attacking alone"
        _ue = getattr(attacker, "_unblock_except", None)    # Rikku: "can't be blocked by creatures your opponents control"
        if _ue is not None and _ue[0] == self.turn and blocker.controller is not _ue[1]:
            return False
        ub = getattr(attacker.card, "unblock_power_le", None)
        if ub is not None and blocker.power <= ub:
            return False             # "can't be blocked by creatures with power N or less"
        if getattr(attacker.card, "unblock_power_lt_self", False) and blocker.power < attacker.power:
            return False             # "creatures with power less than this creature's can't block it"
        if getattr(attacker.card, "unblock_power_ge", None) is not None \
                and blocker.power >= attacker.card.unblock_power_ge:
            return False             # "can't be blocked by creatures with power N or greater"
        # landwalk: si el DEFENSOR controla una tierra de ese tipo, no se bloquea
        dfn = blocker.controller
        lands = [pm for pm in dfn.battlefield if pm.card.is_land()]
        _woff = {w for pl in self.players for pm in pl.battlefield for w in (getattr(pm.card, "walk_off", None) or ())}
        for kw, sub in _LANDWALK.items():
            if kw in _woff:
                continue                 # Quagmire / Great Wall: se bloquea como si no tuviera landwalk
            if attacker.has(kw) and any(pm.has_subtype(sub) or pm.name.lower() == sub
                                        for pm in lands):
                return False
        if attacker.has("nonbasic_landwalk") and any(
                "basic" not in pm.card.supertypes for pm in lands):
            return False
        if attacker.has("legendary_landwalk") and any(
                "legendary" in pm.card.supertypes for pm in lands):
            return False
        # restricciones de bloqueo OTORGADAS por un permanente ("creatures you control can't be
        # blocked except by legendary creatures", "Slivers can't be blocked except by Slivers"):
        # card.block_rule(fuente, atacante, bloqueador) -> False si no puede bloquear
        for _src in self.all_permanents():
            _br = getattr(_src.card, "block_rule", None)
            if _br is not None and not _src.abilities_off() and not _br(_src, attacker, blocker):
                return False
        return True

    def _ai_block(self, defender: "Player", declared: list):
        """Deja que la política de `defender` bloquee a sus atacantes."""
        incoming = [a for a in declared if self._def_player(a) is defender]
        if not incoming:
            return
        _bch = self.combat_chooser("block", defender)   # "you choose which creatures block" (Odric)
        if _bch is not None:
            self._apply_block_pairs(incoming, _bch(self, defender, incoming))
            return
        if not defender.policy:
            return
        pairs = defender.policy.declare_blockers(self, defender, incoming)
        self._apply_block_pairs(incoming, pairs)

    def _combat_block_triggers(self, declared: list):
        """Disparos/estáticas que dependen de los bloqueadores ya asignados:
        afflict, flanking, rampage, bushido, y los 'whenever ~ blocks / becomes
        blocked' de cada criatura."""
        for a in declared:
            if a.blocked_by and getattr(a, "_ring_bearer", False) and \
                    getattr(a.controller, "ring_level", 0) >= 3:
                for b in list(a.blocked_by):
                    self.delayed_end.append(lambda g, _b=b: g.to_graveyard(_b, "sacrificio (Anillo)")
                                            if _b in _b.controller.battlefield else None)
            if a.blocked_by:
                self._push_self_trigger(a, "becomes_blocked", "es bloqueada",
                                        subject=a.blocked_by[0])
                for _w in a.controller.battlefield:      # "whenever a creature you control becomes blocked"
                    if "your_cr_blocked" in (_w.card.triggers or {}):
                        self._push_self_trigger(_w, "your_cr_blocked", "tu criatura es bloqueada", subject=a)
                if "blocked_by_each" in (a.card.triggers or {}):
                    for b in a.blocked_by:
                        self._push_self_trigger(a, "blocked_by_each", "es bloqueada", subject=b)
                for b in a.blocked_by:
                    self._push_self_trigger(b, "blocks", "bloquea", subject=a)
                    if self._x_listen("any_blocks"):
                        self.emit("any_blocks", perm=b, attacker=a)   # "whenever a creature blocks"
            elif a.attacking is not None:
                # "whenever ~ attacks and isn't blocked, …"
                self._push_self_trigger(a, "unblocked", "no es bloqueada", defender=a.attacking)
                # "whenever a <tipo> you control attacks and isn't blocked, …"
                for src in a.controller.battlefield:
                    ucb = (src.card.triggers or {}).get("unblocked_other")
                    if ucb and not src.abilities_off():
                        self.stack.append(StackObject(
                            src.controller, (lambda g, _cb=ucb, _s=src, _a=a: g._run_trigger(
                                _cb, _s, {"defender": _a.attacking, "subject": _a})),
                            source=src, label=f"unblocked:{src.name}", kind="trigger", perm=src))
        if self.stack:
            self.resolve_stack()
        for a in declared:
            blockers = list(a.blocked_by)
            if not blockers:
                continue
            # afflict N: al ser bloqueada, el defensor pierde N vida.
            n = getattr(a.card, "afflict", 0)
            if n:
                defn = (a.attacking if isinstance(a.attacking, Player)
                        else a.attacking.controller)
                defn.life -= n
                self.log(f"Aflicción {n}: {defn.name} pierde {n} vida")
            # flanking: cada bloqueador SIN flanking recibe -1/-1 hasta fin de turno.
            if a.has("flanking"):
                for b in blockers:
                    if not b.has("flanking"):
                        b.temp_pt[0] -= 1
                        b.temp_pt[1] -= 1
                self.log(f"Flanqueo: los bloqueadores de {a.name} reciben -1/-1")
            # rampage N: +N/+N por cada bloqueador MÁS ALLÁ del primero.
            r = getattr(a.card, "rampage", 0)
            if r and len(blockers) > 1:
                bonus = r * (len(blockers) - 1)
                a.temp_pt[0] += bonus
                a.temp_pt[1] += bonus
                self.log(f"Arrasar {r}: {a.name} recibe +{bonus}/+{bonus}")
            # bushido N: al ser bloqueada, +N/+N hasta fin de turno.
            bu = self._bushido(a)
            if bu:
                a.temp_pt[0] += bu
                a.temp_pt[1] += bu
                self.log(f"Bushido {bu}: {a.name} recibe +{bu}/+{bu}")
        # bushido también aplica al BLOQUEADOR que bloquea (una vez por combate).
        seen = set()
        for a in declared:
            for b in a.blocked_by:
                bu = self._bushido(b)
                if bu and id(b) not in seen:
                    seen.add(id(b))
                    b.temp_pt[0] += bu
                    b.temp_pt[1] += bu
                    self.log(f"Bushido {bu}: {b.name} recibe +{bu}/+{bu}")
        self.sba()

    def _finish_combat(self, declared: list, stop_before_eoc: bool = False,
                       stop_after_first_strike: bool = False):
        """Valida amenaza, aplica daño (primer golpe + normal) y limpia.
        `stop_after_first_strike` / `stop_before_eoc`: se detiene tras el paso de daño
        de primer golpe o antes del paso de fin de combate (la capa interactiva
        pregunta/abre una ventana ahí y sigue con `_regular_damage_step` /
        `_end_combat_step`)."""
        self._blocks_done = True             # ya se declararon los bloqueadores
        self._coveted_check(declared)
        for a in declared:
            mn = getattr(a.card, "min_blockers", 0)
            if mn and 0 < len(a.blocked_by) < mn:
                for b in a.blocked_by:
                    b.blocking.remove(a)
                a.blocked_by = []
            if getattr(a.card, "block_all_required", False) and a.blocked_by and not a.abilities_off():
                _dp = self._def_player(a)        # "can't be blocked unless all creatures defending player
                if _dp is not None and any(c not in a.blocked_by for c in _dp.creatures()):   # controls block it"
                    for b in a.blocked_by:
                        b.blocking.remove(a)
                    a.blocked_by = []
            if a.has("menace") and 0 < len(a.blocked_by) < 2:
                for b in a.blocked_by:
                    b.blocking.remove(a)
                a.blocked_by = []
            if a.has("unblockable") and a.blocked_by:   # "no puede ser bloqueada"
                for b in a.blocked_by:
                    b.blocking.remove(a)
                a.blocked_by = []
        self._after_blocks(declared)
        self._combat_block_triggers(declared)
        self._combat_damage(declared, first_strike=True)
        self.sba()
        if stop_after_first_strike:
            return
        self._regular_damage_step(declared, stop_before_eoc)

    def _regular_damage_step(self, declared: list, stop_before_eoc: bool = False):
        """Paso de daño normal (y luego el fin de combate) de `_finish_combat`."""
        self._combat_damage(declared, first_strike=False)
        self.sba()
        if stop_before_eoc:
            return
        self._end_combat_step(declared)

    def assign_as_unblocked(self, attacker, blockers, first_strike=False) -> bool:
        """"You may have it assign its combat damage as though it weren't blocked":
        decide su controlador en CADA paso de daño en que la criatura hace daño (doble
        golpe: dos decisiones). La elección del humano llega en `_unblk_pick` =
        {(combate, paso): sí/no}; si no, decide la política (bots)."""
        picks = attacker.__dict__.get("_unblk_pick") or {}
        key = (getattr(self, "_combat_seq", 0), "first" if first_strike else "regular")
        if key in picks:
            return bool(picks[key])
        pol = attacker.controller.policy
        fn = getattr(pol, "assign_as_unblocked", None)
        return True if fn is None else bool(fn(self, attacker.controller, attacker, blockers))

    def _end_combat_step(self, declared: list):
        """Paso de fin de combate (segunda mitad de `_finish_combat`)."""
        # paso de fin de combate: efectos retrasados "at end of combat" (fn(game)) y
        # disparos "at end of combat [on your turn]" (evento end_combat)
        _eoc = getattr(self, "end_combat_fx", None)
        if _eoc:
            self.end_combat_fx = []
            for _f in _eoc:
                self._run_fx("end of combat", lambda _f=_f: _f(self))
        if self.stack:
            self.resolve_stack()
            self.sba()
        _eoc_att = [a for a in declared if a.attacking is not None and a in a.controller.battlefield]
        if declared:
            # paso de fin de combate: las criaturas SIGUEN atacando hasta que termina
            # (regla 511.3), así que los disparos "at end of combat" las ven atacando
            self._eoc_step = True                # paso de fin de combate ("activate only during …")
            try:
                self.emit("end_combat", active=self.ap(), attackers=_eoc_att, player=declared[0].controller)
                self.resolve_stack()
            finally:
                self._eoc_step = False
        for a in declared:
            a.attacking = None
            for b in a.blocked_by:
                if a in b.blocking:
                    b.blocking.remove(a)
            a.blocked_by = []
            if getattr(a, "_myriad", False) and a in a.controller.battlefield and not any(
                    getattr(x.card, "protect_tokens_from_triggers", False) and not x.abilities_off()
                    for x in a.controller.battlefield):
                a.controller.battlefield.remove(a)     # myriad: exiliar al fin del combate
                self.log(f"Miríada: la copia de {a.name} se exilia")
        for _fn in self.__dict__.pop("end_of_combat_fx", None) or ():
            _fn(self)                                  # efectos "until end of combat"
        self._combat_on = False
        self._blocks_done = False
        self._combat_done_turn = self.turn
        for _fn in self.__dict__.pop("_end_combat_fx", None) or ():   # "until end of combat"
            _fn(self)
        # "at end of combat, …": disparos retrasados (decayed, Mirror Match, Phantom Steed)
        _deoc = self.__dict__.get("delayed_eoc")
        while _deoc:
            _f = _deoc.pop(0)
            self._run_fx("fin del combate", lambda _ff=_f: _ff(self))

    def _resolve_combat(self, p: "Player", attackers: list):
        """Aplica los atacantes declarados (por la política o por un humano):
        dispara 'attacks', deja bloquear a los rivales y resuelve el daño."""
        declared = self._declare_attackers(p, attackers)
        if not declared:
            return
        for defender in self.opponents(p):
            self._ai_block(defender, declared)
        self._finish_combat(declared)

    def _combat_damage(self, attackers: list, first_strike: bool):
        """first_strike=True: solo first_strike y double_strike.
        first_strike=False: el resto, mas la segunda mitad del double_strike."""
        self._dmg_step = getattr(self, "_dmg_step", 0) + 1
        self._cdmg_log = None
        if getattr(self, "fog_turn", False):     # Fog: se previene el daño de combate
            return
        self._cdmg_log = []
        def deals_now(perm):
            if first_strike:
                return perm.has("first_strike") or perm.has("double_strike")
            # dano normal: todos menos los que SOLO tienen first_strike
            return not (perm.has("first_strike") and not perm.has("double_strike"))

        def alive(pm):
            return pm in pm.controller.battlefield

        # atacantes
        for a in attackers:
            if a.attacking is None or not deals_now(a) or not alive(a):
                continue
            blockers = [b for b in a.blocked_by if alive(b)]
            if not blockers:
                # sin bloquear pega directo; si fue bloqueado pero el bloqueador
                # murió (p. ej. en el primer golpe), no pasa daño salvo arrolladora
                if not a.blocked_by or a.has("trample") or (
                        (getattr(a.card, "unblocked_damage", False) or a.has("assign_unblocked"))
                        and self.assign_as_unblocked(a, [], first_strike)):
                    self.deal_damage(a, a.attacking, self.combat_power(a), combat=True)
                continue
            if (getattr(a.card, "unblocked_damage", False) or a.has("assign_unblocked")) \
                    and self.assign_as_unblocked(a, blockers, first_strike):
                self.deal_damage(a, a.attacking, self.combat_power(a), combat=True)
                continue                 # Thorn Elemental: asigna como si no la bloquearan
            dt = a.has("deathtouch")
            remaining = self.combat_power(a)
            for b in blockers:
                if remaining <= 0:
                    break
                lethal = 1 if dt else max(1, b.toughness - b.damage)   # deathtouch: 1 basta
                assign = min(remaining, lethal)
                self.deal_damage(a, b, assign, combat=True)
                remaining -= assign
            if remaining > 0 and a.has("trample"):
                self.deal_damage(a, a.attacking, remaining, combat=True)

        # bloqueadores devuelven dano al atacante (si siguen vivos)
        for a in attackers:
            if not alive(a):
                continue
            for b in list(a.blocked_by):
                if deals_now(b) and alive(b):
                    self.deal_damage(b, a, self.combat_power(b), combat=True)
        # resumen del paso de daño: "whenever one or more <X> deal combat damage to a player"
        _log, self._cdmg_log = (getattr(self, "_cdmg_log", None) or []), None
        if _log:
            self.emit("combat_damage_done", hits=list(_log))

    # -- turno ------------------------------------------------------------ #
    def _opening_leylines(self):
        """'If this card is in your opening hand, you may begin the game with it on
        the battlefield' (Leylines): una vez, antes del primer turno."""
        if getattr(self, "_leylines_done", False):
            return
        self._leylines_done = True
        for pl in self.players:
            for c in [c for c in pl.hand if getattr(c, "leyline", False)]:
                pl.hand.remove(c)
                self.move_to_battlefield(c, pl)
                self.log(f"{pl.name} empieza con {c.name} en el campo")
            for c in pl.hand:            # Chancellors / Providence: revelar de la mano inicial
                orv = getattr(c, "opening_reveal", None)
                if orv:
                    self._opening_fx = getattr(self, "_opening_fx", None) or []
                    self._opening_fx.append((pl, orv))
                    self.log(f"{pl.name} revela {c.name} de su mano inicial")

    def begin_turn(self, p: "Player"):
        """UNTAP + UPKEEP + DRAW + SBA. Compartido por el turno de la política
        (run_turn) y por el turno manual de un humano (interactive)."""
        self._opening_leylines()
        # foto de las bibliotecas: "cards put into a graveyard from a library this turn" (Coram)
        self._lib_snap = {id(c) for _pl in self.players for c in _pl.library}
        if getattr(p, "_att_debuff", None):
            p._att_debuff = None              # "until your next turn"
        if getattr(self, "_opening_fx", None):
            for ent in list(self._opening_fx):
                pl, (scope, eff) = ent
                if (scope == "all" or pl is p) and not pl.lost:
                    self._opening_fx.remove(ent)
                    eff(self, pl)
        self.turns_played += 1
        p.turns_taken = getattr(p, "turns_taken", 0) + 1     # "your first, second, or third turns"
        for _pl in self.players:                 # "attacks that player each combat if able" (Silver Surfer)
            for _pm in _pl.battlefield:
                _mt = getattr(_pm, "_must_attack_target", None)
                if _mt and callable(_mt[0]) and _mt[0](self) and _pl is p:
                    _pm.must_attack = True
        p._own_turns = getattr(p, "_own_turns", 0) + 1     # "until the end of your next turn"
        # encabezado de turno: separa visualmente los turnos en el registro
        self.log(f"‹turno› {p.name}")
        for _pl in self.players:                 # "until your next turn": se termina al empezar el turno de quien lo hizo
            for _pm in _pl.battlefield:
                if getattr(_pm, "_pacify_by", None) is p:
                    _pm._pacify_by = None
                if getattr(_pm, "_until_next", None) is p:
                    _rv = getattr(_pm, "_until_next_revert", None)
                    _pm._until_next = None
                    if _rv:
                        _pm._until_next_revert = None
                        _rv(self, _pm)
        self._expire_temp("next_turn", p)
        for _fn in p.__dict__.pop("_at_turn_start", None) or ():
            _fn(self)                            # efectos "until your next turn" (genérico)
        p.__dict__.pop("_flash_grant", None)
        p.__dict__.pop("_enter_counter_until", None)
        p.__dict__.pop("_attack_life_tax", None)
        if getattr(self, "_attack_dir", None) and self._attack_dir[1] is p:
            self._attack_dir = None
        if p.__dict__.pop("_force_attack_next", None):          # Rowan Kenrith +2
            for _pm in p.battlefield:
                if _pm.is_creature():
                    _pm.must_attack = True
        for _pm in p.battlefield:                                # Nahiri +1: "attacks each combat"
            if getattr(_pm, "_must_attack_until", None) is not None:
                _pm.must_attack = True
        # UNTAP (antes: phasing — lo que estaba fuera de fase entra, y lo que
        # tiene phasing sale)
        self._phase_step(p)
        for _q in self.players:                  # Seedborn Muse: enderezar en el turno de otro
            if _q is not p and not _q.lost and any(getattr(pm.card, "seedborn", False) for pm in _q.battlefield):
                for pm in _q.battlefield:
                    if not pm.aura_flag("aura_no_untap") and not getattr(pm.card, "no_untap_self", False):
                        pm.tapped = False
            elif _q is not p and not _q.lost:    # "untap this creature during each other player's untap step"
                for pm in _q.battlefield:
                    if getattr(pm.card, "untap_others_turn", False) and not pm.aura_flag("aura_no_untap"):
                        pm.tapped = False
                if any(getattr(x.card, "untap_artifacts_others", False) and not x.abilities_off() for x in _q.battlefield):
                    for pm in _q.battlefield:      # Unwinding Clock: sus artefactos se enderezan en cada turno
                        if "artifact" in pm.card.types and not pm.aura_flag("aura_no_untap"):
                            pm.tapped = False
                if any(getattr(x.card, "drumbellower", False) and not x.abilities_off() for x in _q.battlefield):
                    for pm in _q.battlefield:      # Drumbellower: sus criaturas se enderezan en cada turno
                        if pm.is_creature() and not pm.aura_flag("aura_no_untap"):
                            pm.tapped = False
        _gnu = {getattr(pm.card, "global_no_untap", None) for pl in self.players for pm in pl.battlefield
                if getattr(pm.card, "global_no_untap", None) and not pm.abilities_off()}

        def _g_nountap(pm):
            for k in _gnu:
                if k.startswith("pow") and k[3:].isdigit():
                    if pm.is_creature() and pm.power >= int(k[3:]):
                        return True
                    continue
                if (k == "lands" and pm.card.is_land()) or (k == "creatures" and pm.is_creature()) or \
                        (k == "artifacts" and "artifact" in pm.card.types) or \
                        (k not in ("lands", "creatures", "artifacts") and pm.has_subtype(k.rstrip("s") if k != "plains" else k)):
                    return True
            return False
        _skip_u = p.__dict__.get("_skip_untap", 0) > 0     # "skips their next untap step" (Brine Elemental)
        self._in_untap_step = p              # "becomes untapped during your untap step"
        if _skip_u:
            p._skip_untap -= 1
            self.log(f"{p.name} salta su paso de enderezar")
        for perm in p.battlefield:
            _nuc = getattr(perm.card, "no_untap_if_counter", None)
            if _skip_u:
                pass
            elif perm.aura_flag("aura_no_untap") or getattr(perm.card, "no_untap_self", False) or (
                    _nuc and perm.counters.get(_nuc, 0) > 0) or (_gnu and _g_nountap(perm)) or (
                    getattr(perm, "_untap_locks", None) and self.untap_locked(perm)):
                pass                         # "doesn't untap during its controller's untap step"
            elif perm.tapped and perm.counters.get("stun", 0) > 0:
                if not self.stun_locked(perm):
                    perm.counters["stun"] -= 1   # contador de aturdimiento: se quita en vez de enderezar
            elif getattr(perm, "frozen", False):
                perm.frozen = False          # "no se endereza en su próximo enderezar": salta uno
            elif getattr(perm, "exerted", False):
                perm.exerted = False         # exert: no se endereza esta vez
            else:
                perm.tapped = False
            perm.summoning_sick = False
            perm.damage = 0
            perm.activated_this_turn = False
        p.lands_played = 0
        p.draws_this_turn = 0
        self._in_untap_step = None           # (el disparo "untapped" lo encola el setter de tapped)
        # día/noche: la regla mira los hechizos del turno ANTERIOR, así que se
        # evalúa antes de reiniciar el contador de hechizos.
        self._update_day_night(p)
        # werewolves: "si no se lanzaron hechizos el turno anterior" / "si un jugador
        # lanzó dos o más hechizos el turno anterior"
        self.spells_last_turn = getattr(self, "spells_this_turn", 0)
        self.max_player_spells_last_turn = max(
            (getattr(pl, "spells_cast_turn", 0) for pl in self.players), default=0)
        self.spells_this_turn = 0    # para storm (hechizos lanzados este turno)
        # "este turno" para palabras de habilidad (raid, spectacle, surge…)
        for pl in self.players:
            pl.spells_cast_turn = 0
        self._life_start = {id(pl): pl.life for pl in self.players}
        self.damaged_players = set() # para bloodthirst (rivales dañados este turno)
        self.extra_combats = 0       # fases de combate adicionales se agotan por turno
        self.empty_mana_pools()      # 500.4: el maná flotante no pasa de un paso a otro
        for pl in self.players:      # los escudos de prevención se agotan por turno
            pl.prevent = 0
            pl.prevent_all = False
        self.fog_turn = False        # "prevenir daño de combate este turno" se agota
        self.no_prevention_turn = False   # "el daño no se puede prevenir" se agota
        self.no_block_turn = False        # "las criaturas no pueden bloquear" se agota

        # UPKEEP
        # Pactos: pagar o perder la partida
        for due in [d for d in self.pact_due if d[0] is p]:
            self.pact_due.remove(due)
            if p.can_pay(due[1]):
                p.pay(due[1])
                self.log(f"{p.name} paga el pacto")
            else:
                p.lost = True
                self.log(f"{p.name} no puede pagar el pacto y pierde la partida")
        if p.lost:
            return
        self._tick_suspended(p)          # quita contadores de tiempo (suspend)
        self._tick_rebound(p)            # rebound: relanzar gratis desde el exilio
        for owner, card in list(self.epic):          # épico: copia en tu mantenimiento
            if owner is p and card.on_cast_resolve is not None:
                self.log(f"{p.name} copia {card.name} (épico)")
                card.on_cast_resolve(self, p, self._auto_targets(p, card) or [])
        for owner, card in list(self.paradigm):      # paradigma: copia gratis
            if owner is p and card.on_cast_resolve is not None and card in p.exile:
                self.log(f"{p.name} lanza una copia de {card.name} (paradigma)")
                card.on_cast_resolve(self, p, self._auto_targets(p, card) or [])
        self._forecast(p)
        if getattr(p, "initiative", False):
            self.venture(p, undercity=True)  # la iniciativa: Undercity en tu mantenimiento
        for pl in self.players:          # detain: termina al empezar el turno de quien detuvo
            for pm in pl.battlefield:
                if getattr(pm, "_detained_by", None) is p:
                    pm._detained_by = None
        self._tick_upkeep_counters(p)    # fading / vanishing / cumulative upkeep
        p.__dict__.pop("_no_cast_lock", None)   # "until your next turn"
        self.emit("upkeep", player=p)
        # "at the beginning of EACH player's upkeep": sin alcance (dispara para todos)
        self.emit("each_upkeep", active=p)
        self.resolve_stack()
        # ventana de mantenimiento para "activate only during your upkeep" (bots)
        if p is not getattr(self, "interactive_human", None) and any(
                ab.get("upkeep_only") for pm in p.battlefield for ab in (pm.card.activated_abilities or ())):
            self._upkeep_of = p
            try:
                for pm in list(p.battlefield):
                    for j, ab in enumerate(pm.card.activated_abilities or ()):
                        if not ab.get("upkeep_only") or pm not in p.battlefield:
                            continue
                        if ab.get("sacrifice_self") and pm.is_creature() and pm.power >= 3:
                            continue
                        if ab.get("cost") is not None and not p.can_pay(ab["cost"]):
                            continue
                        if self.activate_ability(pm, j):
                            self.resolve_stack()
                            break
            finally:
                self._upkeep_of = None

        self.empty_mana_pools()          # fin del mantenimiento
        # DRAW (el jugador inicial no roba en el turno 1)
        if not (self.turn == 1 and self.active_index == 0) and not any(
                getattr(pm.card, "skip_draw", False) for pm in p.battlefield):
            extra = sum(1 for pl in self.players for pm in pl.battlefield
                        if getattr(pm.card, "each_draw_extra", False) and not pm.abilities_off()
                        and not (pm.tapped and getattr(pm.card, "each_draw_untapped", False)))
            # "at the beginning of <X>'s draw step, that player draws an additional card"
            extra += sum(pm.card.draw_step_extra(self, pm, p) for pl in self.players for pm in pl.battlefield
                         if getattr(pm.card, "draw_step_extra", None) is not None and not pm.abilities_off())
            self._draw_step_of = p               # "except the first one they draw in each of their draw steps"
            p._dstep_drew = False
            try:
                p.draw(1 + extra, self)
            finally:
                self._draw_step_of = None
            self.resolve_stack()
        self.sba()
        self.empty_mana_pools()          # fin del paso de robo
        # comienzo de la PRIMERA fase principal ("at the beginning of your first main phase")
        rad = getattr(p, "rad", 0)
        if rad > 0:                      # contadores rad: muele N; por cada no-tierra, -1 vida y -1 rad
            top = p.library[-rad:][::-1] if p.library else []
            for c in top:
                p.library.remove(c)
                p.graveyard.append(c)
                if not c.is_land():
                    if any(getattr(pm.card, "rad_gain", False) and not pm.abilities_off() for pm in p.battlefield):
                        self.gain_life(p, 1)     # "you gain life rather than lose life from radiation"
                    else:
                        p.life -= 1
                    p.rad -= 1
            if top:
                self.log(f"{p.name} muele {len(top)} por rad (quedan {p.rad})")
                self.note_milled(p, top)
        self.emit("main1", player=p)
        self.emit("each_main1", active=p)      # "at the beginning of each player's first main phase"
        self.resolve_stack()

    _MANA_ES = {"W": "blanco", "U": "azul", "B": "negro", "R": "rojo", "G": "verde", "C": "incoloro"}

    def add_mana_any(self, player, n, allowed="WUBRG", one_color=False, only=None, keep_eot=False, src=""):
        """'Add N mana of any (one) color' / 'in any combination of colors' a la reserva.
        Bot: Player.choose_mana_colors. Humano: en su turno elige ya (pending_choice
        "mana": todo de un color, de a uno, o lo sugerido); en el turno de un bot (solo
        agrega maná respondiendo) el maná queda "de cualquier color" y su color se fija
        al gastarlo (add_mana_wild), así no se pierde esperando la decisión."""
        n = max(0, int(n or 0))
        allowed = "".join(c for c in allowed if c in self._MANA_ES) or "C"
        if n <= 0 or player is None:
            return

        def put(cols):
            txt = player.add_mana(list(cols), self, only=only, keep_eot=keep_eot, src=src)
            if txt:
                self.log(f"{player.name} agrega {txt}" + (f" ({src})" if src else ""))
        hu = getattr(self, "interactive_human", None)
        if hu is None or player is not hu or len(allowed) == 1:
            put(player.choose_mana_colors(n, allowed, one_color))
            return
        try:
            own = self.ap() is hu
        except Exception:  # noqa: BLE001
            own = False
        if not own:
            txt = player.add_mana_wild(n, allowed, self, only=only, keep_eot=keep_eot, src=src, one_color=one_color)
            self.log(f"{player.name} agrega {txt}" + (f" ({src})" if src else "") + " (el color se elige al gastarlo)")
            return
        sug = player.choose_mana_colors(n, allowed, one_color)
        order = list(dict.fromkeys([sug[0]] + list(allowed)))
        lbl = f"{src}: " if src else ""
        es = self._MANA_ES

        def ask(prompt, opts, fn):
            self.pending_choice = {
                "kind": "mana", "prompt": prompt, "card": src or None,
                "options": [{"i": i, "name": nm, "ok": True} for i, (nm, _o) in enumerate(opts)],
                "allow_none": False,
                "_apply": (lambda idx, _o=[o for _nm, o in opts], _f=fn:
                           _f(_o[idx] if idx is not None and 0 <= idx < len(_o) else _o[0])),
            }
        if one_color:
            ask(f"{lbl}elegí el color de {n} maná",
                [(f"{n}× {es[c]}" + (" (sugerido)" if c == sug[0] else ""), c) for c in order],
                lambda c: put([c] * n))
            return

        def step(k, acc):
            if k <= 0:
                put(acc)
                return
            opts = []
            if not acc:
                opts.append(("Sugerido: " + "".join("{%s}" % c for c in sug), ("sug", None)))
            opts += [(f"{'Todo lo que falta' if acc else 'Todo'} ({k}) {es[c]}", ("all", c)) for c in order]
            if k > 1:
                opts += [(f"1 {es[c]}", ("one", c)) for c in order]
            have = "".join("{%s}" % c for c in acc) or "nada"
            ask(f"{lbl}elegí {n} maná en cualquier combinación de colores (llevás {have}, faltan {k})", opts,
                lambda o: put(sug) if o[0] == "sug" else
                step(k - (k if o[0] == "all" else 1), acc + [o[1]] * (k if o[0] == "all" else 1)))
        step(n, [])

    def empty_mana_pools(self, eot=False):
        """500.4: al terminar cada paso y fase, el maná que no se gastó se pierde.
        Ganchos genéricos (en la carta de un permanente sin habilidades anuladas):
          mana_keep(perm, unit) -> True : su controlador no pierde ese maná (Leyline Tyrant: el rojo)
          mana_keep_all = True          : ningún jugador pierde maná (Upwelling)
          mana_lost_becomes = "C"       : el maná que perdería su controlador pasa a ser de
                                          ese color en vez de perderse (Kruphix, Omnath)
        El maná "until end of turn, you don't lose this mana" (keep_turn) dura hasta la
        limpieza (`eot`)."""
        _all = None
        for pl in self.players:
            pool = pl.__dict__.get("pool")
            if not pool:
                continue
            if _all is None:
                _all = any(getattr(pm.card, "mana_keep_all", False) and not pm.abilities_off()
                           for q in self.players for pm in q.battlefield)
            if _all:
                continue
            keeps = [pm for pm in pl.battlefield
                     if getattr(pm.card, "mana_keep", None) is not None and not pm.abilities_off()]
            becomes = next((pm.card.mana_lost_becomes for pm in pl.battlefield
                            if getattr(pm.card, "mana_lost_becomes", None) and not pm.abilities_off()), None)
            out = []
            for u in pool:
                if u.color == "*" and keeps and not (u.keep_turn == self.turn and not eot):
                    for c in list(u.any_of):     # el humano le habría dado el color que se conserva
                        u.color = c
                        if any(pm.card.mana_keep(pm, u) for pm in keeps):
                            if isinstance(u.any_of, list):
                                u.any_of[:] = [c]
                            break
                        u.color = "*"
                if (u.keep_turn == self.turn and not eot) or any(pm.card.mana_keep(pm, u) for pm in keeps):
                    out.append(u)
                elif becomes:
                    u.color, u.keep_turn = becomes, None
                    out.append(u)
            if len(out) != len(pool):
                self.log(f"{pl.name} pierde {len(pool) - len(out)} maná flotante sin gastar")
            pl.pool = out

    def set_monarch(self, player):
        """Monarca (regla de Commander Legends): roba una carta extra al final de su
        turno; quien le hace daño de combate pasa a ser el monarca."""
        if player is None or player.lost or getattr(self, "monarch", None) is player:
            return
        self.monarch = player
        self.__dict__.setdefault("_monarch_log", []).append((self.turn, player))   # "as the turn began"
        self.log(f"{player.name} es ahora el monarca")
        self.emit("become_monarch", player=player)

    def end_turn(self, p: "Player"):
        """END STEP + CLEANUP + SBA. Compartido por run_turn y el turno manual."""
        for _fn in self.__dict__.pop("_before_end", None) or ():
            _fn(self)                    # "there is an additional beginning phase after this phase"
        if getattr(self, "monarch", None) is p and not p.lost:
            p.draw(1, self)                     # el monarca roba al final de su turno
            self.log(f"{p.name} roba una carta (monarca)")
        for pm in list(p.battlefield):
            if getattr(pm, "_impending", False) and pm.counters.get("time", 0) > 0:
                pm.counters["time"] -= 1
                if pm.counters["time"] <= 0:
                    self.log(f"{pm.name} deja de ser inminente (ya es criatura)")
            cc = getattr(pm.card, "case_cond", None)
            if cc is not None and not getattr(pm, "solved", False):
                try:
                    if cc(self, p):
                        pm.solved = True
                        self.log(f"{p.name} resuelve el caso {pm.name}")
                except Exception:  # noqa: BLE001
                    pass
        # velocidad: sube 1 (máx 4) si un rival perdió vida en tu turno
        if getattr(p, "speed", 0) and p.speed < 4 and any(
                o.life < (getattr(self, "_life_start", {}) or {}).get(id(o), o.life)
                for o in self.opponents(p)):
            p.speed += 1
            self.log(f"{p.name}: velocidad {p.speed}")
        self.empty_mana_pools()          # fin de la segunda fase principal
        self.emit("end_step", player=p)
        self.emit("each_end_step", active=p)
        self.resolve_stack()
        for perm in [x for x in p.battlefield if getattr(x, "_eot_bounce", False)]:
            self._run_fx("vuelve a la mano (fin de turno)",
                         lambda _pm=perm: __import__("cardsdb")._bounce_pm(self, _pm, "vuelve a la mano (fin de turno)"))
        # limpieza: el daño marcado y los efectos "hasta el fin del turno" se van de
        # TODOS los permanentes a la vez (antes el daño solo del jugador activo: un
        # bloqueador rival seguía dañado en el turno siguiente, y uno potenciado
        # moría en la limpieza al perder el +X/+X con el daño todavía encima).
        self.empty_mana_pools()          # fin del paso final
        self._expire_temp("eot", p)
        p._turn_done_after = self.turn
        p.turns_ended = getattr(p, "turns_ended", 0) + 1
        p.__dict__.pop("_must_attack_pw", None)
        for pl in self.players:
            for perm in pl.battlefield:
                perm.damage = 0
                perm.temp_pt = [0, 0]
                perm.temp_keywords = set()
                perm.regen_shields = 0           # los escudos de regeneración duran el turno
                perm.temp_creature = False       # el vehículo/tierra deja de ser criatura
                _er = getattr(perm, "_eot_revert", None)
                if _er:
                    perm._eot_revert = None
                    _er(self, perm)
                perm.temp_subtypes = set()       # subtipos temporales (tierras animadas)
        # el goad/obligación de atacar del jugador activo se agota tras su combate
        for perm in p.battlefield:
            perm.goaded = bool(getattr(perm, "perma_goad", False))   # "goaded for the rest of the game"
            perm.must_attack = False
        while len(p.hand) > self.max_hand_size(p):
            if p.policy and hasattr(p.policy, "choose_discard"):
                card = p.policy.choose_discard(self, p)
            else:
                card = p.hand[-1]
            p.hand.remove(card)
            p.graveyard.append(card)
            self.emit("to_graveyard", player=p, card=card)
        # las cartas exiliadas por "impulse" ya no son jugables: quedan en el exilio
        if p.impulse:
            p.exile.extend(p.impulse)
            p.impulse.clear()
        # unearth: las criaturas devueltas se exilian al final del turno
        pend = getattr(self, "unearth_eot", None)
        if pend:
            for owner, card in list(pend):
                for perm in list(owner.battlefield):
                    if perm.card is card:
                        owner.battlefield.remove(perm)
                        if not perm.is_token:     # una ficha exiliada deja de existir
                            owner.exile.append(card)
                        self.note_perm_exiled(perm, by=owner)
                        self.log(f"{card.name} se exilia (fin de turno)")
                        break
            pend.clear()
        # Dash: las criaturas jugadas por dash vuelven a la mano al fin del turno.
        dret = getattr(self, "dash_return", None)
        if dret:
            for owner, card in list(dret):
                for perm in list(owner.battlefield):
                    if perm.card is card:
                        owner.battlefield.remove(perm)
                        owner.hand.append(card)
                        self.log(f"{card.name} vuelve a la mano (dash)")
                        break
            dret.clear()
        # Warp: lo lanzado por warp se exilia al final del turno y queda jugable
        # desde el exilio por su coste normal en un turno posterior.
        if self.warp_eot:
            for owner, card in list(self.warp_eot):
                for perm in list(owner.battlefield):
                    if perm.card is card:
                        owner.battlefield.remove(perm)
                        if perm.card.on_leave:
                            self._run_fx(f"on_leave {perm.name}",
                                         lambda _pm=perm, _o=owner: _pm.card.on_leave(self, _o, _pm), src=perm.card)
                        card._play_cost = card.cost
                        owner.exile_play.append(card)
                        self.log(f"{card.name} se exilia (warp): se puede volver a lanzar")
                        break
            self.warp_eot.clear()
        # "until end of turn, you may play/cast that card" (Fallen Shinobi, Daxos) y Coram: caducan
        for _pl in self.players:
            for _c in [x for x in _pl.exile_play if getattr(x, "_ep_until", None) is not None
                       and x._ep_until <= self.turn]:
                _pl.exile_play.remove(_c)
                _c._ep_until = None
                if getattr(_c, "_coram_src", None) is not None:
                    _c._coram_src = None              # sigue en su cementerio
                else:
                    (getattr(_c, "_ep_owner", None) or _pl).exile.append(_c)
        # disparos retrasados "at the beginning of the next end step"
        dl = getattr(self, "delayed_end", None)
        while dl:
            fn = dl.pop(0)
            _prk = getattr(self, "_res_kind", None)
            self._res_kind = ("trigger", None)          # disparo retrasado
            try:
                self._run_fx("delayed end step", lambda _f=fn: _f(self))
            finally:
                self._res_kind = _prk
            self.resolve_stack()
        # Blitz: se sacrifican al fin del turno (y su muerte roba una carta).
        bsac = getattr(self, "blitz_sac", None)
        if bsac:
            for owner, card in list(bsac):
                for perm in list(owner.battlefield):
                    if perm.card is card:
                        self.to_graveyard(perm, "blitz (fin de turno)")
                        break
            bsac.clear()
        # control temporal (Threaten): devolver los permanentes a su dueño original
        if self.control_returns:
            for perm in list(self.control_returns):
                back = getattr(perm, "return_to", None)
                if back is not None and perm in perm.controller.battlefield:
                    perm.controller.battlefield.remove(perm)
                    perm.controller = back
                    back.battlefield.append(perm)
                    perm.tapped = True   # se "usó" este turno
                    self.log(f"{perm.name} vuelve al control de {back.name}")
                perm.return_to = None
            self.control_returns.clear()
        self.sba()
        # sacrificios / exilios de fin de turno (blitz, warp, unearth) pueden
        # disparar habilidades (muerte, deja el campo): resolverlas ahora
        if self.stack:
            self.resolve_stack()
            self.sba()
        self.empty_mana_pools(eot=True)  # fin de la limpieza: también el maná "until end of turn"

    def restart_game(self, ctrl):
        """Karn Liberated −14: reinicia la partida. Todo vuelve a las bibliotecas,
        los comandantes a la zona de mando, vidas a 40, manos nuevas de 7; los
        permanentes no-Aura exiliados con Karn quedan afuera y entran bajo tu control."""
        kept = []
        for pl in self.players:
            for c in list(pl.exile):
                if getattr(c, "_exiled_by_karn", None) is not None and not c.is_land() and \
                        "aura" not in {x.lower() for x in c.subtypes} and \
                        set(c.types) & {"creature", "artifact", "enchantment", "planeswalker", "land", "battle"}:
                    pl.exile.remove(c)
                    kept.append(c)
        for pl in self.players:
            if pl.lost:
                continue
            pool = []
            for pm in list(pl.battlefield):
                if not pm.is_token:
                    pool.append(getattr(pm.card, "_real", None) or pm.card)
            pl.battlefield = []
            pool += list(pl.hand) + list(pl.graveyard) + list(pl.exile) + list(pl.impulse) + list(pl.exile_play)
            pl.hand, pl.exile, pl.impulse, pl.exile_play = [], [], [], []
            pl.graveyard = []
            cmds = [c for c in pool if pl.is_commander(c)]
            pool = [c for c in pool if not pl.is_commander(c)]
            pl.command = list({id(c): c for c in list(pl.command) + cmds}.values())
            pl.library = list(pl.library) + pool
            self.rng.shuffle(pl.library)
            pl.life = 40
            pl.poison = 0
            pl.cmdr_damage = {}
            pl.cmdr_taxes = [0] * len(getattr(pl, "commanders", []) or [])
            pl.emblems = []
            pl.draw(7, self)
        self.stack.clear()
        self.temp_triggers = []
        self.extra_turns = []
        for c in kept:
            self.move_to_battlefield(c, ctrl)
        self.log(f"{ctrl.name} reinicia la partida (Karn Liberated): conserva {len(kept)} permanente(s) exiliados")

    def skip_turn_check(self, p) -> bool:
        """Ral Zarek −7: 'skips their next X turns'. True si este turno se salta."""
        n = p.__dict__.get("_skip_turns", 0)
        if n > 0:
            p.__dict__["_skip_turns"] = n - 1
            self.log(f"{p.name} se salta este turno")
            return True
        return False

    def take_control_policy(self, p):
        """Sorin Markov −7: si un BOT controla el turno de `p`, cambia la política de
        `p` por la del controlador durante este turno. Devuelve la política original
        (para restaurarla) o None si nadie lo controla."""
        by = p.__dict__.get("_mindslaved_by")
        if by is None or by is getattr(self, "interactive_human", None):
            return None
        p.__dict__.pop("_mindslaved_by", None)
        import policy as _pol
        orig = p.policy
        p.policy = _pol.ControlledPolicy(orig, by)
        self.log(f"{by.name} controla el turno de {p.name}")
        return orig

    def run_turn(self):
        p = self.ap()
        self.begin_turn(p)
        if p.lost:
            return
        _orig = self.take_control_policy(p)
        try:
            self._run_turn_body(p)
        finally:
            if _orig is not None:
                p.policy = _orig

    def _run_turn_body(self, p):

        # MAIN 1
        if p.policy:
            p.policy.main_phase(self, p, second=False)
            self.resolve_stack()
        self.sba()

        # COMBATE
        if not p.lost and self.opponents(p):
            self.combat(p)
        self.sba()

        # MAIN 2
        if not p.lost and p.policy:
            self.emit("main2", player=p)
            self.resolve_stack()
            p.policy.main_phase(self, p, second=True)
            self.resolve_stack()
        self.sba()

        # fases de combate adicionales (Aggravated Assault, Combat Celebrant…)
        guard = 0
        while self.extra_combats > 0 and not p.lost and self.opponents(p) and guard < 10:
            self.extra_combats -= 1
            guard += 1
            self.log(f"{p.name}: fase de combate adicional")
            self.combat(p)
            self.sba()
        self.extra_combats = 0

        self.end_turn(p)

    def turn_cap_reached(self) -> bool:
        return self.turns_played >= self.max_turns

    def play(self) -> str:
        """Corre la partida. Devuelve el nombre del ganador o 'EMPATE'."""
        while len(self.alive()) > 1 and not self.turn_cap_reached():
            self.turn += 1
            self.active_index = (self.turn - 1) % len(self.players)
            if self.ap().lost:
                continue
            if self.skip_turn_check(self.ap()):
                continue
            self.run_turn()
            self.sba()
            # turnos extra ("take an extra turn"), con tope de seguridad
            taken = 0
            while (self.extra_turns and taken < 4
                   and len(self.alive()) > 1 and not self.turn_cap_reached()):
                who = self.extra_turns.pop(0)
                if who.lost:
                    continue
                if any(getattr(pm.card, "skip_extra_turns", None) in ("all", "opp") and (
                        pm.card.skip_extra_turns == "all" or pm.controller is not who)
                       for pl in self.players for pm in pl.battlefield if not pm.abilities_off()):
                    self.log(f"{who.name} salta su turno extra")
                    continue
                self.active_index = self.players.index(who)
                self.log(f"{who.name} toma un turno extra")
                self.run_turn()
                self.sba()
                taken += 1
            self.extra_turns.clear()
        alive = self.alive()
        if len(alive) == 1:
            self.log(f"GANA {alive[0].name}")
            return alive[0].name
        self.log("EMPATE (limite de turnos)")
        return "EMPATE"
