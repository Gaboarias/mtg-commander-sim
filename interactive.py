"""Partida interactiva: un humano vs el sistema (Fase 2).

Conduce un `Game` paso a paso. El humano maneja SU turno (jugar tierra, lanzar,
atacar, terminar); los oponentes juegan solos con su política. En los turnos
rivales, la política del humano resuelve bloqueos y respuestas automáticamente
(simplificación del MVP: el humano todavía no elige bloqueos).

Es Python puro y sin red: corre igual en un test headless y dentro de Pyodide
en el navegador. La capa web solo llama a estos métodos y dibuja `state()`.
"""
from __future__ import annotations

import copy
import run
import carddesc
from engine import Game, Cost, ReactionPause, HumanChoicePause


class _Paused(Exception):
    """Interna: el flujo de combate abrió una ventana/decisión del humano y guardó
    cómo seguir; corta el tramo síncrono en curso."""


def _sick(pm):
    """¿Criatura con mareo de invocación (no puede usar habilidades de {T})?"""
    return pm.is_creature() and pm.summoning_sick and not pm.has("haste")


def _fast(c, g=None) -> bool:
    """¿Se puede lanzar a velocidad de instantáneo? (instantáneo, destello,
    'as though it had flash' con coste extra / sacrificio, o destello otorgado)."""
    return ("instant" in c.types) or ("flash" in c.keywords) \
        or getattr(c, "flash_tax", None) is not None or getattr(c, "flash_sac", False) \
        or (g is not None and g.flash_granted(c)) \
        or (g is not None and getattr(c, "offering_sub", None) is not None
            and g.interactive_human is not None and g.offering_option(g.interactive_human, c) is not None)


def _sync_retry(meth):
    """Acción del humano que empieza en un punto "quieto" (su fase principal, sin
    decisiones pendientes). Si en medio un efecto de reemplazo necesita SU decisión
    antes de que el evento ocurra (`Game.sync_choice`: Jinnie Fay, Esix), se
    restaura el estado previo a la acción, se pregunta y la acción se repite con
    la respuesta (misma semilla: el motor es determinista)."""
    import functools

    @functools.wraps(meth)
    def wrapper(self, *a, **k):
        if getattr(self, "_sync_depth", 0) or not self._quiet() or not self._sync_possible():
            return meth(self, *a, **k)
        snap = self._sync_snapshot()
        answers = list(getattr(self, "_sync_answers", None) or [])
        self._sync_depth = 1
        self.g._sync_armed = True
        self.g._sync_answers = list(answers)
        try:
            return meth(self, *a, **k)
        except HumanChoicePause as hp:
            self._sync_restore(snap)
            q = hp.question

            def _apply(idx, _ans=answers, _q=q):
                self._sync_answers = _ans + [(_q["key"], idx if idx is not None else 0)]
                try:
                    wrapper(self, *a, **k)
                finally:
                    self._sync_answers = None
            self.g.pending_choice = {
                "kind": "replace", "prompt": q["prompt"], "allow_none": False, "_apply": _apply,
                "options": [{"i": i, "name": lbl, "ok": True} for i, lbl in enumerate(q["options"])]}
            return self.state()
        finally:
            self._sync_depth = 0
            self.g._sync_armed = False
            self.g._sync_answers = []
    return wrapper


def _never_respond(*_a, **_k):
    """Reemplaza respond/respond_copy/respond_ability en la política del HUMANO:
    las respuestas las decide la persona en su ventana de reacción, no su IA."""
    return False


def from_registered(specs, human_index=0, seed=0, level="intermedio"):
    """Construye una partida interactiva desde decks REGISTRADOS (de ejemplo).
    `specs`: lista de {"key": <clave>, "name": <opcional>}."""
    import decks
    defs = []
    for s in specs:
        key = s["key"] if isinstance(s, dict) else s
        name = s.get("name") if isinstance(s, dict) else None
        deck, cmd = decks.build(key)
        defs.append((name or cmd.name, deck, cmd))
    return InteractiveGame(defs, human_index=human_index, seed=seed, level=level)


def from_specs(specs, datamap=None, human_index=0, seed=0, level="intermedio"):
    """Construye una partida mezclando decks registrados y decks IMPORTADOS.
    `specs`: lista de {"kind":"registered","key":..} o
             {"kind":"custom","name":..,"text":<decklist>}.
    `datamap`: {nombre_norm: datos_scryfall} ya resuelto por el servidor, para
    armar los custom sin red (build_deck usa este fetch)."""
    import decks
    import decklist
    import cardsdb
    datamap = datamap or {}

    def fetch(name):
        return datamap.get(cardsdb._norm(name))

    defs = []
    for s in specs:
        if s.get("kind") == "custom" and not s.get("key"):
            parsed = decklist.parse_decklist(s.get("text", ""))
            deck, cmd, _rep = decklist.build_deck(parsed, fetch=fetch)
            label = s.get("name") or cmd.name
        else:
            deck, cmd = decks.build(s["key"])
            label = s.get("name") or cmd.name
        defs.append((label, deck, cmd))
    # mismo tope de turnos que la simulación (api/_sim.py): una partida de
    # Commander puede ser larga, así que escalamos con la cantidad de mazos en
    # vez de cortar a los 60 turnos (antes la partida jugable terminaba mucho
    # antes que la simulación del mismo cruce).
    max_turns = min(320, 40 + 40 * len(defs))
    return InteractiveGame(defs, human_index=human_index, seed=seed, level=level,
                           max_turns=max_turns)


def _cost_str(card):
    return _cost_str_cost(card.cost)


def _cost_str_cost(c):
    if c is None:
        return ""
    # híbridos / phyrexianos entre llaves para que se lean: "1{R/G}", "{W/P}"
    return (str(c.generic) if c.generic else "") + "".join(f"{{{x}}}" if "/" in str(x) else x for x in c.pips)


