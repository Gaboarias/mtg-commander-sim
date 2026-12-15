"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  getProfile,
  setProfile as saveProfile,
  listDecks,
  saveDeck,
  removeDeck,
  storageAvailable,
  listBinder,
  addToBinder,
  addManyToBinder,
  removeFromBinder,
  removeManyFromBinder,
  getCardCache,
  mergeCardCache,
  getSyncCode,
  type SavedDeck,
  type BinderCard,
} from "../localDecks";
import { cloudPull, cloudPush } from "../cloudSync";
import { download, fileStamp } from "../download";
import { KOFI_URL, PAYPAL_URL, FREE_SIM, FREE_DECKS } from "../support";
import { effectiveCode, getToken, getUser } from "../auth";
import { Icon } from "../icons";

type Precon = { code: string; fileName: string; name: string; releaseDate: string };

type Row = {
  name: string;
  qty: number;
  source: "registry" | "basic" | "scryfall" | "missing";
  implemented: boolean;
  generic?: boolean;
  can_command?: boolean;
  type: string;
  cost: string;
  pt: string;
  colors?: string[];
  price?: number | null;
  legal?: boolean;
};
type Resolved = {
  commander: Row | null;
  partner?: Row | null;
  commander_name: string | null;
  partner_name?: string | null;
  commander_suggested?: string | null;
  cards: Row[];
  total: number;
  implemented: number;
  missing: string[];
  scryfall_online: boolean;
  game_changers?: string[];
  bracket_estimate?: number;
  bracket_label?: string;
  bracket_reasons?: string[];
  bracket_signals?: Record<string, string[]>;
  bracket_declared?: number | null;
  price_total?: number;
  illegal?: string[];
};
type SimResult = { n: number; opponent: string; results: { deck: string; wins: number; pct: number }[] };
type Suggestion = { name: string; in_color: boolean; fills: string[]; verdict: string; score: number; impact?: number; adds?: boolean; reasons?: string[] };
type SuggestResp = { card: string; roles: string[]; colors: string[]; themes?: string[]; resolved?: boolean; decks: Suggestion[] };
type CmdCand = { name: string; identity: string[]; coverage: number; themes?: string[] };
type ThemeCards = { key: string; label: string; count: number; cards: string[] };
type BuildReport = {
  counts: Record<string, number>; roles: Record<string, number>;
  avg_cmc: number; themes: { key: string; label: string; count: number }[];
  strengths: string[]; weaknesses: string[];
  recommendations: { text: string; cards: string[] }[];
  consistency: { land_prob: number; score: number };
  cuts?: { name: string; cmc: number; reason: string }[];
};
type BuildResult = {
  ok: boolean; reason?: string; step?: string;
  candidates?: CmdCand[];
  commander?: CmdCand; alternates?: CmdCand[];
  affinity?: { color: string; pips: number }[];
  themes?: ThemeCards[];
  pool_total?: number; usable?: number; usable_cards?: string[]; off_color?: string[];
  deck_size?: number; to_99?: number; report?: BuildReport;
  bracket?: { estimate: number; label: string; game_changers: string[];
              next?: { to_bracket: number; need: number } | null; suggestions: string[];
              reasons?: string[]; signals?: Record<string, string[]> };
};
type PricedCard = { name: string; price: number | null };
type Combo = { id: string; cards: string[]; produces: string[]; missing: string[]; missing_priced?: PricedCard[] };
type Recommendation = { text: string; cards: PricedCard[]; subtotal?: number | null };
type Analysis = {
  commander: string | null;
  total: number;
  unknown: number;
  counts: Record<string, number>;
  roles: Record<string, number>;
  curve: Record<string, number>;
  avg_cmc: number;
  themes: { key: string; label: string; count: number; cards: string[] }[];
  strengths: string[];
  weaknesses: string[];
  recommendations: Recommendation[];
  consistency: { land_prob: number; score: number };
  combos: { included: Combo[]; almost: Combo[]; error: string | null };
  cuts?: { name: string; cmc: number; reason: string }[];
};

// Plantillas de arranque (nunca la de Kang). Se elige una al azar al abrir el
// editor. Son solo un punto de partida para editar; se resuelven con Scryfall.
const TEMPLATES = [
  `Commander
1 Quintorius Kand

Deck
1 Lightning Helix
1 Anguished Unmaking
1 Faithless Looting
1 Sol Ring
1 Arcane Signet
1 Command Tower
15 Mountain
15 Plains`,
  `Commander
1 Ezuri, Claw of Progress

Deck
1 Cultivate
1 Rapid Hybridization
1 Counterspell
1 Sol Ring
1 Arcane Signet
1 Command Tower
15 Forest
15 Island`,
  `Commander
1 Kaalia of the Vast

Deck
1 Swords to Plowshares
1 Terminate
1 Read the Bones
1 Sol Ring
1 Arcane Signet
1 Command Tower
10 Mountain
10 Plains
10 Swamp`,
  `Commander
1 Atraxa, Praetors' Voice

Deck
1 Cultivate
1 Anguished Unmaking
1 Doubling Season
1 Sol Ring
1 Arcane Signet
1 Command Tower
10 Forest
10 Plains
10 Swamp`,
];

const SAMPLE = TEMPLATES[0];

function MissingFixer({ name, onPick }: { name: string; onPick: (n: string) => void }) {
  const [q, setQ] = useState(name);
  const [sugg, setSugg] = useState<string[]>([]);
  const [setCode, setSetCode] = useState("");
  const [num, setNum] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  async function search() {
    setBusy(true);
    setMsg(null);
    try {
      const r = await fetch(`/api/cardsearch?q=${encodeURIComponent(q)}`);
      const d = await r.json();
      if (d.error) setMsg(d.error);
      else setSugg(d.suggestions || []);
      if ((d.suggestions || []).length === 0) setMsg("Sin sugerencias.");
    } catch {
      setMsg("Error al buscar.");
    } finally {
      setBusy(false);
    }
  }

  async function byNumber() {
    if (!setCode || !num) return;
    setBusy(true);
    setMsg(null);
    try {
      const r = await fetch(
        `/api/cardsearch?set=${encodeURIComponent(setCode)}&number=${encodeURIComponent(num)}`
      );
      const d = await r.json();
      if (d.error || !d.name) setMsg(d.error || "no encontrada");
      else onPick(d.name);
    } catch {
      setMsg("Error al buscar.");
    } finally {
      setBusy(false);
    }
  }

  const inp = {
    background: "var(--panel-2)", color: "var(--text)",
    border: "1px solid var(--border)", borderRadius: 8, padding: "6px 9px",
  } as const;

  return (
    <div style={{ borderTop: "1px solid var(--border)", padding: "12px 0" }}>
      <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        <span className="err" style={{ minWidth: 140, display: "inline-flex", alignItems: "center", gap: 5 }}><Icon name="warning" size={14} /> {name}</span>
        <input value={q} aria-label="Nombre de la carta a corregir" onChange={(e) => setQ(e.target.value)} style={{ ...inp, width: 200 }} />
        <button className="ghost" onClick={search} disabled={busy}>Buscar</button>
        <span className="muted">o por set/#:</span>
        <input placeholder="set" aria-label="Código de set" value={setCode} onChange={(e) => setSetCode(e.target.value)} style={{ ...inp, width: 64 }} />
        <input placeholder="n°" aria-label="Número de colección" value={num} onChange={(e) => setNum(e.target.value)} style={{ ...inp, width: 64 }} />
        <button className="ghost" onClick={byNumber} disabled={busy}>Traer</button>
      </div>
      {sugg.length > 0 && (
        <div className="row" style={{ gap: 6, flexWrap: "wrap", marginTop: 8 }}>
          {sugg.map((s) => (
            <button key={s} className="ghost" style={{ padding: "4px 10px" }} onClick={() => onPick(s)}>
              {s}
            </button>
          ))}
        </div>
      )}
      {msg && <p className="muted" style={{ marginTop: 6 }}>{msg}</p>}
    </div>
  );
}

