"""IA de juego. Decide que lanzar, con que atacar y como bloquear.

No conoce cartas concretas: puntua por `tags` (ver docs/API.md).

Tres niveles de habilidad (`level`):
  - "novato": tapea todo, no planea el mana, ataca con todo, bloquea mal,
    y a veces se saltea una jugada (misplay).
  - "intermedio": comportamiento equilibrado (el de referencia).
  - "avanzado": planea el mana (ramp primero, mejor tierra, rellena el sobrante),
    reserva mana para respuestas, bloquea y ataca con criterio, y ELIGE EL ATAQUE
    SIMULANDO varios planes en una copia del juego (combate + turno del rival siguiente).
  - "experto": como avanzado pero simula la ronda completa de contraataques, presiona
    más, y arranca con ventajas: mano inicial ideal (3-4 tierras), +1 carta y +10 vida.
Medido (jugador de referencia Intermedio vs 3 rivales del nivel, 4 jugadores): gana
~40% contra Novato, ~27% contra Intermedio, ~10% contra Avanzado, ~7% contra Experto.
"""
from __future__ import annotations

from engine import Cost


def _ritual_yield(game, me, card):
    """Maná que deja un instantáneo/conjuro ritual ("Add {B}{B}{B}"), o None."""
    if not ({"instant", "sorcery"} & set(getattr(card, "types", ()) or ())):
        return None
    y = getattr(getattr(card, "on_cast_resolve", None), "_mana_yield", None)
    if y is None:
        return None
    return y(game, me) if callable(y) else y


LEVELS = ("novato", "intermedio", "avanzado", "experto")


class _BlockUses:
    """Cuántos atacantes bloquea cada criatura: 1, o más si 'can block an additional
    creature' / 'can block any number of creatures'."""
    def __init__(self):
        self.n = {}

    def free(self, b):
        g = getattr(b, "game", None)
        cap = 1 + (g.extra_blocks_of(b) if g is not None and hasattr(g, "extra_blocks_of")
                   else (getattr(b.card, "extra_blocks", 0) or 0))
        return self.n.get(b.uid, 0) < cap

    def add(self, b):
        self.n[b.uid] = self.n.get(b.uid, 0) + 1


