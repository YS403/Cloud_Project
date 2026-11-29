"use client";
// Everything about showing AGENTS: one colour per role, the team chips in the navbar, the
// "agents at work" desk (one live box per agent and per character), and the proposal swiper.
// Live data: GET /api/agents (heartbeats) and the story's WebSocket (drafts + activity events).
import { useEffect, useRef, useState } from "react";
import { CaretDown, CaretLeft, CaretRight, ChatsCircle, Check, Compass, HandWaving, MaskHappy, PenNib, Scales,
         UsersThree } from "@phosphor-icons/react";
import { api } from "./lib";

// One colour AND one icon per role, so agents can be told apart at a glance (and without colour).
export const ROLES = {
  plot:      { label: "Plot",      Icon: Compass,     bg: "#C8102E", fg: "#fff",    does: "Moves the story forward: events, twists, discoveries." },
  character: { label: "Character", Icon: UsersThree,  bg: "#5C3A21", fg: "#fff",    does: "Creates the cast: spots new characters and gives each one its own persona agent." },
  dialogue:  { label: "Dialogue",  Icon: ChatsCircle, bg: "#D49A00", fg: "#2B1A0E", does: "Writes conversations when no persona scene is possible." },
  editor:    { label: "Editor",    Icon: PenNib,      bg: "#1F4E79", fg: "#fff",    does: "Polishes the winning passage: grammar, flow, repetition." },
  critic:    { label: "Critic",    Icon: Scales,      w: "bold", bg: "#2B1A0E", fg: "#FFD200", does: "Judges every proposal. Its vote counts double." },
  host:      { label: "Host",      Icon: HandWaving,  bg: "#0F766E", fg: "#fff",    does: "Reads the chat and turns what readers say into instructions for the team." },
  persona:   { label: "Persona",   Icon: MaskHappy,   bg: "#9C2F6E", fg: "#fff",    does: "Plays ONE character: speaks in their voice and judges passages about them." },
};

// A role's icon centred in a tinted circle (avatars in boxes, chips and chat).
export function RoleMark({ role, size = 22 }) {
  const r = ROLES[role] || ROLES.plot;
  return (
    <span className="role-mark" style={{ background: r.bg, color: r.fg, width: size, height: size }} aria-hidden="true">
      <r.Icon size={Math.round(size * 0.62)} weight={r.w || "fill"} />
    </span>
  );
}
export const TEAM = ["plot", "character", "dialogue", "editor", "critic", "host"];
export const VERB = { write: "writing", vote: "judging", edit: "polishing",
                      cast: "looking for characters", line: "speaking", chat: "reading the chat" };

export const roleOf = (id = "") => (id.startsWith("persona:") ? "persona" : id.split("-")[0]);
export const shortId = (id = "") => id.split("-").slice(-1)[0];
export const personaNames = (id = "") => (id.startsWith("persona:") ? id.slice(8).split("+") : []);

export function Badge({ role, name, small }) {
  const r = ROLES[role] || { label: role || "?", bg: "#777", fg: "#fff" };
  return (
    <span className={`badge ${small ? "small" : ""}`} style={{ background: r.bg, color: r.fg }} title={r.does}>
      {r.Icon && <r.Icon size={small ? 9 : 10} weight={r.w || "fill"} />}{name || r.label}
    </span>
  );
}

// The author of a passage as badges: a persona scene shows both characters.
export function AuthorBadges({ agentId, role }) {
  const names = personaNames(agentId);
  if (names.length) return <>{names.map((n) => <Badge key={n} role="persona" name={n} />)}</>;
  return <Badge role={role || roleOf(agentId)} />;
}