// Caja con autocompletado para agregar una carta por nombre (reusa /api/cardsearch).
function CardAdder({ onAdd, placeholder }: { onAdd: (name: string) => void; placeholder: string }) {
  const [q, setQ] = useState("");
  const [sugg, setSugg] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  async function search() {
    if (!q.trim()) return;
    setBusy(true);
    try {
      const r = await fetch(`/api/cardsearch?q=${encodeURIComponent(q)}`);
      const d = await r.json();
      setSugg(d.suggestions || []);
    } catch {
      setSugg([]);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        <input value={q} placeholder={placeholder} aria-label={placeholder}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") search(); }}
          style={{ background: "var(--panel-2)", color: "var(--text)", border: "1px solid var(--border)", borderRadius: 8, padding: "6px 9px", width: 240 }} />
        <button className="ghost" onClick={search} disabled={busy}>Buscar</button>
      </div>
      {sugg.length > 0 && (
        <div className="row" style={{ gap: 6, flexWrap: "wrap", marginTop: 8 }}>
          {sugg.map((s) => (
            <button key={s} className="ghost" style={{ padding: "4px 10px", display: "inline-flex", alignItems: "center", gap: 4 }}
              onClick={() => { onAdd(s); setSugg([]); setQ(""); }}>
              <Icon name="plus" size={12} /> {s}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

const COLOR_LABEL: Record<string, string> = {
  W: "Blanco", U: "Azul", B: "Negro", R: "Rojo", G: "Verde", C: "Incoloro",
};

// Muestra los colores de maná del mazo como pips (mismo estilo que la home).
function ColorPips({ colors }: { colors: string[] }) {
  if (!colors || colors.length === 0) {
    return <span className="muted">incoloro</span>;
  }
  return (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 3, flexWrap: "wrap" }}>
      {colors.map((c) => (
        <span key={c} className={`pip pip-${c}`} title={COLOR_LABEL[c] || c}>{c}</span>
      ))}
    </span>
  );
}

function Tag({ r }: { r: Row }) {
  const map: Record<string, [string, string]> = {
    registry: ["#2f6b3a", "con habilidad"],
    basic: ["#3a3f4a", "básica"],
    scryfall: ["#3a5a8a", "carta real"],
    missing: ["#7a3030", "sin encontrar"],
  };
  const [bg, label] = map[r.source] || ["#3a3f4a", r.source];
  return (
    <span className="pill" style={{ background: bg }}>
      {label}
    </span>
  );
}

export default function DeckPage() {
  const [text, setText] = useState(SAMPLE);
  const [resolved, setResolved] = useState<Resolved | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [precons, setPrecons] = useState<Precon[]>([]);
  const [preconMsg, setPreconMsg] = useState<string | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [syncMsg, setSyncMsg] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [samples, setSamples] = useState<{ slug: string; name: string }[]>([]);
  const [profile, setProfileState] = useState("");
  const [savedDecks, setSavedDecks] = useState<SavedDeck[]>([]);
  const [deckName, setDeckName] = useState("");
  // deck guardado que se está editando: "Guardar" lo ACTUALIZA (antes Cargar +
  // Guardar creaba un deck duplicado)
  const [editingId, setEditingId] = useState<string | null>(null);
  // texto al que corresponde la tabla de "Revisar": si el textarea cambió después,
  // la tabla quedó vieja y se guarda/simula el texto (antes se pisaban)
  const [resolvedText, setResolvedText] = useState<string | null>(null);
  // solo la ÚLTIMA resolución pedida actualiza la tabla (respuestas fuera de orden)
  const resolveSeq = useRef(0);
  const [noStorage, setNoStorage] = useState(false);
  const [justSaved, setJustSaved] = useState<string | null>(null);
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [analysisErr, setAnalysisErr] = useState<string | null>(null);
  const [testBuilding, setTestBuilding] = useState(false);
  const [testSummary, setTestSummary] = useState<{
    added_combos: { name: string; combo: string }[];
    added_upgrades: { name: string; role: string }[];
    cut: string[]; note: string; combos_note?: string;
  } | null>(null);
  const [hand, setHand] = useState<Row[] | null>(null);
  const [sim, setSim] = useState<SimResult | null>(null);
  const [simming, setSimming] = useState(false);
  const [opponent, setOpponent] = useState("");
  const [simN, setSimN] = useState(100);
  const [opponents, setOpponents] = useState<{ key: string; label: string }[]>([]);
  const [copied, setCopied] = useState(false);
  const [binder, setBinder] = useState<BinderCard[]>([]);
  const [binderText, setBinderText] = useState("");        // pegar set/lista completa
  const [binderRows, setBinderRows] = useState<Record<string, Row>>({});  // detalles por carta
  const [binderSel, setBinderSel] = useState<Set<string>>(new Set());     // selección múltiple
  const [binderBusy, setBinderBusy] = useState(false);
  const [binderMsg, setBinderMsg] = useState<string | null>(null);
  const [autoSave, setAutoSave] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [binderSort, setBinderSort] = useState<"name" | "color" | "cmc">("name");
  const [binderDeckId, setBinderDeckId] = useState<string>("");   // deck destino
  const [bulkAnalysis, setBulkAnalysis] = useState<{ deck: string; rows: { card: string; impact: number; adds: boolean; reason: string }[] } | null>(null);
  const [buildResult, setBuildResult] = useState<BuildResult | null>(null);
  const [buildCandidates, setBuildCandidates] = useState<CmdCand[] | null>(null);
  const [buildBusy, setBuildBusy] = useState(false);
  const [syncCode, setSyncCode] = useState("");
  const [otherCode, setOtherCode] = useState("");
  const [cloudMsg, setCloudMsg] = useState<string | null>(null);
  const [cloudBusy, setCloudBusy] = useState(false);
  const [shareUrl, setShareUrl] = useState<string | null>(null);
  const [supporter, setSupporter] = useState(false);
  const [coupon, setCoupon] = useState("");
  const [supMsg, setSupMsg] = useState<string | null>(null);
  const supportUrl = KOFI_URL;
  const [suggest, setSuggest] = useState<SuggestResp | null>(null);
  const [suggesting, setSuggesting] = useState<string | null>(null);
  const [colorOverride, setColorOverride] = useState<string[] | null>(null);
  const [preconIcons, setPreconIcons] = useState<Record<string, string>>({});
  const [preconPick, setPreconPick] = useState<{ name: string; commander: string | null; cover?: string } | null>(null);

  // plantilla al azar al abrir (solo en cliente, para no romper la hidratación)
  useEffect(() => {
    setText(TEMPLATES[Math.floor(Math.random() * TEMPLATES.length)]);
    setEditingId(null);          // otro mazo: ya no se edita el guardado
  }, []);

  useEffect(() => {
    if (!storageAvailable()) {
      setNoStorage(true);
      return;
    }
    setProfileState(getProfile());
    setSavedDecks(listDecks());
    setBinder(listBinder());
    setBinderRows(getCardCache() as Record<string, Row>);   // caché persistente
    const code = getSyncCode();
    setSyncCode(code);
    const acct = getUser();
    if (acct?.is_supporter || acct?.is_admin) setSupporter(true);
    fetch("/api/supporter", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "status", code }),
    }).then((r) => r.json()).then((d) => setSupporter((s) => s || !!d.supporter)).catch(() => {});
  }, []);

  async function redeemCoupon() {
    setSupMsg(null);
    try {
      const r = await fetch("/api/supporter", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "redeem", code: getSyncCode(), coupon }),
      });
      const d = await r.json();
      if (d.supporter) { setSupporter(true); setSupMsg("¡Listo! Modo supporter activado. ¡Gracias!"); setCoupon(""); }
      else setSupMsg(d.error || "Cupón inválido.");
    } catch { setSupMsg("Error al canjear."); }
  }

  // abrir un deck compartido por link (?share=<id>)
  useEffect(() => {
    const sid = new URLSearchParams(window.location.search).get("share");
    if (!sid) return;
    (async () => {
      try {
        const r = await fetch(`/api/cloud?share=${encodeURIComponent(sid)}`);
        const d = await r.json();
        if (d.error || !d.text) { setError("No se encontró el deck compartido."); return; }
        setText(d.text);          // el texto ya incluye la sección Commander
        setEditingId(null);          // otro mazo: ya no se edita el guardado
        resolve(d.text);
      } catch { setError("No se pudo cargar el deck compartido."); }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // rivales para "probar el deck" (decks registrados del catálogo)
  useEffect(() => {
    fetch("/api/catalog")
      .then((r) => r.json())
      .then((d) => {
        const opts = (d.decks || []).map((x: { key: string; commander: string }) => ({ key: x.key, label: x.commander }));
        setOpponents(opts);
        if (opts[0]) setOpponent((o) => o || opts[0].key);
      })
      .catch(() => {});
  }, []);

  const loadPrecons = useCallback(async (force = false) => {
    if (force) { setSyncing(true); setSyncMsg(null); }
    try {
      const r = await fetch(`/api/precons${force ? "?refresh=1" : ""}`);
      const raw = await r.text();
      let d;
      try { d = JSON.parse(raw); } catch { throw new Error(`HTTP ${r.status}: ${raw.slice(0, 200)}`); }
      if (d.error) throw new Error(d.error);
      const before = precons.length;
      const list: Precon[] = d.precons || [];
      setPrecons(list);
      if (force) {
        const added = list.length - before;
        setSyncMsg(added > 0 ? `Sincronizado: ${added} mazo(s) nuevo(s) (${list.length} en total).`
                             : `Sincronizado: ${list.length} mazos, nada nuevo.`);
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      if (force) setSyncMsg(`Error al sincronizar: ${msg}`); else setPreconMsg(msg);
    } finally {
      if (force) setSyncing(false);
    }
  }, [precons.length]);

  useEffect(() => { loadPrecons(false); /* carga inicial */ }, []);  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    fetch("/api/samples")
      .then((r) => r.json())
      .then((d) => setSamples(d.samples || []))
      .catch(() => {});
  }, []);

  // símbolos de set (Scryfall, vía nuestra API) para mostrar cada precon con imagen
  useEffect(() => {
    fetch("/api/seticons")
      .then((r) => r.json())
      .then((d) => setPreconIcons(d.icons || {}))
      .catch(() => {});
  }, []);

  // elegir un precon desde el grid: carga la lista y muestra el arte del comandante
  async function pickPrecon(p: Precon) {
    setPreconPick({ name: p.name, commander: null });
    setColorOverride(null);
    try {
      const r = await fetch(`/api/precons?load=${encodeURIComponent(p.fileName)}`);
      const d = await r.json();
      if (d.error || !d.text) { setError(d.error || "No se pudo cargar el precon."); setPreconPick(null); return; }
      setText(d.text);
      setEditingId(null);          // otro mazo: ya no se edita el guardado
      setResolved(null);
      resolve(d.text);
      const cmd: string | null = d.commander || null;
      setPreconPick({ name: p.name, commander: cmd });
      if (cmd) {
        try {
          const ci = await fetch("/api/cardinfo", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ names: [cmd] }),
          });
          const cj = await ci.json();
          const cover = cj.info?.[cmd]?.art;
          if (cover) setPreconPick({ name: p.name, commander: cmd, cover });
        } catch { /* sin portada, no pasa nada */ }
      }
    } catch (e) {
      setError("No se pudo cargar el precon: " + (e instanceof Error ? e.message : String(e)));
      setPreconPick(null);
    }
  }

  function deckTextFrom(r: Resolved): string {
    const lines = ["Commander"];
    if (r.commander_name) lines.push(`1 ${r.commander_name}`);
    if (r.partner_name) lines.push(`1 ${r.partner_name}`);
    lines.push("", "Deck");
    for (const c of r.cards) if (c.qty > 0) lines.push(`${c.qty} ${c.name}`);
    return lines.join("\n");
  }

  function currentDeckText(): string {
    if (!resolved || text !== resolvedText) return text;   // textarea editado después
    const lines = ["Commander"];
    if (resolved.commander_name) lines.push(`1 ${resolved.commander_name}`);
    if (resolved.partner_name) lines.push(`1 ${resolved.partner_name}`);
    lines.push("", "Deck");
    for (const c of resolved.cards) if (c.qty > 0) lines.push(`${c.qty} ${c.name}`);
    return lines.join("\n");
  }

  // agregar una carta al deck abierto (por búsqueda o desde el binder)
  function addCardToDeck(name: string) {
    if (resolved) {
      const i = resolved.cards.findIndex((c) => c.name.toLowerCase() === name.toLowerCase());
      if (i >= 0) { setQty(i, resolved.cards[i].qty + 1); return; }
    }
    const base = currentDeckText().replace(/\s*$/, "");
    const next = `${base}\n1 ${name}`;
    setText(next);
    resolve(next);
  }

  // exportar / copiar la lista
  function copyList() {
    const txt = currentDeckText();
    try {
      navigator.clipboard?.writeText(txt);
      setCopied(true);
      setTimeout(() => setCopied(false), 2500);
    } catch { /* sin portapapeles: el usuario puede usar Descargar */ }
  }
  function exportTxt() {
    download(`deck-${fileStamp()}.txt`, currentDeckText(), "text/plain");
  }

  // probar el deck contra un rival registrado
  async function simulateDeck() {
    if (!resolved) return;
    setSimming(true);
    setSim(null);
    try {
      const r = await fetch("/api/deck", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: "simulate",
          cards: resolved.cards.filter((c) => c.qty > 0).map((c) => ({ name: c.name, qty: c.qty })),
          commander: resolved.commander_name || "",
          opponent, n: simN, code: effectiveCode(), token: getToken(),
        }),
      });
      const d = await r.json();
      if (d.error) throw new Error(d.error);
      setSim(d as SimResult);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally { setSimming(false); }
  }

  // binder
  function binderAdd(name: string) {
    setBinder(addToBinder(name));
    scheduleAutosave();
    reviewBinder([name]);            // trae identidad/coste/estado de la nueva
  }
  function binderRemove(name: string) {
    setBinder(removeFromBinder(name));
    scheduleAutosave();
    setBinderSel((s) => { const n = new Set(s); n.delete(name.toLowerCase()); return n; });
    if (suggest?.card.toLowerCase() === name.toLowerCase()) setSuggest(null);
  }

  // alta masiva: pegar un set / lista entera y agregar todo de una (como el deck)
  async function binderBulkAdd() {
    const list = binderText.trim();
    if (!list) return;
    setBinderBusy(true); setBinderMsg(null);
    try {
      const r = await fetch("/api/deck", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "resolve", list }),
      });
      const d = await r.json();
      if (!r.ok || d.error) throw new Error(d.error || `HTTP ${r.status}`);
      const rows: Row[] = (d.cards || []).filter((c: Row) => c.qty > 0);
      const entries = rows.map((c) => ({ name: c.name, qty: c.qty }));
      if (d.commander_name) entries.push({ name: d.commander_name, qty: 1 });
      if (d.partner_name) entries.push({ name: d.partner_name, qty: 1 });
      setBinder(addManyToBinder(entries));
      scheduleAutosave();
      // guardo los detalles (identidad/coste/estado) que ya vinieron resueltos
      const withCmd = d.commander ? [...rows, d.commander as Row] : rows;
      mergeCardCache(withCmd);         // persistir en el caché de cartas
      setBinderRows((m) => {
        const n = { ...m };
        for (const c of withCmd) n[c.name.toLowerCase()] = c;
        return n;
      });
      const impl = rows.filter((c) => c.implemented).length;
      setBinderMsg(`Agregadas ${entries.length} cartas · ${impl} con habilidad cargada · ${(d.missing || []).length} sin encontrar.`);
      setBinderText("");
    } catch (e) {
      setBinderMsg(e instanceof Error ? e.message : String(e));
    } finally { setBinderBusy(false); }
  }

  // revisar si las cartas "funcionan": resuelve las cartas dadas (o el binder entero)
  // y guarda coste, identidad y estado (con habilidad / carta real / sin encontrar).
  async function reviewBinder(names?: string[]) {
    const all = (names && names.length ? names : binder.map((c) => c.name));
    if (all.length === 0) return;
    // no re-analizar lo que ya está en caché: sólo resolvemos lo que falta
    const target = all.filter((n) => !binderRows[n.toLowerCase()]);
    if (target.length === 0) {
      if (all.length > 1) setBinderMsg(`Ya estaban revisadas (desde caché): ${all.length} cartas.`);
      return;
    }
    setBinderBusy(true); setBinderMsg(null);
    try {
      const list = target.map((n) => `1 ${n}`).join("\n");
      const r = await fetch("/api/deck", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "resolve", list }),
      });
      const d = await r.json();
      if (!r.ok || d.error) throw new Error(d.error || `HTTP ${r.status}`);
      const rows: Row[] = d.cards || [];
      mergeCardCache(rows);            // persistir en el caché de cartas
      setBinderRows((m) => {
        const n = { ...m };
        for (const c of rows) n[c.name.toLowerCase()] = c;
        return n;
      });
      if (names && names.length > 1) {
        const impl = rows.filter((c) => c.implemented).length;
        setBinderMsg(`Revisadas ${rows.length}: ${impl} con habilidad cargada, ${rows.length - impl} juegan con stats.`);
      }
    } catch (e) {
      setBinderMsg(e instanceof Error ? e.message : String(e));
    } finally { setBinderBusy(false); }
  }

  function toggleBinderSel(name: string) {
    setBinderSel((s) => {
      const n = new Set(s); const k = name.toLowerCase();
      if (n.has(k)) n.delete(k); else n.add(k);
      return n;
    });
  }
  function binderSelectAll() { setBinderSel(new Set(binder.map((c) => c.name.toLowerCase()))); }
  function binderClearSel() { setBinderSel(new Set()); }
  function binderRemoveSelected() {
    const names = binder.filter((c) => binderSel.has(c.name.toLowerCase())).map((c) => c.name);
    if (names.length === 0) return;
    if (typeof window !== "undefined" &&
        !window.confirm(`¿Quitar ${names.length} carta(s) del binder? Esto no se puede deshacer.`)) return;
    setBinder(removeManyFromBinder(names));
    scheduleAutosave();
    setBinderSel(new Set());
  }
  function reviewSelected() {
    const names = binder.filter((c) => binderSel.has(c.name.toLowerCase())).map((c) => c.name);
    reviewBinder(names.length ? names : undefined);
  }

  // asistente de armado: sin comandante -> lista de candidatos (paso 1); con
  // comandante -> arma alrededor de él (afinidad/tema + resto de sugerencias).
  async function buildFromBinder(commander?: string) {
    if (binder.length === 0) { setBinderMsg("Tu binder está vacío."); return; }
    setBuildBusy(true); setBinderMsg(null);
    if (!commander) { setBuildResult(null); setBuildCandidates(null); }
    try {
      const r = await fetch("/api/binderbuild", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cards: binder.map((c) => c.name), commander }),
      });
      const d = await r.json();
      if (d.error) throw new Error(d.error);
      const res = d as BuildResult;
      if (res.ok && res.step === "choose_commander") {
        setBuildCandidates(res.candidates || []);
        setBuildResult(null);
      } else {
        setBuildResult(res);
      }
      setTimeout(() => document.getElementById("binder-build")?.scrollIntoView({ behavior: "smooth", block: "nearest" }), 40);
    } catch (e) {
      setBinderMsg("No se pudo armar: " + (e instanceof Error ? e.message : String(e)));
    } finally { setBuildBusy(false); }
  }

  // arma y GUARDA un deck nuevo con el comandante sugerido + las cartas usables
  function saveBuiltDeck() {
    const b = buildResult;
    if (!b || !b.ok || !b.commander) return;
    const lines = ["Commander", `1 ${b.commander.name}`, "", "Deck"];
    for (const name of (b as { usable_cards?: string[] }).usable_cards || []) lines.push(`1 ${name}`);
    const text = lines.join("\n");
    const name = `${b.commander.name} (del binder)`;
    const decks = saveDeck(name, text, b.commander.identity);
    setSavedDecks(decks);
    scheduleAutosave();
    // abrir el deck recién armado en el editor de arriba para revisarlo
    setText(text);
    resolve(text);
    setBinderMsg(`Deck «${name}» guardado con ${(b.usable || 0) + 1} cartas. Abierto arriba para editar.`);
    if (typeof document !== "undefined") window.scrollTo({ top: 0, behavior: "smooth" });
  }

  // CMC numérico a partir del coste "2RR"/"1"/"" (generico + pips)
  function cmcOf(cost?: string): number {
    if (!cost || cost === "?" || cost === "tierra") return 0;
    const num = parseInt(cost.match(/^\d+/)?.[0] || "0", 10);
    const pips = (cost.match(/[WUBRGC]/gi) || []).length;
    return num + pips;
  }
  // clave de color para ordenar (mono WUBRG, luego multicolor, incoloro al final)
  function colorKey(colors?: string[]): string {
    const cs = colors || [];
    if (cs.length === 0) return "9";
    if (cs.length > 1) return "8" + cs.join("");
    return String("WUBRG".indexOf(cs[0])) ;
  }
  // vista ordenada del binder (no muta el guardado)
  function sortedBinder() {
    const arr = binder.slice();
    if (binderSort === "name") {
      arr.sort((a, b) => a.name.localeCompare(b.name));
    } else if (binderSort === "cmc") {
      arr.sort((a, b) => cmcOf(binderRows[a.name.toLowerCase()]?.cost) - cmcOf(binderRows[b.name.toLowerCase()]?.cost)
        || a.name.localeCompare(b.name));
    } else if (binderSort === "color") {
      arr.sort((a, b) => colorKey(binderRows[a.name.toLowerCase()]?.colors).localeCompare(colorKey(binderRows[b.name.toLowerCase()]?.colors))
        || a.name.localeCompare(b.name));
    }
    return arr;
  }

  // agregar las cartas seleccionadas a un deck GUARDADO (elegido en el dropdown)
  function addSelectedToDeck() {
    const names = binder.filter((c) => binderSel.has(c.name.toLowerCase()));
    if (names.length === 0) { setBinderMsg("Seleccioná al menos una carta."); return; }
    const deck = savedDecks.find((d) => d.id === binderDeckId);
    if (!deck) { setBinderMsg("Elegí un deck destino."); return; }
    const base = deck.text.replace(/\s*$/, "");
    const add = names.map((c) => `${c.qty} ${c.name}`).join("\n");
    setSavedDecks(saveDeck(deck.name, `${base}\n${add}`, deck.colors, deck.id));
    scheduleAutosave();
    setBinderMsg(`Agregadas ${names.length} carta(s) a «${deck.name}».`);
  }

  // analizar en BULK las cartas seleccionadas contra el deck destino elegido
  async function analyzeSelectedInDeck() {
    const names = binder.filter((c) => binderSel.has(c.name.toLowerCase())).map((c) => c.name);
    if (names.length === 0) { setBinderMsg("Seleccioná al menos una carta para analizar."); return; }
    const deck = savedDecks.find((d) => d.id === binderDeckId);
    if (!deck) { setBinderMsg("Elegí un deck destino para analizar."); return; }
    setBinderBusy(true); setBinderMsg(null); setBulkAnalysis(null);
    try {
      const r = await fetch("/api/suggest", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cards: names, decks: [{ name: deck.name, text: deck.text }] }),
      });
      const d = await r.json();
      if (d.error) throw new Error(d.error);
      const rows = (d.cards || []).map((res: SuggestResp) => {
        const dd = res.decks[0];
        return { card: res.card, impact: dd?.impact ?? 0, adds: !!dd?.adds,
                 reason: (dd?.reasons || [])[dd?.in_color ? 1 : 0] || dd?.verdict || "" };
      }).sort((a: { impact: number }, b: { impact: number }) => b.impact - a.impact);
      setBulkAnalysis({ deck: deck.name, rows });
      setTimeout(() => document.getElementById("binder-suggest")?.scrollIntoView({ behavior: "smooth", block: "nearest" }), 40);
    } catch (e) {
      setBinderMsg("No se pudo analizar: " + (e instanceof Error ? e.message : String(e)));
    } finally { setBinderBusy(false); }
  }
  async function whereDoesItHelp(card: string) {
    const decks = listDecks();
    if (decks.length === 0) {
      setBinderMsg("Guardá al menos un deck (arriba, en «Mis decks») para poder comparar dónde te sirve una carta.");
      return;
    }
    setSuggesting(card);
    setSuggest(null);
    setBinderMsg(null);
    try {
      const r = await fetch("/api/suggest", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ card, decks: decks.map((d) => ({ name: d.name, text: d.text })) }),
      });
      const d = await r.json();
      if (d.error) throw new Error(d.error);
      setSuggest(d as SuggestResp);
      setTimeout(() => {
        if (typeof document !== "undefined")
          document.getElementById("binder-suggest")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }, 40);
    } catch (e) {
      setBinderMsg("No se pudo analizar: " + (e instanceof Error ? e.message : String(e)));
    } finally { setSuggesting(null); }
  }

  // programa un autosave a la nube tras un cambio real del binder (debounce 1.2s).
  // El guardado LOCAL ya ocurrió al mutar (localDecks escribe en el acto).
  function scheduleAutosave() {
    setAutoSave("saving");
    if (saveTimer.current) clearTimeout(saveTimer.current);
    saveTimer.current = setTimeout(() => { autosaveCloud(); }, 1200);
  }

  // autosave silencioso del binder (+ decks) a la nube/cuenta, con debounce.
  // cloudPush fusiona (no reemplaza) y baja la nube antes si este navegador nunca lo hizo.
  async function autosaveCloud() {
    setAutoSave("saving");
    try {
      const res = await cloudPush();
      setSavedDecks(res.decks);
      setBinder(res.binder);
      setAutoSave("saved");
    } catch {
      setAutoSave("error");   // queda guardado local igual; reintenta al próximo cambio
    }
  }

  // nube: subir / bajar por código
  async function pushCloud() {
    setCloudBusy(true); setCloudMsg(null);
    try {
      const res = await cloudPush();
      setSavedDecks(res.decks);
      setBinder(res.binder);
      setCloudMsg(`Subido: ${res.decks.length} decks + binder` +
        (res.capped ? ` (tope gratis de ${res.limit} decks en la nube).` : "."));
    } catch (e) { setCloudMsg("Error al subir: " + (e instanceof Error ? e.message : String(e))); }
    finally { setCloudBusy(false); }
  }
  async function pullCloud() {
    const code = (otherCode.trim() || effectiveCode()).trim();
    if (!code) return;
    setCloudBusy(true); setCloudMsg(null);
    try {
      const res = await cloudPull(code);
      setSavedDecks(res.decks);
      setBinder(res.binder);
      setCloudMsg(`Bajado: ${res.pulled} decks + binder (fusionado con lo local).`);
    } catch (e) { setCloudMsg("Error al bajar: " + (e instanceof Error ? e.message : String(e))); }
    finally { setCloudBusy(false); }
  }
  async function shareDeck() {
    setShareUrl(null);
    try {
      const r = await fetch("/api/cloud", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "share", name: resolved?.commander_name || "deck",
          text: currentDeckText(), commander: resolved?.commander_name || "" }),
      });
      const d = await r.json();
      if (d.error || !d.id) throw new Error(d.error || "sin id");
      const url = `${window.location.origin}/deck?share=${d.id}`;
      setShareUrl(url);
      try { await navigator.clipboard?.writeText(url); } catch { /* copiar manual */ }
    } catch (e) { setError("No se pudo compartir: " + (e instanceof Error ? e.message : String(e))); }
  }

  async function analyzeDeck() {
    setAnalyzing(true);
    setAnalysisErr(null);
    try {
      const r = await fetch("/api/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: currentDeckText(),
          commander: resolved?.commander_name || null,
        }),
      });
      const raw = await r.text();
      let d;
      try {
        d = JSON.parse(raw);
      } catch {
        throw new Error(`HTTP ${r.status}: ${raw.slice(0, 200)}`);
      }
      if (d.error) throw new Error(d.error);
      setAnalysis(d as Analysis);
    } catch (e) {
      setAnalysisErr(e instanceof Error ? e.message : String(e));
    } finally {
      setAnalyzing(false);
    }
  }

  async function buildTestDeck() {
    setTestBuilding(true);
    setAnalysisErr(null);
    setTestSummary(null);
    try {
      const r = await fetch("/api/testdeck", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: currentDeckText(),
          commander: resolved?.commander_name || null,
        }),
      });
      const raw = await r.text();
      let d;
      try { d = JSON.parse(raw); } catch { throw new Error(`HTTP ${r.status}: ${raw.slice(0, 200)}`); }
      if (!d.ok) throw new Error(d.error || d.reason || "No se pudo armar el deck de prueba.");
      // cargar la lista mejorada en el editor y re-resolver
      setText(d.text);
      setResolved(null);
      resolve(d.text);
      setTestSummary({
        added_combos: d.added_combos || [], added_upgrades: d.added_upgrades || [],
        cut: d.cut || [], note: d.note || "", combos_note: d.combos_note,
      });
    } catch (e) {
      setAnalysisErr(e instanceof Error ? e.message : String(e));
    } finally {
      setTestBuilding(false);
    }
  }

  function drawHand() {
    if (!resolved) return;
    const pool: Row[] = [];
    for (const c of resolved.cards) {
      for (let i = 0; i < Math.max(0, c.qty); i++) pool.push(c);
    }
    for (let i = pool.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [pool[i], pool[j]] = [pool[j], pool[i]];
    }
    setHand(pool.slice(0, 7));
  }

  const COLOR_ORDER = ["W", "U", "B", "R", "G"];
  function deckColors(): string[] {
    const set = new Set<string>();
    (resolved?.commander?.colors || []).forEach((c) => set.add(c));
    resolved?.cards.forEach((c) => (c.colors || []).forEach((x) => set.add(x)));
    return COLOR_ORDER.filter((c) => set.has(c));
  }
  // colores efectivos: lo que el usuario forzó a mano, o lo auto-detectado
  function effectiveColors(): string[] {
    return colorOverride ?? deckColors();
  }
  function toggleColor(c: string) {
    const base = effectiveColors();
    const next = base.includes(c) ? base.filter((x) => x !== c) : [...base, c];
    setColorOverride(COLOR_ORDER.filter((x) => next.includes(x)));
  }

  function onSaveDeck(asNew = false) {
    const editing = asNew ? null : savedDecks.find((d) => d.id === editingId) || null;
    const name = deckName.trim() || editing?.name || resolved?.commander_name || "Mi deck";
    const list = saveDeck(name, currentDeckText(), effectiveColors(), editing?.id);
    setSavedDecks(list);
    if (!editing) {        // el recién creado pasa a ser el que se edita
      const newest = list.reduce<SavedDeck | null>(
        (a, d) => (!a || (d.updatedAt || 0) > (a.updatedAt || 0) ? d : a), null);
      setEditingId(newest?.id ?? null);
    }
    setDeckName("");
    setJustSaved(name);
    setTimeout(() => setJustSaved(null), 4000);
  }
  function onLoadSaved(d: SavedDeck) {
    setText(d.text);
    setResolved(null);
    setColorOverride(null);
    setEditingId(d.id);
    setDeckName(d.name);
  }
  function onDeleteSaved(id: string) {
    const d = savedDecks.find((x) => x.id === id);
    if (!window.confirm(`¿Borrar el deck «${d?.name || "deck"}»? También se borra de la nube.`)) return;
    setSavedDecks(removeDeck(id));
    scheduleAutosave();
  }
  function onProfileChange(v: string) {
    setProfileState(v);
    saveProfile(v);
  }

  async function loadInto(url: string) {
    setBusy(true);
    setError(null);
    setColorOverride(null);
    try {
      const r = await fetch(url);
      const raw = await r.text();
      let d;
      try {
        d = JSON.parse(raw);
      } catch {
        throw new Error(`HTTP ${r.status}: ${raw.slice(0, 200)}`);
      }
      if (d.error) throw new Error(d.error);
      setText(d.text);
      setEditingId(null);          // otro mazo: ya no se edita el guardado
      setResolved(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const [cmdChoice, setCmdChoice] = useState("");
  useEffect(() => {
    if (resolved && !resolved.commander_name) {
      setCmdChoice(resolved.commander_suggested || resolved.cards[0]?.name || "");
    }
  }, [resolved]);

  function setCommander(name: string) {
    if (!resolved || !name) return;
    const lines = ["Commander", `1 ${name}`, "", "Deck"];
    let removed = false;
    for (const c of resolved.cards) {
      let qty = c.qty;
      if (!removed && c.name === name) {
        qty -= 1;
        removed = true;
      }
      if (qty > 0) lines.push(`${qty} ${c.name}`);
    }
    const next = lines.join("\n");
    setText(next);
    resolve(next);
  }

  const [cmdName, setCmdName] = useState("");

  function _lineName(line: string): string {
    const m = line.match(/^\s*\d+\s*x?\s+(.+?)\s*$/);
    let n = m ? m[1] : line.trim();
    n = n
      .replace(/\s*\([^)]*\)\s*[\dA-Za-z-]*\s*$/, "") // (SET) 123
      .replace(/\*(cmdr|commander|comandante)\*/i, "")
      .trim();
    return n;
  }

  // arma una lista con seccion Commander poniendo `name` de comandante y
  // quitando UNA copia de esa carta del resto
  function buildWithCommander(name: string): string {
    const rest: string[] = [];
    let removed = false;
    let skip = false;              // sideboard/maybeboard: no pasan al mazo
    for (const raw of text.split("\n")) {
      const l = raw.trim();
      if (!l) continue;
      if (/^(sideboard|maybeboard|considering)\b/i.test(l)) { skip = true; continue; }
      if (/^(commander|comandante|deck|mainboard)\b/i.test(l)) { skip = false; continue; }
      if (skip) continue;
      if (!removed && _lineName(l).toLowerCase() === name.toLowerCase()) {
        removed = true;
        continue;
      }
      rest.push(raw);
    }
    return `Commander\n1 ${name}\n\nDeck\n${rest.join("\n")}`;
  }

  function markFirstAsCommander() {
    for (const raw of text.split("\n")) {
      const l = raw.trim();
      if (!l || l.startsWith("#") || l.startsWith("//")) continue;
      if (/^(commander|comandante|deck|mainboard|sideboard|maybeboard)\b/i.test(l)) continue;
      const name = _lineName(l);
      if (!name) continue;
      const next = buildWithCommander(name);
      setText(next);
      resolve(next);
      return;
    }
  }

  function markNamedCommander() {
    const name = cmdName.trim();
    if (!name) return;
    const next = buildWithCommander(name);
    setText(next);
    setCmdName("");
    resolve(next);
  }

  function replaceCard(oldName: string, newName: string) {
    if (!newName || oldName === newName) return;
    // reemplazo por LÍNEA y por nombre completo (no substring): así "Plain" no
    // corrompe "Plains" ni parte otras cartas, y se conserva la cantidad.
    const target = oldName.trim().toLowerCase();
    const next = text.split("\n").map((raw) => {
      const l = raw.trim();
      if (!l) return raw;
      if (/^(commander|comandante|deck|mainboard|sideboard|maybeboard)\b/i.test(l)) return raw;
      const m = l.match(/^(\s*\d+\s*x?\s+)(.+?)\s*$/);
      if (m && m[2].trim().toLowerCase() === target) return m[1] + newName;
      if (!m && l.toLowerCase() === target) return newName;
      return raw;
    }).join("\n");
    setText(next);
    resolve(next);
  }

  async function resolve(listText?: string) {
    const list = listText ?? text;
    const seq = ++resolveSeq.current;
    setBusy(true);
    setError(null);
    try {
      const r = await fetch("/api/deck", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "resolve", list }),
      });
      const raw = await r.text();
      let d: { error?: string; [k: string]: unknown };
      try {
        d = JSON.parse(raw);
      } catch {
        throw new Error(`HTTP ${r.status} — respuesta no-JSON: ${raw.slice(0, 240)}`);
      }
      if (seq !== resolveSeq.current) return;       // llegó tarde: hay una más nueva
      if (!r.ok || d.error) throw new Error(d.error || `HTTP ${r.status}`);
      setResolved(d as unknown as Resolved);
      setResolvedText(list);
    } catch (e) {
      if (seq === resolveSeq.current) setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (seq === resolveSeq.current) setBusy(false);
    }
  }

  // un cambio en la tabla actualiza también el texto (quedan sincronizados)
  function applyTable(next: Resolved) {
    const t = deckTextFrom(next);
    setResolved(next);
    setText(t);
    setResolvedText(t);
  }
  function setQty(i: number, q: number) {
    if (!resolved) return;
    const cards = resolved.cards.slice();
    cards[i] = { ...cards[i], qty: Math.max(0, q) };
    applyTable({ ...resolved, cards });
  }
  function remove(i: number) {
    if (!resolved) return;
    applyTable({ ...resolved, cards: resolved.cards.filter((_, j) => j !== i) });
  }

  const totalQty = resolved ? resolved.cards.reduce((s, c) => s + c.qty, 0) : 0;
  const preconFiltered = precons.filter((p) =>
    (p.name || "").toLowerCase().includes(filter.toLowerCase()));

  return (
    <div className="wrap">
      <header>
        <h1><Icon name="wrench" size={24} /> Editor de decks</h1>
        <p>
          Traé tu lista, revisá las cartas y <strong>guardá el deck en tu perfil</strong>.
          Después lo elegís para jugar en la <Link href="/">página principal →</Link>.
        </p>
      </header>

      <div className="card">
        <h2><Icon name="user" size={19} /> Mis decks (en este navegador)</h2>
        {noStorage ? (
          <p className="muted">
            Tu navegador bloquea el almacenamiento local (¿modo privado?), así que
            no puedo guardar decks acá.
          </p>
        ) : (
          <>
            <div className="row">
              <label>
                Nombre&nbsp;
                <input
                  value={profile}
                  onChange={(e) => onProfileChange(e.target.value)}
                  placeholder="tu nombre" aria-label="Tu nombre de perfil"
                  style={{
                    background: "var(--panel-2)", color: "var(--text)",
                    border: "1px solid var(--border)", borderRadius: 8,
                    padding: "8px 10px", width: 180,
                  }}
                />
              </label>
              <span className="muted">Tus decks se guardan solo en este dispositivo.</span>
            </div>
            {savedDecks.length > 0 ? (
              <table style={{ marginTop: 14 }}>
                <thead>
                  <tr><th>Deck guardado</th><th>Actualizado</th><th></th></tr>
                </thead>
                <tbody>
                  {savedDecks.map((d) => (
                    <tr key={d.id}>
                      <td>
                        <span style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          {d.name}
                          {d.colors && d.colors.length > 0 ? <ColorPips colors={d.colors} /> : null}
                        </span>
                      </td>
                      <td className="muted">{new Date(d.updatedAt).toLocaleDateString()}</td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        <button className="ghost" style={{ padding: "4px 10px", marginRight: 6 }}
                          onClick={() => onLoadSaved(d)}>Cargar</button>
                        <button className="ghost" style={{ padding: "4px 8px" }}
                          aria-label={`Borrar deck ${d.name}`} title="Borrar"
                          onClick={() => onDeleteSaved(d.id)}><Icon name="x" size={13} /></button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="muted" style={{ marginTop: 10 }}>
                Todavía no guardaste ningún deck. Armá uno abajo y guardalo.
              </p>
            )}
          </>
        )}
      </div>

      <div className="card">
        <h2><span className="step">1</span> Traé tu lista</h2>
        <div className="row" style={{ marginBottom: 10, flexWrap: "wrap" }}>
          <span className="muted">¿No querés escribir toda la lista? Arrancá de un deck de ejemplo:</span>
          {samples.length > 0 && (
            <select
              onChange={(e) => e.target.value &&
                loadInto(`/api/samples?load=${encodeURIComponent(e.target.value)}`)}
              defaultValue=""
              style={{
                background: "var(--panel-2)", color: "var(--text)",
                border: "1px solid var(--border)", borderRadius: 8,
                padding: "8px 10px", maxWidth: 260,
              }}
            >
              <option value="">Un deck de ejemplo…</option>
              {samples.map((s) => (
                <option key={s.slug} value={s.slug}>{s.name}</option>
              ))}
            </select>
          )}
        </div>

        {precons.length > 0 ? (
          <div style={{ marginBottom: 12 }}>
            <div className="row" style={{ marginBottom: 8, gap: 8 }}>
              <span className="muted">…o de un precon oficial:</span>
              <select
                aria-label="Elegir precon de la lista"
                value=""
                onChange={(e) => {
                  const p = precons.find((x) => x.fileName === e.target.value);
                  if (p) pickPrecon(p);
                }}
                style={{
                  background: "var(--panel-2)", color: "var(--text)",
                  border: "1px solid var(--border)", borderRadius: 8,
                  padding: "8px 10px", maxWidth: 260,
                }}
              >
                <option value="">Elegir de la lista ({precons.length})…</option>
                {precons.map((p) => (
                  <option key={p.fileName} value={p.fileName}>{p.name} · {p.releaseDate}</option>
                ))}
              </select>
              <input
                placeholder="o buscar en el grid…" aria-label="Buscar precon"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
                style={{
                  background: "var(--panel-2)", color: "var(--text)",
                  border: "1px solid var(--border)", borderRadius: 8,
                  padding: "8px 10px", width: 170,
                }}
              />
              <span className="muted" style={{ fontSize: ".8rem" }}>{preconFiltered.length} en el grid</span>
              <button type="button" className="ghost" onClick={() => loadPrecons(true)}
                disabled={syncing} aria-label="Sincronizar mazos precon"
                title="Buscar precons nuevos en MTGJSON"
                style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                <Icon name="refresh" size={14} /> {syncing ? "Sincronizando…" : "Sincronizar mazos"}
              </button>
              {syncMsg && <span className="muted" style={{ fontSize: ".78rem" }}>{syncMsg}</span>}
            </div>
            {preconPick && (
              <div className="precon-pick">
                {preconPick.cover
                  ? <div className="precon-cover" style={{ backgroundImage: `url(${preconPick.cover})` }} />
                  : <div className="precon-cover ph"><Icon name="cards" size={22} /></div>}
                <div>
                  <div style={{ fontWeight: 600 }}>{preconPick.name}</div>
                  <div className="muted" style={{ fontSize: ".82rem" }}>
                    {preconPick.commander ? <>Comandante: {preconPick.commander}</> : "cargando…"}
                  </div>
                </div>
              </div>
            )}
            <div className="precon-grid">
              {preconFiltered.map((p) => {
                const icon = preconIcons[(p.code || "").toUpperCase()];
                return (
                  <button key={p.fileName} className="precon-tile" onClick={() => pickPrecon(p)}
                    aria-label={`Empezar desde el precon ${p.name}`} title={`${p.name} · ${p.releaseDate}`}>
                    {icon
                      // eslint-disable-next-line @next/next/no-img-element
                      ? <img src={icon} alt="" className="precon-sym" loading="lazy" />
                      : <span className="precon-sym ph"><Icon name="cards" size={16} /></span>}
                    <span className="precon-name">{p.name}</span>
                    <span className="precon-date">{p.releaseDate}</span>
                  </button>
                );
              })}
            </div>
          </div>
        ) : (
          <div style={{ marginBottom: 10, display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <p className="muted" style={{ margin: 0 }}>{preconMsg || "cargando precons…"}</p>
            <button type="button" className="ghost" onClick={() => loadPrecons(true)}
              disabled={syncing} aria-label="Sincronizar mazos precon"
              style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <Icon name="refresh" size={14} /> {syncing ? "Sincronizando…" : "Reintentar / sincronizar"}
            </button>
            {syncMsg && <span className="muted" style={{ fontSize: ".78rem" }}>{syncMsg}</span>}
          </div>
        )}
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          spellCheck={false}
          style={{
            width: "100%", minHeight: 180, background: "#0a0c10",
            color: "#c8cdd8", border: "1px solid var(--border)", borderRadius: 10,
            padding: 12, fontFamily: "ui-monospace, monospace", fontSize: ".85rem",
          }}
        />
        <div className="row" style={{ marginTop: 12 }}>
          <button className="go" onClick={() => resolve()} disabled={busy}>
            {busy ? "Revisando…" : "Revisar cartas"}
          </button>
          <span className="muted">
            pegá tu lista (Moxfield / Archidekt / «1 Nombre»)
          </span>
        </div>
        {error && <p className="err" role="alert"><Icon name="warning" size={15} /> {error}</p>}
        <div className="row" style={{ marginTop: 10, flexWrap: "wrap", gap: 8 }}>
          <span className="muted">¿No marca el comandante?</span>
          <button className="ghost" style={{ padding: "6px 12px" }} onClick={markFirstAsCommander}>
            La 1ª carta es el comandante
          </button>
          <span className="muted">o</span>
          <input
            placeholder="nombre del comandante" aria-label="Nombre del comandante"
            value={cmdName}
            onChange={(e) => setCmdName(e.target.value)}
            style={{
              background: "var(--panel-2)", color: "var(--text)",
              border: "1px solid var(--border)", borderRadius: 8,
              padding: "6px 10px", width: 200,
            }}
          />
          <button className="ghost" style={{ padding: "6px 12px" }} onClick={markNamedCommander}>
            Marcar
          </button>
        </div>
      </div>

      {resolved && !resolved.commander_name && (
        <div className="card">
          <h2><Icon name="flag" size={19} /> Elegí tu comandante</h2>
          <p className="muted">
            No detecté el comandante en la lista (Moxfield no siempre lo marca).
            Elegí cuál es y lo pongo en la zona de mando:
          </p>
          <div className="row">
            <select
              value={cmdChoice}
              onChange={(e) => setCmdChoice(e.target.value)}
              style={{
                background: "var(--panel-2)", color: "var(--text)",
                border: "1px solid var(--border)", borderRadius: 8,
                padding: "8px 10px", maxWidth: 340,
              }}
            >
              {[...resolved.cards]
                .sort((a, b) => (b.can_command ? 1 : 0) - (a.can_command ? 1 : 0))
                .map((c) => (
                  <option key={c.name} value={c.name}>
                    {c.name}{c.can_command ? " · legendaria" : ""}
                  </option>
                ))}
            </select>
            <button className="go" onClick={() => setCommander(cmdChoice)}>
              Usar como comandante
            </button>
          </div>
        </div>
      )}

      {resolved && (
        <div className="card">
          <h2><span className="step">2</span> Revisá y editá</h2>
          {resolvedText !== null && text !== resolvedText && (
            <p className="muted" style={{ fontSize: ".82rem" }}>
              <Icon name="warning" size={13} /> Cambiaste la lista de arriba: tocá «Resolver» para
              actualizar esta tabla. Se guarda y se simula el texto nuevo.
            </p>
          )}
          {resolved.commander ? (
            <p>
              <strong>{resolved.partner ? "Comandantes:" : "Comandante:"}</strong> {resolved.commander.name}{" "}
              <Tag r={resolved.commander} />
              {resolved.partner && (
                <>
                  {" + "}{resolved.partner.name}{" "}
                  <Tag r={resolved.partner} />
                </>
              )}
            </p>
          ) : (
            <p className="err">Elegí tu comandante en el recuadro de arriba <Icon name="flag" size={13} /></p>
          )}
          <div style={{ margin: "6px 0" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong>Colores del mazo:</strong> <ColorPips colors={effectiveColors()} />
              <span className="muted" style={{ fontSize: ".8rem" }}>
                {colorOverride ? "fijados a mano" : `detectados por el maná de tus cartas${resolved.commander ? " y tu comandante" : ""}`}
              </span>
            </div>
            <div className="row" style={{ gap: 6, marginTop: 6, flexWrap: "wrap" }}>
              <span className="muted" style={{ fontSize: ".8rem" }}>Ajustar a mano:</span>
              {COLOR_ORDER.map((c) => {
                const on = effectiveColors().includes(c);
                return (
                  <button key={c} type="button" onClick={() => toggleColor(c)}
                    className={`pip pip-${c} color-toggle${on ? " on" : ""}`}
                    aria-pressed={on} title={COLOR_LABEL[c]} aria-label={`${COLOR_LABEL[c]}${on ? " (activo)" : ""}`}>
                    {c}
                  </button>
                );
              })}
              <button type="button" className="ghost" style={{ padding: "3px 10px", fontSize: ".8rem" }}
                onClick={() => setColorOverride(null)} disabled={!colorOverride}>Auto</button>
            </div>
          </div>
          <p className="muted">
            {totalQty} cartas · {resolved.implemented} con habilidad ya cargada ·{" "}
            {resolved.missing.length} sin encontrar
            {typeof resolved.price_total === "number" && resolved.price_total > 0
              ? ` · ~US$ ${resolved.price_total.toFixed(2)}` : ""}
          </p>
          {(resolved.illegal?.length || 0) > 0 && (
            <p className="err"><Icon name="ban" size={14} /> No legales en Commander: {resolved.illegal!.join(", ")}</p>
          )}
          {!resolved.scryfall_online && (
            <p className="muted">
              (Ahora mismo no hay conexión a la base de cartas, así que solo se reconocen
              las que ya vienen cargadas y las tierras básicas. En el sitio online se
              reconocen todas.)
            </p>
          )}

          <div className="row" style={{ gap: 8, flexWrap: "wrap", margin: "6px 0 4px" }}>
            <span className="muted">Agregar carta:</span>
            <CardAdder onAdd={addCardToDeck} placeholder="nombre de la carta…" />
          </div>
          <div className="row" style={{ gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
            <button className="ghost" onClick={copyList} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>{copied ? <><Icon name="check" size={14} /> ¡Copiado!</> : "Copiar lista"}</button>
            <button className="ghost" onClick={exportTxt} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}><Icon name="download" size={14} /> Descargar .txt</button>
            <button className="ghost" onClick={shareDeck} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}><Icon name="link" size={14} /> Compartir por link</button>
          </div>
          {shareUrl && (
            <p className="muted" style={{ fontSize: ".82rem" }}>
              Link (copiado): <a href={shareUrl}>{shareUrl}</a>
            </p>
          )}

          <table>
            <thead>
              <tr>
                <th>Cant.</th><th>Carta</th><th>Coste</th><th>Tipo</th>
                <th>F/R</th><th>Precio</th><th>Estado</th><th></th>
              </tr>
            </thead>
            <tbody>
              {resolved.cards.map((c, i) => (
                <tr key={i} style={{ opacity: c.qty === 0 ? 0.4 : 1 }}>
                  <td>
                    <input type="number" min={0} value={c.qty}
                      onChange={(e) => setQty(i, Number(e.target.value))}
                      style={{ width: 56 }} />
                  </td>
                  <td>
                    {c.name}
                    {c.legal === false && <span title="No legal en Commander" style={{ marginLeft: 4 }}><Icon name="ban" size={12} /></span>}
                  </td>
                  <td>{c.cost}</td>
                  <td className="muted">{c.type}</td>
                  <td>{c.pt}</td>
                  <td className="muted">{typeof c.price === "number" ? `$${c.price.toFixed(2)}` : "—"}</td>
                  <td>
                    <Tag r={c} />
                    {c.generic && (
                      <span className="pill" style={{ background: "#5a4a2a", fontSize: ".68rem", marginLeft: 4 }}>
                        aprox
                      </span>
                    )}
                  </td>
                  <td>
                    <button className="ghost" style={{ padding: "4px 8px" }} aria-label={`Quitar ${c.name}`} title="Quitar" onClick={() => remove(i)}><Icon name="x" size={13} /></button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {resolved && (
        <div className="card">
          <h2><Icon name="swords" size={19} /> Probar este deck</h2>
          <p className="muted" style={{ fontSize: ".82rem" }}>
            Simula tu lista contra un rival (el sistema juega ambos). Aproximado y contra
            UN rival registrado — sirve como termómetro, no como veredicto.
          </p>
          <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
            <label>Rival&nbsp;
              <select value={opponent} onChange={(e) => setOpponent(e.target.value)}
                style={{ background: "var(--panel-2)", color: "var(--text)", border: "1px solid var(--border)", borderRadius: 8, padding: "6px 10px" }}>
                {opponents.map((o) => <option key={o.key} value={o.key}>{o.label}</option>)}
              </select>
            </label>
            <label>Partidas&nbsp;
              <input type="number" min={10} max={2000} value={simN}
                onChange={(e) => setSimN(Number(e.target.value))} style={{ width: 80 }} />
            </label>
            <button className="go" onClick={simulateDeck} disabled={simming || !opponent || !resolved.commander_name}>
              {simming ? "Simulando…" : "Simular"}
            </button>
          </div>
          {!resolved.commander_name && <p className="muted" style={{ fontSize: ".8rem" }}>Marcá el comandante primero.</p>}
          {!supporter && simN > FREE_SIM && (
            <p className="muted" style={{ fontSize: ".8rem" }}>
              Tope gratis: {FREE_SIM} partidas por corrida. <a href={KOFI_URL} target="_blank" rel="noreferrer">Apoyá</a> para subirlo.
            </p>
          )}
          {sim && (
            <div style={{ marginTop: 12 }}>
              {sim.results.map((r) => (
                <div key={r.deck} className="bar-row" style={{ display: "flex", alignItems: "center", gap: 10, margin: "4px 0" }}>
                  <span style={{ width: 120 }}>{r.deck === "importado" ? "Tu deck" : r.deck === "EMPATE" ? "Empates" : r.deck}</span>
                  <span className="bar-track" style={{ flex: 1, background: "var(--panel-2)", borderRadius: 6, height: 14, overflow: "hidden" }}>
                    <span className="bar-fill" style={{ display: "block", height: "100%", width: `${r.pct}%`, background: r.deck === "importado" ? "var(--accent)" : "#5a6172" }} />
                  </span>
                  <span className="muted" style={{ width: 70, textAlign: "right" }}>{r.pct}% ({r.wins})</span>
                </div>
              ))}
              <p className="muted" style={{ fontSize: ".8rem" }}>{sim.n} partidas vs {sim.opponent}.</p>
            </div>
          )}
        </div>
      )}

      {resolved && (
        <div className="card">
          <h2><Icon name="medal" size={19} /> Poder del deck (bracket)</h2>
          <div className="row" style={{ gap: 24, alignItems: "flex-start" }}>
            <div>
              <div style={{ fontFamily: "var(--font-display)", fontSize: "2rem", fontWeight: 700, color: "var(--accent)" }}>
                Bracket {resolved.bracket_declared ?? resolved.bracket_estimate}
              </div>
              <div className="muted" style={{ fontSize: ".85rem" }}>
                {resolved.bracket_declared
                  ? "declarado en la lista"
                  : `estimado · ${resolved.bracket_label}`}
              </div>
            </div>
            <div style={{ flex: 1, minWidth: 220 }}>
              <div style={{ marginBottom: 6 }}>
                <strong>{resolved.game_changers?.length || 0}</strong> Game Changers
              </div>
              <div className="row" style={{ gap: 6 }}>
                {(resolved.game_changers || []).map((g) => (
                  <span key={g} style={{ background: "#5a4a2a", color: "#f0e2c0", padding: "3px 9px", borderRadius: 999, fontSize: ".78rem" }}>
                    {g}
                  </span>
                ))}
                {(resolved.game_changers || []).length === 0 && (
                  <span className="muted">ninguno detectado</span>
                )}
              </div>
              {(resolved.bracket_reasons || []).length > 0 && (
                <ul style={{ margin: "10px 0 0", paddingLeft: 18, fontSize: ".82rem" }}>
                  {(resolved.bracket_reasons || []).map((r, i) => (
                    <li key={i} className="muted">{r}</li>
                  ))}
                </ul>
              )}
              {resolved.bracket_signals && (
                <div className="row" style={{ gap: 6, marginTop: 8, flexWrap: "wrap" }}>
                  {([
                    ["gc_fast_mana", "GC de maná rápido"],
                    ["two_card_combos", "Combos de 2 cartas"],
                    ["mass_land_denial", "Negación de tierras"],
                    ["extra_turns", "Turnos extra"],
                    ["tutors", "Tutores"],
                    ["fast_mana", "Fast mana"],
                  ] as const).map(([key, lbl]) => {
                    const arr = resolved.bracket_signals?.[key] || [];
                    if (!arr.length) return null;
                    return (
                      <span key={key} className="pill" title={arr.join(", ")}>
                        {lbl}: {arr.length}
                      </span>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
          <p className="muted" style={{ marginTop: 12, fontSize: ".8rem" }}>
            Brackets y Game Changers oficiales de WotC al 14/12/2026: 1 Exhibition ·
            2 Battlecruiser · 3 Clash (hasta 3 Game Changers, ninguno de maná rápido, sin
            combos de 2 cartas) · 4 High-Power (hasta 6, máx. 3 de maná rápido) · 5
            Unlimited. La negación masiva de tierras solo entra en Unlimited y más de un
            turno extra recién desde High-Power. Es una guía: el bracket se acuerda con la mesa.
          </p>
        </div>
      )}

      {resolved && (
        <div className="card">
          <h2><Icon name="flask" size={19} /> Análisis del deck</h2>
          <p className="muted" style={{ marginTop: -6, fontSize: ".82rem" }}>
            Fortalezas, debilidades y sinergias (leyendo el texto de tus cartas) más
            los combos reales de Commander Spellbook. Tomalo como una guía; los combos
            sí son exactos, por nombre de carta.
          </p>
          <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <button className="go" disabled={analyzing} onClick={analyzeDeck}>
              {analyzing ? "Analizando…" : "Analizar deck"}
            </button>
            <button className="ghost" disabled={testBuilding} onClick={buildTestDeck}
              title="Suma las piezas de combo que faltan y staples de mejora, en color, y carga el deck de prueba"
              style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <Icon name="flask" size={14} /> {testBuilding ? "Armando…" : "Crear deck de prueba (combos + mejoras)"}
            </button>
          </div>
          {analysisErr && <p className="err" role="alert">Error: {analysisErr}</p>}

          {testSummary && (
            <div className="card" style={{ marginTop: 10, background: "var(--panel-2)" }}>
              <h3 style={{ margin: "0 0 4px" }}><Icon name="flask" size={15} /> Deck de prueba armado</h3>
              <p className="muted" style={{ fontSize: ".82rem", marginTop: 0 }}>{testSummary.note}</p>
              {testSummary.combos_note && <p className="muted" style={{ fontSize: ".78rem" }}>{testSummary.combos_note}</p>}
              {testSummary.added_combos.length > 0 && (
                <div style={{ marginBottom: 6 }}>
                  <b style={{ fontSize: ".85rem" }}>Piezas de combo sumadas:</b>
                  <ul className="abil">{testSummary.added_combos.map((c, i) => (
                    <li key={i}>{c.name} <span className="muted">— completa: {c.combo}</span></li>
                  ))}</ul>
                </div>
              )}
              {testSummary.added_upgrades.length > 0 && (
                <div style={{ marginBottom: 6 }}>
                  <b style={{ fontSize: ".85rem" }}>Mejoras sumadas:</b>
                  <div className="row" style={{ gap: 6, flexWrap: "wrap", marginTop: 4 }}>
                    {testSummary.added_upgrades.map((u, i) => (
                      <span key={i} className="chip">{u.name} <span className="muted">· {u.role}</span></span>
                    ))}
                  </div>
                </div>
              )}
              {testSummary.cut.length > 0 && (
                <p className="muted" style={{ fontSize: ".82rem" }}>
                  Cortadas para hacer lugar: {testSummary.cut.join(", ")}.
                </p>
              )}
              <p className="muted" style={{ fontSize: ".82rem" }}>
                Ya quedó cargado en el editor de arriba — podés editarlo y <b>Simular</b>.
              </p>
            </div>
          )}

          <div style={{ marginTop: 12 }}>
            <button className="ghost" onClick={drawHand} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              {hand ? <>Robar otra mano <Icon name="refresh" size={13} /></> : "Robar mano de prueba"}
            </button>
            {hand && (
              <div style={{ marginTop: 8 }}>
                <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                  {hand.map((c, i) => (
                    <span key={i} className={`chip${(c.type || "").includes("land") ? " land" : ""}`}>
                      {c.name}
                    </span>
                  ))}
                </div>
                <p className="muted" style={{ fontSize: ".82rem" }}>
                  {hand.filter((c) => (c.type || "").includes("land")).length} tierras en la mano.
                </p>
              </div>
            )}
          </div>

          {analysis && (
            <div style={{ marginTop: 16 }}>
              <div className="row" style={{ gap: 24, flexWrap: "wrap" }}>
                <div style={{ flex: "1 1 280px" }}>
                  <h3 style={{ color: "#7ad17a", display: "flex", alignItems: "center", gap: 6 }}><Icon name="check" size={16} /> Fortalezas</h3>
                  <ul className="abil">
                    {analysis.strengths.map((s, i) => <li key={i}>{s}</li>)}
                  </ul>
                </div>
                <div style={{ flex: "1 1 280px" }}>
                  <h3 style={{ color: "#e0a35a", display: "flex", alignItems: "center", gap: 6 }}><Icon name="warning" size={15} /> Debilidades</h3>
                  <ul className="abil">
                    {analysis.weaknesses.map((w, i) => <li key={i}>{w}</li>)}
                  </ul>
                </div>
              </div>

              {analysis.recommendations.length > 0 && (
                <>
                  <h3 style={{ marginTop: 14, color: "var(--accent-2)", display: "flex", alignItems: "center", gap: 6 }}><Icon name="arrow-right" size={16} /> Recomendaciones</h3>
                  <ul className="abil">
                    {analysis.recommendations.map((r, i) => (
                      <li key={i}>
                        {r.text}
                        {r.cards.length > 0 && (
                          <div className="row" style={{ gap: 6, flexWrap: "wrap", marginTop: 4 }}>
                            {r.cards.map((c) => (
                              <span key={c.name} className="chip">
                                {c.name} <b style={{ color: "var(--accent)" }}>{typeof c.price === "number" ? `$${c.price.toFixed(2)}` : "—"}</b>
                              </span>
                            ))}
                            {typeof r.subtotal === "number" && r.subtotal > 0 && (
                              <span className="muted" style={{ fontSize: ".78rem" }}>≈ ${r.subtotal.toFixed(2)} el set</span>
                            )}
                          </div>
                        )}
                      </li>
                    ))}
                  </ul>
                  {analysis.cuts && analysis.cuts.length > 0 && (
                    <p className="muted" style={{ fontSize: ".82rem", marginTop: 2 }}>
                      Para hacerle lugar, los recortes más obvios: {analysis.cuts.map((c) => c.name).join(", ")}.
                    </p>
                  )}
                </>
              )}

              <h3 style={{ marginTop: 14 }}>Consistencia</h3>
              <div className="row" style={{ gap: 16, alignItems: "center" }}>
                <div style={{ fontFamily: "var(--font-display)", fontSize: "1.8rem", fontWeight: 700, color: "var(--accent)" }}>
                  {analysis.consistency.score}/100
                </div>
                <div className="muted" style={{ fontSize: ".84rem" }}>
                  En el {Math.round(analysis.consistency.land_prob * 100)}% de las manos
                  iniciales arrancás con 2–5 tierras, o sea jugable sin mulligan.
                </div>
              </div>
              <details style={{ marginTop: 8 }}>
                <summary style={{ cursor: "pointer", fontSize: ".82rem", color: "var(--accent-2)" }}>
                  ¿Qué es la consistencia y cómo la mejoro?
                </summary>
                <div className="muted" style={{ fontSize: ".82rem", marginTop: 6, lineHeight: 1.5 }}>
                  Es qué tan seguido el mazo hace lo que querés <b>turno a turno</b>: que
                  tengas tierras para jugar, aceleres a tiempo y encuentres tus piezas
                  clave. El puntaje (0–100) combina cuatro cosas: la probabilidad de una
                  mano inicial jugable (2–5 tierras, es lo que más pesa), la cantidad de
                  <b> ramp</b>, la de <b>tutores</b> y una <b>curva baja</b>.
                  <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                    <li>Apuntá a ~36–38 tierras y buena fijación de color (duales, fetch, Command Tower).</li>
                    <li>Sumá ~10 piezas de ramp (rocas, dorks, tierras que buscan) para no depender de robar tierras.</li>
                    <li>Meté motores de robo/selección (cantrips, "impulse draw") y algún tutor para hallar tus cartas clave.</li>
                    <li>Bajá la curva: demasiados hechizos de 5+ trababan el arranque.</li>
                  </ul>
                </div>
              </details>

              <h3 style={{ marginTop: 14 }}>Curva de maná</h3>
              <div className="curve">
                {Object.entries(analysis.curve).map(([k, v]) => {
                  const max = Math.max(1, ...Object.values(analysis.curve));
                  return (
                    <div key={k} className="curve-col">
                      <div className="curve-bar" style={{ height: `${8 + (v / max) * 90}px` }} />
                      <div className="curve-n">{v}</div>
                      <div className="muted" style={{ fontSize: ".72rem" }}>{k === "7" ? "7+" : k}</div>
                    </div>
                  );
                })}
              </div>
              <p className="muted" style={{ fontSize: ".8rem" }}>
                CMC promedio {analysis.avg_cmc} · {analysis.counts.land} tierras ·{" "}
                {analysis.counts.creature} criaturas
                {analysis.unknown ? ` · ${analysis.unknown} sin datos` : ""}
              </p>

              <h3 style={{ marginTop: 10 }}>Roles</h3>
              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                {Object.entries({
                  ramp: "Ramp", draw: "Robo", removal: "Remoción",
                  wipe: "Barridas", counter: "Counters", protection: "Protección",
                  recursion: "Recursión", tutor: "Tutores",
                }).map(([k, lbl]) => (
                  <span key={k} className="chip">{lbl}: <b>{analysis.roles[k] ?? 0}</b></span>
                ))}
              </div>

              {analysis.themes.length > 0 && (
                <>
                  <h3 style={{ marginTop: 14 }}>Sinergias detectadas</h3>
                  {analysis.themes.map((t) => (
                    <div key={t.key} style={{ marginBottom: 8 }}>
                      <b>{t.label}</b> <span className="muted">({t.count} cartas)</span>
                      <div className="muted" style={{ fontSize: ".8rem" }}>{t.cards.join(", ")}</div>
                    </div>
                  ))}
                </>
              )}

              <h3 style={{ marginTop: 14 }}>Combos</h3>
              {analysis.combos.error && (
                <p className="muted" style={{ fontSize: ".82rem" }}>
                  Base externa de combos no disponible ahora; mostrando los combos conocidos que detectamos localmente.
                </p>
              )}
              <>
                  {analysis.combos.included.length === 0 && analysis.combos.almost.length === 0 && (
                    <p className="muted">No se detectaron combos completos ni piezas de combo en la lista.</p>
                  )}
                  {analysis.combos.included.length > 0 && (
                    <h3 style={{ marginTop: 8, fontSize: ".95rem" }}>Combos armados</h3>
                  )}
                  {analysis.combos.included.map((c) => (
                    <div key={c.id} className="combo">
                      <div><b>{c.cards.join(" + ")}</b></div>
                      <div className="muted" style={{ fontSize: ".82rem" }}>→ {c.produces.join(", ")}</div>
                    </div>
                  ))}
                  {analysis.combos.almost.length > 0 && (
                    <>
                      <h3 style={{ marginTop: 12, fontSize: ".95rem" }}>A una carta de un combo</h3>
                      {analysis.combos.almost.map((c) => {
                        const priceOf = (n: string) => c.missing_priced?.find((m) => m.name === n)?.price;
                        return (
                          <div key={c.id} className="combo almost">
                            <div>{c.cards.map((n) => {
                              if (!c.missing.includes(n)) return <span key={n}>{n} + </span>;
                              const p = priceOf(n);
                              return <b key={n} style={{ color: "var(--accent)" }}>＋{n}{typeof p === "number" ? ` ($${p.toFixed(2)})` : ""} </b>;
                            })}</div>
                            <div className="muted" style={{ fontSize: ".82rem" }}>→ {c.produces.join(", ")}</div>
                          </div>
                        );
                      })}
                    </>
                  )}
              </>
            </div>
          )}
        </div>
      )}

      {resolved && resolved.missing.length > 0 && (
        <div className="card">
          {(() => {
            const uniqMissing = [...new Set(resolved.missing)];
            return (
              <>
                <h2><Icon name="warning" size={19} /> Cartas no encontradas ({uniqMissing.length})</h2>
                <p className="muted">
                  Corregí el nombre (buscá y elegí la sugerencia correcta) o traela por
                  código de set + número de colección. Al elegir, se reemplaza en la lista
                  (todas sus copias) y se vuelve a revisar.
                </p>
                {uniqMissing.map((m) => (
                  <MissingFixer key={m} name={m} onPick={(n) => replaceCard(m, n)} />
                ))}
              </>
            );
          })()}
        </div>
      )}

      {resolved && !noStorage && (
        <div className="card">
          <h2><span className="step">3</span> Guardar en mis decks</h2>
          <div className="row">
            <input
              value={deckName}
              onChange={(e) => setDeckName(e.target.value)}
              placeholder={resolved.commander_name || "nombre del deck"}
              style={{
                background: "var(--panel-2)", color: "var(--text)",
                border: "1px solid var(--border)", borderRadius: 8,
                padding: "8px 10px", width: 220,
              }}
            />
            <button className="go" onClick={() => onSaveDeck()}>
              {editingId && savedDecks.some((d) => d.id === editingId) ? "Guardar cambios" : "Guardar deck"}
            </button>
            {editingId && savedDecks.some((d) => d.id === editingId) && (
              <button className="ghost" onClick={() => onSaveDeck(true)}>Guardar como nuevo</button>
            )}
            {justSaved && (
              <span style={{ color: "var(--g)", display: "inline-flex", alignItems: "center", gap: 5 }}>
                <Icon name="check" size={14} /> «{justSaved}» guardado — ya lo podés elegir en la{" "}
                <Link href="/">página principal</Link>.
              </span>
            )}
          </div>
        </div>
      )}

      {!noStorage && (
        <div className="card">
          <h2><Icon name="cloud" size={19} /> Nube (sync entre dispositivos)</h2>
          <p className="muted" style={{ fontSize: ".82rem" }}>
            Sin cuentas: tus decks + binder se guardan bajo un <b>código</b>. Subí desde
            este dispositivo y bajá pegando el mismo código en otro. Quien tenga el código
            puede ver tus decks — no lo compartas si querés privacidad.
          </p>
          <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
            <span className="muted">Tu código:</span>
            <code style={{ background: "var(--panel-2)", padding: "3px 8px", borderRadius: 6, fontSize: ".8rem" }}>{syncCode}</code>
            <button className="ghost" style={{ padding: "3px 8px" }}
              onClick={() => { try { navigator.clipboard?.writeText(syncCode); setCloudMsg("Código copiado."); } catch { /* */ } }}>Copiar código</button>
          </div>
          <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center", marginTop: 8 }}>
            <button className="go" disabled={cloudBusy} onClick={pushCloud} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}><Icon name="upload" size={14} /> Subir a la nube</button>
            <input placeholder="pegá un código para bajar…" aria-label="Código para bajar de la nube" value={otherCode}
              onChange={(e) => setOtherCode(e.target.value)}
              style={{ background: "var(--panel-2)", color: "var(--text)", border: "1px solid var(--border)", borderRadius: 8, padding: "6px 9px", width: 240 }} />
            <button className="ghost" disabled={cloudBusy} onClick={pullCloud} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}><Icon name="download" size={14} /> Bajar de la nube</button>
          </div>
          {cloudMsg && <p className="muted" style={{ fontSize: ".82rem" }}>{cloudMsg}</p>}
          <div style={{ borderTop: "1px solid var(--border)", marginTop: 12, paddingTop: 12 }}>
            {supporter ? (
              <p className="muted" style={{ fontSize: ".85rem", display: "flex", alignItems: "center", gap: 5 }}><Icon name="heart-fill" size={14} /> Sos <b>supporter</b>: topes ampliados (simulaciones grandes y más decks en la nube). ¡Gracias!</p>
            ) : (
              <>
                <p className="muted" style={{ fontSize: ".82rem" }}>
                  Todo el sitio es gratis. Los topes gratis (simular hasta {FREE_SIM} partidas y guardar hasta {FREE_DECKS} decks en la nube)
                  se agrandan si apoyás el proyecto — es para pagar los servidores, no a la marca MTG.
                </p>
                <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                  <input placeholder="canjear código de supporter" aria-label="Código de supporter" value={coupon}
                    onChange={(e) => setCoupon(e.target.value)}
                    style={{ background: "var(--panel-2)", color: "var(--text)", border: "1px solid var(--border)", borderRadius: 8, padding: "6px 9px", width: 220 }} />
                  <button className="ghost" onClick={redeemCoupon} disabled={!coupon.trim()}>Canjear</button>
                  <a className="ghost" href={KOFI_URL} target="_blank" rel="noreferrer" style={{ padding: "6px 12px", textDecoration: "none", display: "inline-flex", alignItems: "center", gap: 5 }}><Icon name="heart-fill" size={13} /> Ko-fi</a>
                  <a className="ghost" href={PAYPAL_URL} target="_blank" rel="noreferrer" style={{ padding: "6px 12px", textDecoration: "none" }}>PayPal</a>
                </div>
              </>
            )}
            {supMsg && <p className="muted" style={{ fontSize: ".82rem" }}>{supMsg}</p>}
          </div>
        </div>
      )}

      {!noStorage && (
        <div className="card">
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <h2 style={{ margin: 0 }}><Icon name="archive" size={19} /> Mi binder</h2>
            <span className="muted" style={{ fontSize: ".78rem", display: "inline-flex", alignItems: "center", gap: 4 }}>
              {autoSave === "saving" ? <><Icon name="refresh" size={12} /> guardando…</>
                : autoSave === "saved" ? <><Icon name="check" size={12} /> guardado</>
                : autoSave === "error" ? <span style={{ color: "#e88" }}>guardado local (sin nube)</span>
                : <>autosave activo</>}
            </span>
          </div>
          <p className="muted" style={{ fontSize: ".82rem" }}>
            Tu colección de cartas se guarda sola (en este navegador y, si hay conexión,
            en tu cuenta/código). Pegá un set o lista entera para cargarlo de una, y revisá
            cuáles ya tienen su habilidad cargada.
          </p>

          {/* alta masiva: pegar un set / lista completa (como al importar un deck) */}
          <textarea
            value={binderText}
            onChange={(e) => setBinderText(e.target.value)}
            spellCheck={false}
            placeholder={"Pegá un set o lista entera, ej.:\n1 Sol Ring\n1 Cyclonic Rift\n1 Rhystic Study"}
            style={{
              width: "100%", minHeight: 96, background: "#0a0c10", color: "#c8cdd8",
              border: "1px solid var(--border)", borderRadius: 10, padding: 10,
              fontFamily: "ui-monospace, monospace", fontSize: ".82rem",
            }}
          />
          <div className="row" style={{ gap: 8, flexWrap: "wrap", marginTop: 8, marginBottom: 10 }}>
            <button className="go" onClick={binderBulkAdd} disabled={binderBusy || !binderText.trim()}>
              {binderBusy ? "Cargando…" : "Agregar todo al binder"}
            </button>
            <span className="muted">o de a una:</span>
            <CardAdder onAdd={binderAdd} placeholder="nombre de la carta…" />
          </div>
          {binderMsg && <p className="muted" style={{ fontSize: ".82rem" }}>{binderMsg}</p>}

          {binder.length === 0 ? (
            <p className="muted">Tu binder está vacío.</p>
          ) : (
            <>
              {/* barra de selección múltiple + revisar / quitar */}
              <div className="row" style={{ gap: 8, flexWrap: "wrap", marginBottom: 8, alignItems: "center" }}>
                <span className="muted">{binder.length} cartas · {binderSel.size} seleccionadas</span>
                <button className="ghost" style={{ padding: "4px 10px" }} onClick={binderSelectAll}>Seleccionar todas</button>
                <button className="ghost" style={{ padding: "4px 10px" }} onClick={binderClearSel} disabled={binderSel.size === 0}>Deseleccionar todas</button>
                <button className="go" style={{ padding: "4px 10px" }} onClick={reviewSelected} disabled={binderBusy}>
                  {binderBusy ? "Revisando…" : binderSel.size > 0 ? `Revisar ${binderSel.size} seleccionada(s)` : "Revisar todas"}
                </button>
                <label className="muted" style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                  Ordenar:
                  <select value={binderSort} onChange={(e) => setBinderSort(e.target.value as "name" | "color" | "cmc")}
                    style={{ background: "var(--panel-2)", color: "var(--text)", border: "1px solid var(--border)", borderRadius: 8, padding: "3px 8px" }}>
                    <option value="name">Alfabético</option>
                    <option value="color">Color</option>
                    <option value="cmc">Coste de maná</option>
                  </select>
                </label>
                <span style={{ flex: 1 }} />
                <button className="ghost" style={{ padding: "4px 10px", color: "#e88", borderColor: "#7a3030" }} onClick={binderRemoveSelected} disabled={binderSel.size === 0}>
                  <Icon name="x" size={12} /> Quitar seleccionada(s)
                </button>
              </div>

              {/* deck destino: agregar o analizar en bulk las seleccionadas */}
              <div className="row" style={{ gap: 8, flexWrap: "wrap", marginBottom: 10, alignItems: "center" }}>
                <span className="muted">Deck destino:</span>
                <select value={binderDeckId} onChange={(e) => setBinderDeckId(e.target.value)}
                  style={{ background: "var(--panel-2)", color: "var(--text)", border: "1px solid var(--border)", borderRadius: 8, padding: "4px 9px", maxWidth: 220 }}>
                  <option value="">— elegí un deck —</option>
                  {savedDecks.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                </select>
                <button className="ghost" style={{ padding: "4px 10px" }} onClick={analyzeSelectedInDeck}
                  disabled={binderBusy || binderSel.size === 0 || !binderDeckId}>
                  Analizar {binderSel.size || ""} en el deck
                </button>
                <button className="ghost" style={{ padding: "4px 10px" }} onClick={addSelectedToDeck}
                  disabled={binderSel.size === 0 || !binderDeckId}>
                  <Icon name="plus" size={12} /> Agregar {binderSel.size || ""} al deck
                </button>
                {savedDecks.length === 0 && <span className="muted" style={{ fontSize: ".78rem" }}>Guardá un deck arriba para habilitarlo.</span>}
              </div>

              {/* armar un mazo desde CERO con lo que hay en el binder */}
              <div className="row" style={{ gap: 8, flexWrap: "wrap", marginBottom: 10, alignItems: "center" }}>
                <button className="go" onClick={() => buildFromBinder()} disabled={buildBusy}>
                  {buildBusy ? "Armando…" : "¿Qué mazo puedo armar con mi binder?"}
                </button>
                <span className="muted" style={{ fontSize: ".78rem" }}>
                  Sugiere comandante, qué cartas usás, qué te falta y el bracket.
                </span>
              </div>

              <table>
                <thead>
                  <tr>
                    <th></th><th>Cant.</th><th>Carta</th><th>Identidad</th>
                    <th>Coste</th><th>Tipo</th><th>Estado</th><th></th>
                  </tr>
                </thead>
                <tbody>
                  {sortedBinder().map((c) => {
                    const info = binderRows[c.name.toLowerCase()];
                    const sel = binderSel.has(c.name.toLowerCase());
                    return (
                      <tr key={c.name} style={{ background: sel ? "rgba(90,120,180,.12)" : undefined }}>
                        <td>
                          <input type="checkbox" checked={sel} onChange={() => toggleBinderSel(c.name)}
                            aria-label={`Seleccionar ${c.name}`} />
                        </td>
                        <td>{c.qty}</td>
                        <td>
                          {c.name}
                          {info?.legal === false && <span title="No legal en Commander" style={{ marginLeft: 4 }}><Icon name="ban" size={12} /></span>}
                        </td>
                        <td>{info ? <ColorPips colors={info.colors || []} /> : <span className="muted">—</span>}</td>
                        <td>{info?.cost || <span className="muted">—</span>}</td>
                        <td className="muted">{info?.type || "—"}</td>
                        <td>
                          {info ? <Tag r={info} /> : <span className="muted" style={{ fontSize: ".72rem" }}>sin revisar</span>}
                          {info?.generic && (
                            <span className="pill" style={{ background: "#5a4a2a", fontSize: ".68rem", marginLeft: 4 }}>aprox</span>
                          )}
                        </td>
                        <td style={{ whiteSpace: "nowrap" }}>
                          {resolved && <button className="ghost" style={{ padding: "3px 7px", display: "inline-flex", alignItems: "center", gap: 3 }} title="Agregar al deck abierto" onClick={() => addCardToDeck(c.name)}><Icon name="plus" size={12} /></button>}
                          <button className="ghost" style={{ padding: "3px 7px" }} disabled={suggesting === c.name}
                            title="¿En qué deck me sirve?" onClick={() => whereDoesItHelp(c.name)}>
                            {suggesting === c.name ? "…" : "¿dónde?"}
                          </button>
                          <button className="ghost" style={{ padding: "3px 7px" }} aria-label={`Quitar ${c.name} del binder`} title="Quitar" onClick={() => binderRemove(c.name)}><Icon name="x" size={13} /></button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </>
          )}
          {/* PASO 1: elegir comandante */}
          {buildCandidates && !buildResult && (
            <div id="binder-build" style={{ marginTop: 14, borderTop: "1px solid var(--border)", paddingTop: 12 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <b style={{ fontSize: "1.05rem" }}>Paso 1 — elegí tu comandante</b>
                <button className="ghost" style={{ padding: "2px 8px", fontSize: ".75rem" }} onClick={() => setBuildCandidates(null)}>cerrar</button>
              </div>
              {buildCandidates.length === 0 ? (
                <p className="muted" style={{ marginTop: 6 }}>No hay comandantes legales en tu binder (falta una criatura o planeswalker legendaria).</p>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 8 }}>
                  <p className="muted" style={{ fontSize: ".82rem", margin: 0 }}>Estas cartas de tu binder pueden ser comandante. Elegí una para ver su afinidad de color, su tema y las cartas que le sirven:</p>
                  {buildCandidates.map((cand) => (
                    <button key={cand.name} className="combo" style={{ borderLeftColor: "var(--accent)", textAlign: "left", cursor: "pointer", background: "transparent" }}
                      onClick={() => buildFromBinder(cand.name)} disabled={buildBusy}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <Icon name="crown" size={14} />
                        <b>{cand.name}</b>
                        <ColorPips colors={cand.identity} />
                        <span className="muted" style={{ fontSize: ".8rem" }}>cubre {cand.coverage}</span>
                        {cand.themes && cand.themes.length > 0 && <span className="muted" style={{ fontSize: ".8rem" }}>· {cand.themes.join(", ")}</span>}
                      </div>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {buildResult && (
            <div id="binder-build" style={{ marginTop: 14, borderTop: "1px solid var(--border)", paddingTop: 12 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <b style={{ fontSize: "1.05rem" }}>Mazo sugerido con tu binder</b>
                {buildResult.ok && <button className="ghost" style={{ padding: "2px 8px", fontSize: ".75rem" }} onClick={() => { setBuildResult(null); buildFromBinder(); }}>← elegir otro comandante</button>}
                <button className="ghost" style={{ padding: "2px 8px", fontSize: ".75rem" }} onClick={() => setBuildResult(null)}>cerrar</button>
              </div>
              {!buildResult.ok ? (
                <p className="muted" style={{ marginTop: 6 }}>{buildResult.reason}</p>
              ) : (
                <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 10 }}>
                  {/* armar y guardar el deck sugerido */}
                  <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                    <button className="go" onClick={saveBuiltDeck}>
                      <Icon name="plus" size={13} /> Armar y guardar este deck
                    </button>
                    <span className="muted" style={{ fontSize: ".78rem" }}>
                      Crea un deck con el comandante y tus {buildResult.usable} cartas usables, y lo abre arriba.
                    </span>
                  </div>

                  {/* comandante + alternativas */}
                  <div className="combo" style={{ borderLeftColor: "var(--accent)" }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <Icon name="crown" size={15} />
                      <b>{buildResult.commander!.name}</b>
                      <ColorPips colors={buildResult.commander!.identity} />
                      <span className="muted" style={{ fontSize: ".8rem" }}>cubre {buildResult.commander!.coverage} de tus cartas</span>
                    </div>
                    {buildResult.alternates && buildResult.alternates.length > 0 && (
                      <div className="muted" style={{ fontSize: ".8rem", marginTop: 4 }}>
                        Otros comandantes posibles: {buildResult.alternates.map((a) => `${a.name} (${a.identity.join("") || "C"})`).join(" · ")}
                      </div>
                    )}
                  </div>

                  {/* PASO 2 — afinidad de maná */}
                  {buildResult.affinity && buildResult.affinity.length > 0 && (
                    <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center", fontSize: ".85rem" }}>
                      <b style={{ fontSize: ".9rem" }}>Afinidad de maná:</b>
                      {buildResult.affinity.map((a) => (
                        <span key={a.color} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                          <ColorPips colors={[a.color]} /> <span className="muted">{a.pips} pips</span>
                        </span>
                      ))}
                    </div>
                  )}

                  {/* PASO 2 — temas y las cartas del binder que van con cada uno */}
                  {buildResult.themes && buildResult.themes.length > 0 && (
                    <div>
                      <b style={{ fontSize: ".9rem" }}>Tema del mazo y cartas que lo acompañan</b>
                      {buildResult.themes.map((t) => (
                        <div key={t.key} className="combo" style={{ borderLeftColor: "#5a8a4a", marginTop: 4 }}>
                          <div><b>{t.label}</b> <span className="muted" style={{ fontSize: ".8rem" }}>· {t.count} carta(s)</span></div>
                          <div className="muted" style={{ fontSize: ".8rem", marginTop: 2 }}>{t.cards.join(", ")}</div>
                        </div>
                      ))}
                    </div>
                  )}

                  {/* números clave */}
                  <div className="row" style={{ gap: 14, flexWrap: "wrap", fontSize: ".85rem" }}>
                    <span><b>{buildResult.usable}</b> cartas usables (sin básicas)</span>
                    <span>faltan <b>{buildResult.to_99}</b> para 99 (con ~36 tierras)</span>
                    <span>curva media <b>{buildResult.report!.avg_cmc}</b></span>
                    <span title="Qué tan seguido el mazo arranca jugable y encuentra sus piezas turno a turno. Se mejora con ~36–38 tierras + fijación, ~10 de ramp, robo/tutores y una curva baja.">consistencia <b>{buildResult.report!.consistency.score}/100</b> <span style={{ cursor: "help" }}>ⓘ</span></span>
                    {buildResult.off_color && buildResult.off_color.length > 0 &&
                      <span className="muted">{buildResult.off_color.length} fuera de color</span>}
                  </div>

                  <div className="muted" style={{ fontSize: ".78rem", marginTop: -4 }}>
                    Paso 3 — el resto de las sugerencias:
                  </div>

                  {/* bracket + game changers para subir */}
                  {buildResult.bracket && (
                    <div className="combo" style={{ borderLeftColor: "#5a6172" }}>
                      <div><b>Bracket estimado: {buildResult.bracket.estimate}</b> — {buildResult.bracket.label}</div>
                      {(buildResult.bracket.reasons || []).map((r, i) => (
                        <div key={i} className="muted" style={{ fontSize: ".8rem", marginTop: 3 }}>{r}</div>
                      ))}
                      {buildResult.bracket.game_changers.length > 0 && (
                        <div className="muted" style={{ fontSize: ".8rem", marginTop: 3 }}>
                          Game Changers que ya tenés: {buildResult.bracket.game_changers.join(", ")}
                        </div>
                      )}
                      {buildResult.bracket.next && (
                        <div style={{ fontSize: ".82rem", marginTop: 4 }}>
                          Para subir al <b>bracket {buildResult.bracket.next.to_bracket}</b> te faltan ~{buildResult.bracket.next.need} Game Changer(s).
                        </div>
                      )}
                      {buildResult.bracket.suggestions.length > 0 && (
                        <div className="muted" style={{ fontSize: ".82rem", marginTop: 4 }}>
                          En tu color, podés sumar: {buildResult.bracket.suggestions.join(", ")}.
                        </div>
                      )}
                    </div>
                  )}

                  {/* qué agregar (recomendaciones por rol) */}
                  {buildResult.report!.recommendations.length > 0 && (
                    <div>
                      <b style={{ fontSize: ".9rem" }}>Qué te conviene agregar</b>
                      <ul style={{ margin: "4px 0 0", paddingLeft: 18, fontSize: ".82rem" }}>
                        {buildResult.report!.recommendations.map((rec, k) => (
                          <li key={k}>{rec.text}{rec.cards.length > 0 && <span className="muted"> — p.ej. {rec.cards.slice(0, 4).join(", ")}</span>}</li>
                        ))}
                      </ul>
                      {buildResult.report!.cuts && buildResult.report!.cuts.length > 0 && (
                        <div style={{ marginTop: 6, fontSize: ".82rem" }}>
                          <span className="muted">Para hacerle lugar, considerá sacar: </span>
                          {buildResult.report!.cuts.map((cut, k) => (
                            <span key={k} title={cut.reason}>{k > 0 ? ", " : ""}{cut.name}</span>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  {/* fortalezas / debilidades + temas */}
                  <div className="row" style={{ gap: 16, flexWrap: "wrap", alignItems: "flex-start" }}>
                    {buildResult.report!.weaknesses.length > 0 && (
                      <div style={{ minWidth: 220, flex: 1 }}>
                        <b style={{ fontSize: ".85rem" }}>Debilidades</b>
                        <ul className="muted" style={{ margin: "4px 0 0", paddingLeft: 18, fontSize: ".8rem" }}>
                          {buildResult.report!.weaknesses.slice(0, 5).map((w, k) => <li key={k}>{w}</li>)}
                        </ul>
                      </div>
                    )}
                    {buildResult.report!.strengths.length > 0 && (
                      <div style={{ minWidth: 220, flex: 1 }}>
                        <b style={{ fontSize: ".85rem" }}>Fortalezas</b>
                        <ul className="muted" style={{ margin: "4px 0 0", paddingLeft: 18, fontSize: ".8rem" }}>
                          {buildResult.report!.strengths.slice(0, 5).map((s, k) => <li key={k}>{s}</li>)}
                        </ul>
                      </div>
                    )}
                  </div>
                  {buildResult.report!.themes.length > 0 && (
                    <div className="muted" style={{ fontSize: ".82rem" }}>
                      Temas detectados: {buildResult.report!.themes.map((t) => `${t.label} (${t.count})`).join(" · ")}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {bulkAnalysis && (
            <div id="binder-suggest" style={{ marginTop: 14, borderTop: "1px solid var(--border)", paddingTop: 12 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <b style={{ fontSize: "1.02rem" }}>Análisis en «{bulkAnalysis.deck}»</b>
                <span className="muted" style={{ fontSize: ".8rem" }}>{bulkAnalysis.rows.length} cartas · ordenadas por impacto</span>
                <button className="ghost" style={{ padding: "2px 8px", fontSize: ".75rem" }} onClick={() => setBulkAnalysis(null)}>cerrar</button>
              </div>
              <table style={{ marginTop: 8 }}>
                <thead><tr><th>Carta</th><th>Impacto</th><th>Aporta</th><th>Por qué</th></tr></thead>
                <tbody>
                  {bulkAnalysis.rows.map((r) => (
                    <tr key={r.card}>
                      <td>{r.card}</td>
                      <td style={{ whiteSpace: "nowrap" }}>
                        {[1, 2, 3, 4, 5].map((n) => (
                          <span key={n} style={{ color: n <= r.impact ? "var(--accent)" : "var(--border)" }}><Icon name="star" size={11} /></span>
                        ))}
                        <span className="muted" style={{ fontSize: ".74rem", marginLeft: 4 }}>{r.impact}/5</span>
                      </td>
                      <td>{r.adds
                        ? <span className="pill" style={{ background: "#2f6b3a" }}>sí</span>
                        : <span className="pill" style={{ background: "#3a3f4a" }}>no</span>}</td>
                      <td className="muted" style={{ fontSize: ".8rem" }}>{r.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {suggest && (
            <div id="binder-suggest" style={{ marginTop: 14, borderTop: "1px solid var(--border)", paddingTop: 12 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <b style={{ fontSize: "1.02rem" }}>{suggest.card}</b>
                {suggest.colors.length > 0 && <ColorPips colors={suggest.colors} />}
                {suggest.roles.length > 0 && <span className="muted">· hace: {suggest.roles.join(", ")}</span>}
                {suggest.resolved === false && <span className="pill" style={{ background: "#7a3030" }}>sin datos</span>}
              </div>
              {suggest.decks.length === 0 ? (
                <p className="muted">No tenés decks guardados para comparar.</p>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 8 }}>
                  {suggest.decks.map((d) => {
                    const impact = d.impact ?? d.score ?? 0;
                    const barColor = !d.in_color ? "#7a3030" : impact >= 4 ? "var(--accent)" : impact >= 3 ? "#5a8a4a" : "#5a6172";
                    return (
                      <div key={d.name} className="combo" style={{ borderLeftColor: barColor }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <b>{d.name}</b>
                          {/* ranking de impacto 1–5 */}
                          <span title={`Impacto ${impact}/5`} style={{ letterSpacing: 1 }}>
                            {[1, 2, 3, 4, 5].map((n) => (
                              <span key={n} style={{ color: n <= impact ? "var(--accent)" : "var(--border)" }}>
                                <Icon name="star" size={12} />
                              </span>
                            ))}
                          </span>
                          <span className="muted" style={{ fontSize: ".78rem" }}>{impact}/5</span>
                          {d.adds
                            ? <span className="pill" style={{ background: "#2f6b3a" }}>aporta</span>
                            : <span className="pill" style={{ background: "#3a3f4a" }}>{d.in_color ? "marginal" : "no va"}</span>}
                        </div>
                        {d.reasons && d.reasons.length > 0 && (
                          <ul style={{ margin: "6px 0 0", paddingLeft: 18, fontSize: ".82rem" }} className="muted">
                            {d.reasons.map((why, k) => <li key={k}>{why}</li>)}
                          </ul>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      <footer>
        Las cartas con habilidad ya cargada la usan en la partida; el resto juega con su
        coste, fuerza, resistencia y tipos reales. Nunca inventamos datos de una carta.
      </footer>
    </div>
  );
}