class InteractiveGame:
    @property
    def mode(self):
        return self.__dict__.get("_mode")

    @mode.setter
    def mode(self, v):
        # fuera de la fase principal propia (defensa/combate/respuesta) los hechizos
        # se lanzan a velocidad de instantáneo: el motor cobra el "flash tax".
        self.__dict__["_mode"] = v
        g = self.__dict__.get("g")
        if g is not None:
            g._fast_cast = self.human() if v is not None else None

    def __init__(self, deck_defs, human_index=0, seed=0, level="intermedio",
                 max_turns=60):
        self.players = run.build_players_from_defs(deck_defs, level=level)
        self.n = len(self.players)
        self.human_index = max(0, min(int(human_index), self.n - 1))
        # la dificultad es de los RIVALES: el humano no recibe ventajas de Experto
        # (su política solo se usa para decisiones automáticas de respaldo)
        if level in ("avanzado", "experto"):
            from policy import Policy as _P
            self.players[self.human_index].policy = _P("intermedio")
        self.g = Game(self.players, seed=int(seed), max_turns=max_turns,
                      trace=False)
        self.phase = "mulligan"     # mulligan | main | defense | over
        self.attacked = False
        self.winner = None
        self.mode = None            # None | "defense" | "combat" | "react"
        self._attacker = None       # jugador que ataca (durante defensa)
        self._declared = []         # atacantes declarados (Permanent)
        self._combat_declared = []  # atacantes en la ventana de daño (post-bloqueo)
        self._combat_resume = None  # cómo seguir tras aplicar el daño de combate
        self.mulls = 0              # mulligans que llevás (para el londrino)
        self._undo = []             # pila de snapshots para deshacer jugadas del turno
        self._react_armed = False   # ventana de reacción activa (durante main del bot)
        self._react_ctx = None      # {p, step, spell} para reanudar tras responder
        self.opp_turns = []         # resumen de los turnos rivales desde tu último turno
        self._draining = False      # mostrando decisiones encoladas durante el avance
        # la IA del humano no contrarresta/copia por él (antes, tras pasar en la
        # ventana de reacción, su política lanzaba igual su Counterspell)
        hp = self.human().policy
        if hp is not None:
            for name in ("respond", "respond_copy", "respond_ability"):
                setattr(hp, name, _never_respond)
        # el motor pausa una resolución cuando el HUMANO debe elegir (revelar, etc.)
        self.g.interactive_human = self.human()
        self.g.pending_choice = None
        # y pausa el turno del bot cuando el humano puede responder a un hechizo
        self.g.reaction_check = self._offer_reaction
        # cascada: cuando el humano cascadea un hechizo con objetivo, elige a mano
        self.g.cascade_target_hook = self._cascade_choose
        self._ai_mulligans()        # los rivales hacen mulligan solos
        # el humano decide en la fase "mulligan" (ver mulligan()/keep())

    # -- mulligan (regla de Commander: primer mulligan gratis) ------------ #
    def _draw7(self, p):
        p.library.extend(p.hand)
        p.hand = []
        self.g.rng.shuffle(p.library)
        for _ in range(7):
            if p.library:
                p.hand.append(p.library.pop())

    def _ai_mulligans(self, max_mulls=3):
        for p in self.players:
            if p is self.human():
                continue
            mulls = 0
            while (mulls < max_mulls and p.policy is not None
                   and hasattr(p.policy, "should_mulligan")
                   and p.policy.should_mulligan(p.hand, p)):
                self._draw7(p)
                mulls += 1
            for _ in range(max(0, mulls - 1)):   # primer mulligan gratis
                if not p.hand:
                    break
                card = self.g._bottom_choice(p)
                p.hand.remove(card)
                p.library.insert(0, card)

    def mulligan(self):
        """El humano hace un mulligan (roba 7 nuevas). El primero es gratis."""
        if self.phase != "mulligan":
            return self.state()
        self._draw7(self.human())
        self.mulls += 1
        return self.state()

    def keep(self, bottom_indices=None):
        """Se queda con la mano. Pone (mulligans-1) cartas al fondo (Commander:
        el primer mulligan no cuesta)."""
        if self.phase != "mulligan":
            return self.state()
        me = self.human()
        to_bottom = max(0, self.mulls - 1)
        chosen = [i for i in sorted(set(bottom_indices or []), reverse=True)
                  if 0 <= i < len(me.hand)][:to_bottom]
        for i in chosen:
            me.library.insert(0, me.hand.pop(i))
        while len(me.hand) > 7 - to_bottom and me.hand:   # completar si faltó
            card = self.g._bottom_choice(me)
            me.hand.remove(card)
            me.library.insert(0, card)
        self.phase = "waiting"
        self._advance_to_human()
        return self.state()

    # -- helpers ---------------------------------------------------------- #
    def human(self):
        return self.players[self.human_index]

    def _finish(self):
        alive = self.g.alive()
        self.winner = alive[0].name if len(alive) == 1 else "EMPATE"
        self.phase = "over"

    def _advance_to_human(self):
        """Corre turnos rivales hasta que sea el turno del humano, se pause por
        una defensa, o termine la partida. Antes de cada turno normal agota los
        turnos extra encolados (mismo criterio que engine.play)."""
        while True:
            if self._run_extra_turns():   # frenó: turno extra humano o me atacan
                return
            if len(self.g.alive()) <= 1 or self.g.turn_cap_reached():
                self._finish()
                return
            self.g.turn += 1
            self.g.active_index = (self.g.turn - 1) % self.n
            p = self.g.ap()
            if p.lost:
                continue
            if self.g.skip_turn_check(p):
                continue
            if self.g.active_index == self.human_index:
                self.g.begin_turn(p)
                self.g.sba()
                if p.lost:
                    continue
                if p.__dict__.get("_mindslaved_by") is not None:   # Sorin Markov −7: tu turno lo juega un bot
                    n0 = len(self.g.log_lines)
                    _orig = self.g.take_control_policy(p)
                    try:
                        paused = self._ai_steps(p, "main1")
                    finally:
                        if _orig is not None:
                            p.policy = _orig
                    self._record_opp_turn(p, n0)
                    if paused:
                        return
                    continue
                self.phase = "main"
                self.attacked = False
                # drenar decisiones que hayan quedado encoladas (p. ej. de un
                # disparo en mi mantenimiento): se muestran ahora, al inicio de
                # mi turno, sin marcar _draining (ya es mi turno), para que no
                # afloren a mitad de una jugada ni terminen el turno.
                self._surface_queued_choice()
                return
            if p.__dict__.get("_mindslaved_by") is self.human():
                # Sorin Markov −7 del humano: VOS jugás el turno de este rival
                p.__dict__.pop("_mindslaved_by", None)
                self.g.begin_turn(p)
                self.g.sba()
                if p.lost:
                    continue
                self._ctrl_restore = self.human_index
                self.human_index = self.players.index(p)
                self.g.interactive_human = p
                self.g.log(f"{self.players[self._ctrl_restore].name} controla el turno de {p.name}")
                self.phase = "main"
                self.attacked = False
                return
            n0 = len(self.g.log_lines)
            paused = self._ai_turn(p)     # pausó porque me atacan
            self._record_opp_turn(p, n0)
            if paused:
                return
            if self._surface_queued_choice():   # el bot me forzó una decisión
                return

    def _surface_queued_choice(self):
        """Si un efecto de un bot encoló una decisión del humano, la muestra ahora
        (arma pending_choice) y marca que hay que reanudar el avance al resolverla.
        Devuelve True si frenó el avance para que el humano decida."""
        while self.g.choice_queue and self.g.pending_choice is None:
            item = self.g.choice_queue.pop(0)
            if isinstance(item, dict):      # decisión ya armada que esperaba su turno
                self.g.pending_choice = item
                continue
            try:
                item()
            except Exception:
                continue
        if self.g.pending_choice is not None:
            # OJO: solo marcamos "draining" (reanudar el avance de turnos al
            # resolver) cuando estamos avanzando por turnos RIVALES y NO hay una
            # ventana abierta (defensa / daño / reacción). Si es el turno propio
            # del humano, o una ventana espera su respuesta, resolver la decisión
            # debe volver a esa ventana: marcar _draining haría avanzar turnos y
            # saltar el resto del turno (o el ataque en curso y el turno siguiente).
            if self.g.active_index != self.human_index and self.mode is None:
                self._draining = True
            return True
        return False

    def _run_extra_turns(self):
        """Agota `game.extra_turns` tras el turno recién jugado (tope 4). Devuelve
        True si hay que frenar el avance: el humano toma un turno extra, o un bot
        que toma su turno extra me ataca (pausa de defensa)."""
        taken = 0
        while (self.g.extra_turns and taken < 4
               and len(self.g.alive()) > 1 and not self.g.turn_cap_reached()):
            who = self.g.extra_turns.pop(0)
            if who.lost:
                continue
            self.g.active_index = self.g.players.index(who)
            self.g.log(f"{who.name} toma un turno extra")
            taken += 1
            if who is self.human():
                self.g.begin_turn(who)
                self.g.sba()
                if who.lost:
                    continue
                self.phase = "main"
                self.attacked = False
                return True          # el humano juega su turno extra
            n0 = len(self.g.log_lines)
            paused = self._ai_turn(who)
            self._record_opp_turn(who, n0)
            if paused:
                return True          # el bot me ataca en su turno extra
            if self._surface_queued_choice():
                return True          # el bot me forzó una decisión
        return False

    def _record_opp_turn(self, p, n0):
        """Guarda lo que hizo el rival `p` en su turno (rebanada del registro), para
        que el humano vea cada turno rival por separado en vez de todos juntos."""
        lines = []
        for ln in self.g.log_lines[n0:]:
            body = ln.split(" ", 1)[1] if ln[:1] == "T" and " " in ln else ln
            if body.startswith("‹turno›"):
                continue
            lines.append(body)
        if lines:
            self.opp_turns.append({"turn": self.g.turn, "player": p.name,
                                   "lines": lines[-12:]})

    # -- turno rival, con pausa en mi defensa / reacción ----------------- #
    def _ai_turn(self, p):
        self.g.begin_turn(p)
        self.g.sba()
        if p.lost:
            return False
        _orig = self.g.take_control_policy(p)      # Sorin Markov −7 de otro bot
        if _orig is not None:
            try:
                p._abil_perms_used = set()
                return self._ai_steps(p, "main1")
            finally:
                p.policy = _orig
        # ledger de habilidades usadas este turno: persiste a través de una
        # ReactionPause para que el bot no re-active lo mismo al reanudar.
        p._abil_perms_used = set()
        return self._ai_steps(p, "main1")

    def _ai_steps(self, p, step):
        """Corre el turno del bot desde `step` (main1 / combat / main2),
        capturando la pausa de reacción del humano. Devuelve True si hay que
        frenar (defensa o reacción); reanudable con el mismo `step`."""
        try:
            if step == "main1":
                if p.policy:
                    self._react_armed = True
                    try:
                        p.policy.main_phase(self.g, p, second=False)
                    finally:
                        self._react_armed = False
                    self.g.resolve_stack()
                self.g.sba()
                step = "combat"
            if step in ("combat", "combat_declare"):
                if not p.lost and self.g.opponents(p):
                    # puede pausar (_Paused): ventana de inicio de combate, elegir
                    # atacantes ajenos, defensa, paso de daño o fin de combate
                    self._ai_combat(p, stage="begin" if step == "combat" else "declare")
                step = "main2"
            if step == "main2":
                if not p.lost:
                    self.g.emit("main2", player=p)
                    self.g.resolve_stack()
                if not p.lost and p.policy:
                    self._react_armed = True
                    try:
                        p.policy.main_phase(self.g, p, second=True)
                    finally:
                        self._react_armed = False
                    self.g.resolve_stack()
                self.g.sba()
                self.g.end_turn(p)
                self.g.sba()
            return False
        except ReactionPause as rp:
            self._react_ctx = {"p": p, "step": step, "spell": rp.spell}
            self.mode = "react"
            self.phase = "react"
            return True
        except _Paused:
            return True                      # ventana/decisión abierta: la continuación reanuda

    def _ready_copy_ability(self, hu):
        """(perm, index) de una habilidad 'copiar habilidad' del humano lista para
        activar (no girada si pide {T}, con maná), o None."""
        for pm in hu.battlefield:
            for j, ab in enumerate(getattr(pm.card, "activated_abilities", ()) or ()):
                if not ab.get("is_copy_ability"):
                    continue
                if ab.get("tap") and (pm.tapped or _sick(pm)):
                    continue
                if hu.can_pay(ab.get("cost"), exclude={pm} if ab.get("tap") else None):
                    return (pm, j)
        return None

    def _extra_cost_reason(self, p, pm, ab):
        """Motivo por el que un coste ADICIONAL (sacrificar otra permanente, pagar
        vida, descartar) no se puede pagar; None si sí se puede."""
        sac_o = ab.get("sacrifice_other")
        if sac_o:
            cands = self.g._sacrifice_candidates(p, sac_o["type"], sac_o["count"],
                                                 exclude=pm)
            if len(cands) < sac_o["count"]:
                return f"sin {sac_o['type']} que sacrificar"
        _pl = self.g.life_cost(p, ab)
        if _pl and p.life <= _pl:
            return "sin vida"
        disc = ab.get("discard") or 0
        if disc > 0 and len(p.hand) < disc:
            return "sin cartas para descartar"
        return None

    def _offer_reaction(self, caster, arg):
        """¿El humano puede/quiere responder a `arg` de `caster`? `arg` es una
        carta (hechizo) o un StackObject (habilidad). Solo durante la fase
        principal de un bot y si el objeto de la pila LO AFECTA (le apunta a él o
        a un permanente suyo, o es un barrido) y tiene con qué responder."""
        if not self._react_armed:
            return False
        if self.g.split_second_on_stack():
            return False                 # split second: nadie responde
        hu = self.human()
        if caster is hu or hu.lost or hu not in self.g.opponents(caster):
            return False
        # `arg` puede ser el StackObject del hechizo (que ya puede tener disparos
        # de "cast" encima): evaluarlo a ÉL, no al tope de la pila
        top = arg if hasattr(arg, "resolve") else (self.g.stack[-1] if self.g.stack else None)
        affects = self._affects_human(hu, top)
        kind = getattr(arg, "kind", None) or (top.kind if top else None)
        # habilidades que responden a ESTE objeto (Emissary of Grudges, Guardian Archon:
        # "respond_to(game, perm, obj)")
        if top is not None and self._ability_responses(top):
            return True
        # HABILIDAD / disparo del rival: responder si el humano puede copiarla, o
        # con un instantáneo si el disparo lo afecta (edicto, quema por disparo…).
        if kind in ("ability", "trigger"):
            if self._ready_copy_ability(hu) is not None:
                return True
            return affects and self._has_instant_response(hu)
        # HECHIZO del rival: si lo afecta y tiene un instantáneo pagable, o si tiene
        # un contrahechizo con que responder a cualquier hechizo.
        if affects and self._has_instant_response(hu):
            return True
        return self._has_counter_response(hu)

    def _has_instant_response(self, hu, declared=None):
        """¿El humano tiene en mano un instantáneo/destello que pueda pagar (o un
        ninjutsu / una criatura boca abajo para dar vuelta)?"""
        if self._face_up_opts(only_playable=True):
            return True
        if declared is not None and self._ninjutsu_opts(declared):
            return True
        if self._top_flash(hu) is not None:
            return True                  # cima de la biblioteca "as though it had flash" (Elsha)
        return any(_fast(c, self.g) and self._fast_payable(hu, c) and self._cast_ok(c) for c in hu.hand)

    def _ability_responses(self, obj):
        """Habilidades del humano con `respond_to(game, perm, obj)` verdadero para el
        objeto de la pila `obj` y activables ahora."""
        out = []
        for pm, j, ab in self._usable_abilities():
            rt = ab.get("respond_to")
            if rt is None:
                continue
            try:
                if rt(self.g, pm, obj):
                    out.append((pm, j, ab))
            except Exception:  # noqa: BLE001
                continue
        return out

    def _top_flash(self, hu):
        """Carta de la cima que el humano puede lanzar AHORA a velocidad de
        instantáneo por un permiso "cast … from the top of your library … as though
        it had flash" (Elsha of the Infinite), o None."""
        g = self.g
        if not hu.library:
            return None
        top = hu.library[-1]
        if top.is_land() or top.cost is None:
            return None
        ok = False
        for pm in hu.battlefield:
            if not getattr(pm.card, "cast_top_flash", False) or pm.abilities_off():
                continue
            k = getattr(pm.card, "cast_top", None)
            if callable(k):
                ok = bool(k(top))
            else:
                ok = k == "any" or (k == "noncreature" and not top.is_creature()) \
                    or (k == "creature" and top.is_creature()) or (isinstance(k, str) and k in top.types)
            if ok:
                break
        if not ok or g.castable_from_top(hu) is not top:
            return None
        if not hu.can_pay(g.effective_cost(hu, top)) or not self._cast_ok(top):
            return None
        return top

    def _fast_payable(self, p, c):
        """¿Puede lanzarla ahora? (coste normal, o '<Tipo> offering' sacrificando)."""
        if c.cost is not None and p.can_pay(self.g.effective_cost(p, c)):
            return True
        return getattr(c, "offering_sub", None) is not None and self.g.offering_option(p, c) is not None

    def _has_counter_response(self, hu):
        """¿El humano tiene un contrahechizo (apunta a la pila) que pueda pagar?"""
        return any(getattr(c, "target_spec", None) == "stack_spell"
                   and c.cost is not None and hu.can_pay(self.g.effective_cost(hu, c)) for c in hu.hand)

    def _affects_human(self, hu, top=None):
        """¿El objeto en el tope de la pila afecta al humano? Le apunta a él o a un
        permanente que controla, o es un barrido (destruye/exilia a todos)."""
        if top is None:
            top = self.g.stack[-1] if self.g.stack else None
        if top is None:
            return False
        for t in (top.targets or []):
            if t is hu:                              # le apunta a él
                return True
            if getattr(t, "controller", None) is hu:  # apunta a un permanente suyo
                return True
        # barridos y "cada oponente…": lo afectan sin apuntarle explícitamente
        return "wipe" in (getattr(top.source, "tags", set()) or set())

    def react(self, action=None, i=None, uid=None, index=0, target_uids=None):
        """El humano responde a un hechizo/habilidad del rival (o pasa) y se reanuda
        el turno del bot. action: 'cast' (instantáneo de la mano) | 'cast_top' (de la
        cima con permiso de destello: Elsha) | 'ability' | 'gy_ability' | 'suspended'
        | None (pasar). En una ventana de PASO (inicio/fin de combate, declarar
        atacantes) el humano puede hacer varias cosas; 'pasar' sigue el combate."""
        if self.mode != "react" or not self._react_ctx:
            return self.state()
        ctx = self._react_ctx
        if ctx.get("window"):
            if action is None:
                self._react_ctx = None
                self.mode = None
                self.phase = "waiting"
                return ctx["on_close"]()

            def _stay():
                self.g._run_priority_and_resolve()
                self.g.sba()
                if len(self.g.alive()) <= 1:
                    self.mode = None
                    self._react_ctx = None
                    self._finish()
            self._instant_action(action, i, uid, index, target_uids, None, _stay)
            return self.state()
        self._react_ctx = None
        self.mode = None
        self.phase = "waiting"

        def _then():
            # vaciar la pila (respuesta + hechizo original) con prioridad de todos
            self.g._run_priority_and_resolve()
            self.g.sba()
            if len(self.g.alive()) <= 1:
                self._finish()
                return
            # reanudar el turno del bot desde donde quedó
            if self._ai_steps(ctx["p"], ctx["step"]):
                return                       # volvió a pausar (otra reacción o defensa)
            self._advance_to_human()
        self._instant_action(action, i, uid, index, target_uids, ctx.get("spell"), _then)
        return self.state()

    def _instant_action(self, action, i, uid, index, target_uids, ctx_obj, then):
        """Hace una acción a velocidad de instantáneo del humano (ventanas de
        reacción/paso) y luego `then()` (después de las preguntas de coste, si hay)."""
        hu = self.human()
        g = self.g
        if action == "cast" and i is not None and 0 <= i < len(hu.hand):
            c = hu.hand[i]
            if getattr(c, "offering_sub", None) and not ("instant" in c.types or "flash" in c.keywords) \
                    and g.offering_option(hu, c) is not None:
                g.cast_offering(hu, c)                 # "<Tipo> offering" a velocidad de instantáneo
            elif _fast(c, g) and self._fast_payable(hu, c) and self._cast_ok(c):
                spec = getattr(c, "target_spec", None)
                if spec == "stack_spell":
                    tgt = [ctx_obj] if ctx_obj is not None else self._auto_targets(c)   # contrahechizo
                else:
                    tgt = self._chosen_targets(c, target_uids, spec=spec) if spec else None
                g.cast(hu, c, targets=tgt)
        elif action == "cast_top":
            top = self._top_flash(hu)
            if top is not None:
                spec = getattr(top, "target_spec", None)
                if spec == "stack_spell":
                    tgt = [ctx_obj] if ctx_obj is not None else self._auto_targets(top)
                else:
                    tgt = self._chosen_targets(top, target_uids, spec=spec) if spec else None
                g.cast_from_top(hu, targets=tgt)
        elif action == "ability" and uid is not None:
            pm = self._find_perm(uid)
            abs_ = (getattr(pm.card, "activated_abilities", ()) or ()) if pm is not None else ()
            if pm is not None and 0 <= index < len(abs_):
                tgt = self._ability_targets(pm, abs_[index], target_uids, ctx_obj)
                self._activate_with_questions(pm, index, tgt, then)
                return
        elif action == "gy_ability" and i is not None and 0 <= i < len(hu.graveyard):
            g.activate_gy_ability(hu, hu.graveyard[i], index)
        elif action == "suspended":
            self._activate_suspended(i, uid, then)
            return
        then()

    # -- combate (turno de un bot o del humano) con pausas para el humano --- #
    # Cada pausa (ventana de prioridad, decisión, defensa) guarda cómo seguir y
    # lanza _Paused. `_resume_flow(fn, cont)` corre un tramo; si termina sin
    # pausar, llama a la continuación `cont` (que devuelve el estado).
    def _resume_flow(self, fn, cont):
        try:
            fn()
        except _Paused:
            return self.state()
        if len(self.g.alive()) <= 1:
            self._finish()
            return self.state()
        return cont()

    def _resume_ai(self, p, step):
        """Reanuda el turno del bot `p` desde `step` y avanza hasta el humano."""
        self._declared = []
        if self._ai_steps(p, step):
            return self.state()
        self._advance_to_human()
        return self.state()

    def _ai_combat(self, p, stage="begin"):
        """Combate del bot `p`. Lanza _Paused si el humano tiene que actuar."""
        g = self.g
        cont = lambda: self._resume_ai(p, "main2")      # noqa: E731
        if stage == "begin":
            g._begin_combat(p)
            if not g.opponents(p):
                return
            # paso de inicio de combate: el humano puede lanzar lo que solo se lanza
            # "before attackers are declared" (Master Warcraft) o activar lo de ese paso
            if self._open_window("begin_combat", p, lambda: self._resume_flow(
                    lambda: self._ai_combat(p, "declare"), cont)):
                raise _Paused()
        attackers = p.policy.declare_attackers(g, p) if p.policy else []
        me = self.human()
        if not me.lost and g.combat_chooser_who("attack", p) is me:
            # "you choose which creatures attack" (Master Warcraft del humano)
            self._prompt_attackers(p, attackers, lambda plan: self._resume_flow(
                lambda: self._ai_declare(p, plan, chosen=True), cont))
            raise _Paused()
        self._ai_declare(p, attackers)

    def _ai_declare(self, p, attackers, chosen=False):
        g = self.g
        if chosen:
            g._combat_choice_skip = "attack"      # el plan ya lo armó quien elige
        try:
            declared = g._declare_attackers(p, attackers)
        finally:
            g._combat_choice_skip = None
        g.sba()
        if not declared or len(g.alive()) <= 1:
            return
        self._combat_after_declare(p, declared, lambda: self._resume_ai(p, "main2"))

    @staticmethod
    def _forced_attacker(a):
        return bool(a.goaded or a.must_attack or a.aura_flag("aura_must_attack")
                    or getattr(a.card, "attacks_each_combat", False))

    def _prompt_attackers(self, p, plan, finish):
        """El humano elige qué criaturas de `p` atacan (de a una; «Listo» termina).
        Las obligadas a atacar entran solas; a quién ataca cada una lo decide su
        controlador (el plan de su política)."""
        g = self.g
        cands = [pm for pm in p.creatures() if pm.can_attack()]
        chosen = [a for a in cands if self._forced_attacker(a)]
        pmap = {id(a): d for a, d in plan}
        foes = [o for o in g.opponents(p) if not o.lost]

        def _default(a):
            d = pmap.get(id(a))
            if d is not None:
                return d
            if plan:
                return plan[0][1]
            return min(foes, key=lambda o: o.life) if foes else None

        def _done():
            final = [(a, _default(a)) for a in chosen if a in p.battlefield]
            final = [(a, d) for a, d in final if d is not None]
            g.log(f"{self.human().name} elige qué criaturas de {p.name} atacan: "
                  + (", ".join(a.name for a, _d in final) or "ninguna"))
            finish(final)

        def ask():
            pool = [a for a in cands if a not in chosen and a in p.battlefield]
            if not pool:
                _done()
                return

            def _apply(idx, _pool=pool):
                if idx is not None and 0 <= idx < len(_pool):
                    chosen.append(_pool[idx])
                    ask()
                else:
                    _done()
            already = ", ".join(a.name for a in chosen) or "ninguna"
            g.pending_choice = {
                "kind": "attackers_pick",
                "prompt": f"Elegís qué criaturas de {p.name} atacan (de a una; «Listo» para terminar). "
                          f"Ya atacan: {already}.",
                "options": [{"i": k, "name": f"{a.name} {a.power}/{a.toughness}", "ok": True}
                            for k, a in enumerate(pool)],
                "allow_none": True, "_apply": _apply}
        ask()

    def _combat_after_declare(self, p, declared, cont):
        """Bloqueos y daño tras declarar atacantes. Los bloqueos de cada defensor los
        decide él mismo o quien elige por él ("you choose which creatures block":
        Master Warcraft / Odric); si el que decide es el humano, se abre la defensa."""
        g = self.g
        me = self.human()
        human_defs = []
        for d in g.opponents(p):
            if not any(g._def_player(a) is d for a in declared):
                continue
            who = g.combat_chooser_who("block", d) or d
            if who is me and not me.lost:
                human_defs.append(d)
        if human_defs:
            self._attacker = p
            self._declared = declared
            self._block_defs = human_defs
            self._defense_cont = cont
            self.mode = "defense"
            self.phase = "defense"
            raise _Paused()
        # me atacan pero los bloqueos los elige otro: igual tengo prioridad en el paso
        # de declarar atacantes (Stalking Leonin, instantáneos)
        if any(g._def_player(a) is me for a in declared) and self._open_window(
                "declare_attackers", p, lambda: self._resume_flow(
                    lambda: self._auto_blocks_then_damage(p, declared, cont), cont)):
            raise _Paused()
        self._auto_blocks_then_damage(p, declared, cont)

    def _auto_blocks_then_damage(self, p, declared, cont):
        for d in self.g.opponents(p):
            self.g._ai_block(d, declared)
        self.g.sba()
        if len(self.g.alive()) <= 1:
            self._finish()
            raise _Paused()
        self._combat_tail(p, declared, cont)

    def _combat_tail(self, p, declared, cont):
        """Paso de declarar bloqueadores (ventana del humano si ataca o defiende),
        daño de combate y paso de fin de combate."""
        g = self.g
        me = self.human()
        g._blocks_done = True             # ya se declararon los bloqueadores (Mirror Match)
        involved = p is me or any(g._def_player(a) is me for a in declared if a.attacking is not None)
        if involved and not me.lost and self._has_instant_response(me, declared):
            self._attacker = p
            self._combat_declared = declared
            self._combat_resume = cont
            self.mode = "combat"
            self.phase = "combat"
            raise _Paused()
        self._combat_damage_step(declared, cont)

    @staticmethod
    def _deals_in(pm, step):
        if step == "first":
            return pm.has("first_strike") or pm.has("double_strike")
        return not (pm.has("first_strike") and not pm.has("double_strike"))

    def _unblocked_questions(self, declared, step):
        """Preguntas "¿asigna como si no estuviera bloqueada?" del humano para los
        atacantes suyos que hacen daño en el paso `step` ("first"/"regular")."""
        me = self.human()
        qs = []
        for k, a in enumerate(declared):
            if a.controller is not me or a.attacking is None or a not in a.controller.battlefield:
                continue
            if not a.blocked_by or not self._deals_in(a, step):
                continue
            if not (getattr(a.card, "unblocked_damage", False) or a.has("assign_unblocked")):
                continue
            blk = [b for b in a.blocked_by if b in b.controller.battlefield]
            tgt = getattr(a.attacking, "name", "?")
            paso = " (paso de daño de primer golpe)" if step == "first" else (
                " (paso de daño normal)" if a.has("double_strike") else "")
            if blk:
                why = "está bloqueada por " + ", ".join(f"{b.name} {b.power}/{b.toughness}" for b in blk)
                no = "No, a los bloqueadores"
            else:
                why = "fue bloqueada pero sus bloqueadores ya no están"
                no = "No, no asigna daño"
            qs.append((f"u{k}", "may",
                       f"{a.name} ({a.power}/{a.toughness}) {why}: ¿asigna su daño de combate como si no "
                       f"estuviera bloqueada (a {tgt}){paso}?",
                       [(f"Sí, todo a {tgt}", True), (no, False)]))
        return qs

    def _ask_unblocked(self, declared, step, then, cont):
        """Pregunta (si hace falta) y sigue con `then()`; si pregunta, lanza _Paused."""
        qs = self._unblocked_questions(declared, step)
        if not qs:
            then()
            return
        g = self.g

        def _fin(ans, _d=declared):
            seq = getattr(g, "_combat_seq", 0)
            for k, a in enumerate(_d):
                v = ans.get(f"u{k}")
                if v is not None:
                    a.__dict__.setdefault("_unblk_pick", {})[(seq, step)] = bool(v)
            self._resume_flow(then, cont)
        self._ask_chain(qs, _fin)
        raise _Paused()

    def _combat_damage_step(self, declared, cont):
        """Pasos de daño de combate. Antes de CADA paso en que un atacante del humano
        que puede "assign combat damage as though it weren't blocked" (Ruxa, Siege
        Behemoth, Thorn Elemental) hace daño, el humano decide para ese paso (doble
        golpe: dos decisiones). Los bots deciden en el motor (su política)."""
        g = self.g
        declared = [a for a in declared if a in a.controller.battlefield]
        combatants = list(declared) + [b for a in declared for b in a.blocked_by]
        if any(self._deals_in(x, "first") for x in combatants if x in x.controller.battlefield):
            # hay paso de daño de primer golpe: decidir, hacerlo, y después el normal
            def _first():
                g._finish_combat(declared, stop_before_eoc=True, stop_after_first_strike=True)
                g.sba()
                if len(g.alive()) <= 1:
                    self._finish()
                    raise _Paused()
                self._ask_unblocked(declared, "regular", lambda: self._regular_now(declared, cont), cont)
            self._ask_unblocked(declared, "first", _first, cont)
            return
        self._ask_unblocked(declared, "regular", lambda: self._damage_now(declared, cont), cont)

    def _regular_now(self, declared, cont):
        self.g._regular_damage_step(declared, stop_before_eoc=True)
        self._after_damage(declared, cont)

    def _damage_now(self, declared, cont):
        self.g._finish_combat(declared, stop_before_eoc=True)
        self._after_damage(declared, cont)

    def _after_damage(self, declared, cont):
        g = self.g
        g.sba()
        if len(g.alive()) <= 1:
            self._finish()
            raise _Paused()
        # paso de fin de combate: ventana para lo que se activa "only during the end
        # of combat step" (Desert)
        g._eoc_step = True
        if self._open_window("end_combat", g.ap(), lambda: self._resume_flow(
                lambda: self._end_combat(declared), cont), declared=declared):
            raise _Paused()
        self._end_combat(declared)

    def _end_combat(self, declared):
        g = self.g
        g._eoc_step = False
        g._end_combat_step(declared)
        g.sba()
        if len(g.alive()) <= 1:
            self._finish()
            raise _Paused()

    # -- ventanas de prioridad del humano en pasos de combate -------------- #
    def _cast_ok(self, c):
        """¿Se cumple el "cast this spell only …" de la carta ahora?"""
        coi = getattr(c, "cast_only_if", None)
        if coi is None:
            return True
        try:
            return bool(coi(self.g, self.human()))
        except Exception:  # noqa: BLE001
            return False

    def _window_relevant(self, window):
        """¿El humano tiene algo que hacer en este paso? (si no, no se pausa)."""
        me = self.human()
        g = self.g
        if window == "declare_attackers":
            return self._has_instant_response(me) or bool(self._usable_abilities()) or any(
                e["playable"] for e in self._susp_entries())
        if any(window in (getattr(c, "cast_windows", None) or ()) and _fast(c, g) and self._fast_payable(me, c)
               and self._cast_ok(c) for c in me.hand):
            return True                  # hechizo que solo se lanza en este paso (Master Warcraft)
        return any(ab.get("timing") == window for _pm, _j, ab in self._usable_abilities())

    def _open_window(self, window, p, on_close, **extra):
        """Abre una ventana de prioridad del humano en un paso de combate (modo
        "react", tipo "step") si tiene algo relevante. True si la abrió."""
        hu = self.human()
        if hu.lost or len(self.g.alive()) <= 1 or not self._window_relevant(window):
            return False
        self._react_ctx = {"window": window, "p": p, "on_close": on_close, **extra}
        self.mode = "react"
        self.phase = "react"
        return True

    # -- acciones de defensa (respuesta a un ataque) --------------------- #
    def _defense_incoming(self):
        defs = getattr(self, "_block_defs", None) or [self.human()]
        return [a for a in self._declared
                if a in a.controller.battlefield and self.g._def_player(a) in defs]

    def _auto_targets_def(self, card):
        ts = getattr(card, "target_spec", None)
        if ts == "opp_creature":
            n = max(1, getattr(card, "target_count", 1))
            legal = [a for a in self._defense_incoming()
                     if self.g.can_target(self.human(), a)]
            legal.sort(key=lambda x: (x.power, x.toughness), reverse=True)
            return legal[:n]
        return self._auto_targets(card)

    def respond(self, i, target_uids=None, mode=None, zone=None):
        """Lanza un instantáneo / carta con destello desde la mano (o de la cima de la
        biblioteca con un permiso "as though it had flash": Elsha) en una ventana de
        combate (defensa antes de bloquear, o el paso de daño tras los bloqueos)."""
        if self.mode not in ("defense", "combat"):
            return self.state()
        me = self.human()
        if zone == "top":
            top = self._top_flash(me)
            if top is not None:
                spec = getattr(top, "target_spec", None)
                tgt = (self._chosen_targets(top, target_uids) if target_uids
                       else self._auto_targets_def(top)) if spec else None
                self.g.cast_from_top(me, targets=tgt)
                self.g.sba()
                if len(self.g.alive()) <= 1:
                    self.mode = None
                    self._finish()
            return self.state()
        if i is not None and 0 <= i < len(me.hand):
            c = me.hand[i]
            fast = _fast(c, self.g)
            if fast and self._fast_payable(me, c) and self._cast_ok(c):
                modes = getattr(c, "modes", ())
                chosen = spec = None
                if modes and mode is not None and 0 <= mode < len(modes):
                    chosen = [mode]
                    spec = modes[mode].get("target_spec")
                tgt = (self._chosen_targets(c, target_uids, spec=spec)
                       if target_uids else self._auto_targets_def(c))
                if getattr(c, "offering_sub", None) and not ("instant" in c.types or "flash" in c.keywords):
                    self.g.cast_offering(me, c)        # "<Tipo> offering"
                else:
                    self.g.cast(me, c, targets=tgt, chosen_modes=chosen)
                self.g.sba()
                if len(self.g.alive()) <= 1:
                    self.mode = None
                    self._finish()
        return self.state()

    def resolve_defense(self, pairs=None):
        """Aplica los bloqueos elegidos (pairs: [{attacker,blocker}]) de cada defensor
        cuyos bloqueos decide el humano (él mismo, u otro si el humano "elige cómo
        bloquean": Master Warcraft / Odric); el resto bloquea solo. Sigue el combate."""
        if self.mode != "defense":
            return self.state()
        g = self.g
        p = self._attacker
        defs = getattr(self, "_block_defs", None) or [self.human()]
        declared = [a for a in self._declared if a in a.controller.battlefield]
        amap = {a.uid: a for a in declared}
        for d in defs:
            incoming = [a for a in declared if g._def_player(a) is d]
            bmap = {pm.uid: pm for pm in d.creatures()}
            human_pairs = []
            for pr in (pairs or []):
                a = amap.get(pr.get("attacker"))
                b = bmap.get(pr.get("blocker"))
                if a is not None and b is not None and a in incoming:
                    human_pairs.append((a, b))
            g._apply_block_pairs(incoming, human_pairs)
        if any(d is not self.human() for d in defs):
            g.log(f"{self.human().name} elige los bloqueos de " + ", ".join(d.name for d in defs))
        cont = getattr(self, "_defense_cont", None) or (lambda: self._resume_ai(p, "main2"))
        self._block_defs = None
        self._defense_cont = None
        self.mode = None
        self._declared = []

        def _rest():
            for d in g.opponents(p):
                if d not in defs:
                    g._ai_block(d, declared)
            g.sba()
            if len(g.alive()) <= 1:
                self._finish()
                raise _Paused()
            self._combat_tail(p, declared, cont)
        return self._resume_flow(_rest, cont)

    def finish_combat(self):
        """Aplica el daño de combate tras la ventana post-bloqueo y sigue."""
        if self.mode != "combat":
            return self.state()
        declared = [a for a in self._combat_declared
                    if a in a.controller.battlefield]
        cont = self._combat_resume
        if cont is None:
            def cont():
                self._advance_to_human()
                return self.state()
        self._combat_declared = []
        self._combat_resume = None
        self.mode = None
        return self._resume_flow(lambda: self._combat_damage_step(declared, cont), cont)

    def _my_turn(self):
        return self.phase == "main" and self.g.active_index == self.human_index

    def _find_perm(self, uid):
        for pm in list(self.human().battlefield) + list(getattr(self.human(), "emblems", ()) or ()):
            if pm.uid == uid:
                return pm
        return None

    def _find_any_perm(self, uid):
        """Busca un permanente en CUALQUIER campo (p. ej. un planeswalker rival)."""
        for pl in self.players:
            for pm in pl.battlefield:
                if pm.uid == uid:
                    return pm
        return None

    # specs de permanente por tipo: el humano elige entre TODOS los que coincidan
    # (de cualquier jugador). Predicado sobre un Permanent.
    _PERM_SPECS = {
        "any_artifact": lambda pm: "artifact" in pm.card.types,
        "any_enchantment": lambda pm: "enchantment" in pm.card.types,
        "any_art_ench": lambda pm: bool({"artifact", "enchantment"} & pm.card.types),
        "any_planeswalker": lambda pm: pm.is_planeswalker(),
        "any_nonland": lambda pm: not pm.card.is_land(),
        "any_perm": lambda pm: True,
        "any_creature": lambda pm: pm.is_creature(),
        "any_acel": lambda pm: pm.is_creature() or bool({"artifact", "enchantment", "land"} & set(pm.card.types)),
        "ben_artifact": lambda pm: "artifact" in pm.card.types,
        "ben_creature": lambda pm: pm.is_creature(),
        # "target attacking creature" (Desert) / "target creature that's attacking you"
        "attacking_creature": lambda pm: pm.is_creature() and pm.attacking is not None,
        "attacking_you": lambda pm: pm.is_creature() and pm.attacking is not None and (
            pm.attacking is getattr(getattr(pm, "game", None), "interactive_human", False)),
    }

    def _perm_pool(self, pred):
        """Permanentes de cualquier jugador que cumplen `pred` y son objetivo legal."""
        me = self.human()
        out = []
        for pl in self.players:
            for pm in pl.battlefield:
                if pred(pm) and self.g.can_target(me, pm):
                    out.append(pm)
        return out

    def _auto_targets(self, card):
        """Objetivo(s) automático(s) (fallback si el humano no elige)."""
        p = self.human()
        ts = getattr(card, "target_spec", None)
        n = max(1, getattr(card, "target_count", 1))
        if ts == "own_creature":
            mine = list(p.creatures())
            mine.sort(key=lambda x: (x.power, x.toughness), reverse=True)
            return mine[:n]
        if ts == "own_nonpilot":
            mine = [pm for pm in p.creatures() if not pm.has_subtype("Pilot")]
            mine.sort(key=lambda x: (bool(x.card.on_etb), not x.is_token), reverse=True)
            return mine[:n]
        if ts == "opp_creature":
            pool = self.g.legal_creature_targets(p)
            pool.sort(key=lambda x: (x.power, x.toughness), reverse=True)
            return pool[:n]
        if ts == "opp_player":
            opps = self.g.targetable_opponents(p)
            return [min(opps, key=lambda o: o.life)] if opps else []
        if ts == "own_perm":
            mine = [pm for pm in p.battlefield if pm.card.on_etb] or p.battlefield
            if not mine:
                return []
            return [max(mine, key=lambda x: (x.card.cost.cmc if x.card.cost else 0))]
        if ts in ("ben_artifact", "ben_creature", "own_nt_artifact"):
            # efectos beneficiosos (poner contadores / copiar): lo propio primero
            pool = [pm for pm in self._perm_pool(self._PERM_SPECS.get(ts, lambda x: "artifact" in x.card.types))
                    if ts != "own_nt_artifact" or (pm.controller is p and not pm.is_token)]
            pool.sort(key=lambda pm: (pm.controller is p, pm.card.cost.cmc if pm.card.cost else 0), reverse=True)
            return pool[:n]
        if ts in self._PERM_SPECS:
            # preferir permanentes del rival; el más caro primero
            pool = self._perm_pool(self._PERM_SPECS[ts])
            pool.sort(key=lambda pm: (pm.controller is not p,
                                      pm.card.cost.cmc if pm.card.cost else 0),
                      reverse=True)
            return pool[:n]
        if ts == "stack_spell":
            return [self.g.stack[-1]] if self.g.stack else []
        return None

    def _find_any_perm(self, uid):
        for pl in self.players:
            for pm in pl.battlefield:
                if pm.uid == uid:
                    return pm
        return None

    def _targets_for_spec(self, ts):
        """Objetivos legales que el humano puede elegir para un target_spec."""
        if ts == "own_creature":
            return [{"uid": pm.uid, "name": pm.name, "power": pm.power,
                     "toughness": pm.toughness, "from": "tuyo"}
                    for pm in self.human().creatures()]
        if ts == "opp_creature":
            return [{"uid": pm.uid, "name": pm.name, "power": pm.power,
                     "toughness": pm.toughness, "from": pm.controller.name}
                    for pm in self.g.legal_creature_targets(self.human())]
        if ts == "opp_player":
            return [{"idx": self.players.index(o), "name": o.name,
                     "from": f"{o.life} de vida"}
                    for o in self.g.targetable_opponents(self.human())]
        if ts == "own_nonpilot":
            return [{"uid": pm.uid, "name": pm.name, "power": pm.power,
                     "toughness": pm.toughness, "from": "tuyo"}
                    for pm in self.human().creatures() if not pm.has_subtype("Pilot")]
        if ts == "own_nt_artifact":
            return [{"uid": pm.uid, "name": pm.name, "power": None, "toughness": None,
                     "from": f"tuyo · VM {pm.card.cost.cmc if pm.card.cost else 0}"}
                    for pm in self.human().battlefield if "artifact" in pm.card.types and not pm.is_token]
        if ts == "own_perm":
            return [{"uid": pm.uid, "name": pm.name,
                     "power": pm.power if pm.is_creature() else None,
                     "toughness": pm.toughness if pm.is_creature() else None,
                     "from": "tuyo"}
                    for pm in self.human().battlefield]
        if ts in self._PERM_SPECS:
            return [{"uid": pm.uid, "name": pm.name,
                     "power": pm.power if pm.is_creature() else None,
                     "toughness": pm.toughness if pm.is_creature() else None,
                     "from": ("tuyo" if pm.controller is self.human()
                              else pm.controller.name)}
                    for pm in self._perm_pool(self._PERM_SPECS[ts])]
        if ts == "stack_spell":
            return [{"idx": k, "name": getattr(o.source, "name", "?")}
                    for k, o in enumerate(self.g.stack)]
        return []

    def _targets_for(self, card):
        prev = getattr(self.g, "_targeting_src", None)
        self.g._targeting_src = card          # protección: objetivos legales para ESTE hechizo
        try:
            return self._targets_for_spec(getattr(card, "target_spec", None))
        finally:
            self.g._targeting_src = prev

    # specs que EXIGEN al menos un objetivo (si no hay, la carta no se puede jugar).
    _MUST_TARGET = {"own_creature", "opp_creature", "opp_player", "own_perm",
                    "stack_spell", "any_artifact", "any_enchantment", "any_art_ench",
                    "any_planeswalker", "any_nonland", "any_perm", "any_acel",
                    "ben_artifact", "ben_creature", "own_nt_artifact", "own_nonpilot",
                    "attacking_creature", "attacking_you"}

    def _has_legal_target(self, card, precomputed=None):
        """False sólo si la carta EXIGE objetivo, no es modal y no hay ninguno legal.
        Los hechizos modales se evalúan por modo aparte (no se bloquean acá)."""
        if getattr(card, "modes", ()):
            return True
        ts = getattr(card, "target_spec", None)
        if ts not in self._MUST_TARGET or getattr(card, "target_count", 1) < 1:
            return True
        opts = precomputed if precomputed is not None else self._targets_for(card)
        return len(opts) > 0

    def _modes_for(self, card):
        """Modos de un hechizo modal para la UI: cada uno con sus objetivos legales."""
        modes = getattr(card, "modes", ()) or ()
        out = []
        for i, m in enumerate(modes):
            spec = m.get("target_spec")
            out.append({"i": i, "label": m.get("label", f"Modo {i + 1}"),
                        "target_spec": spec, "target_count": m.get("target_count", 1),
                        "targets": self._targets_for_spec(spec)})
        return out

    def _chosen_targets(self, card, target_uids, spec=None):
        """Traduce la elección del humano (lista de uids) a `targets` del motor.
        `spec` fuerza el target_spec (para el modo elegido de un modal)."""
        ts = spec if spec is not None else getattr(card, "target_spec", None)
        if ts is None:
            return []
        if not target_uids:
            return self._auto_targets(card)
        uids = target_uids if isinstance(target_uids, list) else [target_uids]
        if ts == "own_creature":
            out = []
            for uid in uids:
                pm = self._find_any_perm(uid)
                if pm is not None and pm.controller is self.human() and pm.card.is_creature():
                    out.append(pm)
            return out
        if ts == "opp_creature":
            out = []
            for uid in uids:
                pm = self._find_any_perm(uid)
                if pm is not None and self.g.can_target(self.human(), pm):
                    out.append(pm)
            return out
        if ts == "own_nonpilot":
            out = []
            for uid in uids:
                pm = self._find_any_perm(uid)
                if pm is not None and pm.controller is self.human() and pm.is_creature() \
                        and not pm.has_subtype("Pilot"):
                    out.append(pm)
            return out
        if ts in ("own_perm", "own_nt_artifact"):
            out = []
            for uid in uids:
                pm = self._find_any_perm(uid)
                if pm is not None and pm.controller is self.human() and (
                        ts == "own_perm" or ("artifact" in pm.card.types and not pm.is_token)):
                    out.append(pm)
            return out
        if ts in self._PERM_SPECS:
            pred = self._PERM_SPECS[ts]
            out = []
            for uid in uids:
                pm = self._find_any_perm(uid)
                if pm is not None and pred(pm) and self.g.can_target(self.human(), pm):
                    out.append(pm)
            return out
        if ts == "opp_player":
            opps = self.g.targetable_opponents(self.human())
            out = []
            for uid in uids:
                if isinstance(uid, int) and 0 <= uid < len(self.players):
                    pl = self.players[uid]
                    if pl in opps:
                        out.append(pl)
            return out
        if ts == "stack_spell":
            return [self.g.stack[u] for u in uids if 0 <= u < len(self.g.stack)]
        return None

    def _cascade_choose(self, card, ctrl):
        """Hook de cascada: el humano eligió cascadear un hechizo con objetivo.
        Arma un pending_choice con los objetivos legales; al confirmar, resuelve
        el hechizo gratis contra el objetivo elegido y lo manda al cementerio.
        Si no hay objetivo legal, lo resuelve igual (auto) para no trabar el flujo."""
        spec = getattr(card, "target_spec", None)
        opts = self._targets_for_spec(spec)

        def _resolve(targets):
            if getattr(card, "on_cast_resolve", None):
                card.on_cast_resolve(self.g, ctrl, targets or [])
            ctrl.graveyard.append(card)

        if not opts:
            _resolve(self._auto_targets(card))
            return

        keys = [o.get("uid", o.get("idx")) for o in opts]
        options = []
        for i, o in enumerate(opts):
            extra = f" · {o['from']}" if o.get("from") else ""
            options.append({"i": i, "name": f"{o['name']}{extra}"})

        def _apply(idx):
            if idx is None or not (0 <= idx < len(keys)):
                tgts = self._auto_targets(card)
            else:
                tgts = self._chosen_targets(card, [keys[idx]], spec=spec)
            _resolve(tgts)

        self.g.pending_choice = {
            "kind": "cascade_target",
            "prompt": f"Cascada: elegí el objetivo de {card.name}",
            "options": options,
            "card": card.name,
            "allow_none": False,
            "_apply": _apply,
        }

    # -- acciones del humano --------------------------------------------- #
    @_sync_retry
    def play_land(self, i):
        if not self._my_turn():
            return self.state()
        p = self.human()
        if 0 <= i < len(p.hand) and p.hand[i].is_land():
            self._snapshot()
            self.g.play_land(p, p.hand[i])
            self.g.resolve_stack()      # resolver landfall (incl. disparos desde cementerio)
            self.g.sba()
        return self.state()

    @_sync_retry
    def cast(self, i=None, zone="hand", target_uids=None, mode=None):
        if not self._my_turn():
            return self.state()
        self._snapshot()
        p = self.human()
        card = from_command = None
        if zone == "impulse":   # jugar una carta exiliada por "impulse" este turno
            if i is not None and 0 <= i < len(p.impulse):
                c = p.impulse[i]
                ok = self.g.play_land(p, c) if c.is_land() else self.g.cast(p, c)
                if ok is not False and c in p.impulse:
                    p.impulse.remove(c)
                self.g.sba()
            return self.state()
        if zone == "evoke":       # lanzar una criatura por evoke (ETB + sacrificio)
            if i is not None and 0 <= i < len(p.hand):
                self.g.cast_evoke(p, p.hand[i])
            return self.state()
        if zone == "suspend":     # suspender una carta de la mano
            if i is not None and 0 <= i < len(p.hand):
                _sus = getattr(p.hand[i], "suspend", None) or {}
                if _sus.get("x"):            # "Suspend X": el humano elige X (>= 1)
                    _c = p.hand[i]
                    _maxx = min(20, max(0, p.available_mana() - (_sus["cost"].cmc if _sus.get("cost") else 0)))
                    self.g.pending_choice = {
                        "kind": "x", "prompt": f"Elegí X para suspender {_c.name} (1 a {_maxx}).",
                        "options": [{"i": v, "name": f"X = {v}"} for v in range(1, _maxx + 1)],
                        "allow_none": True,
                        "_apply": lambda idx, _cc=_c: (self.g.suspend_card(p, _cc, x=idx)
                                                       if idx is not None else None)}
                else:
                    self.g.suspend_card(p, p.hand[i])
            return self.state()
        if zone == "companion":
            self.g.companion_to_hand(p)
            return self.state()
        if zone in ("mutate", "cleave", "awaken", "web", "reinforce", "transmute"):
            if i is not None and 0 <= i < len(p.hand):
                c = p.hand[i]
                if zone == "mutate":
                    tg = self._chosen_targets(c, target_uids, spec="own_creature") or []
                    hosts = [x for x in tg if not x.has_subtype("human")]
                    if not hosts:
                        hosts = sorted((x for x in p.creatures() if not x.has_subtype("human")),
                                       key=lambda x: x.power + x.toughness, reverse=True)
                    if hosts:
                        self.g.cast_mutate(p, c, hosts[0])
                elif zone in ("cleave", "awaken"):
                    tg = self._chosen_targets(c, target_uids) if c.target_spec else None
                    co = c.cleave_cost if zone == "cleave" else c.awaken_cost
                    self.g.cast_alt_effect(p, c, co, "_cleaved" if zone == "cleave"
                                           else "_awakened", targets=tg)
                elif zone == "web":
                    self.g.cast_web_slinging(p, c)
                elif zone == "reinforce":
                    tg = self._chosen_targets(c, target_uids, spec="own_creature") or [None]
                    self.g.reinforce(p, c, tg[0])
                else:
                    self.g.transmute(p, c)
                self.g.sba()
            return self.state()
        if zone == "offering":
            if i is not None and 0 <= i < len(p.hand):
                self.g.cast_offering(p, p.hand[i])
                self.g.sba()
            return self.state()
        if zone in ("overload", "plot", "warp", "prototype", "emerge", "impending", "converted"):
            if i is not None and 0 <= i < len(p.hand):
                c = p.hand[i]
                if zone == "impending":
                    self.g.cast_impending(p, c)
                elif zone == "converted":
                    self.g.cast_converted(p, c)
                elif zone == "overload":
                    self.g.cast_overload(p, c)
                elif zone == "plot":
                    self.g.plot_card(p, c)
                elif zone == "warp":
                    tg = self._chosen_targets(c, target_uids) if c.target_spec else None
                    self.g.cast_warp(p, c, targets=tg)
                elif zone == "prototype":
                    self.g.cast_prototype(p, c)
                else:
                    self.g.cast_emerge(p, c)
                self.g.sba()
            return self.state()
        if zone == "face_down":   # morph/disguise: boca abajo por {3}
            if i is not None and 0 <= i < len(p.hand):
                self.g.cast_face_down(p, p.hand[i])
                self.g.sba()
            return self.state()
        if zone == "bestow":      # bestow: como Aura sobre una criatura propia
            if i is not None and 0 <= i < len(p.hand):
                c = p.hand[i]
                tg = self._chosen_targets(c, target_uids, spec="own_creature") or []
                if not tg:
                    mine = sorted(p.creatures(), key=lambda x: (x.power, x.toughness),
                                  reverse=True)
                    tg = mine[:1]
                if tg:
                    self.g.cast_bestow(p, c, tg[0])
                    self.g.sba()
            return self.state()
        if zone in ("dash", "blitz"):   # cast alternativo con prisa
            if i is not None and 0 <= i < len(p.hand):
                self.g.cast_alt_haste(p, p.hand[i], zone)
            return self.state()
        if zone == "top_cast":    # lanzar la carta de arriba de la biblioteca (Future Sight)
            self.g.cast_from_top(p)
            self.g.sba()
            return self.state()
        if zone == "land_extra":  # tierra del cementerio / de la cima
            extra = self.g.extra_land_plays(p)
            if i is not None and 0 <= i < len(extra):
                self.g.play_land(p, extra[i])
                self.g.resolve_stack()
                self.g.sba()
            return self.state()
        if zone == "cycle":       # ciclar una carta de la mano
            if i is not None and 0 <= i < len(p.hand):
                self.g.cycle_card(p, p.hand[i])
            return self.state()
        if str(zone).startswith("hand_ability"):   # Channel: "discard this card: …"
            if i is not None and 0 <= i < len(p.hand):
                c = p.hand[i]
                k = int(str(zone).split(":")[1]) if ":" in str(zone) else 0
                abs_ = getattr(c, "hand_abilities", None) or ()
                if 0 <= k < len(abs_):
                    tg = self._chosen_targets(c, target_uids, spec=abs_[k].get("target_spec"))
                    self.g.activate_from_hand(p, c, k, targets=tg)
                    self.g.sba()
            return self.state()
        if zone == "adventure":   # lanzar la cara de aventura de una carta de la mano
            if i is not None and 0 <= i < len(p.hand):
                c = p.hand[i]
                spec = getattr(c, "adventure", {}).get("target_spec")
                tgts = self._chosen_targets(c, target_uids, spec=spec) if spec else None
                self.g.cast_adventure(p, c, targets=tgts)
            return self.state()
        if zone == "back":        # jugar la cara TRASERA de un DFC modal (mano)
            if i is not None and 0 <= i < len(p.hand):
                c = p.hand[i]
                bf = getattr(c, "back_face", None)
                spec = getattr(bf, "target_spec", None) if bf is not None else None
                chosen = None
                if bf is not None and getattr(bf, "modes", ()) and mode is not None:
                    idxs = mode if isinstance(mode, list) else [mode]
                    chosen = [m for m in idxs if 0 <= m < len(bf.modes)]
                    for m in chosen:
                        if bf.modes[m].get("target_spec"):
                            spec = bf.modes[m].get("target_spec")
                            break
                tgts = self._chosen_targets(bf, target_uids, spec=spec) if spec else None
                self.g.play_dfc_back(p, c, targets=tgts, chosen_modes=chosen)
                self.g.sba()
            return self.state()
        if zone == "graveyard":   # jugar/lanzar desde el CEMENTERIO (flashback, etc.)
            self._play_from_graveyard(p, i, target_uids, mode)
            return self.state()
        if zone == "exile":       # jugar desde el EXILIO persistente (foretell, etc.)
            self._play_from_exile(p, i, target_uids, mode)
            return self.state()
        if zone == "command":
            cand = [c for c in p.command if c.cost is None or
                    p.can_pay(Cost(c.cost.generic + p.tax_for(c), c.cost.pips))]
            if i is None and cand:
                card = cand[0]
            elif i is not None and 0 <= i < len(p.command):
                card = p.command[i]
            from_command = True
        else:
            if i is not None and 0 <= i < len(p.hand) and not p.hand[i].is_land():
                card = p.hand[i]
        if card is not None:
            modes = getattr(card, "modes", ())
            chosen = spec = None
            if modes and mode is not None:
                # `mode` puede ser un índice o una lista (cartas "choose two")
                idxs = mode if isinstance(mode, list) else [mode]
                chosen = [m for m in idxs if 0 <= m < len(modes)]
                # objetivo del primer modo elegido que pida uno
                for m in chosen:
                    if modes[m].get("target_spec"):
                        spec = modes[m].get("target_spec")
                        break
            # regla: un hechizo que EXIGE objetivo y no tiene ninguno legal no se
            # puede lanzar (evita "quemar" la carta sin efecto).
            if not self._has_legal_target(card):
                self.g.log(f"{card.name} no se puede lanzar: sin objetivos legales")
                if self._undo:
                    self._undo.pop()          # deshacer el snapshot (no pasó nada)
                return self.state()
            targets = self._chosen_targets(card, target_uids, spec=spec)
            if getattr(card, "x_spell", False):
                self._prompt_x(p, card, bool(from_command), targets, chosen)
            else:
                self._cast_decided(p, card, bool(from_command), targets, chosen)
        return self.state()

    # -- decisiones del humano al lanzar / activar ---------------------------- #
    def _ask_chain(self, questions, finish):
        """Pregunta en cadena (una decisión por vez) y al final llama finish(respuestas).
        questions: [(clave, kind, prompt, [(etiqueta, valor), …])]."""
        answers = {}

        def step(k):
            if k >= len(questions):
                finish(answers)
                return
            key, kind, prompt, opts = questions[k]

            def _apply(idx, _k=k, _key=key, _opts=opts):
                val = _opts[idx][1] if idx is not None and 0 <= idx < len(_opts) else None
                if _key == "sac":
                    answers.setdefault("sac", []).append(val) if val is not None else None
                else:
                    answers[_key] = val
                step(_k + 1)
            self.g.pending_choice = {
                "kind": kind, "prompt": prompt, "allow_none": False, "_apply": _apply,
                "options": [{"i": i, "name": lab, "ok": True} for i, (lab, _v) in enumerate(opts)],
            }
        step(0)

    @staticmethod
    def _pm_label(pm):
        return f"{pm.name} {pm.power}/{pm.toughness}" if pm.is_creature() else pm.name

    def _cast_questions(self, p, card, from_command=False):
        """Costes que el HUMANO decide al lanzar: qué sacrificar (coste adicional) y si
        paga los opcionales (kicker, buyback, bargain, casualty, teamwork/blight/…, fuse)."""
        g = self.g
        qs = []
        base = card.cost or Cost(0, ())
        tax = p.tax_for(card) if from_command else 0
        red = getattr(card, "cost_reduction", 0) or 0
        gen0 = max(0, base.generic + tax - red)
        add = getattr(card, "additional_cost", None) or {}
        if add.get("sacrifice"):
            pool = g.addcost_sac_pool(p, card)
            if len(pool) > 1:
                qs.append(("sac", "sacrifice", f"{card.name}: elegí qué sacrificar (coste adicional).",
                           [(self._pm_label(pm), pm) for pm in pool]))
        kick = getattr(card, "_kicker_cost", 0) or 0
        if kick and getattr(card, "_multikicker", False) and p.can_pay(Cost(gen0 + kick, base.pips)):
            n_max = 0
            while n_max < 12 and p.can_pay(Cost(gen0 + kick * (n_max + 1), base.pips)):
                n_max += 1
            qs.append(("kicker", "amount", f"¿Cuántas veces pagás multikicker ({{{kick}}} cada una) para {card.name}?",
                       [(f"{k} vez/veces (+{{{kick * k}}})" if k else "Ninguna", k) for k in range(0, n_max + 1)]))
        elif kick and p.can_pay(Cost(gen0 + kick, base.pips)):
            qs.append(("kicker", "opt_cost", f"¿Pagar kicker ({{{kick}}} más) para {card.name}?",
                       [(f"Sí, con kicker (+{{{kick}}})", True), ("No", False)]))
        ks = getattr(card, "_kicker_sac", None)
        if ks and len(g._sacrifice_candidates(p, ks[1], ks[0])) >= ks[0]:
            qs.append(("kicker", "opt_cost", f"¿Kicker de {card.name}: sacrificar {ks[0]} {ks[1]}(s)?",
                       [("Sí, sacrificar", True), ("No", False)]))
        ktp = getattr(card, "_kicker_tap", None)
        if ktp and sum(1 for pm in p.battlefield if not pm.tapped and ktp[1](pm)) >= ktp[0]:
            qs.append(("kicker", "opt_cost", f"¿Kicker de {card.name}: girar {ktp[2]}?",
                       [("Sí, girar", True), ("No", False)]))
        rtp = getattr(card, "_replicate_tap", None)
        if rtp:
            _nrt = sum(1 for pm in p.battlefield if not pm.tapped and rtp(pm))
            if _nrt:
                qs.append(("replicate", "amount", f"¿Cuántas veces replicás {card.name}? (girás una criatura por copia)",
                           [(f"{k} vez/veces" if k else "Ninguna", k) for k in range(0, _nrt + 1)]))
        bb = getattr(card, "_buyback_cost", 0) or 0
        if bb and p.can_pay(Cost(gen0 + bb, base.pips)):
            qs.append(("buyback", "opt_cost", f"¿Pagar buyback ({{{bb}}} más)? La carta vuelve a tu mano.",
                       [(f"Sí, buyback (+{{{bb}}})", True), ("No", False)]))
        if getattr(card, "bargain", False):
            pool = [pm for pm in p.battlefield if not p.is_commander(pm.card) and (pm.is_token or (
                not pm.is_creature() and not pm.card.is_land() and {"artifact", "enchantment"} & pm.card.types))]
            if pool:
                qs.append(("bargain", "opt_cost", f"¿Bargain para {card.name}? (sacrificar un artefacto, encantamiento o ficha)",
                           [("No hacer bargain", None)] + [(f"Sacrificar {self._pm_label(pm)}", pm) for pm in pool]))
        cas = g.casualty_of(p, card) if hasattr(g, "casualty_of") else getattr(card, "casualty", 0)
        if cas:
            pool = [pm for pm in p.creatures() if pm.power >= cas and not p.is_commander(pm.card)]
            if pool:
                qs.append(("casualty", "opt_cost", f"¿Casualty {cas} para {card.name}? (sacrificar para copiar el hechizo)",
                           [("No", None)] + [(f"Sacrificar {self._pm_label(pm)}", pm) for pm in pool]))
        oa = getattr(card, "opt_add", None)
        if oa:
            names = {"teamwork": "teamwork (girar criaturas)", "blight": "blight (contador -1/-1)",
                     "evidence": "reunir evidencia (exiliar del cementerio)", "waterbend": "waterbend"}
            qs.append(("opt_add", "opt_cost", f"¿Pagar el coste opcional {names.get(oa[0], oa[0])} {oa[1]} de {card.name}?",
                       [("Sí", True), ("No", False)]))
        bf = getattr(card, "back_face", None)
        if getattr(card, "fuse", False) and bf is not None and bf.cost is not None and \
                p.can_pay(Cost(gen0 + bf.cost.generic, tuple(base.pips) + tuple(bf.cost.pips))):
            qs.append(("fuse", "opt_cost", f"¿Lanzar {card.name} fusionada (las dos mitades)?",
                       [("Sí, las dos mitades", True), ("No, solo esta mitad", False)]))
        return qs

    def _with_prefs(self, prefs, fn):
        """Corre `fn` con las decisiones del humano visibles para el motor."""
        self.g._human_pref = prefs
        try:
            return fn()
        finally:
            self.g._human_pref = None

    def _cast_decided(self, p, card, from_command, targets, chosen, x_value=None):
        """Lanza preguntando antes los costes que decide el humano."""
        def _go(ans):
            self._with_prefs(ans, lambda: self.g.cast(p, card, from_command=from_command, targets=targets,
                                                      chosen_modes=chosen, x_value=x_value))
            self.g.sba()
        qs = self._cast_questions(p, card, from_command)
        if not qs:
            _go({})
        else:
            self._ask_chain(qs, _go)

    def _prompt_x(self, p, card, from_command, targets, chosen):
        """Deja que el HUMANO elija X (0..máximo pagable) antes de lanzar."""
        base = card.cost
        extra = p.tax_for(card) if from_command else 0
        red = getattr(card, "cost_reduction", 0) or 0
        base_cmc = max(0, (base.cmc if base else 0) + extra - red)
        xc = max(1, getattr(card, "x_count", 1))        # maná por cada punto de X
        maxx = min(20, max(0, (p.available_mana() - base_cmc) // xc))
        if (getattr(card, "additional_cost", None) or {}).get("exile_gy_x"):
            maxx = min(maxx, sum(1 for c in p.graveyard if c is not card))

        def _apply(idx):
            x = idx if idx is not None else 0
            self._cast_decided(p, card, from_command, targets, chosen, x_value=x)

        self.g.pending_choice = {
            "kind": "x",
            "prompt": f"Elegí X para {card.name} (0 a {maxx}).",
            "options": [{"i": v, "name": f"X = {v}"} for v in range(maxx + 1)],
            "allow_none": False, "_apply": _apply,
        }

    def _play_from_graveyard(self, p, i, target_uids, mode):
        """Fase A: jugar una carta desde el cementerio (delega en el motor, que la
        comparte con los bots). Acá solo se resuelven modos/objetivos del humano."""
        if i is None or not (0 <= i < len(p.graveyard)):
            return
        c = p.graveyard[i]
        modes = getattr(c, "modes", ())
        chosen = spec = None
        if modes and mode is not None and 0 <= mode < len(modes):
            chosen = [mode]
            spec = modes[mode].get("target_spec")
        targets = self._chosen_targets(c, target_uids, spec=spec) if spec else None
        self.g.play_from_graveyard(p, c, targets=targets, chosen_modes=chosen)

    def _play_from_exile(self, p, i, target_uids, mode):
        """Fase B: lanzar desde el exilio persistente (delega en el motor)."""
        if i is None or not (0 <= i < len(p.exile_play)):
            return
        c = p.exile_play[i]
        modes = getattr(c, "modes", ())
        chosen = spec = None
        if modes and mode is not None and 0 <= mode < len(modes):
            chosen = [mode]
            spec = modes[mode].get("target_spec")
        targets = self._chosen_targets(c, target_uids, spec=spec) if spec else None
        self.g.play_from_exile(p, c, targets=targets, chosen_modes=chosen)

    @_sync_retry
    def foretell(self, i):
        """Predice (foretell) una carta de la mano (delega en el motor)."""
        if not self._my_turn():
            return self.state()
        self._snapshot()
        p = self.human()
        if i is not None and 0 <= i < len(p.hand):
            self.g.foretell_card(p, p.hand[i])
        return self.state()

    @_sync_retry
    def activate_gy(self, i, index=0, target_uids=None):
        """Fase C: activa una habilidad de una carta EN EL CEMENTERIO (delega)."""
        if not self._my_turn():
            return self.state()
        self._snapshot()
        p = self.human()
        if i is not None and 0 <= i < len(p.graveyard):
            self.g.activate_gy_ability(p, p.graveyard[i], index)
        return self.state()

    @_sync_retry
    def attack(self, uids=None, target_index=None, assign=None, target_pw=None):
        """Declara atacantes. Con `assign` (lista de {uid, target, pw}) cada atacante
        puede ir contra un rival o planeswalker distinto. Si no, todos los `uids`
        atacan al rival `target_index` (o al planeswalker `target_pw`)."""
        if not self._my_turn() or self.attacked:
            return self.state()
        p = self.human()
        foes = self.g.opponents(p)
        if not foes:
            return self.state()

        def _foe(idx):
            if idx is not None:
                for f in foes:
                    if self.players.index(f) == int(idx):
                        return f
            return foes[0]

        def _target(idx, pw_uid):
            # un planeswalker rival tiene prioridad si se indicó su uid
            if pw_uid is not None:
                pm = self._find_any_perm(pw_uid)
                if (pm is not None and pm.is_planeswalker()
                        and pm.controller in foes):
                    return pm
            return _foe(idx)

        self.g._begin_combat(p)
        chosen = []
        if assign:                       # asignación por atacante (multi-objetivo)
            for a in assign:
                pm = self._find_perm(a.get("uid"))
                if pm is not None and pm.can_attack():
                    chosen.append((pm, _target(a.get("target"), a.get("pw"))))
        else:
            target = _target(target_index, target_pw)
            for uid in (uids or []):
                pm = self._find_perm(uid)
                if pm is not None and pm.can_attack():
                    chosen.append((pm, target))
        self.attacked = True
        # atacar revela información (bloqueos del rival, daño): ya no se deshace
        self._undo = []
        declared = self.g._declare_attackers(p, chosen)
        self.g.sba()
        if not declared or len(self.g.alive()) <= 1:
            if len(self.g.alive()) <= 1:
                self._finish()
                return self.state()
            return self._after_human_combat(p)
        # los rivales bloquean (o el humano elige cómo, si "elige qué criaturas
        # bloquean": Master Warcraft / Odric); después el PASO DE DAÑO (ventana para
        # trucos), el daño y el paso de fin de combate (con su ventana).
        cont = lambda: self._after_human_combat(p)      # noqa: E731
        return self._resume_flow(lambda: self._combat_after_declare(p, declared, cont), cont)

    def _after_human_combat(self, p):
        """Tras el daño del combate propio del humano: maneja combate adicional y
        deja al humano en su fase principal."""
        if not p.lost:
            self.g.emit("main2", player=p)      # segunda fase principal (survival)
            self.g.resolve_stack()
            self.g.sba()
        # fase de combate adicional (Aggravated Assault, etc.): permite atacar de nuevo
        if getattr(self.g, "extra_combats", 0) > 0 and len(self.g.alive()) > 1:
            self.g.extra_combats -= 1
            self.attacked = False
            self.g.log(f"{p.name}: podés atacar otra vez (combate adicional)")
        if len(self.g.alive()) <= 1:
            self._finish()
        self.phase = "main"
        return self.state()

    @_sync_retry
    def activate(self, uid, index=0):
        """Activa una habilidad de lealtad de un planeswalker del humano."""
        if not self._my_turn():
            return self.state()
        pm = self._find_perm(uid)
        _la = pm.loyalty_abils()[0] if pm is not None and pm.is_planeswalker() else ()
        if pm is not None and 0 <= int(index) < len(_la) and getattr(_la[int(index)][0], "is_x", False):
            loy = pm.counters.get("loyalty", 0)        # "−X": el humano elige X

            def _apply(idx, _pm=pm, _i=int(index)):
                if idx is None:
                    return
                self._snapshot()
                self.g.activate_loyalty(_pm, _i, x=idx)
                self.g.sba()
                if len(self.g.alive()) <= 1:
                    self._finish()
            self.g.pending_choice = {
                "kind": "x", "prompt": f"Elegí X para −X de {pm.name} (0 a {loy}).",
                "options": [{"i": v, "name": f"X = {v}"} for v in range(loy + 1)],
                "allow_none": True, "_apply": _apply}
            return self.state()
        if pm is not None:
            self._snapshot()
            self.g.activate_loyalty(pm, int(index))
            self.g.sba()
            if len(self.g.alive()) <= 1:
                self._finish()
        return self.state()

    @_sync_retry
    def end_turn(self):
        if not self._my_turn():
            return self.state()
        p = self.human()
        # descarte por mano (más de 7): lo elige EL HUMANO, no su IA
        if len(p.hand) > 7 and self.g.pending_choice is None:
            self._prompt_discard(p)
            return self.state()
        self._finish_end_turn(p)
        return self.state()

    def _prompt_discard(self, p):
        """Pide al humano qué carta descartar (una a una) hasta quedar en 7."""
        def _apply(idx):
            if idx is not None and 0 <= idx < len(p.hand):
                c = p.hand.pop(idx)
                p.graveyard.append(c)
                self.g.emit("to_graveyard", player=p, card=c)
                self.g.log(f"{p.name} descarta {c.name}")
            if len(p.hand) > 7:
                self._prompt_discard(p)      # seguir descartando
            else:
                self._finish_end_turn(p)
        extra = len(p.hand) - 7
        self.g.pending_choice = {
            "kind": "discard",
            "prompt": f"Tenés {len(p.hand)} cartas: descartá hasta quedar en 7 "
                      f"(faltan {extra}).",
            "options": [{"i": j, "name": c.name, "is_land": c.is_land()}
                        for j, c in enumerate(p.hand)],
            "allow_none": False, "_apply": _apply,
        }

    def _finish_end_turn(self, p):
        self._undo = []                 # no se puede deshacer entre turnos
        self.opp_turns = []             # empezar a capturar los turnos rivales de nuevo
        self.g.end_turn(p)
        self.g.sba()
        if getattr(self, "_ctrl_restore", None) is not None:
            # terminó el turno rival que controlabas (Sorin Markov −7): volvés a ser vos
            self.human_index = self._ctrl_restore
            self._ctrl_restore = None
            self.g.interactive_human = self.human()
        self._advance_to_human()

    # -- reintento con la decisión del humano (Game.sync_choice) ---------- #
    def _sync_possible(self):
        """¿El humano tiene (o puede llegar a tener) un reemplazo que le pregunta
        antes del evento? Solo entonces se guarda el estado previo a cada acción."""
        hu = self.human()
        return any(getattr(c, "sync_choice_src", False) for z in (
            hu.library, hu.hand, hu.command, hu.graveyard, hu.exile) for c in z) or any(
            getattr(pm.card, "sync_choice_src", False) for pm in hu.battlefield)

    def _quiet(self):
        return (self.phase == "main" and self._my_turn() and self.mode is None
                and self.g.pending_choice is None and not self.g.choice_queue)

    def _sync_snapshot(self):
        st = {k: (list(v) if isinstance(v, list) else v) for k, v in self.__dict__.items()
              if k not in ("g", "players", "_undo")}
        return copy.deepcopy(self.g, {id(self): self}), st, len(self._undo)

    def _sync_restore(self, snap):
        g, st, n_undo = snap
        self.g = g
        self.players = self.g.players
        self.__dict__.update(st)
        del self._undo[n_undo:]
        self.g.interactive_human = self.human()
        self.g._fast_cast = None

    # -- deshacer jugada (fase principal del humano) --------------------- #
    def _snapshot(self):
        """Guarda el estado ANTES de una acción mutadora, para poder deshacerla.
        Solo en la fase principal del humano y sin una decisión pendiente."""
        if (self.phase == "main" and self._my_turn()
                and self.g.pending_choice is None):
            # memo {self: self}: los hooks del motor (reaction_check,
            # cascade_target_hook) son métodos de ESTA capa; sin el memo, el
            # deepcopy copiaba el InteractiveGame entero con todos los snapshots
            # anteriores adentro (crecía exponencial) y, tras deshacer, los hooks
            # quedaban apuntando a una copia vieja (sin ventanas de reacción).
            self._undo.append((copy.deepcopy(self.g, {id(self): self}), self.attacked))
            if len(self._undo) > 25:
                self._undo.pop(0)

    def can_undo(self):
        return bool(self._undo) and self._my_turn()

    def undo(self):
        """Vuelve al estado previo a la última jugada del turno."""
        if not self._undo or not self._my_turn():
            return self.state()
        g, attacked = self._undo.pop()
        self.g = g
        self.players = self.g.players        # el deepcopy creó jugadores nuevos
        self.g.interactive_human = self.human()
        self.attacked = attacked
        return self.state()

    # -- estado serializable --------------------------------------------- #
    def legal(self):
        p = self.human()
        lands, casts, attackers, activatables = [], [], [], []
        impulse = []
        graveyard = []
        exile_play, foretell_hand, gy_abilities = [], [], []
        if self._my_turn():
            for i, c in enumerate(p.impulse):   # exiliadas por impulse, jugables hoy
                playable = (c.is_land() and p.lands_played < self.g.land_limit(p)) or \
                           (not c.is_land() and c.cost is not None and p.can_pay(self.g.effective_cost(p, c)))
                impulse.append({"i": i, "name": c.name, "cost": _cost_str(c),
                                "is_land": c.is_land(), "playable": playable})
            for i, c in enumerate(p.exile_play):   # exilio persistente (foretell, etc.)
                pc = getattr(c, "_play_cost", None) or c.cost
                playable = (c.is_land() and p.lands_played < self.g.land_limit(p)) or \
                           (not c.is_land() and (pc is None or p.can_pay(pc)))
                if getattr(c, "_plot_turn", None) == self.g.turn:
                    playable = False         # plot: en un turno posterior
                _epc = getattr(c, "_ep_cond", None)
                if playable and _epc is not None and not _epc(self.g, p, c):
                    playable = False         # permiso condicionado ("during your turn, if …")
                exile_play.append({"i": i, "name": c.name,
                                   "cost": _cost_str_cost(pc) if pc else "0",
                                   "is_land": c.is_land(), "playable": playable})
            for i, c in enumerate(p.hand):        # cartas que se pueden predecir (foretell)
                fc = getattr(c, "foretell", None)
                if fc is not None:
                    foretell_hand.append({"i": i, "name": c.name,
                                          "playable": p.can_pay(self.g.special_cost(p, c, "foretell", Cost(2, ())))})
            for i, c in enumerate(p.graveyard):   # habilidades activadas desde el cementerio
                for j, ab in enumerate(self.g.gy_abilities_of(p, c)):
                    cost = ab.get("cost")
                    gy_abilities.append({"i": i, "index": j, "name": c.name,
                                         "label": ab.get("label", "Habilidad"),
                                         "cost": _cost_str_cost(cost) if cost else "0",
                                         "playable": (cost is None or p.can_pay(cost)) and (
                                             ab.get("can") is None or ab["can"](self.g, p, c))})
            for i, c in enumerate(p.graveyard):   # jugables desde el cementerio
                gp = self.g.gy_play_of(p, c)
                if not gp:
                    continue
                cost = gp.get("cost")
                playable = cost is None or p.can_pay(cost)
                if gp.get("mode") == "escape":
                    need = gp.get("exile_n", 0) or 0
                    playable = playable and (len(p.graveyard) - 1) >= need
                graveyard.append({"i": i, "name": c.name,
                                  "cost": _cost_str_cost(cost) if cost else "0",
                                  "mode": gp.get("mode"), "playable": playable})
            for i, c in enumerate(p.hand):
                if c.is_land():
                    if p.lands_played < self.g.land_limit(p):
                        lands.append({"i": i, "name": c.name})
                elif c.cost is not None and p.can_pay_for(self.g.effective_cost(p, c), c):
                    tgts = self._targets_for(c)
                    entry = {"i": i, "name": c.name, "zone": "hand",
                             "cost": _cost_str(c),
                             "target_spec": getattr(c, "target_spec", None),
                             "target_count": getattr(c, "target_count", 1),
                             "targets": tgts,
                             "modes": self._modes_for(c),
                             "mode_pick": self.g.mode_pick_for(p, c)}
                    if not self._has_legal_target(c, tgts):
                        entry["castable"] = False
                        entry["reason"] = "Sin objetivos legales"
                    elif not self.g.aura_has_host(p, c):
                        entry["castable"] = False
                        entry["reason"] = "No hay a qué anexarla"
                    casts.append(entry)
                # Suspend: opción extra para suspender (se lanza gratis en N turnos).
                sus = getattr(c, "suspend", None)
                if sus and p.can_pay(Cost(sus["cost"].generic + (1 if sus.get("x") else 0), sus["cost"].pips)
                                     if sus.get("x") and sus.get("cost") is not None else sus["cost"]):
                    casts.append({
                        "i": i, "name": f"{c.name} (suspend {'X' if sus.get('x') else sus['n']})", "zone": "suspend",
                        "cost": _cost_str_cost(sus["cost"]), "target_spec": None,
                        "target_count": 1, "targets": [], "modes": [], "mode_pick": 1})
                # Evoke: opción extra para lanzar por evoke (ETB + sacrificio).
                ev = getattr(c, "evoke_cost", None)
                if ev and p.can_pay(ev):
                    casts.append({
                        "i": i, "name": f"{c.name} (evoke)", "zone": "evoke",
                        "cost": _cost_str_cost(ev), "target_spec": None,
                        "target_count": 1, "targets": [], "modes": [], "mode_pick": 1})
                # Dash / Blitz: cast alternativo con prisa.
                for _kw, _attr in (("dash", "dash_cost"), ("blitz", "blitz_cost")):
                    _co = self.g.alt_haste_cost(p, c, _kw)
                    if _co and p.can_pay(_co):
                        casts.append({
                            "i": i, "name": f"{c.name} ({_kw})", "zone": _kw,
                            "cost": _cost_str_cost(_co), "target_spec": None,
                            "target_count": 1, "targets": [], "modes": [], "mode_pick": 1})
                # Morph / Megamorph / Disguise: lanzarla boca abajo por {3}.
                _fk = ("disguise" if getattr(c, "disguise_cost", None) is not None
                       else "morph" if (getattr(c, "morph_cost", None) is not None
                                        or getattr(c, "morph_alt", None) is not None) else None)
                if _fk and p.can_pay(Cost(3, ())):
                    casts.append({
                        "i": i, "name": f"{c.name} (boca abajo, {_fk})", "zone": "face_down",
                        "cost": "{3}", "target_spec": None,
                        "target_count": 1, "targets": [], "modes": [], "mode_pick": 1})
                # Bestow: lanzarla como Aura sobre una criatura tuya.
                _bc = getattr(c, "bestow_cost", None)
                if _bc is not None and p.can_pay(_bc):
                    _bt = self._targets_for_spec("own_creature")
                    casts.append({
                        "i": i, "name": f"{c.name} (bestow, como Aura)", "zone": "bestow",
                        "cost": _cost_str_cost(_bc), "target_spec": "own_creature",
                        "target_count": 1, "targets": _bt, "modes": [], "mode_pick": 1,
                        **({} if _bt else {"castable": False,
                                           "reason": "Sin criaturas para encantar"})})
                # batch 3: mutate / cleave / awaken / web-slinging / reinforce / transmute
                _mc = getattr(c, "mutate_cost", None)
                if _mc is not None and p.can_pay(_mc):
                    _mt = [{"uid": pm.uid, "name": pm.name, "power": pm.power,
                            "toughness": pm.toughness, "from": "tuyo"}
                           for pm in p.creatures() if not pm.has_subtype("human")]
                    casts.append({
                        "i": i, "name": f"{c.name} (mutar)", "zone": "mutate",
                        "cost": _cost_str_cost(_mc), "target_spec": "own_creature",
                        "target_count": 1, "targets": _mt, "modes": [], "mode_pick": 1,
                        **({} if _mt else {"castable": False,
                                           "reason": "Sin criatura no Humana"})})
                for _z, _lbl, _co in (
                        ("cleave", "hendir", getattr(c, "cleave_cost", None)),
                        ("awaken", "despertar", getattr(c, "awaken_cost", None)),
                        ("web", "lanzar telarañas", getattr(c, "web_slinging_cost", None)),
                        ("reinforce", "reforzar", (getattr(c, "reinforce", None) or {}).get("cost")),
                        ("transmute", "transmutar", getattr(c, "transmute_cost", None))):
                    if _co is None or not p.can_pay(_co):
                        continue
                    _sp = ("own_creature" if _z == "reinforce"
                           else getattr(c, "target_spec", None) if _z in ("cleave", "awaken")
                           else None)
                    casts.append({
                        "i": i, "name": f"{c.name} ({_lbl})", "zone": _z,
                        "cost": _cost_str_cost(_co), "target_spec": _sp,
                        "target_count": getattr(c, "target_count", 1),
                        "targets": self._targets_for_spec(_sp) if _sp else [],
                        "modes": [], "mode_pick": 1})
                # batch 2: overload / plot / warp / prototype / emerge
                for _z, _lbl, _co in (
                        ("overload", "sobrecarga", getattr(c, "overload_cost", None)),
                        ("plot", "plot: jugarla en otro turno gratis",
                         self.g.special_cost(p, c, "plot", getattr(c, "plot_cost", None))),
                        ("warp", "warp", getattr(c, "warp_cost", None)),
                        ("prototype", "prototipo", (getattr(c, "prototype", None) or {}).get("cost")),
                        ("impending", f"inminente {getattr(c, 'impending_n', 0)}",
                         getattr(c, "impending_cost", None)),
                        ("converted", "convertida", getattr(c, "mtmte_cost", None))):
                    if _co is not None and p.can_pay(_co):
                        _tg = self._targets_for(c) if _z == "warp" else []
                        casts.append({
                            "i": i, "name": f"{c.name} ({_lbl})", "zone": _z,
                            "cost": _cost_str_cost(_co),
                            "target_spec": getattr(c, "target_spec", None) if _z == "warp" else None,
                            "target_count": getattr(c, "target_count", 1), "targets": _tg,
                            "modes": [], "mode_pick": 1})
                _of = self.g.offering_option(p, c) if getattr(c, "offering_sub", None) else None
                if _of:
                    casts.append({
                        "i": i, "name": f"{c.name} ({c.offering_sub} offering: sacrificar {_of[0].name})",
                        "zone": "offering", "cost": _cost_str_cost(_of[1]), "target_spec": None,
                        "target_count": 1, "targets": [], "modes": [], "mode_pick": 1})
                _em = self.g.emerge_option(p, c) if getattr(c, "emerge_cost", None) else None
                if _em:
                    casts.append({
                        "i": i, "name": f"{c.name} (emerge: sacrificar {_em[0].name})",
                        "zone": "emerge", "cost": _cost_str_cost(_em[1]), "target_spec": None,
                        "target_count": 1, "targets": [], "modes": [], "mode_pick": 1})
                # Cycling: descartar por robar una carta.
                for _k, _ha in enumerate(getattr(c, "hand_abilities", None) or ()):
                    if p.can_pay(_ha["cost"]):
                        _hs = _ha.get("target_spec")
                        _ht = self._targets_for_spec(_hs) if _hs else []
                        if _hs in self._MUST_TARGET and not _ht:
                            continue
                        casts.append({
                            "i": i, "name": f"{c.name} (descartar: {_ha.get('label', '')})",
                            "zone": f"hand_ability:{_k}", "cost": _cost_str_cost(_ha["cost"]),
                            "target_spec": _hs, "target_count": _ha.get("target_count", 1),
                            "targets": _ht, "modes": [], "mode_pick": 1})
                _cy = self.g.cycling_cost(p, c) if hasattr(self.g, "cycling_cost") else getattr(c, "cycling", None)
                if _cy and p.can_pay(_cy):
                    casts.append({
                        "i": i, "name": f"{c.name} (ciclar)", "zone": "cycle",
                        "cost": _cost_str_cost(_cy), "target_spec": None,
                        "target_count": 1, "targets": [], "modes": [], "mode_pick": 1})
                # Adventure: opción extra para lanzar la cara de aventura.
                adv = getattr(c, "adventure", None)
                if adv and p.can_pay(adv["cost"]):
                    aspec = adv.get("target_spec")
                    casts.append({
                        "i": i, "name": f"{c.name} — {adv['label']} (aventura)",
                        "zone": "adventure", "cost": _cost_str_cost(adv["cost"]),
                        "target_spec": aspec, "target_count": adv.get("target_count", 1),
                        "targets": self._targets_for_spec(aspec), "modes": [],
                        "mode_pick": 1})
                # Modal DFC: jugar la cara TRASERA desde la mano (tierra o hechizo
                # con su propio coste, p.ej. una Pathway o un DFC modal).
                bf = getattr(c, "back_face", None)
                if bf is not None and getattr(c, "dfc", None) == "modal":
                    if bf.is_land():
                        if p.lands_played < self.g.land_limit(p):
                            casts.append({
                                "i": i, "name": f"{bf.name} (dorso)", "zone": "back",
                                "cost": "tierra", "is_land": True, "target_spec": None,
                                "target_count": 1, "targets": [], "modes": [],
                                "mode_pick": 1})
                    elif bf.cost is not None and p.can_pay(bf.cost):
                        bspec = getattr(bf, "target_spec", None)
                        casts.append({
                            "i": i, "name": f"{bf.name} (dorso)", "zone": "back",
                            "cost": _cost_str(bf), "target_spec": bspec,
                            "target_count": getattr(bf, "target_count", 1),
                            "targets": self._targets_for(bf),
                            "modes": self._modes_for(bf),
                            "mode_pick": getattr(bf, "mode_pick", 1)})
            comp = getattr(p, "companion", None)
            if comp is not None:
                casts.append({"name": f"{comp.name} (compañero: a la mano)", "zone": "companion",
                              "cost": "{3}", "target_spec": None, "target_count": 1,
                              "targets": [], "modes": [], "mode_pick": 1,
                              **({} if p.can_pay(Cost(3, ())) else
                                 {"castable": False, "reason": "Sin maná"})})
            for c in p.command:
                pay = None if c.cost is None else Cost(c.cost.generic + p.tax_for(c),
                                                       c.cost.pips)
                if pay is None or p.can_pay(pay):
                    casts.append({"name": c.name, "zone": "command",
                                  "cost": _cost_str(c),
                                  "tax": p.tax_for(c)})
            if not self.attacked:
                for pm in p.creatures():
                    if pm.can_attack():
                        attackers.append({"uid": pm.uid, "name": pm.name,
                                          "power": pm.power, "toughness": pm.toughness,
                                          "keywords": sorted(pm.keywords)})
            for pm in p.battlefield:
                _la, texts = pm.loyalty_abils() if pm.is_planeswalker() else ((), ())
                if (_la and not pm.activated_this_turn and not pm.aura_flag("aura_no_activate")):
                    activatables.append({
                        "uid": pm.uid, "name": pm.name,
                        "loyalty": pm.counters.get("loyalty", 0),
                        "abilities": [{"i": i, "cost": "-X" if getattr(cost, "is_x", False) else cost,
                                       "text": texts[i] if i < len(texts) else ""}
                                      for i, (cost, _e) in enumerate(_la)],
                    })
        # habilidades activadas con maná (creaturas/permanentes/tierras)
        abilities = []
        for pm in list(p.battlefield) + list(getattr(p, "emblems", ()) or ()):   # emblemas con habilidad (Karn…)
            abs_ = getattr(pm.card, "activated_abilities", ()) or ()
            usable = []
            for i, ab in enumerate(abs_):
                # las habilidades NO se descartan: se muestran deshabilitadas con
                # el motivo, así no "desaparecen" al usar otra (girar / gastar maná).
                reason = None
                lr = ab.get("level_req")
                if ab.get("prepared") and not getattr(pm, "_prepared", False):
                    reason = "ya usada"
                elif lr is not None and pm.counters.get("level", 1) != lr - 1:
                    reason = f"requiere nivel {lr - 1}"
                elif ab.get("tap") and pm.tapped:
                    reason = "girada"
                elif ab.get("tap") and _sick(pm):
                    reason = "recién invocada"
                elif not p.can_pay_for(ab.get("cost"), pm, ab.get("spend_as_any"),
                                       exclude={pm} if ab.get("tap") else None):
                    reason = "sin maná"
                elif ab.get("timing") and not self.g.in_step(ab["timing"]):
                    reason = {"end_combat": "solo en el paso de fin de combate",
                              "begin_combat": "solo al inicio del combate",
                              "declare_attackers": "solo al declarar atacantes",
                              "declare_blockers": "solo al declarar bloqueadores"}.get(ab["timing"], "fuera de momento")
                elif not self.g.ability_allowed(pm, i, ab):
                    reason = ("ya usada" if ab.get("once") or ab.get("once_turn")
                              else "no atacó este turno" if ab.get("boast")
                              else "condición no cumplida")
                else:
                    reason = self._extra_cost_reason(p, pm, ab)
                _lbl = ab.get("label", f"Habilidad {i + 1}")
                _host = getattr(pm, "enchanting", None)
                if str(_lbl).startswith("Equipar") and _host is not None and _host in _host.controller.battlefield:
                    # ya está equipado: solo se puede MOVER a otra criatura tuya
                    if not any(c is not _host for c in p.creatures()):
                        reason = reason or f"ya equipada a {_host.name}"
                    _lbl = f"Mover equipo (está en {_host.name})"
                spec = ab.get("target_spec")
                _prev_ts = getattr(self.g, "_targeting_src", None)
                self.g._targeting_src = pm
                try:
                    ab_tgts = self._targets_for_spec(spec)
                finally:
                    self.g._targeting_src = _prev_ts
                if ab.get("not_self"):          # "becomes a copy of target …": no tiene sentido copiarse
                    ab_tgts = [x for x in ab_tgts if x.get("uid") != pm.uid]
                if (reason is None and spec in self._MUST_TARGET
                        and ab.get("target_count", 1) >= 1 and not ab_tgts):
                    reason = "sin objetivos legales"
                usable.append({"i": i, "label": _lbl,
                               "cost": _cost_str_cost(ab.get("cost")), "tap": bool(ab.get("tap")),
                               "target_spec": spec, "target_count": ab.get("target_count", 1),
                               "targets": ab_tgts,
                               "playable": reason is None, "reason": reason})
            if usable:
                abilities.append({"uid": pm.uid, "name": pm.name, "abilities": usable})

        atk_targets = []
        if self._my_turn() and not self.attacked:
            for f in self.g.opponents(p):
                atk_targets.append({"index": self.players.index(f),
                                    "name": f.name, "life": f.life})
                # planeswalkers del rival: también son objetivo de ataque
                for pm in f.battlefield:
                    if pm.is_planeswalker():
                        atk_targets.append({
                            "index": self.players.index(f), "pw_uid": pm.uid,
                            "name": f"{pm.name} (PW de {f.name})",
                            "life": pm.counters.get("loyalty", 0)})
        # tierras jugables fuera de la mano (Crucible of Worlds, Courser of Kruphix)
        if p.lands_played < self.g.land_limit(p):
            for k, c in enumerate(self.g.extra_land_plays(p)):
                src = "cementerio" if c in p.graveyard else "biblioteca"
                casts.append({"i": k, "name": f"{c.name} (jugar desde {src})", "zone": "land_extra",
                              "cost": "", "target_spec": None, "target_count": 1, "targets": [],
                              "modes": [], "mode_pick": 1})
        _top = self.g.castable_from_top(p) if self._my_turn() else None
        if _top is not None and _top.cost is not None and p.can_pay(self.g.effective_cost(p, _top)):
            casts.append({"i": 0, "name": f"{_top.name} (lanzar desde la biblioteca)", "zone": "top_cast",
                          "cost": _cost_str_cost(self.g.effective_cost(p, _top)), "target_spec": None,
                          "target_count": 1, "targets": [], "modes": [], "mode_pick": 1})
        return {"lands": lands, "casts": casts, "attackers": attackers,
                "face_up": self._face_up_opts(),
                "activatables": activatables, "abilities": abilities,
                "impulse": impulse,
                "graveyard": graveyard,
                "exile_play": exile_play,
                "foretell_hand": foretell_hand,
                "gy_abilities": gy_abilities,
                # habilidades de cartas SUSPENDIDAS (Greater Gargadon): en cualquier momento
                "susp_abilities": self._susp_entries() if self._my_turn() else [],
                "attack_targets": atk_targets,
                "can_attack": self._my_turn() and not self.attacked,
                "can_undo": self.can_undo(),
                "can_end": self._my_turn(),
                "mana": p.available_mana(),
                "mana_pool": p.pool_str(),       # maná flotante en la reserva ("{B}{B}{R}")
                "mana_sources": len(p.mana_sources())}

    @_sync_retry
    def activate_ability(self, uid, index=0, target_uids=None, x=None):
        if not self._my_turn():
            return self.state()
        pm = self._find_perm(uid)
        if pm is None:
            return self.state()
        self._snapshot()
        abs_ = getattr(pm.card, "activated_abilities", ()) or ()
        ab = abs_[index] if 0 <= index < len(abs_) else None
        if ab is None:
            return self.state()
        spec = ab.get("target_spec")
        tgt = self._chosen_targets(pm.card, target_uids, spec=spec) if spec else None
        # coste "Sacrifice a <tipo>": el humano elige QUÉ sacrificar (antes era automático)
        sac_o = ab.get("sacrifice_other")
        if sac_o and not getattr(self, "_sac_chosen", False):
            p = self.human()
            pool = self.g._sacrifice_candidates(p, sac_o["type"], 999, exclude=pm)
            n = sac_o["count"]
            if len(pool) > n:
                qs = [("sac", "sacrifice", f"«{ab.get('label', '')}»: elegí qué sacrificar"
                       + (f" ({k + 1} de {n})" if n > 1 else "") + ".",
                       [(self._pm_label(x), x) for x in pool]) for k in range(n)]

                def _go(ans, _uid=uid, _i=index, _tu=target_uids, _x=x):
                    self._sac_chosen = True
                    try:
                        self._with_prefs({"sac": ans.get("sac") or []},
                                         lambda: self.activate_ability(_uid, _i, _tu, _x))
                    finally:
                        self._sac_chosen = False
                self._ask_chain(qs, _go)
                return self.state()
        # Mycosynth Gardens: X = valor de maná del artefacto objetivo (no se pregunta)
        if ab.get("x_from_target_mv") and x is None:
            if not tgt:
                return self.state()
            x = tgt[0].card.cost.cmc if tgt[0].card.cost else 0
            self.g.activate_ability(pm, index, targets=tgt, x=x)
            self.g.sba()
            return self.state()
        # Moxite Refinery: "Remove X counters from an artifact or creature you control": el humano
        # elige de cuál permanente y cuántos (X).
        if ab.get("x_counters") and x is None:
            p = self.human()
            srcs = [s_ for s_ in p.battlefield if (s_.is_creature() or "artifact" in s_.card.types)
                    and sum(v for v in s_.counters.values() if v > 0) > 0]
            if not srcs:
                return self.state()
            _hp = getattr(self.g, "_human_pref", None)

            def _pick_src(si, _pm=pm, _i=index, _tg=tgt, _h=_hp, _srcs=srcs):
                if si is None or not (0 <= si < len(_srcs)):
                    return
                src = _srcs[si]
                mx = sum(v for v in src.counters.values() if v > 0)

                def _apply(idx, _src=src):
                    self.g._xctr_src = _src
                    try:
                        self._with_prefs(_h, lambda: self.g.activate_ability(_pm, _i, targets=_tg, x=(idx or 0)))
                    finally:
                        self.g._xctr_src = None
                    self.g.sba()
                self.g.pending_choice = {
                    "kind": "x",
                    "prompt": f"¿Cuántos contadores quitás de {src.name}? (X, 1 a {mx})",
                    "options": [{"i": v, "name": f"X = {v}"} for v in range(1, mx + 1)],
                    "allow_none": False, "_apply": _apply,
                }

            self.g.pending_choice = {
                "kind": "x",
                "prompt": f"«{ab.get('label', '')}»: ¿de qué permanente quitás los contadores?",
                "options": [{"i": k, "name": f"{s_.name} — " + ", ".join(
                    f"{v} {kk}" for kk, v in s_.counters.items() if v > 0)} for k, s_ in enumerate(srcs)],
                "allow_none": True, "_apply": _pick_src,
            }
            return self.state()
        # X que no es maná ("Sacrifice X other creatures"): el humano elige X (1..máximo)
        if ab.get("x_free") and x is None:
            maxx = min(20, ab["x_free"](self.g, pm))
            if maxx < 1:
                return self.state()
            _hp = getattr(self.g, "_human_pref", None)

            def _apply_xf(idx, _pm=pm, _i=index, _tg=tgt, _h=_hp):
                if idx is None:
                    return
                self._with_prefs(_h, lambda: self.g.activate_ability(_pm, _i, targets=_tg, x=idx))
                self.g.sba()
            self.g.pending_choice = {
                "kind": "x",
                "prompt": f"Elegí X para «{ab.get('label', '')}» (1 a {maxx}).",
                "options": [{"i": v, "name": f"X = {v}"} for v in range(1, maxx + 1)],
                "allow_none": True, "_apply": _apply_xf,
            }
            return self.state()
        # habilidad con {X}: el humano elige X (0..máximo pagable) antes de activar.
        if (ab.get("x_cost") or ab.get("x_energy")) and x is None:
            p = self.human()
            base = ab.get("cost").cmc if ab.get("cost") else 0
            maxx = min(20, max(0, p.available_mana() - base))
            if ab.get("x_energy"):          # "Pay X {E}": X hasta la energía que tenés
                maxx = min(20, getattr(p, "energy", 0))
            _hp = getattr(self.g, "_human_pref", None)

            def _apply(idx, _pm=pm, _i=index, _tg=tgt, _h=_hp):
                self._with_prefs(_h, lambda: self.g.activate_ability(_pm, _i, targets=_tg, x=(idx or 0)))
                self.g.sba()

            self.g.pending_choice = {
                "kind": "x",
                "prompt": f"Elegí X para «{ab.get('label', '')}» (0 a {maxx}).",
                "options": [{"i": v, "name": f"X = {v}"} for v in range(maxx + 1)],
                "allow_none": False, "_apply": _apply,
            }
            return self.state()
        if ab.get("pay_ask") is not None:
            # coste no-maná con elección (qué exiliar, de qué cementerio…): lo elige el humano
            _hp = getattr(self.g, "_human_pref", None) or {}

            def _go(ans, _pm=pm, _i=index, _tg=tgt, _x=x, _h=_hp):
                self._with_prefs({**_h, "pay": dict(ans)},
                                 lambda: self.g.activate_ability(_pm, _i, targets=_tg, x=(_x or 0)))
                self.g.sba()
            self._ask_dynamic(lambda a: ab["pay_ask"](self.g, pm, a), _go)
            return self.state()
        self.g.activate_ability(pm, index, targets=tgt, x=(x or 0))
        self.g.sba()
        return self.state()

    def export(self):
        """Relato COMPLETO de la partida + resumen, para descargar y analizar."""
        return {
            "players": [p.name for p in self.players],
            "human": self.players[self.human_index].name,
            "winner": self.winner,
            "turns": self.g.turn,
            "log": list(self.g.log_lines),
        }

    # -- boca abajo / ninjutsu (humano) ----------------------------------- #
    def _face_up_opts(self, only_playable=False):
        """Criaturas boca abajo del humano que puede dar vuelta (acción especial:
        en cualquier momento en que tenga prioridad)."""
        hu = self.human()
        out = []
        for pm in hu.battlefield:
            real = getattr(pm.card, "_real", None)
            if real is None or getattr(pm.card, "_bestow", False):
                continue
            cost = self.g.face_up_cost(pm)
            if cost is None:
                continue
            ok = hu.can_pay(cost)
            if only_playable and not ok:
                continue
            out.append({"uid": pm.uid, "name": real.name,
                        "cost": _cost_str_cost(cost), "playable": ok})
        return out

    def face_up(self, uid):
        """Dar vuelta una criatura boca abajo propia (en tu turno o en una ventana
        de combate)."""
        if not (self._my_turn() or self.mode in ("defense", "combat")):
            return self.state()
        pm = self._find_perm(uid)
        if pm is not None:
            self.g.turn_face_up(self.human(), pm)
            self.g.sba()
            if len(self.g.alive()) <= 1:
                self.mode = None
                self._finish()
        return self.state()

    def _ninjutsu_opts(self, declared=None):
        """Ninjutsu disponible en el paso de daño de TU ataque: cartas con ninjutsu
        pagables y atacantes tuyos sin bloquear que pueden volver a la mano."""
        if declared is None:
            if self.mode != "combat":
                return []
            declared = getattr(self, "_combat_declared", [])
        hu = self.human()
        declared = [a for a in declared if a in a.controller.battlefield]
        unb = self.g.unblocked_attackers(hu, declared)
        if not unb:
            return []
        out = []
        for c, zone in self.g.ninjutsu_options(hu, declared):
            src = hu.hand if zone == "hand" else hu.command
            out.append({"i": src.index(c), "zone": zone, "name": c.name,
                        "cost": _cost_str_cost(c.ninjutsu_cost),
                        "attackers": [{"uid": a.uid, "name": a.name,
                                       "power": a.power, "toughness": a.toughness}
                                      for a in unb]})
        return out

    def ninjutsu(self, i, zone="hand", attacker_uid=None):
        """Usa ninjutsu en el paso de daño de tu ataque."""
        if self.mode != "combat":
            return self.state()
        hu = self.human()
        src = hu.hand if zone == "hand" else hu.command
        if i is None or not (0 <= i < len(src)):
            return self.state()
        atk = self._find_perm(attacker_uid)
        if atk is None:
            return self.state()
        perm = self.g.ninjutsu(hu, src[i], atk, self._combat_declared)
        if perm is not None:
            self.g.sba()
        return self.state()

    def _response_entries(self, me):
        """Hechizos que el humano puede lanzar ahora a velocidad de instantáneo:
        instantáneos/destello de la mano (cuya restricción de momento se cumpla) y la
        cima de la biblioteca con permiso de destello (Elsha)."""
        out = [{
            "i": i, "name": c.name, "cost": _cost_str(c),
            "target_spec": getattr(c, "target_spec", None),
            "target_count": getattr(c, "target_count", 1),
            "targets": self._targets_for(c),
            "modes": self._modes_for(c), "mode_pick": self.g.mode_pick_for(me, c),
        } for i, c in enumerate(me.hand)
            if _fast(c, self.g) and self._fast_payable(me, c) and self._cast_ok(c)]
        top = self._top_flash(me)
        if top is not None:
            out.append({"i": -1, "zone": "top", "name": f"{top.name} (cima de la biblioteca)",
                        "cost": _cost_str_cost(self.g.effective_cost(me, top)),
                        "target_spec": getattr(top, "target_spec", None),
                        "target_count": getattr(top, "target_count", 1),
                        "targets": self._targets_for(top), "modes": [], "mode_pick": 1})
        return out

    def _defense_state(self):
        """Datos de la ventana de defensa: quién ataca, con qué se puede bloquear
        (las criaturas del humano, o las de los rivales cuyos bloqueos elige: Master
        Warcraft / Odric) y qué instantáneos puede lanzar en respuesta."""
        me = self.human()
        g = self.g
        defs = getattr(self, "_block_defs", None) or [me]
        incoming = self._defense_incoming()
        attackers = [{
            "uid": a.uid, "name": a.name, "power": a.power, "toughness": a.toughness,
            "commander": self.g.commander_owner(a.card) is not None,
            "from": a.controller.name,
            # a quién ataca: None = a tu vida; si no, el nombre del planeswalker tuyo
            # (un Permanent tiene .card; el jugador no).
            "vs_pw": (getattr(a.attacking, "name", None)
                      if hasattr(a.attacking, "card") else None),
            "vs": g._def_player(a).name if g._def_player(a) is not None else "",
            "flying": a.has("flying"),   # solo bloqueable con volar/alcance
            "sector": self.g.sector_of(a),
        } for a in incoming]
        blockers = [{
            "uid": pm.uid, "name": pm.name, "power": pm.power, "toughness": pm.toughness,
            "can_block_flyers": pm.has("flying") or pm.has("reach"),
            # a qué atacantes puede bloquear de verdad (vuelo, evasiones, sectores…)
            "can_block": [a.uid for a in incoming
                          if g._def_player(a) is d and self.g.can_block_pair(a, pm)],
            "sector": self.g.sector_of(pm),
            "owner": d.name, "mine": d is me,
        } for d in defs for pm in d.creatures() if pm.can_block_now()]
        return {
            "stage": "declare",
            "face_up": self._face_up_opts(),
            "from": self._attacker.name if self._attacker else "",
            # el humano elige los bloqueos de OTROS jugadores (Master Warcraft / Odric)
            "chooser": any(d is not me for d in defs),
            "defenders": [d.name for d in defs],
            "attackers": attackers,
            "blockers": blockers,
            "responses": self._response_entries(me),
            "abilities": self._instant_abilities(),        # activar habilidades ahora
            "gy_abilities": self._instant_gy_abilities(),
            "susp_abilities": self._susp_entries(),
            "incoming_damage": sum(a["power"] for a in attackers if a["vs"] == me.name),
        }

    def _usable_abilities(self):
        """(perm, índice, habilidad) del humano activables AHORA a velocidad de
        instantáneo: no de conjuro, pagables, permitidas (una vez, "activate only
        during …", condición) y con algún objetivo legal si lo exigen."""
        me = self.human()
        g = self.g
        out = []
        for pm in list(me.battlefield):
            for j, ab in enumerate(getattr(pm.card, "activated_abilities", ()) or ()):
                if ab.get("sorcery_speed") and not (str(ab.get("label", "")).startswith("Equipar")
                                                    and g.instant_equip(me)):
                    continue                       # a velocidad de conjuro
                if ab.get("tap") and (pm.tapped or _sick(pm)):
                    continue
                if not me.can_pay(ab.get("cost"), exclude={pm} if ab.get("tap") else None):
                    continue
                try:
                    if not g.ability_allowed(pm, j, ab):
                        continue
                    if ab.get("can") is not None and not ab["can"](g, pm):
                        continue
                except Exception:  # noqa: BLE001
                    continue
                if self._extra_cost_reason(me, pm, ab):
                    continue
                spec = ab.get("target_spec")
                if spec in self._MUST_TARGET and spec not in self._STACK_SPECS \
                        and ab.get("target_count", 1) >= 1 and not self._ability_target_opts(pm, spec):
                    continue
                out.append((pm, j, ab))
        return out

    _STACK_SPECS = ("stack_spell", "stack_ability", "stack_obj")

    def _ability_target_opts(self, pm, spec):
        prev = getattr(self.g, "_targeting_src", None)
        self.g._targeting_src = pm
        try:
            return self._targets_for_spec(spec)
        finally:
            self.g._targeting_src = prev

    def _ability_entry(self, pm, j, ab):
        spec = ab.get("target_spec")
        if spec in self._STACK_SPECS:
            spec = None                  # apunta al objeto de la pila: se elige solo
        return {"uid": pm.uid, "name": pm.name, "index": j,
                "label": ab.get("label", "Habilidad"),
                "cost": _cost_str_cost(ab.get("cost")),
                "target_spec": spec, "target_count": ab.get("target_count", 1),
                "targets": self._ability_target_opts(pm, spec) if spec else []}

    def _ability_targets(self, pm, ab, target_uids, ctx_obj=None):
        """Objetivos de una habilidad activada en una ventana: los elegidos por el
        humano, el objeto de la pila al que responde, o el primero legal."""
        spec = ab.get("target_spec")
        if ab.get("is_copy_ability") and getattr(ctx_obj, "kind", None) in ("ability", "trigger"):
            return [ctx_obj]
        if spec in self._STACK_SPECS:
            return [ctx_obj] if ctx_obj is not None else ([self.g.stack[-1]] if self.g.stack else [])
        if not spec:
            return None
        prev = getattr(self.g, "_targeting_src", None)
        self.g._targeting_src = pm
        try:
            if target_uids:
                return self._chosen_targets(pm.card, target_uids, spec=spec)
            opts = self._targets_for_spec(spec)
            if not opts:
                return []
            return self._chosen_targets(pm.card, [opts[0].get("uid", opts[0].get("idx"))], spec=spec)
        finally:
            self.g._targeting_src = prev

    def _instant_abilities(self):
        """Habilidades activadas de los permanentes del humano usables AHORA. Para
        ventanas de respuesta/combate."""
        return [self._ability_entry(pm, j, ab) for pm, j, ab in self._usable_abilities()]

    def _instant_gy_abilities(self):
        me = self.human()
        out = []
        for i, c in enumerate(me.graveyard):
            for j, ab in enumerate(self.g.gy_abilities_of(me, c)):
                if ab.get("cost") is None or me.can_pay(ab.get("cost")):
                    out.append({"i": i, "index": j, "name": c.name,
                                "label": ab.get("label", "Habilidad"),
                                "cost": _cost_str_cost(ab.get("cost"))})
        return out

    # -- decisiones de coste del humano al activar ------------------------ #
    def _ask_dynamic(self, nextq, finish, answers=None, on_abort=None):
        """Preguntas encadenadas que dependen de las respuestas previas:
        nextq(answers) -> None | (clave, prompt, [(etiqueta, valor)]). Si no hay
        con qué pagar, no se activa (`on_abort`)."""
        answers = {} if answers is None else answers
        q = nextq(answers)
        if q is None:
            finish(answers)
            return
        key, prompt, opts = q
        if not opts:
            if on_abort is not None:
                on_abort()               # sin forma de pagar: no se activa
            return
        if len(opts) == 1:
            answers[key] = opts[0][1]
            self._ask_dynamic(nextq, finish, answers, on_abort)
            return

        def _apply(idx, _o=opts, _k=key):
            if idx is None or not (0 <= idx < len(_o)):
                if on_abort is not None:
                    on_abort()
                return
            answers[_k] = _o[idx][1]
            self._ask_dynamic(nextq, finish, answers, on_abort)
        self.g.pending_choice = {
            "kind": "cost_pick", "prompt": prompt, "allow_none": False, "_apply": _apply,
            "options": [{"i": i, "name": lab, "ok": True} for i, (lab, _v) in enumerate(opts)]}

    def _activate_with_questions(self, pm, index, tgt, then, x=0):
        """Activa una habilidad del humano preguntándole antes los costes que elige:
        qué sacrificar (`sacrifice_other`) y los costes no-maná con elección
        (`pay_ask(game, perm, respuestas)`: qué exiliar, de qué cementerio…)."""
        hu = self.human()
        g = self.g
        ab = pm.card.activated_abilities[index]
        sac_o = ab.get("sacrifice_other")
        sac_qs = []
        if sac_o:
            pool = g._sacrifice_candidates(hu, sac_o["type"], 999, exclude=pm)
            n = sac_o["count"]
            if len(pool) > n:
                sac_qs = [("sac", "sacrifice", f"«{ab.get('label', '')}»: elegí qué sacrificar"
                           + (f" ({k + 1} de {n})" if n > 1 else "") + ".",
                           [(self._pm_label(v), v) for v in pool]) for k in range(n)]

        def _go(prefs):
            self._with_prefs(prefs, lambda: g.activate_ability(pm, index, targets=tgt, x=x))
            g.sba()
            then()

        def _after_sac(ans):
            prefs = {"sac": ans.get("sac") or []} if sac_qs else {}
            pay_ask = ab.get("pay_ask")
            if pay_ask is not None:
                self._ask_dynamic(lambda a: pay_ask(g, pm, a), lambda a: _go({**prefs, "pay": dict(a)}),
                                  on_abort=then)
            else:
                _go(prefs)
        if sac_qs:
            self._ask_chain(sac_qs, _after_sac)
        else:
            _after_sac({})

    def activate_in_combat(self, uid, index=0, target_uids=None):
        """Activa una habilidad de un permanente del humano DURANTE la defensa o el
        paso de daño (pump, hacer una ficha para bloquear, remoción activada…).
        Se queda en la misma ventana para que el humano siga o bloquee/aplique daño."""
        if self.mode not in ("defense", "combat"):
            return self.state()
        pm = next((p for p in self.human().battlefield if p.uid == uid), None)
        abs_ = (getattr(pm.card, "activated_abilities", ()) or ()) if pm is not None else ()
        if pm is not None and 0 <= index < len(abs_):
            tgt = self._ability_targets(pm, abs_[index], target_uids)

            def _then():
                if len(self.g.alive()) <= 1:
                    self.mode = None
                    self._finish()
            self._activate_with_questions(pm, index, tgt, _then)
        return self.state()

    def activate_gy_in_combat(self, i, index=0, target_uids=None):
        """Activa una habilidad DESDE EL CEMENTERIO durante defensa/daño."""
        if self.mode not in ("defense", "combat"):
            return self.state()
        hu = self.human()
        if 0 <= i < len(hu.graveyard):
            self.g.activate_gy_ability(hu, hu.graveyard[i], index)
            self.g.sba()
        return self.state()

    # -- cartas SUSPENDIDAS con habilidad (Greater Gargadon) ---------------- #
    def _susp_list(self):
        me = self.human()
        return [e for e in list(getattr(self.g, "suspended", ()) or ())
                if e["player"] is me and getattr(e["card"], "susp_ability", None)]

    def _susp_entries(self):
        out = []
        for k, e in enumerate(self._susp_list()):
            sa = e["card"].susp_ability
            try:
                pool = list(sa["pool"](self.g, e))
            except Exception:  # noqa: BLE001
                pool = []
            out.append({"i": k, "name": e["card"].name, "label": sa.get("label", "Habilidad"),
                        "counters": e.get("n", 0), "playable": bool(pool),
                        "targets": [{"uid": pm.uid, "name": pm.name, "from": "tuyo"} for pm in pool]})
        return out

    def _activate_suspended(self, i, uid=None, then=None):
        """Usa la habilidad de una carta suspendida (en cualquier momento con
        prioridad). Si el coste pide elegir (qué sacrificar), pregunta."""
        then = then or (lambda: None)
        lst = self._susp_list()
        if i is None or not (0 <= i < len(lst)):
            then()
            return
        e = lst[i]
        sa = e["card"].susp_ability
        pool = list(sa["pool"](self.g, e))

        def _do(v):
            if v in pool and e in self.g.suspended:
                sa["activate"](self.g, e, v)
                self.g.sba()
            then()
        pick = next((pm for pm in pool if pm.uid == uid), None) if uid is not None else None
        if pick is not None or len(pool) == 1:
            _do(pick or pool[0])
            return
        if not pool:
            then()
            return
        self._ask_chain([("v", "sacrifice", f"{e['card'].name}: {sa.get('label', '')}. Elegí qué sacrificar.",
                          [(self._pm_label(pm), pm) for pm in pool])],
                        lambda ans: _do(ans.get("v")))

    def activate_suspended(self, i, uid=None):
        """Acción del humano: habilidad de una carta suspendida (su turno o una
        ventana de combate/reacción)."""
        if self._my_turn():
            self._snapshot()
        elif self.mode == "react" and self._react_ctx:
            return self.react("suspended", i=i, uid=uid)
        elif self.mode not in ("defense", "combat"):
            return self.state()

        def _then():
            if len(self.g.alive()) <= 1:
                self.mode = None
                self._finish()
        self._activate_suspended(i, uid, _then)
        return self.state()

    def _combat_damage_state(self):
        """Datos del paso de daño (post-bloqueo): atacantes con sus bloqueadores y los
        instantáneos que el humano puede lanzar antes de que se resuelva el daño."""
        me = self.human()
        declared = [a for a in self._combat_declared
                    if a in a.controller.battlefield]
        attacking = bool(declared) and declared[0].controller is me
        atk = [{
            "uid": a.uid, "name": a.name, "power": a.power, "toughness": a.toughness,
            "from": a.controller.name,
            "vs_pw": (getattr(a.attacking, "name", None)
                      if hasattr(a.attacking, "card") else None),
            "blocked_by": [{"uid": b.uid, "name": b.name,
                            "power": b.power, "toughness": b.toughness}
                           for b in a.blocked_by],
        } for a in declared]
        return {
            "stage": "damage",
            "ninjutsu": self._ninjutsu_opts(),
            "face_up": self._face_up_opts(),
            "attacking": attacking,
            "from": "Vos" if attacking else (self._attacker.name if self._attacker else ""),
            "attackers": atk,
            "responses": self._response_entries(me),
            "abilities": self._instant_abilities(),
            "gy_abilities": self._instant_gy_abilities(),
            "susp_abilities": self._susp_entries(),
            "can_finish": True,
        }

    _WINDOW_LABELS = {"begin_combat": "Inicio del combate", "declare_attackers": "Te atacan",
                      "end_combat": "Paso de fin de combate"}

    def _react_state(self):
        """Datos de la ventana de reacción: qué hechizo lanzó el rival (o en qué paso
        de combate estamos) y con qué puede actuar el humano."""
        me = self.human()
        ctx = self._react_ctx or {}
        window = ctx.get("window")
        spell = ctx.get("spell")
        src = getattr(spell, "source", None)
        abilities = self._instant_abilities()
        if window:
            ap = self.g.ap()
            label = self._WINDOW_LABELS.get(window, window)
            if window == "begin_combat":
                label = f"Inicio del combate de {ap.name}"
            elif window == "declare_attackers":
                label = f"{ap.name} te ataca (antes de los bloqueos)"
            atk = [{"uid": a.uid, "name": a.name, "power": a.power, "toughness": a.toughness,
                    "from": a.controller.name}
                   for pl in self.players for a in pl.battlefield if a.attacking is not None]
            return {"spell": label, "kind": "step", "window": window, "targets": [],
                    "from": ap.name, "attackers": atk,
                    "responses": self._response_entries(me), "abilities": abilities,
                    "gy_abilities": self._instant_gy_abilities(),
                    "susp_abilities": self._susp_entries()}
        # etiqueta legible del objeto en la pila (hechizo o habilidad del rival)
        kind = getattr(spell, "kind", "spell")
        if kind in ("ability", "trigger"):
            label = f"habilidad de {getattr(src, 'name', '?')}"
        else:
            label = getattr(src, "name", "?")
        tg_uids = [getattr(t, "uid", None) for t in (getattr(spell, "targets", None) or [])
                   if hasattr(t, "uid") and hasattr(t, "card")]
        return {
            "spell": label,
            "kind": kind,
            "targets": [u for u in tg_uids if u is not None],
            "from": spell.controller.name if spell is not None else "",
            "responses": self._response_entries(me),
            "abilities": abilities,
            "gy_abilities": self._instant_gy_abilities(),
            "susp_abilities": self._susp_entries(),
        }

    def state(self):
        # la partida termina EN CUANTO queda un solo jugador (antes, matar al último
        # rival en tu turno no terminaba hasta que tocabas "Terminar turno")
        if self.phase != "over":
            if any(not pl.lost and (pl.life <= 0 or pl.poison >= 10) for pl in self.players):
                self.g.sba()
            if len(self.g.alive()) <= 1:
                self._finish()
        players = []
        for i, pl in enumerate(self.players):
            s = self.g._player_state(pl)
            if i == self.human_index:
                for pm, ps in zip(pl.battlefield, s["battlefield"]):
                    real = getattr(pm.card, "_real", None)
                    if real is None:
                        continue
                    if getattr(pm.card, "_bestow", False):
                        ps["name"] = real.name
                        ps["abilities"] = ([f"Aura (bestow) sobre {pm.enchanting.name}"]
                                           if pm.enchanting else []) + list(ps["abilities"] or [])
                    else:
                        cost = self.g.face_up_cost(pm)
                        ps["face_down"] = real.name
                        ps["abilities"] = [f"Boca abajo: es {real.name}"] + (
                            [f"Darla vuelta: {_cost_str_cost(cost)}"] if cost else [])
                s["hand_cards"] = [{
                    "i": j, "name": c.name, "is_land": c.is_land(),
                    "is_creature": c.is_creature(), "cost": _cost_str(c),
                    "power": c.power if c.is_creature() else None,
                    "toughness": c.toughness if c.is_creature() else None,
                    "types": sorted(c.types),
                    "keywords": sorted(c.keywords),
                    "abilities": carddesc.describe(c),
                } for j, c in enumerate(pl.hand)]
            players.append(s)
        pending = self.g.pending_choice
        return {
            "turn": self.g.turn,
            "active": self.g.active_index,
            "human_index": self.human_index,
            # Sorin Markov −7: estás jugando el turno de otro jugador
            "controlling": ({"player": self.human().name, "by": self.players[self._ctrl_restore].name}
                            if getattr(self, "_ctrl_restore", None) is not None else None),
            "phase": "choose" if pending else self.phase,
            "attacked": self.attacked,
            "winner": self.winner,
            "players": players,
            "legal": self.legal(),
            "combat": (self._defense_state() if self.mode == "defense"
                       else self._combat_damage_state() if self.mode == "combat"
                       else None),
            "react": self._react_state() if self.mode == "react" else None,
            "choice": self._choice_state(),
            "mulligan": ({"mulls": self.mulls, "to_bottom": max(0, self.mulls - 1),
                          "lands": sum(1 for c in self.human().hand if c.is_land())}
                         if self.phase == "mulligan" else None),
            "log": self.g.log_lines[-30:],
            # resumen de los turnos rivales desde tu último turno (uno por rival)
            "opp_turns": self.opp_turns,
            # feed de habilidades activadas/disparadas (para avisar en pantalla)
            "ability_feed": self.g.ability_events[-10:],
            # mesa: jugadas recientes y lo que está en la pila ahora
            "events": self.g.table_events[-40:],
            "stack": [{"name": getattr(o.source, "name", None) or o.label, "controller": getattr(o.controller, "name", None),
                       "kind": o.kind, "targets": [getattr(t, "name", "?") for t in (o.targets or [])][:3]}
                      for o in self.g.stack][-8:],
            # salidas del campo (destruida/exiliada/devuelta…): la UI las anima y avisa
            "departures": self.g.departures[-30:],
            # datos (coste/tipo/P-T/keywords) de las cartas en cementerio/exilio/
            # comando, por nombre: así al revisar una carta del cementerio también se
            # ve cuánto maná cuesta (el motor manda solo el nombre de esas zonas).
            "card_briefs": self._zone_briefs(),
        }

    def _zone_briefs(self):
        """Mapa nombre -> resumen (coste, tipo, P/T, keywords) de las cartas en las
        zonas que al serializarse van solo como nombre (cementerio, exilio, comando,
        impulso). Permite que el modal de inspección muestre el coste de maná."""
        out = {}
        for pl in self.players:
            zones = (pl.graveyard, pl.exile,
                     getattr(pl, "exile_play", ()) or (),
                     getattr(pl, "impulse", ()) or (),
                     getattr(pl, "command", ()) or ())
            for zone in zones:
                for c in zone:
                    nm = getattr(c, "name", None)
                    if nm and nm not in out:
                        out[nm] = self._card_brief(c)
        return out

    def _card_brief(self, c):
        """Resumen de una carta para los modales de decisión (scry/revelar):
        coste, P/T, tipo y keywords, para no decidir a ciegas."""
        if c is None:
            return None
        types = sorted(getattr(c, "types", set()) or set())
        subs = list(getattr(c, "subtypes", ()) or ())
        type_line = " ".join(t.capitalize() for t in types)
        if subs:
            type_line += " — " + " ".join(s.capitalize() for s in subs)
        is_crea = c.is_creature()
        return {
            "name": c.name,
            "cost": _cost_str(c) if getattr(c, "cost", None) is not None else "",
            "pt": (f"{c.power}/{c.toughness}" if is_crea else None),
            "type": type_line,
            "keywords": sorted(getattr(c, "keywords", set()) or set()),
            "is_land": c.is_land(),
        }

    def _choice_state(self):
        pc = self.g.pending_choice
        if not pc:
            return None
        return {"kind": pc.get("kind"), "prompt": pc.get("prompt"),
                "options": pc.get("options", []),
                "allow_none": bool(pc.get("allow_none")),
                "card": pc.get("card"),
                "card_detail": self._card_brief(pc.get("card_obj"))}

    def resolve_choice(self, index=None):
        """El humano eligió una opción de una decisión pendiente (revelar, etc.)."""
        pc = self.g.pending_choice
        if not pc:
            return self.state()
        self.g.pending_choice = None
        apply = pc.get("_apply")
        if apply:
            apply(index)
        self.g.sba()
        if len(self.g.alive()) <= 1:
            self._finish()
            return self.state()
        # el _apply pudo encadenar otra sub-decisión (p. ej. descartar de a una)
        if self.g.pending_choice is not None:
            return self.state()
        # decisiones encoladas por efectos de un bot: mostrar la próxima
        if self._surface_queued_choice():
            return self.state()
        # si estábamos drenando decisiones durante el avance de turnos rivales,
        # reanudar el avance hasta el turno del humano
        if self._draining and self.mode is None:
            self._draining = False
            self._advance_to_human()
        return self.state()