class Policy:
    def __init__(self, level: str = "intermedio", tune=None):
        self.level = level if level in LEVELS else "intermedio"
        self.tune = dict(tune or {})        # ajustes finos (experimentos de dificultad)

    @property
    def adv(self) -> bool:
        """Avanzado y Experto comparten el juego "fuerte" (Experto suma ventajas)."""
        return self.level in ("avanzado", "experto")

    # -- puntuacion de lanzamiento --------------------------------------- #
    def score(self, game, me, card) -> int:
        s = 0
        tags = card.tags
        opps = game.opponents(me)
        opp_creatures = any(o.creatures() for o in opps)
        if "engine" in tags:
            s += 5
        if "curse" in tags:
            s += 3                          # curses: valor por cada ataque/mantenimiento
        if "ramp" in tags:
            s += 4 if game.turn <= 4 else 1
        if "draw" in tags:
            s += 3
        if "removal" in tags and opp_creatures:
            s += 4
        if "polymorph" in tags:
            s += 2 + sum(1 for pm in me.creatures() if pm.is_token)
        if "wipe" in tags:
            mine = len(me.creatures())
            if any(len(o.creatures()) >= 3 and len(o.creatures()) > mine for o in opps):
                s += 6
        # anthem: cuanto más criaturas tengas, más vale el bono estático
        if "anthem" in tags:
            s += 2 + len(me.creatures())
        # cascade: valor gratis extra al lanzarlo
        if "cascade" in tags:
            s += 3
        # relanzar desde el cementerio: bueno con cementerio cargado
        if "gy_recast" in tags:
            if sum(1 for c in me.graveyard if not c.is_land()) >= 2:
                s += 5
        # dobladores de #3 (fichas / daño / contadores): motores muy fuertes
        if getattr(card, "token_double", False) or getattr(card, "damage_double", None):
            s += 5
        if getattr(card, "counter_modifier", None) is not None and "creature" not in tags:
            s += 3
        if "creature" in tags:
            s += max(1, card.power)
            # las palabras clave suben el valor real de la criatura (evasión,
            # mortalidad, resiliencia), no solo la fuerza bruta.
            kw = getattr(card, "keywords", set()) or set()
            s += sum(1 for k in ("flying", "menace", "trample", "deathtouch",
                                 "lifelink", "double_strike", "vigilance",
                                 "hexproof", "indestructible", "unblockable") if k in kw)
            if "flying" in kw or "unblockable" in kw:
                s += 1                      # evasión pura vale un poco más
            s += max(0, (getattr(card, "toughness", 0) - 1)) // 3  # cuerpos resistentes
        return s

    # -- valuación de estado --------------------------------------------- #
    def board_eval(self, game, me) -> int:
        """Puntúa el estado desde la óptica de `me`: tu tablero + ventaja de cartas
        + vida, menos la mayor amenaza rival. Sirve para decidir con criterio de
        tablero, no solo por carta suelta."""
        def board_power(p):
            v = 0
            for pm in p.creatures():
                v += pm.power + pm.toughness
                for k in ("flying", "trample", "deathtouch", "double_strike",
                          "menace", "lifelink", "unblockable"):
                    if pm.has(k):
                        v += 2
            return v
        mine = board_power(me)
        opps = game.opponents(me)
        worst = max((board_power(o) for o in opps), default=0)
        return (mine - worst) + me.life // 3 + len(me.hand) * 2

    def _threat_rank(self, opps):
        """Ordena rivales por amenaza (poder de tablero + vida). Devuelve
        id(o) -> rango, 0 = ARQUIENEMIGO (el que va ganando). Así la IA presiona
        al líder en vez de repartir parejo o dejar tranquilo al humano cuando va
        adelante."""
        def thr(o):
            v = o.life // 3
            for pm in o.creatures():
                v += (pm.power or 0) + (pm.toughness or 0)
                phas = getattr(pm, "has", lambda _k: False)
                for k in ("flying", "trample", "double_strike", "menace",
                          "deathtouch", "unblockable"):
                    if phas(k):
                        v += 2
            return v
        ordered = sorted(opps, key=thr, reverse=True)
        return {id(o): i for i, o in enumerate(ordered)}

    def _under_pressure(self, game, me) -> bool:
        """¿Estoy bajo presión? (poca vida o un tablero rival amenazante)."""
        if me.life <= 12:
            return True
        thr = max((sum(c.power for c in o.creatures())
                   for o in game.opponents(me)), default=0)
        return thr >= me.life * 0.5

    # -- fase principal --------------------------------------------------- #
    def main_phase(self, game, me, second: bool = False):
        adv = self.adv
        nov = self.level == "novato"

        # 1) jugar una tierra (avanzado/intermedio eligen mejor)
        if not second:
            self._play_land(game, me)

        # 2) avanzado: lanzar el ramp barato PRIMERO libera mana este mismo turno
        if adv and not second and self.tune.get("ramp_first", True):
            self._cast_ramp_first(game, me)

        # 2b) ritual (Dark Ritual, Seething Song…): solo si su maná flotante habilita
        # algo que hoy no se puede pagar (el maná se pierde al terminar la fase)
        if not nov:
            self._ritual_for(game, me)

        # 3) comandante (y el compañero, si conviene traerlo a la mano)
        self._maybe_cast_commander(game, me)
        if (not second and getattr(me, "companion", None) is not None
                and me.available_mana() >= 5 and len(me.hand) <= 3):
            game.companion_to_hand(me)

        # 4) hechizos por prioridad. Secuenciación: primero por valor, y a igual
        # valor el más barato (entra más por turno: mejor uso del maná).
        reserve = 0 if nov else self._reserve_mana(game, me)
        spare_removal = sum(1 for c in me.hand
                            if "removal" in c.tags and c.cost is not None)
        pressured = False if nov else self._under_pressure(game, me)
        castables = self._castable_spells(game, me)
        castables.sort(key=lambda c: (self.score(game, me, c),
                                      -(c.cost.cmc if c.cost else 0)), reverse=True)
        if nov:
            # el novato no siempre juega la mejor secuencia
            game.rng.shuffle(castables)
        for card in castables:
            if card not in me.hand:
                continue
            # Cycling: si estoy inundado (>=6 tierras en juego) y la carta ciclable es
            # una tierra, la ciclo por una carta nueva (sin riesgo de tirar algo bueno).
            cy = game.cycling_cost(me, card) if hasattr(game, "cycling_cost") else getattr(card, "cycling", None)
            if (not nov and cy and card.is_land() and me.can_pay(cy)
                    and sum(1 for pm in me.battlefield if pm.card.is_land()) >= 6):
                game.cycle_card(me, card)
                continue
            if card.is_land():
                continue
            _ry = _ritual_yield(game, me, card)
            if _ry is not None and _ry > (card.cost.cmc if card.cost else 0):
                continue                # los rituales solo se lanzan para habilitar algo (_ritual_for)
            # Overload / Plot / Warp / Prototype / Emerge (batch 2)
            if not nov and self._alt_cast(game, me, card):
                continue
            # Bestow: si puedo pagar el bestow y tengo una criatura buena, la lanzo
            # como Aura sobre ella (si el huésped muere, queda la criatura igual).
            if not nov and self._maybe_bestow(game, me, card):
                continue
            # Suspend: si puedo pagar el coste de suspend pero no el cuerpo completo,
            # la suspendo (se lanzará gratis en unos turnos).
            sus = getattr(card, "suspend", None)
            if (not nov and sus and me.can_pay(sus["cost"])
                    and not (card.cost and me.can_pay(card.cost))):
                game.suspend_card(me, card)
                continue
            # Dash / Blitz: si no puedo pagar el cuerpo completo pero sí un
            # coste alternativo, entro con prisa para presionar.
            for _mode, _at in (("dash", "dash_cost"), ("blitz", "blitz_cost")):
                _co = game.alt_haste_cost(me, card, _mode)
                if (not nov and _co and me.can_pay(_co)
                        and not (card.cost and me.can_pay(card.cost))):
                    game.cast_alt_haste(me, card, _mode)
                    break
            if card not in me.hand:
                continue
            # Evoke: si tiene ETB valioso y no puedo (o no quiero) pagar el cuerpo
            # completo pero sí el coste de evoke, la lanzo por evoke (ETB + sacrificio).
            ev = getattr(card, "evoke_cost", None)
            if (not nov and ev and card.on_etb and me.can_pay(ev)
                    and not (card.cost and me.can_pay(card.cost))
                    and (getattr(card, "evoke_ai", None) is None or card.evoke_ai(game, me))):
                game.cast_evoke(me, card)
                continue
            # Adventure: si puedo pagar la aventura pero aún no la criatura, lanzo la
            # aventura por su valor (la criatura queda jugable desde el exilio).
            adv = getattr(card, "adventure", None)
            if (not nov and adv and me.can_pay(adv["cost"])
                    and not (card.cost and me.can_pay(card.cost))):
                atg = self._spec_targets(game, me, adv.get("target_spec"),
                                         adv.get("target_count", 1)) if adv.get("target_spec") else []
                if not (adv.get("target_spec") and not atg):
                    game.cast_adventure(me, card, targets=atg)
                    continue
            sc = self.score(game, me, card)
            if not second and sc <= 0 and not nov:
                continue
            # no malgastar remoción (incluye auras de mutación) si el rival no tiene
            # criaturas: no hay a qué apuntarla.
            if (not nov and "removal" in card.tags
                    and not any(o.creatures() for o in game.opponents(me))):
                continue
            # Pactos: solo si el próximo mantenimiento se puede pagar (tierras suficientes)
            pc = getattr(card, "pact_cost", None)
            if pc is not None and sum(1 for pm in me.battlefield if pm.card.is_land()) < pc.cmc:
                continue
            # "cast this spell only during combat": no se lanza en la fase principal
            if getattr(card, "combat_only", False):
                continue
            # Mass Polymorph: solo si cambio fichas/criaturas chicas por criaturas
            # del mazo (y el mazo tiene criaturas suficientes)
            if "polymorph" in card.tags:
                mine = [pm for pm in me.creatures() if not me.is_commander(pm.card)]
                cheap = [pm for pm in mine if pm.is_token or pm.power + pm.toughness <= 4]
                lib_cr = sum(1 for c in me.library if c.is_creature())
                if len(mine) < 2 or len(cheap) * 2 < len(mine) or lib_cr < len(mine):
                    continue
            # novato: a veces se olvida de jugar algo
            if nov and game.rng.random() < 0.22:
                continue
            chosen_modes = None
            if getattr(card, "modes", ()):
                chosen_modes = self._pick_modes(game, me, card)
                targets = []
                for mi in (chosen_modes or []):
                    sp = card.modes[mi].get("target_spec")
                    if sp:
                        targets += self._spec_targets(game, me, sp, 1)
            else:
                targets = self.choose_targets(game, me, card)
                if card.target_spec and not targets:
                    continue
                # contención de remoción: no gastar un removal dirigido en una
                # amenaza chica si no estoy presionado y no me sobra removal —
                # se guarda para un objetivo que valga la pena.
                if (not nov and "removal" in card.tags
                        and card.target_spec == "opp_creature" and targets
                        and not pressured and spare_removal <= 1
                        and self._threat_value(targets[0]) <= 3):
                    continue
            eff = game.effective_cost(me, card) if card.cost else None
            cmc = eff.cmc if eff else 0
            if reserve and me.available_mana() - cmc < reserve:
                continue
            if me.can_pay_for(eff, card) or self._float_mana_for(game, me, eff, card):
                game.cast(me, card, targets=targets, chosen_modes=chosen_modes)

        # 4b) morph/disguise: lo que no pude pagar entero lo juego boca abajo por {3}
        if not (nov and game.rng.random() < 0.5):
            self._face_down_plays(game, me)

        # 5) las MISMAS jugadas fuera del campo que puede hacer el humano:
        # cementerio (flashback/unearth/embalm/recur), exilio (foretell), y las
        # habilidades activadas de permanentes en juego.
        self._use_extra_abilities(game, me, second)

        # planeswalkers
        self._activate_planeswalkers(game, me)

    # -- lanzamientos alternativos (bots) --------------------------------- #
    def _alt_cast(self, game, me, card) -> bool:
        if card not in me.hand:
            return False
        full = card.cost is not None and me.can_pay(game.effective_cost(me, card))
        # overload: si el rival tiene 2+ cosas que el hechizo alcanzaría
        oc = getattr(card, "overload_cost", None)
        if oc is not None and me.can_pay(oc):
            tg = game.overload_targets(me, card)
            if sum(1 for t in tg if getattr(t, "controller", None) is not me) >= 2 and \
                    sum(1 for t in tg if getattr(t, "controller", None) is me) <= 1:
                return bool(game.cast_overload(me, card))
        if full:
            return False
        # mutate: sobre mi mejor criatura no Humana
        mc = getattr(card, "mutate_cost", None)
        if mc is not None and me.can_pay(mc):
            hosts = [pm for pm in me.creatures() if not pm.has_subtype("human")
                     and not getattr(pm.card, "_bestow", False)]
            if hosts and (not full or mc.cmc <= (card.cost.cmc if card.cost else 99)):
                host = max(hosts, key=lambda pm: pm.power + pm.toughness)
                return bool(game.cast_mutate(me, card, host))
        # cleave / awaken: si alcanza, la versión mejor
        cc = getattr(card, "cleave_cost", None)
        if cc is not None and me.can_pay(cc):
            return bool(game.cast_alt_effect(me, card, cc, "_cleaved",
                                             targets=self.choose_targets(game, me, card)
                                             if card.target_spec else None))
        ac = getattr(card, "awaken_cost", None)
        if ac is not None and me.can_pay(ac) and any(pm.card.is_land() for pm in me.battlefield):
            tg = self.choose_targets(game, me, card) if card.target_spec else None
            if not (card.target_spec and not tg):
                return bool(game.cast_alt_effect(me, card, ac, "_awakened", targets=tg))
        if full:
            return False
        if getattr(card, "web_slinging_cost", None) is not None and \
                me.can_pay(card.web_slinging_cost) and \
                any(pm.tapped and pm.is_creature() and not me.is_commander(pm.card)
                    for pm in me.battlefield):
            return bool(game.cast_web_slinging(me, card))
        # no puedo pagarla entera: prototype / emerge / warp / plot
        if getattr(card, "prototype", None) and me.can_pay(card.prototype["cost"]):
            return bool(game.cast_prototype(me, card))
        if getattr(card, "emerge_cost", None) is not None and game.emerge_option(me, card):
            return bool(game.cast_emerge(me, card))
        if getattr(card, "offering_sub", None) and game.offering_option(me, card):
            return bool(game.cast_offering(me, card))
        # habilidad desde la mano ("discard this card:", Channel): solo si la carta
        # no se puede lanzar ahora y no es tierra (las tierras se juegan)
        if not card.is_land():
            for k, ha in enumerate(getattr(card, "hand_abilities", None) or ()):
                if ha.get("mana_ab") or not me.can_pay(ha["cost"]):
                    continue
                spec = ha.get("target_spec")
                tg = self._spec_targets(game, me, spec, ha.get("target_count", 1)) if spec else []
                if spec and not tg:
                    continue
                return bool(game.activate_from_hand(me, card, k, targets=tg))
        # impending: el ETB del Overlord por menos (sin cuerpo por unos turnos)
        ic = getattr(card, "impending_cost", None)
        if ic is not None and me.can_pay(ic):
            return bool(game.cast_impending(me, card))
        # More Than Meets the Eye: entra convertida por su coste menor
        mc2 = getattr(card, "mtmte_cost", None)
        if mc2 is not None and me.can_pay(mc2):
            return bool(game.cast_converted(me, card))
        wc = getattr(card, "warp_cost", None)
        if wc is not None and me.can_pay(wc) and card.on_etb is not None:
            return bool(game.cast_warp(me, card, targets=self.choose_targets(game, me, card)
                                       if card.target_spec else None))
        pc = game.special_cost(me, card, "plot", getattr(card, "plot_cost", None))
        if pc is not None and me.can_pay(pc):
            return bool(game.plot_card(me, card))
        return False

    # -- bestow / boca abajo / ninjutsu (bots) --------------------------- #
    def _maybe_bestow(self, game, me, card) -> bool:
        bc = getattr(card, "bestow_cost", None)
        if bc is None or card not in me.hand or not me.can_pay(bc):
            return False
        hosts = [pm for pm in me.creatures()
                 if game.can_target(me, pm) and not getattr(pm.card, "_real", None)]
        if not hosts:
            return False
        host = max(hosts, key=lambda pm: (pm.has("flying") or pm.has("unblockable"),
                                          pm.has("hexproof") or pm.has("indestructible"),
                                          pm.power + pm.toughness))
        return bool(game.cast_bestow(me, card, host))

    def _face_down_plays(self, game, me):
        """Lanza boca abajo (morph/disguise) lo que no puedo pagar entero y da
        vuelta lo que ya puedo pagar."""
        for card in list(me.hand):
            if card not in me.hand:
                continue
            if (getattr(card, "morph_cost", None) is None
                    and getattr(card, "disguise_cost", None) is None
                    and getattr(card, "morph_alt", None) is None):
                continue
            if card.cost is not None and me.can_pay(game.effective_cost(me, card)):
                continue          # se lanza normal (ya lo intentó el bucle)
            if me.available_mana() >= 3:
                game.cast_face_down(me, card)
        self._flip_face_down(game, me)

    def _flip_face_down(self, game, me, only=None):
        for pm in list(me.battlefield):
            if only is not None and pm not in only:
                continue
            if getattr(pm.card, "_real", None) is None or getattr(pm.card, "_bestow", False):
                continue
            cost = game.face_up_cost(pm)
            if cost is not None and me.can_pay(cost):
                game.turn_face_up(me, pm)

    def after_blocks(self, game, me, declared):
        """Tras los bloqueos: ninjutsu sobre un atacante sin bloquear y dar vuelta
        criaturas boca abajo que están en combate."""
        if self.level == "novato" and game.rng.random() < 0.5:
            return
        if declared and declared[0].controller is me:
            for card, _zone in sorted(game.ninjutsu_options(me, declared),
                                      key=lambda cz: -(cz[0].power + cz[0].toughness)):
                unb = game.unblocked_attackers(me, declared)
                if not unb:
                    break
                atk = min(unb, key=lambda pm: (not pm.is_token,
                                               -(card.power - pm.power),
                                               pm.power + pm.toughness))
                if atk.is_token and atk.power >= card.power:
                    continue
                if card.power + 1 < atk.power:
                    continue          # no cambio un atacante mucho más grande
                game.ninjutsu(me, card, atk, declared)
        in_combat = [pm for pm in me.battlefield
                     if pm.attacking is not None or pm.blocking]
        self._flip_face_down(game, me, only=in_combat)
        # hechizos que solo valen en este paso (Mirror Match): `card.ai_cast_now(game, me)`
        for c in list(me.hand):
            f = getattr(c, "ai_cast_now", None)
            if f is None or c.cost is None or not me.can_pay(game.effective_cost(me, c)):
                continue
            try:
                want = f(game, me)
            except Exception:  # noqa: BLE001
                want = False
            if want:
                game.cast(me, c)
        # "cast … from the top of your library … as though it had flash" (Elsha): en el
        # turno rival, usar el maná que de otro modo se pierde en un hechizo de la cima
        if game.ap() is not me and any(getattr(pm.card, "cast_top_flash", False) and not pm.abilities_off()
                                       for pm in me.battlefield):
            top = game.castable_from_top(me)
            if top is not None and not top.is_creature() and top.cost is not None \
                    and me.can_pay(game.effective_cost(me, top)) and self.score(game, me, top) > 0:
                game.cast_from_top(me)

    def assign_as_unblocked(self, game, me, attacker, blockers):
        """"You may have it assign its combat damage as though it weren't blocked"
        (Ruxa, Siege Behemoth, Thorn Elemental): al jugador si es letal o si los
        bloqueadores no mueren igual; si puede matar un bloqueador que vale la pena,
        lo mata."""
        dfn = attacker.attacking
        power = max(0, game.combat_power(attacker))
        if power <= 0:
            return False
        life = getattr(dfn, "life", None)
        if life is None:                     # ataca a un planeswalker
            life = dfn.counters.get("loyalty", 0) if hasattr(dfn, "counters") else 0
        if power >= life:
            return True                      # letal: a la cara
        dt = attacker.has("deathtouch")
        left = power
        killed = []
        for b in sorted(blockers, key=lambda x: -(x.power + x.toughness)):
            need = 1 if dt else max(1, b.toughness - b.damage)
            if b.has("indestructible") or need > left:
                continue
            killed.append(b)
            left -= need
        if not killed:
            return True                      # no mata a nadie: mejor el daño al jugador
        worth = sum(max(0, b.power) + b.toughness for b in killed)
        # cerca de morir (carrera) o bloqueadores de poco valor: a la cara
        return life <= 2 * power or worth < power

    # -- habilidades fuera del campo / activadas (bots) ------------------- #
    def _use_extra_abilities(self, game, me, second):
        if me.lost:
            return
        nov = self.level == "novato"
        if nov and game.rng.random() < 0.5:
            return                     # el novato a veces no las usa
        used = 0
        # jugar desde el cementerio (reanimar/flashback/unearth/embalm/recur)
        for c in list(me.graveyard):
            if used >= 3:
                break
            gp = game.gy_play_of(me, c)
            if gp and gp.get("discard") == "land" and not (
                    me.lands_played > 0 or sum(1 for x in me.hand if x.is_land()) >= 2):
                continue                 # retrace: no tirar la tierra del turno
            if gp and gp.get("discard") == "any" and len(me.hand) < 2:
                continue
            if gp and game.play_from_graveyard(me, c):
                used += 1
        # habilidades de cartas SUSPENDIDAS (Greater Gargadon: sacrificar para quitar contadores):
        # el bot solo entrega fichas prescindibles (criaturas 1/1 o menos, artefactos sin maná)
        for e in [e for e in list(getattr(game, "suspended", ())) if e["player"] is me]:
            sa = getattr(e["card"], "susp_ability", None)
            if not sa:
                continue
            for v in [pm for pm in sa["pool"](game, e) if pm.is_token and pm.card.produces is None
                      and (pm.power <= 1 if pm.is_creature() else not pm.card.activated_abilities)]:
                if e not in game.suspended or not sa["activate"](game, e, v):
                    break
        # reforzar desde la mano (si no la puedo lanzar)
        for c in list(me.hand):
            rf = getattr(c, "reinforce", None)
            if rf and me.creatures() and me.can_pay(rf["cost"]) and not (
                    c.cost is not None and me.can_pay(game.effective_cost(me, c))):
                if game.reinforce(me, c):
                    used += 1
                    break
        # jugar lo predicho/exiliado jugable
        for c in list(me.exile_play):
            if used >= 3:
                break
            if game.play_from_exile(me, c):
                used += 1
        # lanzar desde la cima de la biblioteca (Future Sight, Elven Chorus…)
        for _ in range(3):
            top = game.castable_from_top(me) if hasattr(game, "castable_from_top") else None
            if top is None or top.cost is None or not me.can_pay(game.effective_cost(me, top)):
                break
            if {"instant", "sorcery"} & top.types and not top.is_creature() and \
                    getattr(top, "on_cast_resolve", None) is None:
                break
            if not game.cast_from_top(me):
                break
            used += 1
        # habilidades activadas DESDE el cementerio
        for c in list(me.graveyard):
            if used >= 3:
                break
            for j, ab in enumerate(game.gy_abilities_of(me, c)):
                if ab.get("ai") is not None and not ab["ai"](game, me, c):
                    continue             # coste no-maná que no conviene pagar (sacrificar tierras…)
                if me.can_pay(ab.get("cost")) and game.activate_gy_ability(me, c, j):
                    used += 1
                    break
        # habilidades activadas de permanentes en el campo
        self._activate_perm_abilities(game, me, second)
        # foretell: predecir una carta cara que todavía no podemos lanzar
        if not second and not nov:
            self._maybe_foretell(game, me)

    def _activate_perm_abilities(self, game, me, second):
        used = 0
        # registro de permanentes ya usados este turno (si existe): evita que, al
        # reanudar la fase principal tras una ReactionPause, el bot re-active la
        # misma habilidad (refactor A, riesgo 2). En headless el atributo no existe
        # y no cambia nada.
        done = getattr(me, "_abil_perms_used", None)
        for perm in list(me.battlefield):
            if used >= 4:
                return
            if done is not None and perm.uid in done:
                continue
            for j, ab in enumerate(getattr(perm.card, "activated_abilities", ()) or ()):
                if ab.get("mana_ab") or ab.get("mana_yield") is not None or ab.get("bot_skip"):
                    continue            # maná flotante sin destino (se usa al pagar: _float_mana_for) / azar
                if ab.get("ai") is not None and not ab["ai"](game, me, perm):
                    continue            # la habilidad dice cuándo le conviene al bot
                if ab.get("can") is not None and not ab["can"](game, perm):
                    continue
                # "prepared" (mecánica Prepared): sólo mientras la criatura lo esté
                if ab.get("prepared") and not getattr(perm, "_prepared", False):
                    continue
                # no girar criaturas antes del combate (podrían atacar): las de {T}
                # solo se usan en la 2da main
                if ab.get("tap") and not second and perm.is_creature():
                    continue
                if ab.get("tap") and perm.tapped:
                    continue
                if str(ab.get("label", "")).startswith("Ensillar") and (
                        second or not perm.can_attack()):
                    continue            # ensillar solo si la montura va a atacar
                _eh = getattr(perm, "enchanting", None)
                if str(ab.get("label", "")).startswith("Equipar") and _eh is not None \
                        and _eh in _eh.controller.battlefield:
                    continue            # ya equipado: no gastar maná re-equipándolo
                if str(ab.get("label", "")).startswith("Cargar (station)"):
                    # station: hasta el umbral útil; en la 1ra main solo con criaturas que no
                    # iban a atacar (mareo de invocación), en la 2da con cualquiera enderezada
                    smax = getattr(perm.card, "station_max", 0) or 0
                    while not smax or perm.counters.get("charge", 0) < smax:
                        pool = game.station_pool(me, perm)
                        if not second:
                            pool = [x for x in pool if x.summoning_sick and not x.has("haste")]
                        if not pool or not game.station(me, perm, creature=max(pool, key=lambda x: x.power)):
                            break
                        used += 1
                    continue
                if not game.ability_allowed(perm, j, ab):
                    continue
                if ab.get("ai_if") is not None and not ab["ai_if"](game, perm):
                    continue            # heurística propia de la habilidad: no vale la pena ahora
                if not me.can_pay_for(ab.get("cost"), perm, ab.get("spend_as_any")):
                    continue
                # costes adicionales agresivos: se pagan solo cuando conviene, para
                # que el bot USE altares/aristócratas/loot sin autolesionarse.
                if not self._agg_cost_ok(me, perm, ab):
                    continue
                spec = ab.get("target_spec")
                tgt = self._spec_targets(game, me, spec, ab.get("target_count", 1))
                if spec and not tgt:
                    continue
                # habilidades {X}: elegir X = maná sobrante tras el coste base (tope
                # 10). Las que se auto-dañan (pegan a cada criatura/jugador) el bot las
                # evita para no barrerse su propio tablero.
                xv = 0
                if ab.get("x_from_target_mv"):
                    # Mycosynth Gardens: X = VM del artefacto propio a copiar (el más caro pagable, VM>=2)
                    base = ab.get("cost").cmc if ab.get("cost") else 0
                    _av = me.available_mana() - base - 1     # la propia tierra se gira como coste
                    _ok = [x for x in me.battlefield if "artifact" in x.card.types and not x.is_token
                           and x is not perm and 2 <= (x.card.cost.cmc if x.card.cost else 0) <= _av
                           and not x.card.is_land()]
                    if not _ok:
                        continue
                    tgt = [max(_ok, key=lambda x: x.card.cost.cmc)]
                    xv = tgt[0].card.cost.cmc
                elif ab.get("x_counters"):
                    # Moxite Refinery: mover contadores sobrantes (carga de más / de artefactos que no
                    # la usan) a +1/+1 o a una nave sin completar
                    _best = None
                    for _s in me.battlefield:
                        if not (_s.is_creature() or "artifact" in _s.card.types):
                            continue
                        _smax = getattr(_s.card, "station_max", 0) or 0
                        _ch = _s.counters.get("charge", 0)
                        _spare = (_ch - _smax) if _smax else (0 if getattr(_s.card, "uses_charge", False) else _ch)
                        if _spare >= 1 and (_best is None or _spare > _best[1]):
                            _best = (_s, _spare)
                    if _best is None or not tgt or tgt[0] is _best[0]:
                        continue
                    game._xctr_src = _best[0]
                    xv = _best[1]
                if ab.get("x_energy"):          # "Pay X {E}": X = toda la energía
                    xv = getattr(me, "energy", 0)
                    if xv < 1:
                        continue
                if ab.get("x_cost"):
                    if ab.get("x_self_harm"):
                        continue
                    base = ab.get("cost").cmc if ab.get("cost") else 0
                    xv = min(10, max(0, me.available_mana() - base))
                    if ab.get("x_tap"):          # "Tap X untapped artifacts you control"
                        xv = min(xv, sum(1 for _q in me.battlefield if _q is not perm and not _q.tapped
                                         and ab["x_tap"] in _q.card.types))
                    if ab.get("x_rm_self"):
                        xv = min(xv, perm.counters.get(ab["x_rm_self"], 0))   # X limitado por los contadores
                    if xv < 1:
                        continue        # sin maná para X no aporta nada
                # marcar ANTES de activar: si la activación pausa (ReactionPause),
                # al reanudar este permanente ya queda descartado.
                if done is not None:
                    done.add(perm.uid)
                try:
                    _act_ok = game.activate_ability(perm, j, targets=tgt, x=xv)
                finally:
                    game._xctr_src = None
                if _act_ok:
                    used += 1
                    break              # una habilidad por permanente por turno

    def _agg_cost_ok(self, me, perm, ab):
        """¿Conviene pagar el coste adicional agresivo de una habilidad activada?
        - pagar vida: solo con colchón de vida.
        - descartar: solo con mano de sobra (descarta lo peor).
        - sacrificar OTRA: solo si hay 'carne' prescindible (ficha o cuerpo chico) y
          no es nuestra única criatura."""
        _g = getattr(perm, "game", None)
        pay_life = _g.life_cost(me, ab) if _g is not None else (ab.get("pay_life") if isinstance(ab.get("pay_life"), int) else 0)
        disc = ab.get("discard") or 0
        sac_o = ab.get("sacrifice_other")
        if pay_life and me.life - pay_life < 12:
            return False
        if disc and len(me.hand) < 4:
            return False
        if sac_o:
            creatures = me.creatures()
            fodder = [pm for pm in creatures
                      if pm is not perm and (pm.is_token or pm.power <= 1)]
            if not fodder or len(creatures) <= 1:
                return False
        for kind, cls, n in (ab.get("extra_cost") or ()):
            if kind == "bounce" and cls in ("land", "forest", "island", "swamp", "mountain", "plains") \
                    and sum(1 for pm in me.battlefield if pm.card.is_land()) < 6:
                return False                     # no desarmar la base de maná
            if kind == "bounce_self" and perm.is_creature():
                return False
            if kind == "hand_top" and len(me.hand) < 3:
                return False
        return True

    def _pick_modes(self, game, me, card):
        """Elige qué modo(s) de una carta modal jugar (los bots ya no van siempre
        al modo 0). Prefiere modos con objetivo válido; devuelve una lista de
        índices de tamaño `mode_pick`."""
        modes = getattr(card, "modes", ())
        if not modes:
            return None
        # Entwine: si puedo pagar base + entwine, elijo TODOS los modos.
        ent = getattr(card, "_entwine_cost", 0) or 0
        if ent and card.cost is not None:
            from engine import Cost
            if me.can_pay(Cost(card.cost.generic + ent, card.cost.pips)):
                return list(range(len(modes)))
        # Spree / Escalate: tantos modos útiles como alcance el maná
        sc = getattr(card, "spree_costs", None)
        esc = getattr(card, "escalate_cost", None)
        if (sc or esc) and card.cost is not None:
            from engine import Cost
            chosen, gen, pips = [], card.cost.generic, tuple(card.cost.pips)
            for i, m in enumerate(modes):
                spec = m.get("target_spec")
                if spec == "opp_creature" and not game.legal_creature_targets(me):
                    continue
                add = sc[i] if sc and i < len(sc) else (esc if chosen else None)
                g2 = gen + (add.generic if add else 0)
                p2 = pips + (tuple(add.pips) if add else ())
                if me.can_pay(Cost(g2, p2)):
                    chosen.append(i)
                    gen, pips = g2, p2
            return chosen or [0]
        pick = game.mode_pick_for(me, card) if hasattr(game, "mode_pick_for") else max(1, getattr(card, "mode_pick", 1))
        scored = []
        for i, m in enumerate(modes):
            spec = m.get("target_spec")
            ok = True
            if spec == "opp_creature":
                ok = bool(game.legal_creature_targets(me))
            elif spec == "opp_player":
                ok = bool(game.targetable_opponents(me))
            scored.append((1 if ok else -1, i))
        scored.sort(reverse=True)
        return sorted(i for _s, i in scored[:pick])

    def _engine_value(self, perm):
        """Bonus de 'motor': una criatura que genera ventaja repetida (robo, fichas,
        contadores, habilidades activadas, disparos recurrentes) es una amenaza aunque
        su cuerpo sea chico. Así la remoción apunta al MOTOR, no solo al cuerpo grande."""
        card = getattr(perm, "card", None)
        if card is None:
            return 0
        tags = getattr(card, "tags", set()) or set()
        v = 0
        if tags & {"engine", "draw", "ramp", "anthem"}:
            v += 8                                  # motor/valor explícito
        if getattr(card, "token_double", False) or getattr(card, "damage_double", None):
            v += 6                                  # dobladores: motores muy fuertes
        if getattr(card, "counter_modifier", None) is not None:
            v += 4                                  # dobladores de contadores
        # habilidades activadas o disparos recurrentes = ventaja repetible
        if getattr(card, "activated_abilities", ()) :
            v += 4
        trig = getattr(card, "triggers", None) or {}
        if any(k in trig for k in ("upkeep", "attack", "creature_enters",
                                   "end_step", "cast", "death")):
            v += 4
        return v

    def _threat_value(self, perm):
        """Cuán peligrosa es una criatura rival como objetivo de remoción: cuerpo,
        evasión/keywords, si es un MOTOR de valor, y si es el comandante (matarlo es
        lo más valioso) — no solo fuerza bruta."""
        v = perm.power * 2 + perm.toughness
        for k in ("flying", "trample", "deathtouch", "double_strike", "menace",
                  "lifelink", "unblockable"):
            if perm.has(k):
                v += 3
        v += self._engine_value(perm)       # el motor pesa aunque el cuerpo sea chico
        try:
            if perm.controller.is_commander(perm.card):
                v += 12             # el comandante es el objetivo de mayor valor
        except AttributeError:
            pass
        return v

    # predicados de los specs de permanente por tipo (destruir/exiliar/bounce)
    _PERM_SPEC_PRED = {
        "any_artifact": lambda pm: "artifact" in pm.card.types,
        "any_enchantment": lambda pm: "enchantment" in pm.card.types,
        "any_art_ench": lambda pm: bool({"artifact", "enchantment"} & pm.card.types),
        "any_planeswalker": lambda pm: pm.is_planeswalker(),
        "any_nonland": lambda pm: not pm.card.is_land(),
        "any_perm": lambda pm: True,
        "any_acel": lambda pm: pm.is_creature() or bool({"artifact", "enchantment", "land"} & set(pm.card.types)),
    }

    def _perm_target_rank(self, pm):
        """Prioridad de un permanente rival como objetivo de remoción. Rankea por
        PELIGRO real, no solo por coste: una criatura chica pero con evasión/letal
        (o el comandante) pesa más que un artefacto caro inofensivo."""
        cmc = pm.card.cost.cmc if pm.card.cost else 0
        if pm.is_creature():
            return self._threat_value(pm) + cmc          # cuerpo + keywords + comandante
        if pm.is_planeswalker():
            loy = getattr(pm, "loyalty", 0) or 0
            return 12 + loy + cmc                         # los PW son amenazas serias
        return cmc * 2                                    # motores caros (artef./ench.)

    def _perm_spec_targets(self, game, me, spec, count):
        """Objetivos para un spec de permanente: los del RIVAL primero (el más
        PELIGROSO), y sólo si no hay, los propios. Legal-target aware."""
        pred = self._PERM_SPEC_PRED[spec]
        opp = []
        for pm in [p for pl in game.players for p in pl.battlefield]:
            if not pred(pm) or not game.can_target(me, pm):
                continue
            if pm.controller is not me:
                opp.append(pm)
        if not opp:                           # el bot no se destruye lo propio
            return []
        opp.sort(key=self._perm_target_rank, reverse=True)
        return opp[:max(1, count)]

    def _spec_targets(self, game, me, spec, count):
        if spec == "ben_artifact":
            # poner contadores en un artefacto: el propio que más los aprovecha (station sin
            # completar, cartas que cuentan carga), si no ninguno
            def _want(pm):
                smax = getattr(pm.card, "station_max", 0) or 0
                ch = pm.counters.get("charge", 0)
                return (2 if smax and ch < smax else 1 if getattr(pm.card, "uses_charge", False) else 0,
                        pm.card.cost.cmc if pm.card.cost else 0)
            pool = [pm for pm in me.battlefield if "artifact" in pm.card.types and _want(pm)[0] > 0]
            pool.sort(key=_want, reverse=True)
            return pool[:max(1, count)]
        if spec == "ben_creature":
            mine = sorted(me.creatures(), key=lambda p: (p.power, p.toughness), reverse=True)
            return mine[:max(1, count)]
        if spec == "own_nonpilot":
            pool = [pm for pm in me.creatures() if not pm.has_subtype("Pilot")]
            pool.sort(key=lambda pm: (bool(pm.card.on_etb), not pm.is_token), reverse=True)
            return pool[:max(1, count)] if any(pm.card.on_etb for pm in pool) else []
        if spec == "own_nt_artifact":
            pool = [pm for pm in me.battlefield if "artifact" in pm.card.types and not pm.is_token]
            pool.sort(key=lambda pm: pm.card.cost.cmc if pm.card.cost else 0, reverse=True)
            return pool[:max(1, count)]
        if spec in self._PERM_SPEC_PRED:
            return self._perm_spec_targets(game, me, spec, count)
        if spec == "own_creature":
            mine = [c for c in me.creatures()]
            if not mine:
                return []
            mine.sort(key=lambda p: (p.power, p.toughness), reverse=True)
            return mine[:max(1, count)]
        if spec == "opp_creature":
            pool = game.legal_creature_targets(me)
            if not pool:
                return []
            pool.sort(key=lambda p: self._threat_value(p), reverse=True)
            return pool[:max(1, count)]
        if spec == "opp_player":
            opps = game.targetable_opponents(me)
            return [min(opps, key=lambda o: o.life)] if opps else []
        if spec == "own_perm":
            if not me.battlefield:
                return []
            return [max(me.battlefield,
                        key=lambda x: (x.card.cost.cmc if x.card.cost else 0))]
        return []

    def _maybe_foretell(self, game, me):
        for c in list(me.hand):
            if getattr(c, "foretell", None) is None:
                continue
            # solo si NO podemos lanzarla normal pero sí pagar el foretell {2}
            if not me.can_pay(c.cost) and me.can_pay(game.special_cost(me, c, "foretell", Cost(2, ()))):
                game.foretell_card(me, c)
                return

    # -- planificacion de mana ------------------------------------------- #
    def _land_colors(self, card, me):
        if card.produces is None:
            return set()
        try:
            return set(card.produces(None, me) or {})
        except Exception:  # noqa: BLE001
            return set()

    def _play_land(self, game, me):
        # jugar hasta el límite del turno (1 + 'additional land' de Exploration/Azusa…)
        while me.lands_played < game.land_limit(me):
            lands = [c for c in me.hand if c.is_land()]
            # tierras del cementerio / de la cima (Crucible, Courser): primero esas,
            # así la mano guarda sus tierras para después
            extra = game.extra_land_plays(me) if hasattr(game, "extra_land_plays") else []
            if extra:
                lands = extra + lands
            if not lands:
                return
            if self.level == "novato":
                game.play_land(me, lands[0])
                continue
            # colores que ya puedo producir
            have = set()
            for p in me.mana_sources():
                opts = p.card.produces(p, me) if p.card.produces else {}
                have |= set(opts or {})
            # preferir: agrega color nuevo, y entra sin tapear
            def key(c):
                adds_new = 1 if (self._land_colors(c, me) - have) else 0
                untapped = 0 if c.enters_tapped else 1
                return (adds_new, untapped)
            lands.sort(key=lambda c: (key(c), c in extra), reverse=True)
            if game.play_land(me, lands[0]) is False:
                return

    def _cast_ramp_first(self, game, me):
        ramp = [c for c in me.hand
                if not c.is_land() and "ramp" in c.tags and c.cost is not None]
        ramp.sort(key=lambda c: c.cost.cmc)
        for card in ramp:
            if card in me.hand and me.can_pay(card.cost):
                game.cast(me, card)

    def _reserve_mana(self, game, me):
        if not game.opponents(me):
            return 0
        reactive = [c for c in me.hand
                    if "counter" in c.tags and c.cost is not None]
        return min((c.cost.cmc for c in reactive), default=0)

    def _maybe_cast_commander(self, game, me):
        # con partners, cada comandante se considera por separado
        for cmd in list(getattr(me, "commanders", [me.commander_card])):
            self._maybe_cast_one_commander(game, me, cmd)

    def _maybe_cast_one_commander(self, game, me, cmd):
        if any(p.card is cmd for p in me.battlefield):
            return
        if not any(c is cmd for c in me.command) or cmd.cost is None:
            return
        pay_cost = Cost(generic=cmd.cost.generic + me.tax_for(cmd), pips=cmd.cost.pips)
        if not me.can_pay_for(pay_cost, cmd) and not self._float_mana_for(game, me, pay_cost, cmd):
            return
        # comandantes que QUIEREN otra criatura en mesa para rendir (p. ej. Omo, que
        # al entrar pone un contador 'everything' en una criatura objetivo, u otros
        # que buffan/targetean aliados): no malgastar su disparo de entrada sin blanco.
        # Se espera a tener otra criatura; pero no para siempre: pasado el turno 6
        # (o si ya tenemos buen maná) se lanza igual para no quedarse sin comandante.
        if self.level != "novato" and getattr(cmd, "needs_ally", False):
            others = [p for p in me.creatures()]
            if not others and game.turn < 7:
                return
        game.cast(me, cmd, from_command=True)

    def _ritual_for(self, game, me):
        """Lanza un ritual si el maná que deja permite lanzar un hechizo (o el
        comandante) que ahora no se puede pagar; los colores apuntan a ese coste."""
        for rit in [c for c in me.hand if _ritual_yield(game, me, c) is not None]:
            if rit not in me.hand or rit.cost is None:
                continue
            rc = game.effective_cost(me, rit)
            gain = (_ritual_yield(game, me, rit) or 0) - rc.cmc
            if gain <= 0 or not me.can_pay_for(rc, rit):
                continue
            room = me.available_mana() + gain
            wants = [(c, game.effective_cost(me, c)) for c in me.hand
                     if c is not rit and not c.is_land() and c.cost is not None and _ritual_yield(game, me, c) is None
                     and game.aura_has_host(me, c) and self.score(game, me, c) > 0]
            wants += [(c, Cost(c.cost.generic + me.tax_for(c), c.cost.pips)) for c in me.command
                      if me.is_commander(c) and c.cost is not None
                      and not any(pm.card is c for pm in me.battlefield)]
            wants = [(c, k) for c, k in wants if k.cmc <= room and not me.can_pay_for(k, c)]
            if not wants:
                continue
            tgt, tcost = max(wants, key=lambda w: (w[1].cmc, self.score(game, me, w[0]) if w[0] in me.hand else 9))
            me._mana_want = tcost
            try:
                if not game.cast(me, rit):
                    continue
                game.resolve_stack()
            finally:
                me._mana_want = None
            return

    def _float_mana_for(self, game, me, cost, obj=None) -> bool:
        """No alcanza para `cost`: activar una habilidad de maná que deja maná flotante
        (Selvala: "{G}, {T}: Add X mana…", con `mana_yield`) si con eso alcanza.
        Los colores los elige Player.choose_mana_colors mirando este coste."""
        if cost is None:
            return False
        for perm in list(me.battlefield):
            for j, ab in enumerate(getattr(perm.card, "activated_abilities", ()) or ()):
                if not (ab.get("mana_ab") or ab.get("mana_ability")) or ab.get("mana_yield") is None:
                    continue
                if ab.get("tap") and (perm.tapped or (perm.is_creature() and perm.summoning_sick
                                                       and not perm.has("haste"))):
                    continue
                acost = ab.get("cost")
                y = ab["mana_yield"](game, perm) or 0
                lost = (max((me.produced(perm) or {0: 0}).values()) if ab.get("tap") and perm in me.mana_sources()
                        else 0)
                if y <= (acost.cmc if acost else 0) + lost or not me.can_pay(acost, exclude={perm}):
                    continue
                if me.available_mana() - (acost.cmc if acost else 0) - lost + y < cost.cmc:
                    continue
                me._mana_want = cost
                try:
                    ok = game.activate_ability(perm, j)
                finally:
                    me._mana_want = None
                if ok and me.can_pay_for(cost, obj):
                    return True
        return False

    def _castable_spells(self, game, me):
        return [c for c in list(me.hand)
                if not c.is_land() and c.cost is not None and game.aura_has_host(me, c)]

    def choose_targets(self, game, me, card):
        prev = getattr(game, "_targeting_src", None)
        game._targeting_src = card
        try:
            return self._choose_targets_impl(game, me, card)
        finally:
            game._targeting_src = prev

    def _choose_targets_impl(self, game, me, card):
        spec = getattr(card, "target_spec", None)
        if spec in self._PERM_SPEC_PRED:
            return self._perm_spec_targets(game, me, spec,
                                           max(1, getattr(card, "target_count", 1)))
        if spec == "own_creature":
            mine = [c for c in me.creatures()]
            if not mine:
                return []
            n = max(1, getattr(card, "target_count", 1))
            if "_blink_effect" in getattr(getattr(card, "on_cast_resolve", None), "__qualname__", ""):
                # parpadeo: la que más gana re-entrando (su ETB), no la más grande
                srcs = {id(x) for x in (getattr(game, "_trigger_source", None), getattr(game, "_etb_perm", None),
                                        getattr(game, "_stack_src", None)) if x is not None}
                mine = [p for p in mine if id(p) not in srcs and id(p.card) not in srcs]
                if not mine:
                    return []
                mine.sort(key=lambda p: (p.card.on_etb is not None, p.card.cost.cmc if p.card.cost else 0),
                          reverse=True)
                return mine[:n]
            mine.sort(key=lambda p: (p.power, p.toughness), reverse=True)
            return mine[:n]
        if spec == "opp_creature":
            pool = game.legal_creature_targets(me)
            if not pool:
                return []
            n = max(1, getattr(card, "target_count", 1))
            pool.sort(key=lambda p: self._threat_value(p), reverse=True)
            return pool[:n]           # las N más amenazantes (no solo las más grandes)
        if spec == "opp_player":
            opps = game.targetable_opponents(me)
            return [min(opps, key=lambda o: o.life)] if opps else []
        if spec == "own_perm":
            mine = [pm for pm in me.battlefield if pm.card.on_etb] or me.battlefield
            if not mine:
                return []
            return [max(mine, key=lambda x: (x.card.cost.cmc if x.card.cost else 0))]
        return []

    def _activate_planeswalkers(self, game, me):
        for perm in list(me.battlefield):
            if not perm.is_planeswalker() or perm.activated_this_turn:
                continue
            abils = perm.loyalty_abils()[0]
            if not abils or perm.aura_flag("aura_no_activate"):
                continue
            idx = self._pick_loyalty(game, me, perm)
            if idx is not None:
                game.activate_loyalty(perm, idx)

    def _pick_loyalty(self, game, me, perm):
        """Qué habilidad de lealtad usar: la definitiva si llega; remoción/barrida si
        hay una amenaza que la justifique; si el planeswalker está en peligro, la de
        +; si no, la + con efecto. Nunca una habilidad que el motor no simula (salvo
        que sea la única forma de subir lealtad)."""
        abils, texts = perm.loyalty_abils()
        texts = list(texts)
        loy = perm.counters.get("loyalty", 0)
        opps = [o for o in game.opponents(me) if not o.lost]
        threats = [pm for o in opps for pm in o.battlefield
                   if (pm.is_creature() and pm.power >= 3) or pm.is_planeswalker()]
        danger = sum(pm.power for o in opps for pm in o.battlefield if pm.is_creature() and not pm.tapped)
        cand = []
        for i, (cost, eff) in enumerate(abils):
            if getattr(cost, "is_x", False):      # "−X": vale lo que el bot elegiría
                _xa = getattr(eff, "_x_auto", None)
                cost = -(_xa(game, me, perm) if _xa is not None else 0)
                if cost >= 0:
                    continue
            if loy + cost < 0:
                continue
            txt = (texts[i] if i < len(texts) else "").lower()
            score = 0.0
            if eff is None:
                score -= 50 if cost < 0 else 5      # no la simulamos: no gastar lealtad en nada
            if cost <= -6:
                score += 100                        # la definitiva: casi siempre gana
            elif cost < 0:
                removal = any(w in txt for w in ("destroy", "exile", "damage", "sacrifice", "return target"))
                if removal and threats:
                    score += 30 + 3 * len(threats)
                elif removal:
                    score -= 20                     # remoción sin blanco que valga la pena
                if loy + cost <= 0:
                    score -= 25                     # el planeswalker muere
                score += 4                          # otras − (fichas, robo…) valen algo
            else:
                score += 10 + 2 * cost
                if danger >= loy:
                    score += 15                     # en peligro: subir lealtad
            cand.append((score, -i, i))
        if not cand:
            return None
        best = max(cand)
        return best[2]

    # -- respuesta con instantaneos --------------------------------------- #
    def respond(self, game, me, top):
        if self.level == "novato":
            return False  # el novato no responde
        if getattr(top, "controller", None) is me:
            return False
        if getattr(top, "kind", "spell") != "spell":
            # habilidad/disparo rival: Stifle y similares (apuntan a habilidades)
            return self._respond_to_ability(game, me, top)
        card = getattr(top, "source", None)
        if card is None or not hasattr(card, "types") or card.is_land():
            return False
        worth = bool(card.types & {"creature", "planeswalker"}) or \
            bool(card.tags & {"engine", "wipe", "removal"})
        if not worth:
            return False
        # solo contrahechizos que apuntan a un HECHIZO (Stifle y similares apuntan a
        # habilidades: lanzados contra un hechizo, la carta se perdía de la pila)
        counter = next((c for c in me.hand
                        if "counter" in c.tags and me.can_pay(c.cost)
                        and (getattr(c, "target_spec", None) == "stack_spell"
                             or (getattr(c, "etb_counter_spell", False) and "flash" in (c.keywords or ())))
                        and (getattr(c, "counter_filter", None) is None
                             or c.counter_filter(card))), None)
        if counter is not None and game._uncounterable(top, card):
            return False
        if counter is None:
            return False
        game.cast(me, counter, targets=[top])
        return True

    def _respond_to_ability(self, game, me, top):
        """Contrarrestar una habilidad rival (Stifle) si me afecta: apunta a algo mío
        o a mí, o viene de un motor/remoción del rival."""
        stifle = next((c for c in me.hand
                       if getattr(c, "target_spec", None) == "stack_ability"
                       and c.cost is not None
                       and me.can_pay(game.effective_cost(me, c))), None)
        if stifle is None:
            return False
        hits_me = any(t is me or getattr(t, "controller", None) is me
                      for t in (getattr(top, "targets", None) or []))
        src = getattr(top, "source", None)
        src_card = getattr(src, "card", src)
        tags = getattr(src_card, "tags", set()) or set()
        if not (hits_me or tags & {"removal", "wipe", "engine"}):
            return False
        game.cast(me, stifle, targets=[top])
        return True

    def respond_copy(self, game, me, top):
        """Copiar el PROPIO hechizo del tope con un Fork/Twincast si vale la pena."""
        if self.level == "novato":
            return False
        if getattr(top, "kind", "spell") != "spell":
            return False          # respond_copy solo copia HECHIZOS
        src = getattr(top, "source", None)
        if src is None or not hasattr(src, "types"):
            return False
        # no copiar counters ni otras copias (evita bucles y jugadas inútiles)
        if getattr(src, "target_spec", None) == "stack_spell" or (src.tags & {"counter"}):
            return False
        if not ({"instant", "sorcery"} & src.types):
            return False
        # solo hechizos "buenos" con efecto: remoción, dirigidos, motores, modales
        worth = bool(src.tags & {"removal", "targeted", "engine", "modal"}) \
            or (src.on_cast_resolve is not None and not (src.tags & {"wipe"}))
        if not worth:
            return False
        copier = next((c for c in me.hand
                       if getattr(c, "target_spec", None) == "stack_spell"
                       and "counter" not in c.tags
                       and getattr(c, "on_cast_resolve", None) is not None
                       and me.can_pay(c.cost)), None)
        if copier is None:
            return False
        game.cast(me, copier, targets=[top])
        return True

    def _ability_worth_copying(self, top):
        """Heurística: vale copiar una habilidad si es DIRIGIDA (remoción/quema/
        robo: tiene objetivos) o si su fuente tiene tags de motor/ramp/robo."""
        if getattr(top, "targets", None):
            return True
        src = getattr(top, "source", None)
        tags = getattr(src, "tags", set()) or set()
        return bool(tags & {"removal", "engine", "ramp", "draw"})

    def respond_ability(self, game, me, top):
        """A3: copiar la PROPIA habilidad del tope con un permanente 'copiar
        habilidad' (Strionic) si vale la pena. Una sola vez por habilidad."""
        if self.level == "novato":
            return False
        if getattr(top, "kind", "spell") not in ("ability", "trigger"):
            return False
        if getattr(top, "is_copy_ability", False) or getattr(top, "copied", False):
            return False
        if str(getattr(top, "label", "")).startswith("copy:"):
            return False
        if getattr(top, "controller", None) is not me:
            return False          # solo copiamos habilidades propias
        if not self._ability_worth_copying(top):
            return False
        for perm in list(me.battlefield):
            for j, ab in enumerate(getattr(perm.card, "activated_abilities", ()) or ()):
                if not ab.get("is_copy_ability"):
                    continue
                if ab.get("tap") and perm.tapped:
                    continue
                if not me.can_pay(ab.get("cost")):
                    continue
                top.copied = True     # marcar antes de activar (evita bucle)
                game.activate_ability(perm, j, targets=[top])
                return True
        return False

    # -- mulligan --------------------------------------------------------- #
    def should_mulligan(self, hand, player=None):
        if getattr(player, "experto", False):
            return False                 # el Experto ya arrancó con su mano ideal
        lands = sum(1 for c in hand if c.is_land())
        if self.level == "novato":
            return lands == 0            # el novato casi siempre se queda
        if lands <= 1:
            return True                  # mano trabada de mana: siempre mulligan
        # exceso de tierras: solo si el mazo NO es mayoritariamente tierras
        # (los decks inflados con relleno de basicas NO deben re-mulliganear a 4)
        if player is not None:
            cards = player.hand + player.library
            total = len(cards) or 1
            deck_lands = sum(1 for c in cards if c.is_land())
            return lands >= 6 and (deck_lands / total) < 0.5
        return lands >= 6

    # -- descarte --------------------------------------------------------- #
    def choose_discard(self, game, me):
        if self.level == "novato":
            return me.hand[-1]           # descarta la ultima, sin pensar
        extra_lands = [c for c in me.hand if c.is_land()]
        if len(me.lands()) >= 5 and extra_lands:
            return extra_lands[-1]
        return min(me.hand, key=lambda c: self.score(game, me, c))

    def _attack_target(self, me, opps, atk_power):
        """A quién atacar en multijugador. No siempre al de menos vida (eso fijaba
        el foco en el jugador que recibía daño primero). Prioriza:
        1) rematar a un rival que probablemente puedo matar YA (menos vida primero);
        2) si no, el rival MÁS INDEFENSO (menos bloqueadores sin girar), y recién de
           desempate la vida más baja. Así un rival con el campo vacío se vuelve el
           objetivo natural en vez del jugador humano.
        El novato se mantiene simple (siempre al de menos vida)."""
        if self.level == "novato" or not opps:
            return min(opps, key=lambda o: o.life) if opps else None

        def defense(o):
            bl = [c for c in o.creatures() if not c.tapped and not getattr(c, "cant_block", False)]
            return len(bl), sum(max(1, c.toughness) for c in bl)

        # 1) remate: rivales a los que el daño que pasa (aprox) alcanza su vida
        killable = [o for o in opps if atk_power - defense(o)[1] >= o.life]
        if killable:
            return min(killable, key=lambda o: o.life)
        # 2) entre los menos defendidos, apuntar al ARQUIENEMIGO (el que va ganando)
        rank = self._threat_rank(opps)
        return min(opps, key=lambda o: (defense(o)[0], rank[id(o)], defense(o)[1]))

    # -- ataque ----------------------------------------------------------- #
    def declare_attackers(self, game, me):
        plan = self._declare_attackers_heur(game, me)
        if self.adv and self.tune.get("sim", True) and not getattr(game, "_sim", False):
            plan = self._sim_pick_attack(game, me, plan)
        return plan

    # -- simulación de jugadas (Avanzado/Experto) ------------------------- #
    @staticmethod
    def _sim_clone(game):
        """Copia liviana del juego para simular: comparte las cartas que no están en
        juego (biblioteca/cementerio/exilio) y apaga la interacción con el humano."""
        import copy as _cp
        memo = {}
        for p in game.players:
            for z in (p.library, p.graveyard, p.exile):
                for c in z:
                    memo[id(c)] = c
        memo[id(getattr(game, "log_lines", None))] = []
        for _hook in ("reaction_check", "cascade_target_hook", "trace_hook"):
            _h = getattr(game, _hook, None)
            if _h is not None:
                memo[id(_h)] = None             # nada de la capa interactiva en el clon
        g2 = _cp.deepcopy(game, memo)
        g2._sim = True
        g2.interactive_human = None
        g2._pending_choice = None
        g2.choice_queue = []
        g2.log = (lambda *a, **k: None)
        for p in g2.players:
            if p.policy is None:
                p.policy = Policy("intermedio")
        return g2

    @staticmethod
    def _sim_eval(g2, me2):
        """Posición de `me2` frente a sus rivales al final de la simulación."""
        def val(p):
            if p.lost:
                return -60.0
            board = sum(max(0, c.power) + max(0, c.toughness) for c in p.creatures())
            pws = sum(pm.counters.get("loyalty", 0) for pm in p.battlefield if pm.is_planeswalker())
            lands = sum(1 for pm in p.battlefield if pm.card.is_land())
            return min(p.life, 60) + 0.6 * board + 1.5 * len(p.hand) + 0.8 * lands + 1.0 * pws - 2 * p.poison
        opps = [o for o in g2.players if o is not me2]
        if not opps:
            return val(me2)
        ov = [val(o) for o in opps]
        return val(me2) - 0.5 * max(ov) - 0.5 * (sum(ov) / len(ov))

    def _sim_plan_value(self, game, me, plan):
        try:
            g2 = self._sim_clone(game)
            idx = game.players.index(me)
            me2 = g2.players[idx]
            by_uid = {pm.uid: pm for pl in g2.players for pm in pl.battlefield}
            plan2 = []
            for atk, d in plan:
                a2 = by_uid.get(atk.uid)
                if a2 is None:
                    continue
                d2 = (g2.players[game.players.index(d)] if hasattr(d, "life") else by_uid.get(d.uid))
                if d2 is not None:
                    plan2.append((a2, d2))
            if plan2:
                g2._resolve_combat(me2, plan2)
            g2.sba()
            n = len(g2.players)
            for k in range(1, min(n, 1 + self._sim_rollout())):   # turnos rivales simulados (contraataque)
                if len(g2.alive()) <= 1 or me2.lost:
                    break
                g2.turn += 1
                g2.active_index = (idx + k) % n
                if g2.ap().lost:
                    continue
                g2.run_turn()
                g2.sba()
            return self._sim_eval(g2, me2)
        except Exception:  # noqa: BLE001
            return None

    def _sim_rollout(self):
        """Cuántos turnos rivales simula tras su ataque: Experto la ronda completa,
        Avanzado solo el del rival siguiente."""
        return int(self.tune.get("sim_rollout", 9 if self.level == "experto" else 1))

    def _sim_pick_attack(self, game, me, plan):
        """Arma planes alternativos de ataque, los simula y elige el mejor."""
        saved = dict(self.tune)
        cands = [("heur", plan)]
        try:
            for name, tw in (("agresivo", {"no_free_death": False, "keep_thresh": 99.0}),
                             ("evasivo", {"evasion_aware": True}),
                             ("conservador", {"crackback": True, "trade_up": True})):
                self.tune = dict(saved, **tw)
                cands.append((name, self._declare_attackers_heur(game, me)))
        finally:
            self.tune = saved
        forced = [(a, d) for a, d in plan if a.goaded or a.must_attack]
        cands.append(("ninguno", forced))
        seen, uniq = set(), []
        for name, pl in cands:
            key = tuple(sorted((a.uid, id(d)) for a, d in pl))
            if key not in seen:
                seen.add(key)
                uniq.append((name, pl))
        if len(uniq) <= 1:
            return plan
        import time as _t
        t0 = _t.time()
        budget = float(self.tune.get("sim_budget", 1.2))   # segundos por decisión (navegador: más lento)
        best, best_v = plan, None
        for name, pl in uniq:
            if best_v is not None and _t.time() - t0 > budget:
                break                               # sin tiempo: me quedo con lo mejor hasta acá
            v = self._sim_plan_value(game, me, pl)
            if v is not None:
                # presión: a igualdad, atacar; y cuanto más avanza la partida, más vale
                # empujar (evita mesas de Avanzados que se guardan todos y empatan)
                rnd = game.turn / max(1, len(game.players))
                _ex = self.level == "experto"
                v += (self.tune.get("press_k", 0.3 if _ex else 0.15) + self.tune.get("press_t", 0.08 if _ex else 0.03)
                      * rnd) * \
                    sum(max(0, a.power) for a, _d in pl)
            if v is not None and (best_v is None or v > best_v + 0.01):
                best, best_v = pl, v
        return best

    def _declare_attackers_heur(self, game, me):
        opps = game.opponents(me)
        if not opps:
            return []
        # solo atacar con criaturas que hacen daño (>0): mandar una 0/x no aporta
        # y solo la expone a morir.
        _fa = any(getattr(pm.card, "forced_attack", None) == "all" or (
            getattr(pm.card, "forced_attack", None) == "opp" and pl is not me) or (
            getattr(pm.card, "forced_attack", None) == "own" and pl is me) or (
            getattr(pm.card, "forced_attack", None) == "enchanted" and getattr(pm, "enchanting_player", None) is me)
            for pl in game.players for pm in pl.battlefield)
        forced = [p for p in me.creatures() if p.can_attack()
                  and (p.goaded or p.must_attack or _fa
                       or getattr(p.card, "attacks_each_combat", False)
                       or p.aura_flag("aura_must_attack"))]
        attackers = [p for p in me.creatures() if p.can_attack() and p.power > 0]
        for p in forced:               # goad/obligación: deben atacar aunque no convenga
            if p not in attackers:
                attackers.append(p)
        if not attackers:
            return []
        atk_power = sum(a.power for a in attackers)
        target = self._attack_target(me, opps, atk_power)
        pws = [perm for o in opps for perm in o.battlefield
               if perm.is_planeswalker()]

        keep = 0
        if self.level != "novato":
            # no atacar con todo si un tercero amenaza (guardar bloqueadores).
            # AVANZADO es más agresivo: solo se reserva ante una amenaza casi letal
            # (0.9 de su vida); intermedio es más cauto (0.6).
            max_other = max((sum(c.power for c in o.creatures())
                             for o in opps if o is not target), default=0)
            attackers.sort(key=lambda c: c.power, reverse=True)
            thresh = (self.tune.get("keep_thresh", 0.9) if self.adv else 0.6)
            if max_other >= me.life * thresh:
                keep = max(1, len(attackers) // 3)
        sending = attackers[:len(attackers) - keep] if keep else attackers
        sending = list(sending)
        # avanzado: contraataque. Si lo que los rivales pueden mandarme el próximo turno
        # (su poder en mesa) me mataría con lo que dejo en casa, me guardo bloqueadores.
        if self.adv and self.tune.get("crackback", False) and sending:
            def _crack():
                return max((sum(max(0, c.power) for c in o.creatures()) for o in opps), default=0)
            home = [c for c in me.creatures() if c not in sending]
            soak = sum(1 for c in home)
            danger = _crack() - sum(max(0, c.toughness) for c in home)
            while sending and danger >= me.life:
                back = min((a for a in sending if a not in forced), key=lambda a: a.power, default=None)
                if back is None:
                    break
                sending.remove(back)
                danger -= max(0, back.toughness)
        # avanzado: no mandar una criatura a morir gratis (un bloqueador rival la
        # mata y sobrevive, y ella no mata a nadie), salvo obligación.
        if self.adv and self.tune.get("no_free_death", True):
            _evas = self.tune.get("evasion_aware", False)

            def _blockable(b, atk):
                if not _evas:
                    return True
                if atk.has("unblockable"):
                    return False
                if atk.has("flying") and not (b.has("flying") or b.has("reach")):
                    return False
                try:
                    return game._can_block_evasion(atk, b)
                except Exception:  # noqa: BLE001
                    return True

            def dies_for_free(atk):
                for b in target.creatures():
                    if b.tapped or getattr(b, "cant_block", False) or not _blockable(b, atk):
                        continue
                    b_kills = b.power >= atk.toughness or (b.has("deathtouch") and b.power > 0)
                    b_survives = b.toughness > atk.power and not atk.has("deathtouch")
                    atk_kills = atk.power >= b.toughness or (atk.has("deathtouch") and atk.power > 0)
                    if b_kills and b_survives and not atk_kills:
                        return True
                return False
            sending = [a for a in sending if a in forced or not dies_for_free(a)]
        for p in forced:               # nunca dejar en casa a un atacante obligado
            if p not in sending:
                sending.append(p)

        # repartir los atacantes entre los rivales (no todos a uno): se satura al más
        # indefenso y el excedente derrama al siguiente. El novato sigue mandando todo
        # a un solo objetivo.
        if self.level == "novato" or len(opps) == 1:
            assign = {a.uid: target for a in sending}
        else:
            assign = self._distribute_attackers(me, sending, opps, atk_power)

        result = []
        local = {}                      # índice de atacantes por rival, para alternar
        for atk in sending:
            o = assign.get(atk.uid, target)
            o_pws = [perm for perm in o.battlefield if perm.is_planeswalker()]
            k = local.get(id(o), 0)
            local[id(o)] = k + 1
            # planeswalker rival PELIGROSO (lealtad alta, cerca de su definitiva):
            # lo hacemos VULNERABLE concentrándole ataques para bajarlo/matarlo antes
            # de que ultee, en vez de solo alternar la mitad.
            danger_pw = None
            if o_pws and self.level != "novato":
                hot = [pw for pw in o_pws if pw.counters.get("loyalty", 0) >= 5]
                if hot:
                    danger_pw = max(hot, key=lambda pw: pw.counters.get("loyalty", 0))
            if danger_pw is not None:
                result.append((atk, danger_pw))
            elif o_pws and self.level != "novato" and k % 2 == 1:
                # presión mixta jugador/planeswalker cuando el PW no es urgente
                result.append((atk, o_pws[(k // 2) % len(o_pws)]))
            else:
                result.append((atk, o))
        return result

    def _distribute_attackers(self, me, sending, opps, atk_power):
        """Reparte los atacantes entre los rivales en vez de mandarlos todos a uno.
        - A un rival REMATABLE se le asignan los que hagan falta para cubrir su vida.
        - El resto se reparte con una CUOTA JUSTA por rival (≈ parejo), enrutando por
          el soak (resistencia de bloqueadores sin girar) para preferir dónde conecta.
        Así, con tablero amplio, se presiona a varios rivales y no solo al humano."""
        def defense(o):
            return sum(max(1, c.toughness) for c in o.creatures()
                       if not c.tapped and not getattr(c, "cant_block", False))

        def could_die(atk, o):
            # ¿algún bloqueador sin girar del rival mataría a este atacante?
            for b in o.creatures():
                if b.tapped or getattr(b, "cant_block", False):
                    continue
                bhas = getattr(b, "has", lambda _k: False)
                if b.power >= atk.toughness or (bhas("deathtouch") and b.power > 0):
                    return True
            return False

        killable = {id(o) for o in opps if atk_power - defense(o) >= o.life}
        rank = self._threat_rank(opps)                      # 0 = arquienemigo
        # orden de preferencia: rematables primero, luego menos defensa, luego líder
        order = sorted(opps, key=lambda o: (0 if id(o) in killable else 1,
                                            defense(o), rank[id(o)]))
        soak = {id(o): defense(o) for o in opps}
        need = {id(o): o.life + defense(o) for o in opps}   # daño para asegurar letal
        count = {id(o): 0 for o in opps}
        committed = {id(o): 0 for o in opps}
        fair = max(1, -(-len(sending) // len(opps)))        # ceil: cuota pareja por rival
        # avanzado concentra: al ARQUIENEMIGO le da cuota doble antes de desbordar,
        # para cerrarle la partida al que va ganando en vez de repartir parejo.
        arch = next((o for o in opps if rank[id(o)] == 0), None)
        fair_of = {id(o): (fair * 2 if (self.adv and o is arch and self.tune.get("arch_focus", True))
                           else fair)
                   for o in opps}
        assign = {}
        for atk in sorted(sending, key=lambda c: c.power, reverse=True):
            def key(o, atk=atk):
                # un rival queda 'saturado' al asegurar su remate (rematables) o al
                # llegar a su cuota (no rematables); entonces desborda al próximo.
                # Pero nunca derrama a un rival donde el atacante moriría pudiendo pegar
                # gratis en otro: ese cambio desfavorable va último.
                if id(o) in killable:
                    satisfied = committed[id(o)] >= need[id(o)]
                else:
                    satisfied = count[id(o)] >= fair_of[id(o)]
                return (could_die(atk, o), satisfied,
                        max(0, soak[id(o)]), order.index(o))
            best = min(order, key=key)
            assign[atk.uid] = best
            count[id(best)] += 1
            committed[id(best)] += atk.power
            soak[id(best)] = max(0, soak[id(best)] - atk.power)
        return assign

    # -- bloqueo ---------------------------------------------------------- #
    def declare_blockers(self, game, me, incoming):
        blockers = [p for p in me.creatures() if not p.tapped and not p.cant_block]
        if not blockers:
            return []
        life_incoming = sum(a.power for a in incoming if a.attacking is me)

        if self.level == "novato":
            # solo bloquea si el dano al jugador seria letal, y sin criterio
            if life_incoming < me.life:
                return []
            result = []
            used = set()
            for atk in incoming:
                b = next((x for x in blockers if x.uid not in used), None)
                if b is None:
                    break
                used.add(b.uid)
                result.append((atk, b))
            return result

        def can_block(b, atk):
            if atk.has("unblockable"):
                return False
            if atk.has("flying") and not (b.has("flying") or b.has("reach")):
                return False
            return game._can_block_evasion(atk, b)

        def kills(b, atk):    # ¿b mata a atk? deathtouch: con 1 alcanza
            return b.power >= atk.toughness or (b.has("deathtouch") and b.power > 0)

        def survives(b, atk):  # ¿b sobrevive al atacante? deathtouch: nunca
            return b.toughness > atk.power and not atk.has("deathtouch")

        result = []
        used = _BlockUses()
        threats = sorted(incoming, key=lambda a: -a.power)
        lethal = life_incoming >= me.life
        # golpe serio aunque no letal: te saca >=1/3 de la vida, o te deja bajo (<=12)
        pressured = (life_incoming * 3 >= me.life) or (me.life - life_incoming <= 12)

        def expendable(b):
            # fichas y criaturas chiquitas: fodder ideal para chump/gang
            return b.is_token or (b.power <= 1 and not b.card.keywords)

        for atk in threats:
            avail = [b for b in blockers if used.free(b) and can_block(b, atk)]
            need = 2 if atk.has("menace") else 1     # amenaza: hacen falta 2+
            if len(avail) < need:
                continue
            # 1) bloqueo GRATIS: mata al atacante y sobrevive (no pierdo pieza)
            safe = next((b for b in avail if kills(b, atk) and survives(b, atk)), None)
            if safe is not None and need == 1:
                result.append((atk, safe))
                used.add(safe)
                continue
            # 1b) avanzado: CAMBIO favorable (mi bloqueador mata al atacante y vale menos)
            if self.adv and self.tune.get("trade_up", False) and need == 1:
                def _val(x):
                    return x.power + x.toughness + (x.card.cost.cmc if x.card.cost else 0) + \
                        (6 if x.controller.is_commander(x.card) else 0)
                tr = sorted((b for b in avail if kills(b, atk) and _val(b) < _val(atk)), key=_val)
                if tr:
                    result.append((atk, tr[0]))
                    used.add(tr[0])
                    continue
            big = atk.power >= 3 or atk.has("flying") or atk.has("trample")
            # 2) GANG para MATAR una amenaza grande, perdiendo lo mínimo (fodder primero).
            if big:
                pool = sorted(avail, key=lambda x: (not expendable(x), x.power))
                pick, dmg = [], 0
                for b in pool:
                    pick.append(b)
                    dmg += b.power
                    if len(pick) >= need and dmg >= atk.toughness:
                        break
                kills_it = dmg >= atk.toughness or any(x.has("deathtouch") and x.power > 0 for x in pick)
                # vale la pena si lo mata y solo arriesgamos fodder, o estamos presionados
                if kills_it and len(pick) >= need and (
                        all(expendable(b) or survives(b, atk) for b in pick) or pressured):
                    for b in pick:
                        result.append((atk, b))
                        used.add(b)
                    continue
            # 3) CHUMP con fodder (tokens) ante una amenaza grande bajo presión/letal.
            #    con arrolladora, el chump no frena el derrame salvo que lo mate.
            if (lethal or pressured) and big:
                fodder = [b for b in avail if expendable(b)]
                chump = fodder[:need] if len(fodder) >= need else avail[:need]
                if len(chump) >= need and not (
                        atk.has("trample") and sum(b.power for b in chump) < atk.toughness):
                    for b in chump:
                        result.append((atk, b))
                        used.add(b)

        # 4) SUPERVIVENCIA: si lo que queda sin bloquear me mata (vida, daño de
        #    comandante o veneno), chump-bloquear lo que más pega hasta no morir.
        #    Antes solo se bloqueaban atacantes "grandes": 5 criaturas 2/2 mataban
        #    a un jugador con 10 de vida y bloqueadores libres.
        blocked = {id(a) for a, _b in result}
        if self._unblocked_lethal(game, me, incoming, blocked):
            for atk in sorted(incoming, key=lambda a: -a.power):
                if id(atk) in blocked:
                    continue
                need = 2 if atk.has("menace") else 1
                avail = [b for b in blockers if used.free(b) and can_block(b, atk)]
                if len(avail) < need:
                    continue
                if atk.has("trample") and sum(b.toughness for b in avail[:need]) <= 0:
                    continue
                avail.sort(key=lambda x: (not expendable(x), x.power + x.toughness))
                for b in avail[:need]:
                    result.append((atk, b))
                    used.add(b)
                blocked.add(id(atk))
                if not self._unblocked_lethal(game, me, incoming, blocked):
                    break
        return result

    @staticmethod
    def _unblocked_lethal(game, me, incoming, blocked):
        """¿Los atacantes NO bloqueados que vienen a mí me eliminan este combate?"""
        dmg, poison, cmdr = 0, me.poison, {}
        for a in incoming:
            if id(a) in blocked or a.attacking is not me:
                continue
            p = max(0, a.power) * (2 if a.has("double_strike") else 1)
            if a.has("infect"):
                poison += p
                continue
            dmg += p
            if a.has("toxic"):
                poison += getattr(a.card, "toxic_n", 1)
            owner = game.commander_owner(a.card)
            if owner is not None:
                k = game.cmdr_key(owner, a.card)
                cmdr[k] = cmdr.get(k, me.cmdr_damage.get(k, 0)) + p
        return (dmg >= me.life or poison >= 10
                or any(v >= 21 for v in cmdr.values()))


class ControlledPolicy:
    """Sorin Markov −7 / Mindslaver: un bot controla el turno de otro jugador.
    Juega ESE turno a favor de quien controla: no le hace bajar tierras ni lanzar
    nada útil, solo una barrida si le duele más a la víctima que al controlador,
    y ataca con todo a OTRO rival (si hay) dejando a la víctima descubierta."""

    def __init__(self, base, controller):
        self.base = base
        self.controller = controller

    def __getattr__(self, k):
        return getattr(self.base, k)

    def main_phase(self, game, me, second: bool = False):
        if second:
            return

        def val(pl):
            return sum(pm.power + pm.toughness for pm in pl.creatures())
        if val(me) <= val(self.controller):
            return
        for c in list(me.hand):
            if "wipe" in (c.tags or set()) and c.cost is not None and me.can_pay(game.effective_cost(me, c)):
                game.log(f"{self.controller.name} le hace lanzar {c.name} a {me.name}")
                game.cast(me, c)
                return

    def declare_attackers(self, game, me):
        others = [o for o in game.opponents(me) if o is not self.controller and not o.lost]
        if not others:
            return []
        tgt = max(others, key=lambda o: sum(pm.power for pm in o.creatures() if not pm.tapped))
        return [(pm, tgt) for pm in me.creatures() if pm.can_attack()]

    def choose_blockers(self, game, me, *a, **k):
        return []