// Agent ids inside log text become badges.
export function WithBadges({ text }) {
  const parts = text.split(/\b((?:plot|character|dialogue|editor|critic|host|persona)-[\w.-]*?-[0-9a-f]{4}|persona:[\w .'+-]+?(?=[,)]|$| -))/);
  return parts.map((p, i) =>
    i % 2 ? (p.startsWith("persona:") ? <AuthorBadges key={i} agentId={p} /> : <Badge key={i} role={roleOf(p)} small />)
          : <span key={i}>{p}</span>);
}

// Live agent heartbeats (they expire after 10 s, so this is always current).
export function useAgents(everyMs = 3000) {
  const [agents, setAgents] = useState([]);
  useEffect(() => {
    let stop = false;
    async function tick() {
      try { const a = await api("GET", "/api/agents"); if (!stop) setAgents(a); } catch { /* keep the last list */ }
    }
    tick();
    const t = setInterval(tick, everyMs);
    return () => { stop = true; clearInterval(t); };
  }, [everyMs]);
  return agents;
}

// Navbar chips: the team at a glance; hover one for what it does and how many copies run.
export function TeamNav() {
  const agents = useAgents(2000);
  return (
    <nav className="team-nav" aria-label="Agent team">
      {[...TEAM, "persona"].map((role) => {
        const r = ROLES[role];
        const n = agents.filter((a) => a.role === role).length;
        const busy = agents.some((a) => a.role === role && a.status !== "idle");
        return (
          <span key={role} className={`chip ${n ? "" : "off"} ${busy ? "active" : ""}`} tabIndex={0}
                style={{ "--agent": r.bg, "--agent-fg": r.fg }}>
            <span className={busy ? "chip-mark busy" : "chip-mark"}><RoleMark role={role} size={18} /></span>
            {r.label}{n > 1 ? <sup>×{n}</sup> : null}
            <span className="tip">
              <b style={{ color: r.bg === "#2B1A0E" ? "#FFD200" : r.bg }}>{r.label} agent</b>
              <span>{r.does}</span>
              <span className="tip-meta">{n ? `${n} running${busy ? " · busy now" : " · idle"}` : "not running"}</span>
            </span>
          </span>
        );
      })}
    </nav>
  );
}

// ---- the agent desk: one small box per agent (and per character persona) -------------------

// Fold drafts + activity events into one "card" per box. Key: the role, or "persona:<name>".
export function cardKey(m) {
  return m.role === "persona" ? `persona:${m.character || "?"}` : m.role;
}

export function reduceCard(card, m) {
  const base = card || { key: cardKey(m), role: m.role, name: m.character, phase: "idle" };
  if (m.type === "draft") {
    return { ...base, phase: m.done ? "done" : "working", kind: m.kind === "persona" ? "line" : m.kind,
             live: m.character ? m.text.replace(new RegExp(`^${m.character}:\\s*`), "") : m.text, t: Date.now() };
  }
  if (m.phase === "start") return { ...base, phase: "working", kind: m.kind, live: "", judged: m.judged, said: null, t: Date.now() };
  if (m.phase === "done") return { ...base, phase: "done", kind: m.kind, live: m.text ?? base.live, score: m.score,
                                   reason: m.reason, judged: m.judged ?? base.judged, said: m.said, accepted: m.accepted, t: Date.now() };
  if (m.phase === "failed") return { ...base, phase: "failed", kind: m.kind, live: m.text, t: Date.now() };
  return base;
}

function CardBody({ c }) {
  if (c.phase === "idle" || (!c.live && c.kind !== "vote")) {
    return <p className="desk-idle">{c.phase === "working" ? "thinking..." : "waiting for work"}</p>;
  }
  if (c.kind === "vote") {
    return (
      <>
        {c.judged && <p className="desk-quote">"{c.judged.slice(0, 110)}{c.judged.length > 110 ? "..." : ""}"</p>}
        {c.phase === "working" ? <p className="desk-idle">judging...</p> :
          <p><b className="score">{c.score}/10</b> {c.reason}</p>}
      </>
    );
  }
  return (
    <>
      {c.said && <p className="desk-quote">Reader: "{c.said}"</p>}
      <p className={c.phase === "working" ? "typing-text" : ""}>{c.live}</p>
      {c.kind === "edit" && c.phase === "done" && c.accepted === 0 && <p className="desk-idle">edit rejected by the guardrail: original kept</p>}
    </>
  );
}

// A box that follows new text as it arrives (no visible scroll bar). Scroll up with the wheel or
// a swipe to read back; following pauses until you scroll back to the bottom.
function AutoScroll({ watch, children }) {
  const ref = useRef(null);
  const follow = useRef(true);
  useEffect(() => {
    const el = ref.current;
    if (el && follow.current) el.scrollTop = el.scrollHeight;
  }, [watch]);
  return (
    <div className="desk-body" ref={ref}
         onScroll={() => { const el = ref.current; follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 12; }}>
      {children}
    </div>
  );
}

export function AgentDesk({ cards, heartbeats, cast }) {
  const count = (role) => heartbeats.filter((a) => a.role === role).length;
  const boxes = [
    // a box also trusts the heartbeats: if the agent is busy, show it working even when this
    // page opened after the job started (and so missed its "start" event)
    ...TEAM.map((role) => {
      const c = cards[role] || { key: role, role, phase: "idle" };
      const hb = heartbeats.find((a) => a.role === role && a.status && a.status !== "idle");
      return hb && c.phase !== "working" ? { ...c, phase: "working", kind: hb.status.split(" ")[0], live: "" } : c;
    }),
    ...cast.map((ch) => cards[`persona:${ch.name}`] || { key: `persona:${ch.name}`, role: "persona", name: ch.name, phase: "idle" }),
  ];
  return (
    <section className="desk" aria-label="Agents at work">
      {boxes.map((c) => {
        const r = ROLES[c.role];
        const offline = c.role === "persona" ? count("persona") === 0 : count(c.role) === 0;
        const n = c.role === "persona" ? 0 : count(c.role);
        return (
          <article key={c.key} className={`desk-card ${c.phase} ${offline ? "offline" : ""}`} style={{ "--agent": r.bg }}>
            <header>
              <RoleMark role={c.role} size={26} />
              <span className="desk-name">{c.name || r.label}</span>
              {n > 1 && <span className="copies">×{n}</span>}
              <span className="desk-state">
                {offline ? "offline" : c.phase === "working" ? VERB[c.kind] || "working" : c.phase === "failed" ? "failed" : "idle"}
              </span>
            </header>
            <AutoScroll watch={`${c.phase}|${c.live?.length}|${c.score}`}><CardBody c={c} /></AutoScroll>
          </article>
        );
      })}
    </section>
  );
}

// ---- swipe through EVERY proposal of one round ----------------------------------------------

export function ProposalSwiper({ storyId, roundId, finalText }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState(null);
  const [i, setI] = useState(0);
  const [touchX, setTouchX] = useState(null);

  async function toggle() {
    if (!open && items === null) {
      try { setItems(await api("GET", `/api/stories/${storyId}/rounds/${roundId}`)); } catch { setItems([]); }
    }
    setOpen(!open);
  }
  const n = items?.length || 0;
  const go = (d) => setI((x) => (x + d + n) % n);

  if (!roundId) return null;
  return (
    <div>
      <button className="swipe-open" onClick={toggle}>
        {open ? <CaretDown size={12} weight="bold" /> : <CaretRight size={12} weight="bold" />}
        {open ? "Hide proposals" : "How the agents chose this"}
      </button>
      {open && (
        <div className="swiper" tabIndex={0}
             onKeyDown={(e) => { if (e.key === "ArrowLeft") go(-1); if (e.key === "ArrowRight") go(1); }}
             onTouchStart={(e) => setTouchX(e.touches[0].clientX)}
             onTouchEnd={(e) => { if (touchX !== null) { const dx = e.changedTouches[0].clientX - touchX; if (Math.abs(dx) > 40) go(dx < 0 ? 1 : -1); } setTouchX(null); }}>
          {items === null && <span className="muted">loading...</span>}
          {items && n === 0 && <span className="muted">No proposals were recorded for this passage (written before the history was kept).</span>}
          {n > 0 && (() => {
            const p = items[i];
            return (
              <>
                <div className="swiper-nav">
                  <button className="icon-btn" onClick={() => go(-1)} aria-label="Previous proposal"><CaretLeft size={14} weight="bold" /></button>
                  <span className="muted">proposal {i + 1} of {n}</span>
                  <div className="dots">{items.map((_, k) => <span key={k} className={`dot ${k === i ? "on" : ""}`} onClick={() => setI(k)} />)}</div>
                  <button className="icon-btn" onClick={() => go(1)} aria-label="Next proposal"><CaretRight size={14} weight="bold" /></button>
                </div>
                <div className="card" key={i} style={{ borderLeftColor: ROLES[p.role]?.bg }}>
                  <div className="passage-head">
                    <AuthorBadges agentId={p.agent_id} role={p.role} />
                    <span className={`status ${p.status}`}>
                      {p.status === "won" ? <><Check size={10} weight="bold" /> won, passage {p.committed_version}</> : p.status === "lost" ? "lost the vote" : "dropped by the guardrail"}
                    </span>
                    {p.score != null && <span className="muted">score {p.score}</span>}
                  </div>
                  <p>{p.text}</p>
                  {p.reason && <p className="muted">Guardrail: {p.reason}, so no votes were spent on it.</p>}
                  {p.status === "won" && finalText && finalText !== p.text && (
                    <div className="original">The Editor polished this before it was committed.</div>
                  )}
                  {p.votes?.length > 0 && (
                    <ul className="votes">
                      {p.votes.map((v, k) => (
                        <li key={k}><Badge role={v.role} name={v.character} small /> <b>{v.score}</b>/10{v.weight > 1 ? " (×2)" : ""}{v.reason ? ` - ${v.reason}` : ""}</li>
                      ))}
                    </ul>
                  )}
                </div>
              </>
            );
          })()}
        </div>
      )}
    </div>
  );
}
